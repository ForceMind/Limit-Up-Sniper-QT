<script setup lang="ts">
/** 按连板数横向分组。每档通过 stocks 列表渲染。 */
import type { LadderResp, LadderStock } from '@/api/types'
import { compactMoney, int, ratioPct } from '@/utils/format'

defineProps<{ data: LadderResp }>()

/** 晋级率: 后端给的已经是百分数, 直接用。取不到就「—」, 不拿 0 冒充。 */
function promo(rates: Record<string, number> | undefined, boards: number): string {
  const v = rates?.[String(boards)]
  return typeof v === 'number' && Number.isFinite(v) ? v.toFixed(0) + '%' : '—'
}

/** limit_up=封住 / broken=炸板 / failed=断板。未知状态不猜, 按封住的中性样式走并在 title 里写出原值。 */
function chipClass(s: LadderStock): string {
  if (s.status === 'broken') return 'chip broken'
  if (s.status === 'failed') return 'chip failed'
  return 'chip up'
}

const STATUS_CN: Record<string, string> = {
  limit_up: '涨停封住',
  broken: '炸板(摸板未封)',
  failed: '断板(晋级失败)',
}

/** "092500" → "09:25:00"。位数不对就原样回, 不硬切出一个假时间。 */
function sealTime(t: string | null | undefined): string {
  const s = String(t ?? '')
  if (!/^\d{6}$/.test(s)) return s
  return `${s.slice(0, 2)}:${s.slice(2, 4)}:${s.slice(4, 6)}`
}

/**
 * chip 的悬停详情。梯队面板一屏要塞几十只票, 封单额/首封时间/炸板次数/换手这些
 * 每只都铺在界面上会糊成一片, 但它们又是判断"这个板结不结实"的关键 —— 收进 title。
 * 每一条都只在后端真给了值时才出现, 缺字段就整条不写(不写成 "封单 —")。
 */
function chipTitle(s: LadderStock): string {
  const parts = [`${s.name || s.code} ${s.code}`, STATUS_CN[s.status] || `状态: ${s.status}`]
  if (typeof s.change_pct === 'number') parts.push(`涨跌 ${ratioPct(s.change_pct)}`)
  if (typeof s.seal_amount === 'number') parts.push(`封单 ${compactMoney(s.seal_amount)}`)
  const t = sealTime(s.first_seal_time)
  if (t) parts.push(`首封 ${t}`)
  if (typeof s.break_count === 'number') parts.push(`炸板 ${s.break_count} 次`)
  if (typeof s.turnover_rate === 'number') parts.push(`换手 ${s.turnover_rate.toFixed(2)}%`)
  return parts.join(' · ')
}
</script>

<template>
  <div v-for="t in data.tiers" :key="t.boards" class="ladder-row">
    <div class="ladder-tier">
      {{ t.boards }} 连板
      <span class="promo">
        {{ int(t.count ?? t.stocks.length) }} 只 · 晋级 {{ promo(data.promotion_rates, t.boards) }}
      </span>
    </div>
    <div class="ladder-chips">
      <span
        v-for="s in t.stocks"
        :key="s.symbol || s.code"
        :class="chipClass(s)"
        :title="chipTitle(s)"
      >
        {{ s.name || s.code }}
      </span>
      <span v-if="!t.stocks.length" class="faint" style="font-size: 11px">该档无个股明细</span>
    </div>
  </div>
</template>
