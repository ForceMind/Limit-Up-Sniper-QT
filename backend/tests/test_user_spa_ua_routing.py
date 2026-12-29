'用户端 UA 分流: 桌面设备拿 PC 桌面版, 移动设备继续拿原移动端单文件'
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app import main as main_mod

DESKTOP_UAS = [

    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",

    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36 Edg/128.0.0.0",

    "Mozilla/5.0 (X11; Linux x86_64; rv:129.0) Gecko/20100101 Firefox/129.0",

    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.6 Safari/605.1.15",
]

MOBILE_UAS = [

    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.6 Mobile/15E148 Safari/604.1",

    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Mobile Safari/537.36",

    "Mozilla/5.0 (iPad; CPU OS 17_6 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.6 Mobile/15E148 Safari/604.1",

    "Mozilla/5.0 (Linux; Android 13; SM-S9110 Build/TP1A) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Version/4.0 Chrome/116.0.0.0 Mobile Safari/537.36 "
    "MMWEBID/1234 MicroMessenger/8.0.49.2600(0x28003133)",
]

DESKTOP_MARKER = "<!--desktop-stub-index-->"


@pytest.fixture
def client():


    return TestClient(main_mod.app, raise_server_exceptions=False)


@pytest.fixture
def desktop_dist(tmp_path, monkeypatch):
    """造一份假的桌面版构建产物 —— 真 dist/ 被 gitignore, CI 上不存在。"""
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        f"<!doctype html><html><head>{DESKTOP_MARKER}</head><body></body></html>",
        encoding="utf-8",
    )
    (dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    monkeypatch.setattr(main_mod, "_user_front_desktop", dist)
    monkeypatch.setattr(main_mod, "_desktop_missing_warned", False)
    return dist


def _is_mobile_page(body: str) -> bool:
    """移动端那份单文件的特征串(整份文件不进测试, 只认它独有的标记)。"""
    return "mobile-tabbar" in body or "mobile-app" in body


@pytest.mark.parametrize("ua", DESKTOP_UAS)
def test_desktop_ua_recognised(ua):
    assert main_mod.is_desktop_ua(ua) is True, f"这条 PC UA 被判成了移动端: {ua}"


@pytest.mark.parametrize("ua", MOBILE_UAS)
def test_mobile_ua_recognised(ua):
    assert main_mod.is_desktop_ua(ua) is False, f"这条手机 UA 被判成了桌面: {ua}"


NON_BROWSER_UAS = [
    "",
    "   ",
    None,
    "curl/8.7.1",
    "Wget/1.21.4",
    "python-requests/2.32.3",
    "testclient",
    "kube-probe/1.29",
    "Googlebot/2.1 (+http://www.google.com/bot.html)",
]


@pytest.mark.parametrize("ua", NON_BROWSER_UAS)
def test_non_browser_ua_falls_back_to_mobile(ua):
    '空 UA / 非浏览器客户端(curl、探活、爬虫、TestClient) → 一律按移动处理'
    assert main_mod.is_desktop_ua(ua) is False


@pytest.mark.parametrize("ua", DESKTOP_UAS)
def test_desktop_ua_gets_desktop_build(client, desktop_dist, ua):
    del desktop_dist
    r = client.get("/", headers={"User-Agent": ua})
    assert r.status_code == 200
    assert DESKTOP_MARKER in r.text, "桌面 UA 没有拿到桌面版构建产物"
    assert not _is_mobile_page(r.text)


@pytest.mark.parametrize("ua", MOBILE_UAS)
def test_mobile_ua_still_gets_mobile_single_file(client, desktop_dist, ua):
    """移动端零改动 —— 即使桌面版已构建, 手机也必须原样拿到旧页面。"""
    del desktop_dist
    r = client.get("/", headers={"User-Agent": ua})
    assert r.status_code == 200
    assert DESKTOP_MARKER not in r.text, "手机 UA 被错误地发了桌面版"
    assert _is_mobile_page(r.text), "手机 UA 拿到的不是移动端单文件页面"


def test_desktop_deep_link_returns_index(client, desktop_dist):
    """history 路由的深链: /positions 刷新后仍要拿到应用入口, 不是 404。"""
    del desktop_dist
    r = client.get("/positions", headers={"User-Agent": DESKTOP_UAS[0]})
    assert r.status_code == 200
    assert DESKTOP_MARKER in r.text


def test_desktop_real_file_is_served(client, desktop_dist):
    """dist 下的真实文件(favicon 等)直接下发, 不被 index.html 兜底吃掉。"""
    del desktop_dist
    r = client.get("/favicon.svg", headers={"User-Agent": DESKTOP_UAS[0]})
    assert r.status_code == 200
    assert "<svg/>" in r.text


def test_missing_desktop_build_falls_back_to_mobile(client, tmp_path, monkeypatch, caplog):
    '桌面版没构建(CI/新克隆的开发机就是这样): 回落移动端, 且必须记一条 warning'
    monkeypatch.setattr(main_mod, "_user_front_desktop", tmp_path / "nonexistent")
    monkeypatch.setattr(main_mod, "_desktop_missing_warned", False)
    with caplog.at_level("WARNING"):
        r = client.get("/", headers={"User-Agent": DESKTOP_UAS[0]})
    assert r.status_code == 200
    assert _is_mobile_page(r.text), "桌面版缺失时没有回落到移动端"
    assert any("桌面版未构建" in rec.message for rec in caplog.records), (
        "回落发生了却没有记 warning —— 静默回退")


def test_admin_path_unaffected_by_ua(client, desktop_dist):
    """管理后台分支在 UA 判定之前, 桌面 UA 不能把 /admin 抢走。"""
    del desktop_dist
    r = client.get("/admin", headers={"User-Agent": DESKTOP_UAS[0]})
    assert r.status_code == 200
    assert DESKTOP_MARKER not in r.text, "/admin 被桌面版兜底吃掉了"


def test_mutation_ua_rule_neutered_sends_desktop_users_to_mobile(
    client, desktop_dist, monkeypatch
):
    '把 UA 正则改成"什么都算移动"(模拟分流被删/写反), 上面那组桌面断言必须失效'
    del desktop_dist
    import re as _re

    monkeypatch.setattr(main_mod, "_MOBILE_UA_RE", _re.compile(r".", _re.I))
    r = client.get("/", headers={"User-Agent": DESKTOP_UAS[0]})
    assert DESKTOP_MARKER not in r.text, (
        "把 UA 规则打回原形后桌面 UA 仍然拿到桌面版 —— 说明分流断言是假的")
    assert _is_mobile_page(r.text)
