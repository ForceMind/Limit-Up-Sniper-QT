'DeepSeek 峰谷时段判定(**唯一真源**, 计价与调度让路共用)'
from __future__ import annotations

from datetime import datetime


def parse_windows(spec: str) -> list[tuple[int, int]]:

    out: list[tuple[int, int]] = []
    for seg in (spec or "").split(","):
        seg = seg.strip()
        if not seg or "-" not in seg:
            continue
        try:
            a, b = seg.split("-", 1)
            h1, m1 = a.strip().split(":")
            h2, m2 = b.strip().split(":")
            lo, hi = int(h1) * 60 + int(m1), int(h2) * 60 + int(m2)
            if 0 <= lo < hi <= 24 * 60:
                out.append((lo, hi))
        except (ValueError, AttributeError):
            continue
    return out


def enabled() -> bool:

    from app.services.preferences import get_ai_cost_settings
    v = get_ai_cost_settings()["values"].get("ai_peak_pricing")
    return True if v is None else bool(v)


def current_spec() -> str:
    from app.services.preferences import get_ai_cost_settings
    return str(get_ai_cost_settings()["values"].get("ai_peak_windows") or "")


def is_peak(at: datetime | None = None, spec: str | None = None) -> bool:
    '`at`(北京时间, 缺省=现在)是否落在高峰窗内'
    if not enabled():
        return False           # 总开关关 = 全天按空闲/基准价, 不分档
    if at is None:
        from app.services.trade_calendar import cn_now
        at = cn_now()
    if at.weekday() >= 5:      # 5=周六, 6=周日: 周末统一低谷价, 不分峰谷
        return False
    wins = parse_windows(current_spec() if spec is None else spec)
    if not wins:
        return False
    cur = at.hour * 60 + at.minute
    return any(lo <= cur < hi for lo, hi in wins)


def tier(at: datetime | None = None, spec: str | None = None) -> str:
    '计价档位名: "peak" / "off" / "flat"(总开关关闭 = 该供应商不分峰谷)'
    if not enabled():
        return "flat"
    return "peak" if is_peak(at, spec) else "off"
