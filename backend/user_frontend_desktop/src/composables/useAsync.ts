import { ref, shallowRef, type Ref, type ShallowRef } from 'vue'
import { errText } from '@/api/client'

export interface AsyncState<T> {
  data: ShallowRef<T | null>
  loading: Ref<boolean>
  /** 中文一句话错误; 空串 = 没出错。**不与"数据为空"共用同一个表达** */
  error: Ref<string>
  load: () => Promise<void>
}

/**
 * 最小取数状态机: 三态(加载中 / 出错 / 有数据)分开表达。
 *
 * 为什么不把出错也塞进 data=null: 那样界面只剩一个"空"状态, 取数失败和真的没数据
 * 长得一模一样 —— 本仓铁律"静默回退就是撒谎"在前端的等价物。
 */
export function useAsync<T>(fetcher: () => Promise<T>): AsyncState<T> {
  const data = shallowRef<T | null>(null)
  const loading = ref(false)
  const error = ref('')
  let seq = 0

  async function load() {
    const my = ++seq
    loading.value = true
    error.value = ''
    try {
      const res = await fetcher()
      if (my !== seq) return // 已被更新的请求取代, 丢弃这次结果
      data.value = res
    } catch (e) {
      if (my !== seq) return
      error.value = errText(e)
    } finally {
      if (my === seq) loading.value = false
    }
  }

  return { data, loading, error, load }
}
