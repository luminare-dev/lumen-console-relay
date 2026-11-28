"""The panel calls the relay makes: the same read-only endpoints as the app's alert check.

Client API (client key): the server list, each server's /resources, the backup list and the
console socket credentials. Application API (optional application key): the node list. Wings:
an unauthenticated probe of /api/system (a running Wings answers 401). See docs/panel-access.md
for the permissions each call needs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote, urlencode

from .http import HttpError, json_request, request

HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")


def normalize_origin(url: str, allow_http: bool = False) -> str:
    """https://host[:port] from what an admin types; paths below the panel root are dropped."""
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    scheme, _, rest = url.partition("://")
    scheme = scheme.lower()
    if scheme != "https" and not (allow_http and scheme == "http"):
        raise ValueError("the panel address must use https://")
    authority = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if "@" in authority:
        raise ValueError("the address must not contain a user name or password")
    host, _, port = authority.rpartition(":") if authority.count(":") == 1 else (authority, "", "")
    host = host.lower()
    if not (HOST_RE.match(host) or host == "localhost" or re.fullmatch(r"[0-9.]+", host)):
        raise ValueError(f"not a host name: {host!r}")
    if port and (not port.isdigit() or not 0 < int(port) < 65536):
        raise ValueError(f"not a port: {port!r}")
    default = "443" if scheme == "https" else "80"
    return f"{scheme}://{host}" + (f":{port}" if port and port != default else "")


def seg(value: str) -> str:
    return quote(str(value), safe="")


@dataclass
class Server:
    identifier: str
    uuid: str
    name: str
    node: str
    status: str | None
    daemon_type: str | None
    disk_limit_mib: int
    memory_limit_mib: int
    backup_limit: int


@dataclass
class Node:
    id: int
    name: str
    fqdn: str
    scheme: str
    daemon_listen: int
    maintenance: bool
    memory: int
    disk: int
    allocated_memory: int
    allocated_disk: int


class PanelClient:
    def __init__(self, origin: str, client_key: str | None, application_key: str | None = None,
                 flavor: str = "pterodactyl", allow_http: bool = False, timeout: float = 10.0):
        self.origin = origin.rstrip("/")
        self.client_key = client_key
        self.application_key = application_key
        self.flavor = flavor
        self.allow_http = allow_http
        self.timeout = timeout

    def _get(self, path: str, key: str | None, query: dict | None = None):
        params = {k: v for k, v in (query or {}).items() if v is not None}
        url = self.origin + path + ("?" + urlencode(params) if params else "")
        return json_request("GET", url, token=key, timeout=self.timeout, allow_http=self.allow_http)

    def _all(self, path: str, key: str | None, query: dict | None = None, limit: int = 300) -> list[dict]:
        items: list[dict] = []
        page = 1
        while len(items) < limit:
            data = self._get(path, key, {**(query or {}), "per_page": 100, "page": page}) or {}
            batch = [d.get("attributes", {}) for d in data.get("data", [])]
            items.extend(batch)
            pagination = (data.get("meta") or {}).get("pagination") or {}
            if not batch or page >= int(pagination.get("total_pages", 1)):
                break
            page += 1
        return items[:limit]

    def detect_flavor(self) -> str:
        """Hydrodactyl answers GET /api/client/version; Pterodactyl answers 404."""
        try:
            data = self._get("/api/client/version", self.client_key)
        except HttpError as exc:
            if exc.kind == "notFound":
                return "pterodactyl"
            raise
        return "hydrodactyl" if isinstance(data, dict) and "version" in data else "pterodactyl"

    def account(self) -> dict:
        return (self._get("/api/client/account", self.client_key) or {}).get("attributes", {})

    def server_path(self, server: Server) -> str:
        daemon = f"/{seg(server.daemon_type)}" if self.flavor == "hydrodactyl" and server.daemon_type else ""
        return f"/api/client/servers{daemon}/{seg(server.identifier)}"

    def servers(self, all_servers: bool = False, limit: int = 300) -> list[Server]:
        rows = self._all("/api/client", self.client_key, {"type": "admin-all" if all_servers else None}, limit)
        out = []
        for a in rows:
            limits = a.get("limits") or {}
            features = a.get("feature_limits") or {}
            out.append(Server(identifier=str(a.get("identifier", "")), uuid=str(a.get("uuid", "")),
                              name=str(a.get("name", "")), node=str(a.get("node", "")), status=a.get("status"),
                              daemon_type=a.get("daemon_type"), disk_limit_mib=int(limits.get("disk") or 0),
                              memory_limit_mib=int(limits.get("memory") or 0),
                              backup_limit=int(features.get("backups") or 0)))
        return [s for s in out if s.identifier]

    def resources(self, server: Server) -> dict:
        # /resources answers on the plain path on both panels.
        data = self._get(f"/api/client/servers/{seg(server.identifier)}/resources", self.client_key) or {}
        return data.get("attributes", {})

    def latest_backup(self, server: Server) -> dict | None:
        data = self._get(self.server_path(server) + "/backups", self.client_key, {"per_page": 50}) or {}
        done = [d.get("attributes", {}) for d in data.get("data", [])]
        done = [b for b in done if b.get("completed_at")]
        done.sort(key=lambda b: str(b.get("created_at", "")), reverse=True)
        return done[0] if done else None

    def websocket(self, server: Server) -> tuple[str, str]:
        data = (self._get(self.server_path(server) + "/websocket", self.client_key) or {}).get("data") or {}
        token, socket = data.get("token"), data.get("socket")
        if not isinstance(token, str) or not isinstance(socket, str):
            raise HttpError("invalid", 200, "no socket credentials")
        return token, socket

    def nodes(self) -> list[Node]:
        if not self.application_key:
            return []
        out = []
        for a in self._all("/api/application/nodes", self.application_key):
            alloc = a.get("allocated_resources") or {}
            out.append(Node(id=int(a.get("id", 0)), name=str(a.get("name", "")), fqdn=str(a.get("fqdn", "")),
                            scheme=str(a.get("scheme", "https")), daemon_listen=int(a.get("daemon_listen") or 8080),
                            maintenance=bool(a.get("maintenance_mode")), memory=int(a.get("memory") or 0),
                            disk=int(a.get("disk") or 0), allocated_memory=int(alloc.get("memory") or 0),
                            allocated_disk=int(alloc.get("disk") or 0)))
        return out

    def probe_node(self, node: Node) -> bool | None:
        """True: Wings answers (401 without a token). False: no answer. None: not probed (http node)."""
        if node.scheme != "https" and not self.allow_http:
            return None
        port = "" if node.daemon_listen == 443 else f":{node.daemon_listen}"
        url = f"{node.scheme}://{node.fqdn}{port}/api/system?v=2"
        try:
            resp = request("GET", url, {"Accept": "application/json"}, timeout=8.0, allow_http=self.allow_http)
        except HttpError:
            return False
        return resp.status == 401
