"""Push transports: Expo's push service and ntfy.

Expo: the app registers an Expo push token (expo-notifications); the relay posts to Expo's push
API, which hands the message to FCM or APNs. An Expo access token is needed only when "enhanced
push security" is on for the Expo project.

ntfy: the app registers a random topic below NTFY_TOPIC_PREFIX on the relay's ntfy server; the
phone subscribes to it in the ntfy app. No Expo account is needed. Taps open the deep link in
the Click header, which the Lumen Console app handles.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urlencode

from .config import Config
from .http import HttpError, request

log = logging.getLogger("lumen_relay.push")

EXPO_TOKEN_RE = re.compile(r"^(?:Exponent|Expo)PushToken\[[A-Za-z0-9_-]{10,100}\]$")


@dataclass
class Push:
    title: str
    body: str
    severity: str = "warning"
    data: dict = field(default_factory=dict)

    def deep_link(self) -> str:
        query = {k: self.data[k] for k in ("origin", "server", "node") if self.data.get(k) not in (None, "")}
        return "lumenconsole://alert" + ("?" + urlencode(query) if query else "")


@dataclass
class Result:
    ok: bool
    gone: bool = False  # the address is no longer valid: the device gets disabled
    detail: str = ""


class Transport:
    name = ""

    def validate(self, address: str) -> str | None:
        """None if the address is acceptable, else the reason."""
        raise NotImplementedError

    def send(self, address: str, push: Push) -> Result:
        raise NotImplementedError


class ExpoTransport(Transport):
    name = "expo"

    def __init__(self, config: Config):
        self.url = config.expo_push_url
        self.token = config.expo_access_token
        self.allow_http = config.insecure_test_mode

    def validate(self, address: str) -> str | None:
        return None if EXPO_TOKEN_RE.match(address) else "not an Expo push token"

    def send(self, address: str, push: Push) -> Result:
        message = {
            "to": address,
            "title": push.title,
            "body": push.body,
            "data": {**push.data, "url": push.deep_link()},
            "priority": "high" if push.severity == "critical" else "default",
            "sound": "default" if push.severity == "critical" else None,
            "channelId": "default",
        }
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            resp = request("POST", self.url, headers, json.dumps([message]).encode(), timeout=15.0,
                           allow_http=self.allow_http)
        except HttpError as exc:
            return Result(False, detail=f"expo: {exc.kind}")
        if resp.status == 429:
            return Result(False, detail="expo: rate limited")
        if resp.status >= 300:
            return Result(False, detail=f"expo: HTTP {resp.status}")
        try:
            ticket = (resp.json() or {}).get("data", [{}])[0]
        except (HttpError, AttributeError, IndexError):
            return Result(False, detail="expo: unreadable answer")
        if ticket.get("status") == "ok":
            return Result(True, detail="expo: ok")
        error = (ticket.get("details") or {}).get("error", "")
        detail = f"expo: {error or ticket.get('message', 'error')}"[:200]
        return Result(False, gone=error == "DeviceNotRegistered", detail=detail)


class NtfyTransport(Transport):
    name = "ntfy"

    def __init__(self, config: Config):
        self.url = config.ntfy_url
        self.token = config.ntfy_token
        self.prefix = config.ntfy_topic_prefix
        self.allow_http = config.insecure_test_mode
        self.topic_re = re.compile(rf"^{re.escape(self.prefix)}[A-Za-z0-9_-]{{16,64}}$")

    def validate(self, address: str) -> str | None:
        if not self.url:
            return "this relay has no ntfy server"
        if self.topic_re.match(address):
            return None
        return f"the topic must start with {self.prefix} and have 16 to 64 more letters or digits"

    def send(self, address: str, push: Push) -> Result:
        payload = {
            "topic": address,
            "title": push.title,
            "message": push.body,
            "priority": 5 if push.severity == "critical" else 3,
            "tags": ["rotating_light" if push.severity == "critical" else "warning"],
            "click": push.deep_link(),
        }
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            resp = request("POST", self.url + "/", headers, json.dumps(payload).encode(), timeout=15.0,
                           allow_http=self.allow_http)
        except HttpError as exc:
            return Result(False, detail=f"ntfy: {exc.kind}")
        if resp.status < 300:
            return Result(True, detail="ntfy: ok")
        return Result(False, detail=f"ntfy: HTTP {resp.status}")


def transports(config: Config) -> dict[str, Transport]:
    out: dict[str, Transport] = {}
    if config.expo_enabled:
        out["expo"] = ExpoTransport(config)
    if config.ntfy_url:
        out["ntfy"] = NtfyTransport(config)
    return out
