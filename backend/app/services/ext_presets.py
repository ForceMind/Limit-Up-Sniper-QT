'内置扩展数据预设 — 概念/行业首次启动自动拉取'
from __future__ import annotations

import asyncio
import os
import logging
from pathlib import Path

from app.services.ext_data import (
    ExtConfig,
    ExtConfigStore,
    ExtField,
    PullConfig,
    rows_to_parquet,
)

logger = logging.getLogger(__name__)

_THS_BASE = os.getenv("QT_SECTOR_DATA_URL", "").strip().rstrip("/")


# ---------------------------------------------------------------------------
# 预设定义: 字段结构 + 拉取配方
# ---------------------------------------------------------------------------

def _concept_preset() -> ExtConfig:
    '扩展概念 (ext_gn_ths)'
    return ExtConfig(
        id="ext_gn_ths",
        label="扩展概念",
        mode="snapshot",
        fields=[
            ExtField("symbol", "string", "标的代码"),
            ExtField("code", "string", "代码"),
            ExtField("股票代码", "string", "股票代码"),
            ExtField("股票简称", "string", "股票简称"),
            ExtField("所属概念", "string", "所属概念"),
        ],
        description="同花顺概念分类 (首次启动自动拉取, 可在扩展数据页手动更新)",
        symbol_map={"type": "mapped", "col": "股票代码"},
        code_map={"type": "computed", "from": "symbol", "method": "strip_exchange"},
        pull=PullConfig(
            url=f"{_THS_BASE}/concepts.json" if _THS_BASE else "",
            method="GET",
            schedule_minutes=1440,
            enabled=False,
        ),
    )


def _industry_preset() -> ExtConfig:
    '扩展行业 (ext_hy_ths)'
    return ExtConfig(
        id="ext_hy_ths",
        label="扩展行业",
        mode="snapshot",
        fields=[
            ExtField("symbol", "string", "标的代码"),
            ExtField("code", "string", "代码"),
            ExtField("股票代码", "string", "股票代码"),
            ExtField("股票简称", "string", "股票简称"),
            ExtField("所属同花顺行业", "string", "所属同花顺行业"),
        ],
        description="同花顺行业分类 (首次启动自动拉取, 可在扩展数据页手动更新)",
        symbol_map={"type": "mapped", "col": "股票代码"},
        code_map={"type": "computed", "from": "symbol", "method": "strip_exchange"},
        pull=PullConfig(
            url=f"{_THS_BASE}/industries.json" if _THS_BASE else "",
            method="GET",
            schedule_minutes=1440,
            enabled=False,
        ),
    )


def _presets() -> list[ExtConfig]:
    return [_concept_preset(), _industry_preset()]


# ---------------------------------------------------------------------------
# 接口结构 → 本地 schema 转换 (仅预设使用)
# ---------------------------------------------------------------------------

def _symbol_to_code(symbol: str) -> str:

    return symbol.split(".", 1)[0] if "." in symbol else symbol


def _flatten_concept_rows(raw_rows: list[dict]) -> list[dict]:
    '概念: concepts 数组 → 分号拼接成「所属概念」字符串'
    out: list[dict] = []
    for r in raw_rows:
        sym = (r.get("symbol") or "").strip()
        if not sym:
            continue
        concepts = r.get("concepts") or []
        out.append({
            "股票代码": sym,
            "股票简称": r.get("name") or "",
            "所属概念": ";".join(str(c) for c in concepts if c),
            "symbol": sym,
            "code": _symbol_to_code(sym),
        })
    return out


def _flatten_industry_rows(raw_rows: list[dict]) -> list[dict]:
    """行业: industries 数组 → 横杠拼接成「所属同花顺行业」字符串。

    [{symbol, name, industries:[...]}] → [{股票代码, 股票简称, 所属同花顺行业, symbol, code}]
    """
    out: list[dict] = []
    for r in raw_rows:
        sym = (r.get("symbol") or "").strip()
        if not sym:
            continue
        inds = r.get("industries") or []
        out.append({
            "股票代码": sym,
            "股票简称": r.get("name") or "",
            "所属同花顺行业": "-".join(str(i) for i in inds if i),
            "symbol": sym,
            "code": _symbol_to_code(sym),
        })
    return out


# ---------------------------------------------------------------------------
# 拉取执行 (复用 httpx, 不依赖 fetch_and_ingest 的 PullConfig 路径)
# ---------------------------------------------------------------------------

