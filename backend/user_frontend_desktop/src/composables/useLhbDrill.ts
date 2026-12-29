import { reactive } from 'vue'
import { HttpError, apiGet, errText } from '@/api/client'
import type { LhbReviewResp, LhbSeatsResp, SeatProfilesResp } from '@/api/types'

/** 席位、复盘和画像的 401 响应提示用户登录。 */

/** 一次下钻取数的三态之外, 多一个"要登录"态。 */
interface DrillBase {
  loading: boolean
  /** 中文一句话错误; 空串=没出错。**不含 401** */
  error: string
  /** true = 后端说未登录(401), 界面显示"登录后查看"而不是报错 */
  loginRequired: boolean
}

function fail(s: DrillBase, e: unknown): void {
  if (e instanceof HttpError && e.status === 401) {
    s.loginRequired = true
    s.error = ''
    return
  }
  s.loginRequired = false
  s.error = errText(e)
}

function begin(s: DrillBase): void {
  s.loading = true
  s.error = ''
  s.loginRequired = false
}

export interface SeatsState extends DrillBase {
  /** 当前展开的行; 空串 = 没有行展开 */
  key: string
  code: string
  name: string
  date: string
  data: LhbSeatsResp | null
}

export interface ReviewState extends DrillBase {
  open: boolean
  data: LhbReviewResp | null
}

export interface ProfilesState extends DrillBase {
  open: boolean
  data: SeatProfilesResp | null
}

export function useLhbDrill() {
  const seats = reactive<SeatsState>({
    key: '', code: '', name: '', date: '',
    loading: false, error: '', loginRequired: false, data: null,
  })
  const review = reactive<ReviewState>({
    open: false, loading: false, error: '', loginRequired: false, data: null,
  })
  const profiles = reactive<ProfilesState>({
    open: false, loading: false, error: '', loginRequired: false, data: null,
  })

  /**
   * 席位明细按 `日期_代码` 缓存。
   * 同一行反复展开/收起不该反复打接口 —— 龙虎榜席位是当日收盘后就定死的历史数据,
   * 一次会话内不会变(真后端那边本身也有文件缓存)。缓存只存成功结果: 失败了下次
   * 展开要真的重试, 不能把一次网络抖动钉死成"这只票没有席位"。
   */
  const seatCache = new Map<string, LhbSeatsResp>()
  let seatSeq = 0

  /** 点行: 已展开的再点一次收起; 点别的行换过去(同时只展开一行)。 */
  async function toggleSeats(code: string, date: string, name: string): Promise<void> {
    const c = String(code || '').slice(0, 6)
    const d = String(date || '').slice(0, 10)
    const key = `${d}_${c}`
    if (seats.key === key) {
      seats.key = ''
      return
    }
    seats.key = key
    seats.code = c
    seats.name = name || ''
    seats.date = d
    seats.data = null
    const cached = seatCache.get(key)
    if (cached) {
      seats.loading = false
      seats.error = ''
      seats.loginRequired = false
      seats.data = cached
      return
    }
    begin(seats)
    const my = ++seatSeq
    try {
      const r = await apiGet<LhbSeatsResp>('/api/quant/lhb_seats', { code: c, trade_date: d })
      if (my !== seatSeq) return
      seatCache.set(key, r)
      seats.data = r
    } catch (e) {
      if (my !== seatSeq) return
      fail(seats, e)
    } finally {
      if (my === seatSeq) seats.loading = false
    }
  }

  function closeSeats(): void {
    seats.key = ''
  }

  /**
   * AI 复盘。**每次打开都重新取**, 不缓存 —— 盘中随成交推进结论会变, 而且后端
   * 自己按日缓存(lhb_review.py::_CACHE), 前端再缓存一层只会让用户看到更旧的东西。
   */
  async function openReview(): Promise<void> {
    review.open = true
    review.data = null
    begin(review)
    try {
      review.data = await apiGet<LhbReviewResp>('/api/quant/lhb_review')
    } catch (e) {
      fail(review, e)
    } finally {
      review.loading = false
    }
  }

  async function openProfiles(): Promise<void> {
    profiles.open = true
    profiles.data = null
    begin(profiles)
    try {
      profiles.data = await apiGet<SeatProfilesResp>('/api/quant/seat_profiles')
    } catch (e) {
      fail(profiles, e)
    } finally {
      profiles.loading = false
    }
  }

  return { seats, review, profiles, toggleSeats, closeSeats, openReview, openProfiles }
}

/** 给面板用: 把"要登录"与真错误分开表达的一句话。 */
export const LOGIN_REQUIRED_TEXT = '登录后查看(该接口需要登录)'
