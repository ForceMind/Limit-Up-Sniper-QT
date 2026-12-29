<script setup lang="ts">

import StateLine from './StateLine.vue'
import { DASH, int, money, num } from '@/utils/format'
import { sideText, sideTone } from '@/utils/trade'
import type { OrderRow } from '@/api/types'

defineProps<{ rows: OrderRow[] }>()

function statusText(status: string | undefined): string {
  const v = String(status || '').toLowerCase()
  if (v === 'filled') return '已成交'
  if (v === 'partial') return '部分成交'
  if (v === 'submitted') return '已提交'
  if (v === 'cancelled' || v === 'canceled') return '已撤单'
  if (v === 'rejected') return '已拒绝'
  return v || DASH
}
</script>

<template>
  <div class="panel">
    <div class="panel-head">
      <h3>委托单</h3>
      <span class="meta">{{ rows.length }} 条</span>
    </div>
    <div class="panel-body tight table-scroll">
      <table v-if="rows.length" class="data-table static-rows">
        <thead>
          <tr>
            <th class="txt">提交时间</th>
            <th class="txt">方向</th>
            <th class="txt">状态</th>
            <th class="txt">证券</th>
            <th>委托数量</th>
            <th>成交数量</th>
            <th>剩余数量</th>
            <th>参考价</th>
            <th>均价</th>
            <th>金额</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="o in rows" :key="'order-' + o.id">
            <td class="txt">{{ o.submitted_at || o.updated_at || DASH }}</td>
            <td class="txt" :class="sideTone(o.side)">{{ sideText(o.side) }}</td>
            <td class="txt">{{ statusText(o.status) }}</td>
            <td class="txt">{{ o.name || o.code }} <span class="pos-code">{{ o.code }}</span></td>
            <td class="num">{{ int(o.quantity) }}</td>
            <td class="num">{{ int(o.filled_qty) }}</td>
            <td class="num">{{ int(o.remaining_qty) }}</td>
            <td class="num">{{ num(o.reference_price, 3) }}</td>
            <td class="num">{{ num(o.avg_fill_price, 3) }}</td>
            <td class="num">{{ money(o.amount) }}</td>
          </tr>
        </tbody>
      </table>
      <StateLine
        v-else
        :empty="true"
        empty-icon="📋"
        empty-text="暂无委托 —— 模拟盘按信号即时撮合成交, 没有挂单等待成交的委托; 每笔成交见「成交」页签"
      />
    </div>
  </div>
</template>
