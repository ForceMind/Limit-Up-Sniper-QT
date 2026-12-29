"""轮动分类由本地扩展提供。"""
from app.services import rps_rotation as rps


def test_missing_classifier_is_explicit(monkeypatch):
    monkeypatch.delenv("QT_PRIVATE_MODELS_PACKAGE", raising=False)
    result = rps.classify_rotation_stages(None)
    assert not result["available"] and result["hint"]
    assert result["stages"] == {name: [] for name in rps.STAGES}
    assert result["stage_totals"] == {name: 0 for name in rps.STAGES}


def test_classifier_receives_matrix_request(monkeypatch):
    import sys
    from types import SimpleNamespace
    module = SimpleNamespace(classify_rotation_stages=lambda repo, days, limit: (repo, days, limit))
    monkeypatch.setenv("QT_PRIVATE_MODELS_PACKAGE", "demo")
    monkeypatch.setitem(sys.modules, "demo.rps_rotation", module)
    assert rps.classify_rotation_stages("market", 7, 3) == ("market", 7, 3)
