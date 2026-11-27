import { createRouter, createWebHashHistory } from 'vue-router'
import ChatPage from './pages/ChatPage.vue'
import LoginPage from './pages/LoginPage.vue'
import AdminPage from './pages/AdminPage.vue'
import { api } from './api.js'

// hash 路由：静态托管下无需服务端 history 回退配置
export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', component: ChatPage, meta: { requiresAuth: true } },
    { path: '/login', component: LoginPage },
    { path: '/admin', component: AdminPage, meta: { requiresAuth: true, requiresRole: 'admin' } },
  ],
})

// 前端守卫只负责入口和体验；真正的权限边界仍由后端 require_admin 强制执行。
router.beforeEach(async (to) => {
  const currentUser = await api.me()
  if (to.path === '/login') {
    return currentUser ? (currentUser.role === 'admin' ? '/admin' : '/') : true
  }
  if (to.meta.requiresAuth && !currentUser) return '/login'
  if (to.meta.requiresRole && currentUser?.role !== to.meta.requiresRole) return '/'
  return true
})
