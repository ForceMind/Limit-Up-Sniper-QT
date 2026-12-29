<script setup lang="ts">
/**
 * 模型排行榜(策略跟随页): 按收益排名的可跟随模型 + 跟随/换绑。
 *
 * 独立审查发现桌面版完全没有这块(阻断级: 新用户没法开始跟随、老用户没法换模型)。
 * 列/取数口径逐条对照移动端 backend/user_frontend/index.html 的旧 PC 表格版
 * (第 1493 行起的 <section>, 11 列: 排名/模型/资金档位/收益/回撤/胜率/交易/
 * 持有天数/单票资金/状态/跟随), 不是猜的; 组合模型展开行同样对照它紧随其后的
 * "NN组合模型展开行"。跟随动作的三步写请求(paper_account/model → profile →
 * subscriptions)与参数顺序照抄该文件 saveProfile()(约第 3597 行)。
 *
 * 与移动端唯一的行为差异(有意加的): 换绑/首次跟随点一下就执行不同, 这里点跟随先
 * 弹确认 —— 后端 model_runner.follow_model 换绑是"跟随关系改指新模型 + 新模型账户从
 * 初始资金重建(该模型若有上一世代账户先 purge) + 按比例接管持仓"; 原模型账户不在此刻
 * 删除, 但从此不再显示和联动, 切回时同样重建。不可逆, 移动端点一下直接发生, 桌面版
 * 加一层确认让用户先看清后果。
 */
import { computed, ref } from 'vue'
import Modal from './Modal.vue'
import { apiPost, errText } from '@/api/client'
import { useAuth } from '@/composables/useAuth'
import { useSession } from '@/composables/useSession'
import { useSnapshot } from '@/composables/useSnapshot'
import { isCurrentScopeBlock } from '@/utils/historyNotice'
import { DASH, int, money, num, pct, pctPlain, tone } from '@/utils/format'
import { modelDegradedReason } from '@/utils/degraded'
import type { FollowedModel } from '@/api/types'

/** rank/_tier 是本组件合成的展示字段, 不属于后端契约, 不往 FollowedModel 里加 */
type LeaderboardModel = FollowedModel & { rank?: string; _tier?: string }

const { data: snap } = useSnapshot()
const { state: authState } = useSession()
const auth = useAuth()

/** 排行榜数据来自 strategy_models —— 历史日期下它没有按日回放的实现, 是否"其实是
 *  当前值"由后端 history_notice.current_scope_blocks 说了算(见 utils/historyNotice.ts) */
const isCurrentOnly = computed(() =>
  isCurrentScopeBlock(snap.value?.history_notice, 'strategy_models'),
)

// —— 取数: strategyItems(active 置顶去重) → modelLeaderboard(资金档 + 排序) ——
// 逐条对照 index.html 的同名 computed(约第 2808/2832 行)。

const strategyItems = computed<LeaderboardModel[]>(() => {
  const sm = snap.value?.strategy_models
  const items: LeaderboardModel[] = []
  if (sm?.active) items.push({ ...sm.active, id: sm.active.id || 'active', rank: '当前' })
  for (const item of sm?.items ?? []) items.push(item)
  const seen = new Set<string>()
  return items.filter((item) => {
    const id = String(item.id || '')
    if (!id || seen.has(id)) return false
    seen.add(id)
    return true
  })
})

/**
 * 当前跟随的模型 id。真源是 followed_model(model_runner.user_follow 算出来的),
 * 不是 strategy_models.active(两者通常同一个模型, 但 followed_model 是
 * snapshot.py 独立算的那份, 与移动端 activeModelId 的首选来源一致)。
 * 空串 = 未跟随任何模型 —— 用来判断确认弹层是"首次跟随"还是"换绑"。
 */
const activeModelId = computed(() => {
  const id = snap.value?.followed_model?.id
  return id ? String(id) : ''
})

function tierOf(m: LeaderboardModel): string {
  const cap = Number(m.params?.account_initial_cash || 0)
  if (cap && cap <= 50000) return '小资金'
  if (cap > 500000) return '大资金'
  return '中等资金'
}

interface ShownMetrics {
  live: boolean
  ret: number | null
  mdd: number | null
}

