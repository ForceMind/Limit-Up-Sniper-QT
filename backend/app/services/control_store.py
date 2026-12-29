'控制面存储(SQLite)'
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)


_conns: dict[str, sqlite3.Connection] = {}
_lock = threading.Lock()


_enabled: dict[str, bool | float] = {}


_RETRY_BACKOFF_SECONDS = 300.0

# 回填时等单个账户锁的上限(秒)。正常交易只持锁几毫秒(一次读盘+一次落盘), 等这么久
# 说明该账户被长事务占着 —— 跳过它继续别的账户, 回填是可重跑的管理任务, 绝不能
# 反过来把交易路径卡死。
_ACCOUNT_LOCK_TIMEOUT_S = 5.0


_FOLLOW_LOCK_TIMEOUT_S = 5.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    side TEXT NOT NULL,
    code TEXT NOT NULL,
    name TEXT,
    price REAL NOT NULL,
    qty INTEGER NOT NULL,
    amount REAL,
    fee REAL,
    realized_pnl REAL,
    reason TEXT,
    source_action_id TEXT,
    meta_json TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_trades_action
    ON trades(account_id, source_action_id) WHERE source_action_id IS NOT NULL AND source_action_id != '';
CREATE INDEX IF NOT EXISTS ix_trades_acc_date ON trades(account_id, trade_date);

CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    action_date TEXT,
    side TEXT,
    code TEXT,
    price REAL,
    qty INTEGER,
    payload_json TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_outbox_action ON outbox(model_id, action_id);

CREATE TABLE IF NOT EXISTS run_markers (
    model_id TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (model_id, trade_date)
);

