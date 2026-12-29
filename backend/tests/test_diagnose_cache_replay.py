'诊股缓存回放: 要有打字机节奏、要标明缓存状态、要能强制刷新'
from __future__ import annotations

import pathlib
import re

import pytest

from app.services import ai_provider

_FRONT = pathlib.Path(__file__).resolve().parents[1] / "user_frontend" / "index.html"


_BFF = pathlib.Path(__file__).resolve().parents[1] / "app" / "api" / "user_bff"
_COMPAT_SRC = "\n".join(f.read_text(encoding="utf-8") for f in sorted(_BFF.rglob("*.py")))


@pytest.mark.asyncio
async def test_replay_is_chunked_not_one_dump():
    """一篇长报告必须被切成多片重放, 不能一片吐完。"""
    text = "报告正文" * 200
    pieces = [p async for p in ai_provider.replay_cached_text(text)]
    assert len(pieces) > 10, f"只切了 {len(pieces)} 片, 等于还是一次性 dump"
    assert "".join(pieces) == text, "重放内容与原文不一致(切片把内容改坏了)"


@pytest.mark.asyncio
async def test_replay_empty_text_yields_nothing():
    assert [p async for p in ai_provider.replay_cached_text("")] == []


@pytest.mark.asyncio
async def test_replay_preserves_multibyte_boundaries():
    """按字符切而不是按字节 —— 按字节切会把中文劈成乱码。"""
    text = "涨停狙击手" * 50
    out = "".join([p async for p in ai_provider.replay_cached_text(text)])
    assert out == text


def test_compat_replay_uses_paced_replay():
    """棘轮: compat 的缓存回放必须走 replay_cached_text, 不许退回一次性 dump。"""
    src = _COMPAT_SRC
    m = re.search(r"async def replay_gen\(\):(.*?)\n    # ", src, re.S)
    assert m, "replay_gen 未找到, compat 结构变了需要重新定位"
    body = m.group(1)


    assert re.search(r"async for \w+ in replay_cached_text\(", body), (
        "回归校验失败，请检查上方断言")
    assert not re.search(r'"content":\s*cached\[', body), (
        "回放里还有把整篇 cached 内容直接塞进一个 delta 的写法")
    assert "generated_at" in body, "回放没带初次生成时间, 前端无法显示「生成于几点」"
    assert '"cached": True' in body


def test_compat_supports_force_refresh():
    """强制刷新必须能绕过缓存 —— 否则"重新分析"按钮是假的。"""
    src = _COMPAT_SRC
    assert "force_refresh" in src
    assert re.search(r"cached\s*=\s*None if force_refresh else", src), (
        "force_refresh 没有真正绕过缓存查找 —— 按钮会点了没反应")


def test_stock_analyzer_does_not_add_a_second_cache():
    '诊股只能有**一层**缓存(接口层报告池)'
    sa = (pathlib.Path(__file__).resolve().parents[1]
          / "app" / "services" / "stock_analyzer.py").read_text(encoding="utf-8")
    assert "stream_cache_lookup" not in sa, (
        "stock_analyzer 里又出现了缓存查找 —— 诊股的缓存归接口层的共享报告池管, "
        "这里再加一层就是两套缓存打架")


def test_frontend_reads_cached_flag_and_offers_refresh():
    src = _FRONT.read_text(encoding="utf-8")
    assert "diag.cached" in src, "前端没读 cached —— 用户看不出这份报告是复用的"
    assert "generated_at" in src, "前端没读 generated_at —— 显示不出「生成于几点」"
    assert "force_refresh" in src, "前端没有传 force_refresh —— 重新分析按钮是假的"
    assert "重新分析" in src


def test_frontend_refresh_unavailable_while_streaming():
    '流式进行中不许再点重新分析(会打断当前流并产生两条竞态请求)'
    src = _FRONT.read_text(encoding="utf-8")
    m = re.search(r"重新分析</button>", src)
    assert m, "重新分析按钮未找到"
    around = src[max(0, m.start() - 700):m.end()]
    assert "diag.phase === 'done'" in around, (
        "重新分析按钮所在区块没有限定在 done 阶段 —— 流式期间可点会产生竞态请求")


