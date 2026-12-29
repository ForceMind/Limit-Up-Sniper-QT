'AKShare provider: 免费源的日线回退 + 研究用数据集(龙虎榜/同花顺板块/涨停池)'
from __future__ import annotations

import logging
import sys
import threading
from datetime import date, datetime
from importlib import metadata as importlib_metadata
from importlib import util as importlib_util
from typing import Any, Literal

import polars as pl

from app.data_providers.akshare_source import CallSource, rpm_from_env
from app.data_providers.base import AssetType, ProviderCapabilities
from app.data_providers.http_client import SourceError
from app.data_providers.normalizer import normalize_daily

logger = logging.getLogger(__name__)

SOURCE_NAME = "akshare"
_HIST_TIMEOUT_S = 20.0

# 成交额÷(收盘价×成交量): 成交量是"股"时≈1(均价/收盘价), 是"手"时≈100。
# 两个区间之间(3~30)与区间之外都判不出来 → 抛错, 不猜。
_SHARES_RATIO = (0.3, 3.0)
_LOTS_RATIO = (30.0, 300.0)

BoardKind = Literal["industry", "concept"]
_BOARD_FUNCS = {
    "industry": ("stock_board_industry_name_ths", "stock_board_industry_index_ths"),
    "concept": ("stock_board_concept_name_ths", "stock_board_concept_index_ths"),
}


class AkshareUnavailableError(RuntimeError):
    """akshare 没装(或装了但 import 失败)。区别于取数失败 —— 这是环境问题, 不是上游问题。"""


class VolumeUnitError(ValueError):
    """成交量单位无法从 成交额÷(收盘价×成交量) 判定, 该标的不输出(宁缺勿猜)。"""


def _import_akshare():
    try:
        import akshare as ak
    except Exception as e:      # ImportError 以及 numpy/pandas 不兼容等导入期错误
        raise AkshareUnavailableError(
            "未安装 akshare(或导入失败), AKShare 数据源不可用: "
            f"{e!r}。请执行 `uv sync --extra akshare` 安装可选依赖。"
        ) from e
    return ak


_SHARED_SOURCE: CallSource | None = None
_SHARED_LOCK = threading.Lock()


def _shared_source() -> CallSource:
    """进程内共用一个源: 同一个上游共用熔断与限速, 多个 provider 实例不能各开一份配额。"""
    global _SHARED_SOURCE
    with _SHARED_LOCK:
        if _SHARED_SOURCE is None:
            _SHARED_SOURCE = CallSource(SOURCE_NAME, rpm=rpm_from_env())
        return _SHARED_SOURCE


# -- 代码与日期 -----------------------------------------------------------------
def _split_symbol(sym: str) -> tuple[str, str | None]:
    '返回 (6 位代码, 交易所小写或 None)'
    raw = str(sym or "").strip().lower()
    if not raw:
        raise ValueError("空的证券代码")
    if "." in raw:
        code, _, exch = raw.partition(".")
        return code.zfill(6), exch
    if raw[:2] in ("sh", "sz", "bj") and raw[2:].isdigit():
        return raw[2:].zfill(6), raw[:2]
    if not raw.isdigit():
        raise ValueError(f"无法识别的证券代码: {sym!r}")
    return raw.zfill(6), None


def _stock_exchange(code: str) -> str:
    # 与 biying_provider._biying_symbol 同一推断(不 import 它: 它导入时会登记必盈源);
    # 900 开头是沪市 B 股, 不是北交所。
    if code.startswith(("6", "5", "900")):
        return "sh"
    if code.startswith(("8", "4", "9")):
        return "bj"
    return "sz"


def _tx_stock_symbol(sym: str) -> tuple[str, str]:

    code, exch = _split_symbol(sym)
    exch = exch or _stock_exchange(code)
    if exch not in ("sh", "sz", "bj"):
        raise ValueError(f"无法识别的交易所后缀: {sym!r}")
    return f"{exch}{code}", code


