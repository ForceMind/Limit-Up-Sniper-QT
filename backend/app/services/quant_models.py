'量化模型库与回测评估接口'
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from app.services.atomic_io import atomic_write_text as _atomic_write_text
from app.services.model_start_date import (
    assert_start_date_change_allowed,
    assert_start_date_sane,
    is_pending_start,
)
from app.services.overfit_stats import deflated_sharpe_from_returns

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _finite_float(v: Any, what: str) -> float:
    '转 float 并确认是有限数'
    f = float(v)      # 非数值(如 "abc")在这里抛 ValueError
    if not math.isfinite(f):
        raise ValueError(f"{what} 必须是有限数, 收到 {v!r}")
    return f


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass
class Genome:
    """模型基因:回测/交易时如何选股与持仓。"""
    strategy_id: str
    params: dict[str, Any] = field(default_factory=dict)      # 策略参数(如换手上限/最少连板)
    holding_days: int = 5
    max_positions: int = 5
    max_exposure_pct: float = 0.8
    position_sizing: str = "equal"
    stop_loss: float | None = None                            # 负数, 如 -0.08


# engine 是模型运行路由，旧 strategy_id 继续用于兼容历史导入格式。
INTRADAY_ENGINE = "intraday_engine"
INTRADAY_STRATEGY_IDS = frozenset({"intraday_news"})


def is_intraday_model(m) -> bool:

    params = getattr(m.genome, "params", None) or {}
    return (params.get("engine") == INTRADAY_ENGINE
            or getattr(m.genome, "strategy_id", "") in INTRADAY_STRATEGY_IDS)


EXTERNAL_REBALANCE_ENGINE = "external_rebalance"
EXTERNAL_REBALANCE_STRATEGY_IDS = frozenset({"bar_nn_portfolio"})


def is_external_rebalance_model(m) -> bool:
    """模型是否走**外部调仓**(本地打分 → submit_target_portfolio 下发目标组合)。"""
    genome = getattr(m, "genome", None)
    params = getattr(genome, "params", None) or {}
    return (params.get("engine") == EXTERNAL_REBALANCE_ENGINE
            or getattr(genome, "strategy_id", "") in EXTERNAL_REBALANCE_STRATEGY_IDS)


def runs_daily_strategy(m) -> bool:
    '模型是否该走日线 strategy_engine.run(选股/推荐信号/日线回测)'
    return not is_intraday_model(m) and not is_external_rebalance_model(m)


# 自动模拟交易支持的日线仓位分配方式。
LIVE_SUPPORTED_SIZING = frozenset({"equal"})

# 日线回测和自动模拟交易采用不同的成交时点与退出规则。统一执行规则并验证
# 两条路径所得结果之前，保留日线模型的上架限制。
DAILY_STRATEGY_LIVE_READY = False


def listable_error(m) -> str:
    '上架前校验模拟交易配置'
    if not runs_daily_strategy(m):
        return ""                      # 盘中/外部调仓模型不走日线执行路径, 以下都不适用
    # 具体错配优先报(诊断价值更高), 兜底再报总闸 —— 两条都拦得住, 只是消息不同
    sizing = str(getattr(m.genome, "position_sizing", "") or "equal")
    if sizing not in LIVE_SUPPORTED_SIZING:
        return (f"日线自动模拟交易仅支持等额建仓，"
                f"当前模型仓位算法为 position_sizing={sizing!r}。")
    if not DAILY_STRATEGY_LIVE_READY:
        return "日线策略模型可用于回测。自动模拟交易需等待回测与运行的成交及退出规则统一。"
    return ""


def in_trading_state(m) -> bool:
    '**纯状态**判定: 两步上架制下 listed 或 running 都算"被设置成了交易态"'
    return bool(getattr(m, "listed", False) or getattr(m, "status", "") == "running")


def is_model_trading(m) -> bool:
    '模型现在是否真的参与自动交易 = 处于交易态 **且** 通过上架闸'
    return in_trading_state(m) and not listable_error(m) and not is_pending_start(m)


def demote_if_not_listable(m) -> str:
    '**导入/恢复**路径专用: 模型带 live 不支持的执行参数就降级为不可交易, 返回原因'
    if not in_trading_state(m):
        return ""            # 标志位本来就不是交易态, 不用动
    err = listable_error(m)
    if not err:
        return ""
    m.listed = False
    m.status = "candidate"
    m.note = (getattr(m, "note", "") or "") + f"; 导入时因上架闸降级为不可交易: {err}"
    return err


