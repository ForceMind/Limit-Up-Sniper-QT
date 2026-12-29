'diag 批次(P4-1 增量 B 第二批): 7 个诊断/探针任务, 原样搬自 `_run_task_body`'
from __future__ import annotations

import os
from pathlib import Path

from fastapi import HTTPException

from app.api.remote.tasks import Ctx, register


@register("smoke_test")
def smoke_test(c: Ctx) -> dict:


    checks_detail: dict = {}
    checks_ok: dict[str, bool] = {}

    def _run_check(name, fn):
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, f"error: {e}"
        checks_ok[name] = bool(ok)
        checks_detail[name] = detail

    def _version():
        from app import __version__
        return True, __version__

    def _strategies():
        metas = c.eng.list_strategies()
        has_factor = any(m.get("public_example") or m.get("scoring") for m in metas)
        return (len(metas) > 0 and has_factor), {
            "count": len(metas), "has_factor_strategy": has_factor}

    def _paper_account():
        from app.services.paper_account import PaperAccount
        snap = PaperAccount(c.dd).snapshot({})
        return "total_asset" in snap, {"total_asset": snap.get("total_asset")}

    def _paper_smoke():
        import uuid as _uuid

        from app.services.paper_account import PaperAccount as _PA
        acc_id = "smoke_" + _uuid.uuid4().hex[:12]
        acc = _PA(c.dd, account_id=acc_id, admission=False)
        try:
            code = f"9{_uuid.uuid4().int % 100000:05d}"
            buy_ok = acc.buy(code, 10.00, 100, "SMOKE").get("status") == "ok"
            t1_ok = acc.sell(code, 10.00, 100).get("status") != "ok"
            return bool(buy_ok and t1_ok), {"buy": buy_ok, "t1_reject_same_day": t1_ok}
        finally:
            acc.destroy()   # 一次性账户跑完即焚(同 /api/paper/smoke_test 的约定)

    def _instruments():


        repo = c.request.app.state.repo
        non_empty = not repo.get_instruments().is_empty()
        return True, {"non_empty": non_empty}

    _run_check("version", _version)
    _run_check("strategies", _strategies)
    _run_check("paper_account", _paper_account)
    _run_check("paper_smoke", _paper_smoke)
    _run_check("instruments", _instruments)

    fails = [k for k, ok in checks_ok.items() if not ok]
    return {"task": c.task, "status": "ok" if not fails else "fail",
            "fails": fails, "checks": checks_detail}


@register("ai_effort_probe")
def ai_effort_probe(c: Ctx) -> dict:


    import asyncio as _aio

    from app.services.ai_provider import current_ai_model, probe_thinking_effort

    # 两类真实提示词: 新闻结构化(要 JSON, 短输出)与个股分析(要长文)。
    # 用真实系统提示词而不是"你好"这种玩具输入 —— 玩具输入测不出思考量的差异。
    kind = str(c.q("kind", "both")).strip()
    efforts = [e.strip() for e in str(c.q("efforts", "low,high,max")).split(",") if e.strip()]
    probe_default = str(c.q("include_default", "true")).lower() in ("1", "true", "yes")
    mt_override = str(c.q("max_tokens", "")).strip()

    cases: list[tuple[str, list, int]] = []
    if kind in ("both", "news"):
        from app.services.news_ai import _SYS as _NEWS_SYS
        _titles = ["某公司获大额订单", "行业政策利好落地", "龙头股午后涨停",
                   "机构调研密集进行", "两市成交额放大"]
        cases.append(("新闻结构化", [
            {"role": "system", "content": _NEWS_SYS},
            {"role": "user", "content": "以下是快讯列表:\n" + "\n".join(
                f"{i}. {t}" for i, t in enumerate(_titles))},
        ], 2000))
    if kind in ("both", "stock"):
        from app.services.stock_analyzer import _SYSTEM_PROMPT as _STOCK_SYS
        cases.append(("个股分析", [
            {"role": "system", "content": _STOCK_SYS},
            {"role": "user", "content": (
                "标的 600000 浦发银行, 当前价 9.21。关键价位: 压力 9.25/9.54, "
                "支撑 9.11/8.99, 布林上轨 9.65 下轨 8.58, 60日高 9.72 低 8.49。"
                "近期成交温和放量。请按系统提示词给出分析。")},
        ], 4500))

    async def _run_all() -> list[dict]:
        out = []
        for label, msgs, mt in cases:
            variants: list[tuple[str | None, bool | None]] = []
            if probe_default:
                variants.append((None, None))
            variants += [(e, None) for e in efforts]
            variants.append((None, False))            # 显式关闭思考


            use_mt = int(mt_override) if mt_override else mt
            for eff, th in variants:
                r = await probe_thinking_effort(msgs, effort=eff, thinking=th,
                                                max_tokens=use_mt)
                r["case"] = label
                r["max_tokens"] = use_mt
                out.append(r)
        return out

    try:
        results = _aio.run(_run_all())
    except RuntimeError:                              # 已有事件循环(不该发生, 兜底)
        loop = _aio.new_event_loop()
        try:
            results = loop.run_until_complete(_run_all())
        finally:
            loop.close()
    return {"task": c.task, "model": current_ai_model(), "results": results,
            "note": "只读探针: 未改动任何配置。默认档(effort=(默认))即当前默认行为。"}


