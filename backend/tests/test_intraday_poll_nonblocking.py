"""盘中插件轮询应允许事件循环继续运行，并拒绝并发的重复轮询。"""

import asyncio
import time

from app.services import intraday_signal
from app.services.nn_resolver import PrivateModelUnavailable


def configure_poll(monkeypatch, plugin):
    def component(name, method):
        assert name == "intraday_signal"
        if method == "poll_once":
            return plugin
        raise PrivateModelUnavailable(method)

    monkeypatch.setattr(intraday_signal, "private_model_callable", component)
    monkeypatch.setattr("app.services.market_state.open_gate", lambda *args: (False, {}))


def test_sync_plugin_does_not_block_event_loop(tmp_path, monkeypatch):
    def slow_poll(state, data_dir):
        time.sleep(0.4)
        return {"status": "ok"}

    configure_poll(monkeypatch, slow_poll)

    async def run():
        task = asyncio.create_task(intraday_signal.poll_once(None, tmp_path))
        await asyncio.sleep(0.05)
        assert not task.done()
        assert await task == {"status": "ok"}

    asyncio.run(run())


def test_poll_once_busy_guard(tmp_path, monkeypatch):
    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        async def plugin(state, data_dir):
            started.set()
            await release.wait()
            return {"status": "ok"}

        configure_poll(monkeypatch, plugin)
        first = asyncio.create_task(intraday_signal.poll_once(None, tmp_path))
        await asyncio.wait_for(started.wait(), timeout=1.0)
        assert await intraday_signal.poll_once(None, tmp_path) == {"status": "busy"}
        release.set()
        assert await first == {"status": "ok"}
        assert await intraday_signal.poll_once(None, tmp_path) == {"status": "ok"}

    asyncio.run(run())


def test_missing_plugin_is_unavailable(tmp_path, monkeypatch):
    def unavailable(*args):
        raise PrivateModelUnavailable("缺少组件")

    monkeypatch.setattr(intraday_signal, "private_model_callable", unavailable)
    assert asyncio.run(intraday_signal.poll_once(None, tmp_path))["status"] == "unavailable"
    assert asyncio.run(intraday_signal.poll_once(None, tmp_path))["status"] == "unavailable"