/** 实盘优先(有交割就用真实运行数据), 无实盘回退训练指标 —— 与"收益/回撤"两列同源。 */
function shownMetrics(m: LeaderboardModel): ShownMetrics {
  const lm = m.live_metrics
  if (lm && lm.has_live) {
    return {
      live: true,
      ret: lm.total_return == null ? null : lm.total_return * 100,
      mdd: lm.max_drawdown == null ? null : Math.abs(lm.max_drawdown) * 100,
    }
  }

  const z = (x: number | null | undefined): number | null =>
    x === null || x === undefined || x === 0 ? null : x
  const mdd = z(m.max_drawdown_pct)
  return { live: false, ret: z(m.return_pct), mdd: mdd === null ? null : Math.abs(mdd) }
}

interface TrainMetrics {
  ann: number | null
  mdd: number | null
  window: string
}

function trainMetrics(m: LeaderboardModel): TrainMetrics {
  const z = (x: number | null | undefined): number | null =>
    x === null || x === undefined || Number(x) === 0 ? null : Number(x)
  const ann = z(m.metrics?.annual_return)
  const mdd = z(m.max_drawdown_pct)
  const w = m.window && typeof m.window === 'object' ? m.window : {}
  return {
    ann: ann === null ? null : ann * 100,
    mdd: mdd === null ? null : Math.abs(mdd),
    window: w.start && w.end ? `${w.start} ~ ${w.end}` : '',
  }
}

/** 只在"主行显示的是实盘"时补一行目标值; 否则主行本身就是训练指标, 不重复。 */
function showTrainLine(m: LeaderboardModel): boolean {
  return shownMetrics(m).live && trainMetrics(m).ann !== null
}

/** 回撤是幅度, 不带方向、不染色(见 utils/format.ts::drawdown 的同一条理由);
 *  这里的值已经是预乘过 100 的百分数(shownMetrics/trainMetrics 出参), 不能再喂给
 *  期望原始比例的 drawdown()/ratioPct(), 所以单独一个只管拼 % 的小函数。 */
function magPct(v: number | null): string {
  return v === null ? DASH : num(v, 2) + '%'
}

const modelLeaderboard = computed<LeaderboardModel[]>(() => {
  const activeId = activeModelId.value
  return strategyItems.value
    .map((m) => ({ ...m, _tier: tierOf(m) }))
    .sort((a, b) => {
      const af = String(a.id) === activeId && activeId ? 1 : 0
      const bf = String(b.id) === activeId && activeId ? 1 : 0
      if (af !== bf) return bf - af
      // 排序键必须与显示口径一致(与移动端同一条注释): 换了列却不换排序,
      // 排名会与看到的数字矛盾
      const rv = (x: LeaderboardModel) => {
        const v = shownMetrics(x).ret
        return v === null ? -9999 : v
      }
      return rv(b) - rv(a)
    })
})

// —— 质量 / 可跟随门槛 ————————————————————————————————————————

function quality(m: LeaderboardModel) {
  return m.quality && typeof m.quality === 'object' ? m.quality : ({} as NonNullable<LeaderboardModel['quality']>)
}
function canBindPaper(m: LeaderboardModel): boolean {
  return quality(m).can_bind_paper === true
}
function isFollowing(m: LeaderboardModel): boolean {
  return !!activeModelId.value && String(m.id || '') === activeModelId.value
}
function qualityLabel(m: LeaderboardModel): string {
  const status = String(quality(m).status || 'unverified')
  if (canBindPaper(m)) return '可交易'
  if (status === 'needs_data') return '新上架·实盘检验中'
  if (status === 'verified') return '不可绑定'
  return '未验证'
}
/** 绿=可交易, 灰=其余 —— 直接复用既有 .chip 变体(down=既有的"跌/好"绿, plain=中性灰),
 *  不引入新色值(shell.css 里没有第三种"黄色待验证"变量, 而当前后端 quality.status
 *  实际上也只会吐 verified/listed/unverified 三种、且 can_bind_paper 已经等价于
 *  m.listed, needs_data 这个分支现在没有真实数据会走到, 保留只为与移动端口径一致)。 */
function qualityChipClass(m: LeaderboardModel): string {
  return canBindPaper(m) ? 'chip down' : 'chip plain'
}
function blockerText(m: LeaderboardModel): string {
  const q = quality(m)
  const blockers = Array.isArray(q.blockers) ? q.blockers.filter(Boolean).slice(0, 3) : []
  if (blockers.length) return blockers.join(' / ')
  return '新上架·平台实盘检验中(试运行产生交割记录后自动开放跟随)'
}
function followLabel(m: LeaderboardModel): string {
  if (isFollowing(m)) return '跟随中'
  return canBindPaper(m) ? '跟随' : '不可跟随'
}

