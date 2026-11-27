<template>
  <div class="chat-page">
    <button v-if="sidebarOpen" class="sidebar-scrim" aria-label="关闭会话栏" @click="sidebarOpen = false"></button>

    <aside class="sidebar" :class="{ open: sidebarOpen }">
      <div class="sidebar-head">
        <BrandMark compact />
        <button class="icon-button sidebar-close" aria-label="关闭会话栏" @click="sidebarOpen = false">
          <svg viewBox="0 0 24 24"><path d="m6 6 12 12M18 6 6 18" /></svg>
        </button>
      </div>

      <button class="new-journey" @click="newSession">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg>
        开启新旅程
      </button>

      <nav class="session-list" aria-label="历史会话">
        <section v-for="group in groupedSessions" :key="group.label" class="session-group">
          <h2>{{ group.label }}</h2>
          <div v-for="s in group.items" :key="s.session_id" class="session-item" role="button" tabindex="0"
               :class="{ active: s.session_id === sessionId }" @click="loadSession(s.session_id)" @keydown.enter="loadSession(s.session_id)">
            <svg class="session-icon" viewBox="0 0 24 24" aria-hidden="true">
              <path d="M5 17.5 3.5 21l4.1-1.7c1.3.6 2.8.9 4.4.9 5.2 0 9.5-3.7 9.5-8.3S17.2 3.6 12 3.6 2.5 7.3 2.5 11.9c0 2.2.9 4.1 2.5 5.6Z" />
            </svg>
            <span class="session-copy">
              <span class="session-title">{{ s.title || '新的旅程' }}</span>
              <span>{{ s.msg_count || 0 }} 条消息 · {{ formatSessionTime(s.last_at) }}</span>
            </span>
            <button class="delete-session" type="button" title="删除会话" aria-label="删除会话"
                    @click.stop="removeSession(s.session_id)">
              <svg viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3M7 7l1 13h8l1-13M10 11v5M14 11v5" /></svg>
            </button>
          </div>
        </section>
        <div v-if="!sessions.length" class="session-empty">还没有历史旅程</div>
      </nav>

      <div class="sidebar-user">
        <span class="user-avatar">{{ userInitial }}</span>
        <span class="user-copy"><strong>{{ me?.username || '旅行者' }}</strong><small>{{ me?.role === 'admin' ? '旅游运营管理员' : '普通用户' }}</small></span>
        <button class="icon-button" aria-label="退出登录" title="退出登录" @click="doLogout">
          <svg viewBox="0 0 24 24"><path d="M10 5H5v14h5M14 8l4 4-4 4M18 12H9" /></svg>
        </button>
      </div>
    </aside>

    <main class="chat-main">
      <header class="chat-header">
        <div class="chat-title-wrap">
          <button class="icon-button menu-button" aria-label="打开会话栏" @click="sidebarOpen = true">
            <svg viewBox="0 0 24 24"><path d="M4 7h16M4 12h16M4 17h16" /></svg>
          </button>
          <span class="title-mark" aria-hidden="true"></span>
          <div>
            <h1>{{ activeTitle }}</h1>
            <p>{{ loading ? '正在为你规划旅程' : 'AI 智能旅行规划' }}</p>
          </div>
        </div>
        <div class="header-actions">
          <router-link v-if="me?.role === 'admin'" to="/admin" class="icon-button" aria-label="知识库管理" title="知识库管理">
            <svg viewBox="0 0 24 24"><ellipse cx="12" cy="5" rx="7" ry="3" /><path d="M5 5v6c0 1.7 3.1 3 7 3s7-1.3 7-3V5M5 11v6c0 1.7 3.1 3 7 3s7-1.3 7-3v-6" /></svg>
          </router-link>
          <button class="icon-button" aria-label="新建会话" title="新建会话" @click="newSession">
            <svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14" /></svg>
          </button>
        </div>
      </header>

      <section ref="msgBox" class="conversation" aria-live="polite">
        <div v-if="!messages.length" class="empty-state">
          <div class="empty-overline">YOUR NEXT JOURNEY</div>
          <span class="empty-sun" aria-hidden="true"></span>
          <h2>今天想去哪里？</h2>
          <p>告诉我目的地、时间和预算，我会结合旅行资料为你整理一份更可靠的计划。</p>
          <div class="prompt-grid">
            <button v-for="item in quickPrompts" :key="item.title" @click="sendPreset(item.prompt)">
              <span class="prompt-index">{{ item.index }}</span>
              <span><strong>{{ item.title }}</strong><small>{{ item.caption }}</small></span>
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 5 7 7-7 7" /></svg>
            </button>
          </div>
        </div>

        <div v-else class="message-stream">
          <article v-for="(m, i) in messages" :key="i" class="message" :class="m.role">
            <div v-if="m.role === 'user'" class="user-message">{{ m.content }}</div>

            <div v-else class="assistant-message">
              <div class="assistant-avatar" aria-hidden="true"><span></span></div>
              <div class="assistant-content">
                <div v-if="m.status && m.typing" class="agent-status">
                  <span class="status-pulse"></span>{{ m.status }}
                </div>
                <ul v-if="m.steps?.length" class="agent-steps" aria-label="思考过程">
                  <li v-for="(s, k) in m.steps" :key="k">{{ s }}</li>
                </ul>
                <div class="markdown-body" v-html="renderMarkdown(m.content)"></div>
                <span v-if="m.typing" class="cursor"></span>

                <div v-if="m.itinerary?.days?.length" class="itinerary">
                  <article v-for="d in m.itinerary.days" :key="d.day" class="itinerary-day">
                    <header class="day-heading">
                      <span>DAY {{ String(d.day).padStart(2, '0') }}</span>
                      <h3>{{ d.date_plan || `第 ${d.day} 天` }}</h3>
                      <i aria-hidden="true"></i>
                    </header>
                    <div class="day-slots">
                      <div v-for="(slot, k) in d.time_slots" :key="k" class="time-slot">
                        <time>{{ slot.time }}</time>
                        <div><strong>{{ slot.place }}</strong><p>{{ slot.activity }}</p></div>
                        <small>{{ [slot.transport, slot.budget].filter(Boolean).join(' · ') }}</small>
                      </div>
                    </div>
                    <p v-if="d.hotel" class="hotel-line"><span>住宿</span>{{ d.hotel }}</p>
                  </article>
                </div>

                <div v-if="m.image_citations?.length" class="image-citations">
                  <figure v-for="(img, j) in m.image_citations" :key="j">
                    <img :src="img.image_url" :alt="img.description || img.scenic_area" loading="lazy" />
                    <figcaption><strong>{{ img.scenic_area || '旅行图片' }}</strong><span>{{ img.description }}</span></figcaption>
                  </figure>
                </div>

                <details v-if="m.citations?.length" class="source-details">
                  <summary>SOURCES · {{ m.citations.length }}<span>查看参考资料</span></summary>
                  <ol>
                    <li v-for="(c, j) in m.citations" :key="j">
                      <span>{{ String(j + 1).padStart(2, '0') }}</span>
                      <div><strong>{{ c.file_title }}</strong><small v-if="c.category === '视频'">{{ c.start_time }}～{{ c.end_time }}</small></div>
                    </li>
                  </ol>
                </details>

                <details v-if="m.metrics" class="metrics-details">
                  <summary>运行详情</summary>
                  <p>{{ m.metrics.mode === 'rag' ? 'RAG' : 'Agent' }} · {{ m.metrics.rounds || 0 }} 轮 · {{ m.metrics.tool_calls || 0 }} 次工具 · {{ m.metrics.trace?.usage?.total_tokens || 0 }} tokens<span v-if="m.metrics.fallback"> · 已降级</span></p>
                </details>

                <div v-if="!m.typing && m.content" class="message-actions">
                  <button @click="copyAnswer(m.content)">
                    <svg viewBox="0 0 24 24"><rect x="8" y="8" width="11" height="11" rx="2" /><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3" /></svg>复制
                  </button>
                  <button :disabled="loading" @click="regenerate(i)">
                    <svg viewBox="0 0 24 24"><path d="M20 7v5h-5M4 17v-5h5M6.1 8.2A7 7 0 0 1 18.8 9M5.2 15A7 7 0 0 0 18 15.8" /></svg>重新生成
                  </button>
                </div>
              </div>
            </div>
          </article>
        </div>
      </section>

      <footer class="composer-area">
        <div class="composer" :class="{ busy: loading }">
          <textarea ref="inputBox" v-model="input" rows="1" placeholder="告诉我目的地、时间和预算…"
                    :disabled="loading" @input="resizeInput" @keydown.enter.exact.prevent="send"></textarea>
          <button v-if="loading && activeRunId" class="cancel-button" @click="cancelRun">停止</button>
          <button v-else class="send-button" :disabled="loading || !input.trim()" aria-label="发送" @click="send">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12 14-7-4.5 14-3-5.5L5 12Zm6.5 1.5L19 5" /></svg>
          </button>
        </div>
        <p>Enter 发送 · Shift + Enter 换行 · AI 生成内容请核实重要信息</p>
      </footer>
    </main>
  </div>
