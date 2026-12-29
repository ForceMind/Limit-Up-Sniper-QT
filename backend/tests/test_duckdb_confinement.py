import ast
import pathlib

APP = pathlib.Path(__file__).resolve().parents[1] / "app"


_ALLOWED_DIRS = ("datacore",)


def _violations() -> list[str]:
    out = []
    for p in APP.rglob("*.py"):
        rel = p.relative_to(APP).as_posix()
        if rel.split("/")[0] in _ALLOWED_DIRS:
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):

            if (isinstance(node, ast.Attribute)
                    and node.attr in ("execute", "query", "sql")
                    and isinstance(node.value, ast.Attribute)
                    and node.value.attr == "db"):
                out.append(f"{rel}:{node.lineno}")
    return out


def _alias_violations() -> list[str]:
    '抓"先起别名再调用"的绕过: `db = X.db`(或 `X.store.db`)之后在**同一个'
    out = []
    for p in APP.rglob("*.py"):
        rel = p.relative_to(APP).as_posix()
        if rel.split("/")[0] in _ALLOWED_DIRS:
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        scopes = [tree] + [n for n in ast.walk(tree)
                           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for scope in scopes:
            alias_names: set[str] = set()
            for node in ast.walk(scope):
                if (isinstance(node, ast.Assign) and len(node.targets) == 1
                        and isinstance(node.targets[0], ast.Name)
                        and isinstance(node.value, ast.Attribute)
                        and node.value.attr == "db"):
                    alias_names.add(node.targets[0].id)
            if not alias_names:
                continue
            for node in ast.walk(scope):
                if (isinstance(node, ast.Attribute)
                        and node.attr in ("execute", "query", "sql")
                        and isinstance(node.value, ast.Name)
                        and node.value.id in alias_names):
                    out.append(f"{rel}:{node.lineno}(别名 {node.value.id})")
    return out


def test_no_aliased_duckdb_access_outside_datacore():

    vio = _alias_violations()
    assert not vio, (
        "DuckDB 直连必须走 repository 门面, 以下位置起别名绕开了收口: "
        + ", ".join(vio))


def test_mutation_alias_detector_actually_detects(tmp_path):
    """变异验证: 植入一个"先起别名再调用"的绕过, 棘轮必须抓到。"""
    bad = APP / "services" / "_p24_alias_mutation_probe.py"
    bad.write_text(
        "def f(repo):\n"
        "    db = repo.store.db\n"
        "    return db.execute('SELECT 1').fetchone()\n",
        encoding="utf-8")
    try:
        vio = _alias_violations()
    finally:
        bad.unlink()
    assert any("_p24_alias_mutation_probe" in v for v in vio), \
        "别名棘轮没抓到植入的绕过 —— 检测器是假的"


def test_no_direct_duckdb_access_outside_datacore():
    vio = _violations()
    assert not vio, (
        "DuckDB 直连必须走 repository 门面(execute_all/execute_one/query_arrow/"
        "register_parquet_view), 以下位置绕开了收口: " + ", ".join(vio))


def test_mutation_detector_actually_detects(tmp_path, monkeypatch):
    """变异验证: 在扫描范围里塞一个直连, 棘轮必须抓到 —— 证明 AST 匹配不是摆设。"""
    bad = APP / "services" / "_p24_mutation_probe.py"
    bad.write_text("def f(repo):\n    return repo.db.execute('SELECT 1').fetchone()\n",
                   encoding="utf-8")
    try:
        vio = _violations()
    finally:
        bad.unlink()
    assert any("_p24_mutation_probe" in v for v in vio), "棘轮没抓到植入的直连 —— 检测器是假的"


def test_facade_methods_exist_and_are_locked():
    """三个查询出口 + DDL 出口必须存在且在锁内执行(源码级断言)。"""
    import inspect

    from app.datacore.repository import KlineRepository

    for name in ("execute_all", "execute_one", "query_arrow", "register_parquet_view"):
        fn = getattr(KlineRepository, name, None)
        assert fn is not None, f"门面方法 {name} 不存在"
        src = inspect.getsource(fn)
        assert "self._lock" in src, f"{name} 没有持锁执行"