// —— 组合/持仓展开行 ————————————————————————————————————————

const expandedId = ref('')
function togglePortfolio(id: string | undefined) {
  const key = String(id || '')
  expandedId.value = expandedId.value === key ? '' : key
}

// —— 跟随 / 换绑: 确认弹层 + 三步写请求 ——————————————————————————————

const confirmTarget = ref<LeaderboardModel | null>(null)
const saving = ref(false)
const followError = ref('')

const currentModelName = computed(
  () => snap.value?.followed_model?.name || snap.value?.followed_model?.id || '',
)
/** 'first' = 当前未跟随任何模型(首次跟随); 'switch' = 已跟随另一个模型(换绑) */
const confirmMode = computed<'first' | 'switch'>(() => (activeModelId.value ? 'switch' : 'first'))
const confirmCash = computed(() => money(confirmTarget.value?.params?.account_initial_cash, 0))

const confirmTitle = computed(() => (confirmMode.value === 'switch' ? '确认换绑模型' : '确认跟随模型'))

/** 文案陈述的每一句都对照 backend/app/services/model_runner.py::follow_model 与
 *  follow_engine.py::seed_follow_account 核实过(新模型账户从初始资金重建 + 按模型持仓
 *  占比折算、价格取 实时→日K收盘→模型成本均价、折算后不足一手或买不起的跳过、接管后
 *  立即可卖 + 原模型账户不删但不再显示/联动、切回同样重建), 不额外夸大或省略。 */
const confirmText = computed(() => {
  const m = confirmTarget.value
  if (!m) return ''
  const name = m.name || m.id || ''
  if (confirmMode.value === 'switch') {
    return (
      `确认从「${currentModelName.value}」切换到「${name}」吗?切换后你看到的将是「${name}」的跟随账户:` +
      `它按初始资金 ${confirmCash.value} 重新起步,并比照该模型当前每只持仓占其总资产的比例、按最新价买入接管` +
      `(取不到最新价时依次用日K收盘价、模型成本价; 折算后不足一手的跳过; 接管的持仓立即可卖)。` +
      `你在「${currentModelName.value}」上的跟随账户不再显示、不再联动,此前的盈亏不会带过来;` +
      `以后若再切回「${currentModelName.value}」,也会按初始资金重新起步,不会恢复之前的记录。`
    )
  }
  return (
    `确认跟随「${name}」吗?账户将按它的初始资金 ${confirmCash.value} 起步,并比照该模型当前每只持仓占其总资产的比例、按最新价买入接管` +
    `(取不到最新价时依次用日K收盘价、模型成本价; 折算后不足一手的跳过; 接管的持仓立即可卖); 此后账户随模型联动调仓,盈亏归你自己。`
  )
})

function openFollowConfirm(m: LeaderboardModel): void {
  if (saving.value) return
  // 防御性口径与移动端 saveProfile() 一致(先判 isLoggedIn 再动作): 正常导航下
  // 这块区域只在已登录分支渲染, 但会话可能在页面停留期间过期, 点击时兜底重问。
  if (authState.value !== 'authenticated') {
    auth.openAuth('login')
    return
  }
  if (!canBindPaper(m) || isFollowing(m)) return
  followError.value = ''
  confirmTarget.value = m
}

function closeConfirm(): void {
  if (saving.value) return
  confirmTarget.value = null
}

