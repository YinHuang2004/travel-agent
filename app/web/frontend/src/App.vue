<template><router-view /></template>

<script setup>
import { ref, onMounted, provide } from 'vue'
import { useRouter } from 'vue-router'
import { api } from './api.js'

const me = ref(null)
const router = useRouter()

/** 刷新全局用户状态，供登录页成功后和应用启动时复用。 */
async function refreshMe() {
  me.value = await api.me()
  return me.value
}
/** 即使后端退出请求失败也清理本地展示状态，避免页面继续显示旧用户。 */
async function doLogout() {
  try { await api.logout() } catch (e) { /* ignore */ }
  me.value = null
  router.push('/login')
}
onMounted(refreshMe)
provide('refreshMe', refreshMe)
provide('me', me)
provide('doLogout', doLogout)
</script>
