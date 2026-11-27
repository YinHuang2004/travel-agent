<template>
  <div class="admin-page">
    <header class="admin-header">
      <BrandMark compact />
      <div class="admin-nav">
        <router-link to="/" class="secondary-button">返回对话</router-link>
        <span class="admin-user">{{ me?.username || '管理员' }}</span>
        <button class="icon-button" aria-label="退出登录" title="退出登录" @click="doLogout">
          <svg viewBox="0 0 24 24"><path d="M10 5H5v14h5M14 8l4 4-4 4M18 12H9" /></svg>
        </button>
      </div>
    </header>

    <main class="admin-content">
      <section class="page-intro">
        <p>KNOWLEDGE OPERATIONS</p>
        <h1>知识库管理</h1>
        <span>维护旅行资料、查看导入状态，并确保 Agent 使用最新证据。</span>
      </section>

      <div class="toolbar card">
        <div>
          <strong>数据导入</strong>
          <span v-if="kbChunks !== null">当前知识库共 {{ kbChunks }} 个切片</span>
        </div>
        <div class="toolbar-actions">
          <button class="secondary-button" :disabled="busy" @click="doImport(false)">增量导入</button>
          <button class="primary-button" :disabled="busy" @click="doImport(true)">全量重建</button>
        </div>
        <p v-if="taskNote" class="task-note">{{ taskNote }}</p>
      </div>

      <div class="admin-grid">
        <section class="card data-card">
          <header><div><p>DOCUMENTS</p><h2>知识库文档</h2></div><span>{{ docs.length }} 份</span></header>
          <div class="table-wrap">
            <table>
              <thead><tr><th>文件</th><th>切片</th><th>状态</th><th>更新时间</th><th></th></tr></thead>
              <tbody>
                <tr v-for="document in docs" :key="document.file_title">
                  <td>{{ document.file_title }}</td>
                  <td>{{ document.chunk_count }}</td>
                  <td><span class="status-tag" :class="document.status === 'missing' ? 'warn' : 'ok'">{{ document.status }}</span></td>
                  <td class="muted">{{ (document.updated_at || '').slice(0, 19) }}</td>
                  <td><button class="delete-link" @click="removeDoc(document.file_title)">删除</button></td>
                </tr>
                <tr v-if="!docs.length"><td colspan="5" class="empty-cell">暂无登记文档，请先执行一次导入</td></tr>
              </tbody>
            </table>
          </div>
          <p v-if="missing.length" class="missing-note">源文件缺失：{{ missing.map(item => item.file_title).join('、') }}</p>
        </section>

        <section class="card data-card">
          <header><div><p>IMPORT RUNS</p><h2>导入任务</h2></div><span>{{ tasks.length }} 次</span></header>
          <div v-if="currentTask" class="current-task">
            <div><strong>{{ currentTask.status }}</strong><span>任务 {{ currentTask.task_id }}</span></div>
            <p>总计 {{ currentTask.total }} · 已完成 {{ currentTask.processed }} · 切片 {{ currentTask.chunks }}</p>
            <p v-if="currentTask.note">{{ currentTask.note }}</p>
            <p v-for="(item, index) in currentTask.errors" :key="index" class="task-error">{{ item.file }}：{{ item.error }}</p>
          </div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>任务</th><th>状态</th><th>切片</th><th>开始时间</th></tr></thead>
              <tbody>
                <tr v-for="task in tasks" :key="task.task_id">
                  <td>{{ task.task_id.slice(0, 14) }}</td><td>{{ task.status }}</td><td>{{ task.chunks }}</td>
                  <td class="muted">{{ new Date(task.started_at * 1000).toLocaleString() }}</td>
                </tr>
                <tr v-if="!tasks.length"><td colspan="4" class="empty-cell">暂无任务历史</td></tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </main>
  </div>
</template>

<script setup>
import { inject, onMounted, onUnmounted, ref } from 'vue'
import BrandMark from '../components/BrandMark.vue'
import { api } from '../api.js'

const me = inject('me')
const doLogout = inject('doLogout')
const docs = ref([])
const missing = ref([])
const tasks = ref([])
const currentTask = ref(null)
const kbChunks = ref(null)
const busy = ref(false)
const taskNote = ref('')
let pollTimer = null

/** 同步文档与缺失列表；权限不足时保留可理解的页面提示。 */
async function loadDocs() {
  try { docs.value = (await api.kbDocs()).docs }
  catch (e) { docs.value = []; if (e.status === 403) taskNote.value = '当前账号需要 admin 角色' }
  try { missing.value = (await api.kbMissing()).missing } catch { missing.value = [] }
}

/** 加载进程内导入历史，接口暂不可用时安全回退为空列表。 */
async function loadTasks() { try { tasks.value = await api.adminTasks() } catch { tasks.value = [] } }

/** 刷新当前租户的知识库切片总数。 */
async function loadKb() { try { kbChunks.value = (await api.kbStatus()).chunks } catch { kbChunks.value = null } }

