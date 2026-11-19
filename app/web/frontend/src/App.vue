<template>
  <div class="app">
    <header class="topbar">
      <div class="brand">🌿 智游智库</div>
      <nav>
        <router-link to="/">问答</router-link>
        <router-link to="/admin">管理</router-link>
        <template v-if="me">
          <span class="muted">{{ me.username }}（{{ me.role }}）</span>
          <button class="ghost" @click="doLogout">退出</button>
        </template>
        <router-link v-else to="/login">登录</router-link>
      </nav>
    </header>
    <main class="content">
      <router-view />
    </main>
  </div>
</template>

<script setup>
import { ref, onMounted, provide } from 'vue'
import { useRouter } from 'vue-router'
import { api } from './api.js'

const me = ref(null)
const router = useRouter()

/** 刷新全局用户状态，供登录页成功后和应用启动时复用。 */
async function refreshMe() { me.value = await api.me() }
/** 即使后端退出请求失败也清理本地展示状态，避免页面继续显示旧用户。 */
async function doLogout() {
  try { await api.logout() } catch (e) { /* ignore */ }
  me.value = null
  router.push('/login')
}
onMounted(refreshMe)
provide('refreshMe', refreshMe)
provide('me', me)
</script>

<style scoped>
.app { max-width: 1100px; margin: 0 auto; padding: 0 16px; }
.topbar {
  display: flex; justify-content: space-between; align-items: center;
  padding: 12px 0; border-bottom: 1px solid var(--border); margin-bottom: 14px;
}
.brand { font-size: 18px; font-weight: 600; }
nav { display: flex; align-items: center; gap: 14px; }
nav a { color: var(--text); }
nav a.router-link-active { color: var(--accent2); }
</style>
