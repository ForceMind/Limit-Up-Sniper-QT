"""One disposable runner. Nothing is pushed outside its loopback registry."""

import argparse
import contextlib
import hashlib
import http.client
import json
import os
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
from dataclasses import asdict, replace
from pathlib import Path

from engine import Docker, Host
from update import (
    Image,
    Plan,
    Rejected,
    accept,
    apply,
    files,
    need,
    now,
    state_check,
    write,
)


@contextlib.contextmanager
def registry(root, executable):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = root / "registry.yml"
    config.write_text(f"""version: 0.1
log:
  level: error
storage:
  filesystem:
    rootdirectory: {root}/blobs
http:
  addr: 127.0.0.1:{port}
""")
    proc = subprocess.Popen(
        [executable, "serve", str(config)],
        env={"HOME": str(root), "PATH": os.environ["PATH"]},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(60):
            need(proc.poll() is None, "registry-start")
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                need(
                    c.request("GET", "/v2/") is None and c.getresponse().status == 200,
                    "registry-health",
                )
                c.close()
                break
            except ConnectionRefusedError:
                time.sleep(0.15)
        else:
            raise Rejected("registry-timeout")
        yield port
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def runtime(dest):
    # Build FROM scratch using only the runner's distro Python runtime, no registry base image.
    executable = Path(sys.executable).resolve()
    lib = Path(sysconfig.get_path("stdlib"))
    need(executable.parent == Path("/usr/bin") and lib.parent == Path("/usr/lib"), "use-system-python")
    modules = sorted(
        p
        for p in lib.rglob("*.py")
        if not set(p.parts)
        & {"site-packages", "dist-packages", "test", "tests", "ensurepip", "idlelib", "venv", "tkinter"}
    )
    extensions = sorted((lib / "lib-dynload").glob("*.so"))
    deps = set()
    for binary in [executable, *extensions]:
        result = subprocess.run(["ldd", str(binary)], capture_output=True, text=True, check=True)
        deps.update(Path(x) for x in re.findall(r"(?<!\S)(/\S+)\s+\(", result.stdout))
    with tarfile.open(dest, "w", dereference=True) as tar:
        tar.add(executable, arcname="bin/python")
        for path in [*modules, *extensions, *sorted(deps)]:
            need(path.is_file() and path.parts[1] in ("usr", "lib", "lib64"), "runtime-file")
            tar.add(path, arcname=str(path).lstrip("/"), recursive=False)


def build(docker, ctx, version):
    source = (
        Path(__file__)
        .with_name("fixture.py")
        .read_bytes()
        .replace(b"FIXTURE_VERSION", version.encode())
    )
    revision = hashlib.sha1(b"blob %d\0" % len(source) + source).hexdigest()
    (ctx / "fixture.py").write_bytes(source)
    (ctx / "Dockerfile").write_text(f"""FROM scratch
ADD python.tar /
COPY fixture.py /fixture.py
LABEL org.opencontainers.image.version="{version}" org.opencontainers.image.revision="{revision}" isolated.fixture="{docker.namespace}"
ENTRYPOINT ["/bin/python","-I","-B","-S","/fixture.py"]
""")
    tag = docker.repository + ":" + version
    docker.cli(
        "build",
        "--network=none",
        "--platform=linux/amd64",
        "--provenance=false",
        "--sbom=false",
        "-t",
        tag,
        str(ctx),
    )
    config = docker.cli("image", "inspect", "-f", "{{.Id}}", tag)
    result = docker.cli("push", tag)
    found = re.findall(r"digest: (sha256:[a-f0-9]{64})", result)
    need(len(found) == 1, "push-digest")
    image = Image(version, revision, docker.repository + "@" + found[0], config)
    docker.cli("image", "rm", tag)
    docker.pull(image)
    return image


def seed(host, old):
    data = host.state / "data"
    data.mkdir()
    write(host.state / "settings.json", {"role": "api", "target": host.target, "schema": 1})
    write(data / "tasks.json", {"queued": 0, "running": 0})
    with sqlite3.connect(data / "demo.sqlite") as db:
        db.execute("create table samples(n integer primary key,units integer not null)")
        db.executemany("insert into samples values(?,?)", [(1, 20), (2, 22)])
    host.start_image(host.target, old, host.state)
    accept(host.probe(host.target), old, host.target, state_check(host.state, host.target))


def handoff(plan):
    # Never mutate a real receipt. This format cannot be submitted to a production consumer.
    return {"schema": "lab/1", "mode": "isolated", "deployable": False, **asdict(plan)}


def blocked(host, plan, claimed, reason):
    try:
        apply(host, plan, claimed)
    except Rejected as error:
        need(str(error) == reason, "unexpected-rejection")
        return reason
    raise AssertionError("request was not rejected")


def negative_cases(host, plan):
    before = host.identity(host.target, plan.rollback)
    wrong = replace(plan.image, ref=plan.image.ref.split("@")[0] + ":current")
    hits = {"tag": blocked(host, replace(plan, image=wrong), handoff(plan), "digest-only")}
    hits["target"] = blocked(
        host, replace(plan, target=plan.target + "-else"), handoff(plan), "wrong-target"
    )
    hits["altered"] = blocked(host, plan, {**handoff(plan), "deployable": True}, "receipt-mismatch")
    wrong = replace(plan.image, ref=plan.rollback.ref)
    hits["tampered"] = blocked(host, plan, handoff(replace(plan, image=wrong)), "receipt-mismatch")
    invalid = replace(
        plan,
        nonce=secrets.token_hex(16),
        image=replace(plan.image, ref=plan.repository + "@sha256:" + "0" * 64),
    )
    rejected = apply(host, invalid, handoff(invalid))
    need(
        rejected["result"] == "rejected" and rejected["failure"] == "registry-integrity",
        "registry-negative: " + str(rejected.get("failure")),
    )
    hits["absent_digest"] = rejected["failure"]
    need(host.identity(host.target, plan.rollback) == before, "negative-touched-service")
    missing = replace(plan, nonce=secrets.token_hex(16))
    outcome = apply(
        host,
        missing,
        handoff(missing),
        before_restore=lambda folder: (folder / "settings.json").unlink(),
    )
    need(
        outcome["result"] == "aborted-before-switch"
        and outcome["failure"] == "incomplete-state"
        and all(e["event"] != "switched" for e in outcome["events"])
        and host.identity(host.target, plan.rollback)["container"] == before["container"],
        "unsafe-switch: " + str((outcome.get("failure"), outcome.get("recovery_error"))),
    )
    hits["missing_backup"] = {
        "failure": outcome["failure"],
        "result": outcome["result"],
        "steps": [e["event"] for e in outcome["events"]],
    }
    return hits


def scenario(docker, old, new, mode):
    host = Host(docker, mode)
    seed(host, old)
    plan = Plan(
        host.target, docker.repository, "fixture-" + host.target, secrets.token_hex(16), new, old
    )
    receipt_path = host.root / "handoff.json"
    write(receipt_path, handoff(plan))
    receipt = json.loads(receipt_path.read_bytes())
    checks = negative_cases(host, plan) if mode == "success" else {}
    before = host.identity(host.target, old)
    original_files = files(host.state)
    callback = Host.inject if mode == "failure" else None
    report = apply(host, plan, receipt, after_switch=callback)
    print(
        "TRANSACTION",
        mode,
        report["result"],
        report.get("failure"),
        report.get("recovery_error"),
        flush=True,
    )
    events = {r["event"]: r for r in report["events"]}
    need("backup-verified" in events and events["switched"]["identity"]["ref"] == new.ref, "no-switch")
    if mode == "failure":
        need(
            report["result"] == "rolled-back"
            and report["failure"] == "business-smoke"
            and events["after"]["probe"]["/health"][0] == 200
            and events["after"]["probe"]["/smoke"][0] == 503,
            "wrong-failure",
        )
        need(
            events["recovered"]["identity"]["container"] == before["container"]
            and host.identity(host.target, old)["container"] == before["container"],
            "wrong-rollback",
        )
        need(state_check(host.state, host.target) == {"count": 3, "total": 47}, "later-write-lost")
        need(host.kept(host.target + "-failed", new)["ref"] == new.ref, "failed-service-lost")
    else:
        need(report["result"] == "accepted" and files(host.state) == original_files, "upgrade")
        need(
            host.kept(host.target + "-kept", old)["container"] == before["container"],
            "previous-not-kept",
        )
        host.identity(host.target, new)
    need(files(host.state)["settings.json"] == original_files["settings.json"], "configuration-drift")
    checks["duplicate"] = blocked(host, plan, receipt, "replayed")
    report["negative_checks"] = checks
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--registry-bin", required=True)
    args = parser.parse_args()
    need(
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.geteuid() != 0,
        "disposable-hosted-runner-only",
    )
    with tempfile.TemporaryDirectory(prefix="isolated-") as tmp:
        root = Path(tmp)
        with registry(root, args.registry_bin) as port:
            docker = Docker(root, port, "lab-" + secrets.token_hex(6))
            ctx = root / "ctx"
            ctx.mkdir()
            runtime(ctx / "python.tar")
            try:
                old = build(docker, ctx, "0.1.349-lab")
                new = build(docker, ctx, "0.1.351-lab")
                print("LOCAL_REGISTRY_VERIFIED", old.ref, new.ref, flush=True)
                control = Host(docker, "untouched")
                seed(control, old)
                witness = control.identity(control.target, old)
                baseline = files(control.state)
                report = {
                    "schema": "isolated-update/1",
                    "deployable": False,
                    "commit": os.environ["GITHUB_SHA"],
                    "run_id": int(os.environ["GITHUB_RUN_ID"]),
                    "success": scenario(docker, old, new, "success"),
                    "failure": scenario(docker, old, new, "failure"),
                }
                need(
                    control.identity(control.target, old) == witness
                    and files(control.state) == baseline,
                    "unselected-instance-changed",
                )
                accept(control.probe(control.target), old, control.target, {"count": 2, "total": 42})
                report["unselected_unchanged"] = witness
                report["completed"] = now()
            finally:
                docker.cleanup()
                # The job VM is discarded. No volume, image or credential leaves it.
    print("ISOLATED_EVIDENCE=" + json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    main()
