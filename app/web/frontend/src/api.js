// API 封装：同源 fetch（cookie 由浏览器自动携带，httpOnly 方案前端无需管 token）
// 401 时自动走 /api/auth/refresh 换发新 access 后重放一次（对应 5.5-3 拦截器设计）

async function request(url, options = {}, retried = false) {
  const resp = await fetch(url, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  })
  if (resp.status === 401 && !retried && !url.startsWith('/api/auth/')) {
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
  get: (url) => request(url),
  post: (url, body) => request(url, { method: 'POST', body: JSON.stringify(body || {}) }),
  del: (url) => request(url, { method: 'DELETE' }),

  // ---- 认证 ----
  login: (username, password) => request('/api/auth/login', { method: 'POST', body: JSON.stringify({ username, password }) }),
  register: (username, password, role = 'user') => request('/api/auth/register', { method: 'POST', body: JSON.stringify({ username, password, role }) }),
  logout: () => request('/api/auth/logout', { method: 'POST' }),
  me: () => request('/api/auth/me').catch(() => null),

  // ---- 会话 ----
  sessions: () => request('/api/sessions'),
  history: (sid) => request(`/api/sessions/${sid}/history`),
  deleteSession: (sid) => request(`/api/sessions/${sid}`, { method: 'DELETE' }),
  recommend: (sid) => request(`/api/recommend?session_id=${encodeURIComponent(sid)}`),

  // ---- 管理 ----
  kbDocs: () => request('/api/admin/kb/docs'),
  kbMissing: () => request('/api/admin/kb/missing'),
  kbDeleteDoc: (title) => request(`/api/admin/kb/docs/${encodeURIComponent(title)}`, { method: 'DELETE' }),
  adminTasks: () => request('/api/admin/tasks'),
  startImport: (rebuild) => request('/api/import', { method: 'POST', body: JSON.stringify({ rebuild }) }),
  importStatus: (taskId) => request(`/api/import/${taskId}`),
  kbStatus: () => request('/api/kb/status'),
}

/**
 * SSE 流式问答：POST /api/chat，解析 event/data 帧并回调 handlers。
 * 事件顺序：start → citations → [image_citations] → [itinerary] → token×N → done / error
 */
export async function streamChat(query, sessionId, handlers = {}) {
  const resp = await fetch('/api/chat', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, session_id: sessionId }),
  })
  if (!resp.ok || !resp.body) {
    let detail = resp.statusText
    try { detail = (await resp.json()).detail || detail } catch (e) { /* ignore */ }
    throw new Error(detail)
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
