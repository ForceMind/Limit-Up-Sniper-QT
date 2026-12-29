import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import path from 'node:path'

// 桌面版(PC)用户前端 —— 与移动端 backend/user_frontend/index.html 平级、互不干扰。
//
// base='/': 管理端(frontend/)挂 /admin/ 所以 base='/admin/'; 桌面版由后端 user_spa
// 按 User-Agent 在**根路径**下发(见 backend/app/main.py::is_desktop_ua), 构建产物里的
// 资源引用必须是 /assets/xxx —— 后端为此单独挂了 /assets 这个 StaticFiles mount,
// 与 React 的 /admin/assets 不冲突。
//
// 端口 3012: 3011 已被管理端(frontend/)占用, 3018 是 FastAPI/管理端开发桩。
const API_TARGET = process.env.DESKTOP_API_TARGET || 'http://localhost:3019'

export default defineConfig({
  base: '/',
  plugins: [vue()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    port: 3012,
    strictPort: true,   // 端口被占时直接失败, 不静默换端口(换了 launch.json 的预览就打不开)
    proxy: {
      // 默认打**用户前端开发桩**(scripts/dev_stub_user.py, 3019);
      // 要打真后端: DESKTOP_API_TARGET=http://localhost:3018 pnpm dev
      '/api': { target: API_TARGET, changeOrigin: true },
      '/health': { target: API_TARGET, changeOrigin: true },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    rollupOptions: {
      output: {
        // 小于 10KB 的 chunk 并入依赖它的 chunk: 冷访问时每个小 chunk 都要走一趟隧道往返
        // (实测 MarketView 的 5 个依赖 chunk 到 4.27s 才齐)。echarts 那个 500KB 大包不受影响。
        experimentalMinChunkSize: 10_000,
      },
    },
  },
})
