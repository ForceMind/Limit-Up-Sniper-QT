'Biying (必盈) market data provider.'
from __future__ import annotations

import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import polars as pl

from app.data_providers.base import AssetType, ProviderCapabilities
from app.data_providers.breaker_patience import patient_call
from app.data_providers.http_client import HttpSource
from app.data_providers.normalizer import normalize_daily, normalize_instruments

logger = logging.getLogger(__name__)

BIYING_BASE = "https://api.biyingapi.com"
# 全市场实时快照专用域(一次返回全A股, 限1次/分)。用于市场看板 breadth ——
# 单只 ssjy / 批量 ssjy_more(≤20) 做不到全市场(5200只会撞3000/min)。
BIYING_ALL_BASE = "https://all.biyingapi.com"


MINUTE_FETCH_WORKERS = int(os.getenv("BIYING_MINUTE_WORKERS", "16"))


def _biying_symbol(sym: str) -> str:

    raw = str(sym or "").strip()
    if "." in raw:
        return raw.upper()
    code = raw.zfill(6)
    if code.startswith(("6", "5")):   # 6xxxxx 沪市股票 / 5xxxxx 沪市基金
        return f"{code}.SH"
    if code.startswith(("8", "4", "9")):
        return f"{code}.BJ"
    return f"{code}.SZ"              # 0/3 深市股票 / 1 深市基金 均归 .SZ


def _plain_code(sym: str) -> str:
    return str(sym or "").split(".")[0].strip().zfill(6)


def _ymd(dt: datetime | None) -> str:
    return dt.strftime("%Y%m%d") if dt else ""


BIYING_RPM = int(os.getenv("BIYING_RPM", "2800"))
_SOURCE = HttpSource("biying", rpm=BIYING_RPM, timeout=20.0)

# 降级计数: 各方法把上游失败吞成空(保持调用方契约)时如实记账 ——
# "静默回退就是撒谎", 吞可以, 不留痕不行。经 /api/data/status 外显。
_degraded: dict[str, int] = {}
_degraded_lock = threading.Lock()


def _swallow(method: str, exc: Exception) -> None:
    """上游失败吞成空值前必须过这里: 记 WARNING(带源标记) + 计数。"""
    with _degraded_lock:
        _degraded[method] = _degraded.get(method, 0) + 1
    logger.warning("必盈取数降级 source=biying method=%s: %r", method, exc)


def degraded_counts() -> dict[str, int]:
    with _degraded_lock:
        return dict(_degraded)


def _http_get_json(url: str, timeout: int = 20):
    """全部必盈取数的唯一出口(限速+重试+熔断收在 HttpSource 里)。"""
    return _SOURCE.get_json(url, timeout=timeout)