async function doFollow(m: LeaderboardModel): Promise<void> {
  saving.value = true
  followError.value = ''
  try {
    const cash = Number(m.params?.account_initial_cash) || 200000
    const modelId = String(m.id || '')
    // 三步顺序与参数照抄移动端 index.html::saveProfile (约第 3597 行):
    // ① 绑定校验+建账户 ② 写 profile ③ 写订阅。
    const bindResult = await apiPost<{ status?: string; reason?: string; message?: string }>(
      '/api/front/paper_account/model',
      { model_id: modelId, simulated_cash: cash },
    )
    if (bindResult.status !== 'ok') {
      // 与移动端有意不同的一处: 这里 message 之外多读一个 reason —— 真实后端
      // follow_model() 的失败分支(如"模型未上架")只发 reason 不发 message,
      // 移动端只读 message 导致这类拒绝永远显示通用兜底文案、看不到真实原因。
      // 请求参数与顺序未变, 只改了本地怎么读这个响应字段。
      throw new Error(`${bindResult.message || bindResult.reason || '模型未通过模拟交易验证'}: ${blockerText(m)}`)
    }
    await apiPost('/api/front/profile', { simulated_cash: cash, strategy_model_id: modelId })
    await apiPost('/api/front/subscriptions', {
      model_id: modelId,
      status: 'active',
      allocation_pct: 1,
      risk_profile: 'balanced',
      delivery_enabled: true,
    })
    confirmTarget.value = null
    // 账户内容变了(不是身份变了), 复用同一套"账户状态变了"刷新机制 —— 见 useAuth.ts
    // accountStateChanged 的文档注释, 不为这里另写一套 reload 逻辑。
    auth.accountStateChanged()
  } catch (e) {
    followError.value = errText(e)
  } finally {
    saving.value = false
  }
}

function confirmFollow(): void {
  if (confirmTarget.value) void doFollow(confirmTarget.value)
}
</script>