def _tx_index_symbol(sym: str) -> tuple[str, str]:

    code, exch = _split_symbol(sym)
    if exch not in ("sh", "sz", "bj"):
        raise ValueError(f"指数代码必须带交易所后缀(如 000001.SH): {sym!r}")
    return f"{exch}{code}", f"{code}.{exch.upper()}"


def _ymd(value: date | datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime | date):
        return value.strftime("%Y%m%d")
    text = str(value).strip().replace("-", "")
    if len(text) != 8 or not text.isdigit():
        raise ValueError(f"日期格式应为 YYYYMMDD 或 YYYY-MM-DD: {value!r}")
    return text


def _require_ymd(value: date | datetime | str, label: str) -> str:
    out = _ymd(value)
    if out is None:
        raise ValueError(f"{label} 不能为空")
    return out


# -- 日线整形 -------------------------------------------------------------------
def _volume_to_lots(df: pl.DataFrame) -> pl.DataFrame:
    """把腾讯个股日线的 volume 统一成手。判定逐标的做(单位按代码前缀整段一致)。"""
    usable = df.filter(
        (pl.col("volume") > 0) & (pl.col("close") > 0) & (pl.col("amount") > 0)
    )
    if usable.is_empty():
        return df       # 没有成交的区间(全停牌): 单位无关紧要, 停牌行随后被 normalize_daily 过滤
    ratio = (usable["amount"] / (usable["close"] * usable["volume"])).median()
    if _SHARES_RATIO[0] <= ratio <= _SHARES_RATIO[1]:
        return df.with_columns((pl.col("volume") / 100.0).alias("volume"))
    if _LOTS_RATIO[0] <= ratio <= _LOTS_RATIO[1]:
        return df
    raise VolumeUnitError(f"成交额÷(收盘价×成交量)={ratio:.3f}, 既不像股(≈1)也不像手(≈100)")


def _as_polars(pdf: Any) -> pl.DataFrame:
    return pl.from_pandas(pdf.reset_index(drop=True))


def _tx_stock_frame(pdf: Any, out_symbol: str) -> pl.DataFrame:
    df = _as_polars(pdf)
    if df.is_empty():
        return df
    df = df.select(
        pl.col("date"),
        *[pl.col(c).cast(pl.Float64, strict=False) for c in
          ("open", "high", "low", "close", "volume", "amount")],
    )
    df = _volume_to_lots(df)
    return _finish_daily(df, out_symbol)


def _tx_index_frame(pdf: Any, out_symbol: str) -> pl.DataFrame:
    df = _as_polars(pdf)
    if df.is_empty():
        return df
    # 腾讯指数接口把成交量(手)标成了 "amount", 见模块文档
    df = df.select(
        pl.col("date"),
        *[pl.col(c).cast(pl.Float64, strict=False) for c in ("open", "high", "low", "close")],
        pl.col("amount").cast(pl.Float64, strict=False).alias("volume"),
        pl.lit(None, dtype=pl.Float64).alias("amount"),
    )
    return _finish_daily(df, out_symbol)


def _finish_daily(df: pl.DataFrame, out_symbol: str) -> pl.DataFrame:
    # prev_close 留空: 腾讯没有前收盘价, 用前一日收盘价冒充会在除权日算错涨跌幅。
    df = df.with_columns(
        pl.lit(out_symbol).alias("symbol"),
        pl.lit(None, dtype=pl.Float64).alias("prev_close"),
    )
    out = normalize_daily(df, source=SOURCE_NAME)
    if out.is_empty():
        return out
    # normalize_daily 丢弃 source 列(不改它), 在这里追加, 排在 symbol 之后与 DAILY_COLUMNS 一致
    out = out.with_columns(pl.lit(SOURCE_NAME).alias("source"))
    cols = out.columns
    cols.remove("source")
    cols.insert(cols.index("symbol") + 1, "source")
    return out.select(cols)