@dataclass
class ModelMetrics:
    sharpe: float = 0.0
    total_return: float = 0.0
    annual_return: float = 0.0
    max_drawdown: float = 0.0
    win_rate: float = 0.0
    n_trades: int = 0
    # 反过拟合(诚实标尺)
    dsr: float = 0.0                 # deflated sharpe ratio in [0,1](显著性概率)
    dsr_significant: bool = False


    dsr_evaluated: bool | None = False
    n_trials: int = 1                # 评估该模型时的试验次数(进化=种群×代数)
    pbo: float | None = None         # 只有进化(多候选)才能算; 播种模型为 None
    pbo_overfit: bool | None = None


def _dsr_evaluated_from_json(metrics: dict[str, Any]) -> bool | None:
    '读 `metrics.dsr_evaluated`, 字段缺失时**只做能证明的推断**'
    if "dsr_evaluated" in metrics:
        v = metrics["dsr_evaluated"]
        return None if v is None else bool(v)
    try:
        dsr = float(metrics.get("dsr", 0.0) or 0.0)
    except (TypeError, ValueError):
        dsr = 0.0
    return True if dsr > 0.0 else None


@dataclass
class QuantModel:
    id: str
    name: str
    source: str                      # seed | evolution | manual
    genome: Genome
    metrics: ModelMetrics = field(default_factory=ModelMetrics)
    window: dict[str, str] = field(default_factory=dict)      # {start, end} 回测窗口
    status: str = "candidate"        # candidate | running | active | archived
    # 两步上架制: candidate → running(积累模拟成交记录, 用户端不可见)
    # →(满3交易日有交割自动 / 手动) listed=True 正式上架(用户端可见可跟踪); 下架回 running。
    bound_to_paper: bool = False     # 是否绑定到模拟盘跟踪
    # ---- 产品生命周期(原涨停狙击手设计) ----
    initial_capital: float = 1_000_000.0
    listed: bool = False                    # 是否上架(上架后用户端可见可跟踪)
    listed_at: str = ""


    trial_started_at: str = ""

    start_date: str = ""
    note: str = ""
    # ---- 可视化/谱系(需求⑦) ----
    lineage: dict[str, Any] = field(default_factory=dict)   # 进化: {base_strategy, generations, population, parent_id}
    backtest_curve: list = field(default_factory=list)      # 回测净值曲线(降采样 [{date,equity}])


    artifact_digests: dict[str, str] = field(default_factory=dict)
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        return d

    @staticmethod
    def from_json(d: dict[str, Any]) -> QuantModel:
        g = d.get("genome", {}) or {}
        m = d.get("metrics", {}) or {}
        return QuantModel(
            id=d["id"],
            name=d.get("name", d["id"]),
            source=d.get("source", "manual"),
            genome=Genome(
                strategy_id=g.get("strategy_id", ""),
                params=g.get("params", {}) or {},
                holding_days=int(g.get("holding_days", 5)),
                max_positions=int(g.get("max_positions", 5)),
                max_exposure_pct=float(g.get("max_exposure_pct", 0.8)),
                position_sizing=g.get("position_sizing", "equal"),


                stop_loss=(None if g.get("stop_loss") is None
                           else _finite_float(g["stop_loss"], "genome.stop_loss")),
            ),
            metrics=ModelMetrics(
                sharpe=float(m.get("sharpe", 0.0)),
                total_return=float(m.get("total_return", 0.0)),
                annual_return=float(m.get("annual_return", 0.0)),
                max_drawdown=float(m.get("max_drawdown", 0.0)),
                win_rate=float(m.get("win_rate", 0.0)),
                n_trades=int(m.get("n_trades", 0)),
                dsr=float(m.get("dsr", 0.0)),
                dsr_significant=bool(m.get("dsr_significant", False)),
                # 不能写成 `bool(m.get("dsr_evaluated", False))` —— 那会把存量记录
                # (没这个字段)全标成"没算过", 包括真算过的那 94 条。见该函数说明。
                dsr_evaluated=_dsr_evaluated_from_json(m),
                n_trials=int(m.get("n_trials", 1)),


                pbo=(None if m.get("pbo") is None
                     else _finite_float(m["pbo"], "metrics.pbo")),
                pbo_overfit=(None if m.get("pbo_overfit") is None
                             else bool(m["pbo_overfit"])),
            ),
            window=d.get("window", {}) or {},
            status=d.get("status", "candidate"),
            bound_to_paper=bool(d.get("bound_to_paper", False)),
            initial_capital=float(d.get("initial_capital", 1_000_000.0) or 1_000_000.0),
            listed=bool(d.get("listed", False)),
            listed_at=d.get("listed_at", ""),
            trial_started_at=d.get("trial_started_at", ""),
            start_date=str(d.get("start_date") or ""),
            note=d.get("note", ""),
            lineage=d.get("lineage", {}) or {},
            backtest_curve=d.get("backtest_curve", []) or [],
            # 不在这里校验格式: 与 stop_loss/pbo 同口径, from_json 只做取值与类型,
            # **拦截落在 save()**(全类唯一落盘处)。见 _assert_artifact_digests_sane。
            artifact_digests=dict(d.get("artifact_digests") or {}),
            created_at=d.get("created_at", _now()),
            updated_at=d.get("updated_at", _now()),
        )