CREATE TABLE IF NOT EXISTS follows (
    username TEXT PRIMARY KEY,
    model_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    followed_at TEXT,
    start_ledger_idx INTEGER DEFAULT 0,
    consumed_ledger_idx INTEGER DEFAULT 0,
    payload_json TEXT,
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    cash REAL NOT NULL,
    initial_cash REAL NOT NULL,
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS positions (
    account_id TEXT NOT NULL,
    code TEXT NOT NULL,
    qty INTEGER NOT NULL,
    available_qty INTEGER NOT NULL,
    cost_amount REAL,
    entry_date TEXT,
    name TEXT,
    updated_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (account_id, code)
);


CREATE TABLE IF NOT EXISTS task_slots (
    slot TEXT PRIMARY KEY,
    holder TEXT NOT NULL,            -- '<role>:<pid>:<task_id>' 便于诊断谁占着
    acquired_at TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS submitted_jobs (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    params TEXT NOT NULL,            -- JSON
    status TEXT NOT NULL,            -- pending|running|done|failed|cancelled
    holder TEXT,                     -- 认领方 '<role>:<pid>', 便于诊断卡住的任务
    submitted_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    result TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON submitted_jobs(status, submitted_at);
"""

# 槽租约: 心跳超过这个秒数即视为持有方已死, 允许抢占。
# 取 90s = 心跳间隔(10s)的 9 倍 —— 够容忍 GC 卡顿/短暂 IO 阻塞, 又不至于让
# 一次崩溃把重任务卡住太久。
SLOT_STALE_SECONDS = 90.0
SLOT_HEARTBEAT_SECONDS = 10.0
GLOBAL_SINGLE_ACTIVE = "global_single_active"


def db_path(data_dir) -> Path:
    return Path(data_dir) / "control.sqlite3"


def _cache_key(data_dir) -> str:
    '连接缓存键: `resolve()` 归一化, 让"同一目录的不同写法"(相对/带 `..`/符号链接)'
    return str(Path(data_dir).resolve())


_COLD_START_RETRIES = 4
_COLD_START_SLEEP_BASE = 0.05


def get_conn(data_dir) -> sqlite3.Connection | None:
    '惰性建连+建表, 按 data_dir 分别缓存'
    key = _cache_key(data_dir)
    state = _enabled.get(key)
    if state is False:
        return None
    if state is not None and (time.monotonic() - state) < _RETRY_BACKOFF_SECONDS:
        return None
    with _lock:
        c = _conns.get(key)
        if c is not None:
            return c
        p = db_path(data_dir)
        last_err: Exception | None = None
        for attempt in range(_COLD_START_RETRIES):
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                c = sqlite3.connect(str(p), check_same_thread=False, timeout=5.0)
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA synchronous=NORMAL")
                c.executescript(_SCHEMA)
                c.commit()
                _conns[key] = c
                if state is not None:
                    logger.info("控制面SQLite退避重连成功(影子写恢复): %s", p)
                _enabled.pop(key, None)
                logger.info("控制面SQLite就绪(影子写): %s", p)
                return c
            except sqlite3.OperationalError as e:
                # 冷启动竞态: 大概率是"database is locked", 原地快速重试,
                # 不提前进入 300 秒长退避(那是给持续性故障用的)。
                last_err = e
                if attempt < _COLD_START_RETRIES - 1:
                    time.sleep(_COLD_START_SLEEP_BASE * (attempt + 1))
                continue
            except Exception as e:
                last_err = e
                break
        logger.warning("控制面SQLite初始化失败, 影子写关闭(不影响交易, 目录=%s, "
                       "%ds后允许重试): %s", key, int(_RETRY_BACKOFF_SECONDS), last_err)
        _enabled[key] = time.monotonic()
        return None


def exec_schema_with_retry(c: sqlite3.Connection, schema_sql: str, label: str) -> bool:
    '建表/建索引的公共小工具, 带 `_COLD_START_RETRIES` 同款快速重试'
    for attempt in range(_COLD_START_RETRIES):
        try:
            with _lock:
                c.executescript(schema_sql)
                c.commit()
            return True
        except sqlite3.OperationalError as e:
            if attempt < _COLD_START_RETRIES - 1:
                time.sleep(_COLD_START_SLEEP_BASE * (attempt + 1))
                continue
            logger.warning("%s 建表失败(已重试%d次): %s", label, _COLD_START_RETRIES, e)
            return False
        except Exception as e:
            logger.warning("%s 建表失败: %s", label, e)
            return False
    return False


def reset_connections_for_tests() -> None:
    '仅供测试 fixture 调用: 关闭并清空全部已缓存连接与启用状态'
    with _lock:
        for c in _conns.values():
            try:
                c.close()
            except Exception:
                pass
        _conns.clear()
        _enabled.clear()


def _rollback(c) -> None:
    '丢弃未提交事务里 staged 的改动'
    try:
        c.rollback()
    except Exception:
        pass


def _exec(data_dir, sql: str, params: tuple) -> bool:
    c = get_conn(data_dir)
    if c is None:
        return False
    try:
        with _lock:
            try:
                c.execute(sql, params)
                c.commit()
            except Exception:
                _rollback(c)      # 见 _rollback: 不回滚会被下一次无关 commit 顺手提交
                raise             # (回滚在锁内做 —— 共享连接, 出了锁别的线程可能已开新事务)
        return True
    except sqlite3.IntegrityError:
        return False        # 唯一约束命中=重复, 正常路径(幂等语义)
    except Exception as e:
        logger.debug("控制面影子写失败(忽略): %s", e)
        return False


# ---------------- 影子写入口(被文件写路径调用) ----------------

_TRADE_INSERT = (
    "INSERT INTO trades(account_id, trade_date, side, code, name, price, qty,"
    " amount, fee, realized_pnl, reason, source_action_id, meta_json)"
    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)")


def _trade_params(account_id: str, trade: dict) -> tuple:
    """成交行的列参数 —— `shadow_trade` 与 `replace_account_snapshot` 共用**一份**映射
    (两处各写一遍就是又一对"手工配对", 加列时必漏其一)。"""
    import json as _json
    meta = {k: v for k, v in trade.items() if k not in _TRADE_KNOWN_COLS}
    return (account_id, str(trade.get("date", "")), str(trade.get("side", "")),
            str(trade.get("code", "")), str(trade.get("name") or ""),
            float(trade.get("price") or 0), int(trade.get("qty") or 0),
            float(trade.get("amount") or 0), float(trade.get("fee") or 0),
            float(trade.get("realized_pnl") or 0) if trade.get("realized_pnl") is not None else None,
            str(trade.get("reason") or ""), str(trade.get("source_action_id") or ""),
            _json.dumps(meta, ensure_ascii=False) if meta else None)


def shadow_trade(data_dir, account_id: str, trade: dict) -> bool:
    """成交影子写。唯一约束(account_id, source_action_id)天然防重复投递。"""
    return _exec(data_dir, _TRADE_INSERT, _trade_params(account_id, trade))


def shadow_action(data_dir, model_id: str, action: dict, *, overwrite: bool = False) -> bool:
    'outbox动作影子写'
    import json as _json
    sql = ("INSERT INTO outbox(model_id, action_id, action_date, side, code, price,"
           " qty, payload_json) VALUES(?,?,?,?,?,?,?,?)")
    if overwrite:
        sql += (" ON CONFLICT(model_id, action_id) DO UPDATE SET"
                " action_date=excluded.action_date, side=excluded.side,"
                " code=excluded.code, price=excluded.price, qty=excluded.qty,"
                " payload_json=excluded.payload_json")
    return _exec(data_dir, sql,
                 (model_id, str(action.get("action_id") or ""), str(action.get("date") or ""),
                  str(action.get("side") or ""), str(action.get("code") or ""),
                  float(action.get("price") or 0), int(action.get("qty") or 0),
                  _json.dumps(action, ensure_ascii=False)))


def shadow_run_marker(data_dir, model_id: str, trade_date: str) -> bool:
    """日运作标记影子写。主键(model_id, trade_date)=天然幂等键。"""
    return _exec(data_dir,
                 "INSERT INTO run_markers(model_id, trade_date) VALUES(?,?)",
                 (model_id, trade_date))


def shadow_follows(data_dir, follows: dict) -> bool:
    """跟随关系影子写(全量覆盖式同步, 与follows.json语义一致)。"""
    import json as _json
    c = get_conn(data_dir)
    if c is None:
        return False
    try:
        with _lock:
            try:
                # ⚠️先 DELETE 全表再逐条 INSERT: 任何一条 INSERT 抛异常都必须回滚,
                # 否则那个"清空 follows"的 DELETE 会被下一次无关 commit 提交 ——
                # 全部跟随关系在影子库里凭空消失(见 _rollback)。
                c.execute("DELETE FROM follows")
                for u, info in (follows or {}).items():
                    c.execute(
                        "INSERT INTO follows(username, model_id, account_id, followed_at,"
                        " start_ledger_idx, consumed_ledger_idx, payload_json)"
                        " VALUES(?,?,?,?,?,?,?)",
                        (u, str(info.get("model_id", "")), str(info.get("account_id", "")),
                         str(info.get("followed_at", "")), int(info.get("start_ledger_idx", 0) or 0),
                         int(info.get("consumed_ledger_idx", 0) or 0),
                         _json.dumps(info, ensure_ascii=False)))
                c.commit()
            except Exception:
                _rollback(c)
                raise
        return True
    except Exception as e:
        logger.debug("follows影子写失败(忽略): %s", e)
        return False


def shadow_account_state(data_dir, account_id: str, state: dict) -> bool:
    '账户**派生状态**(现金 + 持仓)影子写'
    c = get_conn(data_dir)
    if c is None:
        return False
    try:
        with _lock:
            try:
                _write_state_locked(c, account_id, state)
                c.commit()
            except Exception:


                _rollback(c)
                raise
        return True
    except Exception as e:
        logger.debug("账户状态影子写失败(忽略): %s", e)
        return False


def _write_state_locked(c, account_id: str, state: dict) -> None:
    """现金+持仓落库。**调用方必须已持 `_lock`, 并负责 commit / rollback。**"""
    st = state or {}
    c.execute(
        "INSERT INTO accounts(account_id, cash, initial_cash, updated_at)"
        " VALUES(?,?,?,datetime('now'))"
        " ON CONFLICT(account_id) DO UPDATE SET cash=excluded.cash,"
        " initial_cash=excluded.initial_cash, updated_at=datetime('now')",
        (account_id, float(st.get("cash") or 0.0), float(st.get("initial_cash") or 0.0)))
    # 全量覆盖: 先删后插 —— 持仓会**清仓消失**, 增量更新会留下幽灵持仓
    c.execute("DELETE FROM positions WHERE account_id=?", (account_id,))
    for code, pos in (st.get("positions") or {}).items():
        if not isinstance(pos, dict):
            continue
        c.execute(
            "INSERT INTO positions(account_id, code, qty, available_qty,"
            " cost_amount, entry_date, name) VALUES(?,?,?,?,?,?,?)",
            (account_id, str(code), int(pos.get("qty") or 0),
             int(pos.get("available_qty") or 0),
             float(pos.get("cost_amount") or 0.0),
             str(pos.get("entry_date") or ""), str(pos.get("name") or "")))


def replace_account_snapshot(data_dir, account_id: str, state: dict) -> bool:
    '把某账户在影子库里的**全部行**(成交+持仓+现金)一次性换成 `state` 的内容'
    c = get_conn(data_dir)
    if c is None:
        return False
    try:
        with _lock:
            try:
                for tbl in ("trades", "positions", "accounts"):
                    c.execute(f"DELETE FROM {tbl} WHERE account_id=?", (account_id,))
                _write_state_locked(c, account_id, state)
                for t in ((state or {}).get("trades") or []):
                    if isinstance(t, dict):
                        c.execute(_TRADE_INSERT, _trade_params(account_id, t))
                c.commit()
            except Exception:
                _rollback(c)      # 半途而废=账户被清空却没写回, 比不做还糟
                raise
        return True
    except Exception as e:
        logger.debug("账户快照替换失败(忽略, account=%s): %s", account_id, str(e)[:80])
        return False


def read_account_state(data_dir, account_id: str) -> dict | None:
    '从影子库读账户状态(切读后使用)'
    if not read_enabled(data_dir):
        return None
    c = get_conn(data_dir)
    if c is None:
        return None
    try:
        with _lock:
            row = c.execute("SELECT cash, initial_cash FROM accounts WHERE account_id=?",
                            (account_id,)).fetchone()
            if row is None:
                return None
            rows = c.execute(
                "SELECT code, qty, available_qty, cost_amount, entry_date, name"
                " FROM positions WHERE account_id=?", (account_id,)).fetchall()
    except Exception as e:
        logger.warning("影子库读账户状态失败, 回落文件: %s", e)
        return None
    return {
        "cash": float(row[0]), "initial_cash": float(row[1]),
        "positions": {r[0]: {"qty": int(r[1]), "available_qty": int(r[2]),
                             "cost_amount": float(r[3] or 0), "entry_date": r[4] or "",
                             "name": r[5] or ""} for r in rows},
    }


def backfill_from_files(data_dir) -> dict:
    '历史回填: 把文件真源的既有数据灌进影子库(方案B第2步前置)'
    import json as _json
    c = get_conn(data_dir)
    if c is None:
        return {"status": "sqlite_unavailable"}
    dd = Path(data_dir)
    n = {"trades": 0, "outbox": 0, "markers": 0, "follows": 0,
         "account_state": 0, "orphans_purged": 0, "accounts_skipped": 0,
         "follows_skipped": 0}


    try:
        file_accs = {f.stem for f in (dd / "paper").glob("*.json")}
        # ⚠️ **损坏≠不存在**: paper_account._load 在 JSON 解析失败时把文件 replace 成
        # `<id>.json.corrupt`, 于是它不再匹配 *.json。若据此判为孤儿, 就会把影子库里
        # **仅存的那份成交记录删掉** —— 而文件真源此刻已经损坏, 等于唯一的副本没了。
        file_accs |= {f.name[:-len(".json.corrupt")]
                      for f in (dd / "paper").glob("*.json.corrupt")}


        db_accs = {r[0] for r in c.execute(
            "SELECT account_id FROM trades"
            " UNION SELECT account_id FROM accounts"
            " UNION SELECT account_id FROM positions").fetchall()}
        if not file_accs and db_accs:
            # paper 目录整个不见了(挂载没起来/路径传错)绝不是"所有账户都被销毁了"。
            # 这种情况下清孤儿=清空全表, 宁可不清。
            logger.error("回填: paper 目录无任何账户文件而影子库有 %d 个账户 —— "
                         "疑似目录未挂载, **跳过孤儿清理**以免清空全表", len(db_accs))
        else:
            for orphan in sorted(db_accs - file_accs):


                n["orphans_purged"] += purge_account(dd, orphan)
                logger.info("回填: 清理影子库孤儿账户 %s(文件侧已不存在)", orphan)
    except Exception as e:
        logger.warning("清理孤儿账户失败(不阻断回填): %s", str(e)[:80])


    from app.services.paper_account import _account_lock  # 局部导入避开模块级环依赖
    for f in sorted((dd / "paper").glob("*.json")):
        lk = _account_lock(f)
        if not lk.acquire(timeout=_ACCOUNT_LOCK_TIMEOUT_S):
            n["accounts_skipped"] += 1
            logger.warning("回填: 账户 %s 等锁超时(%.0fs), 本轮跳过(可重跑)",
                           f.stem, _ACCOUNT_LOCK_TIMEOUT_S)
            continue
        try:
            try:
                st = _json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue      # 读不了就不碰该账户的影子数据(宁可旧, 不可错删)
            try:
                with _lock:      # 共享连接: 清表也要串行, 失败要回滚(见 _rollback)
                    try:
                        c.execute("DELETE FROM trades WHERE account_id = ?", (f.stem,))
                        c.commit()
                    except Exception:
                        _rollback(c)
                        raise
            except Exception as e:
                logger.warning("回填清空旧影子数据失败, 跳过账户 %s: %s", f.stem, str(e)[:80])
                continue
            for t in (st.get("trades") or []):
                if shadow_trade(dd, f.stem, t):
                    n["trades"] += 1
            # 现金+持仓必须用**同一次读到的** st 重灌(原来是回填末尾单独再扫一轮 paper/,
            # 那一轮同样在锁外读文件, 有一模一样的错位窗口)。
            if shadow_account_state(dd, f.stem, st):
                n["account_state"] += 1
        finally:
            lk.release()
    # outbox: overwrite=True —— 回填=按文件真源重建, 存量行的旧载荷必须被文件覆盖
    # (巡检已把 payload_json 纳入指纹, 不给覆盖路径就永远修不好, 见 shadow_action)。
    for f in sorted((dd / "model_actions").glob("*.jsonl")):
        seen: set[str] = set()
        for ln in f.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                a = _json.loads(ln)
                aid = str(a.get("action_id") or "")
                if aid in seen:
                    continue      # 文件内重复行取**首条**, 与 consistency_report 同口径
                seen.add(aid)      # (不去重的话最后一条会覆盖进库, 反而与巡检对不上)
                if shadow_action(dd, f.stem, a, overwrite=True):
                    n["outbox"] += 1
            except Exception:
                continue
    # run markers
    mp = dd / "model_runs.json"
    if mp.exists():
        try:
            for mid, v in _json.loads(mp.read_text(encoding="utf-8")).items():
                for d in (v if isinstance(v, list) else [v]):
                    if shadow_run_marker(dd, mid, str(d)):
                        n["markers"] += 1
        except Exception:
            pass


    fp = dd / "follows.json"
    if fp.exists():
        from app.services.model_runner import _FOLLOW_LOCK  # 局部导入避开模块级环依赖
        if not _FOLLOW_LOCK.acquire(timeout=_FOLLOW_LOCK_TIMEOUT_S):
            n["follows_skipped"] = 1
            logger.warning("回填: 等跟随锁超时(%.0fs), 本轮跳过 follows(可重跑)",
                           _FOLLOW_LOCK_TIMEOUT_S)
        else:
            try:
                # 只读**文件真源**(不走 load_follows: 切读开启后它会返回影子库内容,
                # 回填就退化成拿影子库回灌影子库, 等于什么都没做)
                fl = _json.loads(fp.read_text(encoding="utf-8"))
                if shadow_follows(dd, fl):
                    n["follows"] = len(fl)
            except Exception:
                pass
            finally:
                _FOLLOW_LOCK.release()
    # (账户状态的回填已并入上面那轮 paper/ 扫描 —— 与成交同一次持锁、同一份文件内容)
    logger.info("控制面历史回填完成: %s", n)
    return {"status": "ok", "backfilled": n}


# ---------------- 一致性比对(方案B第2步的验证工具) ----------------

def daily_check(data_dir) -> dict:
    '每日一致性巡检(方案B第2步): 报告落盘归档+连续通过天数统计'
    import json as _json
    from datetime import date as _date
    rep = consistency_report(data_dir)
    rep["date"] = _date.today().isoformat()
    p = Path(data_dir) / "control_consistency_log.jsonl"
    try:
        with p.open("a", encoding="utf-8") as f:
            f.write(_json.dumps({k: v for k, v in rep.items()
                                if k in ("date", "status", "all_match", "mismatch")},
                               ensure_ascii=False) + "\n")
    except Exception as e:
        logger.debug("一致性日志写入失败: %s", e)
    if rep.get("all_match"):
        logger.info("控制面双写一致性: 通过(%s)", rep["date"])
    else:
        logger.error("控制面双写不一致(%s): %s", rep["date"],
                     ", ".join(rep.get("mismatch", [])[:8]))
    rep["streak"] = _match_streak(data_dir)
    return rep


def _prev_trading_day(d, data_dir=None):
    'd 之前最近的一个交易日(找不到返回 None)'
    from datetime import timedelta

    from app.services.trade_calendar import is_trading_day
    x = d - timedelta(days=1)
    for _ in range(30):
        if is_trading_day(x, data_dir=data_dir):
            return x
        x -= timedelta(days=1)
    return None


def _match_streak(data_dir) -> int:
    '连续一致的**交易日**数(切读门槛判据)'
    import json as _json
    from datetime import date as _date
    p = Path(data_dir) / "control_consistency_log.jsonl"
    if not p.exists():
        return 0
    try:
        lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except Exception:
        return 0
    by_day: dict[str, bool] = {}
    for ln in lines:
        try:
            rec = _json.loads(ln)
        except Exception:
            continue
        d = str(rec.get("date") or "")
        if not d:
            continue                     # 无日期的旧行不参与计数(宁可少算)
        by_day[d] = by_day.get(d, True) and bool(rec.get("all_match"))
    if not by_day:
        return 0
    n, expect = 0, None
    for d in sorted(by_day, reverse=True):
        try:
            cur = _date.fromisoformat(d)
        except ValueError:
            break
        if expect is not None and cur != expect:
            break                        # 中间缺了交易日 → 断链
        if not by_day[d]:
            break
        n += 1
        expect = _prev_trading_day(cur, data_dir)
        if expect is None:
            break    # 查不出上一个交易日就**停止累加**, 而不是让邻接校验静默失效
                     # (expect=None 会使下一轮的 `expect is not None` 短路 →
                     #  退化回"数日志行数"的老 bug)
    return n


def purge_account(data_dir, account_id: str) -> int:
    '删除某账户的全部影子成交(账户被销毁/重置时调用)'
    c = get_conn(data_dir)
    if c is None:
        return 0
    try:
        with _lock:
            try:
                cur = c.execute("DELETE FROM trades WHERE account_id = ?", (account_id,))


                c.execute("DELETE FROM positions WHERE account_id = ?", (account_id,))
                c.execute("DELETE FROM accounts WHERE account_id = ?", (account_id,))
                c.commit()
            except Exception:
                # 三条 DELETE 里任何一条失败, 前面几条都得撤 —— 否则"只删了成交、
                # 持仓还在"这个半成品会被下一次无关 commit 提交(见 _rollback)。
                _rollback(c)
                raise
            # 返回值仍是**成交行数**(既有契约, test_purge_account_is_scoped 锁着):
            # 调用方拿它统计 orphans_purged, 加进状态行会让口径突变。
            return int(cur.rowcount or 0)
    except Exception as e:
        logger.warning("清理影子成交失败(account=%s): %s", account_id, str(e)[:80])
        return 0


def _q(x, nd: int = 4) -> float:
    '数值量化'
    try:
        return round(float(x or 0), nd)
    except (TypeError, ValueError):
        return 0.0


#: 哪些字段算"成交固定列", 其余全部打进 meta —— 与 `_trade_params` 共用同一份
#: 定义(该函数自己的文档写着"两处各写一遍就是又一对手工配对, 加列时必漏其一")。
_TRADE_KNOWN_COLS = ("date", "side", "code", "name", "price", "qty", "amount",
                     "fee", "realized_pnl", "reason", "source_action_id")


def _trade_fp(r: dict) -> tuple:
    '成交记录指纹(文件侧与DB侧必须用同一个函数, 否则又是两套口径)'
    meta = {k: v for k, v in r.items() if k not in _TRADE_KNOWN_COLS}
    return (str(r.get("date") or ""), str(r.get("side") or ""), str(r.get("code") or ""),
            str(r.get("name") or ""), _q(r.get("price")), int(r.get("qty") or 0),
            _q(r.get("amount"), 2), _q(r.get("fee")), _q(r.get("realized_pnl")),
            str(r.get("reason") or ""), str(r.get("source_action_id") or ""),
            _payload_fp(meta))


def _canon(v):
    '载荷规范化: 浮点按 `_q` 的口径量化, 容器递归下去, 其余原样'
    if isinstance(v, float):
        return _q(v)
    if isinstance(v, dict):
        return {k: _canon(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_canon(x) for x in v]
    return v


def _payload_fp(obj) -> str:
    '业务载荷指纹(键排序 + 浮点量化)'
    import json as _json
    try:
        return _json.dumps(_canon(obj), ensure_ascii=False, sort_keys=True)
    except Exception:
        return "<unserializable>"


def _payload_fp_json(s) -> str:
    """DB 侧的 payload_json(文本)→ 指纹。解析不了就是真不一致, 不能静默当空。"""
    import json as _json
    try:
        return _payload_fp(_json.loads(s))
    except Exception:
        return "<unparsable>"


def _cash_fp(acc_id, cash, initial_cash) -> tuple:
    '账户现金行指纹(文件侧与DB侧共用)'
    return (str(acc_id), "#cash", _q(cash), _q(initial_cash), 0, 0, "", "")


def _pos_fp(acc_id, code, pos: dict) -> tuple:
    '持仓行指纹(文件侧与DB侧共用)'
    return (str(acc_id), str(code), _q(pos.get("cost_amount"), 2), 0.0,
            int(pos.get("qty") or 0), int(pos.get("available_qty") or 0),
            str(pos.get("entry_date") or ""), str(pos.get("name") or ""))


def _cmp_multiset(file_items: list, db_items: list) -> dict:
    """多重集比对 → {match, file, db, only_in_file, only_in_db}(样本各留3条)。"""
    from collections import Counter
    cf, cd = Counter(file_items), Counter(db_items)
    only_f = list((cf - cd).elements())
    only_d = list((cd - cf).elements())
    out = {"file": len(file_items), "db": len(db_items),
           "match": not only_f and not only_d}
    if only_f:
        out["only_in_file"] = [str(x)[:120] for x in only_f[:3]]
        out["n_only_in_file"] = len(only_f)
    if only_d:
        out["only_in_db"] = [str(x)[:120] for x in only_d[:3]]
        out["n_only_in_db"] = len(only_d)
    return out


_REVERSAL_PREFIX = "restore_"


def _reversal_and_normal_ids(trades: list) -> tuple[set, set]:
    '拆分一个账户 trades[] 里的非空 source_action_id: (冲正记录id集合, 正常动作id集合)'
    reversal: set = set()
    normal: set = set()
    for t in trades:
        if not isinstance(t, dict):
            continue
        sid = str(t.get("source_action_id") or "")
        if not sid:
            continue
        if sid.startswith(_REVERSAL_PREFIX):
            reversal.add(sid)
        else:
            normal.add(sid)
    return reversal, normal


def consistency_report(data_dir) -> dict:
    '文件真源 vs SQLite影子 的一致性快照(切读前必须连续多个交易日一致)'
    import json as _json
    c = get_conn(data_dir)
    if c is None:
        return {"status": "sqlite_unavailable"}
    dd = Path(data_dir)
    out: dict = {"status": "ok", "accounts": {}, "outbox": {}, "follows": {}, "markers": {},
                 "ledger_outbox": {}}
    try:
        with _lock:
            # ---- 成交: 双向枚举账户, 逐笔内容比对 ----
            file_accs: dict[str, list] = {}
            for f in sorted((dd / "paper").glob("*.json")):
                try:
                    trades = _json.loads(f.read_text(encoding="utf-8")).get("trades", [])
                except Exception:
                    continue
                file_accs[f.stem] = [_trade_fp(t) for t in trades if isinstance(t, dict)]
            db_accs = {r[0] for r in c.execute(
                "SELECT DISTINCT account_id FROM trades").fetchall()}
            for acc_id in sorted(set(file_accs) | db_accs):
                # 列集合与 read_trades 完全一致(切读后实际服务的就是那个函数) ——
                # 巡检必须重建出"切读后业务会读到的那份数据", 而不是自己另挑一份
                # 更窄的列子集(见 _trade_fp 文档: 这正是本项目的头号结构性缺陷)。
                rows = c.execute(
                    "SELECT trade_date, side, code, name, price, qty, amount, fee,"
                    " realized_pnl, reason, source_action_id, meta_json"
                    " FROM trades WHERE account_id=?", (acc_id,)).fetchall()
                db_fp = []
                for r in rows:
                    t = {"date": r[0], "side": r[1], "code": r[2], "name": r[3],
                         "price": r[4], "qty": r[5], "amount": r[6], "fee": r[7],
                         "realized_pnl": r[8], "reason": r[9], "source_action_id": r[10]}
                    if r[11]:
                        try:
                            t.update(_json.loads(r[11]))
                        except Exception:
                            pass
                    db_fp.append(_trade_fp(t))
                f_fp = file_accs.get(acc_id, [])
                if f_fp or db_fp:
                    rep = _cmp_multiset(f_fp, db_fp)
                    if acc_id not in file_accs:
                        rep["orphan_in_db"] = True     # DB 有、文件没有的幽灵账户
                    out["accounts"][acc_id] = rep

            # ---- outbox: 双向枚举模型, 按 action_id + 关键字段比对 ----
            file_mids: dict[str, dict] = {}
            for f in sorted((dd / "model_actions").glob("*.jsonl")):
                recs, dup = {}, 0
                for ln in f.read_text(encoding="utf-8").splitlines():
                    if not ln.strip():
                        continue
                    try:
                        a = _json.loads(ln)
                    except Exception:
                        continue
                    aid = str(a.get("action_id") or "")
                    if aid in recs:
                        dup += 1          # 文件重复行=历史遗留, 唯一约束吃掉不算故障
                        continue
                    # 末位是**整个业务载荷**的规范化指纹: 切读后 read_outbox 返回的
                    # 就是它, 不比它等于护栏验的和实际用的不是同一份数据(见 _payload_fp)。
                    recs[aid] = (aid, str(a.get("date") or ""), str(a.get("side") or ""),
                                 str(a.get("code") or ""), _q(a.get("price")),
                                 int(a.get("qty") or 0), _payload_fp(a))
                file_mids[f.stem] = {"recs": recs, "dup": dup}
            db_mids = {r[0] for r in c.execute(
                "SELECT DISTINCT model_id FROM outbox").fetchall()}
            for mid in sorted(set(file_mids) | db_mids):
                rows = c.execute(
                    "SELECT action_id, action_date, side, code, price, qty, payload_json"
                    " FROM outbox WHERE model_id=?", (mid,)).fetchall()
                db_fp = [(str(r[0]), str(r[1] or ""), str(r[2] or ""), str(r[3] or ""),
                          _q(r[4]), int(r[5] or 0), _payload_fp_json(r[6])) for r in rows]
                fm = file_mids.get(mid, {"recs": {}, "dup": 0})
                rep = _cmp_multiset(list(fm["recs"].values()), db_fp)
                rep["dup_in_file"] = fm["dup"]
                if mid not in file_mids:
                    rep["orphan_in_db"] = True
                out["outbox"][mid] = rep

            # ---- follows: 按 username 比全记录(含投递游标) ----
            fp = dd / "follows.json"
            f_follows = []
            if fp.exists():
                try:
                    for u, v in (_json.loads(fp.read_text(encoding="utf-8")) or {}).items():
                        # 同 outbox: read_follows 返回的是整个 payload, 必须一起比
                        f_follows.append((str(u), str(v.get("model_id") or ""),
                                          str(v.get("account_id") or ""),
                                          int(v.get("start_ledger_idx") or 0),
                                          int(v.get("consumed_ledger_idx") or 0),
                                          _payload_fp(v)))
                except Exception:
                    pass
            db_follows = [(str(r[0]), str(r[1] or ""), str(r[2] or ""),
                           int(r[3] or 0), int(r[4] or 0), _payload_fp_json(r[5]))
                          for r in c.execute(
                "SELECT username, model_id, account_id, start_ledger_idx,"
                " consumed_ledger_idx, payload_json FROM follows").fetchall()]
            out["follows"] = _cmp_multiset(f_follows, db_follows)

            # ---- markers: 按 (model_id, 交易日) 比对, 不再比全库总数 ----
            mp = dd / "model_runs.json"
            f_marks = []
            if mp.exists():
                try:
                    for mid, v in (_json.loads(mp.read_text(encoding="utf-8")) or {}).items():
                        for d in (v if isinstance(v, list) else [v]):
                            f_marks.append((str(mid), str(d)))
                except Exception:
                    pass
            db_marks = [(str(r[0]), str(r[1])) for r in c.execute(
                "SELECT model_id, trade_date FROM run_markers").fetchall()]
            out["markers"] = _cmp_multiset(f_marks, db_marks)


            f_state, db_state = [], []
            for f in sorted((dd / "paper").glob("*.json")):
                try:
                    st = _json.loads(f.read_text(encoding="utf-8"))
                except Exception:
                    continue
                f_state.append(_cash_fp(f.stem, st.get("cash"), st.get("initial_cash")))
                for code, pos in (st.get("positions") or {}).items():
                    if isinstance(pos, dict) and int(pos.get("qty") or 0):
                        f_state.append(_pos_fp(f.stem, code, pos))
            db_state = [_cash_fp(r[0], r[1], r[2]) for r in c.execute(
                "SELECT account_id, cash, initial_cash FROM accounts").fetchall()]
            db_state += [_pos_fp(r[0], r[1], {"cost_amount": r[2], "qty": r[3],
                                              "available_qty": r[4], "entry_date": r[5],
                                              "name": r[6]})
                         for r in c.execute(
                "SELECT account_id, code, cost_amount, qty, available_qty, entry_date,"
                " name FROM positions WHERE qty != 0").fetchall()]
            out["account_state"] = _cmp_multiset(f_state, db_state)


            follows_raw: dict = {}
            ffp = dd / "follows.json"
            if ffp.exists():
                try:
                    follows_raw = _json.loads(ffp.read_text(encoding="utf-8")) or {}
                except Exception:
                    follows_raw = {}
            # account_id -> model_id, 只覆盖 follows.json 里当前登记的跟随者
            # (与 follow_engine 投递时用的映射同一来源, 不臆造已取关/离线账户)。
            follower_model: dict[str, str] = {}
            for uname, info in follows_raw.items():
                if not isinstance(info, dict):
                    continue
                mid_ = str(info.get("model_id") or "")
                if not mid_:
                    continue
                acc_ = str(info.get("account_id") or f"user_{uname}_{mid_}")
                follower_model[acc_] = mid_

            # 双向枚举模型: outbox 文件里有的(file_mids, 上面 outbox 段已解析) ∪
            # 账户文件里以 model_ 开头的(可能已交易但 outbox 尚未建/曾被清空)。
            model_ids = set(file_mids) | {
                a[len("model_"):] for a in file_accs if a.startswith("model_")}
            for mid_ in sorted(model_ids):
                outbox_ids_raw = set(file_mids.get(mid_, {"recs": {}})["recs"].keys())


                blank_action_id = "" in outbox_ids_raw
                outbox_ids = outbox_ids_raw - {""}
                mtrades: list = []
                mfile = dd / "paper" / f"model_{mid_}.json"
                if mfile.exists():
                    try:
                        mtrades = _json.loads(mfile.read_text(encoding="utf-8")).get("trades", [])
                    except Exception:
                        mtrades = []
                reversal_ids, normal_ids = _reversal_and_normal_ids(mtrades)
                only_ledger = sorted(normal_ids - outbox_ids)   # 账本有outbox没有: 漏投风险


                only_outbox = sorted(outbox_ids - normal_ids - reversal_ids)
                rep: dict = {"ledger": len(normal_ids), "outbox": len(outbox_ids),
                             "match": not only_ledger and not only_outbox}
                if blank_action_id:


                    rep["outbox_has_blank_action_id"] = True
                if only_ledger:
                    rep["only_in_ledger"] = only_ledger[:3]
                    rep["n_only_in_ledger"] = len(only_ledger)
                if only_outbox:
                    rep["only_in_outbox"] = only_outbox[:3]
                    rep["n_only_in_outbox"] = len(only_outbox)
                if reversal_ids:
                    # 预期无outbox的冲正记录: 单独归类展示, 不计入 match/报警
                    rep["reversal_ids"] = sorted(reversal_ids)[:3]
                    rep["n_reversal"] = len(reversal_ids)


                followers_only_ledger: dict = {}
                for acc_id, fmid in follower_model.items():
                    if fmid != mid_:
                        continue
                    ffile = dd / "paper" / f"{acc_id}.json"
                    if not ffile.exists():
                        continue
                    try:
                        ftrades = _json.loads(ffile.read_text(encoding="utf-8")).get("trades", [])
                    except Exception:
                        continue
                    _frev, fnorm = _reversal_and_normal_ids(ftrades)
                    extra = sorted(fnorm - outbox_ids)
                    if extra:
                        followers_only_ledger[acc_id] = {"only_in_ledger": extra[:3],
                                                          "n_only_in_ledger": len(extra)}
                if followers_only_ledger:
                    rep["followers_only_in_ledger"] = followers_only_ledger
                    rep["match"] = False
                out["ledger_outbox"][mid_] = rep
    except Exception as e:
        return {"status": "error", "error": str(e)[:120]}
    mismatch = [k for k, v in out["accounts"].items() if not v["match"]]
    mismatch += [f"outbox:{k}" for k, v in out["outbox"].items() if not v["match"]]
    if not out["follows"]["match"]:
        mismatch.append("follows")
    if not out["markers"]["match"]:
        mismatch.append("markers")
    if not out.get("account_state", {}).get("match", True):
        mismatch.append("account_state")


    out["ledger_outbox_all_linked"] = not any(
        not v["match"] for v in out["ledger_outbox"].values())
    out["all_match"] = not mismatch
    out["mismatch"] = mismatch
    return out


# ---------------- 切读开关(方案B第3步: 默认关闭, 可即时回退) ----------------

_READ_FLAG = "control_read_from_db"      # preferences 键


def read_enabled(data_dir=None) -> bool:
    """是否已切到SQLite读(默认False=读文件)。任何异常都回落False(文件永远可读)。"""
    try:
        from app.services import preferences
        return bool(preferences.load().get(_READ_FLAG, False))
    except Exception:
        return False


MIN_STREAK_FLOOR = 3   # 切读观察期下限(服务端硬下限, 调用方传更小的值无效)


def set_read_enabled(data_dir, on: bool, *, min_streak: int = MIN_STREAK_FLOOR) -> dict:
    '切换读源'
    from app.services import preferences
    if not on:
        preferences.save({_READ_FLAG: False})
        logger.warning("控制面读源已回退到文件(即时生效)")
        return {"read_from_db": False, "note": "已回退到文件读"}
    eff = max(int(min_streak), MIN_STREAK_FLOOR)
    streak = _match_streak(data_dir)
    if streak < eff:
        return {"read_from_db": read_enabled(), "refused": True,
                "streak": streak, "min_streak": eff,
                "note": f"连续一致仅{streak}个交易日(<{eff}), 拒绝切读"}
    now = consistency_report(data_dir)     # 历史通过 ≠ 此刻一致
    if not now.get("all_match"):
        return {"read_from_db": read_enabled(), "refused": True, "streak": streak,
                "min_streak": eff, "mismatch": now.get("mismatch", [])[:8],
                "note": "切读前实时复核不一致, 拒绝切读"}
    preferences.save({_READ_FLAG: True})
    logger.warning("控制面读源已切到SQLite(连续一致%d个交易日 + 实时复核通过)", streak)
    return {"read_from_db": True, "streak": streak}


def account_trades(data_dir, acc) -> list[dict]:
    '账户成交列表的**唯一读取入口**(展示路径)'
    rows = read_trades(data_dir, getattr(acc, "account_id", ""))
    if rows is not None:
        return rows
    return list(acc.state.get("trades", []) or [])


def read_trades(data_dir, account_id: str) -> list[dict] | None:
    """从影子库读账户成交(切读后使用)。未切读/异常返回 None → 调用方读文件。"""
    if not read_enabled(data_dir):
        return None
    import json as _json
    c = get_conn(data_dir)
    if c is None:
        return None
    try:
        with _lock:
            rows = c.execute(
                "SELECT trade_date, side, code, name, price, qty, amount, fee,"
                " realized_pnl, reason, source_action_id, meta_json FROM trades"
                " WHERE account_id=? ORDER BY id", (account_id,)).fetchall()
    except Exception as e:
        logger.warning("影子库读成交失败, 回落文件: %s", e)
        return None
    out = []
    for r in rows:
        t = {"date": r[0], "side": r[1], "code": r[2], "name": r[3], "price": r[4],
             "qty": r[5], "amount": r[6], "fee": r[7]}
        if r[8] is not None:
            t["realized_pnl"] = r[8]
        if r[9]:
            t["reason"] = r[9]
        if r[10]:
            t["source_action_id"] = r[10]
        if r[11]:
            try:
                t.update(_json.loads(r[11]))
            except Exception:
                pass
        out.append(t)
    return out


def read_outbox(data_dir, model_id: str) -> list[tuple[int, dict]] | None:
    '从影子库读outbox(切读后使用), 返回 [(seq, action)]'
    if not read_enabled(data_dir):
        return None
    import json as _json
    c = get_conn(data_dir)
    if c is None:
        return None
    try:
        with _lock:
            rows = c.execute(
                "SELECT payload_json FROM outbox WHERE model_id=? ORDER BY id",
                (model_id,)).fetchall()
    except Exception as e:
        logger.warning("影子库读outbox失败, 回落文件: %s", e)
        return None
    out: list[tuple[int, dict]] = []
    for i, r in enumerate(rows, start=1):
        try:
            out.append((i, _json.loads(r[0])))
        except Exception:
            continue
    return out


def read_follows(data_dir) -> dict | None:
    """从影子库读跟随关系(切读后使用)。未切读/异常→None。"""
    if not read_enabled(data_dir):
        return None
    import json as _json
    c = get_conn(data_dir)
    if c is None:
        return None
    try:
        with _lock:
            rows = c.execute("SELECT username, payload_json FROM follows").fetchall()
    except Exception as e:
        logger.warning("影子库读follows失败, 回落文件: %s", e)
        return None
    out: dict = {}
    for u, pj in rows:
        try:
            out[u] = _json.loads(pj) if pj else {}
        except Exception:
            continue
    return out


def _run_markers_query(data_dir) -> dict | None:
    '实际查库, 不看切读开关'
    c = get_conn(data_dir)
    if c is None:
        return None
    try:
        with _lock:
            rows = c.execute(
                "SELECT model_id, trade_date FROM run_markers ORDER BY model_id, trade_date"
            ).fetchall()
    except Exception as e:
        logger.warning("影子库读run_markers失败: %s", e)
        return None
    out: dict = {}
    for mid, d in rows:
        out.setdefault(mid, []).append(d)
    return out


def read_run_markers(data_dir) -> dict | None:
    """从影子库读日运作标记(切读后使用), 返回 {model_id: [dates]}。未切读→None。"""
    if not read_enabled(data_dir):
        return None
    return _run_markers_query(data_dir)


def read_run_markers_shadow(data_dir) -> dict | None:
    '不看切读开关, 直接查影子库的日运作标记'
    return _run_markers_query(data_dir)
