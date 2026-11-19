<template>
  <div class="chat-layout">
    <!-- 会话侧栏 -->
    <aside class="sidebar card">
      <button style="width:100%" @click="newSession">＋ 新会话</button>
      <div class="session-list">
        <div v-for="s in sessions" :key="s.session_id"
             class="session-item" :class="{ active: s.session_id === sessionId }"
             @click="loadSession(s.session_id)">
          <div class="session-title">{{ s.title || '新会话' }}</div>
          <div class="muted">{{ s.msg_count }} 条 · {{ (s.last_at || '').slice(0, 16) }}</div>
          <button class="danger mini" @click.stop="removeSession(s.session_id)">删除</button>
        </div>
      </div>
    </aside>

    <!-- 对话主区 -->
    <section class="chat-main">
      <div class="messages card" ref="msgBox">
        <div v-if="!messages.length" class="muted" style="padding:30px;text-align:center">
          试试问：「三亚有哪些必去景点？」「帮我规划 3 天成都亲子行程」
        </div>
        <div v-for="(m, i) in messages" :key="i" class="msg" :class="m.role">
          <div class="bubble">
            <div v-if="m.status && m.typing" class="agent-status">⚙ {{ m.status }}</div>
            <div class="text">{{ m.content }}<span v-if="m.typing" class="cursor">▌</span></div>
            <div v-if="m.metrics" class="run-metrics">
              {{ m.metrics.mode === 'rag' ? 'RAG' : 'Agent' }} ·
              {{ m.metrics.rounds || 0 }} 轮 · {{ m.metrics.tool_calls || 0 }} 次工具 ·
              {{ m.metrics.trace?.usage?.total_tokens || 0 }} tokens
              <template v-if="m.metrics.fallback"> · 已降级</template>
            </div>
            <!-- 引用来源 -->
            <div v-if="m.citations && m.citations.length" class="citations">
              <span class="chip" v-for="(c, j) in m.citations" :key="j">
                📄 {{ c.file_title }}<template v-if="c.category === '视频'">（{{ c.start_time }}~{{ c.end_time }}）</template>
              </span>
            </div>
            <!-- 图片引用（多模态） -->
            <div v-if="m.image_citations && m.image_citations.length" class="img-citations">
              <figure v-for="(img, j) in m.image_citations" :key="j">
                <img :src="img.image_url" :alt="img.description" style="max-width:220px;border-radius:8px" />
                <figcaption class="muted">{{ img.description }}（{{ img.scenic_area }}）</figcaption>
              </figure>
            </div>
            <!-- 行程卡片 -->
            <div v-if="m.itinerary" class="itinerary">
              <div v-for="d in m.itinerary.days" :key="d.day" class="day-card">
                <div class="day-head">Day {{ d.day }} · {{ d.date_plan }}</div>
                <table>
                  <tr v-for="(slot, k) in d.time_slots" :key="k">
                    <td class="time">{{ slot.time }}</td>
                    <td><b>{{ slot.place }}</b> — {{ slot.activity }}</td>
                    <td class="muted">{{ slot.transport }} {{ slot.budget }}</td>
                  </tr>
                </table>
                <div class="muted" v-if="d.hotel">🏨 {{ d.hotel }}</div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div class="input-bar">
        <textarea v-model="input" :rows="2" placeholder="输入旅游问题…（Enter 发送 / Shift+Enter 换行）"
                  @keydown.enter.exact.prevent="send" :disabled="loading"></textarea>
        <button :disabled="loading || !input.trim()" @click="send">{{ loading ? '回答中…' : '发送' }}</button>
        <button v-if="loading && activeRunId" class="danger" @click="cancelRun">取消规划</button>
      </div>
    </section>
  </div>
</template>

<script setup>
import { ref, onMounted, nextTick } from 'vue'
import { api, streamChat } from '../api.js'

const sessionId = ref('')
const sessions = ref([])
const messages = ref([])
const input = ref('')
const loading = ref(false)
const msgBox = ref(null)
const activeRunId = ref('')

/** 等待 Vue 完成 DOM 更新后滚动到底部，确保新 token 可见。 */
function scrollBottom() { nextTick(() => { if (msgBox.value) msgBox.value.scrollTop = msgBox.value.scrollHeight }) }

/** 刷新当前用户可见的会话侧栏。 */
async function loadSessions() { sessions.value = await api.sessions() }

/** 切换会话并把持久化引用 JSON 恢复为渲染对象。 */
function loadSession(sid) {
  sessionId.value = sid
  messages.value = []
  api.history(sid).then(rows => {
    // 历史消息回放（含 citations JSON 反序列化）
    messages.value = rows.map(r => ({
      role: r.role === 'assistant' ? 'assistant' : 'user',
      content: r.content,
      citations: safeParse(r.citations),
    }))
    scrollBottom()
  })
}

