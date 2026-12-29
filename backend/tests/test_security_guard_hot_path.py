from __future__ import annotations

import json
import time

import pytest

from app.services import security_guard as sg


@pytest.fixture(autouse=True)
def _isolate():
    sg.flush_access_log(5.0)
    sg._json_cache.clear()
    sg._err_hits.clear()
    yield
    sg.flush_access_log(5.0)
    sg._json_cache.clear()


def test_ban_takes_effect_immediately(tmp_path):
    d = str(tmp_path)
    assert not sg.is_banned(d, "6.6.6.6")
    sg.ban_ip(d, "6.6.6.6", reason="t", hours=1)
    assert sg.is_banned(d, "6.6.6.6"), "封禁被缓存挡住 —— 封了个 IP 它还能继续访问"


def test_unban_takes_effect_immediately(tmp_path):
    d = str(tmp_path)
    sg.ban_ip(d, "6.6.6.6", reason="t", hours=1)
    assert sg.is_banned(d, "6.6.6.6")
    assert sg.unban_ip(d, "6.6.6.6")
    assert not sg.is_banned(d, "6.6.6.6"), "解封被缓存挡住 —— 后台点了解封却依然 403"


def test_whitelist_takes_effect_immediately(tmp_path):
    d = str(tmp_path)
    sg.ban_ip(d, "5.5.5.5", reason="t", hours=1)
    assert sg.is_banned(d, "5.5.5.5")
    sg.add_whitelist(d, "5.5.5.5")
    assert not sg.is_banned(d, "5.5.5.5"), "加白名单没立刻生效"


def test_remove_whitelist_takes_effect_immediately(tmp_path):

    d = str(tmp_path)
    sg.add_whitelist(d, "5.5.5.5")
    assert not sg.is_banned(d, "5.5.5.5")
    assert sg.remove_whitelist(d, "5.5.5.5") is True
    assert "5.5.5.5" not in sg.load_whitelist(d)
    assert not sg.is_banned(d, "5.5.5.5"), "删白名单不该主动把IP变成已封禁"

    sg.ban_ip(d, "5.5.5.5", reason="t", hours=1)
    assert sg.is_banned(d, "5.5.5.5"), "移出白名单后应该能被正常封禁规则命中"


def test_remove_whitelist_missing_ip_returns_false_without_error(tmp_path):
    d = str(tmp_path)
    assert sg.remove_whitelist(d, "9.9.9.9") is False


def test_mutation_remove_whitelist_noop_would_leave_exemption_active(tmp_path):
    '变异: 把 remove_whitelist 打回"什么都不做直接返回True"(伪装成功但没删)→'
    d = str(tmp_path)
    sg.add_whitelist(d, "5.5.5.5")

    def _fake_remove(data_dir, ip):
        return True

    orig = sg.remove_whitelist
    try:
        sg.remove_whitelist = _fake_remove
        assert sg.remove_whitelist(d, "5.5.5.5") is True
        sg.ban_ip(d, "5.5.5.5", reason="t", hours=1)
        assert not sg.is_banned(d, "5.5.5.5"), (
            "还原的假删除实现必须复现'豁免仍然生效', 否则本用例没测到点子上")
    finally:
        sg.remove_whitelist = orig

    sg.remove_whitelist(d, "5.5.5.5")
    sg.ban_ip(d, "5.5.5.5", reason="t", hours=1)
    assert sg.is_banned(d, "5.5.5.5"), "真实实现下, 删除后豁免必须失效"


def test_external_file_edit_is_picked_up(tmp_path):
    """别的 uvicorn worker(或人工改盘)写了文件, 本进程必须自己发现。

    这是 mtime 判据相对"手动清缓存"的核心优势 —— 手动清只清得掉本进程。
    """
    d = str(tmp_path)
    assert not sg.is_banned(d, "7.7.7.7")

    (tmp_path / "banned_ips.json").write_text(
        json.dumps({"7.7.7.7": {"reason": "别的worker封的", "until": time.time() + 3600}}),
        encoding="utf-8")
    assert sg.is_banned(d, "7.7.7.7"), "外部进程写的黑名单没被本进程感知(缓存失效判据不够)"


