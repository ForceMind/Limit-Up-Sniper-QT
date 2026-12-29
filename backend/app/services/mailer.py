"""邮件通知 —— 移植旧平台 quant/notifier.py(用户报: 未迁移)。

SMTP 配置存 secrets_store(设置页图形化配置); 交易事件通知带去重;
供模型运行器(交割通知)与告警使用。
"""
from __future__ import annotations

import json
import logging
import smtplib
import threading
from email.header import Header
from email.mime.text import MIMEText
from pathlib import Path

logger = logging.getLogger(__name__)
_lock = threading.Lock()


def _cfg() -> dict:
    from app import secrets_store
    d = secrets_store.load()
    return {
        "smtp_server": str(d.get("smtp_server") or ""),
        "smtp_port": int(d.get("smtp_port") or 465),
        "smtp_user": str(d.get("smtp_user") or ""),
        "smtp_password": str(d.get("smtp_password") or ""),
        "mail_to": str(d.get("mail_to") or d.get("smtp_user") or ""),
        "enabled": bool(d.get("mail_enabled", False)),
    }


def configured() -> bool:
    c = _cfg()
    return bool(c["smtp_server"] and c["smtp_user"] and c["smtp_password"])


def send_email(subject: str, body: str) -> dict:
    c = _cfg()
    if not configured():
        return {"status": "error", "reason": "SMTP 未配置(设置页→通知)"}
    try:
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = Header(subject, "utf-8")
        msg["From"] = c["smtp_user"]
        msg["To"] = c["mail_to"]
        cls = smtplib.SMTP_SSL if c["smtp_port"] == 465 else smtplib.SMTP
        with cls(c["smtp_server"], c["smtp_port"], timeout=20) as s:
            if c["smtp_port"] != 465:
                s.starttls()
            s.login(c["smtp_user"], c["smtp_password"])
            s.sendmail(c["smtp_user"], [c["mail_to"]], msg.as_string())
        return {"status": "ok"}
    except Exception as e:
        logger.warning("send_email 发送失败: %s", e)
        return {"status": "error", "reason": str(e)[:200]}


def notify_alerts(data_dir, events: list[dict]) -> dict:
    """监控告警邮件(汇总一封; 去重: 同规则+同标的当日只发一次)。enabled 才发。"""
    from datetime import date
    c = _cfg()
    if not (c["enabled"] and configured()) or not events:
        return {"status": "skipped"}
    today = date.today().isoformat()
    p = Path(data_dir) / "mail_state.json"
    with _lock:
        state = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        seen = set(state.get("sent", []))
        new = [ev for ev in events
               if f"alert|{today}|{ev.get('rule_id')}|{ev.get('symbol')}" not in seen]
        if not new:
            return {"status": "dup"}
        lines = [f"[{ev.get('type', '')}] {ev.get('name') or ev.get('symbol')} "
                 f"@{ev.get('price', '')} — {ev.get('message', '')}"
                 for ev in new[:30]]
        if len(new) > 30:
            lines.append(f"… 另有 {len(new) - 30} 条(见后台告警记录)")
        r = send_email(f"[涨停狙击手] 监控告警 {len(new)} 条", "\n".join(lines))
        if r.get("status") == "ok":
            seen.update(f"alert|{today}|{ev.get('rule_id')}|{ev.get('symbol')}" for ev in new)
            state["sent"] = list(seen)[-2000:]
            p.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        return r


def notify_trades(data_dir, model_name: str, actions: list[dict]) -> dict:
    """模型交割通知(去重: data/mail_state.json)。enabled 才发。"""
    c = _cfg()
    if not (c["enabled"] and configured()) or not actions:
        return {"status": "skipped"}
    p = Path(data_dir) / "mail_state.json"
    with _lock:
        state = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        seen = set(state.get("sent", []))
        new = [a for a in actions
               if f"{model_name}|{a.get('date')}|{a.get('side')}|{a.get('code')}" not in seen]
        if not new:
            return {"status": "dup"}
        lines = [f"{a.get('side')}: {a.get('name') or a.get('code')} {a.get('qty')}股 @{a.get('price')} — {a.get('reason','')}"
                 for a in new]
        r = send_email(f"[涨停狙击手] {model_name} 今日交割 {len(new)} 笔",
                       f"模型「{model_name}」交割:\n\n" + "\n".join(lines))
        if r.get("status") == "ok":
            seen.update(f"{model_name}|{a.get('date')}|{a.get('side')}|{a.get('code')}" for a in new)
            state["sent"] = list(seen)[-2000:]
            p.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        return r
