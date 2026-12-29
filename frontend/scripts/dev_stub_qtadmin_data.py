'用户管理页(`/api/qtadmin/users|access_log|banned_ips|.../reset_password`)的'
from __future__ import annotations

_FOLLOW_MODEL_IDS = [f"demo-model-{i}" for i in range(1, 5)]

USERS: list[dict] = [
    {
        "username": "qingshan_bugai", "nickname": "青山不改", "created_at": 1783920000,
        "banned": False, "register_ip": "203.0.113.41",
        "last_login_at": 1789180320, "last_login_ip": "203.0.113.41",
        "last_login_ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "login_history": [
            {"ts": "2026-08-30 09:02:11", "ip": "203.0.113.41", "ua": "Chrome/126 Windows"},
            {"ts": "2026-09-08 09:12:00", "ip": "203.0.113.41", "ua": "Chrome/126 Windows"},
        ],
        "_follow_model": _FOLLOW_MODEL_IDS[0], "_account_id": "acc_stub_1",
    },
    {
        "username": "dabanxiaoxuesheng", "nickname": "打板小学生", "created_at": 1778640000,
        "banned": False, "register_ip": "203.0.113.58",
        "last_login_at": 1789163280, "last_login_ip": "203.0.113.58",
        "last_login_ua": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148 Safari/604.1",
        "login_history": [{"ts": "2026-09-08 11:48:00", "ip": "203.0.113.58", "ua": "Safari/18 iPhone"}],
        "_follow_model": _FOLLOW_MODEL_IDS[1], "_account_id": "acc_stub_2",
    },
    {
        "username": "hongtia_shanxia", "nickname": "红塌山下", "created_at": 1775840000,
        "banned": False, "register_ip": "198.51.100.31",
        "last_login_at": 1789108500, "last_login_ip": "198.51.100.31",
        "last_login_ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/125.0.0.0 Safari/537.36",
        "login_history": [{"ts": "2026-09-07 20:05:00", "ip": "198.51.100.31", "ua": "Chrome/125 macOS"}],
        "_follow_model": _FOLLOW_MODEL_IDS[2], "_account_id": "acc_stub_3",
    },
    {
        "username": "kanpan_laoli", "nickname": "看盘老李", "created_at": 1771200000,
        "banned": True, "register_ip": "203.0.113.19",
        "last_login_at": 1788800400, "last_login_ip": "203.0.113.19",
        "last_login_ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/126.0.0.0 Safari/537.36",
        "login_history": [{"ts": "2026-09-04 08:20:00", "ip": "203.0.113.19", "ua": "Chrome/126 Windows"}],
        "_follow_model": _FOLLOW_MODEL_IDS[0], "_account_id": "acc_stub_4",
    },
    {
        "username": "weiguan_qunzhong", "nickname": "围观群众", "created_at": 1786800000,
        "banned": False, "register_ip": "192.0.2.88", "last_login_at": 0, "last_login_ip": "",
        "last_login_ua": "", "login_history": [],
        "_follow_model": "", "_account_id": "",
    },
    {
        "username": "xinshou_qiude", "nickname": "新手求带", "created_at": 0,
        "banned": False, "register_ip": "198.51.100.152", "last_login_at": 0, "last_login_ip": "",
        "last_login_ua": "", "login_history": [],
        "_follow_model": "", "_account_id": "",
    },
    {
        "username": "changxian_zhuyi", "nickname": "长线主义者", "created_at": 1768000000,
        "banned": False, "register_ip": "203.0.113.104",
        "last_login_at": 1789095300, "last_login_ip": "203.0.113.104",
        "last_login_ua": "Mozilla/5.0 (Linux; Android 14; Pixel 8) Chrome/126.0.0.0 Mobile Safari/537.36",
        "login_history": [
            {"ts": "2026-09-01 10:44:00", "ip": "203.0.113.104", "ua": "Chrome/126 Android"},
            {"ts": "2026-09-07 09:55:00", "ip": "198.51.100.90", "ua": "Chrome/126 Android"},
        ],
        "_follow_model": _FOLLOW_MODEL_IDS[3], "_account_id": "acc_stub_5",
    },
]

# 两个"今日新注册"样本, created_at 在加载时按运行时的今天动态填 —— 硬编码的
# unix 秒放几天就过期了, 桩数据不该有"过几天就跟文案对不上"这种隐藏保质期。


def _fill_today(users: list[dict]) -> list[dict]:
    import time
    now = int(time.time())
    today_start = now - (now % 86400)
    for u in users:
        if u["username"] in ("weiguan_qunzhong", "xinshou_qiude"):
            u["created_at"] = today_start + (3600 if u["username"] == "weiguan_qunzhong" else 7200)
    return users


