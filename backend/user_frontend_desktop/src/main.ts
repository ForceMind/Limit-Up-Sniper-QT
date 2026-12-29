import { createApp } from 'vue'
import App from './App.vue'
import { router } from './router'
import { ensureMarketLoaded } from './composables/useMarket'
// 顺序有意义: 先 Tailwind(含 preflight 重置), 再 shell.css —— 照抄来的 body/table/
// h2/h3 等元素级规则必须压在 preflight 之上, 否则字号字重会被重置掉。
// (不写成 tailwind.css 里的 @import: 打包器要求 @import 必须在所有语句之前,
import './styles/tailwind.css'
import './styles/shell.css'

// /market 直开: 数据请求在入口 chunk 到达时就发, 不等 MarketView 及其依赖 chunk(冷访问约 4.3s)
if (location.pathname.replace(/\/+$/, '') === '/market') ensureMarketLoaded()

createApp(App).use(router).mount('#app')
