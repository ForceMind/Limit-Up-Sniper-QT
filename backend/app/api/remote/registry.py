from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TaskSpec:
    '一个远程任务的声明'

    name: str
    module: str
    writes: bool = False
    heavy: bool = False
    desc: str = ""


def _t(name: str, module: str, *, writes: bool = False, heavy: bool = False,
       desc: str = "") -> TaskSpec:
    return TaskSpec(name=name, module=module, writes=writes, heavy=heavy, desc=desc)


# 分组即增量 B 的搬迁批次。writes 的判定依据是该分支是否落盘/改配置/改模型状态。
_SPECS: list[TaskSpec] = [
    # --- models: 模型库增删改查与导入导出 -----------------------------------
    _t("import_legacy", "models", writes=True, desc="导入内置旧模型"),
    _t("list_models", "models", desc="列出模型"),
    _t("export_model", "models", desc="导出单个模型"),
    _t("export_all_models", "models", desc="导出全部模型"),
    _t("import_native", "models", writes=True, desc="导入原生模型包"),
    _t("set_listed", "models", writes=True, desc="上架/下架"),
    _t("restart_trial", "models", writes=True, desc="重新拉回全新一轮试运行(重置观察起点)"),
    _t("duplicate_model", "models", writes=True, desc="按开始交易日复制模型(共用权重, 不带账户)"),
    _t("set_model_params", "models", writes=True, desc="改交易参数"),
    _t("set_display_text", "models", writes=True, desc="改展示文字(不动交易参数)"),
    _t("set_backtest_curve", "models", writes=True, desc="写回测净值曲线"),
    _t("archive_models", "models", writes=True, desc="归档模型"),
    _t("purge_archived_models", "models", writes=True, desc="永久删除归档模型"),
    _t("migrate_network_id", "models", writes=True, desc="迁移网络 id"),
    _t("backfill_curve_metrics", "models", writes=True, desc="回填曲线指标"),
    _t("recompute_intraday_sharpe", "models", writes=True, desc="重算盘中夏普"),
    _t("dsr_backfill", "models", writes=True, desc="回填 DSR"),

    # --- run: 模型运行与回测 -------------------------------------------------
    _t("run_daily", "run", writes=True, heavy=True, desc="盘后收盘例行"),
    _t("evolve", "run", writes=True, heavy=True, desc="进化训练"),
    _t("backtest", "run", heavy=True, desc="回测某模型"),
    _t("backtest_zero", "run", heavy=True, desc="零参回测"),
    _t("submit_target_portfolio", "run", writes=True, desc="提交目标持仓"),
    _t("model_runtime", "run", desc="只读: 模型运行数据"),

    # --- data: 行情/数据同步与重算(全部写盘且重)-----------------------------
    _t("sync_pipeline", "data", writes=True, heavy=True, desc="全量盘后管道"),
    _t("sync_all", "data", writes=True, heavy=True, desc="全量同步"),
    _t("sync_kline", "data", writes=True, heavy=True, desc="日K同步"),
    _t("sync_index", "data", writes=True, heavy=True, desc="指数同步"),
    _t("sync_floats", "data", writes=True, heavy=True, desc="流通股本同步"),
    _t("refetch_daily_full", "data", writes=True, heavy=True, desc="日K全量重拉"),
    _t("rebuild_enriched", "data", writes=True, heavy=True, desc="重算 enriched"),
    _t("fetch_today_min5", "data", writes=True, heavy=True, desc="拉当日5分钟K"),
    _t("get_today_min5", "data", desc="只读: 当日5分钟K状态"),
    _t("data_status", "data", desc="只读: 数据画像"),
    _t("storage_probe", "data", desc="只读: 存储体量探针"),
    _t("pull_data_vault", "data", writes=True, desc="拉 本地数据目录"),
    _t("merge_vault", "data", writes=True, desc="合并 vault 产物"),
    _t("migrate_artifacts_cas", "data", writes=True, desc="产物库 CAS 迁移"),
    _t("artifact_gc", "data", desc="只列不删: 扫无人引用的产物"),

    # --- nn: 神经网络打分/神经元查询(全部只读)------------------------------
    _t("nn_daily_scores_dates", "nn", desc="只读: 已落盘打分日期"),
    _t("nn_daily_scores", "nn", desc="只读: 某日全市场打分"),
    _t("nn_live_scores_times", "nn", desc="只读: 实时打分时点"),
    _t("nn_live_scores", "nn", desc="只读: 实时打分明细"),
    _t("nn_live_scores_timeline", "nn", desc="只读: 实时打分时间轴"),
    _t("nn_live_neurons_times", "nn", desc="只读: 神经元快照时点"),
    _t("nn_live_neurons", "nn", desc="只读: 神经元快照"),
    _t("nn_live_neurons_timeline", "nn", desc="只读: 神经元时间轴"),
    _t("nn_networks", "nn", desc="只读: 网络结构"),
    _t("list_scoring_networks", "nn", desc="只读: 全市场打分登记表(含未启用)"),
    _t("set_scoring_network_enabled", "nn", writes=True, desc="开关网络是否参与全市场打分"),
    _t("set_scoring_network_label", "nn", writes=True, desc="改网络展示名称/说明"),
    _t("backfill_barnn_history", "nn", writes=True, heavy=True, desc="回填 barnn 历史"),
    _t("barnn_archive_repair", "nn", writes=True, desc="5分钟K归档体检; confirm=true 才隔离残缺文件(改名不删除)"),
    _t("get_barnn_state", "nn", desc="只读: barnn 状态"),
    _t("set_barnn_state", "nn", writes=True, desc="改 barnn 状态"),


    _t("ai_effort_probe", "diag", heavy=True, desc="只读: 思考强度探针"),
    _t("ai_diagnose_replay", "diag", heavy=True, desc="只读: 复现 AI 诊断"),
    _t("ai_truncation_stats", "diag", desc="只读: 截断率统计"),
    _t("ai_budget", "diag", desc="只读: AI日额度用量与上限"),
    _t("ops_audit", "diag", desc="只读: 平台操作审计账本"),
    _t("ai_pricing", "diag", writes=True, desc="查/改模型计价表"),
    _t("ai_model", "diag", writes=True, desc="查/改当前AI模型名"),
    _t("smoke_test", "diag", desc="部署冒烟测试"),
    _t("probe", "diag", desc="只读: 上游接口探针"),
    _t("pipeline_diag", "diag", desc="只读: 盘后数据管道体检(调度/最近job/日线与enriched逐日行数)"),
    _t("data_health", "diag", desc="只读: 数据健康中心体检(日K/enriched/管道/上游/归档/实时快照的日期·覆盖·状态·原因)"),
    _t("barnn_archive_audit", "diag", desc="只读: 某日5分钟K归档与当日日K的标的差集(覆盖率审计)"),
    _t("machine_info", "diag", desc="只读: QT 可见系统、CPU、内存、容器限额、磁盘、网络及推理依赖"),
    _t("proc_diag", "diag", desc="只读: 进程启动时间/内存/容器内存上限与 oom_kill 计数(查应用重启原因)"),
    _t("mem_profile", "diag", desc="只读: 常驻内存大头剖析(smaps/已加载库/polars·numpy·torch 大对象/DuckDB 各连接按 tag)"),
    _t("overview_diag", "diag", desc="只读: 看板日线因子数据源体检(最近几个 enriched 目录)"),
    _t("logs", "diag", desc="只读: 日志尾部"),
    _t("market_regime_history", "diag", desc="只读: 逐日市场环境回算"),


    _t("news_sync", "news", writes=True, heavy=True, desc="拉取最新快讯+AI分析"),
    _t("news_analyze_pending", "news", writes=True, heavy=True, desc="补分析待处理新闻(小批量)"),

    # --- ops: 运维杂项 --------------------------------------------------------
    _t("account_trades", "ops", desc="只读: 账户成交"),
    _t("outbox_records", "ops", desc="只读: 模型委托日志原始记录"),
    _t("analyze_backlog", "ops", writes=True, heavy=True, desc="新闻AI补跑"),
    _t("delete_front_user", "ops", writes=True, desc="删除前端用户"),
    _t("realtime_set", "ops", writes=True, desc="改实时行情开关"),
    _t("control_backfill", "ops", writes=True, desc="控制面影子库回填"),
    _t("control_read_switch", "ops", writes=True, desc="控制面切读开关"),
    _t("control_consistency", "ops", desc="只读: 控制面一致性报告"),
    _t("limit_fill_audit", "ops", desc="只读: 扫出成交价已达涨停线的买入"),


    _t("restore_suspended_sells", "ops", writes=True, desc="按本地计划冲正停牌误卖"),
]

REGISTRY: dict[str, TaskSpec] = {s.name: s for s in _SPECS}


def known() -> list[str]:
    return sorted(REGISTRY)


def spec(task: str) -> TaskSpec | None:
    return REGISTRY.get(task)


def is_known(task: str) -> bool:
    return task in REGISTRY


def heavy_tasks() -> list[str]:
    """需要独占执行的任务(同类同时只跑一个)。`_HEAVY_DIAG_LOCKS` 由它派生。"""
    return sorted(n for n, s in REGISTRY.items() if s.heavy)


def writing_tasks() -> list[str]:
    '会写盘/改状态的任务'
    return sorted(n for n, s in REGISTRY.items() if s.writes)


def by_module() -> dict[str, list[str]]:
    """按增量 B 的搬迁批次分组。"""
    out: dict[str, list[str]] = {}
    for n, s in sorted(REGISTRY.items()):
        out.setdefault(s.module, []).append(n)
    return out
