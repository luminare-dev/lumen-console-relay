"""A minimal WebSocket client (RFC 6455) on the standard library, for the Wings console socket.

Text frames only, client frames masked, ping answered, fragmented messages joined, messages over
1 MiB dropped. The relay reads status and daemon messages; it never sends console commands.
"""

from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import struct
from urllib.parse import urlsplit

from . import __version__

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 1024 * 1024
OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


class WebSocketClosed(Exception):
    def __init__(self, code: int = 1006, reason: str = ""):
        super().__init__(f"closed {code} {reason}".strip())
        self.code = code
        self.reason = reason


def accept_for(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()  # noqa: S324 - RFC 6455


def encode_frame(opcode: int, payload: bytes, mask: bool = True) -> bytes:
    head = bytes([0x80 | opcode])
    n = len(payload)
    bit = 0x80 if mask else 0
    if n < 126:
        head += bytes([bit | n])
    elif n < 65536:
        head += bytes([bit | 126]) + struct.pack("!H", n)
    else:
        head += bytes([bit | 127]) + struct.pack("!Q", n)
    if not mask:
        return head + payload
    key = os.urandom(4)
    return head + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


class WebSocket:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self._buf = b""

    @classmethod
    def connect(cls, url: str, origin: str, timeout: float = 10.0, allow_ws: bool = False,
                context: ssl.SSLContext | None = None) -> WebSocket:
        parts = urlsplit(url)
        if parts.scheme not in ("wss", "ws") or (parts.scheme == "ws" and not allow_ws):
            raise WebSocketClosed(1002, "only wss:// is allowed")
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme == "wss" else 80)
        raw = socket.create_connection((host, port), timeout=timeout)
        try:
            sock = (context or ssl.create_default_context()).wrap_socket(raw, server_hostname=host) \
                if parts.scheme == "wss" else raw
            key = base64.b64encode(os.urandom(16)).decode()
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            host_header = host if parts.port is None else f"{host}:{port}"
            request = (f"GET {path} HTTP/1.1\r\nHost: {host_header}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nOrigin: {origin}\r\n"
                       f"User-Agent: lumen-console-relay/{__version__}\r\n\r\n")
            sock.sendall(request.encode())
            ws = cls(sock)
            head = ws._read_until(b"\r\n\r\n", 16384).decode("latin-1")
            lines = head.split("\r\n")
            if len(lines[0].split(" ")) < 2 or lines[0].split(" ")[1] != "101":
                raise WebSocketClosed(1002, f"handshake refused: {lines[0][:80]}")
            headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:] if line)}
            if headers.get("sec-websocket-accept") != accept_for(key):
                raise WebSocketClosed(1002, "bad Sec-WebSocket-Accept")
            return ws
        except BaseException:
            raw.close()
            raise

    def _read_until(self, marker: bytes, limit: int) -> bytes:
        while marker not in self._buf:
            if len(self._buf) > limit:
                raise WebSocketClosed(1009, "header too long")
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WebSocketClosed(1006, "connection closed")
            self._buf += chunk
        head, _, self._buf = self._buf.partition(marker)
        return head

    def _frame(self) -> tuple[bool, int, bytes]:
        """One complete frame. Bytes stay in the buffer until the frame is whole, so a socket
        timeout in the middle of a frame loses nothing."""
        while True:
            buf = self._buf
            if len(buf) >= 2:
                n, pos = buf[1] & 0x7F, 2
                if n == 126 and len(buf) >= 4:
                    n, pos = struct.unpack("!H", buf[2:4])[0], 4
                elif n == 127 and len(buf) >= 10:
                    n, pos = struct.unpack("!Q", buf[2:10])[0], 10
                if n > MAX_MESSAGE:
                    raise WebSocketClosed(1009, "message too big")
                masked = buf[1] & 0x80
                if (buf[1] & 0x7F) < 126 or pos > 2:
                    end = pos + (4 if masked else 0) + n
                    if len(buf) >= end:
                        mask = buf[pos:pos + 4] if masked else b""
                        payload = buf[end - n:end]
                        if mask:
                            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
                        self._buf = buf[end:]
                        return bool(buf[0] & 0x80), buf[0] & 0x0F, payload
            chunk = self.sock.recv(65536)
            if not chunk:
                raise WebSocketClosed(1006, "connection closed")
            self._buf += chunk

    def settimeout(self, seconds: float | None) -> None:
        self.sock.settimeout(seconds)

    def send_text(self, text: str) -> None:
        self.sock.sendall(encode_frame(OP_TEXT, text.encode()))

    def recv(self) -> str:
        """The next text message; raises TimeoutError (socket timeout) or WebSocketClosed."""
        parts: list[bytes] = []
        size = 0
        first = OP_TEXT
        while True:
            fin, opcode, payload = self._frame()
            if opcode == OP_PING:
                self.sock.sendall(encode_frame(OP_PONG, payload))
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CLOSE:
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1005
                try:
                    self.sock.sendall(encode_frame(OP_CLOSE, payload[:2]))
                except OSError:
                    pass
                raise WebSocketClosed(code, payload[2:].decode(errors="replace"))
            if opcode != OP_CONT:
                first, parts, size = opcode, [], 0
            size += len(payload)
            if size > MAX_MESSAGE:
                raise WebSocketClosed(1009, "message too big")
            parts.append(payload)
            if fin:
                if first == OP_BINARY:
                    parts, size = [], 0
                    continue
                return b"".join(parts).decode(errors="replace")

    def close(self, code: int = 1000) -> None:
        try:
            self.sock.sendall(encode_frame(OP_CLOSE, struct.pack("!H", code)))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
