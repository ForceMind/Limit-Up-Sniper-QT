import { useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, Loader2, Lock, RefreshCw, Search } from 'lucide-react'
import { api, type FundInstrument, type KlineRow, type MinuteKlineRow } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { toLocalYMD } from '@/lib/date'
import { useCapabilities } from '@/lib/useSharedQueries'
import { EChartsCandlestick, type OHLC } from '@/components/EChartsCandlestick'
import { EChartsIntraday } from '@/components/EChartsIntraday'

function defaultRange() {
  const now = new Date()
  const end = toLocalYMD(now)   // 北京时区(评审R5): 防 UTC 偏一天
  const s = new Date(now)
  s.setMonth(s.getMonth() - 6)
  return { start: toLocalYMD(s), end }
}

function toOHLC(rows: KlineRow[]): OHLC[] {
  return rows
    .filter(r => r?.date != null && r.open != null && r.close != null)
    .map(r => ({
      date: typeof r.date === 'string' ? r.date.slice(0, 10) : String(r.date),
      open: Number(r.open),
      high: Number(r.high),
      low: Number(r.low),
      close: Number(r.close),
      volume: Number(r.volume ?? 0),
      ma5: r.ma5 != null ? Number(r.ma5) : null,
      ma10: r.ma10 != null ? Number(r.ma10) : null,
      ma20: r.ma20 != null ? Number(r.ma20) : null,
      ma60: r.ma60 != null ? Number(r.ma60) : null,
      macd_dif: r.macd_dif != null ? Number(r.macd_dif) : null,
      macd_dea: r.macd_dea != null ? Number(r.macd_dea) : null,
      macd_hist: r.macd_hist != null ? Number(r.macd_hist) : null,
      rsi_6: r.rsi_6 != null ? Number(r.rsi_6) : null,
      rsi_14: r.rsi_14 != null ? Number(r.rsi_14) : null,
      rsi_24: r.rsi_24 != null ? Number(r.rsi_24) : null,
      kdj_k: r.kdj_k != null ? Number(r.kdj_k) : null,
      kdj_d: r.kdj_d != null ? Number(r.kdj_d) : null,
      kdj_j: r.kdj_j != null ? Number(r.kdj_j) : null,
      boll_upper: r.boll_upper != null ? Number(r.boll_upper) : null,
      boll_lower: r.boll_lower != null ? Number(r.boll_lower) : null,
    }))
}

// 基金分类(按代码段): 用于左侧筛选与「涵盖 ETF/LOF/商品基金」呈现。
type FundKind = 'all' | 'etf' | 'lof' | 'commodity'

function classifyFund(item: FundInstrument): Exclude<FundKind, 'all'> {
  const code = String(item.code || item.symbol || '')
  // 商品基金(黄金/原油/有色等): 沪 518xxx(黄金)/ 深 159 中的商品类较杂, 主要按沪市 518 段 + 名称关键词。
  const name = String(item.name || '')
  if (/^518/.test(code) || /(黄金|原油|豆粕|有色|商品|能源化工|白银)/.test(name)) return 'commodity'
  // LOF: 深市 16xxxx / 沪市 501xxx / 502xxx
  if (/^16/.test(code) || /^50[12]/.test(code) || /LOF/i.test(name)) return 'lof'
  return 'etf'
}

const KIND_LABELS: Record<FundKind, string> = {
  all: '全部',
  etf: 'ETF',
  lof: 'LOF',
  commodity: '商品基金',
}

