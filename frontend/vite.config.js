import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 构建产物直接输出到后端托管的 web/ 目录：
//   index.html  → http://127.0.0.1:8000/
//   assets/*    → /static/assets/*（后端已把 web/ 挂在 /static）
export default defineConfig({
  plugins: [vue()],
  base: '/static/',
  build: {
    outDir: '../web',
    emptyOutDir: true,
  },
  // npm run dev 时把接口请求转发给 FastAPI，改前端代码可热更新
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:8000',
    },
  },
})
