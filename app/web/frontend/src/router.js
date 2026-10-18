import { createRouter, createWebHashHistory } from 'vue-router'
import ChatPage from './pages/ChatPage.vue'
import LoginPage from './pages/LoginPage.vue'
import AdminPage from './pages/AdminPage.vue'

// hash 路由：静态托管下无需服务端 history 回退配置
export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', component: ChatPage },
    { path: '/login', component: LoginPage },
    { path: '/admin', component: AdminPage },
  ],
})
