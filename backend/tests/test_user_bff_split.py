import ast
import pathlib

_TESTS = pathlib.Path(__file__).resolve().parent
_BFF = pathlib.Path(__file__).resolve().parents[1] / "app" / "api" / "user_bff"
_COMPAT = pathlib.Path(__file__).resolve().parents[1] / "app" / "api" / "compat.py"


def test_no_monkeypatch_through_the_shim():
    """禁止 `monkeypatch.setattr(compat, ...)` —— patch shim 不会生效。"""
    offenders = []
    for p in sorted(_TESTS.glob("test_*.py")):
        if p.name == pathlib.Path(__file__).name:
            continue
        for i, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            t = ln.strip()
            if t.startswith("#"):
                continue
            if "setattr(compat" in t or "setattr(compat_mod" in t:

                src = p.read_text(encoding="utf-8")
                if "from app.api import compat" in src or "import app.api.compat" in src:
                    offenders.append(f"{p.name}:{i}")
    assert not offenders, (
        "这些测试在给 re-export shim 打补丁, **不会生效**(真实调用在 user_bff 命名空间): "
        + ", ".join(offenders) + "。请改成 `from app.api.user_bff.<域> import ... as compat`。")


def test_compat_is_shim_only():
    """compat.py 只许有 import/re-export —— 新逻辑必须写进 user_bff 的域模块。"""
    tree = ast.parse(_COMPAT.read_text(encoding="utf-8"))
    bad = [type(n).__name__ for n in tree.body
           if not isinstance(n, (ast.Import, ast.ImportFrom, ast.Expr))]
    assert not bad, f"compat.py 里出现了非 re-export 的语句({bad}) —— 新代码请写进 user_bff"


def test_single_router_instance():
    """路由器只能有一个实例(在 common), 否则拆分后端点会挂到不同 router 上丢路由。"""
    count = 0
    for p in sorted(_BFF.rglob("*.py")):
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                    and n.func.id == "APIRouter"):
                count += 1
    assert count == 1, f"user_bff 里有 {count} 个 APIRouter 实例, 应当只有 common 那一个"


def test_all_route_count_preserved():
    """32 条路由一条不少(路由快照另有全局棘轮, 这里是包内自检)。"""
    from app.api import user_bff
    assert len(user_bff.router.routes) == 32, (
        f"user_bff 只注册了 {len(user_bff.router.routes)} 条路由")


def test_domain_modules_do_not_import_each_other():
    """域之间不得互相 import —— 只能都依赖 common, 否则迟早成环。"""
    doms = {"account", "market", "analysis", "snapshot"}
    offenders = []
    for p in sorted(_BFF.glob("*.py")):
        if p.stem not in doms:
            continue
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            mod = getattr(n, "module", "") or ""
            if mod.startswith("app.api.user_bff."):
                other = mod.rsplit(".", 1)[-1]
                if other in doms and other != p.stem:
                    offenders.append(f"{p.name} → {other}")
    assert not offenders, f"域间直接依赖(应经 common): {offenders}"


def test_shim_reexports_everything_callers_use():
    """既有导入路径必须全部还在 —— 这是 shim 存在的唯一理由。"""
    from app.api import compat
    for name in ("_last_prices", "_account_payload", "_model_to_front",
                 "_portfolio_payload", "_build_plan_history", "_logs_payload",
                 "_scheduler_payload", "_app_version", "validate_snapshot_as_of",
                 "is_history_view", "_news_payload", "router"):
        assert hasattr(compat, name), f"shim 少了 {name}, 会打断既有 import"
