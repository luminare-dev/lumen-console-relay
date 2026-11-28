"""The device API (JSON over HTTP; TLS comes from the reverse proxy). See docs/api.md.

Pairing: a device registers with a one-time pairing code (lumen-relay pair) or, if set, the
long-lived RELAY_REGISTRATION_SECRET. It gets back a device token, shown once and stored by the
relay only as a hash; every later call sends it as "Authorization: Bearer". Devices never send
or receive panel keys.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, crypto, messages
from .config import Config
from .engine import Engine
from .evaluate import Alert
from .store import EVENTS, TRANSPORTS, Store
from .transports import Push

log = logging.getLogger("lumen_relay.api")

MAX_BODY = 16 * 1024
LABEL_RE = re.compile(r"^[^\x00-\x1f\x7f]{0,60}$")


class RateLimiter:
    """Token buckets per key; the table is cleared when it grows past `max_keys`."""

    def __init__(self, rate_per_minute: float, burst: int, clock=time.monotonic, max_keys: int = 10000):
        self.rate = rate_per_minute / 60.0
        self.burst = burst
        self.clock = clock
        self.max_keys = max_keys
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = self.clock()
        with self._lock:
            if len(self._buckets) > self.max_keys:
                self._buckets.clear()
            tokens, last = self._buckets.get(key, (float(self.burst), now))
            tokens = min(float(self.burst), tokens + (now - last) * self.rate)
            if tokens < 1.0:
                self._buckets[key] = (tokens, now)
                return False
            self._buckets[key] = (tokens - 1.0, now)
            return True

    def available(self, key: str) -> float:
        """Tokens left for `key`, without spending one."""
        now = self.clock()
        with self._lock:
            tokens, last = self._buckets.get(key, (float(self.burst), now))
            return min(float(self.burst), tokens + (now - last) * self.rate)


class ApiError(Exception):
    def __init__(self, status: int, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.status = status
        self.code = code
        self.detail = detail


class Relay:
    """What the handler needs, built once by the server."""

    def __init__(self, store: Store, engine: Engine, config: Config):
        self.store = store
        self.engine = engine
        self.config = config
        self.api_limit = RateLimiter(120, 30)
        self.pair_limit = RateLimiter(config.pair_attempts_per_minute, config.pair_attempts_per_minute)
        self.pair_failures = RateLimiter(50 / 60, 50)  # all clients together: 50 failed pairings per hour
        self.test_limit = RateLimiter(0.3, 3)

    def info(self) -> dict:
        t = self.config.transports
        return {
            "name": "lumen-console-relay",
            "version": __version__,
            "transports": t,
            "ntfy": {"url": self.config.ntfy_url, "prefix": self.config.ntfy_topic_prefix} if "ntfy" in t else None,
            "events": list(EVENTS),
            "pollSeconds": self.config.poll_seconds,
        }

    # --- devices -----------------------------------------------------------------------------

    def register(self, body: dict, ip: str) -> tuple[int, dict]:
        if self.pair_failures.available("all") < 1.0:
            raise ApiError(429, "pairingLocked", "too many failed pairings on this relay; try again later")
        if not self.pair_limit.allow(f"pair:{ip}"):
            raise ApiError(429, "rateLimited", "too many pairing attempts; wait a minute")
        code = str(body.get("pairing", ""))[:200]
        transport = body.get("transport")
        address = str(body.get("address", ""))[:200]
        language = body.get("language") if body.get("language") in messages.MESSAGES else "en"
        platform = body.get("platform") if body.get("platform") in ("ios", "android", "web", "other") else "other"
        label = str(body.get("label", ""))[:60]
        if transport not in TRANSPORTS or transport not in self.engine.transports:
            raise ApiError(400, "transport", f"transport must be one of {', '.join(self.engine.transports)}")
        if transport == "ntfy" and not address:
            # The relay picks the topic: 24 random characters, so nobody can guess it.
            address = self.config.ntfy_topic_prefix + crypto.token(18)
        reason = self.engine.transports[transport].validate(address)
        if reason:
            raise ApiError(400, "address", reason)
        if not LABEL_RE.match(label):
            raise ApiError(400, "label", "the label has control characters")
        panels: list[str] | None = None
        if self.config.registration_secret and crypto.same(code, self.config.registration_secret):
            panels = ["*"]
        elif code:
            panels = self.store.use_pairing(crypto.normalize_code(code))
        if panels is None:
            self.pair_failures.allow("all")
            if self.pair_failures.available("all") < 1.0:
                log.warning("pairing locked: too many failed attempts")
            log.info("pairing refused from %s", ip)
            raise ApiError(403, "pairing", "the pairing code is wrong, used or expired")
        device_id = crypto.token(9)
        device_token = crypto.token(32)
        self.store.add_device(device_id, device_token, transport, address, platform, label, language, panels)
        visible = [p for p in self.store.panels() if "*" in panels or p.id in panels]
        self.store.set_subscriptions(device_id, {p.id: list(EVENTS) for p in visible})
        log.info("device %s registered (%s, %s)", device_id, transport, platform)
        return 201, {"deviceId": device_id, "deviceToken": device_token, **self.device_view(device_id)}

    def device_view(self, device_id: str) -> dict:
        device = self.store.device(device_id)
        if device is None:
            raise ApiError(401, "device", "unknown device")
        subs = self.store.subscriptions(device_id)
        panels = []
        for p in self.store.panels():
            if not device.may_see(p.id):
                continue
            panels.append({**p.public(), "events": subs.get(p.id, []), "lastPollAt": p.last_poll_at,
                           "lastError": p.last_error, "enabled": p.enabled})
        topic = {"ntfyTopic": device.address} if device.transport == "ntfy" else {}
        return {"device": {"id": device.id, "transport": device.transport, "label": device.label, **topic,
                           "language": device.language, "platform": device.platform, "disabled": device.disabled,
                           "createdAt": device.created_at},
                "panels": panels, "relay": self.info()}

    def update(self, device_id: str, body: dict) -> dict:
        device = self.store.device(device_id)
        if device is None:
            raise ApiError(401, "device", "unknown device")
        if "address" in body:
            address = str(body["address"])[:200]
            reason = self.engine.transports[device.transport].validate(address) \
                if device.transport in self.engine.transports else "transport is off"
            if reason:
                raise ApiError(400, "address", reason)
            self.store.update_device(device_id, address=address)
        if "language" in body:
            if body["language"] not in messages.MESSAGES:
                raise ApiError(400, "language", "language must be en or de")
            self.store.update_device(device_id, language=body["language"])
        if "label" in body:
            label = str(body["label"])[:60]
            if not LABEL_RE.match(label):
                raise ApiError(400, "label", "the label has control characters")
            self.store.update_device(device_id, label=label)
        if "subscriptions" in body:
            subs = body["subscriptions"]
            if not isinstance(subs, dict) or len(subs) > 100:
                raise ApiError(400, "subscriptions", "subscriptions must map panel ids to event lists")
            known = {p.id for p in self.store.panels()}
            clean: dict[str, list[str]] = {}
            for panel_id, events in subs.items():
                if panel_id not in known or not device.may_see(panel_id):
                    raise ApiError(400, "subscriptions", f"unknown panel {str(panel_id)[:40]}")
                if not isinstance(events, list) or any(e not in EVENTS for e in events):
                    raise ApiError(400, "subscriptions", f"events must be from {', '.join(EVENTS)}")
                if events:
                    clean[panel_id] = sorted(set(events), key=EVENTS.index)
            self.store.set_subscriptions(device_id, clean)
        return self.device_view(device_id)

    def test(self, device_id: str) -> dict:
        device = self.store.device(device_id)
        if device is None:
            raise ApiError(401, "device", "unknown device")
        if not self.test_limit.allow(f"test:{device_id}"):
            raise ApiError(429, "rateLimited", "three tests per ten minutes")
        relay = self.config.public_url or "relay"
        push = Push(messages.title("warning", device.language), messages.text("test", device.language, relay=relay),
                    "warning", {})
        ok = self.engine.send(device, push, force=True)
        if not ok:
            raise ApiError(502, "push", "the push transport refused the message; see the relay log")
        return {"sent": True}

    def open_alerts(self, device_id: str) -> dict:
        device = self.store.device(device_id)
        if device is None:
            raise ApiError(401, "device", "unknown device")
        subs = self.store.subscriptions(device_id)
        out = []
        for panel in self.store.panels():
            if panel.id not in subs:
                continue
            for a in self.store.alerts(panel.id).values():
                alert = Alert(a.alert_id, a.kind, a.severity, a.params)
                out.append({"panel": panel.id, "origin": panel.origin, "id": a.alert_id, "kind": a.kind,
                            "severity": a.severity, "params": a.params, "openedAt": a.opened_at,
                            "text": messages.alert_text(alert, panel.name, device.language)})
        return {"alerts": out}


class Handler(BaseHTTPRequestHandler):
    server_version = "lumen-console-relay"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 15  # seconds per socket read; a slow client cannot hold a thread for long
    relay: Relay  # set on the subclass by make_server

    def log_message(self, fmt, *args):  # noqa: A003 - BaseHTTPRequestHandler API
        log.debug("%s %s", self.client_ip(), fmt % args)

    def client_ip(self) -> str:
        if self.relay.config.trust_proxy:
            forwarded = self.headers.get("X-Forwarded-For", "")
            if forwarded:
                return forwarded.split(",")[-1].strip()[:64]
        return self.client_address[0]

    def send_json(self, status: int, payload: dict | None) -> None:
        body = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def body(self) -> dict:
        if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
            raise ApiError(415, "contentType", "send application/json")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ApiError(400, "length", "bad Content-Length") from exc
        if length > MAX_BODY:
            raise ApiError(413, "tooLarge", "the body is limited to 16 KiB")
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError as exc:
            raise ApiError(400, "json", "the body is not JSON") from exc
        if not isinstance(data, dict):
            raise ApiError(400, "json", "the body must be a JSON object")
        return data

    def device_id(self) -> str:
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or len(auth) > 200:
            raise ApiError(401, "device", "send Authorization: Bearer <device token>")
        device = self.relay.store.device_by_token(auth[7:].strip())
        if device is None:
            raise ApiError(401, "device", "unknown device token")
        return device.id

    def route(self) -> None:
        path = self.path.split("?", 1)[0]
        method = self.command
        r = self.relay
        if path == "/healthz" and method in ("GET", "HEAD"):
            return self.send_json(200, {"ok": True})
        if not r.api_limit.allow(f"api:{self.client_ip()}"):
            raise ApiError(429, "rateLimited", "too many requests")
        if path == "/v1/info" and method == "GET":
            return self.send_json(200, r.info())
        if path == "/v1/devices" and method == "POST":
            status, payload = r.register(self.body(), self.client_ip())
            return self.send_json(status, payload)
        if path == "/v1/device":
            if method == "GET":
                return self.send_json(200, r.device_view(self.device_id()))
            if method == "PUT":
                device_id = self.device_id()
                return self.send_json(200, r.update(device_id, self.body()))
            if method == "DELETE":
                r.store.remove_device(self.device_id())
                return self.send_json(204, None)
        if path == "/v1/device/test" and method == "POST":
            return self.send_json(200, r.test(self.device_id()))
        if path == "/v1/device/alerts" and method == "GET":
            return self.send_json(200, r.open_alerts(self.device_id()))
        raise ApiError(404, "notFound", "no such endpoint")

    def handle_any(self) -> None:
        try:
            self.route()
        except ApiError as exc:
            if exc.status == 401:
                r = self.relay
                if not r.pair_limit.allow(f"auth:{self.client_ip()}"):
                    exc = ApiError(429, "rateLimited", "too many requests")
            self.send_json(exc.status, {"error": exc.code, "detail": exc.detail or HTTPStatus(exc.status).phrase})
        except Exception:  # noqa: BLE001 - never leak a traceback to a client
            log.exception("request failed: %s %s", self.command, self.path.split("?", 1)[0])
            self.send_json(500, {"error": "internal", "detail": "see the relay log"})

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = handle_any  # noqa: N815


def make_server(relay: Relay) -> ThreadingHTTPServer:
    handler = type("RelayHandler", (Handler,), {"relay": relay})
    server = ThreadingHTTPServer((relay.config.listen_host, relay.config.listen_port), handler)
    server.daemon_threads = True
    return server
