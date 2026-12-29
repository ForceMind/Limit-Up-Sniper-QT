'全局实时行情服务'
from __future__ import annotations

import asyncio
import logging
import threading
import time
from datetime import date
from datetime import time as dt_time
from typing import Any

import polars as pl

logger = logging.getLogger(__name__)


_ws_dropped = 0

_ws_dropped_by_kind: dict[str, int] = {
    "quote": 0, "alert": 0, "review": 0, "depth_updated": 0}
_ws_drop_lock = threading.Lock()


def ws_drop_count() -> int:
    '推送背压丢弃**总数**(只读)'
    return _ws_dropped


def ws_drop_counts() -> dict[str, int]:
    """按事件类型分类的丢弃数(只读副本)。未预置的类型出现时按需追加。"""
    with _ws_drop_lock:
        return dict(_ws_dropped_by_kind)


def _put_or_drop(q, env: dict) -> None:
    '在事件循环回调里投递'
    global _ws_dropped
    try:
        q.put_nowait(env)
    except asyncio.QueueFull:
        # 归因同样在回调里跑, 所以取 kind 必须防御到底(缺键/非 dict 都不能抛)——
        # 在这里抛异常就等于把上面刚消灭的"未处理异常 + traceback"再请回来。
        kind = (env.get("kind") if isinstance(env, dict) else None) or "unknown"
        with _ws_drop_lock:
            _ws_dropped += 1
            _ws_dropped_by_kind[kind] = _ws_dropped_by_kind.get(kind, 0) + 1


