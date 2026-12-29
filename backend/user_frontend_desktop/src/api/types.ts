/**
 * 后端载荷类型 —— 字段名逐个对照**真实实现**抄来, 不是猜的:
 *   trading_account      backend/app/api/user_bff/common.py::_account_payload
 *   持仓行               backend/app/services/paper_account.py::PaperAccount.snapshot
 *   成交行               common.py::_enrich_trade
 *   followed_model       backend/app/api/user_bff/snapshot.py::_model_to_front
 *   followed_model.portfolio        snapshot.py::_portfolio_payload
 *   followed_model.live_metrics     backend/app/services/live_metrics.py::compute
 *   /api/front/snapshot  snapshot.py::_snapshot_payload
 *   /api/front/model_actions        backend/app/api/user_bff/account.py::front_model_actions
 * 市场侧类型按 /api/quant/* 的服务端响应归纳。
 *
 * 一律用可选 / null 表达"后端可能不给", 不给默认值 —— 默认值会把"没数据"伪装成 0。
 */

/**
 * 开发桩来源标记 —— **只有** scripts/dev_stub_user.py 会往响应里加 `_stub`,
 * 真后端一律不带。前端据此显示"这一页是桩数据"的横幅(铁律2: 回退必须带来源标记)。
 */
export interface StubMark {
  origin: string
  note: string
}

// ——— 账户 ———————————————————————————————————————————————

export interface PositionRow {
  code: string
  name: string
  qty: number
  available_qty: number
  cost_price: number
  last_price: number
  market_value: number
  pnl: number
  pnl_pct: number
  /** 'realtime' | 'cost_fallback' —— 缺价时 pnl 恰好为 0, 前端必须据此显示「—」 */
  price_source: string
  priced: boolean
  pnl_amount?: number
  frozen_qty?: number
  entry_date?: string
  pending_entry_dates?: string[]
}

export interface DealRow {
  deal_id: string
  date: string
  time?: string
  code: string
  name: string
  side: string
  /** 「买入」/「卖出」/「同步持仓」 —— 账本只有 side, direction 是后端补的展示字段 */
  direction: string
  price: number
  qty: number
  amount?: number
  total_fee?: number
  commission?: number
  stamp_duty?: number
  transfer_fee?: number
  impact_cost?: number
  realized_pnl?: number
  net_amount?: number
  reason?: string
  seed_sync?: boolean
  excluded_from_stats?: boolean
}

/**
 * 已清仓(建仓→归零的一整段周期), 字段名逐个对照
 * backend/app/services/position_lifecycle.py::_summarize_cycle 抄来。
 * holding_days 脏日期(旧版本遗留)算不出时后端如实给 null, 不编数字。
 */
export interface ClosedPosition {
  code: string
  name: string
  entry_date: string
  entry_time: string
  exit_date: string
  exit_time: string
  holding_days: number | null
  buy_count: number
  sell_count: number
  total_buy_amount: number
  total_sell_amount: number
  total_fee: number
  net_pnl: number
  entry_reason: string
  exit_reason: string
  /** 该笔周期内的逐笔明细(交割单"明细"弹层用) */
  trades: Array<{
    date: string
    time: string
    side: string
    price: number | null
    qty: number | null
    amount: number | null
  }>
}


export interface OrderRow {
  id: string
  code?: string
  name?: string
  side?: string
  status?: string
  quantity?: number
  filled_qty?: number
  remaining_qty?: number
  reference_price?: number
  avg_fill_price?: number
  amount?: number
  submitted_at?: string
  updated_at?: string
}

/**
 * 风控拒单一条, 字段名逐个对照
 * backend/app/api/user_bff/common.py::_risk_rejections_for 抄来。
 *
 * ⚠️ 只有这 9 个字段是真的 —— 全仓 grep 过, `score`/`risk`/`required_sources` 这几个
 * 旧 PC 模板也读的字段在后端从未被赋过值(不是这次漏了, 是从来没有过), 所以桌面版
 * RiskRejectionsPanel 不设这几列。
 */
export interface RiskRejectionRow {
  id: string
  code: string
  name: string
  side: string
  qty?: number | null
  price?: number | null
  date: string
  reasons: string[]
  reason: string
}

