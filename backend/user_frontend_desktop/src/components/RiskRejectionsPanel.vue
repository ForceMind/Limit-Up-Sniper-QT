<script setup lang="ts">

import StateLine from './StateLine.vue'
import { DASH, int, money, num } from '@/utils/format'
import { sideText, sideTone } from '@/utils/trade'
import type { RiskRejectionRow } from '@/api/types'

/** error: 拒单读取失败的原因(账户 degraded_blocks) —— 有它时不能显示"暂无风控拒单" */
defineProps<{ rows: RiskRejectionRow[]; error?: string }>()

/** 拒单金额 = 数量 × 价格(同旧 PC riskAmount 的兜底算法; 后端拒单记录不带 amount 字段)。
 *  任一缺失时显示「—」, 不像旧 PC 那样把缺失当 0 算出 0.00。 */
function amountText(item: RiskRejectionRow): string {
  const q = item.qty
  const p = item.price
  return typeof q === 'number' && typeof p === 'number' ? money(q * p) : DASH
}

function reasonText(item: RiskRejectionRow): string {
  const reason = String(item.reason || '').trim()
  const reasons = (item.reasons || []).map((r) => String(r || '').trim()).filter(Boolean)
  // 后端 reason 就是 reasons 用 "; " 拼起来的, 两者都有时只显示一份, 不重复
  return reason || reasons.join(' / ') || DASH
}
</script>

<template>
  <div class="panel">
    <div class="panel-head">
      <h3>风控拒单</h3>
      <span class="meta">{{ rows.length }} 条</span>
    </div>
    <div class="panel-body tight table-scroll">
      <table v-if="rows.length" class="data-table static-rows">
        <thead>
          <tr>
            <th class="txt">日期</th>
            <th class="txt">方向</th>
            <th class="txt">证券</th>
            <th>数量</th>
            <th>价格</th>
            <th title="数量 × 价格">金额</th>
            <th class="txt" style="min-width: 260px">拒单原因</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in rows" :key="'risk-' + item.id">
            <td class="txt">{{ item.date || DASH }}</td>
            <td class="txt" :class="sideTone(item.side)">{{ sideText(item.side) }}</td>
            <td class="txt">{{ item.name || item.code }} <span class="pos-code">{{ item.code }}</span></td>
            <td class="num">{{ int(item.qty) }}</td>
            <td class="num">{{ num(item.price, 3) }}</td>
            <td class="num">{{ amountText(item) }}</td>
            <td class="txt" style="font-size: 11.5px">{{ reasonText(item) }}</td>
          </tr>
        </tbody>
      </table>
      <StateLine v-else-if="error" :error="error" />
      <StateLine v-else :empty="true" empty-icon="🛡" empty-text="暂无风控拒单" />
    </div>
  </div>
</template>
