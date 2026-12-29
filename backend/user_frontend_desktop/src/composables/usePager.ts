import { computed, ref, watch, type Ref } from 'vue'

/** 交割类列表每页条数(与旧 PC listPageSize 一致) */
export const LIST_PAGE_SIZE = 20

/**
 * 前端翻页(成交历史 / 已清仓共用)。
 *
 * 页码随总页数收拢: 快照刷新后记录变少, 或者换了筛选条件却没经过 reset() 时, 停在
 * 超出范围的页会渲染成空表, 空态文案"该时间段内无记录"就成了假话。
 */
export function usePager<T>(rows: Ref<T[]>, pageSize = LIST_PAGE_SIZE) {
  const page = ref(1)
  const pages = computed(() => Math.max(1, Math.ceil(rows.value.length / pageSize)))
  watch(pages, (n) => {
    if (page.value > n) page.value = n
  })
  const shown = computed(() => {
    const s = (Math.min(page.value, pages.value) - 1) * pageSize
    return rows.value.slice(s, s + pageSize)
  })
  function prev(): void {
    page.value = Math.max(1, page.value - 1)
  }
  function next(): void {
    page.value = Math.min(pages.value, page.value + 1)
  }
  function reset(): void {
    page.value = 1
  }
  return { page, pages, shown, prev, next, reset }
}