@register("ai_diagnose_replay")
def ai_diagnose_replay(c: Ctx) -> dict:


    import asyncio as _aio
    import json as _jj

    from app.services.ai_provider import current_ai_model
    from app.services.stock_analyzer import analyze_stock_stream
    symbol = str(c.q("symbol", "600000")).strip()
    focus = str(c.q("focus", "")).strip()
    repo_for_ai = c.request.app.state.repo


    mt_try = str(c.q("max_tokens", "")).strip()
    mt_kw = {"max_tokens": int(mt_try)} if mt_try != "" else {}

    async def _replay() -> dict:
        kinds: dict[str, int] = {}
        body: list[str] = []
        errors: list[str] = []
        meta_ok = False
        async for line in analyze_stock_stream(repo_for_ai, Path(c.dd), symbol,
                                               focus=focus, **mt_kw):
            try:
                ev = _jj.loads(line)
            except Exception:
                kinds["<非JSON>"] = kinds.get("<非JSON>", 0) + 1
                continue
            t = str(ev.get("type", "?"))
            kinds[t] = kinds.get(t, 0) + 1
            if t == "delta":
                body.append(str(ev.get("content", "")))
            elif t == "error":
                errors.append(str(ev.get("message", ""))[:300])
            elif t == "meta":
                meta_ok = True
        text = "".join(body)
        return {"symbol": symbol, "events": kinds, "meta_ok": meta_ok,
                "content_chars": len(text), "errors": errors,
                "content_head": text[:400], "content_tail": text[-200:] if len(text) > 600 else ""}

    try:
        out = _aio.run(_replay())
    except RuntimeError:                              # 已有事件循环(不该发生, 兜底)
        loop = _aio.new_event_loop()
        try:
            out = loop.run_until_complete(_replay())
        finally:
            loop.close()
    return {"task": c.task, "model": current_ai_model(), **out,
            "note": "只读: 跑的是用户端诊断的同一个函数, 不写任何状态。"}


