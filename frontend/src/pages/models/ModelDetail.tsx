/**
 * 模型详情页 `/models/:id`(阶段1): 页头 + KPI + 五个页签(业绩/持仓/交割/决策/档案)。
 *
 * 页内页签走 `?tab=`(useSearchParams), 浏览器前进后退可用、链接可分享。
 *
 * 数据来源与阶段边界:
 * - 运行指标(live_metrics)**只有列表接口 `/api/models` 有**。命中列表缓存就用它;
 *   没命中(直接开链接且列表还没拉过)退到 `/api/models/{id}` —— 那个接口只有 to_json(),
 *   于是运行指标位置显示「运行数据未加载」而不是 0。
 * - 今日盈亏只有 `/api/models/accounts` 算, 且只覆盖已上架模型; 不在里面的显示「—」。
 * - 逐日盯市权益曲线 / 同期市场 / 超额 / 生命周期审计事件是**阶段2** 的接口, 这里不画,
 *   也不用别的口径冒充。
 */
import { useSearchParams, useNavigate, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { PageHeader } from '@/components/PageHeader'
import { MarketGateBar } from '@/components/MarketGateBar'
import { KpiTile } from '@/components/models/KpiTile'
import { ApiError, api, type QuantModel } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { LifecycleActions } from './LifecycleActions'
import { PerformanceTab } from './tabs/Performance'
import { PositionsTab } from './tabs/Positions'
import { LedgerTab } from './tabs/Ledger'
import { DecisionsTab } from './tabs/Decisions'
import { ProfileTab } from './tabs/Profile'
import {
  DASH, Dash, DsrBadge, PboBadge, SourceBadge, StatusBadge, TODAY_PNL_HINT,
  capTier, dayDiff, fmtWinRate, money, pct, pctDrawdown, pnlClass, signMoney, signPct, signPctNum,
} from './shared'

const TABS: [string, string][] = [
  ['performance', '业绩'], ['positions', '持仓'], ['ledger', '交割'], ['decisions', '决策'], ['profile', '档案'],
]

const NO_LIVE = '该模型没有实盘成交(live_metrics.has_live=false), 那里的 0 是字段默认值而不是量出来的结果'
const NOT_LOADED = '运行指标只有 /api/models 列表接口带 live_metrics; 本页是直接打开的, 列表还没拉到 —— 回一次模型库即可加载'

export function ModelDetail() {
  const { id = '' } = useParams()
  const navigate = useNavigate()
  const [sp, setSp] = useSearchParams()
  const tab = TABS.some(t => t[0] === sp.get('tab')) ? sp.get('tab')! : 'performance'
  const setTab = (t: string) => { const n = new URLSearchParams(sp); n.set('tab', t); setSp(n) }

  const listQ = useQuery({ queryKey: QK.models, queryFn: () => api.models() })
  const fromList = listQ.data?.models.find(x => x.id === id)
  const oneQ = useQuery({
    queryKey: QK.modelOne(id), queryFn: () => api.modelGet(id),
    enabled: !!id && !listQ.isLoading && !fromList,
  })
  const m: QuantModel | undefined = fromList ?? oneQ.data
  const lm = fromList?.live_metrics          // 单模型接口没有这个字段, 不能从 oneQ 拿

  const accQ = useQuery({ queryKey: QK.modelAccount(id), queryFn: () => api.modelAccount(id), enabled: !!id })
  const accountsQ = useQuery({ queryKey: QK.modelAccounts, queryFn: () => api.modelAccounts(), staleTime: 60_000 })
  const row = accountsQ.data?.items.find(x => x.id === id)

  if (listQ.isLoading || oneQ.isLoading) {
    return <div className="p-10 text-center text-sm text-secondary">加载中…</div>
  }
  if (!m) {
    // 判 HTTP 状态一律看状态码, 不猜文案: 404 才是"真的没有这个模型",
    // 其它错误(网络/500/超时)是"加载失败"——两者绝不能显示同一句话,
    // 前者引导用户回列表, 后者应该引导用户重试。
    const notFound = oneQ.error instanceof ApiError && oneQ.error.status === 404
    const loadFailed = !notFound && (listQ.isError || oneQ.isError)
    return (
      <div className="flex h-full flex-col">
        <PageHeader title="量化模型" subtitle="模型详情" />
        <div className="p-10 text-center">
          <div className={`text-sm ${loadFailed ? 'text-danger' : 'text-foreground'}`}>
            {loadFailed ? '模型详情加载失败' : '没有这个模型'}
          </div>
          <div className="mt-1 text-xs text-secondary">
            {loadFailed ? '列表与单模型接口都请求出错, 不代表这个模型不存在 —— 刷新重试。' : `id=${id}`}
          </div>
          {loadFailed
            ? <button onClick={() => { listQ.refetch(); oneQ.refetch() }}
                className="mt-4 h-8 rounded border border-border px-4 text-xs">重试</button>
            : <button onClick={() => navigate('/models')} className="mt-4 h-8 rounded border border-border px-4 text-xs">‹ 回模型库</button>}
        </div>
      </div>
    )
  }

  const acc = accQ.data
  const marketValue = acc?.market_value ?? 0
  const totalAsset = lm?.has_live ? lm.total_asset : acc?.total_asset
  const posPct = totalAsset ? marketValue / totalAsset : null
  const today = new Date().toISOString().slice(0, 10)
  const listedDays = m.listed && m.listed_at ? dayDiff(m.listed_at.slice(0, 10), today) : null

  return (
    <div className="flex h-full flex-col">
      <PageHeader title="量化模型" subtitle="模型详情 · 业绩 / 持仓 / 交割 / 决策 / 档案" />
      <MarketGateBar />
      <div className="flex-1 overflow-auto px-5 py-5">
        <div className="mx-auto max-w-7xl space-y-4">
          {/* 页头 */}
          <div className="rounded-card border border-border bg-surface p-4">
            <div className="flex flex-wrap items-start gap-x-3 gap-y-2">
              <button onClick={() => navigate('/models')}
                className="h-8 shrink-0 rounded border border-border px-2.5 text-xs hover:bg-base">‹ 模型库</button>
              <div className="min-w-[12rem] flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-base font-semibold text-foreground">{m.name}</span>
                  <StatusBadge m={m} /><SourceBadge source={m.source} />
                  <DsrBadge m={m.metrics} applicable={m.dsr_applicable !== false} /><PboBadge m={m.metrics} />
                </div>
                <div className="mt-0.5 text-[11px] text-secondary">
                  {m.listed
                    ? (m.listed_at
                      ? <>上架 {m.listed_at.slice(0, 10)}{listedDays != null && <> · 已上架 <b className="text-foreground">{listedDays}</b> 天(自然日)</>}</>
                      : <>已上架 · 上架日 <Dash why="该模型 listed=true 但 listed_at 是空串(存量记录)" /></>)
                    : m.trial_started_at
                      ? <>试运行起 {m.trial_started_at.slice(0, 10)}</>
                      : <>未上架</>}
                  {' · 策略 '}{m.genome.strategy_id}
                  {' · 资金档 '}{capTier(m.initial_capital)}
                  {m.created_at ? ` · 训练于 ${m.created_at.slice(0, 10)}` : ''}
                  {' · '}<span className="font-mono">{m.id}</span>
                </div>
              </div>
              <LifecycleActions m={m} onDeleted={() => navigate('/models')} />
            </div>

            {/* KPI */}
            <div className="mt-3 grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-7">
              <KpiTile label="总资产" value={totalAsset != null ? money(totalAsset) : DASH} emphasis
                sub={acc ? `现金 ${money(acc.cash)} · 持仓市值 ${money(marketValue)}` : ''}
                title="总资产 = 现金 + 持仓盯市值(来自 /api/models/{id}/account 的账户快照)。" />
              <KpiTile label="累计收益" value={lm?.has_live ? signPct(lm.total_return) : <Dash why={fromList ? NO_LIVE : NOT_LOADED} />} emphasis
                cls={lm?.has_live ? pnlClass(lm.total_return) : ''}
                sub={lm?.has_live ? `${signMoney(lm.total_pnl ?? 0)} / 本金 ${money(m.initial_capital)}` : `本金 ${money(m.initial_capital)}`}
                title="累计收益率 = live_metrics.total_return = total_pnl ÷ 初始资金。" />
              <KpiTile label="今日盈亏"
                value={row
                  ? (row.today_pnl == null
                    ? <Dash why={TODAY_PNL_HINT[row.today_pnl_status] || '后端未给今日盈亏'} />
                    : <>{signMoney(row.today_pnl)}<span className="ml-1 text-xs">({signPctNum(row.today_pnl_pct ?? 0)})</span></>)
                  : <Dash why={accountsQ.isError ? 'accounts 接口请求失败, 不代表没有今日盈亏 —— 刷新重试'
                      : '/api/models/accounts 只覆盖已上架模型, 该模型不在其中'} />}
                cls={row?.today_pnl != null ? pnlClass(row.today_pnl) : ''}
                sub={row?.today_pnl_base_date ? `基线 ${row.today_pnl_base_date} 收盘权益` : ''}
                title="今日盈亏 = 当前盯市总资产 − 上一交易日收盘权益快照; 拿不到基线时显示「—」而不是 0。" />
              <KpiTile label="实盘最大回撤" value={lm?.has_live ? pctDrawdown(lm.max_drawdown) : <Dash why={fromList ? NO_LIVE : NOT_LOADED} />}
                cls="text-secondary"
                sub={lm?.has_live ? `来源 ${lm.drawdown_source === 'equity_curve' ? '逐日盯市权益' : (lm.drawdown_source || '未标注')}` : ''}
                title="实盘最大回撤统一显示幅度(训练指标是负数、实盘是正数, 两套符号在展示边界收口)。" />
              <KpiTile label="胜率 · 平仓笔数" value={lm?.has_live ? `${fmtWinRate(lm.win_rate, lm.n_trades)} · ${lm.n_trades}` : <Dash why={fromList ? NO_LIVE : NOT_LOADED} />}
                sub={lm?.has_live ? `委托 ${lm.n_orders} 笔` : ''}
                title={'平仓笔数 = 有已实现盈亏的卖出记录数(部分减仓也算一笔), 胜率 = 其中盈利的占比 —— 直接取 live_metrics。'
                  + (lm?.has_live && lm.n_trades === 0 ? ' 这个模型还没有平仓记录, 算不出胜率 —— win_rate 里的 0 是字段默认值, 所以显示「—」。' : '')} />
              <KpiTile label="持仓 · 仓位"
                value={`${acc ? acc.positions.length : (lm?.positions ?? 0)} 只 · ${posPct != null ? pct(posPct) : DASH}`}
                sub={lm?.has_live ? `今日交割 ${lm.today_trades ?? 0} 笔` : ''}
                title="仓位 = Σ(持仓数量 × 最新价) ÷ 总资产。" />

              <KpiTile label="训练夏普" value={m.metrics.sharpe.toFixed(2)}
                sub={m.metrics.n_trials === 0 && m.metrics.max_drawdown === 0
                  ? '训练回撤 —(该训练路径未回写回测统计)'
                  : `${m.metrics.n_trials} 次试验 · 训练回撤 ${pctDrawdown(m.metrics.max_drawdown)}`}
                title="训练期回测指标(与上面的运行数据是两回事)。" />
            </div>
            {!fromList && (
              <div className="mt-2 text-[11px] text-warning" title={NOT_LOADED}>
                ⚠ 运行数据未加载 —— 单模型接口不带 live_metrics, 相关位置显示「—」
              </div>
            )}
          </div>


          <div className="sticky -top-5 z-10 bg-base">
            <div className="flex flex-wrap gap-1 rounded-btn bg-elevated p-1 w-fit">
              {TABS.map(([k, label]) => (
                <button key={k} onClick={() => setTab(k)}
                  className={`h-8 rounded px-4 text-sm transition-colors max-md:h-11 ${tab === k ? 'bg-surface text-foreground shadow' : 'text-secondary'}`}>
                  {label}
                </button>
              ))}
            </div>
          </div>

          {tab === 'performance' && <PerformanceTab id={id} m={m} />}
          {tab === 'positions' && <PositionsTab id={id} />}
          {tab === 'ledger' && <LedgerTab id={id} />}
          {tab === 'decisions' && <DecisionsTab id={id} m={m} />}
          {tab === 'profile' && <ProfileTab id={id} m={m} lm={lm} />}
        </div>
      </div>
    </div>
  )
}