MAX_PERIODS_PER_YEAR = 252.0    # 日频上限: 去重后每天至多一点, 一年至多 ~252 个交易日


def sharpe_maxdd_from_curve(curve: list[dict]) -> tuple[float, float]:
    '从净值曲线补算 (年化Sharpe, 最大回撤)'
    daily: dict[str, float] = {}
    for p in curve or []:
        if not isinstance(p, dict):
            continue
        d = str(p.get("date", ""))[:10]
        v = p.get("equity", p.get("value"))
        if d and v not in (None, ""):
            try:
                daily[d] = float(v)
            except (TypeError, ValueError):
                pass
    if len(daily) < 3:
        return 0.0, 0.0
    keys = sorted(daily)
    eq = [daily[k] for k in keys]
    rets = [eq[i] / eq[i - 1] - 1 for i in range(1, len(eq)) if eq[i - 1]]
    if len(rets) < 2:
        return 0.0, 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    sd = math.sqrt(var)
    sharpe = round(mean / sd * math.sqrt(periods_per_year(keys)), 2) if sd > 0 else 0.0
    peak, mdd = eq[0], 0.0
    for v in eq:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1)
    return sharpe, round(mdd, 4)


def periods_per_year(dates: list[str]) -> float:
    '曲线的**实际点频**(每年几个点), 用于年化'
    try:
        span = (date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days
    except (ValueError, IndexError):
        return MAX_PERIODS_PER_YEAR
    if span <= 0:
        return MAX_PERIODS_PER_YEAR
    return min(MAX_PERIODS_PER_YEAR, (len(dates) - 1) * 365.0 / span)


def returns_from_curve(curve: list[dict]) -> tuple[float, float]:
    '从净值曲线补算 (总收益, 年化收益)'
    daily: dict[str, float] = {}
    for p in curve or []:
        if not isinstance(p, dict):
            continue
        d = str(p.get("date", ""))[:10]
        v = p.get("equity", p.get("value"))
        if d and v not in (None, ""):
            try:
                daily[d] = float(v)
            except (TypeError, ValueError):
                pass
    if len(daily) < 3:
        return 0.0, 0.0
    keys = sorted(daily)
    start_v, end_v = daily[keys[0]], daily[keys[-1]]
    if start_v <= 0:
        return 0.0, 0.0
    total = end_v / start_v - 1
    try:
        span_days = (date.fromisoformat(keys[-1]) - date.fromisoformat(keys[0])).days
    except ValueError:
        span_days = 0
    if span_days < 7:
        return round(total, 4), 0.0
    return round(total, 4), round((end_v / start_v) ** (365.0 / span_days) - 1, 4)


# ---------------------------------------------------------------------------
# 存储(JSON 文件)
# ---------------------------------------------------------------------------

# model_id 被直接当文件名用, 所以必须先约束成"纯文件名"字符集: 字母/数字/下划线/连字符。
# 存量全合规(本地 22 个 + 备份 206 个, 均为 `new_model_id()` 产的 `m_`+10位hex, 最长 13)。
# 用 fullmatch 而非 match: `$` 会在结尾换行**之前**匹配, `"m_x\n"` 能骗过 `^...$`。
_MODEL_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _assert_all_finite(payload: Any, path: str = "model") -> None:
    '递归确认**整个落盘载荷**里没有非有限数(inf/-inf/nan)'
    if isinstance(payload, bool):
        return                    # bool 是 int 子类, 但永远有限, 先短路省得误判
    if isinstance(payload, float):
        if not math.isfinite(payload):
            raise ValueError(f"{path} 是非有限数({payload!r}): 模型库不接受 Infinity/NaN")
    elif isinstance(payload, dict):
        for k, v in payload.items():
            _assert_all_finite(v, f"{path}.{k}")
    elif isinstance(payload, (list, tuple)):
        for i, v in enumerate(payload):
            _assert_all_finite(v, f"{path}[{i}]")


def _assert_curve_sane(curve: Any, path: str = "model.backtest_curve") -> None:
    '净值曲线的语义校验: 每点净值有限且 **> 0**, 日期可解析'
    for i, p in enumerate(curve or []):
        if not isinstance(p, dict):
            continue
        where = f"{path}[{i}]"
        v = p.get("equity", p.get("value"))
        try:
            eq = _finite_float(v, f"{where}.equity")
        except (TypeError, ValueError) as e:
            raise ValueError(f"{where} 净值非法: {e}") from e
        if eq <= 0:
            raise ValueError(f"{where} 净值必须 > 0, 收到 {v!r}")
        d = str(p.get("date", ""))[:10]
        try:
            date.fromisoformat(d)
        except ValueError as e:
            raise ValueError(f"{where}.date 无法解析为日期: {p.get('date')!r}") from e


def _assert_artifact_digests_sane(payload: Any) -> None:
    '`artifact_digests` 的格式校验(Phase A)'
    digests = payload.get("artifact_digests")
    if digests is None:
        return
    if not isinstance(digests, dict):
        raise ValueError(f"model.artifact_digests 必须是 dict, 收到 {type(digests).__name__}")
    from app.services.artifact_store import path_for
    for name, sha in digests.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"model.artifact_digests 的键必须是非空字符串: {name!r}")
        try:
            path_for(".", sha)          # 只借它的校验, 不落盘
        except ValueError as e:
            raise ValueError(f"model.artifact_digests[{name!r}] 非法: {e}") from e


