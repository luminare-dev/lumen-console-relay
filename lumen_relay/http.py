"""A small JSON client on urllib: https only, redirects refused, short timeouts, bounded bodies."""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import __version__

USER_AGENT = f"lumen-console-relay/{__version__}"
MAX_BODY = 8 * 1024 * 1024


class HttpError(Exception):
    """kind: network, timeout, auth, forbidden, notFound, rateLimited, daemon, server, invalid."""

    def __init__(self, kind: str, status: int = 0, detail: str = ""):
        super().__init__(f"{kind} ({status}) {detail}".strip())
        self.kind = kind
        self.status = status
        self.detail = detail


def kind_for_status(status: int) -> str:
    if status == 401:
        return "auth"
    if status == 403:
        return "forbidden"
    if status == 404:
        return "notFound"
    if status == 429:
        return "rateLimited"
    if status in (502, 504):
        return "daemon"
    return "server" if status >= 500 else "invalid"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ARG002
        return None


_CONTEXT = ssl.create_default_context()
_OPENER = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=_CONTEXT))


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self):
        if not self.body:
            return None
        try:
            return json.loads(self.body)
        except ValueError as exc:
            raise HttpError("invalid", self.status, "not JSON") from exc


def request(method: str, url: str, headers: dict[str, str] | None = None, body: bytes | None = None,
            timeout: float = 10.0, allow_http: bool = False) -> Response:
    """Any status is returned; only network problems raise."""
    if not url.startswith("https://") and not (allow_http and url.startswith("http://")):
        raise HttpError("insecure", 0, "only https:// is allowed")
    req = urllib.request.Request(url, data=body, method=method)  # noqa: S310 - scheme checked above
    req.add_header("User-Agent", USER_AGENT)
    for name, value in (headers or {}).items():
        req.add_header(name, value)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read(MAX_BODY))
    except urllib.error.HTTPError as exc:
        data = exc.read(MAX_BODY) if exc.fp else b""
        return Response(exc.code, {k.lower(): v for k, v in (exc.headers or {}).items()}, data)
    except TimeoutError as exc:
        raise HttpError("timeout", 0, str(exc)) from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        kind = "timeout" if isinstance(reason, TimeoutError) or "timed out" in str(reason) else "network"
        raise HttpError(kind, 0, str(reason)[:200]) from exc


def json_request(method: str, url: str, token: str | None = None, payload=None, timeout: float = 10.0,
                 allow_http: bool = False, extra_headers: dict[str, str] | None = None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = None
    if payload is not None:
        body = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    headers.update(extra_headers or {})
    resp = request(method, url, headers, body, timeout, allow_http)
    if resp.status >= 300:
        detail = ""
        try:
            errors = (resp.json() or {}).get("errors") or []
            detail = str(errors[0].get("detail", ""))[:200] if errors else ""
        except (HttpError, AttributeError):
            pass
        raise HttpError(kind_for_status(resp.status), resp.status, detail)
    return resp.json()
