<template>
  <div class="admin-layout">
    <div class="toolbar card">
      <button :disabled="busy" @click="doImport(true)">全量重建导入</button>
      <button class="ghost" :disabled="busy" @click="doImport(false)">增量导入</button>
      <span class="muted" v-if="kbChunks !== null">知识库切片数：{{ kbChunks }}</span>
      <span class="muted" v-if="taskNote">{{ taskNote }}</span>
    </div>

    <div class="grid">
      <!-- 文档列表 -->
      <div class="card">
        <h3>知识库文档（{{ docs.length }}）</h3>
        <table>
          <thead><tr><th>文件</th><th>切片</th><th>状态</th><th>更新时间</th><th></th></tr></thead>
          <tbody>
            <tr v-for="d in docs" :key="d.file_title">
              <td>{{ d.file_title }}</td>
              <td>{{ d.chunk_count }}</td>
              <td><span :class="d.status === 'missing' ? 'warn' : 'ok'">{{ d.status }}</span></td>
              <td class="muted">{{ (d.updated_at || '').slice(0, 19) }}</td>
              <td><button class="danger mini2" @click="removeDoc(d.file_title)">删除</button></td>
            </tr>
            <tr v-if="!docs.length"><td colspan="5" class="muted" style="text-align:center">暂无登记文档（先执行一次导入）</td></tr>
          </tbody>
        </table>
        <div class="muted" v-if="missing.length" style="margin-top:8px">
          ⚠️ 源文件缺失：{{ missing.map(m => m.file_title).join('、') }}（可删除或恢复文件后增量导入）
        </div>
      </div>

      <!-- 任务状态 -->
      <div class="card">
        <h3>导入任务</h3>
        <div v-if="currentTask" class="card" style="margin-bottom:10px">
          <div>任务 {{ currentTask.task_id }} · {{ currentTask.status }}</div>
          <div class="muted">总 {{ currentTask.total }} · 已完成 {{ currentTask.processed }} · 切片 {{ currentTask.chunks }}</div>
          <div class="muted" v-if="currentTask.note">{{ currentTask.note }}</div>
          <div class="muted" v-for="(e, i) in currentTask.errors" :key="i" style="color:var(--danger)">
            失败：{{ e.file }} - {{ e.error }}
          </div>
        </div>
        <table>
          <thead><tr><th>任务</th><th>状态</th><th>切片</th><th>开始时间</th></tr></thead>
          <tbody>
            <tr v-for="t in tasks" :key="t.task_id">
              <td>{{ t.task_id.slice(0, 14) }}</td>
              <td>{{ t.status }}</td>
              <td>{{ t.chunks }}</td>
              <td class="muted">{{ new Date(t.started_at * 1000).toLocaleString() }}</td>
            </tr>
            <tr v-if="!tasks.length"><td colspan="4" class="muted" style="text-align:center">暂无任务历史（内存态，重启清空）</td></tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted, onUnmounted } from 'vue'
import { api } from '../api.js'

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
  try {
    const r = await api.kbDocs()
    docs.value = r.docs
  } catch (e) { docs.value = []; if (e.status === 403) taskNote.value = '需要 admin 角色' }
  try { missing.value = (await api.kbMissing()).missing } catch (e) { /* ignore */ }
}
/** 加载进程内的导入任务历史，接口不可用时显示空列表。 */
async function loadTasks() { try { tasks.value = await api.adminTasks() } catch (e) { tasks.value = [] } }
/** 刷新知识库切片总数。 */
async function loadKb() { try { kbChunks.value = (await api.kbStatus()).chunks } catch (e) { /* ignore */ } }

/** 启动导入并轮询到终态；全量模式先要求用户确认破坏性重建。 */
async function doImport(rebuild) {
  if (rebuild && !confirm('全量重建会清空知识库并重新导入，确认？')) return
  busy.value = true
  taskNote.value = ''
  try {
    const r = await api.startImport(rebuild)
    taskNote.value = `任务已启动（${r.mode}）`
    pollTimer && clearInterval(pollTimer)
    pollTimer = setInterval(async () => {
      currentTask.value = await api.importStatus(r.task_id)
      if (currentTask.value.status !== 'running') {
        clearInterval(pollTimer)
        busy.value = false
        taskNote.value = `任务${currentTask.value.status === 'success' ? '完成' : '失败'}`
        loadDocs(); loadKb()
      }
    }, 2000)
  } catch (e) { taskNote.value = `启动失败：${e.message}`; busy.value = false }
}

/** 经用户确认后删除单文档，并刷新文档列表与切片计数。 */
async function removeDoc(title) {
  if (!confirm(`删除「${title}」及其全部切片？删除后检索不再命中。`)) return
  try { await api.kbDeleteDoc(title); loadDocs(); loadKb() } catch (e) { alert(e.message) }
}

onMounted(() => { loadDocs(); loadTasks(); loadKb() })
onUnmounted(() => pollTimer && clearInterval(pollTimer))
</script>

<style scoped>
.toolbar { display: flex; gap: 12px; align-items: center; margin-bottom: 14px; }
.grid { display: grid; grid-template-columns: 1.2fr 1fr; gap: 14px; }
h3 { margin-bottom: 10px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 6px 8px; text-align: left; border-bottom: 1px solid var(--border); }
.ok { color: var(--accent); }
.warn { color: var(--accent2); }
.mini2 { padding: 2px 8px; font-size: 11px; }
</style>
