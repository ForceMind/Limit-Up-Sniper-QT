/**
 * 手动模拟盘 —— 功能与 mutation/toast 文案与迁出前**逐字一致**, 只把 4 张卡 + 一行
 * 输入框重排成券商式布局(KPI 条 + 下单票 + 持仓表 + 流水表)。
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { KpiTile } from '@/components/models/KpiTile'
import { toast } from '@/components/Toast'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
// 本文件已有一个下单输入框的 state 叫 price, 所以格式化函数改名引入
import { DASH, costPrice, money, pnlClass, price as fmtPrice, signMoney, signPctNum } from '../models/shared'

export function ManualPaper() {
  const qc = useQueryClient()
  const acc = useQuery({ queryKey: QK.paperAccount, queryFn: () => api.paperAccount(), refetchInterval: 15000 })

  const [code, setCode] = useState('')
  const [price, setPrice] = useState('')
  const [qty, setQty] = useState('100')

  const refresh = () => qc.invalidateQueries({ queryKey: QK.paperAccount })

  const buy = useMutation({
    mutationFn: () => api.paperBuy(code.trim(), Number(price), Number(qty)),
    onSuccess: (r) => { if (r.status === 'ok') { toast('买入成功', 'success') } else { toast(r.reason || '买入失败', 'error') } refresh() },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const sell = useMutation({
    mutationFn: () => api.paperSell(code.trim(), Number(price), Number(qty)),
    onSuccess: (r) => { if (r.status === 'ok') { toast('卖出成功', 'success') } else { toast(r.reason || '卖出失败', 'error') } refresh() },
    onError: (e: Error) => toast(e.message, 'error'),
  })

  const d = acc.data
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <KpiTile label="总资产" value={d ? money(d.total_asset) : DASH} title="现金 + 持仓盯市值" />
        <KpiTile label="现金" value={d ? money(d.cash) : DASH} />
        <KpiTile label="持仓市值" value={d ? money(d.market_value) : DASH}
          sub={d && d.total_asset > 0 ? `仓位 ${(d.market_value / d.total_asset * 100).toFixed(1)}%` : ''} />
        <KpiTile label="总盈亏" value={d ? `${signMoney(d.total_pnl)} (${signPctNum(d.total_pnl_pct)})` : DASH}
          cls={d ? pnlClass(d.total_pnl) : 'text-foreground'} />
      </div>

      <section className="rounded-card border border-border bg-surface p-5">
        <h3 className="mb-3 text-sm font-semibold text-foreground">模拟下单</h3>
        {/* inputMode 只管手机弹哪种键盘(代码/数量整数键盘, 价格带小数点), 不改 type —— type=number 会动 value 类型与样式 */}
        <div className="flex flex-wrap items-end gap-2">
          <label className="text-xs text-secondary">代码
            <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="600519" inputMode="numeric"
              className="mt-1 block h-9 w-28 rounded border border-border bg-base px-2 text-sm" />
          </label>
          <label className="text-xs text-secondary">价格
            <input value={price} onChange={(e) => setPrice(e.target.value)} placeholder="1500" inputMode="decimal"
              className="mt-1 block h-9 w-28 rounded border border-border bg-base px-2 text-sm" />
          </label>
          <label className="text-xs text-secondary">数量
            <input value={qty} onChange={(e) => setQty(e.target.value)} placeholder="100" inputMode="numeric"
              className="mt-1 block h-9 w-24 rounded border border-border bg-base px-2 text-sm" />
          </label>
          <button onClick={() => buy.mutate()} disabled={!code || !price || buy.isPending}
            className="h-9 rounded bg-red-500 px-4 text-sm text-white disabled:opacity-50 max-md:h-11 max-md:px-6">买入</button>
          <button onClick={() => sell.mutate()} disabled={!code || !price || sell.isPending}
            className="h-9 rounded bg-green-600 px-4 text-sm text-white disabled:opacity-50 max-md:h-11 max-md:px-6">卖出</button>
        </div>
        <p className="mt-2 text-xs text-secondary">模拟盘: A股T+1(当日买入次日才可卖), 已扣真实交易成本。仅供研究/盯盘。</p>
      </section>

      <section className="rounded-card border border-border bg-surface p-5">
        <h3 className="mb-3 text-sm font-semibold text-foreground">持仓 {d ? `(${d.positions.length})` : ''}</h3>
        {d && d.positions.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="border-b border-border text-xs text-secondary">
                <tr>
                  <th className="py-2 text-left">证券</th>
                  <th className="text-right">持仓/可用</th>
                  <th className="text-right">成本</th>
                  <th className="text-right">现价</th>
                  <th className="text-right">市值</th>
                  <th className="text-right">盈亏</th>
                </tr>
              </thead>
              <tbody>
                {d.positions.map((p) => (
                  <tr key={p.code} className="border-b border-border/50">
                    <td className="py-2">
                      <div className="font-medium text-foreground">{p.name || p.code}</div>
                      <div className="text-xs text-secondary">{p.code}</div>
                    </td>
                    <td className="text-right">{p.qty}/{p.available_qty}</td>
                    <td className="text-right font-mono">{costPrice(p.cost_price)}</td>
                    <td className="text-right font-mono">{fmtPrice(p.last_price)}</td>
                    <td className="text-right">{money(p.market_value)}</td>
                    <td className={`text-right font-medium ${pnlClass(p.pnl)}`}>{signMoney(p.pnl)} ({signPctNum(p.pnl_pct)})</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <div className="py-4 text-center text-sm text-secondary">暂无持仓</div>}
      </section>

      <section className="rounded-card border border-border bg-surface p-5">
        <h3 className="mb-3 text-sm font-semibold text-foreground">近期买卖</h3>
        {d && d.recent_trades.length > 0 ? (
          <ul className="space-y-1 text-sm">
            {d.recent_trades.map((t, i) => (
              <li key={i} className="flex flex-wrap items-center justify-between gap-2 border-b border-border/40 py-1.5">
                <span>
                  <span className={t.side === 'BUY' ? 'text-bull' : 'text-bear'}>{t.side === 'BUY' ? '买' : '卖'}</span> {t.name || t.code} <span className="text-xs text-secondary">{t.code}</span>
                </span>
                <span className="text-secondary">{t.qty}股 @ {fmtPrice(t.price)} · 费{t.fee} · {t.date}{t.time ? ` ${t.time}` : ''}</span>
              </li>
            ))}
          </ul>
        ) : <div className="py-4 text-center text-sm text-secondary">暂无买卖记录</div>}
      </section>
    </div>
  )
}