def test_frontend_refresh_has_cooldown():
    """重新分析要有 15 分钟冷却, 且冷却基准是**报告生成时间**而非本地点击时间。

    用本地点击时间做基准, 换设备/刷新页面就失忆, 用户能绕过去。
    """
    src = _FRONT.read_text(encoding="utf-8")
    m = re.search(r"reDiagnose\(\)\s*\{(.*?)\n        \},", src, re.S)
    assert m, "reDiagnose 未找到"
    body = m.group(1)
    assert "15 * 60 * 1000" in body, "冷却时长不是 15 分钟"
    assert "generatedAt" in body, (
        "冷却基准不是报告生成时间 —— 用本地点击时间的话, 刷新页面即可绕过")
    assert "cooldownMsg" in body, "冷却时没有给用户任何提示, 点了像没反应"


def test_frontend_streams_markdown_not_plaintext():

    src = _FRONT.read_text(encoding="utf-8")
    assert "_scheduleMdRender" in src, "没有节流渲染 —— 要么不渲染要么 O(n²), 两头都不行"
    assert 'v-html="diag.html"' in src, "报告区没有绑定渲染后的 HTML"
    assert re.search(r"_scheduleMdRender\(\)\s*\{[^}]*_mdTimer", src, re.S), (
        "节流函数里没有定时器合并 —— 每个 delta 都会真渲染, 等于没节流")


@pytest.mark.asyncio
async def test_replay_has_initial_thinking_delay():

    import time
    t0 = time.perf_counter()
    gen = ai_provider.replay_cached_text("x" * 50)
    await gen.__anext__()
    first_piece_at = time.perf_counter() - t0
    await gen.aclose()
    assert first_piece_at >= 0.5, (
        f"第一片 {first_piece_at:.2f}s 就到了 —— 缓存秒出首字与真跑(思考 10~30s)观感"
        "差距太大, 起步延迟被删了?")


def test_feature_name_is_consistent():
    '功能名统一为「AI 诊断」—— 用户端不许再出现「AI 诊股」'
    src = _FRONT.read_text(encoding="utf-8")
    assert "AI 诊股" not in src and "AI诊股" not in src, (
        "用户端又出现「AI 诊股」—— 与入口按钮的「AI诊断」不一致, 统一用「AI 诊断」")


def test_replay_speed_matches_real_generation():

    speed = ai_provider._STREAM_CACHE_CHUNK / ai_provider._STREAM_CACHE_DELAY
    assert speed <= 300, (
        "回归校验失败，请检查上方断言")
    assert speed >= 30, f"回放 {speed:.0f} 字/秒, 慢到让用户干等"


def test_loading_phase_is_animated_not_static():
    """等待阶段不许是一句不动的话 —— 真诊断要等 20~40 秒, 静止文案像卡死。"""
    src = _FRONT.read_text(encoding="utf-8")
    assert "_startDiagLoadingAnim" in src, "等待阶段没有轮换动画"
    m = re.search(r"_startDiagLoadingAnim\(\)\s*\{(.*?)\n        \},", src, re.S)
    assert m, "_startDiagLoadingAnim 未找到"
    body = m.group(1)
    assert body.count("正在") >= 4, "轮换文案太少, 等 30 秒还是会觉得卡住"
    assert "setInterval" in body, "文案没有真的在轮换"
    assert "animate-spin" in src, "没有转圈指示"


def test_fake_progress_never_claims_completion():
    """进度条是渐近的 —— 只表示"还在动", 不许自己走到 100% 谎称快好了。

    后端不吐真实进度, 这个条本质是心理反馈。既然是假的, 至少不能撒谎说"已完成 100%"
    却还在转 —— 那比没有进度条更糟。
    """
    src = _FRONT.read_text(encoding="utf-8")
    m = re.search(r"loadingPct = ([^\n;]+)", src)
    assert m, "进度推进逻辑未找到"
    assert "Math.min(92" in m.group(1), (
        "进度条没有封顶在 <100% —— 走到 100% 还在转会让用户以为卡在最后一步")