async def _fetch_json(url: str) -> list[dict]:
    """请求 JSON 接口, 返回行数组。超时 30s, 失败抛异常由调用方兜底。"""
    import httpx

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()
    if not isinstance(data, list):
        raise ValueError(f"接口返回不是数组: {type(data)}")
    return data


def _biying_fallback(kind: str) -> list[dict]:

    try:
        import time as _t

        from app.config import settings as _settings
        from app.data_providers.registry import get_provider
        _prov = get_provider(getattr(_settings, "data_provider", "biying"))
        if not getattr(_prov, "license", "") or not hasattr(_prov, "get_sector_tree"):
            return []
        tree = _prov.get_sector_tree()
        if not isinstance(tree, list) or not tree:
            return []
        kw = "行业" if kind == "industry" else "概念"
        leaves = [n for n in tree if isinstance(n, dict) and n.get("isleaf") in (1, "1", True)
                  and (kw in str(n.get("type1") or "") or kw in str(n.get("type2") or ""))]
        if not leaves:   # 类型字段不含关键字时退化: 全部叶子(概念/行业混合, 好过没有)
            leaves = [n for n in tree if isinstance(n, dict) and n.get("isleaf") in (1, "1", True)]
        agg: dict[str, dict] = {}
        for i, leaf in enumerate(leaves[:600]):
            code = str(leaf.get("code") or "")
            lname = str(leaf.get("name") or "")
            if not code or not lname:
                continue
            members = _prov.get_sector_members(code)
            if not members:
                continue
            for m in (members if isinstance(members, list) else []):
                sym = str((m.get("dm") if isinstance(m, dict) else "") or "").split(".")[0]
                if not sym:
                    continue
                a = agg.setdefault(sym, {"symbol": sym, "name": str(m.get("mc") or ""), "industries": []})
                if lname not in a["industries"]:
                    a["industries"].append(lname)
            if i % 40 == 39:
                _t.sleep(1.0)
        return list(agg.values())
    except Exception as e:
        logger.warning("biying hszg 兜底拉取失败: %s", e)
        return []


async def _seed_one(config: ExtConfig, flatten, data_dir: Path) -> int:
    """拉取 + 转换 + 写入单个预设。主源(同花顺)失败自动切必盈兜底。"""
    from datetime import date

    raw: list[dict] = []
    try:
        if config.pull.url:
            raw = await _fetch_json(config.pull.url)
    except Exception as e:
        logger.warning("主源拉取失败(%s), 切必盈兜底: %s", config.pull.url, e)
    rows = flatten(raw) if raw else []
    if not rows:
        kind = "concept" if config.id == "ext_gn_ths" else "industry"
        raw = _biying_fallback(kind)
        rows = flatten(raw)
        if rows:
            logger.info("必盈兜底成功: %s %d 行", config.id, len(rows))
    if not rows:
        raise ValueError(f"主源与必盈兜底均无数据: {config.pull.url}")


    n = await asyncio.to_thread(rows_to_parquet, rows, config, data_dir, snapshot_date=date.today())
    return n


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------

def get_preset(config_id: str) -> ExtConfig | None:
    """按 id 取预设定义 (供 API 层校验 id 合法性)。"""
    for c in _presets():
        if c.id == config_id:
            return c
    return None


async def ensure_builtin_presets(data_dir: Path) -> None:
    '启动时: 为缺失的预设创建 config.json (含 pull 配置), 但【不拉取数据】'
    store = ExtConfigStore(data_dir)

    for config in _presets():
        existing = store.get(config.id)
        if existing is not None:
            # 用户已有此表 (老用户 / 自己重建过) → 一律不动
            continue
        try:
            store.upsert(config)
            logger.info("内置扩展表 %s 配置已就绪 (待用户手动获取数据)", config.id)
        except Exception as e:
            logger.warning("内置扩展表 %s 配置写入失败 (不影响启动): %s", config.id, e)


async def fetch_preset(config_id: str, data_dir: Path) -> int:
    '手动触发某个预设的数据拉取 (供 API 调用)'
    config = get_preset(config_id)
    if config is None:
        raise ValueError(f"未知的内置预设: {config_id}")

    flatten = _flatten_concept_rows if config_id == "ext_gn_ths" else _flatten_industry_rows

    # 确保 config.json 存在 (用户可能从未启动过 ensure_builtin_presets)
    store = ExtConfigStore(data_dir)
    if store.get(config_id) is None:
        store.upsert(config)

    n = await _seed_one(config, flatten, data_dir)
    logger.info("内置扩展表 %s 手动拉取成功: %d 行", config_id, n)
    return n