<template>
  <div class="panel">
    <div class="panel-head">
      <h3>模型排行榜</h3>
      <span class="tag">按收益排名的可跟随模型 · 不同资金档位各看各的</span>
      <span v-if="isCurrentOnly" class="src-tag">当前值, 非所选日期</span>
      <span class="meta">{{ strategyItems.length }} 个</span>
    </div>
    <div class="panel-body tight">
      <table v-if="modelLeaderboard.length" class="data-table">
        <thead>
          <tr>
            <th>排名</th>
            <th class="txt">模型</th>
            <th class="txt">资金档位</th>
            <th>收益</th>
            <th>回撤</th>
            <th>胜率</th>
            <th>交易</th>
            <th>持有天数</th>
            <th>单票资金</th>
            <th class="txt">状态</th>
            <th>跟随</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="(m, idx) in modelLeaderboard" :key="'model-' + m.id">
            <tr :class="{ selected: isFollowing(m) }">
              <td :class="idx < 3 ? 'bull' : 'faint'" style="font-weight: 700">#{{ idx + 1 }}</td>
              <td class="txt">
                <div class="pos-name">{{ m.name || m.id }}</div>
                <div class="pos-code" style="margin-left: 0">{{ m.id }}</div>
                <button v-if="m.portfolio" type="button" class="auth-link" style="margin-top: 3px; display: block" @click="togglePortfolio(m.id)">
                  {{ m.portfolio.kind === 'portfolio' ? '组合' : '持仓' }} {{ m.portfolio.n_positions }} 只<template
                    v-if="m.portfolio.today_buys.length || m.portfolio.today_sells.length"
                  >
                    · {{ m.portfolio.kind === 'portfolio' ? '今日调仓' : '今日买卖' }}
                    {{ m.portfolio.today_buys.length + m.portfolio.today_sells.length }} 笔</template
                  >
                  {{ expandedId === String(m.id) ? '▲' : '▾' }}
                </button>
                <span v-else-if="modelDegradedReason(m, 'portfolio')" class="faint" style="display: block; font-size: 10.5px">
                  持仓取数失败
                </span>
              </td>
              <td class="txt"><span class="tag">{{ m._tier }}</span></td>
              <td :class="tone(shownMetrics(m).ret)">
                {{ pct(shownMetrics(m).ret) }}
                <!-- 实盘指标算失败时回退的仍是训练指标, 但要说清不是"无实盘" -->
                <div class="faint" style="font-size: 10px">
                  {{
                    shownMetrics(m).live
                      ? '实盘'
                      : modelDegradedReason(m, 'live_metrics')
                        ? '训练 · 实盘取数失败'
                        : '训练'
                  }}
                </div>
                <div v-if="showTrainLine(m)" class="faint" style="font-size: 10px" :title="'回测窗口 ' + trainMetrics(m).window">
                  目标年化 {{ magPct(trainMetrics(m).ann) }}
                </div>
              </td>
              <td>
                {{ magPct(shownMetrics(m).mdd) }}
                <div v-if="showTrainLine(m)" class="faint" style="font-size: 10px">目标 {{ magPct(trainMetrics(m).mdd) }}</div>
              </td>
              <td>{{ pctPlain(m.win_rate) }}</td>
              <td>{{ int(m.closed_trades ?? m.n_trades ?? 0) }}</td>
              <td>{{ int(m.params?.holding_days) }}</td>
              <td>{{ money(m.params?.paper_position_value) }}</td>
              <td class="txt">
                <span :class="qualityChipClass(m)">{{ qualityLabel(m) }}</span>
                <div v-if="!canBindPaper(m)" class="faint" style="font-size: 10.5px; margin-top: 3px; max-width: 220px">
                  {{ blockerText(m) }}
                </div>
              </td>
              <td>
                <button
                  type="button"
                  class="head-btn"
                  :class="{ accent: !isFollowing(m) && canBindPaper(m) }"
                  :disabled="saving || !canBindPaper(m) || isFollowing(m)"
                  @click="openFollowConfirm(m)"
                >
                  {{ followLabel(m) }}
                </button>
              </td>
            </tr>
            <tr v-if="m.portfolio && expandedId === String(m.id)" class="model-row-expand">
              <td colspan="11">
                <div class="model-portfolio-head">
                  {{ m.portfolio.kind === 'portfolio' ? '组合' : '持仓' }} {{ m.portfolio.n_positions }} 只 · 总资产
                  {{ money(m.portfolio.total_asset) }}
                  <span :class="tone(m.portfolio.total_pnl_pct)">{{ pct(m.portfolio.total_pnl_pct) }}</span>
                  · 现金 {{ money(m.portfolio.cash) }} · {{ m.portfolio.as_of }}
                </div>
                <div v-if="m.portfolio.today_buys.length || m.portfolio.today_sells.length" class="tag-line" style="margin-bottom: 8px">
                  <span
                    v-for="t in m.portfolio.today_buys"
                    :key="'pb-' + m.id + '-' + t.code"
                    class="chip"
                    style="border-color: var(--bull-tint-bg); background: var(--bull-tint-bg); color: var(--bull-tint-text)"
                  >
                    买入 {{ t.name || t.code }} {{ num(t.price, 3) }}
                  </span>
                  <span v-for="t in m.portfolio.today_sells" :key="'ps-' + m.id + '-' + t.code" class="chip down">
                    卖出 {{ t.name || t.code }} {{ num(t.price, 3) }}
                  </span>
                </div>
                <div v-else class="faint" style="font-size: 11px; margin-bottom: 8px">今日无调仓(组合保持)</div>
                <div class="model-portfolio-grid">
                  <div v-for="p in m.portfolio.positions" :key="'pp-' + m.id + '-' + p.code" class="model-position-card">
                    <div class="row">
                      <span class="pos-name">{{ p.name || p.code }}</span>
                      <span :class="p.price_source === 'cost_fallback' ? 'faint' : tone(p.pnl_pct)">
                        {{ p.price_source === 'cost_fallback' ? DASH : pct(p.pnl_pct) }}
                      </span>
                    </div>
                    <div class="row faint" style="margin-top: 2px">
                      <span class="num">{{ p.code }}</span>
                      <span class="num">{{ num(p.last_price) }}</span>
                    </div>
                  </div>
                  <div v-if="!m.portfolio.positions.length" class="faint" style="grid-column: 1 / -1; text-align: center; padding: 10px 0">
                    暂无持仓(建仓中, 涨停股买不进会逐日补齐)
                  </div>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
      <div v-else class="empty-state">
        <div class="big">📋</div>
        暂无进化策略模型, 请在后台启动遗传进化
      </div>
    </div>
  </div>

  <Modal :open="!!confirmTarget" :title="confirmTitle" :width="480" @close="closeConfirm">
    <div class="auth-form">
      <p class="auth-intro">{{ confirmText }}</p>
      <div v-if="followError" class="auth-error" role="alert">{{ followError }}</div>
      <div class="auth-actions">
        <button type="button" class="login-cta" :disabled="saving" @click="confirmFollow">
          {{ saving ? '处理中…' : confirmMode === 'switch' ? '确认换绑' : '确认跟随' }}
        </button>
        <button type="button" class="head-btn" :disabled="saving" @click="closeConfirm">取消</button>
      </div>
    </div>
  </Modal>
</template>