/**
 * 每日复盘里一笔买入的结局, 字段逐个对照 common.py::_build_plan_history 抄来。
 *
 * ⚠️ 配对是 FIFO **按笔**不按股数: 一笔卖单只消掉最早的一笔未平买单。
 * 已卖出: pnl 优先取卖单账本的 realized_pnl(含费用), 没有时按价差×股数估。
 * 持有中: 按现价算浮动; **拿不到现价时 pnl_pct/pnl/last_price 全是 null**(例如已清仓、
 * 行情里查不到这只票) —— 界面必须显示「—」, 不能当成 0。
 */
export interface PlanOutcome {
  buy_date: string
  buy_price: number | null
  qty: number
  status: '持有中' | '已卖出' | (string & {})
  pnl_pct: number | null
  pnl: number | null
  /** 以下三项只在已卖出时有 */
  sell_date?: string
  sell_price?: number | null
  sell_reason?: string
  /** 只在持有中时有; 取不到现价时是 null */
  last_price?: number | null
}

/** 每日复盘里的一笔买入(后端沿用旧名 signal, 实际是**已成交的买单**, 不含"计划了没买"的信号) */
export interface PlanSignal {
  code: string
  name: string
  /** 成交记录里通常不带分数, 多数时候是 null */
  buy_score: number | null
  /** 「YYYY-MM-DD HH:MM」, 成交没有时刻时只有日期 */
  execute_on: string
  reason: string
  outcome: PlanOutcome
}

/**
 * trading_account.plan_history 的一天(common.py::_build_plan_history), 按日期降序。
 *
 * ⚠️ 两条口径必须在界面上说清楚:
 *   - 归集键是**买入日**: 金额 = 当天买入那几笔到现在的累计结果(已卖出记已实现,
 *     未卖出按现价浮动), **不是账户当天的盈亏**。某月卖出、更早买入的笔数记在买入那天。
 *   - 源数据是最近 trades_cap(400)笔成交的展示窗口, 不是全量 —— trades_truncated 时
 *     更早的月份可能缺失或不完整。
 * realized_pnl/float_pnl/total_pnl 加总时把 outcome.pnl 为 null 的那几笔**当 0 计**;
 * avg_sold_pnl_pct 在当天没有已卖出时是 0 而不是 null(不可作为"均值为 0"展示)。
 */
export interface PlanHistoryDay {
  date: string
  signal_count: number
  sold_count: number
  holding_count: number
  avg_sold_pnl_pct: number
  realized_pnl: number
  float_pnl: number
  total_pnl: number
  signals: PlanSignal[]
}

export interface TradingAccount {
  total_asset: number
  initial_cash: number
  cash: number
  available_cash: number
  market_value: number
  total_pnl: number
  unrealized_pnl: number
  realized_pnl: number
  return_pct: number
  positions: PositionRow[]
  deals: DealRow[]
  today_deals: DealRow[]
  history_deals: DealRow[]
  closed_positions: ClosedPosition[]
  orders: OrderRow[]
  /** 读取失败时为 null(见 degraded_blocks 的 risk_rejections), 不是"没有拒单" */
  risk_rejections: RiskRejectionRow[] | null
  /** 每日复盘(按买入日归集), 见 PlanHistoryDay */
  plan_history: PlanHistoryDay[]
  trades_truncated: boolean
  trades_cap: number
  /** 账户内取数失败的子块(目前只有 risk_rejections) */
  degraded_blocks?: DegradedBlock[]
  /** 匿名 public_snapshot 走的是另一套投影, 这个标记只在未登录时出现 */
  requires_login?: boolean
  /** 选了历史日期时后端标的"其实是当下口径", 见 snapshot.py::_mark_current */
  data_scope?: string
  data_scope_note?: string
}

// ——— 跟随模型 ———————————————————————————————————————————

export interface TodayTrade {
  side: string
  code: string
  name: string
  price: number | null
  reason: string
}

export interface ModelPortfolio {
  as_of: string
  /** 组合接入方可提供本地市场时区下的调仓时刻（HH:MM）。 */
  rebalance_at?: string
  /** 'portfolio'(NN 目标权重调仓) | 'holdings'(其他模型逐笔买卖) —— 前端据此换文案 */
  kind: string
  n_positions: number
  total_asset: number | null
  total_pnl_pct: number | null
  cash: number | null
  positions: Array<{
    code: string
    name: string
    last_price: number | null
    pnl_pct: number | null
    market_value: number | null
    price_source?: string
    priced?: boolean
  }>
  today_buys: TodayTrade[]
  today_sells: TodayTrade[]
}

