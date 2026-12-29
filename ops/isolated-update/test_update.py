"""Negative checks with no Docker, network, or non-fixture contents."""

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from rehearse import handoff
from update import (
    Image,
    Plan,
    Rejected,
    accept,
    apply,
    files,
    restore_copy,
    state_check,
    write,
)


class Guards(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        repo = "127.0.0.1:5012/lab-000000000000/demo"
        target = "lab-000000000000-success"
        old = Image("0.1.349-lab", "a" * 40, repo + "@sha256:" + "1" * 64, "sha256:" + "2" * 64)
        new = Image("0.1.351-lab", "b" * 40, repo + "@sha256:" + "3" * 64, "sha256:" + "4" * 64)
        self.plan = Plan(target, repo, "fixture-" + target, "d" * 32, new, old)
        self.host = SimpleNamespace(target=target, repository=repo, root=self.root)

    def test_scope(self):
        p = self.plan
        p.check(handoff(p), p.target)
        for k, v in (
            ("mode", "release"),
            ("deployable", True),
            ("target", "other"),
            ("schema", "lab/2"),
            ("nonce", "a" * 32),
            ("batch", "unknown"),
            ("image", {}),
            ("rollback", None),
        ):
            with self.subTest(field=k), self.assertRaises(Rejected):
                p.check({**handoff(p), k: v}, p.target)
        with self.assertRaises(Rejected):
            p.check(handoff(p), "other")

    def test_image(self):
        p = self.plan
        for image in (
            replace(p.image, version="0.1.351"),
            replace(p.image, revision="1234567"),
            replace(p.image, ref=p.repository + ":current"),
            replace(p.image, ref=p.rollback.ref),
            replace(p.image, ref=p.repository + "@" + p.image.id),
            replace(p.image, id="missing"),
            replace(p.image, ref=p.image.ref.replace("127.0.0.1", "192.0.2.1")),
        ):
            with self.subTest(image=image), self.assertRaises(Rejected):
                other = replace(p, image=image)
                other.check(handoff(other), p.target)

    def test_replay(self):
        p = self.plan
        (self.root / p.nonce).mkdir()
        with self.assertRaisesRegex(Rejected, "replayed"):
            apply(self.host, p, handoff(p))
        (self.root / "in-flight").mkdir()
        with self.assertRaisesRegex(Rejected, "busy"):
            apply(self.host, p, handoff(p))

    def test_restore(self):
        folder = self.root / "snapshot"
        data = folder / "data"
        data.mkdir(parents=True)
        write(folder / "settings.json", {"target": self.plan.target, "role": "api", "schema": 1})
        write(data / "tasks.json", {"running": 0, "queued": 0})
        db = sqlite3.connect(data / "demo.sqlite")
        db.executescript(
            "create table samples(n integer primary key,units integer);insert into samples values(1,20),(2,22)"
        )
        db.close()
        listing = files(folder)
        dest = self.root / "restore"
        self.assertEqual(
            restore_copy(folder, dest, listing, self.plan.target), {"count": 2, "total": 42}
        )
        write(data / "tasks.json", {"running": 1, "queued": 0})
        with self.assertRaisesRegex(Rejected, "backup-mismatch"):
            restore_copy(folder, self.root / "second", listing, self.plan.target)
        with self.assertRaisesRegex(Rejected, "busy"):
            state_check(folder, self.plan.target)
        self.assertEqual(files(dest), listing)

    def test_business_smoke_required(self):
        p = self.plan
        data = {"count": 2, "total": 42}
        probe = {
            "/health": [
                200,
                {
                    "version": p.image.version,
                    "revision": p.image.revision,
                    "mode": "none",
                    "status": "ok",
                    "role": "api",
                    "target": p.target,
                },
            ],
            "/admin/": [200, "<html><title>Isolated admin " + p.image.version + "</title></html>"],
            "/tasks": [200, {"running": 0, "queued": 0}],
            "/data-health": [200, {"integrity": "ok", **data}],
            "/smoke": [200, {"result": "passed", "units": 42}],
        }
        accept(probe, p.image, p.target, data)
        for name in probe:
            with self.subTest(endpoint=name), self.assertRaises(Rejected):
                accept({**probe, name: [503, {}]}, p.image, p.target, data)
        probe["/smoke"][1]["result"] = "skipped"
        with self.assertRaisesRegex(Rejected, "business-smoke"):
            accept(probe, p.image, p.target, data)


if __name__ == "__main__":
    unittest.main()