class BiyingProvider:
    """必盈 data provider implementing the ``MarketDataProvider`` protocol."""

    name = "biying"
    capabilities = ProviderCapabilities(
        instruments=True,
        daily=True,
        adj_factor=False,
        minute=True,
        realtime=True,
        financial=True,
    )

    def __init__(self) -> None:
        # bug2 单标的失败追踪: get_daily() 结束后覆写为该次调用里"真因上游异常丢的"
        # 标的清单(区分于"请求成功但真实无数据")。get_provider() 每次都 new 一个实例
        # (见 registry.py), sync_daily_batch 内 chunk 是串行调用, 不会被并发覆盖。
        self.last_failed_symbols: list[str] = []


        self.last_failed_minute_symbols: list[str] = []

    @property
    def license(self) -> str:
        """动态解析 license: env → secrets_store(设置页保存) → settings。

        设置页保存新 license 后无需重启即生效(provider 实例被 registry 缓存)。
        """
        lic = os.getenv("BIYING_LICENSE", "").strip()
        if lic:
            return lic
        try:
            from app import secrets_store
            lic = str(secrets_store.load().get("biying_license") or "").strip()
            if lic:
                return lic
        except Exception:
            pass
        try:
            from app.config import settings
            return (settings.biying_license or "").strip()
        except Exception:
            return ""

    # -- internal ----------------------------------------------------------
    def _history(self, biying_symbol: str, level: str, st: str, et: str, fq: str = "n",
                 *, raise_on_error: bool = False) -> list[dict]:
        'raise_on_error=False(默认, 兼容全部既有调用方): 上游异常吞成 [] 不外露'
        if not self.license:
            return []
        url = (
            f"{BIYING_BASE}/hsstock/history/{biying_symbol}/{level}/{fq}/{self.license}"
            f"?st={st}&et={et}&lt=100000"
        )
        try:
            data = _http_get_json(url)
        except Exception as e:
            _swallow("_history", e)
            if raise_on_error:
                raise
            return []
        return data if isinstance(data, list) else []

    def _history_patient(self, biying_symbol: str, level: str, st: str, et: str, fq: str = "n") -> list[dict]:
        """批量取数用: 同 `_history(raise_on_error=True)`, 但熔断器 open 时先等冷却再重试(见 breaker_patience)。"""
        return patient_call(lambda: self._history(biying_symbol, level, st, et, fq, raise_on_error=True))

    # -- contract ----------------------------------------------------------
    def get_instruments(self, asset_type: AssetType) -> pl.DataFrame:
        'Biying 标的列表'
        if not self.license:
            return pl.DataFrame()
        if asset_type == "etf":
            url = f"{BIYING_BASE}/hjstock/etf/list/{self.license}"
        else:
            url = f"{BIYING_BASE}/hslt/list/{self.license}"
        try:
            data = _http_get_json(url, timeout=30)
        except Exception as e:
            _swallow("get_instruments", e)
            return pl.DataFrame()
        if not isinstance(data, list):
            return pl.DataFrame()
        rows = []
        for x in data:
            if not isinstance(x, dict):
                continue
            # 必盈列表统一 dm(代码)/mc(名称)/jys(交易所); 容错兼容 code/name/symbol/exchange。
            dm = str(x.get("dm") or x.get("code") or x.get("symbol") or "")
            code = dm.split(".")[0].strip()
            name = str(x.get("mc") or x.get("name") or "").strip()
            if not code:
                continue
            rows.append(
                {
                    "symbol": code,
                    "name": name,
                    "exchange": str(x.get("jys") or x.get("exchange") or "").strip(),
                    "list_date": None,
                    # 退市股名称含"退"; 其余视为在市。
                    "status": "delisted" if "退" in name else "active",
                }
            )
        return normalize_instruments(rows, asset_type=asset_type, source=self.name)

    def get_index_instruments(self) -> pl.DataFrame:
        '指数列表: /hsindex/list/{lic}'
        if not self.license:
            return pl.DataFrame()
        try:
            data = _http_get_json(f"{BIYING_BASE}/hsindex/list/{self.license}", timeout=30)
        except Exception as e:
            _swallow("get_index_instruments", e)
            return pl.DataFrame()
        if not isinstance(data, list):
            return pl.DataFrame()
        rows = []
        for x in data:
            if not isinstance(x, dict):
                continue
            dm = str(x.get("dm") or x.get("code") or x.get("symbol") or "").strip()
            name = str(x.get("mc") or x.get("name") or "").strip()
            if not dm:
                continue
            if "." not in dm:
                code = dm.zfill(6)
                jys = str(x.get("jys") or "").upper()
                if jys in ("SH", "SZ", "BJ"):
                    dm = f"{code}.{jys}"
                elif code.startswith("399"):
                    dm = f"{code}.SZ"
                else:
                    dm = f"{code}.SH"   # 000/999 等上证系
            code = dm.split(".")[0]
            rows.append({"symbol": dm, "name": name, "code": code,
                         "exchange": str(x.get("jys") or dm.split(".")[-1])})
        return normalize_instruments(rows, asset_type="index", source=self.name)

    def get_indicators(self, symbol: str, lt: int = 8) -> list[dict]:
        '行情指标(换手率 3t 等): /hsstock/indicators/{sym}/{lic}?lt=N'
        if not self.license:
            return []
        bsym = _biying_symbol(symbol)
        try:
            data = _http_get_json(f"{BIYING_BASE}/hsstock/indicators/{bsym}/{self.license}?lt={int(lt)}", timeout=25)
        except Exception as e:
            _swallow("get_indicators", e)
            return []
        return data if isinstance(data, list) else []

    def get_depth5(self, symbol: str) -> dict | None:
        '五档盘口: /hsstock/real/five/{code}/{lic} -> {ask/bid_volumes, ask/bid_prices}'
        if not self.license:
            return None
        code = str(symbol).split(".")[0]
        try:
            d = _http_get_json(f"{BIYING_BASE}/hsstock/real/five/{code}/{self.license}", timeout=8)
        except Exception as e:
            _swallow("get_depth5", e)
            return None
        if not isinstance(d, dict):
            return None

        def _floats(key: str) -> list[float]:
            v = d.get(key) or []
            if not isinstance(v, list):
                v = [v]
            return [float(x or 0) for x in v]

        vs, vb = _floats("vs"), _floats("vb")
        return {
            "ask_volumes": vs,
            "bid_volumes": vb,
            "ask_prices": _floats("ps"),
            "bid_prices": _floats("pb"),
        }

    def get_latest_bar(self, symbol: str, level: str = "d", fq: str = "n") -> dict | None:
        '最新一根K线: /hsstock/latest/{code.EX}/{level}/{fq}/{lic}?lt=1'
        if not self.license:
            return None
        bsym = _biying_symbol(symbol)
        try:
            d = _http_get_json(
                f"{BIYING_BASE}/hsstock/latest/{bsym}/{level}/{fq}/{self.license}?lt=1",
                timeout=8)
        except Exception as e:
            _swallow("get_latest_bar", e)
            return None
        if isinstance(d, dict):          # 单条也可能不裹数组, 两种形状都收
            return d
        if isinstance(d, list) and d:
            last = d[-1]                 # 升序 ⇒ 取最后一根(见 docstring 坑 2)
            return last if isinstance(last, dict) else None
        return None

    def get_index_realtime(self, symbols: list[str]) -> list[dict]:
        """指数实时行情: /hsindex/real/time/{sym}/{lic}。返回归一化字段(不含name, 调用方补)。"""
        if not self.license:
            return []
        out = []
        for sym in symbols:
            try:
                d = _http_get_json(f"{BIYING_BASE}/hsindex/real/time/{sym}/{self.license}", timeout=6)
            except Exception as e:
                _swallow("get_index_realtime", e)
                continue
            if not isinstance(d, dict) or d.get("p") is None:
                continue
            out.append({
                "symbol": sym, "last_price": d.get("p"), "change_pct": d.get("pc"),
                "open": d.get("o"), "high": d.get("h"), "low": d.get("l"),
                "prev_close": d.get("yc"), "amount": d.get("cje"), "volume": d.get("v"),
            })
        return out

    def get_sector_tree(self) -> list[dict]:
        """指数/行业/概念树: /hszg/list/{lic}。返回原始节点列表。"""
        if not self.license:
            return []
        try:
            d = _http_get_json(f"{BIYING_BASE}/hszg/list/{self.license}", timeout=30)
        except Exception as e:
            _swallow("get_sector_tree", e)
            return []
        return d if isinstance(d, list) else []

    def get_sector_members(self, code: str) -> list[dict]:
        """某指数/行业/概念的成分股: /hszg/gg/{code}/{lic}。返回原始成员列表。"""
        if not self.license:
            return []
        try:
            d = _http_get_json(f"{BIYING_BASE}/hszg/gg/{code}/{self.license}", timeout=15)
        except Exception as e:
            _swallow("get_sector_members", e)
            return []
        return d if isinstance(d, list) else []

    def get_financials(self, code: str, table: str) -> list[dict]:
        '财务四表单股拉取(中间层统一入口)'
        ep = {
            "metrics": "cwzb", "income": "lrb",
            "balance_sheet": "zcfzb", "cash_flow": "xjllb",
        }.get(table)
        if not ep or not self.license:
            return []
        plain = str(code).split(".")[0]
        try:
            d = _http_get_json(f"{BIYING_BASE}/hscp/{ep}/{plain}/{self.license}", timeout=10)
        except Exception as e:
            _swallow("get_financials", e)
            return []
        return d if isinstance(d, list) else ([d] if isinstance(d, dict) else [])

    def _daily_one(self, sym: str, st: str, et: str, asset_type: AssetType) -> tuple[pl.DataFrame | None, bool]:
        '返回 (归一化结果或None, 是否因上游异常失败)'
        bsym = _biying_symbol(sym)
        try:
            rows = self._history_patient(bsym, "d", st, et, "n")
            failed = False
        except Exception:
            rows = []
            failed = True
        recs = []
        for x in rows:
            if not isinstance(x, dict):
                continue
            t = str(x.get("t") or "")[:10]
            if not t:
                continue
            recs.append({
                "date": t, "open": x.get("o"), "high": x.get("h"),
                "low": x.get("l"), "close": x.get("c"),
                "volume": x.get("v"), "amount": x.get("a"),


                "pc": x.get("pc"),
            })
        if not recs:
            return None, failed

        out_sym = bsym if asset_type == "index" else _plain_code(sym)
        normalized = normalize_daily(recs, default_symbol=out_sym, source=self.name)
        return (normalized if not normalized.is_empty() else None), failed

    def get_daily(
        self,
        symbols: list[str],
        start_time: datetime | None,
        end_time: datetime | None,
        asset_type: AssetType,
    ) -> pl.DataFrame:
        if not symbols:
            return pl.DataFrame()
        st, et = _ymd(start_time), _ymd(end_time)
        from concurrent.futures import ThreadPoolExecutor
        # 必盈单标的接口, 串行逐只被网络往返卡在~400/min。并发拉取(8 worker ≈ 2400/min,
        # 留余量不超必盈 3000/min 限速); 单只失败(网络异常)记入 last_failed_symbols,
        # 不影响本批其余标的照常返回(见 _daily_one 的 bug2 说明)。
        frames: list[pl.DataFrame] = []
        failed_symbols: list[str] = []
        with ThreadPoolExecutor(max_workers=8) as ex:
            results = ex.map(lambda s: self._daily_one(s, st, et, asset_type), symbols)
            for sym, (df, failed) in zip(symbols, results, strict=True):
                if failed:
                    failed_symbols.append(sym)
                if df is not None and not df.is_empty():
                    frames.append(df)
        self.last_failed_symbols = failed_symbols
        return pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame()

    def get_adj_factors(
        self,
        symbols: list[str],
        start_time: datetime | None,
        end_time: datetime | None,
        asset_type: AssetType,
    ) -> pl.DataFrame:

        return pl.DataFrame()

    def get_minute(
        self,
        symbols: list[str],
        start_time: datetime | None,
        end_time: datetime | None,
        asset_type: AssetType,
        freq: str = "5m",
    ) -> pl.DataFrame:
        if not symbols:
            self.last_failed_minute_symbols = []   # 空批不继承上一批的失败清单
            return pl.DataFrame()
        level = {"5m": "5", "15m": "15", "30m": "30", "60m": "60", "1m": "5"}.get(freq, "5")
        st, et = _ymd(start_time), _ymd(end_time)
        def _one(sym: str) -> tuple[pl.DataFrame | None, bool]:
            '返回 (归一化结果或None, 是否因上游异常失败)'
            bsym = _biying_symbol(sym)


            code = bsym if asset_type == "index" else _plain_code(sym)
            try:
                rows = self._history_patient(bsym, level, st, et, "n")
                failed = False
            except Exception:
                rows = []
                failed = True
            recs = []
            for x in rows:
                if not isinstance(x, dict):
                    continue
                t = str(x.get("t") or "")
                if not t:
                    continue
                recs.append(
                    {
                        "symbol": code,
                        "asset_type": asset_type,
                        "source": self.name,
                        "datetime": t,
                        "open": x.get("o"),
                        "high": x.get("h"),
                        "low": x.get("l"),
                        "close": x.get("c"),
                        "volume": x.get("v"),
                        "amount": x.get("a"),
                        "freq": freq,
                    }
                )
            if not recs:
                return None, failed
            df = pl.DataFrame(recs)


            df = df.with_columns(
                pl.col("datetime").str.to_datetime(strict=False).alias("datetime")
            ).filter(pl.col("datetime").is_not_null())
            return (df if df.height else None), failed


        frames: list[pl.DataFrame] = []
        failed_symbols: list[str] = []
        if len(symbols) <= 1 or MINUTE_FETCH_WORKERS <= 1:
            results = [_one(sym) for sym in symbols]
        else:
            with ThreadPoolExecutor(max_workers=MINUTE_FETCH_WORKERS) as pool:
                results = list(pool.map(_one, symbols))
        for sym, (df, failed) in zip(symbols, results, strict=True):
            if failed:
                failed_symbols.append(sym)
            if df is not None and not df.is_empty():
                frames.append(df)
        self.last_failed_minute_symbols = failed_symbols
        return pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame()


    @staticmethod
    def _normalize_quote(d: dict, symbol: str) -> dict | None:
        '把必盈 ssjy / ssjy_more 的单条原始 dict 规整成统一行情结构'
        if not isinstance(d, dict) or d.get("p") is None:
            return None
        try:
            p = float(d.get("p") or 0)
            pc_pct = float(d.get("pc") or 0)           # 涨幅%
            yc = d.get("yc")                           # 昨收(批量接口直接给)
            if yc not in (None, "", 0, "0"):
                prev_close = float(yc)
            elif p and pc_pct not in (-100,):
                prev_close = p / (1 + pc_pct / 100)
            else:
                prev_close = None
            return {
                "symbol": symbol,
                "last_price": p,
                "prev_close": round(prev_close, 4) if prev_close else None,
                "open": float(d.get("o") or 0) or None,
                "high": float(d.get("h") or 0) or None,
                "low": float(d.get("l") or 0) or None,
                "volume": float(d.get("v") or 0) or None,
                "amount": float(d.get("cje") or 0) or None,
                "timestamp": int(datetime.now().timestamp() * 1000),
                "session": "regular",
                "ext": {
                    "change_pct": pc_pct,
                    "amplitude": float(d.get("zf") or 0) or None,
                    # 换手率: ssjy/ssjy_more 用 hs, 全市场 ssjy/all 用 tr —— 两者兼容
                    "turnover_rate": float(d.get("hs") or d.get("tr") or 0) or None,
                },
            }
        except (TypeError, ValueError):
            return None

    def _quote_one(self, symbol: str) -> dict | None:
        code = symbol.split(".")[0]
        try:
            d = _http_get_json(f"{BIYING_BASE}/hsrl/ssjy/{code}/{self.license}", timeout=8)
        except Exception as e:
            _swallow("_quote_one", e)
            return None
        return self._normalize_quote(d, symbol)

    def _quote_batch(self, code_to_sym: dict[str, str], codes: list[str]) -> list[dict]:
        """批量实时: /hsrl/ssjy_more(一次≤20只)。失败回退逐只 _quote_one 兜底。"""
        if not codes:
            return []
        codes_param = ",".join(codes)
        try:
            data = _http_get_json(
                f"{BIYING_BASE}/hsrl/ssjy_more/{self.license}?stock_codes={codes_param}",
                timeout=10,
            )
        except Exception as e:
            _swallow("_quote_batch", e)
            data = None
        # ssjy_more 返回股票 dict 列表(每条带 dm=代码); 容错 {"...":[...]} 形态
        rows: list | None = None
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict):
            for v in data.values():
                if isinstance(v, list):
                    rows = v
                    break
        if not rows:
            # 批量失败(限流/license/网络/单批空): 逐只兜底, 保证盘中不断粮
            return [q for q in (self._quote_one(code_to_sym[c]) for c in codes) if q]
        out: list[dict] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            symbol = code_to_sym.get(_plain_code(item.get("dm") or ""))
            if not symbol:
                continue
            q = self._normalize_quote(item, symbol)
            if q:
                out.append(q)
        return out

    def get_quotes_dicts(self, symbols: list[str]) -> list[dict]:
        '批量实时行情: 走必盈批量接口 ssjy_more(每次≤20只), 多批线程池并发'
        if not symbols or not self.license:
            return []
        from concurrent.futures import ThreadPoolExecutor

        # code(6位)→ 原始 symbol 映射: 返回按 dm 回填, 保持调用方传入的 symbol 形态
        code_to_sym: dict[str, str] = {_plain_code(s): s for s in symbols}
        codes = list(code_to_sym.keys())
        chunks = [codes[i:i + 20] for i in range(0, len(codes), 20)]

        out: list[dict] = []
        with ThreadPoolExecutor(max_workers=8) as ex:
            for part in ex.map(lambda c: self._quote_batch(code_to_sym, c), chunks):
                out.extend(part)
        return out

    def get_limit_up_pool(self, date_str: str) -> list[dict]:
        '涨停股池: /hslt/ztgc/{YYYY-MM-DD}/{lic}'
        if not self.license or not date_str:
            return []
        try:
            data = _http_get_json(f"{BIYING_BASE}/hslt/ztgc/{date_str}/{self.license}", timeout=15)
        except Exception as e:
            _swallow("get_limit_up_pool", e)
            return []
        rows: list | None = None
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict):
            for v in data.values():
                if isinstance(v, list):
                    rows = v
                    break
        if not rows:
            return []

        def _f(x):
            try:
                return float(x)
            except (TypeError, ValueError):
                return None

        def _i(x):
            try:
                return int(float(x))
            except (TypeError, ValueError):
                return 0

        out: list[dict] = []
        for it in rows:
            if not isinstance(it, dict):
                continue
            code = _plain_code(it.get("dm") or "")
            if len(code) != 6 or not code.isdigit():
                continue
            out.append({
                "symbol": _biying_symbol(code),
                "code": code,
                "name": it.get("mc") or "",
                "change_pct": _f(it.get("zf")),
                "boards": _i(it.get("lbc")),          # 连板数
                "first_seal_time": it.get("fbt"),
                "seal_amount": _f(it.get("zj")),       # 封板资金
                "break_count": _i(it.get("zbc")),      # 炸板次数
                "turnover_rate": _f(it.get("hs")),
                "float_mktcap": _f(it.get("lt")),
            })
        return out

    def get_market_snapshot(self) -> list[dict]:
        '全市场实时快照: /hsrl/ssjy/all/{lic}(一次返回全A股, 必盈限1次/分)'
        if not self.license:
            return []
        try:
            data = _http_get_json(f"{BIYING_ALL_BASE}/hsrl/ssjy/all/{self.license}", timeout=30)
        except Exception as e:
            _swallow("get_market_snapshot", e)
            return []
        rows: list | None = None
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict):
            for v in data.values():
                if isinstance(v, list):
                    rows = v
                    break
        if not rows:
            return []
        out: list[dict] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            code = _plain_code(item.get("dm") or item.get("symbol") or "")
            if len(code) != 6 or not code.isdigit():
                continue
            q = self._normalize_quote(item, _biying_symbol(code))
            if q:
                out.append(q)
        return out

    def get_realtime_quotes(self, symbols: list[str], asset_type: str = "stock") -> list[dict]:
        '按 asset_type 分派实时行情到正确接口(平台层统一入口, 换源只改本方法)'
        if not symbols:
            return []
        if asset_type == "index":
            # 指数专用源(与股票物理隔离)。index_sources 已封装必盈 hsindex + 多源降级。
            from app.services.index_sources import index_realtime
            rows, _src = index_realtime(symbols)
            return rows
        return self.get_quotes_dicts(symbols)

    def get_realtime(
        self,
        universes: list[str] | None = None,
        symbols: list[str] | None = None,
    ) -> pl.DataFrame:
        rows = self.get_quotes_dicts(symbols or [])
        if not rows:
            return pl.DataFrame()
        flat = [{**{k: v for k, v in r.items() if k != "ext"}, **(r.get("ext") or {})} for r in rows]
        return pl.DataFrame(flat)