export interface LiveMetrics {
  has_live: boolean
  total_return: number
  total_pnl: number
  realized_pnl: number
  win_rate: number
  n_trades: number
  n_orders: number
  today_trades: number
  max_drawdown: number
  positions: number
  total_asset: number
  first_trade: string
  last_trade: string
  valuation_status?: string
  missing_prices?: string[]
  drawdown_source?: string
  equity_days?: number
}

export interface FollowedModel {
  /** 本模型内取数失败的子块(prices / portfolio / live_metrics), 对应值为 null —— 不是"没有" */
  degraded_blocks?: DegradedBlock[]
  id?: string
  name?: string
  source?: string
  listed?: boolean
  listed_at?: string
  portfolio?: ModelPortfolio | null
  live_metrics?: LiveMetrics | null
  quality?: {
    can_bind_paper: boolean
    status: string
    has_track_record: boolean
    backtest_note: string
    /** 数据质量诊断(排行榜"不可跟随"行的差距标签用)。当前 snapshot.py::_model_to_front
     *  从不下发这几个字段(可跟随门槛已改成纯 `m.listed`), 类型里留着只为与移动端
     *  index.html::modelQualityTargets 的读取口径保持一致, 不代表现在会有数据。 */
    blockers?: string[]
    missing_daily_kline_count?: number
    missing_daily_history_count?: number
    missing_intraday_5m_count?: number
  }
  params?: {
    account_initial_cash: number
    strategy_id: string
    holding_days: number
    max_positions: number
    paper_position_value: number
    stop_loss_pct: number
    take_profit_pct: number
  }
  metrics?: {
    sharpe: number | null
    total_return: number | null
    annual_return: number | null
    max_drawdown: number | null
    win_rate: number | null
    n_trades: number | null
    dsr: number | null
    /** 三态: true/false/null(=没算过) —— 单看 dsr 一个数说不清, 不许塌成布尔 */
    dsr_evaluated: boolean | null
    pbo: number | null
  }
  /** 回测窗口(排行榜"目标年化"那行的 title 提示用), snapshot.py 透传 QuantModel.window */
  window?: { start?: string; end?: string } | ''
  /** 平铺别名(移动端读 model.xxx 不读 model.metrics.xxx), 桌面端沿用同一份契约 */
  return_pct?: number
  max_drawdown_pct?: number
  win_rate?: number
  n_trades?: number
  closed_trades?: number
  initial_capital?: number
  generated_at?: string
}

export interface ModelReadiness {
  status?: string
  can_trade?: boolean
  next_actions?: string[]
}

export interface ModelActions {
  model_id: string
  model_name: string
  /** 部分失败(目前只有 reversal_filter: 冲正配对排除失败, 列表可能含已冲正的误卖) */
  degraded_blocks?: DegradedBlock[]
  items: Array<{
    action_id?: string
    date?: string
    code?: string
    name?: string
    side?: string
    qty?: number
    price?: number
    reason?: string
  }>
}

// ——— 快照 ———————————————————————————————————————————————

export interface MarketBreadth {
  as_of?: string
  total?: number
  advance?: number
  decline?: number
  limit_up?: number
  limit_down?: number
  strength?: number
  /** 'realtime'(盘中全市场快照) | 'daily'(日线回退) —— 回退必须带来源标记 */
  source?: string
  data_ts?: string
  data_stale?: boolean
}

export interface MarketSentiment {
  /** 判不出市场环境(regime=unknown)时是"未知" */
  label?: string
  /** 判不出市场环境时是 null(以前兜底成 50, 与真的中性分不开) */
  score?: number | null
  regime?: string
  up_down_ratio_5d?: number | null
}

export interface Scheduler {
  enabled: boolean
  status: string
  market_open: boolean
  next_news_fetch_at: string
}

// ——— 新闻(/api/quant/news; 同一份载荷也挂在 snapshot.news 下) ——————————
//
// 字段逐个对照 backend/app/api/user_bff/common.py::_news_payload, 不是猜的。

/**
 * 原始快讯一条。
 * ⚠️ `title` 与 `text` 后端填的是**同一个值**(都取 `r["title"]`), 不是"标题/正文"
 * 两回事 —— 正文在 `content`。所以摘要行要判 content !== title 才显示, 否则是
 * 同一句话印两遍。
 */
export interface NewsItem {
  id: string
  time: string
  /** 中文来源名(后端 _source_cn 映射过, 不是原始英文 key) */
  source: string
  /** 多源合并后的全部来源(news_dedup.split_sources), 单源时长度为 1 */
  sources: string[]
  source_count: number
  title: string
  text: string
  content: string
}

