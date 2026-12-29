"""Digest-bound, single-host update transaction for disposable, isolated instances."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

SHA = r"[0-9a-f]{40}"
DIGEST = r"sha256:[0-9a-f]{64}"
HEX32 = r"[0-9a-f]{32}"


class Rejected(RuntimeError):
    pass


def need(ok, reason):
    if not ok:
        raise Rejected(reason)


def sha(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def write(path, value):
    tmp = path.with_suffix(".part")
    with tmp.open("w", encoding="utf8") as f:
        json.dump(value, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class Image:
    version: str
    revision: str
    ref: str
    id: str

    def validate(self, repository):
        need(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-lab", self.version), "bad-version")
        need(re.fullmatch(SHA, self.revision), "bad-revision")
        need(re.fullmatch(re.escape(repository) + "@" + DIGEST, self.ref), "digest-only")
        need(re.fullmatch(DIGEST, self.id) and self.id != self.ref.split("@")[1], "bad-config-id")


@dataclass(frozen=True)
class Plan:
    target: str
    repository: str
    batch: str
    nonce: str
    image: Image
    rollback: Image

    def check(self, receipt, selected_target):
        need(
            re.fullmatch(r"lab-[a-f0-9]{12}-(success|failure)", self.target)
            and self.target == selected_target,
            "wrong-target",
        )
        need(
            re.fullmatch(r"127\.0\.0\.1:[1-9][0-9]{3,4}/lab-[a-f0-9]{12}/demo", self.repository)
            and self.repository.split("/")[1] == self.target.rsplit("-", 1)[0],
            "not-isolated",
        )
        need(
            re.fullmatch(HEX32, self.nonce) and self.batch == "fixture-" + self.target, "wrong-request"
        )
        self.image.validate(self.repository)
        self.rollback.validate(self.repository)
        need(
            self.image.ref != self.rollback.ref
            and self.image.id != self.rollback.id
            and self.image.revision != self.rollback.revision
            and self.image.version != self.rollback.version,
            "identical-release",
        )
        # The independently selected plan is never populated from the incoming receipt.
        need(
            receipt.get("deployable") is False
            and receipt == {**asdict(self), "schema": "lab/1", "mode": "isolated", "deployable": False},
            "receipt-mismatch",
        )


def files(state):
    need(state.is_dir() and not state.is_symlink(), "unsafe-state")
    result = {}
    for path in sorted(state.rglob("*")):
        need(not path.is_symlink() and (path.is_dir() or path.is_file()), "unsafe-member")
        if path.is_file():
            need(path.stat().st_nlink == 1, "linked-member")
            result[path.relative_to(state).as_posix()] = sha(path)
    need(set(result) == {"settings.json", "data/demo.sqlite", "data/tasks.json"}, "incomplete-state")
    return result


def state_check(state, target):
    cfg = json.loads((state / "settings.json").read_bytes())
    need(cfg == {"target": target, "role": "api", "schema": 1}, "configuration")
    need(json.loads((state / "data/tasks.json").read_bytes()) == {"running": 0, "queued": 0}, "busy")
    with closing(sqlite3.connect((state / "data/demo.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        need(db.execute("pragma integrity_check").fetchall() == [("ok",)], "database")
        rows = db.execute("select n,units from samples order by n").fetchall()
    need(rows in ([(1, 20), (2, 22)], [(1, 20), (2, 22), (3, 5)]), "ledger")
    return {"count": len(rows), "total": sum(x[1] for x in rows)}


def restore_copy(backup, dest, manifest, target):
    need(files(backup) == manifest, "backup-mismatch")
    shutil.copytree(backup, dest)
    need(files(dest) == manifest, "restore-mismatch")
    return state_check(dest, target)


def accept(probe, image, target, expected):
    need(
        probe["/health"]
        == [
            200,
            {
                "version": image.version,
                "revision": image.revision,
                "status": "ok",
                "mode": "none",
                "target": target,
                "role": "api",
            },
        ],
        "health-or-identity",
    )
    need(
        probe["/admin/"] == [200, "<html><title>Isolated admin " + image.version + "</title></html>"],
        "admin",
    )
    need(probe["/tasks"] == [200, {"running": 0, "queued": 0}], "busy")
    need(probe["/data-health"] == [200, {"integrity": "ok", **expected}], "data-health")
    need(probe["/smoke"] == [200, {"result": "passed", "units": expected["total"]}], "business-smoke")


def fault_code(exc):
    return str(exc) if isinstance(exc, Rejected) else type(exc).__name__


def apply(host, plan, receipt, *, after_switch=None, before_restore=None):
    """A one-shot local transaction. Only the test harness supplies fault hooks."""
    plan.check(receipt, host.target)
    need(host.repository == plan.repository, "wrong-registry")
    lock = host.root / "in-flight"
    try:
        lock.mkdir()
    except FileExistsError:
        raise Rejected("busy-or-interrupted") from None
    run = host.root / plan.nonce
    try:
        run.mkdir()
    except FileExistsError:
        lock.rmdir()
        raise Rejected("replayed") from None
    report = {"mode": "isolated", "deployable": False, "request": receipt, "events": []}

    def note(event, **evidence):
        report["events"].append({"at": now(), "event": event, **evidence})
        write(run / "report.json", report)

    def verify(stage, instance, image, expected):
        identity = host.identity(instance, image)
        probe = host.probe(instance)
        note(stage, identity=identity, probe=probe)
        accept(probe, image, host.target, expected)

    old = plan.rollback
    new = plan.image
    original = host.target
    held = original + "-kept"
    trial = original + "-restore"
    stopped = renamed = switched = False
    safe = False
    try:
        note("requested")
        initial = state_check(host.state, original)
        manifest = files(host.state)
        verify("before", original, old, initial)
        host.engine.pull(old)
        host.engine.pull(new)
        note("registry-verified", previous=old.ref, requested=new.ref)
        host.identity(original, old)
        stopped = True
        host.stop(original)
        need(files(host.state) == manifest, "state-drift")
        snapshot = run / "snapshot"
        shutil.copytree(host.state, snapshot)
        image_copy = host.save(old, run)
        write(
            run / "restore.json",
            {"previous": asdict(old), "files": manifest, "image_archive": image_copy},
        )
        if before_restore:
            before_restore(snapshot)
        restored = run / "trial"
        need(restore_copy(snapshot, restored, manifest, original) == initial, "restored-data")
        try:
            host.start_image(trial, old, restored)
            verify("restore-test", trial, old, initial)
        finally:
            host.discard_trial(trial)
        need(
            files(host.state) == files(snapshot) == manifest and sha(run / "old.tar") == image_copy,
            "backup-drift",
        )
        note(
            "backup-verified",
            files=manifest,
            archive_sha256=image_copy,
            rollback_ref=old.ref,
            ledger=initial,
        )
        host.rename(original, held)
        renamed = True
        host.start_image(original, new, host.state)
        switched = True
        actual = host.identity(original, new)
        note("switched", identity=actual)
        expected = initial
        if after_switch:
            after_switch(host)
            expected = state_check(host.state, original)
        verify("after", original, new, expected)
        need(files(host.state) == manifest, "unexpected-write")
        host.kept(held, old)
        note("accepted", previous_retained=True)
        report["result"] = "accepted"
        safe = True
    except Exception as error:  # noqa: BLE001 - recover on every transport or acceptance error
        reason = fault_code(error)
        # A broken report sink must never prevent the recovery attempt.
        report["failure"] = reason
        try:
            note("failure", reason=reason, switched=switched)
        except OSError:
            pass
        if stopped:
            try:
                if renamed:
                    host.park_failed(original, new, original + "-failed")
                current = files(host.state)
                for key in ("settings.json", "data/tasks.json"):
                    need(current[key] == manifest[key], "state-incompatible")
                latest = state_check(host.state, original)
                need(latest["count"] >= initial["count"], "lost-rows")
                # Never overwrite live data with a pre-switch copy.
                if renamed:
                    host.rename(held, original)
                host.resume(original, old)
                verify("recovered", original, old, latest)
                need(files(host.state) == current, "recovery-drift")
                report["result"] = "rolled-back" if switched else "aborted-before-switch"
                note("recovery-verified", preserved=current, ledger=latest)
                safe = True
            except Exception as recovery:  # noqa: BLE001 - keep lock and recovery evidence
                report["result"] = "recovery-blocked"
                report["recovery_error"] = fault_code(recovery)
        else:
            report["result"] = "rejected"
            safe = True
    finally:
        report["finished"] = now()
        write(run / "report.json", report)
        if safe:
            lock.rmdir()
    return report
