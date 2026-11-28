"""The WebSocket client against a socket pair: frames, masking, ping, fragments, timeouts."""

import json
import socket
import struct
import unittest

from lumen_relay.wsproto import OP_PING, OP_TEXT, WebSocket, WebSocketClosed, accept_for, encode_frame

from .mocks import read_client_frame, server_frame


class WsTest(unittest.TestCase):
    def setUp(self):
        self.a, self.b = socket.socketpair()
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.ws = WebSocket(self.a)

    def test_accept_header(self):
        # RFC 6455, section 1.3
        self.assertEqual(accept_for("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_client_frames_are_masked(self):
        self.ws.send_text('{"event":"auth"}')
        raw = self.b.recv(100)
        self.assertTrue(raw[1] & 0x80)
        self.b.sendall(raw)  # read back through the mock's decoder
        self.assertEqual(read_client_frame(self.a), (OP_TEXT, b'{"event":"auth"}'))

    def test_long_and_fragmented_messages_and_ping(self):
        long_text = json.dumps({"event": "console output", "args": ["x" * 70000]})
        self.b.sendall(server_frame(long_text))
        self.assertEqual(self.ws.recv(), long_text)
        self.b.sendall(encode_frame(OP_PING, b"hi", mask=False))
        self.b.sendall(bytes([0x01, 3]) + b"abc" + bytes([0x80, 3]) + b"def")
        self.assertEqual(self.ws.recv(), "abcdef")
        opcode, payload = read_client_frame(self.b)
        self.assertEqual((opcode, payload), (0xA, b"hi"))

    def test_timeout_in_the_middle_of_a_frame_loses_nothing(self):
        frame = server_frame('{"event":"status","args":["offline"]}')
        self.ws.settimeout(0.1)
        self.b.sendall(frame[:5])
        with self.assertRaises(TimeoutError):
            self.ws.recv()
        self.b.sendall(frame[5:])
        self.assertEqual(json.loads(self.ws.recv())["args"], ["offline"])

    def test_close_frame(self):
        self.b.sendall(bytes([0x88, 2]) + struct.pack("!H", 4409))
        with self.assertRaises(WebSocketClosed) as ctx:
            self.ws.recv()
        self.assertEqual(ctx.exception.code, 4409)

    def test_ws_scheme_refused_outside_test_mode(self):
        with self.assertRaises(WebSocketClosed):
            WebSocket.connect("ws://127.0.0.1:1/x", origin="https://p")


if __name__ == "__main__":
    unittest.main()