/**
 * AI 结构化事件一条。
 *
 * sentiment 使用 -1、0、1 表示利空、中性、利好。impact_score 由服务端返回。
 */
export interface NewsEvent {
  event_id: string
  time: string
  date: string
  source: string
  title: string
  text: string
  /** AI 给的一句话理由 */
  reason: string
  /** 首个关联标的; 无关联时是空串(不是 null) */
  code: string
  name: string
  codes: string[]
  names: string[]
  sentiment: number
  impact_score: number
  ai_score: number
  event_type: string
  industry: string
}

export interface NewsResp {
  items: NewsItem[]
  events: NewsEvent[]
  /** requested_date(或最新数据日)**当天**的条数, 不等于 items.length */
  count: number
  /** 库里累计条数。空库分支的响应不带这个键, 故可选 */
  total_count?: number
  requested_date: string
  data_date: string
  /** false = 请求日当天没有新闻, 展示的是最近可用日的数据 */
  has_requested_date_data: boolean
  /** 开发桩专有, 真后端不发 */
  _stub?: StubMark
}

/** 盘中信号(= daily_plan/recommendations) —— common.py::_recommendations_payload。
 *  ⚠️ 这是**平台级**候选池(利好快讯 × 因子), 与用户跟随的模型无关(方案 §3.2)。 */
export interface RecommendationItem {
  code: string
  name: string
  action?: string
  buy_score?: number
  sell_score?: number
  score?: number
  industry?: string
  event_type?: string
  event_count?: number
  /** 强 / 中 / 弱 —— 后端把隐晦的 60+10n 分数翻成了这个 */
  strength?: string
  sentiment_label?: string
  reason?: string
  model?: string
}

export interface Recommendations {
  items: RecommendationItem[]
  buy_list?: RecommendationItem[]
  strategy_params?: Record<string, unknown>
  requested_date?: string
  data_date?: string
  has_requested_date_data?: boolean
  /** 匿名 public_snapshot 投影专有 */
  requires_login?: boolean
}

/**
 * 顶层"历史日期回放"说明(snapshot.py::_snapshot_payload / _public_projection 共用契约)。
 * 选了历史日期(as_of 非空且非今天)时非空; 当下视图({} —— 后端字面量, 三个字段都不给)。
 * `current_scope_blocks` 里列的是**这次响应实际**没按该日回放、仍是当前值的顶层块名
 * (私有快照最多 6 块: trading_account/market_sentiment/market_breadth/strategy_models/
 * jobs/logs; 公开快照只有 market_sentiment/market_breadth 两块, 因为它压根不下发前四块)。
 * 前端按这份清单逐块标"当前值", 不在前端另写一份块名单(见 utils/historyNotice.ts)。
 */
export interface HistoryNotice {
  as_of?: string
  message?: string
  current_scope_blocks?: string[]
}

/**
 * 快照里取数失败的一块(后端 user_bff.common.collect_block, 静默回退治理第2阶段)。
 * 对应块的值是 null —— 显示"取数失败", 不能当成"没有"。
 */
export interface DegradedBlock {
  /** 块名: market_sentiment / market_breadth / recommendations / model_readiness / jobs / logs / ... */
  block: string
  /** 中文原因, 给用户看 */
  reason: string
}

export interface FrontSnapshot {
  trading_account: TradingAccount
  frontend_profile: Record<string, unknown>
  followed_model: FollowedModel
  subscriptions: unknown[]
  /** scheduler 为 null = 交易时段判定失败(见 degraded_blocks 的 jobs) */
  jobs: { scheduler: Scheduler | null }
  logs: { items: Array<{ ts: string; job: string; stage: string; message: string }> } | null
  history_notice: HistoryNotice
  news: NewsResp
  recommendations: Recommendations | null
  strategy_models: { active?: FollowedModel | null; items: FollowedModel[]; requires_login?: boolean }
  market_sentiment: MarketSentiment | null
  market_breadth: MarketBreadth | null
  as_of: string
  app_version: string
  status_payload: { frontend_version: string; data_date: string; news_count: number }
  model_readiness: ModelReadiness | null
  /** 取数失败的块; 旧后端不发这个键, 按空处理 */
  degraded_blocks?: DegradedBlock[]
  /** 开发桩专有, 真后端不发 */
  _stub?: StubMark
}

// ——— 市场(/api/quant/*) ————————————————————————————————

export interface BreadthResp {
  series: Array<{
    date: string
    total: number
    up: number
    down: number
    limit_up: number
    limit_down: number
    avg_chg: number
    median_chg: number
    net_advances: number
    adl: number
  }>
  regime: { regime: string; median_chg_5d: number; up_down_ratio_5d: number; latest?: unknown }
}

