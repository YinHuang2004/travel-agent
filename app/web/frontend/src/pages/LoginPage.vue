<template>
  <div class="login-wrap">
    <div class="card login-card">
      <h2 style="margin-bottom:16px">{{ mode === 'login' ? '登录' : '注册' }} · 智游智库</h2>
      <div class="form-row"><label>用户名</label><input v-model="username" placeholder="3~32 字符" /></div>
      <div class="form-row"><label>密码</label><input v-model="password" type="password" placeholder="至少 6 位" @keydown.enter="submit" /></div>
      <div class="form-row" v-if="mode === 'register'">
        <label>角色</label>
        <select v-model="role">
          <option value="user">user（游客/导游）</option>
          <option value="admin">admin（旅游运营）</option>
        </select>
      </div>
      <div class="err" v-if="error">{{ error }}</div>
      <button style="width:100%" :disabled="busy" @click="submit">{{ mode === 'login' ? '登录' : '注册并登录' }}</button>
      <div class="muted" style="margin-top:12px;text-align:center">
        {{ mode === 'login' ? '没有账号？' : '已有账号？' }}
        <a href="#" @click.prevent="toggleMode">{{ mode === 'login' ? '去注册' : '去登录' }}</a>
      </div>
      <div class="muted" style="margin-top:8px;text-align:center">登录态由 httpOnly Cookie 管理，前端 JS 不可读取</div>
    </div>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { inject } from 'vue'
import { api } from '../api.js'

const mode = ref('login')
const username = ref('')
const password = ref('')
const role = ref('user')
const error = ref('')
const busy = ref(false)
const router = useRouter()
const refreshMe = inject('refreshMe')

/** 在登录和注册表单间切换，并清除上一模式的错误提示。 */
function toggleMode() { mode.value = mode.value === 'login' ? 'register' : 'login'; error.value = '' }

/** 注册模式先创建账号，再统一登录、刷新全局用户并返回首页。 */
async function submit() {
  error.value = ''
  busy.value = true
  try {
    if (mode.value === 'register') await api.register(username.value, password.value, role.value)
    await api.login(username.value, password.value)
    await refreshMe()
    router.push('/')
  } catch (e) {
    error.value = e.message || '登录失败'
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
.login-wrap { display: flex; justify-content: center; padding-top: 60px; }
.login-card { width: 380px; }
.form-row { display: flex; align-items: center; margin-bottom: 12px; gap: 10px; }
.form-row label { width: 52px; color: var(--muted); }
.form-row input, .form-row select { flex: 1; }
.err { color: var(--danger); font-size: 13px; margin-bottom: 10px; }
</style>
