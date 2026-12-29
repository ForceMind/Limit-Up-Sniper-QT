"""Synthetic service and in-container HTTP client. No external transport or trading."""

import hashlib
import http.client
import json
import sqlite3
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

VERSION = "FIXTURE_VERSION"
BASE = Path("/data")
CONFIG = Path("/settings.json")
FAULT = Path("/tmp/reject-smoke")


def revision():
    source = Path(__file__).read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(source) + source).hexdigest()


def ledger():
    with sqlite3.connect("file:/data/demo.sqlite?mode=ro", uri=True) as db:
        rows = db.execute("select n, units from samples order by n").fetchall()
        return {
            "integrity": db.execute("pragma integrity_check").fetchone()[0],
            "count": len(rows),
            "total": sum(x[1] for x in rows),
        }


class Demo(BaseHTTPRequestHandler):
    def do_GET(self):
        config = json.loads(CONFIG.read_bytes())
        status = 200
        if self.path == "/admin/":
            raw = ("<html><title>Isolated admin " + VERSION + "</title></html>").encode()
        else:
            if self.path == "/health":
                info = {
                    "status": "ok",
                    "version": VERSION,
                    "revision": revision(),
                    "role": config["role"],
                    "target": config["target"],
                    "mode": "none",
                }
            elif self.path == "/tasks":
                info = json.loads((BASE / "tasks.json").read_bytes())
            elif self.path == "/data-health":
                info = ledger()
            elif self.path == "/smoke":
                state = ledger()
                # A real application-level rejection, while HTTP health is still green.
                passed = not FAULT.exists() and state["total"] == (42 if state["count"] == 2 else 47)
                status = 200 if passed else 503
                info = {"result": "passed" if passed else "rejected", "units": state["total"]}
            else:
                self.send_error(404)
                return
            raw = json.dumps(info).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


def probe():
    result = {}
    for route in ("/health", "/admin/", "/tasks", "/data-health", "/smoke"):
        for retry in range(40):
            try:
                client = http.client.HTTPConnection("127.0.0.1", 3018, timeout=2)
                client.request("GET", route)
                response = client.getresponse()
                content = response.read()
                result[route] = [
                    response.status,
                    content.decode() if route == "/admin/" else json.loads(content),
                ]
                break
            except ConnectionRefusedError:
                if retry == 39:
                    raise
                time.sleep(0.1)
            finally:
                client.close()
    print(json.dumps(result))


if __name__ == "__main__":
    if sys.argv[1:] == ["probe"]:
        probe()
    elif sys.argv[1:] == ["late-write-and-reject"]:
        with sqlite3.connect("file:/data/demo.sqlite?mode=rw", uri=True) as db:
            db.execute("insert into samples values(3,5)")
        FAULT.touch()
    elif not sys.argv[1:]:
        HTTPServer(("127.0.0.1", 3018), Demo).serve_forever()
    else:
        raise SystemExit(2)