@register("ai_truncation_stats")
def ai_truncation_stats(c: Ctx) -> dict:


    from app.services import ai_audit as _aud
    caps = [int(c) for c in str(c.q("caps", "2000,4000,4500,8000,8")).split(",") if c.strip()]
    tol = int(c.q("tolerance", 2))                 # 顶到上限允许的误差
    page = _aud.read(c.dd, limit=100000, offset=0, month=str(c.q("month", "")))
    rows = page.get("items", [])


    _since = str(c.q("since", "")).strip()
    _until = str(c.q("until", "")).strip()
    if _since:
        rows = [r for r in rows if str(r.get("ts", ""))[:10] >= _since]
    if _until:
        rows = [r for r in rows if str(r.get("ts", ""))[:10] <= _until]
    by_fn: dict[str, dict] = {}
    for r in rows:
        ct = int(r.get("completion_tokens", 0) or 0)
        fn = str(r.get("function", "") or "?")
        b = by_fn.setdefault(fn, {"calls": 0, "suspect_truncated": 0, "max_ct": 0,
                                  "zero_ct": 0, "not_ok": 0})
        b["calls"] += 1
        b["max_ct"] = max(b["max_ct"], ct)
        if ct == 0:
            b["zero_ct"] += 1
        if not r.get("ok", True):
            b["not_ok"] += 1
        if any(abs(ct - c) <= tol for c in caps) and ct > 0:
            b["suspect_truncated"] += 1
    for b in by_fn.values():
        b["suspect_rate"] = (round(b["suspect_truncated"] * 100 / b["calls"], 1)
                             if b["calls"] else 0.0)
    return {"task": c.task, "months": page.get("months", []),
            "total_rows": page.get("total", 0), "caps_checked": caps,
            "since": _since or None, "until": _until or None,
            "rows_after_filter": len(rows),
            "by_function": dict(sorted(by_fn.items(),
                                       key=lambda kv: -kv[1]["suspect_truncated"])),
            "note": ("suspect_truncated = completion_tokens 顶到某个已知 max_tokens 上限"
                     "(±tolerance) 的次数, 即疑似被思考吃光预算而截断。"
                     "仅覆盖非流式调用(流式不写审计)。")}


@register("ops_audit")
def ops_audit_read(c: Ctx) -> dict:

    from app.services import ops_audit
    return {"task": c.task, **ops_audit.read(
        c.dd, limit=int(c.q("limit", 50)), offset=int(c.q("offset", 0)),
        actor=str(c.q("actor", "")), action=str(c.q("action", "")),
        month=str(c.q("month", "")))}


@register("ai_budget")
def ai_budget_status(c: Ctx) -> dict:

    from app.services import ai_budget
    return {"task": c.task, **ai_budget.status(c.dd)}


@register("ai_pricing")
def ai_pricing(c: Ctx) -> dict:

    from app.services import ai_audit
    body_models = c.body.get("models")
    if body_models:
        return {"task": c.task, **ai_audit.set_pricing(c.dd, body_models), "updated": True}
    return {"task": c.task, **ai_audit.get_pricing(c.dd), "updated": False}


@register("ai_model")
def ai_model(c: Ctx) -> dict:

    from app import secrets_store
    from app.config import settings
    from app.services.ai_provider import current_ai_model, current_ai_provider

    model = str(c.body.get("model") or "").strip()
    if model:
        secrets_store.save({"ai_model": model})
        settings.ai_model = model
        return {"task": c.task, "model": current_ai_model(),
                "provider": current_ai_provider(), "updated": True}
    return {"task": c.task, "model": current_ai_model(),
            "provider": current_ai_provider(), "updated": False}


@register("logs")
def logs(c: Ctx) -> dict:
    from app.services import log_buffer
    n = int(c.q("limit", 40))
    kw = str(c.q("keyword", ""))
    return log_buffer.read(limit=n, offset=0, level="", keyword=kw)


@register("market_regime_history")
def market_regime_history(c: Ctx) -> dict:


    from datetime import date as _date

    from app.services.market_breadth import market_regime_series
    start = str(c.q("start", "") or "").strip()
    end = str(c.q("end", "") or "").strip()
    if not start or not end:
        raise HTTPException(status_code=400, detail="需要 start 和 end(YYYY-MM-DD)")
    try:
        d0, d1 = _date.fromisoformat(start), _date.fromisoformat(end)
    except ValueError as e:
        raise HTTPException(status_code=400,
                            detail=f"start/end 非法(需 ISO 日期): {e}") from e
    if d0 > d1:
        raise HTTPException(status_code=400, detail="start 不能晚于 end")
    if (d1 - d0).days > 90:
        raise HTTPException(status_code=400, detail="区间过长(上限90天), 分段查询")
    try:
        series = market_regime_series(c.request.app.state.repo, start, end)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    weak_days = sum(1 for r in series if r.get("regime") == "weak")
    return {"task": c.task, "start": start, "end": end, "n_days": len(series),
            "weak_days": weak_days, "series": series}


