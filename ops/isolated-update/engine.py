"""A local Docker transport restricted to this disposable lab's namespace."""

import hashlib
import http.client
import json
import os
import re
import subprocess
import tarfile

from update import DIGEST, Rejected, need, sha


class Docker:
    def __init__(self, root, port, namespace):
        need(re.fullmatch(r"lab-[0-9a-f]{12}", namespace) and 1024 < port < 65536, "namespace")
        self.namespace = namespace
        self.port = port
        self.repository = f"127.0.0.1:{port}/{namespace}/demo"
        self.root = root.resolve()
        self.config = self.root / "empty-client"
        self.config.mkdir()
        self.created = set()

    def cli(self, *args, missing=False):
        # Never inherit a login helper, remote host, context, proxy or TLS configuration.
        r = subprocess.run(
            ["docker", "--host", "unix:///var/run/docker.sock", "--config", str(self.config), *args],
            env={"PATH": os.environ["PATH"], "HOME": str(self.config)},
            capture_output=True,
            stdin=subprocess.DEVNULL,
            check=False,
            timeout=70,
        )
        if r.returncode:
            if missing and b"No such" in r.stderr:
                return ""
            raise Rejected("docker-" + args[0] + ": " + r.stderr.decode(errors="replace")[-350:])
        return r.stdout.decode().strip()

    def manifest(self, ref):
        prefix = self.repository + "@"
        need(ref.startswith(prefix) and re.fullmatch(DIGEST, ref[len(prefix) :]), "registry-ref")
        digest = ref[len(prefix) :]
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(
                "GET",
                f"/v2/{self.namespace}/demo/manifests/{digest}",
                headers={
                    "Accept": "application/vnd.docker.distribution.manifest.v2+json, application/vnd.oci.image.manifest.v1+json"
                },
            )
            response = conn.getresponse()
            raw = response.read()
            need(
                response.status == 200
                and response.getheader("Docker-Content-Digest") == digest
                and "sha256:" + hashlib.sha256(raw).hexdigest() == digest,
                "registry-integrity",
            )
            doc = json.loads(raw)
            need(doc["schemaVersion"] == 2 and "layers" in doc, "single-platform-required")
            return doc["config"]["digest"]
        finally:
            conn.close()

    def verify_image(self, image):
        image.validate(self.repository)
        (info,) = json.loads(self.cli("image", "inspect", image.ref))
        labels = info["Config"]["Labels"]
        need(
            image.ref in info["RepoDigests"]
            and info["Id"] == image.id
            and (info["Os"], info["Architecture"]) == ("linux", "amd64")
            and labels["org.opencontainers.image.version"] == image.version
            and labels["org.opencontainers.image.revision"] == image.revision
            and labels["isolated.fixture"] == self.namespace,
            "image-identity",
        )
        return info

    def pull(self, image):
        image.validate(self.repository)
        need(self.manifest(image.ref) == image.id, "registry-config-mismatch")
        result = self.cli("pull", image.ref)
        need(image.ref.split("@")[1] in result, "pull-digest")
        self.verify_image(image)

    def cleanup(self):
        for name in sorted(self.created):
            self.cli("rm", "-f", name, missing=True)


