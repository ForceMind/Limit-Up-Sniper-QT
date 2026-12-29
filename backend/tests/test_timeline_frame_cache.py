'timeline 帧指纹缓存(P4-4): 结果等价 / 二次读走伴生 / 指纹失配重算 / 坏伴生自愈'

import json

import polars as pl
import pytest

from app.services import bar_nn_server as bns


def _snap(dir_, mid="net_x", day="20260816", hhmm="1031", n=30):
    dir_.mkdir(parents=True, exist_ok=True)
    df = pl.DataFrame({
        "symbol": [f"SZ.{i:06d}" for i in range(n)],
        "rank": list(range(1, n + 1)),
        "raw_score": [1.0 - i * 0.01 for i in range(n)],
        "price": [10.0 + i for i in range(n)],
        "tradable": [i % 2 == 0 for i in range(n)],
    })
    f = dir_ / f"{mid}_{day}_{hhmm}.parquet"
    df.write_parquet(f)
    return f


def test_frame_matches_direct_computation(tmp_path):
    f = _snap(tmp_path)
    frame = bns._timeline_frame_cached(f)
    df = pl.read_parquet(f)
    s = df["raw_score"]
    assert frame["time"] == "1031"
    assert frame["scorable"] == 30
    assert frame["tradable"] == 15
    assert frame["median"] == round(float(s.median()), 5)
    assert frame["p90"] == round(float(s.quantile(0.90)), 5)
    assert [t["symbol"] for t in frame["top"][:3]] == ["SZ.000000", "SZ.000001", "SZ.000002"]


def test_sidecar_written_and_used_without_reading_parquet(tmp_path, monkeypatch):
    f = _snap(tmp_path)
    bns._timeline_frame_cached(f)
    assert f.with_suffix(".parquet.frame.json").exists()

    calls = {"n": 0}
    real = pl.read_parquet
    monkeypatch.setattr(pl, "read_parquet", lambda *a, **k: calls.update(n=calls["n"] + 1) or real(*a, **k))
    frame = bns._timeline_frame_cached(f)
    assert calls["n"] == 0, "命中伴生时不该再读 parquet(这就是本优化的全部意义)"
    assert frame["scorable"] == 30


def test_fingerprint_mismatch_recomputes(tmp_path):
    f = _snap(tmp_path, n=30)
    bns._timeline_frame_cached(f)
    _snap(tmp_path, n=40)
    frame = bns._timeline_frame_cached(f)
    assert frame["scorable"] == 40, "源文件变了必须重算, 不能端出旧伴生"


def test_corrupt_sidecar_recovers(tmp_path):
    f = _snap(tmp_path)
    bns._timeline_frame_cached(f)
    f.with_suffix(".parquet.frame.json").write_text("not json", encoding="utf-8")
    frame = bns._timeline_frame_cached(f)
    assert frame is not None and frame["scorable"] == 30


def test_corrupt_parquet_returns_none(tmp_path):
    f = tmp_path / "net_x_20260816_1031.parquet"
    tmp_path.mkdir(exist_ok=True)
    f.write_bytes(b"broken")
    assert bns._timeline_frame_cached(f) is None


def test_timeline_slices_topn_from_cached_50(tmp_path, monkeypatch):
    """top_n 只做切片: 不同 top_n 的两次请求命中同一份伴生, 且与直接算一致。"""
    monkeypatch.setattr(bns, "_barnn_live_scores_dir", lambda dd: tmp_path)
    _snap(tmp_path, n=60)
    monkeypatch.setattr(bns, "list_live_score_times", lambda dd, mid, day: ["1031"])
    r5 = bns.live_scores_timeline(tmp_path, "net_x", "2026-08-16", top_n=5)
    r50 = bns.live_scores_timeline(tmp_path, "net_x", "2026-08-16", top_n=50)
    assert len(r5["frames"][0]["top"]) == 5
    assert len(r50["frames"][0]["top"]) == 50
    assert r5["frames"][0]["top"] == r50["frames"][0]["top"][:5]


def test_sidecar_not_matched_by_snapshot_glob(tmp_path):
    """伴生 .frame.json 不能被快照目录的 parquet 枚举误当成快照。"""
    f = _snap(tmp_path)
    bns._timeline_frame_cached(f)
    assert len(list(tmp_path.glob("*.parquet"))) == 1


def test_mutation_stale_fingerprint_accepted(tmp_path, monkeypatch):
    """变异: 指纹不校验 → 源变后仍端旧数字(静默失真), 对应断言必须能抓住。"""
    f = _snap(tmp_path, n=30)
    bns._timeline_frame_cached(f)
    sc = f.with_suffix(".parquet.frame.json")
    obj = json.loads(sc.read_text(encoding="utf-8"))
    _snap(tmp_path, n=40)
    st = f.stat()
    obj["src_key"] = [st.st_mtime_ns, st.st_size]
    sc.write_text(json.dumps(obj), encoding="utf-8")
    frame = bns._timeline_frame_cached(f)
    assert frame["scorable"] == 30, "变异未生效, 用例没测到点子上"


@pytest.mark.parametrize("n", [1, 50, 55])
def test_top_capped_at_50(tmp_path, n):
    f = _snap(tmp_path, n=max(n, 60))
    frame = bns._timeline_frame_cached(f)
    assert len(frame["top"]) == 50
