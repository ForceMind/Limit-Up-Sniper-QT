import { computed } from 'vue'
import { HttpError, apiGet } from '@/api/client'
import { useAsync } from './useAsync'
import { useDateLookback } from './useDate'
import type { FrontSnapshot } from '@/api/types'


interface SnapshotBundle {
  /**
   * fromPublic 为 true 时这份载荷只有公开字段是真的; 类型仍标 FrontSnapshot 是因为
   * 公开投影的键集是它的子集(缺的键在运行时是 undefined), 页面靠 fromPublic 分流。
   */
  payload: FrontSnapshot
  /** true = 数据来自 /api/front/public_snapshot(未登录回退), 不是 /api/front/snapshot */
  fromPublic: boolean
}

const dateLookback = useDateLookback()

const state = useAsync<SnapshotBundle>(async () => {
  // 读的是"当前"选中日期, 不是取数函数定义时那一刻的值: state.load() 每次被调用
  // (日期回看变化/身份变化/手动 reload)都会重新执行这个闭包, .value 现读现取。
  const as_of = dateLookback.asOf.value || undefined
  try {
    return {
      payload: await apiGet<FrontSnapshot>('/api/front/snapshot', { as_of }),
      fromPublic: false,
    }
  } catch (e) {
    if (!(e instanceof HttpError) || e.status !== 401) throw e
    return {
      payload: await apiGet<FrontSnapshot>('/api/front/public_snapshot', { as_of }),
      fromPublic: true,
    }
  }
})
let started = false

/**
 * 身份变了(登录 / 注册 / 退出 / 别的标签换了账号): **先清空再重拉**。
 *
 * 为什么不直接 reload(): useAsync 重拉期间保留旧 data, 出错时也保留 —— 平时这是对的
 * (刷新时不闪白), 但身份一变旧 data 就是**上一个身份**的私有载荷。退出后那一瞬间页面
 * 仍渲染着前一个账户的总资产/持仓; 若公开快照这次恰好取失败, 它会一直留在屏幕上,
 * 公用电脑上等于把账户数据留给下一个人。清空后页面走"加载中", 拿到什么显示什么。
 *
 * 也不看 started: 身份变了就必须重拉, 与有没有页面用过无关(顶栏也读这份快照)。
 */
export function resetSnapshotForIdentityChange(): Promise<void> {
  started = true
  state.data.value = null
  return state.load()
}

export function useSnapshot() {
  if (!started) {
    started = true
    void state.load()
  }
  return {
    // data 保持"快照载荷"的语义不变(既有消费方都是 snap.value?.xxx), 来源标记单独一个口
    data: computed(() => state.data.value?.payload ?? null),
    fromPublic: computed(() => state.data.value?.fromPublic ?? false),
    loading: state.loading,
    error: state.error,
    reload: () => state.load(),
  }
}
