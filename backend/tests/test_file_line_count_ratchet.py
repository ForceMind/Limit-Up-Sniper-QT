import pathlib

APP = pathlib.Path(__file__).resolve().parents[1] / "app"

MAX_LINES = 800


_BASELINE: dict[str, int] = {
    "datacore/repository.py": 1792,
    "indicators/pipeline.py": 1661,
    "services/bar_nn_server.py": 1643,
    "backtest/engine.py": 1550,
    "services/control_store.py": 1500,
    "jobs/daily_pipeline.py": 1461,
    "services/quote_service.py": 1240,
    "services/quant_models.py": 1229,
    "services/ai_provider.py": 1226,
    "services/model_runtime_view.py": 1155,
    "services/intraday_signal.py": 1094,
    "api/ext_data.py": 950,
    "api/qtadmin.py": 946,
    "api/settings.py": 920,
    "services/paper_account.py": 897,
    "services/kline_sync.py": 912,
    "api/models.py": 838,


    "api/data.py": 824,
    "api/kline.py": 832,
    "services/model_runner.py": 843,
    "services/bar_nn_live.py": 762,
}


def _allowed_lines(rel_path: str) -> int:
    return _BASELINE.get(rel_path, MAX_LINES)


def _is_violation(rel_path: str, line_count: int) -> bool:
    return line_count > _allowed_lines(rel_path)


def _violations() -> list[str]:
    out = []
    for p in APP.rglob("*.py"):
        rel = p.relative_to(APP).as_posix()
        n = sum(1 for _ in p.open(encoding="utf-8"))
        if _is_violation(rel, n):
            out.append(f"{rel}: {n} 行(上限 {_allowed_lines(rel)})")
    return out


def test_no_file_exceeds_its_line_cap():
    vio = _violations()
    assert not vio, (
        "以下文件超出了各自的行数上限(不在基线里的文件硬顶 800 行, "
        "在基线里的文件不许比 2026-09-07 冻结时更长): " + "; ".join(vio))


def test_mutation_new_oversized_file_would_be_caught():
    """变异验证: 在基线之外植入一个 801 行的新文件, 棘轮必须抓到。"""
    bad = APP / "services" / "_line_ratchet_mutation_probe.py"
    bad.write_text("\n".join(f"# line {i}" for i in range(MAX_LINES + 1)) + "\n",
                    encoding="utf-8")
    try:
        vio = _violations()
    finally:
        bad.unlink()
    assert any("_line_ratchet_mutation_probe" in v for v in vio), \
        "棘轮没抓到植入的超长新文件 —— 检测器是假的"


def test_mutation_baseline_file_regrowing_would_be_caught():
    """变异验证: 基线里的文件如果比冻结时还长一行, 判定函数必须判违规;
    没超过冻结行数(哪怕远超800的硬顶)必须判合规——这正是"冻结现状、只挡
    继续变长"这条规则本身, 不是靠扫描真实文件间接证明。"""
    rel, frozen = next(iter(_BASELINE.items()))
    assert _is_violation(rel, frozen + 1), "基线文件超过冻结行数一行都必须判违规"
    assert not _is_violation(rel, frozen), "基线文件维持冻结行数不应判违规"
