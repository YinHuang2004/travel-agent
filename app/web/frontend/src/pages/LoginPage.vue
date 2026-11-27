<template>
  <div class="auth-page">
    <section class="auth-story" aria-label="乐享旅途品牌介绍">
      <BrandMark />

      <div class="story-copy">
        <div class="story-overline">TRAVEL WITH INTELLIGENCE</div>
        <span class="story-rule" aria-hidden="true"></span>
        <h1>从一次对话开始，<br />规划下一段旅程。</h1>
        <p>和 AI 聊聊你的旅行想法，轻松定制行程、发现灵感，开启下一段美好旅程。</p>
      </div>

      <div class="editorial-landscape" aria-hidden="true">
        <span class="sun"></span>
        <svg viewBox="0 0 840 310" preserveAspectRatio="none">
          <path class="mountain-back" d="M0 196C104 142 174 178 250 133c77-45 134 45 205 12 79-37 117 11 187 29 65 17 121-26 198-8v144H0Z" />
          <path class="mountain-front" d="M0 230c111-28 164-4 244-38 95-40 151 19 229 1 95-21 147 39 227 19 58-15 89-23 140-9v107H0Z" />
          <g class="contours">
            <path d="M-40 265c143-69 237 12 359-35 116-44 181 32 301-1 84-23 135-14 260 18" />
            <path d="M-38 280c143-69 237 12 359-35 116-44 181 32 301-1 84-23 135-14 260 18" />
            <path d="M-34 296c143-69 237 12 359-35 116-44 181 32 301-1 84-23 135-14 260 18" />
          </g>
          <path class="route-line" d="M88 248c103-49 168 17 269-15 93-30 160-9 237 15 53 17 100-21 169-34" />
          <circle class="route-point" cx="88" cy="248" r="4" />
          <circle class="route-point" cx="763" cy="214" r="4" />
        </svg>
      </div>
    </section>

    <section class="auth-panel">
      <div class="auth-form-wrap">
        <header class="auth-heading">
          <span class="mobile-brand"><BrandMark compact /></span>
          <p class="auth-kicker">{{ mode === 'login' ? 'WELCOME BACK' : 'JOIN THE JOURNEY' }}</p>
          <h2>{{ mode === 'login' ? '欢迎回来' : '创建账号' }}</h2>
          <p>{{ mode === 'login' ? '登录后继续你的旅程' : '创建账号，开始规划你的下一次出发' }}</p>
        </header>

        <form class="auth-form" @submit.prevent="submit" novalidate>
          <div class="field-group">
            <label for="username">用户名</label>
            <input id="username" v-model.trim="username" autocomplete="username" placeholder="请输入用户名" :disabled="busy" />
          </div>

          <div class="field-group">
            <label for="password">密码</label>
            <div class="password-field">
              <input id="password" v-model="password" :type="showPassword ? 'text' : 'password'"
                     :autocomplete="mode === 'login' ? 'current-password' : 'new-password'"
                     placeholder="请输入密码" :disabled="busy" />
              <button type="button" class="password-toggle" :aria-label="showPassword ? '隐藏密码' : '显示密码'" @click="showPassword = !showPassword">
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M2.5 12s3.4-5.2 9.5-5.2 9.5 5.2 9.5 5.2-3.4 5.2-9.5 5.2S2.5 12 2.5 12Z" />
                  <circle cx="12" cy="12" r="2.4" />
                </svg>
              </button>
            </div>
            <p v-if="mode === 'register'" class="field-hint">至少 6 位字符，用户名为 3～32 位</p>
          </div>

          <p v-if="error" class="form-error" role="alert">{{ error }}</p>

          <button class="primary-button submit-button" type="submit" :disabled="busy">
            <span v-if="busy" class="spinner" aria-hidden="true"></span>
            {{ busy ? '正在处理…' : (mode === 'login' ? '登录' : '注册并登录') }}
          </button>
        </form>

        <p class="mode-switch">
          {{ mode === 'login' ? '还没有账号？' : '已经有账号？' }}
          <button type="button" @click="toggleMode">{{ mode === 'login' ? '立即注册' : '返回登录' }}</button>
        </p>
        <p class="security-note">登录凭证由安全 Cookie 保存，页面不会读取你的令牌。</p>
      </div>
    </section>
  </div>
</template>

<script setup>
import { inject, ref } from 'vue'
import { useRouter } from 'vue-router'
import BrandMark from '../components/BrandMark.vue'
import { api } from '../api.js'

const mode = ref('login')
const username = ref('')
const password = ref('')
const error = ref('')
const busy = ref(false)
const showPassword = ref(false)
const router = useRouter()
const refreshMe = inject('refreshMe')

/** 在登录和注册之间切换，并清理不应跨模式保留的表单状态。 */
function toggleMode() {
  mode.value = mode.value === 'login' ? 'register' : 'login'
  error.value = ''
  password.value = ''
  showPassword.value = false
}

/** 在请求前执行与后端一致的最小校验，避免无意义的认证请求。 */
function validate() {
  if (username.value.length < 3 || username.value.length > 32) return '用户名需要为 3～32 位字符'
  if (password.value.length < 6) return '密码至少需要 6 位字符'
  return ''
}

