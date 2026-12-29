'概念板块拆分回归测试'
from __future__ import annotations

import polars as pl


def test_sector_map_splits_concepts_by_semicolon(tmp_path):
    from app.services.rotation import _sector_map
    d = tmp_path / "ext_data" / "ext_gn_ths"
    d.mkdir(parents=True)
    pl.DataFrame({
        "code": ["002594", "600519"],
        "概念": ["比亚迪概念;新能源汽车;融资融券", "白酒;融资融券"],
    }).write_parquet(d / "part.parquet")

    m = _sector_map(str(tmp_path), "concept")
    sectors = set(m["sector"].to_list())

    assert {"比亚迪概念", "新能源汽车", "融资融券", "白酒"} <= sectors
    assert "比亚迪概念;新能源汽车;融资融券" not in sectors

    assert m.filter(pl.col("sector") == "融资融券").height == 2


def test_sector_map_industry_hierarchy_still_splits(tmp_path):
    """行业「-」层级拆分保持不变(不被概念修复破坏)。"""
    from app.services.rotation import _sector_map
    d = tmp_path / "ext_data" / "ext_hy_ths"
    d.mkdir(parents=True)
    pl.DataFrame({
        "code": ["000001"],
        "所属行业": ["半导体-半导体材料"],
    }).write_parquet(d / "part.parquet")

    m = _sector_map(str(tmp_path), "industry")
    sectors = set(m["sector"].to_list())
    assert {"半导体", "半导体材料"} <= sectors
