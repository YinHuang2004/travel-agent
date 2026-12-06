// 同源 fetch 会自动携带 httpOnly Cookie；401 时刷新 access 后只重放一次，避免递归重试。

/** 统一处理 JSON、认证刷新与后端 detail 错误，调用方只接收数据或 Error。 */
async function request(url, options = {}, retried = false) {
  const resp = await fetch(url, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  })
  // /auth/me 也允许刷新一次，确保 access 过期但 refresh 有效时路由守卫不会误判为已退出。
  const refreshable = !url.startsWith('/api/auth/') || url === '/api/auth/me'
  if (resp.status === 401 && !retried && refreshable) {
    const r = await fetch('/api/auth/refresh', { method: 'POST', credentials: 'same-origin' })
    if (r.ok) return request(url, options, true) // 刷新成功，重放原请求
  }
  if (!resp.ok) {
    let detail = resp.statusText
    try { detail = (await resp.json()).detail || detail } catch (e) { /* ignore */ }
    const err = new Error(detail)
    err.status = resp.status
    throw err
  }
  return resp.json()
}

export const api = {
  /** 发送无请求体的读取请求。 */
  get: (url) => request(url),
  /** 把对象序列化为 JSON 后发送 POST。 */
  post: (url, body) => request(url, { method: 'POST', body: JSON.stringify(body || {}) }),
  /** 发送删除请求并返回后端确认结果。 */
  del: (url) => request(url, { method: 'DELETE' }),

  /** 登录并让浏览器接收认证 Cookie。 */
  login: (username, password) => request('/api/auth/login', { method: 'POST', body: JSON.stringify({ username, password }) }),
  /** 公开注册只创建普通用户；角色由服务端授权，客户端不能指定。 */
  register: (username, password) => request('/api/auth/register', { method: 'POST', body: JSON.stringify({ username, password }) }),
  /** 吊销 refresh token 并清除 Cookie。 */
  logout: () => request('/api/auth/logout', { method: 'POST' }),
  /** 探测当前登录态；未登录时转换为 null 便于页面初始化。 */
  me: () => request('/api/auth/me').catch(() => null),

  /** 获取当前用户可见的会话摘要。 */
  sessions: () => request('/api/sessions'),
  /** 获取指定会话的消息历史。 */
  history: (sid) => request(`/api/sessions/${sid}/history`),
  /** 删除属于当前用户的会话。 */
  deleteSession: (sid) => request(`/api/sessions/${sid}`, { method: 'DELETE' }),
  /** 基于会话上下文请求轻量推荐。 */
  recommend: (sid) => request(`/api/recommend?session_id=${encodeURIComponent(sid)}`),

  /** 获取当前租户的知识库登记文档。 */
  kbDocs: () => request('/api/admin/kb/docs'),
  /** 获取源文件已缺失但尚未确认删除的记录。 */
  kbMissing: () => request('/api/admin/kb/missing'),
  /** 删除文档登记及其向量切片；标题必须编码后进入路径。 */
  kbDeleteDoc: (title) => request(`/api/admin/kb/docs/${encodeURIComponent(title)}`, { method: 'DELETE' }),
  /** 获取本进程保留的导入任务历史。 */
  adminTasks: () => request('/api/admin/tasks'),
  /** 启动全量或增量导入任务。 */
  startImport: (rebuild) => request('/api/import', { method: 'POST', body: JSON.stringify({ rebuild }) }),
  /** 轮询单个导入任务的进度快照。 */
  importStatus: (taskId) => request(`/api/import/${taskId}`),
  /** 获取当前向量切片总数。 */
  kbStatus: () => request('/api/kb/status'),
  /** 查询当前用户所属的 Agent 运行及检查点。 */
  agentRun: (runId) => request(`/api/agent/runs/${encodeURIComponent(runId)}`),
  /** 请求 Agent 在下一个安全轮次边界取消。 */
  cancelAgentRun: (runId) => request(`/api/agent/runs/${encodeURIComponent(runId)}/cancel`, { method: 'POST' }),
}

/**
 * SSE 流式问答：POST /api/chat，解析 event/data 帧并回调 handlers。
 * 事件顺序：start → citations → [image_citations] → [itinerary] → token×N → done / error
 */
export async function streamChat(query, sessionId, handlers = {}, agentRunId = '', retried = false) {
  const resp = await fetch('/api/chat', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, session_id: sessionId, agent_run_id: agentRunId }),
  })
  if (resp.status === 401 && !retried) {
    const refreshed = await fetch('/api/auth/refresh', { method: 'POST', credentials: 'same-origin' })
    if (refreshed.ok) return streamChat(query, sessionId, handlers, agentRunId, true)
  }
  if (!resp.ok || !resp.body) {
    let detail = resp.statusText
    try { detail = (await resp.json()).detail || detail } catch (e) { /* ignore */ }
    const err = new Error(detail)
    err.status = resp.status
    throw err
  }
  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    // SSE 帧以空行分隔
    let idx
    while ((idx = buffer.indexOf('\n\n')) >= 0) {
      const frame = buffer.slice(0, idx)
      buffer = buffer.slice(idx + 2)
      let event = 'message'
      const dataLines = []
      for (const line of frame.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
      }
      if (!dataLines.length) continue
      let data
      try { data = JSON.parse(dataLines.join('\n')) } catch (e) { continue }
      if (handlers[event]) handlers[event](data)
    }
  }
}