/**
 * 连板梯队里的一只票。字段名以 `app/api/screener.py::limit_ladder` 的真实返回为准。
 *
 * ⚠️ 阶段0 这里写的是 `{tier, items:[{code,name,broken}]}` —— 那是凭想象写的形状,
 * 每档返回连板数、股票数和股票列表。
 */
export interface LadderStock {
  symbol: string
  code: string
  name: string

  change_pct: number
  /** direction=up: limit_up=涨停 | broken=炸板(摸板未封) | failed=断板(晋级失败) */
  status: 'limit_up' | 'broken' | 'failed' | (string & {})
  boards: number
  seal_amount?: number | null
  /** 形如 "092500"(HHMMSS) */
  first_seal_time?: string | null
  break_count?: number | null
  turnover_rate?: number | null
}

export interface LadderResp {
  as_of: string
  tiers: Array<{ boards: number; count: number; stocks: LadderStock[] }>
  source?: string

  promotion_rates?: Record<string, number>
  counts?: { up?: number; down?: number }
  error?: string
}

/** 一个龙虎榜席位(金额单位=元)。lhb_sync.py::fetch_lhb_seats */
export interface LhbSeat {
  dept: string
  buy: number
  sell: number
  net: number
  /** 游资标识, 空串=未识别 */
  tag: string
}

export interface LhbSeatsResp {
  code: string
  date: string
  buy: LhbSeat[]
  sell: LhbSeat[]
  error?: string
}

/** lhb_review.py::generate_lhb_review —— review 是 AI 生成的 Markdown 原文 */
export interface LhbReviewResp {
  date: string
  review: string
  summary?: string
  error?: string
}

/** seat_profile.py::build_profiles —— 金额单位=亿, 收益/胜率单位=百分点 */
export interface SeatProfile {
  dept: string
  tag: string
  appearances: number
  buy_amount_yi: number
  net_yi: number
  stocks: number
  avg_next_ret: number | null
  win_rate: number | null
  samples: number
}

export interface SeatProfilesResp {
  profiles: SeatProfile[]
  total_depts?: number
  /** 席位缓存还没积累起来时后端给的说明(不是错误) */
  note?: string
  error?: string
}

export interface LhbResp {
  items: Array<{
    symbol: string
    name: string
    date: string
    net_amount: number
    buy_amount: number
    sell_amount: number
  }>
  total: number
  latest_date: string
}

export interface MarketListRow {
  symbol: string
  name: string
  close: number

  change_pct: number
  amount: number

  turnover_rate: number | null
  board: string
}

export interface MarketListsResp {
  as_of: string
  distribution: Array<{ label: string; count: number; pct: number }>
  top_gainers: MarketListRow[]
  top_losers: MarketListRow[]
  turnover_leaders: MarketListRow[]
  active_leaders: MarketListRow[]
}

export interface RotationResp {
  available: boolean
  as_of?: string
  prev_date?: string
  industries?: number
  inflow?: Array<{ industry: string; chg_today: number; rank_today: number; rank_delta: number }>
  outflow?: Array<{ industry: string; chg_today: number; rank_today: number; rank_delta: number }>
  shifts?: Array<{ from: string; to: string; note: string }>
}

export interface SectorsResp {
  available: boolean
  kind: string
  top: Array<{ sector: string; chg: number; count: number }>
  bottom: Array<{ sector: string; chg: number; count: number }>
}

export interface DivergenceResp {
  up: Array<{ code: string; name: string; ret: number; excess: number; avg_amount: number }>
  down: Array<{ code: string; name: string; ret: number; excess: number; avg_amount: number }>
  median_ret: number
  days: number
}

/** /api/quant/calendar → backend/app/services/trade_calendar.py::calendar_info */
export interface CalendarInfo {
  today: string
  is_trading_day: boolean
  is_trading_time: boolean
  is_auction_time: boolean
  next_trading_day: string
  holidays_year: string[]
  custom_overrides: Record<string, unknown>
  /** 休市表缺失告警(空串=正常) —— 手工维护的常量到期会静默失效, 必须显示出来 */
  coverage_warning: string
}