</template>

<script setup>
import { computed, inject, nextTick, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import BrandMark from '../components/BrandMark.vue'
import { api, streamChat } from '../api.js'

const me = inject('me')
const doLogout = inject('doLogout')
const router = useRouter()
const sessionId = ref('')
const sessions = ref([])
const messages = ref([])
const input = ref('')
const loading = ref(false)
const msgBox = ref(null)
const inputBox = ref(null)
const activeRunId = ref('')
const sidebarOpen = ref(false)

const quickPrompts = [
  { index: '01', title: '规划三日游', caption: '目的地、节奏与路线', prompt: '帮我规划一个三日游' },
  { index: '02', title: '周末短途', caption: '轻松出发，不过度赶路', prompt: '这周末从南宁出发，安排个两天短途' },
  { index: '03', title: '亲子旅行', caption: '兼顾孩子与大人的体验', prompt: '1月1日带 1 个孩子出发玩三天，安排行程' },
  { index: '04', title: '按预算推荐', caption: '按预算选目的地再排行程', prompt: '两个人预算 6000 元，帮我推荐个目的地并安排行程' },
]

const userInitial = computed(() => (me?.value?.username || '旅').slice(0, 1).toUpperCase())
const activeTitle = computed(() => sessions.value.find(s => s.session_id === sessionId.value)?.title || '新的旅程')

/** 按今天、昨天、7 天内和更早分组，减少长会话列表的视觉噪声。 */
const groupedSessions = computed(() => {
  const groups = { 今天: [], 昨天: [], '7天内': [], 更早: [] }
  const today = new Date(); today.setHours(0, 0, 0, 0)
  for (const session of sessions.value) {
    const date = parseDate(session.last_at)
    const day = new Date(date); day.setHours(0, 0, 0, 0)
    const diff = Math.floor((today - day) / 86400000)
    if (diff <= 0) groups.今天.push(session)
    else if (diff === 1) groups.昨天.push(session)
    else if (diff <= 7) groups['7天内'].push(session)
    else groups.更早.push(session)
  }
  return Object.entries(groups).filter(([, items]) => items.length).map(([label, items]) => ({ label, items }))
})

marked.use({ gfm: true, breaks: true })

/** 将模型 Markdown 转成安全 HTML，过滤脚本、事件属性和危险协议。 */
function renderMarkdown(content) { return DOMPurify.sanitize(marked.parse(content || '')) }

/** 兼容后端不带时区的时间字符串，并对无效时间提供稳定回退。 */
function parseDate(value) {
  const parsed = value ? new Date(value) : new Date(0)
  return Number.isNaN(parsed.getTime()) ? new Date(0) : parsed
}

/** 会话列表只显示时间或月日，完整日期留给浏览器历史数据。 */
function formatSessionTime(value) {
  const date = parseDate(value)
  if (date.getTime() === 0) return '刚刚'
  const now = new Date()
  return date.toDateString() === now.toDateString()
    ? date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
    : date.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' })
}

/** 在 Vue 完成渲染后滚到最新消息，避免流式 token 出现在可视区外。 */
function scrollBottom() { nextTick(() => { if (msgBox.value) msgBox.value.scrollTop = msgBox.value.scrollHeight }) }

/** 根据内容自动调整输入框高度，并把最大高度限制在适合对话的范围。 */
function resizeInput() {
  const el = inputBox.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 150)}px`
}

/** 刷新当前登录用户可见的会话，401 时返回登录页。 */
async function loadSessions() {
  try { sessions.value = await api.sessions() }
  catch (e) { if (e.status === 401) await router.push('/login'); else console.error(e) }
}

/** 切换会话并恢复已持久化的 Markdown 内容与引用。 */
async function loadSession(sid) {
  sessionId.value = sid
  messages.value = []
  sidebarOpen.value = false
  try {
    const rows = await api.history(sid)
    messages.value = rows.map(row => ({
      role: row.role === 'assistant' ? 'assistant' : 'user',
      content: row.content,
      citations: safeParse(row.citations),
    }))
    scrollBottom()
  } catch (e) {
    if (e.status === 401) await router.push('/login')
    else alert(e.message)
  }
}

/** 容忍历史数据中的空值和损坏 JSON，避免一条旧引用阻断整个会话。 */
function safeParse(value) { try { return value ? JSON.parse(value) : null } catch { return null } }

/** 清空当前会话状态，下一次发送时由后端创建新的用户会话。 */
function newSession() {
  if (loading.value) return
  sessionId.value = ''
  messages.value = []
  sidebarOpen.value = false
  nextTick(() => inputBox.value?.focus())
}

/** 删除前明确确认目标，成功后同步当前会话和侧栏列表。 */
async function removeSession(sid) {
  if (!confirm('删除这段对话？删除后无法恢复。')) return
  try {
    await api.deleteSession(sid)
    if (sid === sessionId.value) newSession()
    await loadSessions()
  } catch (e) { alert(e.message) }
}

/** 对当前 Agent 运行发出协作式取消；普通 RAG 不展示停止按钮。 */
async function cancelRun() {
  if (!activeRunId.value) return
  try { await api.cancelAgentRun(activeRunId.value) }
  catch (e) { alert(e.message) }
}

/** 点击空状态建议后直接发起问题，减少一次额外输入操作。 */
function sendPreset(prompt) { input.value = prompt; send() }

/** 工具名到用户可读动作的映射，供思考过程时间线展示。 */
const TOOL_LABELS = {
  search_kb: '检索知识库',
  web_search: '联网搜索',
  get_weather: '查询天气',
  plan_itinerary: '合成行程草案',
}

/** 把后端阶段事件翻译成一行过程记录；轮次/心跳类事件不进时间线。 */
function formatStep(data) {
  if (data.event === 'tool_started') {
    const label = TOOL_LABELS[data.tool] || data.tool
    let detail = ''
    try {
      const args = JSON.parse(data.arguments || '{}')
      detail = String(args.query || args.city || '').slice(0, 40)
    } catch { /* 参数不是合法 JSON 时只显示工具名 */ }
    return detail ? `${label}：${detail}` : label
  }
  return null
}

/** 复制纯 Markdown 原文，便于用户继续编辑或粘贴到 Typora。 */
async function copyAnswer(content) {
  try { await navigator.clipboard.writeText(content) }
  catch { alert('复制失败，请手动选择文本') }
}

/** 找到该回答之前最近的用户问题，并复用正常发送链路重新生成。 */
function regenerate(index) {
  if (loading.value) return
  for (let i = index - 1; i >= 0; i -= 1) {
    if (messages.value[i].role === 'user') {
      input.value = messages.value[i].content
      send()
      return
    }
  }
}

/** HTTP/SSE 建连失败只展示稳定文案，服务端 detail 仅用于后端日志排障。 */
function publicRequestError(error) {
  if (error?.status === 401) return '登录状态已失效，请重新登录。'
  if (error?.status === 403) return '请求未通过安全校验，请刷新页面后重试。'
  if (error?.status === 429) return '服务请求较多，请稍后重试。'
  if (error?.status >= 400) return '服务暂时不可用，请稍后重试。'
  return '网络连接异常，请检查网络后重试。'
}

/** 建立 SSE 问答流，并将状态、证据、行程、指标和 token 合并进同一回答。 */
async function send() {
  const query = input.value.trim()
  if (!query || loading.value) return
  input.value = ''
  loading.value = true
  activeRunId.value = ''
  messages.value.push({ role: 'user', content: query })
  const assistant = { role: 'assistant', content: '', typing: true, citations: null, itinerary: null, image_citations: null, status: '', steps: [], metrics: null }
  messages.value.push(assistant)
  nextTick(() => { if (inputBox.value) inputBox.value.style.height = 'auto' })
  scrollBottom()

  try {
    await streamChat(query, sessionId.value, {
      start: data => {
        sessionId.value = data.session_id
        // 后端已在 start 前落库用户消息；立即刷新侧栏，不等待 AI 全部生成完成。
        void loadSessions()
      },
      citations: data => { assistant.citations = data.citations },
      image_citations: data => { assistant.image_citations = data.image_citations },
      itinerary: data => { assistant.itinerary = data.itinerary },
      status: data => {
        assistant.status = data.message || data.event || '正在整理旅程'
        const step = formatStep(data)
        if (step) assistant.steps.push(step)
        if (data.run_id) activeRunId.value = data.run_id
        scrollBottom()
      },
      metrics: data => {
        assistant.metrics = data.metrics
        if (data.metrics?.mode && data.metrics.mode !== 'clarify') activeRunId.value = ''
      },
      token: data => { assistant.content += data.token; scrollBottom() },
      error: data => {
        const message = data?.message || '服务暂时不可用，请稍后重试。'
        const errorId = data?.error_id ? `（错误编号：${data.error_id}）` : ''
        assistant.content += `\n\n> 请求遇到问题：${message}${errorId}`
      },
    }, activeRunId.value)
  } catch (e) {
    assistant.content += `\n\n> 请求失败：${publicRequestError(e)}`
  } finally {
    assistant.typing = false
    loading.value = false
    activeRunId.value = ''
    scrollBottom()
    await loadSessions()
  }
}

onMounted(loadSessions)
</script>

<style scoped>
.chat-page { display: grid; grid-template-columns: 258px minmax(0, 1fr); width: 100%; height: 100vh; overflow: hidden; background: var(--canvas); }
.sidebar { position: relative; z-index: 20; display: flex; min-width: 0; flex-direction: column; border-right: 1px solid var(--border); background: #f4f5f2; }
.sidebar-head { display: flex; height: 74px; align-items: center; justify-content: space-between; padding: 0 22px; }
.sidebar-close { display: none; }
.new-journey { display: flex; min-height: 46px; align-items: center; justify-content: center; gap: 9px; margin: 10px 17px 20px; border: 1px solid #d7dad6; border-radius: 8px; background: rgba(255,255,255,.75); color: var(--ink); font-weight: 600; transition: border-color .18s ease, background .18s ease, transform .18s ease; }
.new-journey:hover { border-color: #bfc9c5; background: white; transform: translateY(-1px); }
.new-journey svg { width: 17px; fill: none; stroke: currentColor; stroke-width: 1.6; }
.session-list { flex: 1; overflow-y: auto; padding: 0 11px 18px; }
.session-group { margin-bottom: 23px; }
.session-group h2 { margin: 0 10px 8px; color: var(--muted); font-size: 11px; font-weight: 600; letter-spacing: .08em; }
.session-item { position: relative; display: grid; width: 100%; grid-template-columns: 19px minmax(0,1fr) 24px; align-items: center; gap: 8px; padding: 9px 8px; border-radius: 7px; background: transparent; color: var(--text); text-align: left; transition: background .16s ease; }
.session-item:hover { background: rgba(221, 234, 239, .48); }
.session-item.active { background: var(--mist-blue); color: var(--ink); }
.session-icon { width: 17px; fill: none; stroke: var(--muted); stroke-width: 1.55; }
.session-copy { display: block; min-width: 0; }
.session-copy > span { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.session-title { color: inherit; font-size: 13px; font-weight: 520; }
.session-copy > span:last-child { margin-top: 1px; color: var(--muted-light); font-size: 10px; }
.delete-session { display: grid; width: 24px; height: 24px; place-items: center; border-radius: 5px; color: var(--muted); opacity: 0; transition: opacity .16s ease, background .16s ease, color .16s ease; }
.session-item:hover .delete-session, .delete-session:focus { opacity: 1; }
.delete-session:hover { background: var(--danger-soft); color: var(--danger); }
.delete-session svg { width: 14px; fill: none; stroke: currentColor; stroke-width: 1.6; }
.session-empty { padding: 44px 12px; color: var(--muted-light); font-size: 12px; text-align: center; }
.sidebar-user { display: grid; grid-template-columns: 38px minmax(0,1fr) 38px; align-items: center; gap: 10px; min-height: 76px; border-top: 1px solid var(--border); padding: 12px 16px; }
.user-avatar { display: grid; width: 38px; height: 38px; place-items: center; border-radius: 50%; background: linear-gradient(145deg, #d8e8e7, #e9dfc7); color: var(--deep-teal); font-weight: 700; }
.user-copy { min-width: 0; }
.user-copy strong, .user-copy small { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.user-copy strong { color: var(--ink); font-size: 12px; }
.user-copy small { color: var(--muted); font-size: 10px; }
.sidebar-scrim { display: none; }

.chat-main { display: grid; min-width: 0; height: 100vh; grid-template-rows: 68px minmax(0, 1fr) auto; background: var(--surface); }
.chat-header { display: flex; align-items: center; justify-content: space-between; border-bottom: 1px solid var(--border); padding: 0 26px; background: rgba(255,255,255,.88); backdrop-filter: blur(12px); }
.chat-title-wrap { display: flex; min-width: 0; align-items: center; gap: 12px; }
.title-mark { width: 5px; height: 5px; border-radius: 50%; background: var(--sand); box-shadow: 0 0 0 4px rgba(200,172,122,.12); }
.chat-title-wrap h1 { overflow: hidden; max-width: min(50vw, 520px); color: var(--ink); font-size: 16px; font-weight: 650; text-overflow: ellipsis; white-space: nowrap; }
.chat-title-wrap p { color: var(--muted-light); font-size: 10px; letter-spacing: .05em; }
.menu-button { display: none; }
.header-actions { display: flex; gap: 4px; }

.conversation { overflow-y: auto; scroll-behavior: smooth; }
.empty-state { display: flex; width: min(860px, calc(100% - 48px)); min-height: 100%; flex-direction: column; align-items: center; justify-content: center; margin: auto; padding: 70px 0 90px; text-align: center; }
.empty-overline { color: var(--muted); font-size: 10px; font-weight: 650; letter-spacing: .35em; }
.empty-sun { width: 28px; height: 28px; margin: 24px 0 18px; border-radius: 50%; background: var(--sand); opacity: .58; box-shadow: 0 18px 36px rgba(200,172,122,.16); }
.empty-state h2 { color: var(--ink); font-family: var(--font-display); font-size: clamp(31px, 4vw, 46px); font-weight: 580; letter-spacing: -.035em; }
.empty-state > p { max-width: 580px; margin-top: 12px; color: var(--muted); font-size: 14px; }
.prompt-grid { display: grid; width: 100%; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin-top: 42px; }
.prompt-grid button { display: grid; grid-template-columns: 34px minmax(0,1fr) 20px; align-items: center; gap: 11px; min-height: 74px; border: 1px solid var(--border); border-radius: 9px; padding: 13px 15px; background: white; color: var(--ink); text-align: left; transition: border-color .18s ease, box-shadow .18s ease, transform .18s ease; }
.prompt-grid button:hover { border-color: #cfd6d2; box-shadow: var(--shadow-soft); transform: translateY(-2px); }
.prompt-index { color: var(--sand); font-family: Georgia, serif; font-size: 14px; }
.prompt-grid strong, .prompt-grid small { display: block; }
.prompt-grid strong { font-size: 13px; font-weight: 650; }
.prompt-grid small { margin-top: 2px; color: var(--muted); font-size: 10px; }
.prompt-grid svg { width: 17px; fill: none; stroke: var(--muted); stroke-width: 1.5; }

.message-stream { width: min(100%, 940px); margin: 0 auto; padding: 36px 34px 90px; }
.message { margin-bottom: 34px; }
.message.user { display: flex; justify-content: flex-end; }
.user-message { max-width: min(76%, 680px); border-radius: 14px 14px 4px 14px; padding: 11px 15px; background: var(--surface-blue); color: var(--ink); line-height: 1.75; white-space: pre-wrap; }
.assistant-message { display: grid; grid-template-columns: 34px minmax(0, 1fr); gap: 16px; }
.assistant-avatar { display: grid; width: 31px; height: 31px; place-items: center; border: 1px solid var(--border); border-radius: 50%; background: var(--canvas); }
.assistant-avatar span { position: relative; width: 15px; height: 7px; border-bottom: 1.5px solid var(--deep-teal); border-radius: 50%; transform: rotate(-5deg); }
.assistant-avatar span::after { position: absolute; right: 1px; bottom: 0; width: 5px; height: 5px; border-radius: 50%; background: var(--sand); content: ''; opacity: .75; }
.assistant-content { min-width: 0; }
.agent-status { display: flex; align-items: center; gap: 7px; margin-bottom: 9px; color: var(--muted); font-size: 11px; }
.status-pulse { width: 6px; height: 6px; border-radius: 50%; background: var(--sand); animation: pulse 1.4s ease-in-out infinite; }
.agent-steps { margin: 0 0 10px; padding: 2px 0 2px 14px; border-left: 2px solid var(--border); list-style: none; }
.agent-steps li { position: relative; margin: 5px 0; color: var(--muted-light); font-size: 11px; line-height: 1.5; }
.agent-steps li::before { position: absolute; left: -14px; top: .55em; width: 5px; height: 5px; border-radius: 50%; background: var(--sand); opacity: .75; content: ''; }
.markdown-body { color: var(--text); font-size: 15px; line-height: 1.85; overflow-wrap: anywhere; }
.markdown-body :deep(p) { margin: 0 0 .9em; }
.markdown-body :deep(p:last-child) { margin-bottom: 0; }
.markdown-body :deep(h1), .markdown-body :deep(h2), .markdown-body :deep(h3), .markdown-body :deep(h4) { margin: 1.55em 0 .6em; color: var(--ink); font-family: var(--font-display); line-height: 1.35; }
.markdown-body :deep(h1) { font-size: 1.55em; }
.markdown-body :deep(h2) { font-size: 1.35em; }
.markdown-body :deep(h3) { font-size: 1.16em; }
.markdown-body :deep(ul), .markdown-body :deep(ol) { margin: .55em 0 1em; padding-left: 1.6em; }
.markdown-body :deep(li) { margin: .35em 0; padding-left: .15em; }
.markdown-body :deep(blockquote) { margin: 1em 0; border-left: 2px solid var(--sand); padding: .55em 1em; background: #faf9f6; color: var(--muted); }
.markdown-body :deep(code) { border: 1px solid var(--border); border-radius: 4px; padding: .12em .35em; background: #f4f5f2; color: #5a4b43; font-family: Consolas, "Courier New", monospace; font-size: .88em; }
.markdown-body :deep(pre) { overflow-x: auto; margin: 1em 0; border: 1px solid #dce0dc; border-radius: 8px; padding: 1em; background: #26302f; color: #eef2ef; }
.markdown-body :deep(pre code) { border: 0; padding: 0; background: transparent; color: inherit; }
.markdown-body :deep(table) { display: block; width: 100%; overflow-x: auto; margin: 1em 0; border-collapse: collapse; }
.markdown-body :deep(th), .markdown-body :deep(td) { border: 1px solid var(--border); padding: .55em .75em; text-align: left; }
.markdown-body :deep(th) { background: var(--surface-soft); color: var(--ink); }
.markdown-body :deep(a) { border-bottom: 1px solid rgba(49,91,87,.3); color: var(--deep-teal); }
.markdown-body :deep(img) { max-width: 100%; border-radius: 8px; }
.markdown-body :deep(hr) { border: 0; border-top: 1px solid var(--border); margin: 1.4em 0; }
.cursor { display: inline-block; width: 2px; height: 1em; margin-left: 3px; background: var(--deep-teal); vertical-align: text-bottom; animation: blink 1s infinite; }

.itinerary { position: relative; margin: 32px 0 18px; }
.itinerary::before { position: absolute; top: 15px; bottom: 24px; left: 4px; width: 1px; background: #e1ded7; content: ''; }
.itinerary-day { position: relative; padding: 0 0 30px 31px; }
.itinerary-day::before { position: absolute; top: 12px; left: 0; width: 8px; height: 8px; border: 2px solid var(--surface); border-radius: 50%; background: var(--sand); box-shadow: 0 0 0 1px var(--sand); content: ''; }
.day-heading { display: flex; align-items: center; gap: 14px; margin-bottom: 15px; }
.day-heading span { color: var(--deep-teal); font-size: 9px; font-weight: 700; letter-spacing: .32em; }
.day-heading h3 { color: var(--ink); font-family: var(--font-display); font-size: 20px; font-weight: 600; }
.day-heading i { width: 44px; height: 1px; background: #d8d9d4; }
.day-slots { display: grid; gap: 10px; }
.time-slot { display: grid; grid-template-columns: 82px minmax(0,1fr) auto; align-items: start; gap: 14px; border-bottom: 1px solid #eff0ed; padding-bottom: 10px; }
.time-slot time { color: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
.time-slot strong { color: var(--ink); font-size: 13px; }
.time-slot p { margin-top: 2px; color: var(--muted); font-size: 12px; }
.time-slot small { color: var(--muted-light); font-size: 10px; text-align: right; }
.hotel-line { display: flex; gap: 10px; margin-top: 11px; color: var(--muted); font-size: 11px; }
.hotel-line span { color: var(--sand); font-weight: 700; }
.image-citations { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin: 22px 0; }
.image-citations figure { overflow: hidden; }
.image-citations img { width: 100%; height: 128px; border-radius: 7px; object-fit: cover; filter: saturate(.82) contrast(.96); }
.image-citations figcaption { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; margin-top: 6px; }
.image-citations strong { color: var(--ink); font-size: 11px; }
.image-citations span { overflow: hidden; color: var(--muted); font-size: 9px; text-overflow: ellipsis; white-space: nowrap; }
.source-details, .metrics-details { margin-top: 16px; }
.source-details summary, .metrics-details summary { width: fit-content; cursor: pointer; list-style: none; color: var(--ink); font-size: 10px; font-weight: 700; letter-spacing: .22em; }
.source-details summary::-webkit-details-marker, .metrics-details summary::-webkit-details-marker { display: none; }
.source-details summary span { margin-left: 10px; color: var(--muted-light); font-weight: 400; letter-spacing: 0; }
.source-details ol { display: grid; gap: 8px; margin-top: 12px; list-style: none; }
.source-details li { display: grid; grid-template-columns: 26px minmax(0,1fr); gap: 8px; border-left: 1px solid var(--border); padding-left: 12px; }
.source-details li > span { color: var(--sand); font-family: Georgia, serif; font-size: 11px; }
.source-details strong, .source-details small { display: block; }
.source-details strong { color: var(--text); font-size: 11px; font-weight: 500; }
.source-details small { color: var(--muted); font-size: 9px; }
.metrics-details summary { color: var(--muted-light); letter-spacing: .08em; }
.metrics-details p { margin-top: 7px; color: var(--muted-light); font-size: 10px; }
.message-actions { display: flex; gap: 7px; margin-top: 20px; opacity: .58; transition: opacity .18s ease; }
.assistant-message:hover .message-actions { opacity: 1; }
.message-actions button { display: inline-flex; align-items: center; gap: 5px; border-radius: 6px; padding: 5px 7px; background: transparent; color: var(--muted); font-size: 10px; }
.message-actions button:hover { background: var(--surface-soft); color: var(--ink); }
.message-actions svg { width: 14px; fill: none; stroke: currentColor; stroke-width: 1.5; }

.composer-area { position: relative; z-index: 5; padding: 12px 28px 14px; background: linear-gradient(to top, white 72%, rgba(255,255,255,.88), transparent); }
.composer { display: flex; width: min(100%, 940px); min-height: 58px; align-items: flex-end; gap: 10px; margin: 0 auto; border: 1px solid #d7dbd7; border-radius: 13px; padding: 8px 9px 8px 17px; background: white; box-shadow: var(--shadow-float); transition: border-color .18s ease, box-shadow .18s ease; }
.composer:focus-within { border-color: #b8c7c3; box-shadow: 0 14px 38px rgba(32,42,41,.12); }
.composer textarea { min-height: 40px; max-height: 150px; resize: none; border: 0; padding: 9px 0 7px; box-shadow: none; line-height: 1.55; }
.composer textarea:focus { box-shadow: none; }
.send-button { display: grid; width: 40px; height: 40px; flex: 0 0 40px; place-items: center; border-radius: 10px; background: var(--deep-teal); color: white; transition: background .18s ease, transform .18s ease; }
.send-button:hover:not(:disabled) { background: var(--deep-teal-hover); transform: translateY(-1px); }
.send-button svg { width: 20px; fill: none; stroke: currentColor; stroke-width: 1.65; stroke-linecap: round; stroke-linejoin: round; }
.cancel-button { height: 40px; border-radius: 8px; padding: 0 14px; background: var(--danger-soft); color: var(--danger); font-size: 12px; }
.composer-area > p { margin-top: 7px; color: var(--muted-light); font-size: 9px; text-align: center; }

@keyframes blink { 50% { opacity: 0; } }
@keyframes pulse { 50% { opacity: .35; transform: scale(.78); } }

@media (max-width: 900px) {
  .chat-page { grid-template-columns: 1fr; }
  .sidebar { position: fixed; top: 0; bottom: 0; left: 0; width: min(310px, 86vw); transform: translateX(-102%); box-shadow: var(--shadow-float); transition: transform .24s ease; }
  .sidebar.open { transform: translateX(0); }
  .sidebar-close, .menu-button { display: grid; }
  .sidebar-scrim { position: fixed; z-index: 15; display: block; inset: 0; background: rgba(32,42,41,.24); backdrop-filter: blur(2px); }
  .title-mark { display: none; }
  .chat-header { padding: 0 15px; }
  .message-stream { padding-right: 22px; padding-left: 22px; }
}
@media (max-width: 620px) {
  .chat-main { grid-template-rows: 62px minmax(0,1fr) auto; }
  .chat-title-wrap p { display: none; }
  .chat-title-wrap h1 { max-width: 52vw; font-size: 14px; }
  .empty-state { width: calc(100% - 32px); padding-top: 45px; justify-content: flex-start; }
  .empty-state h2 { font-size: 32px; }
  .prompt-grid { grid-template-columns: 1fr; margin-top: 30px; }
  .message-stream { padding: 26px 16px 72px; }
  .user-message { max-width: 88%; }
  .assistant-message { grid-template-columns: 28px minmax(0,1fr); gap: 10px; }
  .assistant-avatar { width: 27px; height: 27px; }
  .markdown-body { font-size: 14px; }
  .time-slot { grid-template-columns: 66px minmax(0,1fr); }
  .time-slot small { grid-column: 2; text-align: left; }
  .composer-area { padding: 9px 10px 10px; }
  .composer-area > p { display: none; }
  .composer { min-height: 54px; border-radius: 11px; padding-left: 13px; }
}
</style>