export function Funds() {
  const qc = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const [keyword, setKeyword] = useState('')
  const [kind, setKind] = useState<FundKind>('all')
  const symbolParam = searchParams.get('symbol') ?? ''
  const [selected, setSelected] = useState<string>(symbolParam)
  const [range, setRange] = useState(defaultRange)
  const [selectedDate, setSelectedDate] = useState<string | null>(null)
  const [linkedPrice, setLinkedPrice] = useState<number | null>(null)

  const caps = useCapabilities()
  const hasMinuteCap = !!caps.data?.capabilities?.['kline.minute.batch']

  const list = useQuery({
    queryKey: QK.fundList,
    queryFn: api.fundList,
  })

  const search = useQuery({
    queryKey: ['fund-search', keyword],
    queryFn: () => api.fundSearch(keyword, 80),
    enabled: keyword.trim().length > 0,
  })

  const baseRows: FundInstrument[] = useMemo(() => (
    keyword.trim()
      ? (search.data?.results ?? [])
      : (list.data?.results ?? [])
  ), [keyword, search.data, list.data])
  const rows = useMemo(
    () => (kind === 'all' ? baseRows : baseRows.filter(r => classifyFund(r) === kind)),
    [baseRows, kind],
  )

  const kindCounts = useMemo(() => {
    const all = list.data?.results ?? []
    const c: Record<FundKind, number> = { all: all.length, etf: 0, lof: 0, commodity: 0 }
    for (const r of all) c[classifyFund(r)]++
    return c
  }, [list.data?.results])

  const selectedSymbol = selected || rows[0]?.symbol || ''

  useEffect(() => {
    if (symbolParam && symbolParam !== selected) setSelected(symbolParam)
  }, [selected, symbolParam])

  const selectFund = (symbol: string) => {
    setSelected(symbol)
    setSearchParams({ symbol })
  }

  const daily = useQuery({
    queryKey: QK.fundDaily(selectedSymbol, range.start, range.end),
    queryFn: () => api.fundDaily(selectedSymbol, 180, range),
    enabled: !!selectedSymbol,
    placeholderData: (prev) => prev,
  })

  const minute = useQuery({
    queryKey: QK.fundMinute(selectedSymbol, selectedDate ?? ''),
    queryFn: () => api.fundMinute(selectedSymbol, selectedDate ?? undefined),
    enabled: !!selectedSymbol && !!selectedDate && hasMinuteCap,
    placeholderData: (prev) => prev,
  })

  const syncInstruments = useMutation({
    mutationFn: api.syncFundInstruments,
    onSuccess: () => qc.invalidateQueries({ queryKey: QK.fundList }),
  })

  const syncDaily = useMutation({
    mutationFn: () => api.syncFundDaily(365),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: QK.fundList })
      qc.invalidateQueries({ queryKey: ['fund-daily'] })
    },
  })

  const chartRows = useMemo(() => toOHLC(daily.data?.rows ?? []), [daily.data?.rows])
  const selectedInfo = rows.find(r => r.symbol === selectedSymbol) || daily.data?.fund_info
  const minuteRows: MinuteKlineRow[] = minute.data?.rows ?? []
  const selectedIdx = selectedDate ? chartRows.findIndex(r => r.date === selectedDate) : -1
  const prevClose = selectedIdx > 0
    ? chartRows[selectedIdx - 1].close
    : chartRows.length >= 2
      ? chartRows[chartRows.length - 2].close
      : undefined
  const lastClose = chartRows.length ? chartRows[chartRows.length - 1].close : null
  const prevOfLast = chartRows.length >= 2 ? chartRows[chartRows.length - 2].close : null
  const lastPct = lastClose != null && prevOfLast ? ((lastClose - prevOfLast) / prevOfLast) * 100 : null

  useEffect(() => {
    setSelectedDate(null)
    setLinkedPrice(null)
  }, [selectedSymbol])

  useEffect(() => {
    if ((!selectedDate || !chartRows.some(r => r.date === selectedDate)) && chartRows.length > 0 && daily.data?.symbol === selectedSymbol) {
      setSelectedDate(chartRows[chartRows.length - 1].date)
    }
  }, [chartRows, daily.data?.symbol, selectedDate, selectedSymbol])

  const renderFundItem = (item: FundInstrument) => {
    const active = item.symbol === selectedSymbol
    return (
      <button
        key={item.symbol}
        onClick={() => selectFund(item.symbol)}
        className={`w-full rounded-btn px-2 py-2 text-left transition-colors ${active ? 'bg-accent/15 text-foreground' : 'hover:bg-elevated text-secondary'}`}
      >
        <div className="flex items-center justify-between gap-2">
          <span className="truncate text-xs font-medium">{item.name || item.symbol}</span>
          <span className="rounded bg-elevated px-1 text-[9px] text-muted">{KIND_LABELS[classifyFund(item)]}</span>
        </div>
        <div className="mt-0.5 flex items-center justify-between text-[10px] font-mono text-muted">
          <span>{item.symbol}</span>
          <span>{item.exchange || ''}</span>
        </div>
      </button>
    )
  }

  return (
    <div className="h-full overflow-auto bg-base p-4">
      <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-lg font-semibold text-foreground">基金交易</h1>
          <p className="mt-1 text-xs text-muted">
            涵盖 ETF / LOF / 商品基金。基金使用独立 kline_etf_* parquet，与股票选股/策略链路隔离。
          </p>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <button
            onClick={() => syncInstruments.mutate()}
            disabled={syncInstruments.isPending}
            className="inline-flex items-center gap-1.5 rounded-btn bg-elevated px-3 py-1.5 text-xs text-secondary hover:text-foreground disabled:opacity-50"
          >
            {syncInstruments.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
            同步基金列表
          </button>
          <button
            onClick={() => syncDaily.mutate()}
            disabled={syncDaily.isPending}
            className="inline-flex items-center gap-1.5 rounded-btn bg-accent px-3 py-1.5 text-xs font-medium text-base hover:bg-accent/90 disabled:opacity-50"
          >
            {syncDaily.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
            同步基金日K
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[16rem_1fr]">
        <aside className="rounded-card border border-border bg-surface p-3">
          <div className="relative mb-3">
            <Search className="pointer-events-none absolute left-2 top-2 h-3.5 w-3.5 text-muted" />
            <input
              value={keyword}
              onChange={e => setKeyword(e.target.value)}
              placeholder="搜索基金代码/名称"
              className="w-full rounded-btn border border-border bg-base py-1.5 pl-7 pr-2 text-xs text-foreground outline-none focus:border-accent"
            />
          </div>
          <div className="mb-3 flex flex-wrap gap-1">
            {(['all', 'etf', 'lof', 'commodity'] as FundKind[]).map(k => (
              <button
                key={k}
                onClick={() => setKind(k)}
                className={`rounded-btn px-2 py-1 text-[11px] transition-colors ${kind === k ? 'bg-accent/15 text-foreground' : 'bg-elevated text-muted hover:text-secondary'}`}
              >
                {KIND_LABELS[k]}<span className="ml-1 text-[9px] opacity-70">{kindCounts[k]}</span>
              </button>
            ))}
          </div>
          <div className="max-h-[calc(100vh-22rem)] space-y-1 overflow-auto pr-1">
            {(list.isLoading || search.isLoading) && <div className="py-4 text-center text-xs text-muted">加载中…</div>}
            {!list.isLoading && rows.length === 0 && (
              <div className="rounded-btn bg-elevated p-3 text-xs text-muted">
                {keyword.trim() ? '无匹配基金。' : '暂无基金数据，先点击“同步基金列表”。'}
              </div>
            )}
            {rows.map(renderFundItem)}
          </div>
        </aside>

        <main className="min-w-0 rounded-card border border-border bg-surface p-3">
          <div className="mb-3 flex items-center justify-between gap-3">
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <Activity className="h-4 w-4 text-accent" />
                <h2 className="truncate text-sm font-semibold text-foreground">
                  {selectedInfo?.name || selectedSymbol || '未选择基金'}
                </h2>
                {selectedSymbol && <span className="font-mono text-xs text-muted">{selectedSymbol}</span>}
                {lastClose != null && <span className="font-mono text-xs text-foreground">{lastClose.toFixed(3)}</span>}
                {lastPct != null && <span className={`font-mono text-xs ${lastPct >= 0 ? 'text-bull' : 'text-bear'}`}>{lastPct.toFixed(2)}%</span>}
              </div>
              <div className="mt-1 text-xs text-muted">
                共 {kindCounts.all} 只基金 · 日K来源 {daily.data?.source ?? '--'}
              </div>
            </div>
            <div className="flex items-center gap-2 text-xs">
              <input
                type="date"
                value={range.start}
                onChange={e => setRange(r => ({ ...r, start: e.target.value }))}
                className="rounded-btn border border-border bg-base px-2 py-1 text-secondary outline-none focus:border-accent"
              />
              <span className="text-muted">至</span>
              <input
                type="date"
                value={range.end}
                onChange={e => setRange(r => ({ ...r, end: e.target.value }))}
                className="rounded-btn border border-border bg-base px-2 py-1 text-secondary outline-none focus:border-accent"
              />
            </div>
          </div>

          {daily.isLoading && <div className="py-10 text-center text-sm text-muted">日K加载中…</div>}
          {daily.isError && <div className="py-4 text-sm text-danger">基金日K加载失败</div>}
          {!daily.isLoading && !daily.isError && chartRows.length === 0 && (
            <div className="rounded-card bg-elevated p-6 text-center text-sm text-muted">
              暂无日K数据。可以先同步基金日K，或选择其他基金。
            </div>
          )}
          {chartRows.length > 0 && (
            <div className="flex items-start gap-3">
              <div className="min-w-0 flex-1">
                <EChartsCandlestick
                  data={chartRows}
                  height={620}
                  showMA={true}
                  showInfoBar={true}
                  showMarkers={false}
                  symbol={selectedSymbol}
                  linkedPrice={linkedPrice}
                  onDateClick={setSelectedDate}
                  visibleBars={48}
                  activeIndicators={['vol', 'macd']}
                />
              </div>
              <div className="min-w-0 flex-1 border-l border-border pl-3" style={{ height: 620 }}>
                {!hasMinuteCap ? (
                  <div className="flex h-full flex-col items-center justify-center gap-2 text-center">
                    <Lock className="h-5 w-5 text-muted" />
                    <div className="text-xs text-secondary">当前数据源暂无分时数据</div>
                    <div className="text-[10px] text-muted">数据源提供分钟K后自动开启</div>
                  </div>
                ) : (
                  <>
                    {minute.isLoading && <div className="py-2 text-xs text-muted">分时加载中…</div>}
                    {!minute.isLoading && minuteRows.length === 0 && (
                      <div className="flex h-full items-center justify-center text-xs text-muted">
                        暂无分时数据
                      </div>
                    )}
                    {minuteRows.length > 0 && (
                      <EChartsIntraday
                        data={minuteRows}
                        height={620}
                        prevClose={prevClose}
                        date={selectedDate ?? undefined}
                        symbol={selectedSymbol}
                        showLimitLines={false}
                        showAvgLine={false}
                        onPriceHover={setLinkedPrice}
                      />
                    )}
                  </>
                )}
              </div>
            </div>
          )}
        </main>
      </div>
    </div>
  )
}
