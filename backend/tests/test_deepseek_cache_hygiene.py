import ast
import inspect
import pathlib
import re

APP = pathlib.Path(__file__).resolve().parents[1] / "app"


_SYSTEM_PROMPTS = [
    ("services/news_ai.py", "_SYS"),
    ("services/stock_analyzer.py", "_SYSTEM_PROMPT"),
    ("services/market_recap.py", "_SYSTEM_PROMPT"),
    ("services/financial_analyzer.py", "_SYSTEM_PROMPT"),
]


def _module_level_value_node(path: pathlib.Path, name: str):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    return node.value
    return None


def test_system_prompts_are_static_constants():
    """system 提示词只能由字面量拼成 —— 一旦含运行时插值, 前缀缓存永久失效。"""
    offenders = []
    for rel, name in _SYSTEM_PROMPTS:
        node = _module_level_value_node(APP / rel, name)
        assert node is not None, f"{rel} 里找不到 {name}"
        for sub in ast.walk(node):

            if isinstance(sub, ast.JoinedStr):
                offenders.append(f"{rel}:{name} 用了 f-string")
            elif isinstance(sub, ast.Call):
                offenders.append(f"{rel}:{name} 里有函数调用")
            elif isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.Mod):
                offenders.append(f"{rel}:{name} 用了 % 格式化")
    assert not offenders, (
        "system 提示词必须是静态常量(DeepSeek 前缀缓存): " + "; ".join(offenders))


def test_system_prompts_have_no_dates_or_counts():
    """再兜一层字面量层面的坑: 常量里写死了今天的日期同样会随每次改动破缓存。"""
    bad = []
    for rel, name in _SYSTEM_PROMPTS:
        node = _module_level_value_node(APP / rel, name)
        text = "".join(s.value for s in ast.walk(node)
                       if isinstance(s, ast.Constant) and isinstance(s.value, str))
        if re.search(r"20\d{2}-\d{2}-\d{2}", text):
            bad.append(f"{rel}:{name} 含具体日期")
    assert not bad, "; ".join(bad)


def test_system_prompts_long_enough_to_cache():
    """DeepSeek 缓存最小粒度是 64 token —— 太短的前缀根本不会被缓存。

    中文按最保守的 1 字≈1 token 估, 要求 ≥200 字符, 留足余量。
    """
    for rel, name in _SYSTEM_PROMPTS:
        node = _module_level_value_node(APP / rel, name)
        text = "".join(s.value for s in ast.walk(node)
                       if isinstance(s, ast.Constant) and isinstance(s.value, str))
        assert len(text) >= 200, f"{rel}:{name} 只有 {len(text)} 字符, 短到不值得缓存"


def test_system_message_comes_first():
    """稳定内容必须在最前: messages[0] 是 system, 否则前缀从第一条就开始变。"""
    import app.services.news_ai as na

    src = inspect.getsource(na._analyze_chunk)
    i_sys, i_user = src.index('"system"'), src.index('"user"')
    assert i_sys < i_user, "system 消息必须排在 user 之前"


def test_batch_warms_cache_before_fanout():
    """冷缓存下先发一块预热再并发 —— 否则 N 块同时发 = N 次未命中。"""


    import ast

    import app.services.news_ai as na
    src = inspect.getsource(na.analyze_news_batch)
    tree = ast.parse(src.strip())
    fn = tree.body[0]
    head_await = [n for n in ast.walk(fn)
                  if isinstance(n, ast.Assign)
                  and getattr(n.targets[0], "id", "") == "head"
                  and isinstance(n.value, ast.Await)]
    gather = [n for n in ast.walk(fn) if isinstance(n, ast.Await)
              and getattr(getattr(n.value, "func", None), "attr", "") == "gather"]
    assert head_await, "缺少缓存预热的首块串行发送(head = await ...)"
    assert gather, "缺少其余块的并发扇出(asyncio.gather)"
    assert head_await[0].lineno < gather[0].lineno, "预热必须在扇出之前"
    assert "chunks[1:]" in src, "预热后应只并发剩余块"


def test_audit_prices_cache_hits_cheaper(tmp_path, monkeypatch):
    '命中的输入 token 必须按 cache_in 计价'
    from app.services import ai_audit, ai_peak
    monkeypatch.setattr(ai_peak, "is_peak", lambda *a, **k: False)

    ai_audit.record(tmp_path, purpose="p", function="f", model="deepseek-chat",
                    prompt_tokens=1000, completion_tokens=0, duration_ms=1,
                    cache_hit_tokens=900)
    rows = ai_audit.recent(tmp_path, limit=1) if hasattr(ai_audit, "recent") else None
    if rows is None:
        import json
        from datetime import datetime
        month = datetime.now().strftime("%Y-%m")
        line = (tmp_path / "ai_audit" / f"{month}.jsonl").read_text(
            encoding="utf-8").strip().splitlines()[-1]
        rows = [json.loads(line)]
    rec = rows[-1] if isinstance(rows, list) else rows
    assert rec["cache_hit_tokens"] == 900 and rec["cache_miss_tokens"] == 100


    assert abs(rec["cost_cny"] - 0.000118) < 1e-9, (
        f"缓存命中没有按更低价计费: {rec['cost_cny']}")
    assert rec["price_tier"] == "off"


def test_audit_without_cache_fields_behaves_as_before(tmp_path, monkeypatch):
    """非 DeepSeek 网关拿不到缓存字段 → 公式必须退化成原算法, 行为不变。"""
    import json
    from datetime import datetime

    from app.services import ai_audit, ai_peak
    monkeypatch.setattr(ai_peak, "is_peak", lambda *a, **k: False)

    ai_audit.record(tmp_path, purpose="p", function="f", model="deepseek-chat",
                    prompt_tokens=1000, completion_tokens=1000, duration_ms=1)
    month = datetime.now().strftime("%Y-%m")
    rec = json.loads((tmp_path / "ai_audit" / f"{month}.jsonl").read_text(
        encoding="utf-8").strip().splitlines()[-1])
    assert rec["cache_hit_tokens"] == 0

    assert abs(rec["cost_cny"] - (1000 / 1e6 * 1.0 + 1000 / 1e6 * 4.0)) < 1e-9


def test_mutation_dynamic_system_prompt_is_caught():
    """变异: 造一个带 f-string 的 system 常量, 棘轮必须抓到。"""
    probe = APP / "services" / "_cache_probe.py"
    probe.write_text('import datetime\n'
                     '_SYSTEM_PROMPT = f"你是分析师。今天是 {datetime.date.today()}"\n',
                     encoding="utf-8")
    try:
        node = _module_level_value_node(probe, "_SYSTEM_PROMPT")
        has_dynamic = any(isinstance(s, (ast.JoinedStr, ast.Call))
                          for s in ast.walk(node))
        assert has_dynamic, "检测器没认出 f-string 系统提示词 —— 棘轮是假的"
    finally:
        probe.unlink()
