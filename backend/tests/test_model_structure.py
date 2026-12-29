from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.qtadmin import router


def test_optional_research_report(tmp_path):
    app = FastAPI()
    app.include_router(router)
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    client = TestClient(app)
    url = "/api/qtadmin/model_structure?model_id=bar_nn"
    missing = client.get(url)
    assert missing.status_code == 200
    assert missing.json()["available"] is False
    assert "未配置" in missing.json()["note"]

    report = tmp_path / "nn_research.json"
    for invalid in ("{", "[]"):
        report.write_text(invalid, encoding="utf-8")
        error = client.get(url)
        assert error.status_code == 500
        assert "读取失败" in error.json()["detail"]

    report.write_text('{"overview":{"model":"demo"}}', encoding="utf-8")
    data = client.get(url).json()
    assert data["kind"] == "nn_research_full"
    assert data["overview"]["model"] == "demo"
