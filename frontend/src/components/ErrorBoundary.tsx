import { Component, type ReactNode } from 'react'

interface Props {
  children: ReactNode
  fallback?: ReactNode
}
interface State {
  error: Error | null
}

// 路由级错误边界: 拦截页面渲染错误 + 懒加载 chunk 拉取失败(部署换版后旧chunk 404),
// 给"重新加载"而非整站白屏。配合 Suspense 用(Suspense 管加载态, 此管错误态)。
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error) {
    // 动态 import 失败(部署后旧 chunk 被清)= 提示刷新拿新版
    if (/Loading chunk|dynamically imported module|Failed to fetch/i.test(error.message)) {
      // 自动刷一次(避免用户卡在旧版); 用 sessionStorage 防刷新循环
      if (!sessionStorage.getItem('chunk_reloaded')) {
        sessionStorage.setItem('chunk_reloaded', '1')
        window.location.reload()
      }
    }
  }

  render() {
    if (this.state.error) {
      if (this.props.fallback) return this.props.fallback
      return (
        <div className="min-h-[60vh] grid place-items-center p-6">
          <div className="text-center max-w-md">
            <div className="text-sm font-medium text-foreground mb-1">页面加载出错</div>
            <div className="text-xs text-muted mb-4 break-words">{this.state.error.message}</div>
            <button
              onClick={() => { sessionStorage.removeItem('chunk_reloaded'); window.location.reload() }}
              className="h-9 px-4 rounded bg-accent text-white text-sm"
            >
              重新加载
            </button>
          </div>
        </div>
      )
    }
    return this.props.children
  }
}