/** 注册模式先创建账号，再复用登录流程刷新全局用户并进入聊天页。 */
async function submit() {
  error.value = validate()
  if (error.value) return
  busy.value = true
  try {
    if (mode.value === 'register') await api.register(username.value, password.value)
    await api.login(username.value, password.value)
    const currentUser = await refreshMe()
    await router.push(currentUser?.role === 'admin' ? '/admin' : '/')
  } catch (e) {
    error.value = e.message || (mode.value === 'login' ? '登录失败' : '注册失败')
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
.auth-page { min-height: 100vh; display: grid; grid-template-columns: minmax(0, 1.08fr) minmax(440px, .92fr); background: var(--canvas); }
.auth-story { position: relative; min-height: 100vh; overflow: hidden; padding: 46px clamp(42px, 6vw, 96px); border-right: 1px solid rgba(230, 232, 228, .7); }
.story-copy { position: relative; z-index: 2; max-width: 690px; margin-top: clamp(100px, 14vh, 155px); }
.story-overline { color: #596461; font-size: 11px; font-weight: 600; letter-spacing: .38em; }
.story-rule { display: block; width: 42px; height: 1px; margin: 18px 0 30px; background: var(--sand); }
.story-copy h1 { color: var(--ink); font-family: var(--font-display); font-size: clamp(42px, 4.1vw, 66px); font-weight: 600; line-height: 1.27; letter-spacing: -.035em; }
.story-copy p { max-width: 610px; margin-top: 22px; color: var(--muted); font-size: 16px; line-height: 1.9; letter-spacing: .01em; }
.editorial-landscape { position: absolute; right: -4%; bottom: 0; left: -3%; height: 40%; opacity: .88; pointer-events: none; }
.editorial-landscape svg { width: 100%; height: 100%; }
.editorial-landscape .sun { position: absolute; top: 15%; left: 65%; width: 48px; height: 48px; border-radius: 50%; background: var(--sand); opacity: .48; }
.mountain-back { fill: #edf2f1; }
.mountain-front { fill: #f2f3ef; }
.contours path { fill: none; stroke: #dce7e5; stroke-width: 1; opacity: .78; }
.route-line { fill: none; stroke: var(--sand); stroke-width: 1.1; opacity: .78; }
.route-point { fill: var(--canvas); stroke: var(--deep-teal); stroke-width: 1.4; }
.auth-panel { display: grid; min-height: 100vh; place-items: center; padding: 48px clamp(34px, 6vw, 90px); background: rgba(255, 255, 255, .58); }
.auth-form-wrap { width: min(100%, 390px); }
.mobile-brand { display: none; }
.auth-heading { margin-bottom: 36px; }
.auth-kicker { margin-bottom: 8px; color: var(--sand) !important; font-size: 10px !important; font-weight: 700; letter-spacing: .28em; }
.auth-heading h2 { color: var(--ink); font-family: var(--font-display); font-size: 38px; font-weight: 620; letter-spacing: -.03em; }
.auth-heading > p { margin-top: 4px; color: var(--muted); font-size: 15px; }
.auth-form { display: grid; gap: 20px; }
.field-group { display: grid; gap: 8px; }
.field-group label { color: var(--ink); font-size: 13px; font-weight: 600; }
.field-group input, .field-group select { height: 52px; padding: 0 15px; }
.field-hint { color: var(--muted-light); font-size: 11px; }
.password-field { position: relative; }
.password-field input { padding-right: 50px; }
.password-toggle { position: absolute; top: 7px; right: 7px; display: grid; width: 38px; height: 38px; place-items: center; border-radius: 7px; background: transparent; color: var(--muted); }
.password-toggle:hover { background: var(--surface-soft); color: var(--ink); }
.password-toggle svg { width: 21px; fill: none; stroke: currentColor; stroke-width: 1.6; }
.form-error { border-left: 2px solid var(--danger); padding: 8px 10px; background: var(--danger-soft); color: var(--danger); font-size: 12px; }
.submit-button { display: inline-flex; width: 100%; height: 52px; align-items: center; justify-content: center; gap: 9px; margin-top: 4px; }
.spinner { width: 16px; height: 16px; border: 2px solid rgba(255,255,255,.38); border-top-color: white; border-radius: 50%; animation: spin .8s linear infinite; }
.mode-switch { margin-top: 24px; color: var(--muted); text-align: center; }
.mode-switch button { margin-left: 5px; background: transparent; color: var(--deep-teal); font-weight: 600; }
.security-note { margin-top: 38px; color: var(--muted-light); font-size: 11px; text-align: center; }
@keyframes spin { to { transform: rotate(360deg); } }

@media (max-width: 900px) {
  .auth-page { grid-template-columns: 1fr; }
  .auth-story { display: none; }
  .auth-panel { min-height: 100vh; padding: 32px 24px; background: var(--canvas); }
  .mobile-brand { display: block; margin-bottom: 68px; }
}
@media (max-width: 480px) {
  .auth-panel { place-items: start stretch; padding-top: 28px; }
  .mobile-brand { margin-bottom: 54px; }
  .auth-heading h2 { font-size: 32px; }
}
</style>
