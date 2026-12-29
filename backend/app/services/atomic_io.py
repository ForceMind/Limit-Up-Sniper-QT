'原子写工具'
from __future__ import annotations

import json
import logging
import os
import random
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

_REPLACE_RETRIES = 8
_RETRY_BASE_SLEEP = 0.01
_RETRY_MAX_SLEEP = 0.2


_PATH_LOCKS: dict[str, threading.Lock] = {}
_PATH_LOCKS_REGISTRY = threading.Lock()


def path_lock(path) -> threading.Lock:
    """取该路径的进程级锁 —— 用来把"读整个文件→内存改→整个覆盖"的临界区串行化。"""
    key = os.path.normcase(str(Path(path).resolve()))
    if os.name == "nt":
        # Windows can return an extended path during concurrent directory creation.
        prefix = "\\\\?\\"
        if key.startswith(prefix + "unc\\"):
            key = "\\\\" + key[len(prefix) + 4:]
        else:
            key = key.removeprefix(prefix)
    with _PATH_LOCKS_REGISTRY:
        lk = _PATH_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _PATH_LOCKS[key] = lk
        return lk


def _tmp_for(p: Path) -> Path:

    return p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def _publish(tmp: Path, p: Path) -> None:
    'tmp → 目标的原子发布'
    last_err: Exception | None = None
    for attempt in range(_REPLACE_RETRIES):
        try:
            tmp.replace(p)
            return
        except OSError as e:
            last_err = e
            backoff = min(_RETRY_BASE_SLEEP * (2 ** attempt), _RETRY_MAX_SLEEP)
            time.sleep(backoff * (0.5 + random.random()))
    tmp.unlink(missing_ok=True)
    raise OSError(f"原子写落盘失败(已重试{_REPLACE_RETRIES}次): {p}") from last_err


def atomic_write_text(path, text: str, encoding: str = "utf-8") -> None:
    """原子写文本: 先写同目录临时文件, 再 rename 覆盖目标。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_for(p)
    tmp.write_text(text, encoding=encoding)
    _publish(tmp, p)


def atomic_write_bytes(path, data: bytes) -> None:
    """原子写二进制(模型权重 npz 等)。与 atomic_write_text 同语义。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_for(p)
    tmp.write_bytes(data)
    _publish(tmp, p)


def atomic_write_via(path, write_fn: Callable[[Path], None]) -> None:
    '通用原子写: 把"怎么写"交给 write_fn(如 `df.write_parquet`), 本函数只管'
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_for(p)
    try:
        write_fn(tmp)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    _publish(tmp, p)


def atomic_swap_dir(base, staging) -> None:
    '整目录级原子切换(全量重建惯例): base→base.bak, staging→base, 成功后删 base.bak'
    base = Path(base)
    staging = Path(staging)
    backup = base.parent / (base.name + ".bak")
    if backup.exists():
        shutil.rmtree(backup)
    try:
        if base.exists():
            base.rename(backup)
        staging.rename(base)
    except Exception:
        if not base.exists() and backup.exists():
            backup.rename(base)
        shutil.rmtree(staging, ignore_errors=True)
        raise
    shutil.rmtree(backup, ignore_errors=True)


# 跨表切换事务日志。**日志存在 ⇒ 这一组切换没有走到提交点**, 恢复时整组回滚到旧版本。
# 提交的定义就是"删掉这个文件"(单次 unlink), 所以不存在"提交了一半"的中间态。
_SWAP_JOURNAL_PREFIX = ".swap_group."
_SWAP_JOURNAL_SUFFIX = ".json"


def _dir_has_data(d: Path) -> bool:
    """目录里是否有真实的 date=*/*.parquet 分区数据(不是"目录存不存在")。"""
    try:
        return d.exists() and any(d.glob("date=*/*.parquet"))
    except Exception:
        return False