/**
 * /api/quant/stock_minute → backend/app/api/user_bff/market.py::quant_stock_minute
 *
 * ⚠️ 两处容易踩的契约事实(读后端实现核实, 不是猜的):
 *   - 每行只有 t/o/h/l/c, **没有成交量** —— 那段只从分钟K里取了这四列,
 *     所以分时图画不出下方量柱。
 *   - `date` 是后端**实际取到**的日期, 未必等于请求的 date: 请求日没有分钟K时
 *     后端回退到 latest_minute_date(code)。界面必须显示这个返回值而不是请求值。
 */
export interface MinuteRow {
  /** HH:MM */
  t: string
  o: number | null
  h: number | null
  l: number | null
  c: number | null
}

export interface StockMinuteResp {
  code: string
  date: string
  rows: MinuteRow[]
  _stub?: StubMark
}

/** 分时图上的买卖点标注(由 DealRow 投影而来, 见 components/MinuteChart.vue) */
export interface MinuteMark {
  /** HH:MM, 必须与某一行的 t 完全相同才会被标出 */
  t: string
  /** 原样传后端的 side('BUY' / 'SELL') */
  side: string
  price: number
}

export interface HotStocksResp {
  items: Array<{
    code: string
    name: string
    count: number
    positive: number
    negative: number
    neutral: number
  }>
  days: number
}

// ——— 登录 / 注册(backend/app/api/auth.py) ————————————————————————


export interface AuthOkResp {
  ok: boolean
  username: string
}

/** GET /api/auth/captcha: 服务端算术题, 一次性、5 分钟过期(auth.py::_captcha_new) */
export interface CaptchaResp {
  captcha_id: string
  question: string
}

// ——— 板块下钻(backend/app/api/user_bff/market.py::sector_detail) ————————————

/**
 * GET /api/quant/sector_detail?kind=industry|concept&sector=<板块名>, 免登录。三种形状:
 *   - 板块表未同步: `{available:false, kind, sector, hint, stocks:[]}` —— 没有 count
 *   - 板块无成分股: `{available:true, kind, sector, count:0, stocks:[]}`
 *   - 正常: `{available:true, kind, sector, count, stocks}`, stocks 已按 chg 降序
 * `count` 是该板块全部只数; `stocks` 最多只有 limit 只(默认 60), 两者可以不相等。
 */
export interface SectorDetailResp {
  available: boolean
  kind: string
  sector: string
  hint?: string
  count?: number
  stocks: Array<{ symbol: string; name: string; chg: number; close: number }>
}

/**
 * 市场页板块下钻弹层的界面状态(MarketView.vue 持有, SectorDetailModal.vue 只读展示)。
 * 四种结果分开表达: HTTP 层失败(error) / 后端说不可用(available=false + hint) /
 * 可用但没有成分股(stocks 为空) / 有列表。
 */
export interface SectorDetailState {
  open: boolean
  kind: 'industry' | 'concept'
  sector: string
  loading: boolean
  /** HTTP 层错误, 中文一句话; 空串 = 没出错 */
  error: string
  /** 后端的 available 原值; false 时界面只显示 hint */
  available: boolean
  /** available=false 时后端给的原因原文(如"板块表未同步") */
  hint: string
  /** 该板块全部只数; 后端没给(available=false 那一形状)时为 null */
  count: number | null
  stocks: SectorDetailResp['stocks']
}

// ——— 今日复盘(backend/app/api/user_bff/snapshot.py::front_daily_review) ——————————

/**
 * GET /api/front/daily_review?as_of=, **需要登录**(不在 main.py::FRONT_PUBLIC_PATHS 里)。
 *
 * ⚠️ 只有这四个键: news = _news_payload(as_of).items 的前 20 条, events = 同一次的全部
 * AI 事件, as_of = 请求值(没传时是服务端今天), summary 后端**恒为空串**。
 * 没有 date/breadth/signals, news 条目里也没有 sentiment —— 旧 PC(index.html 的
 * showReview 弹层)读的正是这些不存在的字段, 所以显示假零、"今日无信号"。桌面版的
 * 大盘/信号两块改从 snapshot 的 market_breadth/market_sentiment/recommendations 取。
 */
export interface DailyReviewResp {
  news: NewsItem[]
  events: NewsEvent[]
  as_of: string
  summary: string
  /** 开发桩专有, 真后端不发 */
  _stub?: StubMark
}

/** 概览页「今日复盘」弹层的请求状态(OverviewView.vue 持有, DailyReviewModal.vue 只读展示) */
export interface DailyReviewState {
  open: boolean
  loading: boolean
  /** HTTP 层错误, 中文一句话; 空串 = 没出错 */
  error: string
  data: DailyReviewResp | null
}