class ModelVersionConflict(RuntimeError):
    '并发写冲突: 载入之后、落盘之前, 模型被别人改过(或删掉)了'


# 载入版本挂在模型对象上的属性名。**故意不是 dataclass 字段**: dataclasses.asdict()
# 只序列化声明过的字段, 所以它不会进 to_json / 不会落盘 / 不会出现在 API 响应里,
# 也就不需要在导入、备份、前端各处兼容一个新字段。
_VERSION_ATTR = "_loaded_version"

# doc_store(sqlite 后端)的载入版本, 与 `_VERSION_ATTR` **分开存**而不是复用同一个
# 属性名: 前者是文件内容指纹(字符串), 后者是 doc_store 的 rev(整数), 两种类型/
# 两套比对逻辑混进同一个属性名, 将来跨后端调试会分不清这个值到底是哪套 CAS 的。
_DOC_REV_ATTR = "_loaded_doc_rev"
_DOC_NS = "quant_model"


def _doc_backend() -> str:
    from app.services.doc_store import backend
    return backend()


_SAVE_LOCK = threading.RLock()

# 回测类调用方**唯一**该更新的字段(见 ModelStore.update_metrics)。
_BACKTEST_FIELDS = ("metrics", "window", "note", "backtest_curve")

# 操作审计只关心的字段(见 save()/_save_doc() 两个后端共用同一份定义, 避免
# "两处各写一遍, 加字段时必漏其一"的手工配对)。
_OPS_AUDIT_WATCH_FIELDS = ("listed", "status", "initial_capital", "artifact_digests", "name",
                           "start_date")
# 字段缺失时的比对缺省值: 存量文档没有 start_date, 不给缺省会让每个老模型首存都记一条假跳变。
_OPS_AUDIT_FIELD_DEFAULTS = {"start_date": ""}
_UPDATE_METRICS_RETRIES = 3
# 读重试: 只针对 Windows 上 os.replace 瞬间的 delete-pending(见 ModelStore._load)。
_LOAD_RETRIES = 4
_LOAD_RETRY_SLEEP = 0.01


def _fingerprint(text: str) -> str:
    '落盘内容的版本指纹'
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _read_text_retry(p: Path) -> str:
    """读文件, 对**瞬时 OSError** 退避重试(见 ModelStore._load 的说明)。

    FileNotFoundError 不重试: 文件真没了(被删/还没建), 重试等不来。
    """
    last_err: OSError | None = None
    for attempt in range(_LOAD_RETRIES):
        try:
            return p.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise
        except OSError as e:
            last_err = e
            time.sleep(_LOAD_RETRY_SLEEP * (attempt + 1))
    raise last_err        # type: ignore[misc]


class ModelStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.dir = Path(data_dir) / "models"
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, model_id: str) -> Path:
        'model_id → 模型文件路径'
        if not isinstance(model_id, str) or not _MODEL_ID_RE.fullmatch(model_id):
            raise ValueError(f"非法 model_id(只允许字母/数字/_/-, 1~64 位): {model_id!r}")
        p = self.dir / f"{model_id}.json"
        # 纵深防御: 正则已经够, 但真正决定读写哪个文件的是这个路径, 落盘前再确认它没跑出去。
        if not p.resolve().is_relative_to(self.dir.resolve()):
            raise ValueError(f"model_id 解析后落在模型目录之外: {model_id!r}")
        return p

    def _load(self, p: Path) -> QuantModel:
        '读一个模型文件, 并把**载入版本**记在对象上供 save() 做 CAS 比对'
        text = _read_text_retry(p)
        m = QuantModel.from_json(json.loads(text))
        setattr(m, _VERSION_ATTR, _fingerprint(text))
        return m

    def _load_doc(self, model_id: str, payload: dict, rev: int) -> QuantModel:
        """doc_store 侧的 `_load` 等价物: 从 payload 构造对象并挂上 doc rev,
        供 save() 的 CAS 分支比对。"""
        m = QuantModel.from_json(payload)
        setattr(m, _DOC_REV_ATTR, rev)
        return m

    def list(self, *, status: str | None = None) -> list[QuantModel]:
        out: list[QuantModel] = []
        if _doc_backend() == "sqlite":
            from app.services import doc_store
            for model_id, (payload, rev) in doc_store.sqlite_load_all_with_rev(
                    self.dir.parent, _DOC_NS).items():
                try:
                    m = self._load_doc(model_id, payload, rev)
                except Exception as e:
                    logger.warning("模型文档损坏跳过 %s: %s", model_id, e)
                    continue
                if status and m.status != status:
                    continue
                out.append(m)
        else:
            for p in self.dir.glob("*.json"):
                try:
                    m = self._load(p)
                except FileNotFoundError:
                    continue      # 遍历期间被删(cleanup_models/归档)—— 不是损坏, 不必报警
                except Exception as e:


                    logger.warning("模型文件损坏跳过 %s: %s", p.name, e)
                    continue
                if status and m.status != status:
                    continue
                out.append(m)
        # 活跃优先, 再按 sharpe 降序
        out.sort(key=lambda x: (x.status != "active", -x.metrics.sharpe, x.updated_at), reverse=False)
        return out

    def get(self, model_id: str) -> QuantModel | None:


        try:
            p = self._path(model_id)
        except ValueError as e:
            logger.warning("拒绝按非法 model_id 读取: %s", e)
            return None
        if _doc_backend() == "sqlite":
            from app.services import doc_store
            payload, rev = doc_store.sqlite_load(self.dir.parent, _DOC_NS, model_id)
            if payload is None:
                return None
            try:
                return self._load_doc(model_id, payload, rev)
            except Exception as e:
                logger.warning("模型文档损坏 %s: %s", model_id, e)
                return None
        if not p.exists():
            return None
        try:
            return self._load(p)
        except FileNotFoundError:
            return None      # exists() 之后被并发删掉 —— "查无此模型"是如实答案

    def _disk_version(self, model_id: str) -> str | None:
        '磁盘现值的版本指纹; 文件不存在返回 None(= 载入后被删, 对 CAS 也算冲突)'
        try:
            return _fingerprint(_read_text_retry(self._path(model_id)))
        except FileNotFoundError:
            return None

    def save(self, model: QuantModel) -> QuantModel:
        # 治本收口: 有净值曲线但 sharpe/max_drawdown 都=0(盘中引擎等路径漏算)→ 从曲线补算。
        # 所有来源(进化/盘中/导入/未来引擎)都经 save 入库, 在此兜底 = 以后不再出现
        # "有曲线却指标显示0"的假空。仅当两项都为0且有曲线时补(不覆盖已算出的真值)。
        try:
            curve = getattr(model, "backtest_curve", None)
            # 各自独立补: sharpe=0 补 sharpe, max_drawdown=0 补 max_drawdown(只填0, 不覆盖真值)。
            # 曾有盘中模型算了回撤却没算 sharpe(反之亦然), "两者都为0才补"会漏。
            if curve and (model.metrics.sharpe == 0.0 or model.metrics.max_drawdown == 0.0):
                s, dd = sharpe_maxdd_from_curve(curve)
                if model.metrics.sharpe == 0.0 and s:
                    model.metrics.sharpe = s
                if model.metrics.max_drawdown == 0.0 and dd:
                    model.metrics.max_drawdown = dd


            if curve and (model.metrics.annual_return == 0.0 or model.metrics.total_return == 0.0):
                tot, ann = returns_from_curve(curve)
                if model.metrics.total_return == 0.0 and tot:
                    model.metrics.total_return = tot
                if model.metrics.annual_return == 0.0 and ann:
                    model.metrics.annual_return = ann
        except Exception as e:
            logger.warning("save 补算曲线指标失败 %s: %s", model.id, e)


        payload = model.to_json()
        _assert_all_finite(payload)
        _assert_curve_sane(payload.get("backtest_curve"))
        _assert_artifact_digests_sane(payload)
        assert_start_date_sane(payload.get("start_date"))
        try:
            cap = _finite_float(payload.get("initial_capital"), "model.initial_capital")
        except (TypeError, ValueError) as e:
            raise ValueError(f"model.initial_capital 非法: {e}") from e
        if cap <= 0:
            raise ValueError(f"model.initial_capital 必须 > 0, 收到 {payload.get('initial_capital')!r}")

        p = self._path(model.id)

        if _doc_backend() == "sqlite":
            return self._save_doc(model, payload)

        # —— CAS(比对版本再写) + 原子写。两者都落在 save(), 判据同 _path()/非有限数校验:
        # "新写的调用方什么都不做, 会不会被拦住" —— save() 是全类唯一落盘处, 所以是 yes。
        # 锁把"比对现值 → 落盘"整段串行化: 否则两个线程可能都比对通过再都写, CAS 形同虚设。
        expected = getattr(model, _VERSION_ATTR, None)
        with _SAVE_LOCK:
            if expected is not None:
                # 这个对象是**从库里读出来的**(get/list 记了版本) → 它承诺自己基于某个
                # 磁盘状态。载入之后磁盘变了(别人改了/删了), 整对象覆盖就会把别人的改动
                # 回滚掉 —— 最坏的一次是把人工归档滚回 running, 模型重新参与自动交易下单。
                current = self._disk_version(model.id)
                if current != expected:
                    raise ModelVersionConflict(
                        f"模型 {model.id} 在本次载入之后已被其他操作修改"
                        f"({'已删除' if current is None else '内容已变'}), 拒绝整体覆盖; "
                        "请重新载入后再改(只更新回测指标请走 update_metrics)")


            try:
                _old = json.loads(_read_text_retry(p)) if p.exists() else None
            except Exception:
                _old = None
            assert_start_date_change_allowed(_old, payload)
            # ⚠️ updated_at 在**全部校验 + CAS 都通过之后**才更新 —— 被拒的 save 要零副作用
            # (调用方还拿着这个对象, 不能让它的时间戳凭空往前跳)。
            model.updated_at = _now()
            payload["updated_at"] = model.updated_at
            # 纵深防御: 上面已逐项校验, 但真正决定文件内容的是这一行。万一将来新增字段漏检,
            # 宁可**写失败**也不要写出含 `Infinity`/`NaN` 字面量的非法 JSON —— 那种文件读回来
            # 不报错(json.loads 默认吃), 直到 API 序列化响应时才 500, 排查成本高得多。
            text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)


            _atomic_write_text(p, text)
            try:
                from app.services import ops_audit as _ops
                _watch = _OPS_AUDIT_WATCH_FIELDS
                if _old is None:
                    _ops.record(self.dir.parent, actor="store",
                                action="model_created",
                                detail={"model_id": model.id, "name": model.name,
                                        "status": payload.get("status"),
                                        "listed": payload.get("listed")})
                else:
                    _dft = _OPS_AUDIT_FIELD_DEFAULTS
                    _chg = {k: [_old.get(k, _dft.get(k)), payload.get(k)] for k in _watch
                            if _old.get(k, _dft.get(k)) != payload.get(k)}
                    if _chg:
                        _ops.record(self.dir.parent, actor="store",
                                    action="model_state_change",
                                    detail={"model_id": model.id, "changes": _chg})
            except Exception as _e:
                logger.warning("模型状态跳变审计失败(落盘不受影响): %s", _e)
        # 版本跟着推进, 否则同一个对象连存两次会误报冲突(seed→回测→再存是真实路径)。
        setattr(model, _VERSION_ATTR, _fingerprint(text))
        return model

    def _save_doc(self, model: QuantModel, payload: dict) -> QuantModel:
        '`save()` 的 doc_store(sqlite)分支'
        from app.services import doc_store

        expected_rev = getattr(model, _DOC_REV_ATTR, None)
        data_dir = self.dir.parent
        with _SAVE_LOCK:
            if expected_rev is not None:
                rev = expected_rev
            else:
                _cur, rev = doc_store.sqlite_load(data_dir, _DOC_NS, model.id)
            try:
                _old, _old_rev = doc_store.sqlite_load(data_dir, _DOC_NS, model.id)
            except Exception:
                _old = None
            assert_start_date_change_allowed(_old, payload)
            model.updated_at = _now()
            payload["updated_at"] = model.updated_at
            try:
                new_rev = doc_store.sqlite_save(data_dir, _DOC_NS, model.id, payload, rev)
            except doc_store.DocConflict as e:
                raise ModelVersionConflict(
                    f"模型 {model.id} 在本次载入之后已被其他操作修改(内容已变或已删除), "
                    "拒绝整体覆盖; 请重新载入后再改(只更新回测指标请走 update_metrics)"
                ) from e
            try:
                from app.services import ops_audit as _ops
                _watch = _OPS_AUDIT_WATCH_FIELDS
                if _old is None:
                    _ops.record(data_dir, actor="store", action="model_created",
                               detail={"model_id": model.id, "name": model.name,
                                       "status": payload.get("status"),
                                       "listed": payload.get("listed")})
                else:
                    _dft = _OPS_AUDIT_FIELD_DEFAULTS
                    _chg = {k: [_old.get(k, _dft.get(k)), payload.get(k)] for k in _watch
                            if _old.get(k, _dft.get(k)) != payload.get(k)}
                    if _chg:
                        _ops.record(data_dir, actor="store", action="model_state_change",
                                   detail={"model_id": model.id, "changes": _chg})
            except Exception as _e:
                logger.warning("模型状态跳变审计失败(落盘不受影响): %s", _e)
        setattr(model, _DOC_REV_ATTR, new_rev)
        return model

    def update_metrics(self, model_id: str, evaluated: QuantModel) -> QuantModel | None:
        '**窄接口**: 只把一次回测算出来的东西合并回库里的当前模型'
        last_err: ModelVersionConflict | None = None
        for _ in range(_UPDATE_METRICS_RETRIES):
            fresh = self.get(model_id)
            if fresh is None:
                return None
            for f in _BACKTEST_FIELDS:
                setattr(fresh, f, getattr(evaluated, f))
            try:
                return self.save(fresh)
            except ModelVersionConflict as e:
                last_err = e
        raise last_err        # 连续被抢: 如实报错, 不静默丢弃回测结果

    def delete(self, model_id: str) -> bool:
        # 同 get(): 非法 id 没有对应模型, 返回 False(没删掉任何东西)才是实话; 顺带堵死穿越删。
        try:
            p = self._path(model_id)
        except ValueError as e:
            logger.warning("拒绝按非法 model_id 删除: %s", e)
            return False
        if _doc_backend() == "sqlite":
            from app.services import doc_store
            # doc_store.sqlite_delete 走的是它自己的连接层锁(见该函数文档),
            # 不需要也不额外拿 _SAVE_LOCK——json 分支需要那把锁是因为要与
            # save() 的"比对→写"窗口互斥, sqlite 分支的互斥点已经在 SQL 事务层。
            return doc_store.sqlite_delete(self.dir.parent, _DOC_NS, model_id)


        with _SAVE_LOCK:
            if p.exists():
                p.unlink(missing_ok=True)
                return True
            return False