def atomic_swap_dirs(pairs) -> None:
    '**跨表**原子切换: 一组 (base, staging) 要么全部换成新版本, 要么全部留在旧版本'
    items = [(Path(b), Path(s)) for b, s in pairs]
    if not items:
        return
    parent = items[0][0].parent
    for base, staging in items:
        if base.parent != parent:
            raise ValueError(f"atomic_swap_dirs 要求同一父目录: {base} 不在 {parent} 下")
        if not staging.exists():
            raise FileNotFoundError(f"staging 目录不存在, 拒绝切换: {staging}")

    names = [base.name for base, _ in items]
    journal = parent / f"{_SWAP_JOURNAL_PREFIX}{'+'.join(sorted(names))}{_SWAP_JOURNAL_SUFFIX}"
    backups = {base.name: parent / (base.name + ".bak") for base, _ in items}
    for bak in backups.values():
        if bak.exists():
            shutil.rmtree(bak)

    moved: list[Path] = []       # base 已让位到 .bak
    published: list[Path] = []   # staging 已就位成 base
    atomic_write_text(journal, json.dumps({"members": names}, ensure_ascii=False))
    try:
        for base, _ in items:
            if base.exists():
                base.rename(backups[base.name])
                moved.append(base)
        for base, staging in items:
            staging.rename(base)
            published.append(base)
    except Exception:
        for base in published:                      # 新版本撤下
            shutil.rmtree(base, ignore_errors=True)
        for base in moved:                          # 旧版本归位
            bak = backups[base.name]
            if bak.exists() and not base.exists():
                bak.rename(base)
        for _, staging in items:
            shutil.rmtree(staging, ignore_errors=True)
        journal.unlink(missing_ok=True)
        raise
    journal.unlink(missing_ok=True)                 # ← 提交点
    for bak in backups.values():
        shutil.rmtree(bak, ignore_errors=True)


def _rollback_swap_group(journal: Path) -> None:
    '回滚一组未提交的跨表切换(日志还在 ⇒ 没走到提交点), 然后删掉日志'
    parent = journal.parent
    try:
        members = json.loads(journal.read_text(encoding="utf-8")).get("members") or []
    except Exception as e:
        logger.warning("跨表切换日志损坏, 无法整组回滚(已清理): %s: %s", journal, e)
        journal.unlink(missing_ok=True)
        return
    for name in members:
        base, bak = parent / name, parent / (name + ".bak")
        try:
            if base.exists():
                shutil.rmtree(base, ignore_errors=True)
            if _dir_has_data(bak):
                bak.rename(base)
            else:
                shutil.rmtree(bak, ignore_errors=True)
            shutil.rmtree(parent / (name + ".staging"), ignore_errors=True)
        except Exception as e:
            logger.warning("跨表切换回滚失败 %s(不阻断启动): %s", base, e)
    journal.unlink(missing_ok=True)
    logger.warning("跨表切换未提交(事务日志 %s 仍在), 已把 %s 整组回滚到旧版本",
                   journal.name, members)


def _recover_swap_groups(base: Path) -> None:
    """启动时回滚所有**包含 base 这张表**的未提交跨表切换事务。"""
    try:
        journals = sorted(base.parent.glob(f"{_SWAP_JOURNAL_PREFIX}*{_SWAP_JOURNAL_SUFFIX}"))
    except Exception:
        return
    for journal in journals:
        try:
            members = json.loads(journal.read_text(encoding="utf-8")).get("members") or []
        except Exception:
            _rollback_swap_group(journal)   # 损坏日志: 内部会记警告并清掉
            continue
        if base.name in members:
            _rollback_swap_group(journal)


def recover_staged_dir(base) -> None:
    '启动时崩溃恢复: 收敛 `atomic_swap_dir` 可能留下的 base/.bak/.staging 三态残局'
    base = Path(base)
    _recover_swap_groups(base)

    backup = base.parent / (base.name + ".bak")
    staging = base.parent / (base.name + ".staging")
    _has_data = _dir_has_data

    try:
        if not _has_data(base) and _has_data(backup):
            if base.exists():
                shutil.rmtree(base, ignore_errors=True)
            backup.rename(base)
            logger.warning("%s 启动恢复: base 无有效数据, 已从 .bak 还原(上次全量重建中途被杀)", base)
        elif _has_data(base) and backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    except Exception as e:
        logger.warning("%s 目录恢复失败(不阻断启动): %s", base, e)