@register("probe")
def probe(c: Ctx) -> dict:


    import datetime as _dt
    out = {"task": c.task}
    syms = [s.strip() for s in str(c.q("symbols", "000001.SZ,600519.SH")).split(",") if s.strip()]
    try:
        _dq = str(c.q("date", "") or "")
        d = _dt.date.fromisoformat(_dq) if _dq else _dt.date.today()
    except (TypeError, ValueError):
        d = _dt.date.today()
    # 需求#1: fetch_minute_single → 必盈5分钟K(旧走已移除SDK恒返回空)
    try:
        from app.services import kline_sync
        mdf = kline_sync.fetch_minute_single(syms[0], d)
        out["minute_5m"] = {
            "symbol": syms[0], "date": str(d), "rows": int(mdf.height),
            "cols": mdf.columns, "sample": mdf.head(2).to_dicts(),
        }
    except Exception as e:
        out["minute_5m"] = {"error": str(e)[:200]}
    # 需求#2: provider.get_quotes_dicts → 必盈批量 ssjy_more(旧为逐只ssjy)
    try:
        from app.config import settings as _st
        from app.data_providers.registry import get_provider
        prov = get_provider(getattr(_st, "data_provider", "biying"))
        quotes = prov.get_quotes_dicts(syms) if hasattr(prov, "get_quotes_dicts") else []
        out["realtime_batch"] = {
            "requested": len(syms), "returned": len(quotes), "sample": quotes[:2],
        }
    except Exception as e:
        out["realtime_batch"] = {"error": str(e)[:200]}

    try:
        from app.config import settings as _st2
        from app.services import preferences as _pref
        from app.services.quote_service import QuoteService
        qs = getattr(c.request.app.state, "quote_service", None)
        out["realtime_diag"] = {
            "settings_data_provider": repr(getattr(_st2, "data_provider", None)),
            "env_DATA_PROVIDER": repr(os.environ.get("DATA_PROVIDER")),
            "realtime_mode": QuoteService.realtime_mode(),
            "is_realtime_allowed": QuoteService.is_realtime_allowed(),
            "pref_enabled": _pref.get_realtime_quotes_enabled(),
            "qs_running": bool(getattr(qs, "_running", False)) if qs else None,
            "qs_enabled": bool(getattr(qs, "_enabled", False)) if qs else None,
        }
    except Exception as e:
        out["realtime_diag"] = {"error": str(e)[:200]}

    try:
        from app.config import settings as _st3
        from app.data_providers.registry import get_provider
        prov = get_provider(getattr(_st3, "data_provider", "biying"))
        idx = prov.get_realtime_quotes(["000001.SH"], "index") if hasattr(prov, "get_realtime_quotes") else []
        stk = prov.get_realtime_quotes(["000001.SZ"], "stock") if hasattr(prov, "get_realtime_quotes") else []
        out["index_vs_stock"] = {
            "index_000001SH": (idx[0].get("last_price") if idx else None),
            "stock_000001SZ": (stk[0].get("last_price") if stk else None),
        }

        if idx:
            out["index_diag_source"] = {
                k: idx[0].get(k) for k in ("last_price", "prev_close", "change_pct", "source")
            }
        try:
            qs2 = getattr(c.request.app.state, "quote_service", None)
            if qs2:
                cdf = qs2.get_index_quotes(["000001.SH"])
                out["index_diag_cache"] = cdf.to_dicts()[0] if not cdf.is_empty() else "空缓存"
        except Exception as _ce:
            out["index_diag_cache"] = {"error": str(_ce)[:150]}
    except Exception as e:
        out["index_vs_stock"] = {"error": str(e)[:200]}
    # 日K并发提速验证: 实拉N只近7日日K计时(串行~N×0.2s, 8并发应快数倍)
    try:
        import time as _t
        from datetime import datetime as _dt
        from datetime import timedelta as _td

        from app.config import settings as _st4
        from app.data_providers.registry import get_provider
        prov2 = get_provider(getattr(_st4, "data_provider", "biying"))
        tsyms = [s.strip() for s in str(c.q("daily_syms", "")).split(",") if s.strip()]
        if not tsyms:
            tsyms = ["%06d.SZ" % i for i in range(1, 31)]
        _t0 = _t.perf_counter()
        ddf = prov2.get_daily(tsyms, _dt.now() - _td(days=7), _dt.now(), "stock")
        _el = _t.perf_counter() - _t0
        out["daily_timing"] = {
            "requested": len(tsyms), "rows": int(ddf.height),
            "elapsed_s": round(_el, 2),
            "rate_per_min": round(len(tsyms) / _el * 60) if _el > 0 else None,
        }
    except Exception as e:
        out["daily_timing"] = {"error": str(e)[:200]}
    # 全市场实时快照 ssjy/all 格式核验(item6: 市场看板breadth数据源)
    try:
        from app.config import settings as _st5
        from app.data_providers.biying_provider import BIYING_ALL_BASE
        from app.data_providers.biying_provider import _http_get_json as _hgj
        from app.data_providers.registry import get_provider
        prov3 = get_provider(getattr(_st5, "data_provider", "biying"))
        snap = prov3.get_market_snapshot() if hasattr(prov3, "get_market_snapshot") else []
        up = sum(1 for q in snap if ((q.get("ext") or {}).get("change_pct") or 0) > 0)
        down = sum(1 for q in snap if ((q.get("ext") or {}).get("change_pct") or 0) < 0)
        raw_sample = None
        lic = getattr(prov3, "license", "")
        if lic:
            try:
                raw = _hgj(f"{BIYING_ALL_BASE}/hsrl/ssjy/all/{lic}", timeout=30)
                if isinstance(raw, list):
                    raw_sample = {"envelope": "list", "len": len(raw),
                                  "row0": raw[0] if raw and isinstance(raw[0], dict) else None}
                elif isinstance(raw, dict):
                    raw_sample = {"envelope": "dict", "keys": list(raw.keys())[:12]}
            except Exception as _re:
                raw_sample = {"error": str(_re)[:160]}
        out["market_snapshot"] = {
            "normalized_count": len(snap), "up": up, "down": down,
            "sample": snap[:2], "raw": raw_sample,
        }
    except Exception as e:
        out["market_snapshot"] = {"error": str(e)[:200]}
    # overview breadth 端到端核验(item6: 确认全市场快照真覆盖进看板, 非"2涨2跌")
    try:
        from app.services.market_overview_builder import build_market_overview
        ov = build_market_overview(
            c.request.app.state.repo,
            getattr(c.request.app.state, "quote_service", None),
            getattr(c.request.app.state, "depth_service", None),
        )
        b = ov.get("breadth", {})
        lim = ov.get("limit", {})
        out["overview_breadth"] = {
            "as_of": ov.get("as_of"), "source": b.get("source"),
            "total": b.get("total"), "up": b.get("up"), "down": b.get("down"),
            "limit_up": lim.get("limit_up"), "limit_down": lim.get("limit_down"),
        }
    except Exception as e:
        out["overview_breadth"] = {"error": str(e)[:200]}
    # 涨停股池 ztgc 格式核验(item2: 连板梯队+连板概率数据源)
    try:
        from app.config import settings as _st6
        from app.data_providers.biying_provider import BIYING_BASE as _BB
        from app.data_providers.biying_provider import _http_get_json as _hg
        from app.data_providers.registry import get_provider
        prov4 = get_provider(getattr(_st6, "data_provider", "biying"))
        _zd = str(c.q("ztgc_date", "") or str(d))
        pool = prov4.get_limit_up_pool(_zd) if hasattr(prov4, "get_limit_up_pool") else []
        lic = getattr(prov4, "license", "")
        raw0 = None
        if lic:
            try:
                raw = _hg(f"{_BB}/hslt/ztgc/{_zd}/{lic}", timeout=15)
                if isinstance(raw, list) and raw:
                    raw0 = {"envelope": "list", "len": len(raw), "row0": raw[0]}
                elif isinstance(raw, dict):
                    raw0 = {"envelope": "dict", "keys": list(raw.keys())[:12]}
                else:
                    raw0 = {"envelope": type(raw).__name__, "len": len(raw) if hasattr(raw, "__len__") else None}
            except Exception as _ze:
                raw0 = {"error": str(_ze)[:160]}
        from collections import Counter as _C
        board_dist = dict(_C(p.get("boards", 0) for p in pool))
        out["ztgc"] = {
            "date": _zd, "count": len(pool),
            "board_distribution": board_dist,
            "sample": pool[:3], "raw": raw0,
        }
    except Exception as e:
        out["ztgc"] = {"error": str(e)[:200]}
    # 基金数据源核验(Task4: ETF/LOF/商品基金): 真端点前缀 /hjstock/
    #   基金列表 /hjstock/list  | ETF列表 /hjstock/etf/list  | 实时 /hjstock/real/time
    #   日K: 测 hsstock/history 对ETF码是否通用(ETF场内交易, 6位码)
    try:
        import json as _j
        import urllib.request as _u

        from app.config import settings as _st7
        from app.data_providers.biying_provider import BIYING_BASE as _B
        _lic = getattr(_st7, "biying_license", "")

        def _pg(url):
            try:
                req = _u.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with _u.urlopen(req, timeout=12) as r:
                    return r.read().decode("utf-8")
            except Exception as _e:
                return "ERR:" + str(_e)[:60]

        def _try_json(txt):
            try:
                return _j.loads(txt)
            except Exception:
                return None

        fund = {}
        if _lic:
            # 1) 基金列表(全部基金, 期望是 ETF/LOF/商品 的超集)
            lst = _pg(f"{_B}/hjstock/list/{_lic}")
            arr = _try_json(lst)
            if isinstance(arr, list):
                fund["list_count"] = len(arr)
                fund["list_sample"] = arr[:4]

                seg = {"etf_5x": 0, "etf_15x": 0, "lof_16x": 0, "lof_50x": 0, "gold_518": 0, "other": 0}
                lof_samples = []
                for it in arr:
                    if not isinstance(it, dict):
                        continue
                    dm = str(it.get("dm") or it.get("code") or it.get("symbol") or "")
                    c = dm.split(".")[0]
                    if c.startswith("518"):
                        seg["gold_518"] += 1
                    elif c.startswith("16"):
                        seg["lof_16x"] += 1
                        if len(lof_samples) < 3:
                            lof_samples.append(it)
                    elif c.startswith("50"):
                        seg["lof_50x"] += 1
                    elif c.startswith("15"):
                        seg["etf_15x"] += 1
                    elif c.startswith("5"):
                        seg["etf_5x"] += 1
                    else:
                        seg["other"] += 1
                fund["list_segments"] = seg
                fund["lof_samples"] = lof_samples
            else:
                fund["list_raw"] = lst[:200]
            # 2) ETF列表
            etfl = _pg(f"{_B}/hjstock/etf/list/{_lic}")
            earr = _try_json(etfl)
            if isinstance(earr, list):
                fund["etf_count"] = len(earr)
                fund["etf_sample"] = earr[:4]
                # 取一只ETF, 试实时 + 日K(日K用完整 /hsstock/history/{sym}/{level}/{fq}/{lic}?st=&et=)
                e0 = earr[0] if earr else None
                code = None
                if isinstance(e0, dict):
                    code = e0.get("dm") or e0.get("code") or e0.get("symbol")
                if code:
                    fund["etf_probe_code"] = code
                    fund["etf_rt_hjstock"] = _pg(f"{_B}/hjstock/real/time/{code}/{_lic}")[:200]
                    # 日K: code 可能已带后缀; 不带则按 5->SH/1->SZ 补(与 _biying_symbol 一致)
                    sym = code
                    if "." not in sym:
                        cc = sym.zfill(6)
                        sym = f"{cc}.SH" if cc[:1] in ("5", "6") else (f"{cc}.BJ" if cc[:1] in ("8", "4", "9") else f"{cc}.SZ")
                    from datetime import datetime as _dt
                    from datetime import timedelta as _td
                    _et = _dt.now().strftime("%Y%m%d")
                    _st = (_dt.now() - _td(days=30)).strftime("%Y%m%d")
                    fund["etf_dayk_hsstock"] = _pg(
                        f"{_B}/hsstock/history/{sym}/d/n/{_lic}?st={_st}&et={_et}&lt=100"
                    )[:250]
            else:
                fund["etf_raw"] = etfl[:200]
        out["fund_probe"] = fund
    except Exception as e:
        out["fund_probe"] = {"error": str(e)[:200]}
    # 指数列表核验(A1: /hsindex/list 通过 provider.get_index_instruments)
    try:
        from app.config import settings as _st8
        from app.data_providers.registry import get_provider as _gp8
        _prov8 = _gp8(getattr(_st8, "data_provider", "biying"))
        _idf = _prov8.get_index_instruments() if hasattr(_prov8, "get_index_instruments") else None
        if _idf is not None and not _idf.is_empty():
            out["index_list_probe"] = {
                "count": _idf.height,
                "cols": _idf.columns,
                "sample": _idf.head(4).to_dicts(),
            }
        else:
            out["index_list_probe"] = {"count": 0, "note": "get_index_instruments 返回空(端点/格式问题?)"}
    except Exception as e:
        out["index_list_probe"] = {"error": str(e)[:200]}


    try:
        from app.services.screener import ScreenerService as _SS
        _svc = _SS(c.request.app.state.repo)
        _as_of = _svc.latest_date()
        _mdf = _svc._load_enriched_for_date(_as_of) if _as_of else None
        if _mdf is None or _mdf.is_empty():
            out["market_snapshot_probe"] = {"as_of": str(_as_of) if _as_of else None, "empty": True}
        else:
            _watch = ["symbol", "name", "turnover_rate", "vol_ratio_5d",
                      "total_shares", "float_shares", "consecutive_limit_ups"]
            _present = [c for c in _watch if c in _mdf.columns]
            _missing = [c for c in _watch if c not in _mdf.columns]
            _null_rate = {c: round(_mdf[c].null_count() / _mdf.height, 3) for c in _present}
            out["market_snapshot_probe"] = {
                "as_of": str(_as_of), "rows": _mdf.height,
                "present_cols": _present, "missing_cols": _missing,
                "null_rate": _null_rate, "sample": _mdf.head(2).select(_present).to_dicts(),
            }
    except Exception as e:
        out["market_snapshot_probe"] = {"error": str(e)[:200]}


    try:
        from app.config import settings as _st9
        from app.data_providers.registry import get_provider as _gp9
        _prov9 = _gp9(getattr(_st9, "data_provider", "biying"))
        _fsym = str(c.q("fin_symbol", "600000.SH"))
        _fin_probe: dict = {}
        for _tbl in ("metrics", "income", "balance_sheet", "cash_flow"):
            try:
                _rows = _prov9.get_financials(_fsym, _tbl) if hasattr(_prov9, "get_financials") else []
                _fin_probe[_tbl] = {"count": len(_rows), "latest_raw": _rows[0] if _rows else None}
            except Exception as _fe:
                _fin_probe[_tbl] = {"error": str(_fe)[:160]}
        out["financials_probe"] = {"symbol": _fsym, "tables": _fin_probe}
    except Exception as e:
        out["financials_probe"] = {"error": str(e)[:200]}


    try:
        import urllib.request as _u2

        from app.config import settings as _st10
        from app.data_providers.biying_provider import BIYING_BASE as _BB10
        from app.data_providers.registry import get_provider as _gp10
        _prov10 = _gp10(getattr(_st10, "data_provider", "biying"))
        _lic10 = getattr(_prov10, "license", "")
        _raw_fin = {}
        if _lic10:
            _plain10 = str(c.q("fin_symbol", "600000.SH")).split(".")[0]
            for _ep in ("lrb", "zcfzb", "xjllb"):
                try:
                    _req = _u2.Request(
                        f"{_BB10}/hscp/{_ep}/{_plain10}/{_lic10}",
                        headers={"User-Agent": "Mozilla/5.0"})
                    with _u2.urlopen(_req, timeout=12) as _r10:
                        _raw_fin[_ep] = _r10.read().decode("utf-8", errors="replace")[:500]
                except Exception as _e10:
                    _raw_fin[_ep] = f"ERR:{str(_e10)[:200]}"
        out["financials_raw_probe"] = {"symbol": _plain10 if _lic10 else None, "raw": _raw_fin}
    except Exception as e:
        out["financials_raw_probe"] = {"error": str(e)[:200]}
    return out
