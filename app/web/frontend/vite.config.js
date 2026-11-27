import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 构建产物输出到 ../static（FastAPI StaticFiles 挂载路径，/api/* 语义不变）
// dev 模式：npm run dev 启动 5173，/api 代理到后端 8200
export default defineConfig({
  plugins: [vue()],
  base: './',
  build: {
    outDir: '../static',
    emptyOutDir: true,
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8200',
        changeOrigin: true,
      },
    },
  },
})
