from __future__ import annotations

from app.services import evolution_runs as er


def test_read_run_cannot_traverse(tmp_path):
    data_dir = tmp_path / "data"
    outside = data_dir / "secret_area"
    outside.mkdir(parents=True)
    (outside / "leak.json").write_text('{"leaked": true}', encoding="utf-8")

    assert er.read_run(data_dir, "../secret_area/leak") is None, "穿越读成功了"


def test_read_run_rejects_bad_run_id(tmp_path):
    data_dir = tmp_path / "data"
    assert er.read_run(data_dir, "not a valid id") is None
    assert er.read_run(data_dir, "") is None


def test_normal_run_lifecycle_roundtrips(tmp_path):
    data_dir = tmp_path / "data"
    run_id = er.create_run(data_dir, {"days": 90, "generations": 5})
    assert run_id.startswith("run_")

    er.update_progress(data_dir, run_id, {"gen": 1, "best_sharpe": 1.2})
    got = er.read_run(data_dir, run_id)
    assert got is not None
    assert got["generations_curve"][0]["best_sharpe"] == 1.2

    er.finish_run(data_dir, run_id, {"summary": {}, "created": []})
    done = er.read_run(data_dir, run_id)
    assert done["status"] == "done"