class Host:
    def __init__(self, docker, scenario):
        need(scenario in ("success", "failure", "untouched"), "unknown-instance")
        self.engine = docker
        self.repository = docker.repository
        self.target = docker.namespace + "-" + scenario
        self.root = docker.root / scenario
        self.state = self.root / "state"
        self.state.mkdir(parents=True)

    def inspect(self, name, missing=False):
        need(name in self.engine.created, "foreign-container")
        raw = self.engine.cli("container", "inspect", name, missing=missing)
        if not raw:
            return None
        (row,) = json.loads(raw)
        need(
            row["Config"]["Labels"].get("lab.instance") == self.target and row["Name"] == "/" + name,
            "container-owner",
        )
        return row

    def start_image(self, name, image, state):
        need(
            name in (self.target, self.target + "-restore")
            and state.is_relative_to(self.root)
            and state.resolve() == state
            and not (state / "data").is_symlink(),
            "unexpected-destination",
        )
        self.engine.verify_image(image)
        cmd = [
            "run",
            "--pull=never",
            "-d",
            "--name",
            name,
            "--label",
            "lab.instance=" + self.target,
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--pids-limit=48",
            "--memory=160m",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,nodev,size=4m,mode=1777",
            "--mount",
            f"type=bind,src={state}/data,dst=/data",
            "--mount",
            f"type=bind,src={state}/settings.json,dst=/settings.json,readonly",
            image.ref,
        ]
        self.engine.created.add(name)
        self.engine.cli(*cmd)

    def check(self, name, image, running):
        self.engine.verify_image(image)
        container = self.inspect(name)
        need(
            container["State"]["Running"] is running
            and container["Image"] == image.id
            and container["Config"]["Image"] == image.ref
            and container["HostConfig"]["ReadonlyRootfs"]
            and container["HostConfig"]["NetworkMode"] == "none",
            "container-identity",
        )
        binds = {
            m["Destination"]: (m["Source"], m["RW"]) for m in container["Mounts"] if m["Type"] == "bind"
        }
        base = self.state if name != self.target + "-restore" else self.trial
        need(
            binds
            == {
                "/data": (str(base / "data"), True),
                "/settings.json": (str(base / "settings.json"), False),
            },
            "wrong-mounts",
        )
        return {
            "ref": container["Config"]["Image"],
            "id": container["Image"],
            "container": container["Id"],
            "revision": container["Config"]["Labels"]["org.opencontainers.image.revision"],
            "version": container["Config"]["Labels"]["org.opencontainers.image.version"],
            "started": container["State"]["StartedAt"],
            "mounts_verified": True,
        }

    def identity(self, name, image):
        return self.check(name, image, True)

    def kept(self, name, image):
        return self.check(name, image, False)

    def probe(self, name):
        row = self.inspect(name)
        return json.loads(
            self.engine.cli("exec", row["Id"], "/bin/python", "-I", "-B", "/fixture.py", "probe")
        )

    def inject(self):
        row = self.inspect(self.target)
        self.engine.cli(
            "exec", row["Id"], "/bin/python", "-I", "-B", "/fixture.py", "late-write-and-reject"
        )

    def stop(self, name):
        cid = self.inspect(name)["Id"]
        self.engine.cli("stop", "-t", "3", cid)
        need(self.inspect(name)["State"]["Running"] is False, "stop-failed")

    def resume(self, name, image):
        row = self.inspect(name)
        need(row["Config"]["Image"] == image.ref and row["Image"] == image.id, "resume-mismatch")
        if not row["State"]["Running"]:
            self.engine.cli("start", row["Id"])

    def rename(self, old, new):
        need(new in (self.target, self.target + "-kept", self.target + "-failed"), "unexpected-name")
        row = self.inspect(old)
        need(not row["State"]["Running"], "rename-running")
        self.engine.cli("rename", row["Id"], new)
        self.engine.created.add(new)

    def park_failed(self, name, image, dest):
        row = self.inspect(name, missing=True)
        if row is not None:
            need(row["Image"] == image.id and row["Config"]["Image"] == image.ref, "foreign-image")
            if row["State"]["Running"]:
                self.stop(name)
            self.rename(name, dest)

    def discard_trial(self, name):
        if name in self.engine.created:
            row = self.inspect(name, missing=True)
            if row:
                self.engine.cli("rm", "-f", row["Id"])

    def save(self, image, directory):
        self.trial = directory / "trial"
        archive = directory / "old.tar"
        self.engine.cli("image", "save", "--output", str(archive), image.id)
        with tarfile.open(archive) as tar:
            (item,) = json.load(tar.extractfile("manifest.json"))
            config = tar.extractfile(item["Config"]).read()
            need(
                "sha256:" + hashlib.sha256(config).hexdigest() == image.id and item["Layers"],
                "archive-config",
            )
            for layer in item["Layers"]:
                need(tar.getmember(layer).size > 0, "empty-layer")
        return sha(archive)
