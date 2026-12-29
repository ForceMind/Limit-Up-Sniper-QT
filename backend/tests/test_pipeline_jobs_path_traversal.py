from __future__ import annotations

from app.services.pipeline_jobs import JobStore


def _fresh_store(tmp_path) -> JobStore:
    return JobStore(max_jobs=50, store_dir=tmp_path / "job_store")


def test_get_cannot_traverse(tmp_path):
    store_dir = tmp_path / "job_store"
    outside = tmp_path / "secret_area"
    outside.mkdir(parents=True)
    (outside / "leak.json").write_text('{"status": "不该被读到"}', encoding="utf-8")

    store = JobStore(max_jobs=50, store_dir=store_dir)
    assert store.get("../secret_area/leak") is None, "穿越读成功了"


def test_get_rejects_non_uuid_job_id(tmp_path):
    store = _fresh_store(tmp_path)
    assert store.get("not a valid id") is None
    assert store.get("") is None
    assert store.get("a" * 100) is None


def test_normal_job_lifecycle_roundtrips(tmp_path):
    store = _fresh_store(tmp_path)
    job_id, reused = store.create(task_type="pipeline")
    assert not reused
    store.start(job_id)
    store.succeed(job_id, {"ok": True})


    got = store.get(job_id)
    assert got is not None and got["status"] == "succeeded" and got["result"] == {"ok": True}