def test_loading_anim_stopped_on_every_exit_path():
    """delta / error / done / 兜底 / catch 五条出口都要停掉定时器, 否则泄漏。"""
    src = _FRONT.read_text(encoding="utf-8")
    assert src.count("_stopDiagLoadingAnim()") >= 5, (
        f"只有 {src.count('_stopDiagLoadingAnim()')} 处停止调用 —— 有出口路径会漏掉, "
        "定时器泄漏后关掉弹窗还在跑")


def test_streaming_shows_growth_feedback():

    src = _FRONT.read_text(encoding="utf-8")
    assert "diag.content.length" in src, "没有实时字数, 用户看不出在增长"
    assert "_scrollDiagToBottom" in src, "没有自动滚动 —— 滚动条不动, 看不出内容在长"


def test_autoscroll_yields_to_user():
    """用户往上翻时不许抢滚动条, 翻回底部要自动恢复跟随。"""
    src = _FRONT.read_text(encoding="utf-8")
    m = re.search(r"onDiagScroll\(\)\s*\{(.*?)\n        \},", src, re.S)
    assert m, "onDiagScroll 未找到"
    assert "autoScroll" in m.group(1), "没有根据用户滚动位置决定是否跟随 —— 会抢滚动条"
    assert re.search(r"if \(this\.diag\.autoScroll\) this\._scrollDiagToBottom", src), (
        "自动滚动没有受 autoScroll 开关约束")


def test_cooldown_message_scrolls_into_view():
    '冷却提示在报告最下方, 长报告时看不见'
    src = _FRONT.read_text(encoding="utf-8")
    m = re.search(r"reDiagnose\(\)\s*\{(.*?)\n        \},", src, re.S)
    assert m, "reDiagnose 未找到"
    assert "scrollIntoView" in m.group(1), (
        "点了重新分析却被冷却拦下时没有滚到提示处 —— 用户会以为按钮点了没反应")


def test_deals_side_filter_wired():

    src = _FRONT.read_text(encoding="utf-8")
    assert "dealSide: 'all'" in src
    assert "_bySide(this.todayDeals" in src, "今日成交没过方向筛选"
    assert "_bySide(this.historyDeals" in src, "历史成交没过方向筛选"
    assert src.count("dealSide=o.k") >= 2, "PC/移动两端应各有一组方向按钮"
    assert "dealSide=o.k; dealPage=1" in src, "切方向没重置页码, 会停留在越界页"


def test_seed_sync_excluded_from_buy_filter():

    src = _FRONT.read_text(encoding="utf-8")
    assert "r.seed_sync" in src, "前端没读 seed_sync 标记"
    m = re.search(r"_bySide\(rows\)\s*\{(.*?)\n        \},", src, re.S)
    assert m, "_bySide 未找到"
    assert "seed_sync" in m.group(1), "买入筛选没有排除同步持仓"


@pytest.mark.asyncio
async def test_replay_unpaced_for_batch_consumers():

    import time
    t0 = time.perf_counter()
    out = [p async for p in ai_provider.replay_cached_text("x" * 3000, paced=False)]
    elapsed = time.perf_counter() - t0
    assert "".join(out) == "x" * 3000
    assert elapsed < 0.5, f"paced=False 仍在睡眠({elapsed:.1f}s) —— 定时任务在白等"


def test_recap_once_uses_unpaced_replay():
    """recap_market_once(定时复盘任务)必须走 paced=False。"""
    import inspect as _ins

    from app.services import market_recap
    src = _ins.getsource(market_recap.recap_market_once)
    assert "paced=False" in src, (
        "定时复盘任务没关 pacing —— 命中缓存时白等约 30 秒(审查 P3-c)")