def _to_raw_polars(pdf: Any) -> pl.DataFrame:
    """数据集原样透传: 保留原始中文列名, 不归一化 schema。"""
    pdf = pdf.reset_index(drop=True)
    try:
        return pl.from_pandas(pdf)
    except Exception as e:
        # 极少数混合类型列转不了: 退到全字符串, 带 warning(不静默), 内容不丢
        logger.warning("akshare 数据集转 polars 失败(%r), 改按字符串透传", e)
        return pl.from_pandas(pdf.astype(str))


class AkshareProvider:
    name = SOURCE_NAME
    capabilities = ProviderCapabilities(daily=True)

    def __init__(self, source: CallSource | None = None) -> None:
        self._source = source or _shared_source()
        # 与 BiyingProvider 一致: 上一次 get_daily 中失败(非"没数据")的标的
        self.last_failed_symbols: list[str] = []

    # -- 日线 --------------------------------------------------------------------
    def get_daily(
        self,
        symbols: list[str],
        start_time: datetime | None,
        end_time: datetime | None,
        asset_type: AssetType = "stock",
    ) -> pl.DataFrame:
        '腾讯源日线, 不复权, volume 统一为手, 带 ``source="akshare"`` 列, prev_close 为空'
        if asset_type not in ("stock", "index"):
            raise ValueError(f"akshare 日线仅支持 stock/index, 收到 {asset_type!r}")
        self.last_failed_symbols = []
        if not symbols:
            return pl.DataFrame()
        ak = _import_akshare()
        st, et = _ymd(start_time), _ymd(end_time)
        frames: list[pl.DataFrame] = []
        failed: list[str] = []
        for sym in symbols:
            try:
                df = self._daily_one(ak, sym, st, et, asset_type)
            except (SourceError, VolumeUnitError, ValueError) as e:
                logger.warning("akshare 日线失败 %s: %s", sym, e)
                failed.append(sym)
                continue
            if not df.is_empty():
                frames.append(df)
        self.last_failed_symbols = failed
        return pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame()

    def _daily_one(self, ak: Any, sym: str, st: str | None, et: str | None,
                   asset_type: AssetType) -> pl.DataFrame:
        kw: dict[str, Any] = {}
        if st:
            kw["start_date"] = st
        if et:
            kw["end_date"] = et
        if asset_type == "index":
            tx_sym, out_sym = _tx_index_symbol(sym)
            pdf = self._source.call(ak.stock_zh_index_daily_tx, symbol=tx_sym, **kw)
            return _tx_index_frame(pdf, out_sym)
        tx_sym, out_sym = _tx_stock_symbol(sym)
        pdf = self._source.call(ak.stock_zh_a_hist_tx, symbol=tx_sym, adjust="",
                                timeout=_HIST_TIMEOUT_S, **kw)
        return _tx_stock_frame(pdf, out_sym)

    # -- 研究数据集(原样透传: 保留中文列名 + source 列, 没有归一化 schema) -------------
    def _dataset(self, fn_name: str, **kw: Any) -> pl.DataFrame:
        ak = _import_akshare()
        pdf = self._source.call(getattr(ak, fn_name), **kw)
        return _to_raw_polars(pdf).with_columns(pl.lit(SOURCE_NAME).alias("source"))

    def get_lhb_detail(self, start: date | datetime | str, end: date | datetime | str) -> pl.DataFrame:
        """东财龙虎榜详情 ``stock_lhb_detail_em``。"""
        return self._dataset("stock_lhb_detail_em", start_date=_require_ymd(start, "start"),
                             end_date=_require_ymd(end, "end"))

    def get_lhb_institution_stats(self, start: date | datetime | str,
                                  end: date | datetime | str) -> pl.DataFrame:
        """东财机构买卖每日统计 ``stock_lhb_jgmmtj_em``。"""
        return self._dataset("stock_lhb_jgmmtj_em", start_date=_require_ymd(start, "start"),
                             end_date=_require_ymd(end, "end"))

    def get_ths_board_names(self, kind: BoardKind) -> pl.DataFrame:
        """同花顺行业/概念板块名单。覆盖不足: 对本地 1222 个指数宇宙只覆盖约 37%。"""
        return self._dataset(_board_funcs(kind)[0])

    def get_ths_board_daily(self, kind: BoardKind, name: str, start: date | datetime | str,
                            end: date | datetime | str) -> pl.DataFrame:
        """同花顺板块日线(以板块名称取, 非代码)。成交量与本地口径差 100 倍。"""
        return self._dataset(_board_funcs(kind)[1], symbol=name,
                             start_date=_require_ymd(start, "start"),
                             end_date=_require_ymd(end, "end"))

    def get_zt_pool(self, on: date | datetime | str) -> pl.DataFrame:
        """东财涨停池 ``stock_zt_pool_em``。只保留近约 30 个交易日。"""
        return self._dataset("stock_zt_pool_em", date=_require_ymd(on, "date"))

    def get_dtgc_pool(self, on: date | datetime | str) -> pl.DataFrame:
        """东财跌停池 ``stock_zt_pool_dtgc_em``。只保留近约 30 个交易日。"""
        return self._dataset("stock_zt_pool_dtgc_em", date=_require_ymd(on, "date"))

    # -- 不支持的能力: 明确抛错, 不返回空表装作没数据 -----------------------------------
    def _unsupported(self, what: str):
        raise NotImplementedError(f"akshare provider 不支持{what}(capabilities 未声明)")

    def get_instruments(self, asset_type: AssetType) -> pl.DataFrame:
        self._unsupported("标的列表")

    def get_adj_factors(self, symbols, start_time, end_time, asset_type) -> pl.DataFrame:
        self._unsupported("复权因子")

    def get_minute(self, symbols, start_time, end_time, asset_type, freq: str = "1m") -> pl.DataFrame:
        self._unsupported("分钟K(免费源实测不可用)")

    def get_realtime(self, universes=None, symbols=None) -> pl.DataFrame:
        self._unsupported("实时行情(免费源实测不可用)")

    def get_realtime_quotes(self, symbols, asset_type: str = "stock") -> list[dict]:
        self._unsupported("实时行情(免费源实测不可用)")

    # -- 状态 --------------------------------------------------------------------
    def status(self) -> dict:
        """如实外显: 是否已安装/版本/熔断/近 1 分钟用量。不 import akshare(它很重), available 由实况推出。"""
        installed, version = _probe_install()
        stats = self._source.stats()
        return {
            "provider": SOURCE_NAME,
            "installed": installed,
            "version": version,
            "available": installed and stats["breaker_state"] == "closed",
            "breaker_state": stats["breaker_state"],
            "rpm_limit": stats["rpm_limit"],
            "rpm_used_1min": stats["rpm_used_1min"],
            "stats": stats,
        }


def _board_funcs(kind: str) -> tuple[str, str]:
    try:
        return _BOARD_FUNCS[kind]
    except KeyError:
        raise ValueError(f"板块类型应为 industry 或 concept, 收到 {kind!r}") from None


def _probe_install() -> tuple[bool, str | None]:
    """不 import akshare 判断是否已安装。已被导入(含测试注入)的以模块为准。"""
    if SOURCE_NAME in sys.modules:
        mod = sys.modules[SOURCE_NAME]
        if mod is None:     # sys.modules['akshare']=None 是"禁止导入"的标准写法
            return False, None
        return True, getattr(mod, "__version__", None)
    try:
        installed = importlib_util.find_spec(SOURCE_NAME) is not None
    except (ImportError, ValueError):
        installed = False
    if not installed:
        return False, None
    try:
        return True, importlib_metadata.version(SOURCE_NAME)
    except importlib_metadata.PackageNotFoundError:
        return True, None
