"""Mock panel (Client and Application API, Wings probe and console socket) and a mock push service
(Expo push API and ntfy JSON publishing), for the unit tests and the Docker integration test.

In-process: MockPanel().start() / MockPush().start(). Standalone (integration compose):
    python3 tests/mocks.py panel --port 8081 --public-host mockpanel
    python3 tests/mocks.py push --port 8082
Both have a small control API below /_mock/ (see the handlers).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import queue
import socket
import struct
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
# Built from one repeated letter, so no secret-shaped string is committed.
CLIENT_KEY = "ptlc_" + "c" * 43
APPLICATION_KEY = "ptla_" + "a" * 43


def server_frame(text: str) -> bytes:
    data = text.encode()
    n = len(data)
    if n < 126:
        head = bytes([0x81, n])
    elif n < 65536:
        head = bytes([0x81, 126]) + struct.pack("!H", n)
    else:
        head = bytes([0x81, 127]) + struct.pack("!Q", n)
    return head + data


def read_client_frame(sock: socket.socket) -> tuple[int, bytes]:
    def exact(n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("closed")
            buf += chunk
        return buf

    b0, b1 = exact(2)
    n = b1 & 0x7F
    if n == 126:
        n = struct.unpack("!H", exact(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", exact(8))[0]
    mask = exact(4) if b1 & 0x80 else b""
    payload = exact(n)
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return b0 & 0x0F, payload


def fractal_list(items: list[dict], obj: str) -> dict:
    return {"object": "list", "data": [{"object": obj, "attributes": a} for a in items],
            "meta": {"pagination": {"total": len(items), "count": len(items), "per_page": 100, "current_page": 1,
                                    "total_pages": 1}}}


class PanelState:
    def __init__(self):
        self.lock = threading.Lock()
        self.public_host = "127.0.0.1"
        self.port = 0
        self.servers: dict[str, dict] = {}
        self.nodes: list[dict] = []
        self.node_up: dict[int, bool] = {}
        self.ws_queues: dict[str, queue.Queue] = {}
        self.ws_connected: dict[str, int] = {}
        self.origins: list[str] = []
        self.requests: list[str] = []
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.servers = {
                "a1b2c3d4": {"identifier": "a1b2c3d4", "uuid": "a1b2c3d4-0000-4000-8000-000000000001",
                             "name": "Survival",
                             "node": "Node One", "status": None, "state": "running", "disk_bytes": 100 * 1024 * 1024,
                             "memory_bytes": 512 * 1024 * 1024, "limits": {"disk": 1024, "memory": 2048},
                             "feature_limits": {"backups": 2}, "backups": [], "daemon_down": False},
                "e5f6a7b8": {"identifier": "e5f6a7b8", "uuid": "e5f6a7b8-0000-4000-8000-000000000002",
                             "name": "Creative",
                             "node": "Node One", "status": None, "state": "running", "disk_bytes": 10 * 1024 * 1024,
                             "memory_bytes": 256 * 1024 * 1024, "limits": {"disk": 1024, "memory": 2048},
                             "feature_limits": {"backups": 0}, "backups": [], "daemon_down": False},
            }
            self.nodes = [{"id": 1, "name": "Node One", "fqdn": "127.0.0.1", "scheme": "http", "daemon_listen": 0,
                           "maintenance_mode": False, "memory": 8192, "disk": 100000,
                           "allocated_resources": {"memory": 4096, "disk": 2048}}]
            self.node_up = {1: True}
            self.ws_queues = {}
            self.ws_connected = {}

    def queue_for(self, uuid: str) -> queue.Queue:
        with self.lock:
            return self.ws_queues.setdefault(uuid, queue.Queue())

    def server_by_uuid(self, uuid: str) -> dict | None:
        return next((s for s in self.servers.values() if s["uuid"] == uuid), None)


class PanelHandler(BaseHTTPRequestHandler):
    state: PanelState
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def reply(self, status: int, payload=None) -> None:
        body = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        self.end_headers()
        self.wfile.write(body)

    def error(self, status: int, detail: str = "") -> None:
        self.reply(status, {"errors": [{"code": "Error", "status": str(status), "detail": detail}]})

    def body(self) -> dict:
        n = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(n) or b"{}")

    def do_POST(self):  # noqa: N802
        st = self.state
        path = self.path.split("?", 1)[0]
        parts = path.strip("/").split("/")
        if parts[:2] == ["_mock", "server"] and len(parts) == 3:
            with st.lock:
                st.servers[parts[2]].update(self.body())
            return self.reply(200, {"ok": True})
        if parts[:2] == ["_mock", "node"] and len(parts) == 3:
            data = self.body()
            with st.lock:
                if "up" in data:
                    st.node_up[int(parts[2])] = bool(data["up"])
                for node in st.nodes:
                    if node["id"] == int(parts[2]):
                        node.update({k: v for k, v in data.items() if k != "up"})
            return self.reply(200, {"ok": True})
        if parts[:2] == ["_mock", "ws"] and len(parts) == 3:
            server = st.servers[parts[2]]
            st.queue_for(server["uuid"]).put(self.body())
            return self.reply(200, {"ok": True})
        if path == "/_mock/reset":
            st.reset()
            return self.reply(200, {"ok": True})
        return self.error(404)

    def do_GET(self):  # noqa: N802
        st = self.state
        path = self.path.split("?", 1)[0]
        with st.lock:
            st.requests.append(path)
        if path == "/_mock/state":
            with st.lock:
                return self.reply(200, {"ws_connected": st.ws_connected, "origins": st.origins[-5:],
                                        "requests": len(st.requests)})
        if path.startswith("/api/servers/") and path.endswith("/ws"):
            return self.websocket(path.split("/")[3])
        if path == "/api/system":
            node_id = next((n["id"] for n in st.nodes), 1)
            return self.reply(401 if st.node_up.get(node_id, True) else 503, {"error": "token"})
        auth = self.headers.get("Authorization", "")
        if path.startswith("/api/application"):
            if auth != f"Bearer {APPLICATION_KEY}":
                return self.error(401, "bad key")
            if path == "/api/application/nodes":
                with st.lock:
                    nodes = [dict(n, fqdn=st.public_host, daemon_listen=n["daemon_listen"] or st.port)
                             for n in st.nodes]
                return self.reply(200, fractal_list(nodes, "node"))
            return self.error(404)
        if not path.startswith("/api/client"):
            return self.error(404)
        if auth != f"Bearer {CLIENT_KEY}":
            return self.error(401, "bad key")
        if path == "/api/client":
            with st.lock:
                items = [{"identifier": s["identifier"], "uuid": s["uuid"], "name": s["name"], "node": s["node"],
                          "status": s["status"], "limits": s["limits"], "feature_limits": s["feature_limits"]}
                         for s in st.servers.values()]
            return self.reply(200, fractal_list(items, "server"))
        if path == "/api/client/account":
            return self.reply(200, {"object": "user", "attributes": {"id": 7, "admin": False, "username": "relay"}})
        if path == "/api/client/version":
            return self.error(404)
        parts = path.split("/")
        if len(parts) >= 6 and parts[3] == "servers":
            server = st.servers.get(parts[4])
            if server is None:
                return self.error(404)
            what = parts[5]
            if what == "resources":
                if server["daemon_down"]:
                    return self.error(502, "daemon")
                return self.reply(200, {"object": "stats", "attributes": {
                    "current_state": server["state"], "is_suspended": False,
                    "resources": {"disk_bytes": server["disk_bytes"], "memory_bytes": server["memory_bytes"]}}})
            if what == "backups":
                return self.reply(200, fractal_list(server["backups"], "backup"))
            if what == "websocket":
                socket_url = f"ws://{st.public_host}:{st.port}/api/servers/{server['uuid']}/ws"
                return self.reply(200, {"data": {"token": f"jwt-{server['identifier']}", "socket": socket_url}})
        return self.error(404)

    def websocket(self, uuid: str) -> None:
        st = self.state
        key = self.headers.get("Sec-WebSocket-Key", "")
        with st.lock:
            st.origins.append(self.headers.get("Origin", ""))
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept",
                         base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode())  # noqa: S324
        self.end_headers()
        self.wfile.flush()
        sock = self.connection
        try:
            opcode, payload = read_client_frame(sock)
            message = json.loads(payload)
            server = st.server_by_uuid(uuid)
            if message.get("event") != "auth" or server is None or message["args"] != [f"jwt-{server['identifier']}"]:
                sock.sendall(server_frame(json.dumps({"event": "jwt error", "args": ["bad token"]})))
                return
            sock.sendall(server_frame(json.dumps({"event": "auth success"})))
            with st.lock:
                st.ws_connected[server["identifier"]] = st.ws_connected.get(server["identifier"], 0) + 1
            q = st.queue_for(uuid)
            sock.settimeout(0.2)
            while True:
                try:
                    event = q.get(timeout=0.2)
                    sock.sendall(server_frame(json.dumps(event)))
                except queue.Empty:
                    pass
                try:
                    opcode, payload = read_client_frame(sock)
                    if opcode == 0x8:
                        return
                except TimeoutError:
                    continue
        except (ConnectionError, OSError, ValueError):
            return
        finally:
            self.close_connection = True


class PushState:
    def __init__(self):
        self.lock = threading.Lock()
        self.expo: list[dict] = []
        self.ntfy: list[dict] = []
        self.gone: set[str] = set()
        self.auth: list[str] = []


class PushHandler(BaseHTTPRequestHandler):
    state: PushState
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def reply(self, status: int, payload) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        st = self.state
        if self.path == "/_mock/messages":
            with st.lock:
                return self.reply(200, {"expo": st.expo, "ntfy": st.ntfy, "auth": st.auth})
        return self.reply(404, {})

    def do_POST(self):  # noqa: N802
        st = self.state
        n = int(self.headers.get("Content-Length", "0"))
        data = json.loads(self.rfile.read(n) or b"null")
        with st.lock:
            st.auth.append(self.headers.get("Authorization", ""))
        if self.path == "/_mock/gone":
            with st.lock:
                st.gone.add(data["token"])
            return self.reply(200, {})
        if self.path == "/_mock/reset":
            with st.lock:
                st.expo.clear()
                st.ntfy.clear()
                st.gone.clear()
            return self.reply(200, {})
        if self.path == "/--/api/v2/push/send":
            tickets = []
            with st.lock:
                for m in data:
                    if m["to"] in st.gone:
                        tickets.append({"status": "error", "message": "not registered",
                                        "details": {"error": "DeviceNotRegistered"}})
                    else:
                        st.expo.append(m)
                        tickets.append({"status": "ok", "id": f"ticket-{len(st.expo)}"})
            return self.reply(200, {"data": tickets})
        if self.path == "/":
            with st.lock:
                st.ntfy.append(data)
            return self.reply(200, {"id": "msg", "topic": data.get("topic")})
        return self.reply(404, {})


class _Mock:
    handler: type
    state_cls: type

    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        self.state = self.state_cls()
        handler = type("H", (self.handler,), {"state": self.state})
        self.httpd = ThreadingHTTPServer((host, port), handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"

    def start(self):
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class MockPanel(_Mock):
    handler = PanelHandler
    state_cls = PanelState

    def __init__(self, host: str = "127.0.0.1", port: int = 0, public_host: str = "127.0.0.1"):
        super().__init__(host, port)
        self.state.port = self.port
        self.state.public_host = public_host


class MockPush(_Mock):
    handler = PushHandler
    state_cls = PushState


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=("panel", "push"))
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--public-host", default="127.0.0.1")
    parser.add_argument("--keys-out", help="write the test keys to this file (one per line)")
    args = parser.parse_args()
    host = "0.0.0.0"  # noqa: S104 - inside the test container
    mock = MockPanel(host, args.port, args.public_host) if args.kind == "panel" else MockPush(host, args.port)
    if args.keys_out:
        Path(args.keys_out).write_text(f"{CLIENT_KEY}\n{APPLICATION_KEY}\n", encoding="utf-8")
    print(f"mock {args.kind} on :{mock.port}", flush=True)
    mock.httpd.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
