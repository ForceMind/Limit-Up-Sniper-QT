import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'node:path'

export default defineConfig({
  // 管理后台挂 /admin(用户交易终端在 /), 资源引用带前缀
  base: '/admin/',
  plugins: [react()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    host: '0.0.0.0',   // 允许局域网访问
    port: 3011,
    proxy: {
      // dev 时 /api 转发到 FastAPI
      '/api': {
        target: 'http://localhost:3018',
        // SSE 端点需要禁用缓冲
        configure: (proxy) => {
          proxy.on('proxyReq', (_proxyReq, req) => {
            if (req.url?.includes('/stream')) {
              _proxyReq.setHeader('Accept', 'text/event-stream')
              _proxyReq.setHeader('Cache-Control', 'no-cache')
              _proxyReq.setHeader('Connection', 'keep-alive')
            }
          })
        },
      },
      '/health': 'http://localhost:3018',
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    // P4-6(2026-08-16): 主入口曾 517KB —— react/router/query 等长期不变的
    // vendor 混在业务代码里, 业务一改整块缓存全失效。按库拆开后 vendor 块
    // 内容哈希长期稳定(浏览器缓存跨部署命中), 业务块缩小。
    // echarts(677KB)保持独立块: 它只被图表页懒加载, 不能并进首屏 vendor。
    rollupOptions: {
      output: {
        manualChunks(id: string) {
          if (!id.includes('node_modules')) return undefined
          if (id.includes('echarts')) return 'echarts'        // 先于 react 判(echarts-for-react)
          if (id.includes('lucide')) return 'icons'
          // ⚠️ 包名必须**精确段匹配**: 首版用 includes('react') 把依赖 react 的
          // 第三方包(如 use-sync-external-store 的 react 入口)也拽进 react-vendor,
          // 造成 vendor ↔ react-vendor 循环块(rollup 警告)。react 家族与其余
          // vendor 干脆合成一个块 —— 都是"长期不变"的缓存单元, 拆两块只有循环风险
          // 没有缓存收益。
          if (id.includes('react-router')) return 'router'
          if (id.includes('@tanstack')) return 'query'
          return 'vendor'
        },
      },
    },
  },
})
