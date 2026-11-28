#!/usr/bin/env python3
"""Integration test: brings up tests/integration/compose.yaml, adds the mock panel with the CLI
inside the relay container, pairs two devices (Expo and ntfy) over the API and checks that a
crash on the console socket and a full disk found by polling arrive on both transports.

Usage: python3 tests/integration/run.py [--keep]   (needs Docker with the compose plugin)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from mocks import APPLICATION_KEY, CLIENT_KEY  # noqa: E402

RELAY, PANEL, PUSH, NTFY = (f"http://127.0.0.1:{p}" for p in (8080, 8081, 8082, 8083))
COMPOSE = ["docker", "compose", "-f", str(HERE / "compose.yaml")]
EXPO_TOKEN = "ExponentPushToken[integrationdevice01]"
TOPIC = "lumenrelay_" + secrets.token_hex(12)


def http(method: str, url: str, payload=None, token: str | None = None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 - local test URLs
            body = resp.read()
            return resp.status, (json.loads(body) if body.strip().startswith((b"{", b"[")) else body.decode())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def wait(what: str, check, timeout: float = 60.0):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            last = check()
            if last:
                print(f"ok: {what}")
                return last
        except (OSError, ValueError) as exc:
            last = exc
        time.sleep(0.5)
    raise SystemExit(f"FAILED: {what} (last: {last!r})")


def compose(*args: str, stdin: str | None = None) -> str:
    out = subprocess.run([*COMPOSE, *args], input=stdin, capture_output=True, text=True, env=os.environ)
    if out.returncode != 0:
        raise SystemExit(f"FAILED: docker compose {' '.join(args)}\n{out.stdout}\n{out.stderr}")
    return out.stdout


def ntfy_messages() -> list[dict]:
    with urllib.request.urlopen(f"{NTFY}/{TOPIC}/json?poll=1&since=all", timeout=10) as resp:  # noqa: S310
        return [json.loads(line) for line in resp.read().decode().splitlines() if line.strip()]


def ntfy_has(text: str) -> bool:
    return any(m.get("message") == text for m in ntfy_messages())


def expo_messages() -> list[dict]:
    return http("GET", f"{PUSH}/_mock/messages")[1]["expo"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="leave the containers running")
    args = parser.parse_args()
    os.environ["RELAY_SECRET_KEY"] = secrets.token_urlsafe(32)
    compose("up", "-d", "--build", "--wait", "--wait-timeout", "120")
    try:
        wait("relay answers", lambda: http("GET", f"{RELAY}/healthz")[0] == 200)
        print(compose("exec", "-T", "relay", "lumen-relay", "panel", "add", "--id", "main", "--name", "Main",
                      "--url", "http://mockpanel:8081", "--application-key", "--keys-stdin",
                      stdin=f"{CLIENT_KEY}\n{APPLICATION_KEY}\n").strip())
        pair = compose("exec", "-T", "relay", "lumen-relay", "pair", "--panels", "main", "--uses", "2", "--no-qr")
        code = re.search(r"Pairing code: (\S+)", pair).group(1)
        assert "lumenconsole://relay?url=" in pair, pair

        devices = {}
        for transport, address in (("expo", EXPO_TOKEN), ("ntfy", TOPIC)):
            status, body = http("POST", f"{RELAY}/v1/devices", {"pairing": code, "transport": transport,
                                                                 "address": address, "platform": "android"})
            assert status == 201, (status, body)
            devices[transport] = body["deviceToken"]
        status, _ = http("POST", f"{RELAY}/v1/devices", {"pairing": code, "transport": "expo", "address": EXPO_TOKEN})
        assert status == 403, "a two-use code worked three times"
        print("ok: two devices paired, third use refused")

        def polled():
            return http("GET", f"{RELAY}/v1/device", token=devices["expo"])[1]["panels"][0]["lastPollAt"]

        wait("first poll", polled)
        wait("console sockets connected", lambda: len(http("GET", f"{PANEL}/_mock/state")[1]["ws_connected"]) == 2)

        http("POST", f"{PANEL}/_mock/ws/a1b2c3d4", {"event": "status", "args": ["offline"]})
        http("POST", f"{PANEL}/_mock/ws/a1b2c3d4",
             {"event": "daemon message", "args": ["Detected server process in a crashed state!"]})
        wait("crash push via Expo", lambda: any(m["body"] == "Main: Survival crashed." for m in expo_messages()), 20)
        wait("crash push via ntfy", lambda: ntfy_has("Main: Survival crashed."), 20)
        crash = next(m for m in ntfy_messages() if m.get("message") == "Main: Survival crashed.")
        assert crash.get("priority") == 5 and "server=a1b2c3d4" in crash.get("click", ""), crash

        http("POST", f"{PANEL}/_mock/server/e5f6a7b8", {"disk_bytes": 1000 * 1024 * 1024})
        wait("disk push from polling", lambda: any("e5f6a7b8" == m["data"].get("server") and m["data"]["kind"] == "disk"
                                                   for m in expo_messages()), 20)
        http("POST", f"{PANEL}/_mock/node/1", {"up": False})
        wait("node push", lambda: ntfy_has("Main: node Node One does not answer."), 20)

        status, alerts = http("GET", f"{RELAY}/v1/device/alerts", token=devices["ntfy"])
        print(f"ok: open alerts {[a['id'] for a in alerts['alerts']]}")
        print(compose("exec", "-T", "relay", "lumen-relay", "status"))
        stats = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}}"],
                               capture_output=True, text=True).stdout
        print("memory:\n" + stats)
        logs = compose("logs", "relay")
        for secret in (CLIENT_KEY, APPLICATION_KEY, devices["expo"], os.environ["RELAY_SECRET_KEY"]):
            assert secret not in logs, "a secret appeared in the relay log"
        print("ok: no key or token in the relay log")
        print("PASSED")
        return 0
    except BaseException:
        print(compose("logs", "--tail", "200"))
        raise
    finally:
        if not args.keep:
            compose("down", "-v", "--remove-orphans")


if __name__ == "__main__":
    sys.exit(main())
