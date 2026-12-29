#!/usr/bin/env python3
'N1 一次性回填: 从现有 NN 模型抽出 Network/Strategy 落盘(影子库)'
from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.services import nn_registry as R

FIX = (pathlib.Path(__file__).resolve().parents[1] / "tests" / "fixtures"
       / "nn_domain_v1" / "legacy_models.json")


def from_fixtures() -> tuple[list[dict], dict[str, str]]:
    fx = json.loads(FIX.read_text(encoding="utf-8"))
    status = {nid: n["status"] for nid, n in fx["expected_networks"].items()}
    return fx["models"], status


def from_model_store(data_dir: str) -> tuple[list[dict], dict[str, str]]:
    '从真实 ModelStore 读 NN 模型并摊平成抽取所需的字段'
    from app.services.quant_models import ModelStore
    st = ModelStore(data_dir)
    return flatten_models([_as_dict(m) for m in st.list()]), {}


def _as_dict(m) -> dict:
    """QuantModel → 与 export_model 同形的 dict(好让两条路走同一个摊平函数)。"""
    g = getattr(m, "genome", None)
    return {
        "id": m.id,
        "initial_capital": getattr(m, "initial_capital", None),
        "artifact_digests": getattr(m, "artifact_digests", None) or {},
        "genome": {
            "params": dict(getattr(g, "params", {}) or {}),
            "position_sizing": getattr(g, "position_sizing", None),
            "holding_days": getattr(g, "holding_days", None),
            "max_positions": getattr(g, "max_positions", None),
            "max_exposure_pct": getattr(g, "max_exposure_pct", None),
            "stop_loss": getattr(g, "stop_loss", None),
        },
    }


GENOME_TOP_FIELDS = ("position_sizing", "holding_days", "max_positions",
                     "max_exposure_pct", "stop_loss")


def flatten_models(models: list[dict]) -> list[dict]:
    '把 export_model 形状的模型摊平成抽取所需的扁平字段'
    out: list[dict] = []
    for m in models:
        g = m.get("genome") or {}
        params = dict(g.get("params") or {})
        if params.get("model_kind") != "bar_nn_portfolio":
            continue
        mid = m.get("id")
        missing = [k for k in GENOME_TOP_FIELDS
                   if k != "stop_loss" and g.get(k) is None]
        if missing:
            raise ValueError(
                f"模型 {mid} 的 genome 缺少语义字段 {missing} —— 拒绝猜默认值"
                "(仓位语义/持仓天数猜错 = 交易行为变了, 且不会报错)")
        digests = m.get("artifact_digests") or {}
        sha = digests.get("bar_nn_weights.npz")
        out.append({
            "id": mid,
            "artifact_sha": sha,

            "in_rank": params.get("in_rank"),
            "out_rank": params.get("out_rank"),
            "buy_gate": params.get("buy_gate"),
            # 下面这些住在 genome 顶层, 不在 params
            "position_sizing": g["position_sizing"],
            "holding_days": g["holding_days"],
            "max_positions": g["max_positions"],
            "max_exposure_pct": g["max_exposure_pct"],
            "stop_loss": g.get("stop_loss"),
            "initial_capital": m.get("initial_capital"),
        })
    return out


def _build_parser() -> argparse.ArgumentParser:
    """参数表单独成函数, 好让测试拿到**真实注册结果**做判据。

    (测试若去扫源码文本, 注释里出现的 `--xxx` 就能骗过它 —— 本仓的假棘轮
    形态之一。拿 parser 对象比对才是硬判据。)
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--models-from", default="",
                    help="真实 data 目录(读 ModelStore); 不给则用 fixtures")
    ap.add_argument("--models-json", default="",
                    help="export_all_models 的产物 json(远程运维取的真数据)")
    ap.add_argument("--out", default="", help="影子库落盘目录")
    ap.add_argument("--write", action="store_true", help="真的落盘(默认只打印)")
    return ap


def main() -> int:
    args = _build_parser().parse_args()

    if args.models_json:
        raw = json.loads(pathlib.Path(args.models_json).read_text(encoding="utf-8"))
        models = flatten_models(raw.get("models") or raw.get("items") or [])
        status = {}
        src = f"export_all_models({pathlib.Path(args.models_json).name})"
    elif args.models_from:
        models, status = from_model_store(args.models_from)
        src = f"ModelStore({args.models_from})"
    else:
        models, status = from_fixtures()
        src = f"fixtures({FIX.name})"

    if not models:
        print(f"[回填] {src} 里没有 bar_nn_portfolio 模型, 无事可做")
        return 0

    nets, sts, binds = R.extract_from_legacy(models, network_status=status)

    print(f"[回填] 来源: {src}, {len(models)} 个模型")
    print(f"[回填] 抽出 {len(nets)} 张 Network / {len(sts)} 个 Strategy")
    for n in nets.values():
        runs = [m for m, b in binds.items() if b["network_id"] == n.id]
        print(f"  网络 {n.display_id}  status={n.status:12s} runs={len(runs)}")
    for s in sts.values():
        runs = [m for m, b in binds.items() if b["strategy_id"] == s.id]
        print(f"  策略 {s.id}  in{s.params['in_rank']}/out{s.params['out_rank']} "
              f"{s.position_sizing:8s} maxpos={s.max_positions:<3d} "
              f"gate={s.params['buy_gate']:6s} runs={len(runs)}")

    # 物化留痕: 哪些模型的哪些字段是被补上的(契约 §7 要求标注)
    for m in models:
        mat = R.materialized_fields(m)
        if mat:
            print(f"  ⚠️ 物化 {m['id']}: {mat}(原为 None, 靠代码常量兜底)")

    if not args.write:
        print("[回填] 干跑结束(加 --write 才落盘)")
        return 0

    if not args.out:
        print("[回填] --write 必须同时给 --out(不猜落盘位置)", file=sys.stderr)
        return 2

    nstore, sstore = R.NetworkStore(args.out), R.StrategyStore(args.out)
    for n in nets.values():
        nstore.save(n)
    for s in sts.values():
        sstore.save(s)
    # 落盘后立刻验引用完整性 —— 写完不验等于不知道写对没写对
    for mid, b in binds.items():
        try:
            R.check_run_refs(b, nstore, sstore)
        except ValueError as e:
            print(f"[回填] ✗ {mid} 引用校验失败: {e}", file=sys.stderr)
            return 1
    print(f"[回填] 已落盘到 {args.out}, {len(binds)} 条 Run 归属引用校验全部通过")
    print("[回填] ⚠️ 这是影子库, 没有任何生产代码读它(N1 定义)。回滚 = 删目录。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