def new_model_id() -> str:
    return "m_" + uuid.uuid4().hex[:10]


# ---------------------------------------------------------------------------
# 评估:用真实回测引擎给模型打分 + DSR
# ---------------------------------------------------------------------------

def dsr_backfill_targets(models: list, strategy_engine, limit: int = 10) -> tuple[list, int]:
    '筛出这一批该重新评估DSR的模型(remote task dsr_backfill 用)'
    unknown = [m for m in models if m.metrics.dsr_evaluated is None]
    targets = [m for m in unknown if strategy_engine.has(m.genome.strategy_id)]
    skipped = len(unknown) - len(targets)
    return targets[:limit], skipped


def evaluation_failed(model: QuantModel) -> bool:

    return model.metrics.dsr_evaluated is False


def evaluate_model(
    model: QuantModel,
    *,
    backtest_service: Any,        # StrategyBacktestService
    start: date,
    end: date,
    n_trials: int = 1,
) -> QuantModel:
    """跑真实回测, 把指标(含 DSR)写回模型。

    n_trials: 评估该模型时的"试验次数"。播种=1;进化引擎应传 种群×代数,
    使 DSR 按实际搜索规模对 Sharpe 做诚实打折。
    """
    from app.backtest.strategy import StrategyBacktestConfig

    g = model.genome


    overrides: dict[str, Any] = {"max_hold_days": g.holding_days}
    if g.stop_loss is not None:
        overrides["stop_loss"] = g.stop_loss

    cfg = StrategyBacktestConfig(
        strategy_id=g.strategy_id,
        symbols=None,
        start=start,
        end=end,
        params=g.params or {},
        overrides=overrides or None,
        max_positions=g.max_positions,
        max_exposure_pct=g.max_exposure_pct,
        position_sizing=g.position_sizing,
        holding_days=g.holding_days,
        initial_capital=model.initial_capital,   # 只在模型自己的资金规模内回测
    )
    t0 = time.time()
    result = backtest_service.run(cfg)
    stats = getattr(result, "stats", {}) or {}

    if getattr(result, "error", None):
        model.note = f"回测失败: {result.error}"
        # 回测失败 = 没有收益序列, DSR 根本没机会算 → **显式**置 False(不靠 dataclass
        # 默认值蒙混: 这条路径的语义必须一眼看得出来是"没算过", 而不是"算出来是 0")。
        model.metrics = ModelMetrics(n_trials=n_trials, dsr_evaluated=False)
        model.window = {"start": start.isoformat(), "end": end.isoformat()}
        return model

    # 从净值曲线推逐日收益 → DSR
    returns = _returns_from_equity(getattr(result, "equity_curve", []) or [])
    dsr_res = deflated_sharpe_from_returns(
        returns,
        n_trials=max(1, int(n_trials)),
        variance_of_trial_sharpes=_trial_sharpe_variance(returns),
    )

    model.metrics = ModelMetrics(
        sharpe=float(stats.get("sharpe", 0.0)),
        total_return=float(stats.get("total_return", 0.0)),
        annual_return=float(stats.get("annual_return", 0.0)),
        max_drawdown=float(stats.get("max_drawdown", 0.0)),
        win_rate=float(stats.get("win_rate", 0.0)),
        n_trades=int(stats.get("n_trades", stats.get("num_trades", 0)) or 0),
        # ⚠️ round 到 4 位会把很小的 DSR 压成 0.0 —— 那是**算过的
        # 0**, 不是"没算过"。所以 dsr_evaluated 显式 True: 三态的分野靠这一位, 不靠值。
        dsr=round(float(dsr_res.deflated_sharpe), 4),
        dsr_significant=bool(dsr_res.significant),
        dsr_evaluated=True,
        n_trials=int(n_trials),
    )
    model.window = {"start": start.isoformat(), "end": end.isoformat()}
    model.note = f"回测耗时 {round((time.time()-t0)*1000)}ms · {model.metrics.n_trades} 笔"
    # 存回测净值曲线(降采样到 ~80 点, 供前端画曲线)
    raw = getattr(result, "equity_curve", []) or []
    if raw:
        step = max(1, len(raw) // 80)
        curve = []
        for pt in raw[::step]:
            if isinstance(pt, dict):
                curve.append({"date": str(pt.get("date", ""))[:10],
                              "equity": round(float(pt.get("equity", pt.get("value", 0)) or 0), 2)})
        model.backtest_curve = curve
    return model


def _returns_from_equity(equity_curve: list[dict]) -> list[float]:
    vals: list[float] = []
    for pt in equity_curve:
        v = pt.get("value")
        if v is None:
            continue
        try:
            vals.append(float(v))
        except (TypeError, ValueError):
            continue
    rets: list[float] = []
    for i in range(1, len(vals)):
        prev = vals[i - 1]
        if prev > 0:
            rets.append(vals[i] / prev - 1.0)
    return rets


def _trial_sharpe_variance(returns: list[float]) -> float:
    '无进化上下文时对试验 Sharpe 方差的保守估计'
    t = len(returns)
    return 1.0 / t if t > 1 else 1.0


# ---------------------------------------------------------------------------
# 播种:从现有策略生成初始模型(垂直切片,进化引擎就绪前先有东西可看)
# ---------------------------------------------------------------------------

def seed_models(store: ModelStore, strategy_engine: Any) -> list[QuantModel]:
    """从已注册的公开示例策略创建候选模型，由调用方触发回测。

    已存在相同 strategy_id 的种子时跳过。
    """
    existing_seed = {
        m.genome.strategy_id for m in store.list() if m.source == "seed"
    }
    created: list[QuantModel] = []
    for strategy in strategy_engine.list_strategies():
        sid = strategy["id"]
        if strategy.get("public_example") is not True or sid in existing_seed:
            continue
        model = QuantModel(
            id=new_model_id(),
            name=strategy["name"],
            source="seed",
            initial_capital=30_000.0,
            genome=Genome(strategy_id=sid),
            note="公开示例策略，待回测评估。",
        )
        store.save(model)
        created.append(model)
    return created