def test_expired_ban_auto_unbans(tmp_path):
    """过期自动解封这条老逻辑要在缓存下依然成立(它会走一次写盘)。"""
    d = str(tmp_path)
    (tmp_path / "banned_ips.json").write_text(
        json.dumps({"4.4.4.4": {"reason": "x", "until": time.time() - 1}}), encoding="utf-8")
    assert not sg.is_banned(d, "4.4.4.4")
    assert "4.4.4.4" not in sg.load_banned(d), "过期条目应被落盘清掉"


def test_loaders_return_defensive_copies(tmp_path):
    """load_banned/load_whitelist 的调用方会 pop/add, 返回缓存本体会污染全局。"""
    d = str(tmp_path)
    sg.ban_ip(d, "1.1.1.1", reason="t", hours=1)
    sg.add_whitelist(d, "2.2.2.2")

    sg.load_banned(d).clear()
    assert "1.1.1.1" in sg.load_banned(d), "load_banned 返回缓存本体, 被 clear() 改脏"

    sg.load_whitelist(d).clear()
    assert "2.2.2.2" in sg.load_whitelist(d), "load_whitelist 返回缓存本体, 被 clear() 改脏"


def test_access_log_flush_persists_all(tmp_path):
    d = str(tmp_path)
    for i in range(300):
        sg.log_access(d, {"ts": "t", "ip": f"10.0.0.{i % 250}", "path": f"/api/x/{i}",
                          "status": 200, "method": "GET", "ua": "", "username": ""})
    assert sg.flush_access_log(10.0), "flush 超时"
    lines = (tmp_path / "access_log.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 300, f"异步写丢记录: 落盘 {len(lines)}/300"
    assert json.loads(lines[-1])["path"] == "/api/x/299", "顺序错乱"


def test_read_access_log_flushes_first(tmp_path):
    """后台"访问日志"页必须看得到刚发生的请求, 不能停在几秒前。"""
    d = str(tmp_path)
    sg.log_access(d, {"ts": "t", "ip": "1.2.3.4", "path": "/api/just/now",
                      "status": 200, "method": "GET", "ua": "", "username": ""})
    out = sg.read_access_log(d, limit=10)
    assert out["total"] == 1, "read_access_log 没先 flush, 页面会漏掉最新记录"


def test_access_log_trims_and_stays_valid_json(tmp_path):
    '截断生效, 且截断后每一行仍是完整 JSON(重写非原子会留半行)'
    d = str(tmp_path)
    sg._log_write_count = 0
    total = sg._LOG_MAX_LINES + sg._LOG_TRIM_EVERY * 3
    for i in range(total):
        sg.log_access(d, {"ts": "t", "ip": "1.1.1.1", "path": f"/api/{i}",
                          "status": 200, "method": "GET", "ua": "", "username": ""})
    assert sg.flush_access_log(30.0), "flush 超时"
    lines = (tmp_path / "access_log.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) < total, f"截断完全没发生, {total} 条全留着"
    assert len(lines) <= sg._LOG_MAX_LINES + sg._LOG_TRIM_EVERY, \
        f"超出软上限 {sg._LOG_MAX_LINES}+{sg._LOG_TRIM_EVERY}, 现有 {len(lines)} 行"
    assert len(lines) > sg._LOG_MAX_LINES // 2, "截断过头, 日志被砍太多"
    for ln in (lines[0], lines[len(lines) // 2], lines[-1]):
        json.loads(ln)
    assert json.loads(lines[-1])["path"] == f"/api/{total - 1}", "截断丢了最新记录"


def test_access_log_never_drops_under_burst(tmp_path):
    '突发写入必须一条不丢'
    d = str(tmp_path)
    n = sg._LOG_PENDING_MAX * 3 + 7
    for i in range(n):
        sg.log_access(d, {"ts": "t", "ip": "1.1.1.1", "path": f"/api/{i}",
                          "status": 200, "method": "GET", "ua": "", "username": ""})
    assert sg.flush_access_log(60.0), "flush 超时"
    lines = (tmp_path / "access_log.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == n, f"突发写丢记录: 落盘 {len(lines)}/{n}"
    paths = [json.loads(ln)["path"] for ln in lines]
    assert paths == [f"/api/{i}" for i in range(n)], "背压路径与后台线程写入交错/乱序"
    assert sg._log_backpressure > 0, "本用例没触发背压, 断言等于没测(样本设计错了)"
