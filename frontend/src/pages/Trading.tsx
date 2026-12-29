
import { useMemo } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { PageHeader } from '@/components/PageHeader'
import { MarketGateBar } from '@/components/MarketGateBar'
import { KpiTile } from '@/components/models/KpiTile'
import { PortfolioPnlChart, buildPortfolioPnl } from '@/components/models/PortfolioPnlChart'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { AllPositions } from './trading/AllPositions'
import { TradeFlow } from './trading/TradeFlow'
import { ManualPaper } from './trading/ManualPaper'
import { DASH, TODAY_PNL_HINT, capTier, money, pct, pnlClass, signMoney, signPctNum } from './models/shared'

const TABS: [string, string][] = [
  ['models', '模型交易'], ['positions', '全部持仓'], ['flow', '成交流水'], ['paper', '手动模拟盘'],
]

/** 模型交易总览 — 所有上架模型的模拟盘账户实况 + 合计 KPI 条。 */
function ModelAccountsPanel() {
  const navigate = useNavigate()
  const q = useQuery({
    queryKey: QK.modelAccounts,
    queryFn: () => api.modelAccounts(),
    refetchInterval: 30000,
  })
  // 阶段2: 组合盈亏曲线的数据源(逐日盯市权益)。与 accounts 分开查 —— 那个 30s 轮询,
  // 这个明显更重且不需要秒级新鲜度。
  const rt = useQuery({
    queryKey: QK.modelsRuntimeSummary,
    queryFn: () => api.modelsRuntimeSummary({ listed_only: true, equity_points: 400 }),
    staleTime: 60_000,
  })
  const rtItems = rt.data?.items
  const pnlSeries = useMemo(
    () => buildPortfolioPnl((rtItems ?? [])
      .filter(x => (x.equity.curve?.length ?? 0) >= 2)
      .map(x => ({ initial_capital: x.initial_capital, curve: x.equity.curve }))),
    [rtItems])
  /** 有逐日快照的模型数 / 上架模型总数 —— 曲线覆盖度必须写出来, 否则会被当成全量 */
  const curveCov = (rtItems ?? []).filter(x => (x.equity.curve?.length ?? 0) >= 2).length

  const items = q.data?.items ?? []
  const sumAsset = items.reduce((s, m) => s + m.total_asset, 0)
  const sumPnl = items.reduce((s, m) => s + m.total_pnl, 0)
  const sumCapital = items.reduce((s, m) => s + m.initial_capital, 0)
  const sumMv = items.reduce((s, m) => s + m.market_value, 0)
  const sumCash = items.reduce((s, m) => s + m.cash, 0)
  const sumPos = items.reduce((s, m) => s + m.n_positions, 0)
  // 今日盈亏拿不到基线的模型**不计入合计**(不用 0 顶替), 并把覆盖度写在小注里。
  const todayCov = items.filter(m => m.today_pnl != null)
  const sumToday = todayCov.reduce((s, m) => (m.today_pnl == null ? s : s + m.today_pnl), 0)

  return (
    <div className="space-y-4">
      {/* 合计 KPI 条 —— 数字由下表逐行加总, 不另开一个接口 */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        <KpiTile label="合计总资产" value={money(sumAsset)} emphasis
          sub={`本金 ${money(sumCapital)} · ${items.length} 个上架模型`}
          title="Σ 各上架模型的总资产(现金 + 持仓盯市值)。/api/models/accounts 只覆盖已上架模型。" />
        <KpiTile label="合计今日盈亏" value={todayCov.length ? signMoney(sumToday) : DASH} emphasis
          cls={todayCov.length ? pnlClass(sumToday) : 'text-secondary'}
          sub={`覆盖 ${todayCov.length}/${items.length} 个模型${todayCov[0]?.today_pnl_base_date ? ` · 基线 ${todayCov[0].today_pnl_base_date}` : ''}`}
          title="Σ(当前总资产 − 上一交易日收盘权益快照)。没有基线快照的模型不计入 —— 不用 0 顶替。" />
        <KpiTile label="合计累计盈亏" value={signMoney(sumPnl)} cls={pnlClass(sumPnl)}
          sub={sumCapital > 0 ? signPctNum(sumPnl / sumCapital * 100) : ''}
          title="Σ(当前总资产 − 初始资金)。" />
        <KpiTile label="合计持仓市值" value={money(sumMv)}
          sub={`仓位 ${sumAsset > 0 ? (sumMv / sumAsset * 100).toFixed(1) : '0.0'}% · ${sumPos} 个持仓`}
          title="Σ(各模型持仓数量 × 最新价)。仓位 = 合计持仓市值 ÷ 合计总资产。" />
        <KpiTile label="合计现金" value={money(sumCash)}
          sub={`空仓比例 ${sumAsset > 0 ? (sumCash / sumAsset * 100).toFixed(1) : '0.0'}%`}
          title="Σ 各模型账户现金。" />
      </div>

      <section className="rounded-card border border-border bg-surface">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border px-4 py-2.5">
          <h3 className="text-sm font-semibold text-foreground">组合盈亏曲线</h3>
          <span className="text-[11px] text-secondary">
            Σ(各模型当日盯市权益 − 该模型初始本金) · 模型入列前那几天不计入(盈亏为 0), 缺失日按前值补齐
          </span>
          {rtItems && (
            <span className="ml-auto text-[11px] text-secondary"
              title="只有落了至少 2 个交易日权益快照的模型才能进曲线">
              覆盖 {curveCov}/{rtItems.length} 个上架模型
            </span>
          )}
        </div>
        <div className="p-3">
          {rt.isLoading ? <div className="py-10 text-center text-xs text-secondary">加载中…</div>
          : rt.isError ? <div className="py-10 text-center text-xs text-danger">运行摘要加载失败, 画不出组合曲线</div>
          : <PortfolioPnlChart data={pnlSeries}
              emptyHint="上架模型都还没有足够的逐日权益快照(每个至少 2 个交易日)" />}
        </div>
      </section>

      <section className="rounded-card border border-border bg-surface">
        <div className="flex flex-wrap items-baseline gap-x-3 border-b border-border px-4 py-2.5">
          <h3 className="text-sm font-semibold text-foreground">上架模型交易总览 ({items.length})</h3>
          <span className="text-[11px] text-secondary">
            平台每个交易日自动运行上架模型(盘中信号实时买入 · 盘后 16:30 统一运作) ·
            点行看该模型持仓 · 点模型名进模型详情页审阅
          </span>
        </div>
        {q.isLoading ? <div className="py-6 text-center text-sm text-secondary">加载中…</div>
        : q.isError ? <div className="py-6 text-center text-sm text-danger">加载失败</div>
        : items.length === 0 ? <div className="py-6 text-center text-sm text-secondary">暂无上架模型 — 到「模型库」上架</div>
        : (
          <>
            {/* 桌面: 表格 */}
            <div className="hidden overflow-x-auto md:block">
              <table className="w-full text-sm">
                <thead className="border-b border-border text-xs text-secondary">
                  <tr>
                    <th className="py-2 pl-4 text-left">模型</th>
                    <th className="text-right">资金档</th>
                    <th className="text-right">总资产</th>
                    <th className="text-right">今日盈亏</th>
                    <th className="text-right">累计盈亏</th>
                    <th className="text-right">持仓市值</th>
                    <th className="text-right">仓位</th>
                    <th className="text-right">持仓</th>
                    <th className="text-right">今日交割</th>
                    <th className="pr-4 text-right">累计交易</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((m) => (
                    <tr key={m.id} className="cursor-pointer border-b border-border/50 hover:bg-base/40"
                      onClick={() => navigate(`/trading?tab=positions&model=${m.id}`)}>
                      <td className="py-2 pl-4">
                        <Link to={`/models/${m.id}`} onClick={e => e.stopPropagation()}
                          className="font-medium text-foreground hover:underline">{m.name} ›</Link>
                        <div className="text-xs text-secondary">
                          {m.engine === 'intraday_engine' ? '盘中引擎' : m.engine === 'external_rebalance' ? '组合调仓' : '日线引擎'}
                          {' · '}{m.source === 'evolution' ? '进化' : m.source === 'nn' ? '神经网络' : m.source === 'gbdt' ? 'GBDT' : '基座'}
                        </div>
                      </td>
                      <td className="text-right">{capTier(m.initial_capital)}</td>
                      <td className="text-right font-mono">{money(m.total_asset)}</td>
                      <td className={`text-right font-medium ${m.today_pnl == null ? 'text-secondary' : pnlClass(m.today_pnl)}`}
                        title={TODAY_PNL_HINT[m.today_pnl_status] || (m.today_pnl_base_date ? `基线: ${m.today_pnl_base_date} 收盘权益` : '')}>
                        {m.today_pnl == null
                          ? <span className="cursor-help">—</span>
                          : <>{signMoney(m.today_pnl)} ({signPctNum(m.today_pnl_pct ?? 0)}){m.today_pnl_status === 'cost_fallback_baseline' && <span className="cursor-help text-amber-800 dark:text-amber-500">*</span>}</>}
                      </td>
                      <td className={`text-right font-medium ${pnlClass(m.total_pnl)}`}>{signMoney(m.total_pnl)} ({signPctNum(m.total_pnl_pct ?? 0)})</td>
                      <td className="text-right font-mono text-secondary">{money(m.market_value)}</td>
                      <td className="text-right font-mono text-secondary" title="仓位 = 持仓市值 ÷ 总资产">
                        {m.total_asset > 0 ? pct(m.market_value / m.total_asset) : DASH}
                      </td>
                      <td className="text-right">{m.n_positions}</td>
                      {/* 笔数不是盈亏 —— 品牌红在本平台是涨/盈语义, 拿它渲染"今天成交了几笔"
                          等于把一个中性计数染成利好。加粗足以把"今天有动作"的行挑出来。 */}
                      <td className="text-right">{m.today_trades > 0 ? <span className="font-medium text-foreground">{m.today_trades}</span> : <span className="text-secondary">0</span>}</td>
                      <td className="pr-4 text-right text-secondary">{m.n_trades_total}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* 手机: 卡片(<768px 表格列太多, 横滚也读不下来) */}
            <div className="space-y-2 p-3 md:hidden">
              {items.map((m) => (
                <div key={m.id} onClick={() => navigate(`/trading?tab=positions&model=${m.id}`)}
                  className="cursor-pointer rounded border border-border bg-base/40 p-2.5">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <Link to={`/models/${m.id}`} onClick={e => e.stopPropagation()}
                        className="block truncate text-sm font-medium text-foreground hover:underline">{m.name} ›</Link>
                      <div className="text-[10px] text-secondary">
                        {capTier(m.initial_capital)} · {m.n_positions} 持仓 · 今日交割 {m.today_trades}
                      </div>
                    </div>
                    <div className="text-right">
                      <div className="font-mono text-sm">{money(m.total_asset)}</div>
                      <div className={`font-mono text-[11px] ${pnlClass(m.total_pnl)}`}>
                        {signMoney(m.total_pnl)} ({signPctNum(m.total_pnl_pct ?? 0)})
                      </div>
                    </div>
                  </div>
                  <div className="mt-1 flex items-center justify-between text-[11px]">
                    <span className="text-secondary">今日盈亏</span>
                    <span className={m.today_pnl == null ? 'cursor-help text-secondary' : `font-mono ${pnlClass(m.today_pnl)}`}
                      title={TODAY_PNL_HINT[m.today_pnl_status] || ''}>
                      {m.today_pnl == null ? '—' : `${signMoney(m.today_pnl)} (${signPctNum(m.today_pnl_pct ?? 0)})`}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          </>
        )}
      </section>
    </div>
  )
}

export function Trading() {
  const [sp, setSp] = useSearchParams()
  const tab = TABS.some(t => t[0] === sp.get('tab')) ? sp.get('tab')! : 'models'
  // 点页签按钮是"我要看这个视图"的显式选择, 顺带清掉可能带进来的 model 筛选
  // (不然从模型行点进「全部持仓」后, 再点别的页签, model 参数会一直挂在 URL 上)。
  const setTab = (t: string) => { const n = new URLSearchParams(sp); n.set('tab', t); n.delete('model'); setSp(n) }

  return (
    <div className="flex h-full flex-col">
      <PageHeader title="交易" subtitle="模型自动交易总览 + 手动模拟盘 · A股T+1 · 真实成本" />
      <MarketGateBar />

      <div className="flex-1 overflow-auto px-5 py-6">
        <div className="mx-auto max-w-7xl space-y-5">
          <div className="flex w-fit flex-wrap gap-1 rounded-btn bg-elevated p-1">
            {TABS.map(([k, label]) => (
              <button key={k} onClick={() => setTab(k)}
                className={`h-8 rounded px-4 text-sm transition-colors max-md:h-11 ${tab === k ? 'bg-surface text-foreground shadow' : 'text-secondary'}`}>
                {label}
              </button>
            ))}
          </div>

          {tab === 'models' && <ModelAccountsPanel />}
          {tab === 'positions' && <AllPositions />}
          {tab === 'flow' && <TradeFlow />}
          {tab === 'paper' && <ManualPaper />}
        </div>
      </div>
    </div>
  )
}