class QuoteService:
    """全局实时行情服务 — 单例。"""

    CORE_INDEX_SYMBOLS = ("000001.SH", "399001.SZ", "399006.SZ", "000680.SH")

    # 档位 → 最小轮询间隔 (秒)
    TIER_MIN_INTERVAL = {
        "expert": 1.0,
        "pro": 2.0,
        "starter": 3.0,
        "free": 6.0,
    }
    DEFAULT_INTERVAL = 10.0
    MAX_INTERVAL = 60.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._enabled = False      # 全局开关 (持久化到 preferences)
        self._interval = self.DEFAULT_INTERVAL
        self._thread: threading.Thread | None = None
        self._repo = None          # 延迟注入, 避免循环导入


        self._update_event = threading.Event()  # 旧 SSE 通知: 行情更新后 set
        self._alert_event = threading.Event()   # 旧 SSE 通知: 有告警时 set
        self._depth_update_event = threading.Event()  # 旧 SSE 通知: depth 五档修正后 set
        self._pending_alerts: list[dict] = []    # 待推送的告警(现仅作有界缓冲)
        self._max_pending_alerts: int = 1000     # 背压上限: 超出丢弃最旧
        # 复盘进度通道: 定时复盘流式生成时, 把 meta/delta/done 事件推给开着页面的前端
        self._review_event = threading.Event()        # 旧 SSE 通知: 有复盘进度事件时 set
        self._pending_review: list[str] = []          # 待推送的复盘事件(JSON 字符串)
        self._max_pending_review: int = 200           # 背压上限: 超出丢弃最旧


        self._ws_subscribers: list[tuple[Any, Any]] = []   # [(loop, asyncio.Queue), ...]
        self._ws_seq: int = 0                              # 事件序号(排障/去重用)
        self._ws_lock = threading.Lock()
        self._strategy_monitor = None            # 延迟注入
        self._app_state = None                   # 延迟注入 (FastAPI app.state)

        # 拉取元信息 (给 SSE / status 用)
        self._fetch_time: float = 0.0       # perf_counter (用于计算 quote_age_ms)
        self._fetch_ms: float = 0.0         # 拉取耗时 (毫秒)
        self._fetched_at: float = 0.0       # 拉取完成的 Unix 时间戳 (毫秒)
        self._symbol_count: int = 0
        self._index_symbol_count: int = 0
        self._etf_symbol_count: int = 0
        self._index_quotes_cache: pl.DataFrame | None = None

    # ================================================================
    # 生命周期
    # ================================================================

    def start(self, interval: float = 0.0) -> None:
        '启动后台行情轮询线程'
        from app import role
        if not role.runs_background():
            logger.info("APP_ROLE=%s: 不启动行情轮询(归 worker 进程)", role.role())
            return
        if self._running:
            return
        if interval <= 0:
            from app.services import preferences
            interval = preferences.get_realtime_quote_interval()
        self._interval = self._clamp_interval(interval)
        self._running = True
        self._enabled = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()
        self._save_enabled(True)
        logger.info("行情服务已启动, 轮询间隔 %.1fs", self._interval)

    def stop(self) -> None:
        '停止后台行情轮询线程(仅生命周期, 不持久化用户开关)'
        self._running = False
        self._enabled = False
        if self._thread:
            self._thread.join(timeout=10)
            self._thread = None
        logger.info("行情服务已停止")

    def enable(self) -> bool:
        """开启自动行情 (不立即启动线程，等下一个交易时段)。

        none 档无实时行情权限,拒绝开启并返回 False;
        free 档开启自选股实时,starter+ 开启全市场实时。返回值表示是否真正开启。
        """
        if not self.is_realtime_allowed():
            logger.warning("实时行情开启被拒:当前档位(none)无实时行情权限")
            return False
        self._enabled = True
        self._save_enabled(True)
        if not self._running:
            from app.services import preferences
            self._interval = self._clamp_interval(preferences.get_realtime_quote_interval())
            self._running = True
            self._thread = threading.Thread(target=self._poll_loop, daemon=True)
            self._thread.start()
        logger.info("行情服务已启用, 轮询间隔 %.1fs", self._interval)

    def disable(self) -> None:
        """用户主动关闭自动行情(持久化 enabled=False)。"""
        self.stop()
        self._save_enabled(False)
        logger.info("行情服务已关闭")

    def boot_check(self) -> None:
        '启动时检查 preferences，若 enabled 则自动启动'
        from app.services import preferences
        if not self.is_realtime_allowed():
            if preferences.get_realtime_quotes_enabled():
                self._save_enabled(False)
            logger.info("实时行情未启动:当前档位(none)无实时行情权限")
            return
        if preferences.get_realtime_quotes_enabled():
            self.start()

    def set_repo(self, repo) -> None:
        """注入 KlineRepository, 用于实时落盘。"""
        self._repo = repo

    def set_app_state(self, app_state) -> None:
        """注入 FastAPI app.state, 用于获取 strategy_monitor 等单例。"""
        self._app_state = app_state

    def set_interval(self, interval: float) -> float:
        """运行时更新轮询间隔（立即生效）。"""
        clamped = self._clamp_interval(interval)
        self._interval = clamped
        from app.services import preferences
        preferences.set_realtime_quote_interval(clamped)
        logger.info("轮询间隔已更新为 %.1fs", clamped)
        return clamped

    def get_min_interval(self) -> float:
        """返回当前档位允许的最小间隔。"""
        return self._tier_min_interval()


    def ws_subscribe(self, loop, queue) -> None:
        """注册一个推送订阅者(WS 连接或 SSE 回退连接)。loop/queue 属于 FastAPI 事件循环。"""
        with self._ws_lock:
            self._ws_subscribers.append((loop, queue))

    def ws_unsubscribe(self, queue) -> None:
        with self._ws_lock:
            self._ws_subscribers = [(lp, q) for lp, q in self._ws_subscribers if q is not queue]

    def ws_publish(self, kind: str, data: dict | None = None) -> None:
        '从**任意线程**投递一个事件到所有订阅者(WS 连接 + SSE 回退连接)'
        with self._ws_lock:
            self._ws_seq += 1
            env = {"kind": kind, "seq": self._ws_seq, "data": data or {}}
            subs = list(self._ws_subscribers)
        for loop, q in subs:
            try:


                loop.call_soon_threadsafe(_put_or_drop, q, env)
            except Exception:
                pass

    def wait_for_update(self, timeout: float = 30.0) -> bool:
        """阻塞等待下一次行情更新 (供 SSE 线程使用)。"""
        self._update_event.clear()
        return self._update_event.wait(timeout=timeout)

    def wait_for_alert(self, timeout: float = 30.0) -> bool:
        """阻塞等待告警 (供 SSE 线程使用)。"""
        self._alert_event.clear()
        return self._alert_event.wait(timeout=timeout)

    def notify_depth_updated(self) -> None:
        """五档盘口修正完成后调用: 通知 SSE 推送 depth_updated, 触发连板梯队刷新。

        与行情/告警通道独立 — 只刷新连板梯队, 不连带刷新 watchlist 等。
        """
        self._depth_update_event.set()
        self.ws_publish("depth_updated")   # WS 通道(零线程占用)

    def wait_for_depth_update(self, timeout: float = 30.0) -> bool:
        """阻塞等待 depth 修正 (供 SSE 线程使用)。"""
        self._depth_update_event.clear()
        return self._depth_update_event.wait(timeout=timeout)

    def pop_alerts(self) -> list[dict]:
        """取走所有待推送的告警 (线程安全)。"""
        with self._lock:
            alerts = self._pending_alerts
            self._pending_alerts = []
            return alerts

    # ================================================================
    # 复盘进度 SSE 通道 — 定时复盘流式生成时, 把事件实时推给前端
    # ================================================================
    def push_review_event(self, event_json: str) -> None:
        '追加一条复盘进度事件(JSON 字符串), 并唤醒 SSE generator'
        with self._lock:
            self._pending_review.append(event_json)
            if len(self._pending_review) > self._max_pending_review:
                overflow = len(self._pending_review) - self._max_pending_review
                self._pending_review = self._pending_review[overflow:]
            self._review_event.set()
        # 负载随通知一起投递(不在锁内: ws_publish 自己取 _ws_lock, 避免嵌套持锁)
        self.ws_publish("review", {"event_json": event_json})

    def wait_for_review(self, timeout: float = 30.0) -> bool:
        """阻塞等待复盘进度事件 (供 SSE 线程使用)。"""
        self._review_event.clear()
        return self._review_event.wait(timeout=timeout)

    def pop_review_events(self) -> list[str]:
        """取走所有待推送的复盘事件 (线程安全)。"""
        with self._lock:
            events = self._pending_review
            self._pending_review = []
            return events

    # ================================================================
    # 档位感知间隔限制
    # ================================================================

    @staticmethod
    def _current_tier() -> str:
        """获取当前档位名（小写）。"""
        from app.datacore.policy import tier_label
        return tier_label().split()[0].split("+")[0].strip().lower()

    @classmethod
    def realtime_mode(cls) -> str:
        """当前实时行情模式: none / watchlist / full_market。"""


        from app.config import settings as _st
        provider = (getattr(_st, "data_provider", "") or "").strip().lower()
        if provider and provider != "legacy":
            return "full_market"
        tier = cls._current_tier()
        if tier == "none":
            return "none"
        if tier == "free":
            return "watchlist"
        return "full_market"

    @classmethod
    def is_realtime_allowed(cls) -> bool:
        """当前档位是否允许使用实时行情。"""
        return cls.realtime_mode() != "none"

    @classmethod
    def _tier_min_interval(cls) -> float:
        tier = cls._current_tier()
        return cls.TIER_MIN_INTERVAL.get(tier, cls.DEFAULT_INTERVAL)

    def _clamp_interval(self, interval: float) -> float:
        return max(self._tier_min_interval(), min(self.MAX_INTERVAL, interval))

    # ================================================================
    # 行情数据访问
    # ================================================================

    def get_enriched_today(self) -> tuple[pl.DataFrame, date | None]:
        """返回今天 enriched 数据 + 日期 (线程安全)。

        所有页面统一通过此方法获取实时行情 + 技术指标。
        """
        if not self._repo:
            return pl.DataFrame(), None
        return self._repo.get_enriched_latest()

    def get_quotes_compat(self) -> pl.DataFrame:
        '兼容接口: 返回行情 DataFrame (用于盘中选股等需要 last_price/prev_close 的场景)'
        df, _ = self.get_enriched_today()
        if df.is_empty():
            return df

        # 只取盘中选股需要的行情基础列
        keep = [c for c in [
            "symbol", "close", "open", "high", "low", "volume", "amount",
            "prev_close", "change_pct", "change_amount", "amplitude", "turnover_rate",
        ] if c in df.columns]
        df = df.select(keep)

        # enriched 的 close 等价于 last_price
        if "close" in df.columns and "last_price" not in df.columns:
            df = df.with_columns(pl.col("close").alias("last_price"))
        return df

    def get_index_quotes(self, symbols: list[str] | None = None) -> pl.DataFrame:
        """返回实时指数行情缓存。不触发上游请求。"""
        with self._lock:
            df = self._index_quotes_cache.clone() if self._index_quotes_cache is not None else pl.DataFrame()
        if df.is_empty():
            return df
        if symbols:
            return df.filter(pl.col("symbol").is_in(symbols))
        return df

    def status(self) -> dict:
        """返回行情服务状态。"""
        from app.services import preferences
        age = (time.perf_counter() - self._fetch_time) * 1000 if self._fetch_time else -1
        mode = self.realtime_mode()
        return {
            "enabled": self._enabled,
            "running": self._running,
            "mode": mode,
            "realtime_allowed": mode != "none",
            "watchlist_symbol_count": len(preferences.get_realtime_watchlist_symbols()),
            "interval_s": self._interval,
            "symbol_count": self._symbol_count,
            "index_symbol_count": self._index_symbol_count,
            "etf_symbol_count": self._etf_symbol_count,
            "quote_age_ms": round(age, 0) if age >= 0 else None,
            "is_trading_hours": self._is_trading_hours(),
            "last_fetch_ms": round(self._fetched_at, 0) if self._fetched_at else None,
        }

    def refresh(self) -> dict:
        """手动触发一次行情拉取。"""
        self._fetch_quotes()
        return self.status()

    # ================================================================
    # 后台轮询
    # ================================================================

    def _poll_loop(self) -> None:
        while self._running and self._enabled:
            try:
                if self._is_trading_hours():
                    self._fetch_quotes()
                else:
                    logger.debug("非交易时段, 跳过行情轮询")
            except Exception as e:
                logger.warning("行情轮询异常: %s", e)

            waited = 0.0
            while self._running and self._enabled and waited < self._interval:
                time.sleep(0.5)
                waited += 0.5

    def _fetch_quotes(self) -> None:
        """按当前档位拉取行情。"""
        if self.realtime_mode() == "watchlist":
            self._fetch_watchlist_quotes()
            return
        self._fetch_full_market_quotes()

    def _provider_quote_symbols(self) -> list[str]:
        """商业数据源(必盈)的实时标的集合: 自选 + 监控 + 模拟盘持仓 + 核心指数。

        必盈是单标的接口(我们的Key 3000次/分), 不做全市场逐只; 覆盖用户真正盯的标的。
        """
        from app.services import preferences

        syms: set[str] = set(preferences.get_realtime_watchlist_symbols() or [])


        try:
            import json as _json
            from pathlib import Path
            data_dir = Path(self._repo.store.data_dir) if self._repo else None
            # 自选列表
            wl_file = data_dir / "watchlist.json" if data_dir else None
            if wl_file and wl_file.exists():
                wl = _json.loads(wl_file.read_text(encoding="utf-8"))
                items = wl if isinstance(wl, list) else wl.get("items", [])
                for it in items:
                    s = it.get("symbol") if isinstance(it, dict) else str(it)
                    if s:
                        syms.add(s)
            # 模拟盘各账户持仓(模型运行账户 + 用户跟踪账户)
            paper_dir = data_dir / "paper" if data_dir else None
            if paper_dir and paper_dir.exists():
                for f in paper_dir.glob("*.json"):
                    try:
                        st = _json.loads(f.read_text(encoding="utf-8"))
                        syms.update((st.get("positions") or {}).keys())
                    except Exception:
                        continue
        except Exception:
            pass
        return sorted(s for s in syms if s)[:600]   # 护栏: 600只×每分钟 < 3000/min

    def _fetch_full_market_quotes(self) -> None:
        """拉取全市场行情 → 写 daily + 计算 enriched + 更新缓存。"""
        from app.config import settings as app_settings
        from app.datacore.client import get_paid_realtime_client

        provider_name = (getattr(app_settings, "data_provider", "") or "").strip().lower()
        use_provider = bool(provider_name) and provider_name != "legacy"

        tf = None
        if not use_provider:
            tf = get_paid_realtime_client()
            if tf is None:
                logger.warning("实时行情拉取失败:未配置付费服务器 API Key")
                return
        t0 = time.perf_counter()
        now_ts = time.perf_counter()

        try:
            from app.services import preferences
            all_index_symbols = set(self._repo.get_index_symbol_set()) if self._repo else set()
            core_index_symbols = set(preferences.get_realtime_index_symbols() or self.CORE_INDEX_SYMBOLS)
            all_index_symbols.update(core_index_symbols)
            all_etf_symbols = set()
            if self._repo:
                etf_inst = self._repo.get_etf_instruments()
                if not etf_inst.is_empty() and "symbol" in etf_inst.columns:
                    all_etf_symbols = set(etf_inst["symbol"].cast(pl.Utf8).to_list())

            if use_provider:
                # 必盈等 provider: 股票走股票实时接口, 指数走指数专用接口(物理隔离防撞码)
                from app.data_providers.registry import get_provider
                provider = get_provider(provider_name)
                want_syms = self._provider_quote_symbols()   # 仅股票/ETF/自选/持仓, 不含指数
                if hasattr(provider, "get_realtime_quotes"):
                    resp = provider.get_realtime_quotes(want_syms, "stock")
                elif hasattr(provider, "get_quotes_dicts"):
                    resp = provider.get_quotes_dicts(want_syms)
                else:
                    resp = []
                # 多源兜底: provider 覆盖不足(限流/license过期/网络)时, 用免费
                # 批量源(腾讯/新浪)补齐缺失个股, 保证盘中自动交易不断粮。
                if want_syms and len(resp) < len(want_syms) * 0.8:
                    try:
                        from app.services.index_sources import stock_realtime
                        got = {str(r.get("symbol", "")).split(".")[0] for r in resp}
                        missing = [s for s in want_syms if str(s).split(".")[0] not in got]
                        fb, fsrc = stock_realtime(missing)
                        for sym in missing:
                            q = fb.get(str(sym).split(".")[0])
                            if not q:
                                continue
                            resp.append({
                                "symbol": sym, "last_price": q["last_price"],
                                "prev_close": q.get("prev_close"), "open": q.get("open"),
                                "high": q.get("high"), "low": q.get("low"),
                                "volume": q.get("volume"), "amount": q.get("amount"),
                                "timestamp": int(time.time() * 1000), "session": "regular",
                                "ext": {"change_pct": q.get("change_pct")},
                            })
                        if fb:
                            logger.info("行情多源兜底(%s): provider %d 只 + 兜底补 %d 只",
                                        fsrc, len(got), len(fb))
                    except Exception as _e:
                        logger.debug("行情兜底跳过: %s", _e)


                idx_syms = sorted(core_index_symbols)
                if idx_syms and hasattr(provider, "get_realtime_quotes"):
                    try:
                        resp.extend(provider.get_realtime_quotes(idx_syms, "index"))
                    except Exception as _ie:
                        logger.warning("指数实时拉取失败: %s", _ie)
            else:
                universes: list[str] = []
                if preferences.get_realtime_pull_stock():
                    universes.append("CN_Equity_A")
                if preferences.get_realtime_pull_etf() and all_etf_symbols:
                    universes.append("CN_ETF")
                if preferences.get_realtime_pull_index() and preferences.get_realtime_index_mode() == "all":
                    universes.append("CN_Index")

                resp = []
                if universes:
                    resp.extend(tf.quotes.get_by_universes(universes=universes) or [])
                if preferences.get_realtime_pull_index() and preferences.get_realtime_index_mode() == "core":
                    resp.extend(tf.quotes.get(symbols=sorted(core_index_symbols)) or [])
        except Exception as e:
            logger.warning("行情拉取失败: %s", e)
            return

        if not resp:
            logger.warning("行情数据为空")
            return

        # ---- 解析 API 响应 (临时变量, 用完丢弃) ----
        records = []
        for q in resp:
            ext = q.get("ext") or {}
            last_price = q.get("last_price")
            prev_close = q.get("prev_close")
            change_amount = ext.get("change_amount")
            change_pct = ext.get("change_pct")


            if change_pct is None:
                change_pct = q.get("change_pct")
            if change_amount is None:
                change_amount = q.get("change_amount")
            if change_amount is None and last_price is not None and prev_close is not None:
                change_amount = float(last_price) - float(prev_close)
            if change_pct is None and change_amount is not None and prev_close not in (None, 0):
                change_pct = float(change_amount) / float(prev_close) * 100
            records.append({
                "symbol": q.get("symbol"),
                "name": q.get("name") or ext.get("name"),
                "last_price": last_price,
                "prev_close": prev_close,
                "open": q.get("open"),
                "high": q.get("high"),
                "low": q.get("low"),
                "volume": q.get("volume"),
                "amount": q.get("amount"),
                "change_pct": change_pct,
                "change_amount": change_amount,
                "amplitude": ext.get("amplitude"),
                "turnover_rate": ext.get("turnover_rate"),
                "timestamp": q.get("timestamp"),
                "session": q.get("session"),
            })


        def _is_index(r: dict) -> bool:
            sym = str(r.get("symbol") or "")
            return "." in sym and sym in all_index_symbols

        index_records = [r for r in records if _is_index(r)]


        for _r in index_records:
            try:
                _lp = float(_r.get("last_price"))
                _pc = float(_r.get("prev_close"))
            except (TypeError, ValueError):
                _lp = _pc = None
            if _lp is not None and _pc not in (None, 0):
                _r["change_amount"] = round(_lp - _pc, 4)
                _r["change_pct"] = round((_lp - _pc) / _pc * 100, 4)
            _cp = _r.get("change_pct")
            if _cp is not None and abs(_cp) > 21:
                _r["change_pct"] = None
                _r["change_amount"] = None
        etf_records = [r for r in records
                       if not _is_index(r) and r.get("symbol") in all_etf_symbols]
        stock_records = [
            r for r in records
            if not _is_index(r) and r.get("symbol") not in all_etf_symbols
        ]

        fetch_ms = (time.perf_counter() - t0) * 1000
        fetched_at = time.time() * 1000

        # ---- 更新元信息 ----
        with self._lock:
            self._fetch_time = now_ts
            self._fetch_ms = fetch_ms
            self._fetched_at = fetched_at
            self._symbol_count = len(stock_records)
            self._index_symbol_count = len(index_records)
            self._etf_symbol_count = len(etf_records)
            self._index_quotes_cache = self._build_index_quotes(index_records)

        logger.info("行情刷新: %d 只股票, %d 只ETF, %d 只指数, 耗时 %.0fms", len(stock_records), len(etf_records), len(index_records), fetch_ms)


        persist_ok = self._is_trading_hours()
        daily_df = self._build_daily(stock_records)
        if not daily_df.is_empty() and self._repo and persist_ok:
            try:
                self._repo.flush_live_daily(daily_df)
            except Exception as e:
                logger.warning("日K写盘失败: %s", e)

        etf_daily_df = self._build_daily(etf_records)
        if not etf_daily_df.is_empty() and self._repo and persist_ok:
            try:
                self._repo.flush_live_daily_asset("etf", etf_daily_df)
            except Exception as e:
                logger.warning("ETF 日K写盘失败: %s", e)

        # ---- 构建 API 直接值的补充表 (不写 daily, 只用于 enriched 计算) ----
        quote_extra = self._build_quote_extra(stock_records)
        etf_quote_extra = self._build_quote_extra(etf_records)

        # ---- 增量计算 enriched + 写盘 + 更新缓存 ----
        if not daily_df.is_empty() and self._repo and persist_ok:
            self._flush_live_enriched(daily_df, quote_extra, asset_type="stock")
        if not etf_daily_df.is_empty() and self._repo and persist_ok:
            self._flush_live_enriched(etf_daily_df, etf_quote_extra, asset_type="etf")

        # ---- 通知 SSE ----
        self._update_event.set()
        self.ws_publish("quote")   # WS 通道(零线程占用)

        # ---- 策略监控 + 告警评估 ----
        self._evaluate_monitors(daily_df, quote_extra)

    def _fetch_watchlist_quotes(self) -> None:
        """Free 档自选股实时: 只拉取最多 5 个 symbols。"""
        from app.datacore.client import get_paid_realtime_client
        from app.services import preferences

        symbols = preferences.get_realtime_watchlist_symbols()
        if not symbols:
            logger.info("自选实时未配置标的, 跳过行情拉取")
            return

        from app.config import settings as app_settings
        provider_name = (getattr(app_settings, "data_provider", "") or "").strip().lower()
        use_provider = bool(provider_name) and provider_name != "legacy"

        tf = None
        if not use_provider:
            tf = get_paid_realtime_client()
            if tf is None:
                logger.warning("自选实时拉取失败:未配置付费服务器 API Key")
                return

        t0 = time.perf_counter()
        now_ts = time.perf_counter()
        try:
            if use_provider:
                from app.data_providers.registry import get_provider
                provider = get_provider(provider_name)
                resp = provider.get_quotes_dicts(symbols) if hasattr(provider, "get_quotes_dicts") else []
            else:
                resp = tf.quotes.get(symbols=symbols) or []
        except Exception as e:
            logger.warning("自选实时拉取失败: %s", e)
            return

        if not resp:
            logger.warning("自选实时行情数据为空")
            return

        records = []
        for q in resp:
            ext = q.get("ext") or {}
            last_price = q.get("last_price")
            prev_close = q.get("prev_close")
            change_amount = ext.get("change_amount")
            change_pct = ext.get("change_pct")


            if change_pct is None:
                change_pct = q.get("change_pct")
            if change_amount is None:
                change_amount = q.get("change_amount")
            if change_amount is None and last_price is not None and prev_close is not None:
                change_amount = float(last_price) - float(prev_close)
            if change_pct is None and change_amount is not None and prev_close not in (None, 0):
                change_pct = float(change_amount) / float(prev_close) * 100
            records.append({
                "symbol": q.get("symbol"),
                "name": q.get("name") or ext.get("name"),
                "last_price": last_price,
                "prev_close": prev_close,
                "open": q.get("open"),
                "high": q.get("high"),
                "low": q.get("low"),
                "volume": q.get("volume"),
                "amount": q.get("amount"),
                "change_pct": change_pct,
                "change_amount": change_amount,
                "amplitude": ext.get("amplitude"),
                "turnover_rate": ext.get("turnover_rate"),
                "timestamp": q.get("timestamp"),
                "session": q.get("session"),
            })

        fetch_ms = (time.perf_counter() - t0) * 1000
        fetched_at = time.time() * 1000
        with self._lock:
            self._fetch_time = now_ts
            self._fetch_ms = fetch_ms
            self._fetched_at = fetched_at
            self._symbol_count = len(records)
            self._index_symbol_count = 0
            self._etf_symbol_count = 0
            self._index_quotes_cache = None

        # 用户端运行日志可见: 说明标的构成+样例, 不再只有笼统的"行情同步"
        _sample = ",".join(str(r.get("symbol", "")) for r in records[:5])
        logger.info("实时行情同步: %d 只标的(自选+持仓+信号股)的最新价/分时 [%s%s], 耗时 %.0fms",
                    len(records), _sample, "…" if len(records) > 5 else "", fetch_ms)

        daily_df = self._build_daily(records)
        quote_extra = self._build_quote_extra(records)


        persist_ok = self._is_trading_hours()
        if not daily_df.is_empty() and self._repo and persist_ok:
            try:
                self._repo.merge_live_daily_asset("stock", daily_df)
            except Exception as e:
                logger.warning("自选实时日K写盘失败: %s", e)
            self._flush_live_enriched(daily_df, quote_extra, asset_type="stock", merge=True)

        self._update_event.set()
        self.ws_publish("quote")   # WS 通道(零线程占用)
        self._evaluate_monitors(daily_df, quote_extra)

    # ================================================================
    # 工具
    # ================================================================

    @staticmethod
    def _build_daily(records: list[dict]) -> pl.DataFrame:
        '将 API records 转为日K格式 DataFrame (OHLCV + prev_close, 写 kline_daily 用)'
        if not records:
            return pl.DataFrame()
        df = pl.DataFrame(records)
        cols_map = {
            "symbol": "symbol",
            "last_price": "close",
            "open": "open",
            "high": "high",
            "low": "low",
            "volume": "volume",
            "amount": "amount",
            "prev_close": "prev_close",
        }
        select_exprs = []
        for src, dst in cols_map.items():
            if src in df.columns:
                select_exprs.append(pl.col(src).alias(dst))
        if not select_exprs:
            return pl.DataFrame()
        result = df.select(select_exprs).with_columns(
            pl.lit(date.today()).cast(pl.Date).alias("date"),
        )
        # 修复: API 在非交易时段可能返回 open/high/low=0 或 null,
        # 导致蜡烛从 0 开始。用 close 填充这些异常值。
        for col in ("open", "high", "low"):
            if col in result.columns:
                result = result.with_columns(
                    pl.when((pl.col(col) == 0) | pl.col(col).is_null())
                    .then(pl.col("close"))
                    .otherwise(pl.col(col))
                    .alias(col)
                )
        return result

    @staticmethod
    def _build_quote_extra(records: list[dict]) -> pl.DataFrame:
        '构建 API 直接提供的补充字段 (不写 daily, 只传给 enriched 计算)'
        if not records:
            return pl.DataFrame()
        df = pl.DataFrame(records)
        keep = [c for c in [
            "symbol", "prev_close", "change_pct", "change_amount",
            "amplitude", "turnover_rate",
        ] if c in df.columns]
        if not keep or "symbol" not in keep:
            return pl.DataFrame()
        return df.select(keep)

    @staticmethod
    def _build_index_quotes(records: list[dict]) -> pl.DataFrame:
        '构建指数实时行情缓存，不落股票 parquet'
        if not records:
            return pl.DataFrame()
        df = pl.DataFrame(records)
        keep = [c for c in [
            "symbol", "name", "last_price", "prev_close", "open", "high", "low",
            "volume", "amount", "change_pct", "change_amount", "amplitude", "timestamp", "session",
        ] if c in df.columns]
        if not keep or "symbol" not in keep:
            return pl.DataFrame()
        df = df.select(keep)
        if "last_price" in df.columns and "close" not in df.columns:
            df = df.with_columns(pl.col("last_price").alias("close"))
        return df

    @staticmethod
    def _is_trading_hours() -> bool:
        # 用北京时间 cn_now() + 交易日历(含法定节假日), 不依赖容器 TZ。
        # 原实现用裸 datetime.now()+仅判周末: 容器默认 UTC 时(Dockerfile 未设 TZ)会在
        # 错误时段生效, 且节假日照打必盈。全库约定见 market_overview_builder / trade_calendar。
        from app.services.trade_calendar import cn_now, is_trading_day
        now = cn_now()
        if not is_trading_day(now.date()):
            return False
        t = now.time()

        morning = dt_time(9, 15) <= t <= dt_time(11, 35)
        afternoon = dt_time(12, 55) <= t <= dt_time(15, 5)
        return morning or afternoon

    @staticmethod
    def _save_enabled(enabled: bool) -> None:
        from app.services import preferences
        preferences.save({"realtime_quotes_enabled": enabled})

    # ================================================================
    # 策略监控
    # ================================================================

    def _evaluate_monitors(self, daily_df: pl.DataFrame, quote_extra: pl.DataFrame | None) -> None:
        """行情更新后评估统一监控规则引擎,并刷新策略结果缓存。"""
        try:
            # 获取 enriched 数据 (刚算好的)
            enriched_today, enriched_date = self.get_enriched_today()
            if enriched_today.is_empty():
                return

            all_alerts: list[dict] = []
            rule_events: list[dict] = []
            engine = None

            # 通用监控规则评估 (统一引擎: signal/price/market/strategy)
            if self._app_state:
                engine = getattr(self._app_state, "monitor_engine", None)
                if engine and engine.rule_count > 0:
                    # 预构建 symbol → name 映射 (enriched 已 drop name 列, 引擎触发时回填用)
                    try:
                        inst_df = self._app_state.repo.get_instruments()
                        if not inst_df.is_empty() and "symbol" in inst_df.columns and "name" in inst_df.columns:
                            engine.set_name_map({
                                row["symbol"]: row["name"]
                                for row in inst_df.select(["symbol", "name"]).iter_rows(named=True)
                                if row.get("name")
                            })
                    except Exception as e:
                        logger.debug("name_map 构建失败 (不影响监控): %s", e)
                    rule_events = engine.evaluate(enriched_today)
                    if rule_events:
                        # 落盘到 alerts.jsonl
                        try:
                            from app.services import alert_store
                            alert_store.append_many(
                                self._app_state.repo.store.data_dir, rule_events,
                            )
                        except Exception as e:
                            logger.warning("告警落盘失败: %s", e)
                        # 邮件通知(每日同规则+标的去重, 后台线程不阻塞行情)
                        try:
                            from app.services import mailer
                            _dd = self._app_state.repo.store.data_dir
                            threading.Thread(
                                target=mailer.notify_alerts, args=(_dd, list(rule_events)),
                                daemon=True,
                            ).start()
                        except Exception as e:
                            logger.debug("告警邮件跳过: %s", e)
                        # 转为 SSE 推送格式 (兼容旧 alert schema)
                        for ev in rule_events:
                            all_alerts.append({
                                "source": ev["source"],
                                "type": ev["type"],
                                "rule_id": ev.get("rule_id"),
                                "strategy_id": ev.get("rule_id") if ev["source"] == "strategy" else None,
                                "symbol": ev["symbol"],
                                "name": ev["name"],
                                "message": ev["message"],
                                "price": ev["price"],
                                "change_pct": ev["change_pct"],
                                "signals": ev["signals"],
                                "severity": ev.get("severity", "info"),
                                "conditions": ev.get("conditions") or [],
                                "logic": ev.get("logic") or "and",
                            })

            # 策略页实时回显: 不写文件 (实时行情每轮更新 enriched, 写文件会被 read_cache
            # 的 mtime 校验判过期, 反复读不到)。监控引擎本轮已算出的结果存在内存
            # (latest_strategy_results), 由 /api/screener/cached 端点直接叠加读取。

            # 推入待推送队列 + 通知 SSE (含背压保护)
            if all_alerts:
                with self._lock:
                    self._pending_alerts.extend(all_alerts)
                    # 背压: 超出上限丢弃最旧
                    if len(self._pending_alerts) > self._max_pending_alerts:
                        overflow = len(self._pending_alerts) - self._max_pending_alerts
                        self._pending_alerts = self._pending_alerts[overflow:]
                self._alert_event.set()


                self.ws_publish("alert", {"alerts": list(all_alerts)})
                logger.info("监控评估完成: %d 条通知", len(all_alerts))

                # 系统通知 (可选通道, 由 preferences 开关控制)。
                # cooldown 去重已在 MonitorRuleEngine 做过, 这里只负责转发。
                self._maybe_send_system_notifications(all_alerts)

            # Webhook 推送 (飞书等外部 IM, 由规则 webhook_enabled 开关控制)。
            # 紧随系统通知, 同样静默降级不阻断主流程。
            if rule_events:
                self._maybe_send_webhook(rule_events, engine)

        except Exception as e:
            logger.warning("监控评估失败: %s", e)

    def _maybe_send_webhook(self, rule_events: list[dict], engine) -> None:
        '把告警通过 Webhook 推送到外部 IM (由规则 webhook_enabled 开关控制)'
        try:
            from app.services import preferences, webhook_adapter

            url = preferences.get_feishu_webhook_url()
            if not url:
                return
            secret = preferences.get_feishu_webhook_secret()

            # 反查规则, 过滤出启用推送的事件
            source_labels = {
                "strategy": "策略", "signal": "信号",
                "price": "价格", "market": "异动",
            }
            rules = engine.rules if engine is not None else {}
            pushed = 0
            for ev in rule_events:
                rule = rules.get(ev.get("rule_id"))
                if not rule or not rule.get("webhook_enabled"):
                    continue
                source = ev.get("source", "")
                source_label = source_labels.get(source, source or "通知")
                symbol = ev.get("symbol") or ""
                name = ev.get("name") or ""
                message = ev.get("message") or ""
                title = f"涨停狙击手 · {source_label}"
                body = f"{symbol} {name} {message}".strip() if symbol else (message or name)
                if webhook_adapter.send_feishu(url, title, body, secret):
                    pushed += 1
            if pushed:
                logger.info("飞书 Webhook 推送: %d 条", pushed)
        except Exception as e:
            logger.debug("Webhook 推送异常 (不影响告警主流程): %s", e)

    def _maybe_send_system_notifications(self, all_alerts: list[dict]) -> None:
        '把告警转发到操作系统通知中心 (由 preferences 开关控制)'
        try:
            from app.services import notify_adapter, preferences

            if not preferences.get_system_notify_enabled():
                return

            for ev in all_alerts:
                # 通知标题: 用 source 分类 (策略/信号/价格/异动)
                source = ev.get("source", "")
                source_label = {
                    "strategy": "策略", "signal": "信号",
                    "price": "价格", "market": "异动",
                }.get(source, source or "通知")

                name = ev.get("name") or ""
                symbol = ev.get("symbol") or ""
                message = ev.get("message") or ""

                # 正文: 优先用现成 message, 拼上 symbol/name 让用户一眼定位
                if symbol:
                    body = f"{symbol} {name} {message}".strip()
                else:
                    body = message or name

                title = f"涨停狙击手 · {source_label}"
                notify_adapter.notify(title, body)
        except Exception as e:
            logger.debug("系统通知发送异常 (不影响告警主流程): %s", e)

    @staticmethod
    def _get_strategy_monitor():
        """获取 StrategyMonitorService — 不再使用, 改用 _app_state 注入。"""
        return None

    # ================================================================
    # enriched 增量计算
    # ================================================================

    def _flush_live_enriched(self, daily_df: pl.DataFrame, quote_extra: pl.DataFrame = None, asset_type: str = "stock", merge: bool = False) -> None:
        '增量计算今天的 enriched: 用昨天的递推状态 + 今天 OHLCV → 只算今天 5500 行'
        try:
            today = date.today()
            t0 = time.perf_counter()

            # ---- 尝试增量路径 ----
            live_agg = self._repo.get_live_agg() if asset_type == "stock" else pl.DataFrame()
            prev_enriched, prev_date = (
                self._repo.get_enriched_latest()
                if asset_type == "stock"
                else self._repo.get_enriched_latest_asset(asset_type)
            )

            use_incremental = (
                asset_type == "stock"
                and not live_agg.is_empty()
                and not prev_enriched.is_empty()
                and prev_date is not None
            )

            if use_incremental:
                from app.indicators.pipeline import compute_enriched_today
                instruments = self._repo.get_instruments()
                # 将 API 直接提供的补充字段 JOIN 到 daily_df
                today_ohlcv = daily_df
                if quote_extra is not None and not quote_extra.is_empty():
                    today_ohlcv = daily_df.join(quote_extra, on="symbol", how="left")
                enriched_today = compute_enriched_today(
                    live_agg=live_agg,
                    prev_enriched=prev_enriched,
                    today_ohlcv=today_ohlcv,
                    instruments=instruments,
                )
                if enriched_today.is_empty():
                    logger.warning("增量计算结果为空, 回退到全量计算")
                    use_incremental = False

            # ---- 全量回退路径 ----
            if not use_incremental:
                from datetime import timedelta

                from app.indicators.pipeline import compute_enriched

                logger.info("日线因子表全量计算(实时聚合=%s, 上次日期=%s)",
                            "ok" if not live_agg.is_empty() else "空", prev_date)

                cutoff = today - timedelta(days=90)
                table = "kline_etf_daily" if asset_type == "etf" else "kline_daily"
                daily_glob = str(self._repo.store.data_dir / table / "**" / "*.parquet")
                ohlcv_cols = ["symbol", "date", "open", "high", "low", "close", "volume", "amount"]
                hist_df = (
                    pl.scan_parquet(daily_glob)
                    .filter(pl.col("date") >= cutoff)
                    .sort(["symbol", "date"])
                    .collect()
                )
                if hist_df.is_empty():
                    return

                hist_cols = [c for c in ohlcv_cols if c in hist_df.columns]
                hist_df = hist_df.select(hist_cols).filter(pl.col("date") != today)
                daily_ohlcv = daily_df.select([c for c in ohlcv_cols if c in daily_df.columns])
                full_df = pl.concat([hist_df, daily_ohlcv], how="diagonal_relaxed")
                full_df = full_df.sort(["symbol", "date"])

                factor_dir = "adj_factor_etf" if asset_type == "etf" else "adj_factor"
                factor_path = self._repo.store.data_dir / factor_dir / "all.parquet"
                factors = pl.DataFrame()
                if factor_path.exists():
                    try:
                        factors = pl.read_parquet(factor_path)
                    except Exception:
                        pass
                instruments = self._repo.get_instruments() if asset_type == "stock" else None

                enriched_full = compute_enriched(full_df, factors=factors, instruments=instruments)
                enriched_today = enriched_full.filter(pl.col("date") == today)

            if enriched_today.is_empty():
                return

            # ---- 写盘 + 更新缓存 ----
            if merge:
                self._repo.merge_live_enriched_asset(asset_type, enriched_today)
            else:
                self._repo.flush_live_enriched_asset(asset_type, enriched_today)

            elapsed = time.perf_counter() - t0
            mode_label = "增量" if use_incremental else "全量"
            logger.info("日线因子表%s计算: %d 只, %s, 耗时 %.0fms",
                        mode_label, len(enriched_today), today, elapsed * 1000)
        except Exception as e:
            logger.warning("日线因子表计算失败: %s", e)