/** 启动导入任务并轮询到终态；全量重建前必须再次确认影响范围。 */
async function doImport(rebuild) {
  if (rebuild && !confirm('全量重建会清空当前知识库并重新导入，确认继续？')) return
  busy.value = true
  taskNote.value = ''
  try {
    const result = await api.startImport(rebuild)
    taskNote.value = `任务已启动（${result.mode}）`
    if (pollTimer) clearInterval(pollTimer)
    pollTimer = setInterval(async () => {
      currentTask.value = await api.importStatus(result.task_id)
      if (currentTask.value.status !== 'running') {
        clearInterval(pollTimer)
        busy.value = false
        taskNote.value = `任务${currentTask.value.status === 'success' ? '完成' : '失败'}`
        loadDocs(); loadKb()
      }
    }, 2000)
  } catch (e) {
    taskNote.value = `启动失败：${e.message}`
    busy.value = false
  }
}

/** 经用户确认后删除单文档及其向量切片，并同步统计信息。 */
async function removeDoc(title) {
  if (!confirm(`删除“${title}”及其全部切片？删除后检索将不再命中。`)) return
  try { await api.kbDeleteDoc(title); await Promise.all([loadDocs(), loadKb()]) }
  catch (e) { alert(e.message) }
}

onMounted(() => { loadDocs(); loadTasks(); loadKb() })
onUnmounted(() => { if (pollTimer) clearInterval(pollTimer) })
</script>

<style scoped>
.admin-page { min-height: 100vh; background: var(--canvas); }
.admin-header { display: flex; height: 70px; align-items: center; justify-content: space-between; border-bottom: 1px solid var(--border); padding: 0 clamp(22px, 4vw, 64px); background: rgba(255,255,255,.82); }
.admin-nav { display: flex; align-items: center; gap: 12px; }
.admin-nav .secondary-button { display: inline-flex; min-height: 36px; align-items: center; padding: 0 13px; font-size: 12px; }
.admin-user { color: var(--muted); font-size: 12px; }
.admin-content { width: min(1320px, calc(100% - 48px)); margin: 0 auto; padding: 48px 0 70px; }
.page-intro { margin-bottom: 32px; }
.page-intro p, .data-card header p { color: var(--sand); font-size: 9px; font-weight: 700; letter-spacing: .27em; }
.page-intro h1 { margin-top: 5px; color: var(--ink); font-family: var(--font-display); font-size: 34px; font-weight: 620; }
.page-intro span { color: var(--muted); font-size: 13px; }
.toolbar { position: relative; display: flex; align-items: center; justify-content: space-between; gap: 20px; padding: 18px 20px; }
.toolbar strong, .toolbar span { display: block; }
.toolbar strong { color: var(--ink); }
.toolbar span { color: var(--muted); font-size: 11px; }
.toolbar-actions { display: flex; gap: 9px; }
.toolbar-actions button { min-height: 38px; font-size: 12px; }
.task-note { position: absolute; top: calc(100% + 6px); right: 0; color: var(--deep-teal); font-size: 11px; }
.admin-grid { display: grid; grid-template-columns: 1.18fr .82fr; gap: 18px; margin-top: 28px; }
.data-card { min-width: 0; padding: 20px; }
.data-card > header { display: flex; align-items: flex-start; justify-content: space-between; margin-bottom: 17px; }
.data-card h2 { margin-top: 2px; color: var(--ink); font-size: 18px; }
.data-card > header > span { border: 1px solid var(--border); border-radius: 999px; padding: 2px 9px; color: var(--muted); font-size: 10px; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 12px; }
th { color: var(--muted); font-size: 10px; font-weight: 500; letter-spacing: .04em; }
th, td { border-bottom: 1px solid #eeefec; padding: 10px 8px; text-align: left; vertical-align: middle; }
.status-tag { border-radius: 999px; padding: 2px 7px; font-size: 9px; }
.status-tag.ok { background: #edf5f1; color: var(--deep-teal); }
.status-tag.warn { background: #fbf2e5; color: #8a6840; }
.delete-link { background: transparent; color: var(--danger); font-size: 11px; }
.empty-cell { padding: 36px; color: var(--muted-light); text-align: center; }
.missing-note { margin-top: 12px; border-left: 2px solid var(--sand); padding-left: 9px; color: #8a6840; font-size: 11px; }
.current-task { margin-bottom: 13px; border: 1px solid var(--border); border-radius: 8px; padding: 12px; background: var(--surface-soft); }
.current-task > div { display: flex; justify-content: space-between; gap: 10px; }
.current-task strong { color: var(--deep-teal); }
.current-task span, .current-task p { color: var(--muted); font-size: 10px; }
.task-error { color: var(--danger) !important; }

@media (max-width: 920px) { .admin-grid { grid-template-columns: 1fr; } }
@media (max-width: 620px) {
  .admin-header { padding: 0 15px; }
  .admin-user { display: none; }
  .admin-content { width: calc(100% - 28px); padding-top: 32px; }
  .toolbar { align-items: stretch; flex-direction: column; }
  .toolbar-actions { width: 100%; }
  .toolbar-actions button { flex: 1; }
  .data-card { padding: 15px; }
}
</style>