/** 容忍旧数据中的空值或损坏 JSON，避免单条引用阻断历史回放。 */
function safeParse(s) { try { return s ? JSON.parse(s) : null } catch (e) { return null } }

/** 清空本地会话 ID，让下一次发送由后端创建新会话。 */
function newSession() { sessionId.value = ''; messages.value = [] }

/** 为当前活动规划发送取消请求；普通 RAG 没有运行 ID，按钮不会出现。 */
async function cancelRun() {
  if (!activeRunId.value) return
  try { await api.cancelAgentRun(activeRunId.value) } catch (e) { alert(e.message) }
}

/** 删除会话并同步侧栏；若删除当前会话则先回到新会话状态。 */
async function removeSession(sid) {
  try {
    await api.deleteSession(sid)
    if (sid === sessionId.value) newSession()
    await loadSessions()
  } catch (e) { alert(e.message) }
}

/** 建立 SSE 问答流，把各类事件增量合并到同一条助手消息。 */
async function send() {
  const q = input.value.trim()
  if (!q || loading.value) return
  input.value = ''
  loading.value = true
  messages.value.push({ role: 'user', content: q })
  const assistant = { role: 'assistant', content: '', typing: true, citations: null, itinerary: null, image_citations: null, status: '', metrics: null }
  messages.value.push(assistant)
  scrollBottom()

  try {
    await streamChat(q, sessionId.value, {
      start: (d) => { sessionId.value = d.session_id },
      citations: (d) => { assistant.citations = d.citations },
      image_citations: (d) => { assistant.image_citations = d.image_citations },
      itinerary: (d) => { assistant.itinerary = d.itinerary },
      status: (d) => {
        assistant.status = d.message || d.event || '处理中'
        if (d.run_id) activeRunId.value = d.run_id
        scrollBottom()
      },
      metrics: (d) => {
        assistant.metrics = d.metrics
        if (d.metrics?.mode && d.metrics.mode !== 'clarify') activeRunId.value = ''
      },
      token: (d) => { assistant.content += d.token; scrollBottom() },
      error: (d) => { assistant.content += `\n[错误] ${d.message}` },
    }, activeRunId.value)
  } catch (e) {
    assistant.content += `\n[请求失败] ${e.message}`
  } finally {
    assistant.typing = false
    loading.value = false
    scrollBottom()
    loadSessions()
  }
}

onMounted(loadSessions)
</script>

<style scoped>
.chat-layout { display: flex; gap: 14px; height: calc(100vh - 120px); }
.sidebar { width: 250px; flex-shrink: 0; display: flex; flex-direction: column; }
.session-list { overflow-y: auto; margin-top: 10px; flex: 1; }
.session-item { padding: 8px; border-radius: 8px; cursor: pointer; position: relative; border: 1px solid transparent; }
.session-item:hover { background: var(--panel2); }
.session-item.active { border-color: var(--accent); }
.session-title { font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; padding-right: 40px; }
.mini { padding: 2px 8px; font-size: 11px; position: absolute; right: 6px; top: 8px; }
.chat-main { flex: 1; display: flex; flex-direction: column; gap: 10px; }
.messages { flex: 1; overflow-y: auto; padding: 16px; }
.msg { margin-bottom: 14px; display: flex; }
.msg.user { justify-content: flex-end; }
.bubble {
  max-width: 82%; padding: 10px 14px; border-radius: 12px; line-height: 1.7;
  background: var(--panel2); white-space: pre-wrap;
}
.msg.user .bubble { background: var(--accent); color: #fff; }
.cursor { animation: blink 1s infinite; }
.agent-status { color: var(--accent2); font-size: 12px; margin-bottom: 6px; }
.run-metrics { color: var(--muted); font-size: 11px; margin-top: 8px; }
@keyframes blink { 50% { opacity: 0; } }
.citations { margin-top: 8px; }
.img-citations { margin-top: 8px; display: flex; gap: 10px; flex-wrap: wrap; }
.itinerary { margin-top: 10px; }
.day-card { border: 1px solid var(--border); border-radius: 8px; padding: 10px; margin-bottom: 8px; }
.day-head { font-weight: 600; color: var(--accent2); margin-bottom: 6px; }
.day-card table { width: 100%; border-collapse: collapse; }
.day-card td { padding: 3px 6px; vertical-align: top; font-size: 13px; }
.day-card td.time { color: var(--accent); width: 60px; }
.input-bar { display: flex; gap: 10px; }
.input-bar textarea { flex: 1; resize: none; }
</style>