_LOG_ROWS = [
    # (时间, IP, 路径, 状态, 用户) —— 已按时间倒序(最新在前), 与真实后端约定一致
    ("2026-09-08 14:02:10", "203.0.113.41", "/api/front/account", 200, "qingshan_bugai"),
    ("2026-09-08 13:58:03", "203.0.113.58", "/api/front/models", 200, "dabanxiaoxuesheng"),
    ("2026-09-08 13:55:41", "198.51.100.66", "/api/auth/login", 401, ""),
    ("2026-09-08 13:55:22", "198.51.100.66", "/api/auth/login", 401, ""),
    ("2026-09-08 13:55:10", "198.51.100.66", "/api/auth/login", 401, ""),
    ("2026-09-08 13:54:58", "198.51.100.66", "/api/auth/login", 401, ""),
    ("2026-09-08 13:54:40", "198.51.100.66", "/api/auth/login", 401, ""),
    ("2026-09-08 12:30:15", "203.0.113.104", "/api/front/follow", 200, "changxian_zhuyi"),
    ("2026-09-07 22:14:20", "192.0.2.140", "/wp-admin/setup.php", 404, ""),
    ("2026-09-07 22:14:08", "192.0.2.140", "/.env", 404, ""),
    ("2026-09-07 22:13:55", "192.0.2.140", "/api/admin/config", 404, ""),
    ("2026-09-07 20:05:30", "203.0.113.19", "/api/front/account", 200, "kanpan_laoli"),
    ("2026-09-07 18:40:02", "203.0.113.41", "/api/quant/models", 200, "qingshan_bugai"),
    ("2026-09-07 16:12:47", "198.51.100.31", "/api/front/orders", 500, "hongtia_shanxia"),
]
ACCESS_LOG: list[dict] = [
    {"ts": ts, "ip": ip, "ua": "Chrome/126", "method": "GET", "path": path, "status": status, "username": user}
    for ts, ip, path, status, user in _LOG_ROWS
]

BANNED_IPS: list[dict] = [
    {"ip": "198.51.100.66", "reason": "反扫描: 60s内30次401/404(路径探测/爆破特征)", "banned_at": "2026-09-08 13:55:10", "until": 1789267200},
    {"ip": "192.0.2.140", "reason": "反扫描: 60s内30次401/404(路径探测/爆破特征)", "banned_at": "2026-09-07 22:14:03", "until": 1789200000},
    {"ip": "203.0.113.233", "reason": "手动封禁: 客服反馈疑似恶意刷单探测", "banned_at": "2026-09-05 16:30:00", "until": 0},
]


def get_users() -> dict:
    items = [
        {
            "username": u["username"], "nickname": u["nickname"], "created_at": u["created_at"],
            "banned": u["banned"], "register_ip": u["register_ip"],
            "last_login_at": u["last_login_at"], "last_login_ip": u["last_login_ip"],
            "last_login_ua": u["last_login_ua"], "login_history": u["login_history"],
            "following_model": u["_follow_model"],
            "followed_at": "2026-08-01T00:00:00" if u["_follow_model"] else "",
            "account": _fake_account(u) if u["_follow_model"] else None,
        }
        for u in _fill_today(USERS)
    ]
    return {"items": items, "total": len(items)}


def _fake_account(u: dict) -> dict:
    # 盈亏有正有负——这正是这次要修的后端 bug(批量取价前恒为0)在正式版修好之后
    # 应该长的样子; 桩本来就不走真实 snapshot(), 直接给出编好的、有涨有跌的数字。
    seed = sum(ord(c) for c in u["username"]) % 5
    pnl = [3842.0, -1205.0, 9260.0, -430.0, 1180.0][seed]
    asset = 80000.0 + seed * 15000.0
    return {"total_asset": asset, "cash": asset * 0.4, "positions": 2 + seed % 3, "total_pnl": pnl}


def get_access_log(limit: int, offset: int, ip: str, username: str, status: str, path_kw: str) -> dict:
    rows = ACCESS_LOG
    if ip:
        rows = [r for r in rows if r["ip"] == ip]
    if username:
        rows = [r for r in rows if r["username"] == username]
    if path_kw:
        rows = [r for r in rows if path_kw in r["path"]]
    if status:
        if status == "2xx":
            rows = [r for r in rows if 200 <= r["status"] < 300]
        elif status == "4xx":
            rows = [r for r in rows if 400 <= r["status"] < 500]
        elif status == "5xx":
            rows = [r for r in rows if 500 <= r["status"] < 600]
        elif status.isdigit():
            rows = [r for r in rows if r["status"] == int(status)]
    total = len(rows)
    return {"items": rows[offset:offset + limit], "total": total}


def get_banned_ips() -> dict:
    return {"items": list(BANNED_IPS)}


def reset_password_response(body: dict) -> dict:
    """契约同 `frontend_users.set_password()`: 自定义密码不回显, 随机才回显明文。"""
    new_pw = (body or {}).get("new_password")
    if new_pw:
        if len(new_pw) < 6:
            return {"status": "error", "reason": "密码至少 6 位"}
        return {"status": "ok", "password": "", "generated": False}
    return {"status": "ok", "password": "Xk9mPq2Tzr", "generated": True}
