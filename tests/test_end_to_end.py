"""The relay in-process against the mock panel and the mock push service: pairing, the device
API, polling, the console socket, de-duplication, cooldown, subscriptions and rate limits."""

from __future__ import annotations

import threading
import time
import unittest

from lumen_relay.api import Relay, make_server
from lumen_relay.crypto import pairing_code
from lumen_relay.engine import Engine
from lumen_relay.evaluate import Alert
from lumen_relay.poller import Poller
from lumen_relay.realtime import Realtime
from lumen_relay.transports import transports

from .helpers import call, make_config, make_store, temp_dir, wait_for
from .mocks import APPLICATION_KEY, CLIENT_KEY, MockPanel, MockPush

EXPO_TOKEN = "ExponentPushToken[relaytestdevice0001]"
NTFY_TOPIC = "lumenrelay_" + "t" * 24
MIB = 1024 * 1024


class Harness:
    def __init__(self, **env):
        self.panel = MockPanel().start()
        self.push = MockPush().start()
        self.cfg = make_config(temp_dir(), EXPO_PUSH_URL=f"{self.push.url}/--/api/v2/push/send",
                               EXPO_ACCESS_TOKEN="expo-test-access", NTFY_URL=self.push.url,
                               NTFY_TOKEN="ntfy-test-token", RELAY_PUBLIC_URL="https://relay.example.org", **env)
        self.store = make_store(self.cfg)
        self.engine = Engine(self.store, transports(self.cfg), self.cfg.cooldown_minutes, self.cfg.device_max_per_hour)
        self.realtime = Realtime(self.store, self.engine, self.cfg)
        self.poller = Poller(self.store, self.engine, self.cfg, self.realtime)
        self.server = make_server(Relay(self.store, self.engine, self.cfg))
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        self.store.add_panel("main", "Main", self.panel.url, "pterodactyl", CLIENT_KEY, APPLICATION_KEY)

    def close(self):
        self.realtime.stop_all()
        self.server.shutdown()
        self.server.server_close()
        self.panel.stop()
        self.push.stop()

    def pair(self, panels=("*",), uses=1) -> str:
        code = pairing_code()
        self.store.add_pairing(code, list(panels), 600, uses)
        return code

    def register(self, transport: str, address: str, code: str | None = None):
        return call("POST", f"{self.url}/v1/devices", {"pairing": code or self.pair(), "transport": transport,
                                                       "address": address, "platform": "android", "language": "en",
                                                       "label": "test phone"})

    def server_state(self, sid: str, **values):
        with self.panel.state.lock:
            self.panel.state.servers[sid].update(values)

    def expo(self):
        with self.push.state.lock:
            return list(self.push.state.expo)

    def ntfy(self):
        with self.push.state.lock:
            return list(self.push.state.ntfy)


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness(RELAY_REALTIME="false")
        self.addCleanup(self.h.close)

    def test_pairing_and_device_api(self):
        h = self.h
        status, info = call("GET", f"{h.url}/v1/info")
        self.assertEqual((status, info["transports"]), (200, ["expo", "ntfy"]))
        self.assertEqual(info["ntfy"]["prefix"], "lumenrelay_")

        status, body = h.register("expo", EXPO_TOKEN, "WRONG-CODE-0000")
        self.assertEqual((status, body["error"]), (403, "pairing"))
        status, body = h.register("expo", "not-a-token")
        self.assertEqual((status, body["error"]), (400, "address"))
        status, body = h.register("ntfy", "othertopic_" + "x" * 20)
        self.assertEqual(status, 400)

        code = h.pair()
        status, body = h.register("expo", EXPO_TOKEN, code)
        self.assertEqual(status, 201, body)
        token = body["deviceToken"]
        self.assertNotIn("client_key", str(body))
        self.assertNotIn(CLIENT_KEY, str(body))
        self.assertEqual(body["panels"][0]["events"], ["offline", "resources", "backups", "nodes"])
        status, body = h.register("expo", EXPO_TOKEN, code)  # one use only
        self.assertEqual(status, 403)

        status, body = call("PUT", f"{h.url}/v1/device", {"subscriptions": {"main": ["offline"]}, "language": "de"},
                            token=token)
        self.assertEqual((status, body["panels"][0]["events"], body["device"]["language"]), (200, ["offline"], "de"))
        status, body = call("PUT", f"{h.url}/v1/device", {"subscriptions": {"other": ["offline"]}}, token=token)
        self.assertEqual(status, 400)
        status, body = call("PUT", f"{h.url}/v1/device", {"subscriptions": {"main": ["everything"]}}, token=token)
        self.assertEqual(status, 400)
        status, _ = call("GET", f"{h.url}/v1/device", token="wrong")
        self.assertEqual(status, 401)
        status, body = call("POST", f"{h.url}/v1/device/test", {}, token=token)
        self.assertEqual(status, 200, body)
        self.assertIn("Benachrichtigungen", h.expo()[-1]["body"])
        self.assertEqual(h.push.state.auth[-1], "Bearer expo-test-access")
        status, _ = call("POST", f"{h.url}/v1/devices", {"pairing": "x"}, content_type="text/plain")
        self.assertEqual(status, 415)
        status, _ = call("DELETE", f"{h.url}/v1/device", token=token)
        self.assertEqual(status, 204)
        status, _ = call("GET", f"{h.url}/v1/device", token=token)
        self.assertEqual(status, 401)

    def test_pairing_is_scoped_to_panels(self):
        h = self.h
        h.store.add_panel("second", "Second", "https://second.example.org", "pterodactyl", "k", None)
        status, body = h.register("expo", EXPO_TOKEN, h.pair(panels=["second"]))
        self.assertEqual([p["id"] for p in body["panels"]], ["second"])
        status, _ = call("PUT", f"{h.url}/v1/device", {"subscriptions": {"main": ["offline"]}},
                         token=body["deviceToken"])
        self.assertEqual(status, 400)

    def test_pairing_attempts_are_rate_limited(self):
        h = self.h
        statuses = [h.register("expo", EXPO_TOKEN, "BAD")[0] for _ in range(7)]
        self.assertEqual(statuses[:5], [403] * 5)
        self.assertEqual(statuses[-1], 429)

    def test_registration_secret(self):
        h = Harness(RELAY_REALTIME="false", RELAY_REGISTRATION_SECRET="s" * 32)
        self.addCleanup(h.close)
        status, body = h.register("ntfy", NTFY_TOPIC, "s" * 32)
        self.assertEqual(status, 201, body)
        self.assertEqual(len(body["panels"]), 1)
        self.assertEqual(body["device"]["ntfyTopic"], NTFY_TOPIC)
        # no topic given: the relay makes one
        status, body = h.register("ntfy", "", "s" * 32)
        self.assertEqual(status, 201, body)
        self.assertRegex(body["device"]["ntfyTopic"], r"^lumenrelay_[A-Za-z0-9_-]{24}$")

    def test_poll_pushes_once_per_problem_with_cooldown(self):
        h = self.h
        _, expo = h.register("expo", EXPO_TOKEN)
        _, ntfy = h.register("ntfy", NTFY_TOPIC, h.pair())
        panel = h.store.panel("main")
        self.assertEqual(h.poller.poll_panel(panel), [])  # baseline: everything running

        h.server_state("a1b2c3d4", state="offline")
        sent = h.poller.poll_panel(panel)
        self.assertEqual([a.id for a in sent], ["stopped:a1b2c3d4"])
        self.assertEqual(h.expo()[-1]["body"], "Main: Survival stopped or crashed.")
        self.assertEqual(h.expo()[-1]["priority"], "high")
        self.assertEqual(h.expo()[-1]["data"]["server"], "a1b2c3d4")
        self.assertTrue(h.expo()[-1]["data"]["url"].startswith("lumenconsole://alert?origin="))
        note = h.ntfy()[-1]
        self.assertEqual((note["topic"], note["priority"]), (NTFY_TOPIC, 5))
        self.assertIn("server=a1b2c3d4", note["click"])
        self.assertIn("Bearer ntfy-test-token", h.push.state.auth)

        # still offline: the stop alert closes (previous state is offline now), no new push
        self.assertEqual(h.poller.poll_panel(panel), [])
        # flapping within the cooldown sends nothing more
        h.server_state("a1b2c3d4", state="running")
        h.poller.poll_panel(panel)
        h.server_state("a1b2c3d4", state="offline")
        self.assertEqual(h.poller.poll_panel(panel), [])
        self.assertEqual(len(h.expo()), 1)

        # disk, node and backup alerts; the ntfy device has only "offline" and "nodes"
        call("PUT", f"{h.url}/v1/device", {"subscriptions": {"main": ["offline", "nodes"]}},
             token=ntfy["deviceToken"])
        h.server_state("e5f6a7b8", disk_bytes=1000 * MIB)
        h.panel.state.node_up[1] = False
        sent = h.poller.poll_panel(panel)
        self.assertEqual(sorted(a.id for a in sent), ["disk:e5f6a7b8", "node:1"])
        self.assertEqual(len(h.expo()), 3)
        self.assertEqual(h.ntfy()[-1]["message"], "Main: node Node One does not answer.")
        self.assertEqual(len(h.ntfy()), 2)

        h.server_state("a1b2c3d4", state="running",
                       backups=[{"uuid": "b-1", "name": "nightly", "completed_at": "2026-11-28T03:00:00Z",
                                 "created_at": "2026-11-28T02:00:00Z", "is_successful": False}])
        sent = h.poller.poll_panel(panel, with_backups=True)
        self.assertEqual([a.id for a in sent], ["backup:a1b2c3d4:b-1"])
        self.assertIn("nightly", h.expo()[-1]["body"])

        status, body = call("GET", f"{h.url}/v1/device/alerts", token=expo["deviceToken"])
        self.assertEqual(sorted(a["id"] for a in body["alerts"]),
                         ["backup:a1b2c3d4:b-1", "disk:e5f6a7b8", "node:1"])

    def test_unreachable_server_and_summary(self):
        h = self.h
        h.register("expo", EXPO_TOKEN)
        panel = h.store.panel("main")
        h.poller.poll_panel(panel)
        h.server_state("a1b2c3d4", daemon_down=True)
        sent = h.poller.poll_panel(panel)
        self.assertEqual([a.id for a in sent], ["unreachable:a1b2c3d4"])
        self.assertEqual(h.expo()[-1]["body"], "Main: Survival cannot be reached (node Node One).")
        # more than three new alerts at once: one summary push
        h.server_state("a1b2c3d4", daemon_down=False, disk_bytes=1000 * MIB, memory_bytes=2000 * MIB)
        h.server_state("e5f6a7b8", disk_bytes=1000 * MIB, memory_bytes=2000 * MIB)
        sent = h.poller.poll_panel(panel)
        self.assertEqual(len(sent), 4)
        self.assertEqual(h.expo()[-1]["body"], "Main: 4 new problems. Open the app for the list.")

    def test_gone_device_is_disabled_and_hourly_limit(self):
        h = Harness(RELAY_REALTIME="false", RELAY_DEVICE_MAX_PER_HOUR="2", RELAY_COOLDOWN_MINUTES="0")
        self.addCleanup(h.close)
        _, body = h.register("expo", EXPO_TOKEN)
        panel = h.store.panel("main")
        h.poller.poll_panel(panel)
        for _ in range(3):
            h.server_state("a1b2c3d4", state="offline")
            h.poller.poll_panel(panel)
            h.server_state("a1b2c3d4", state="running")
            h.poller.poll_panel(panel)
        self.assertEqual(len(h.expo()), 2)
        call("POST", f"{h.push.url}/_mock/gone", {"token": EXPO_TOKEN})
        device = h.store.device(body["deviceId"])
        push = h.engine.push_for(panel, Alert("node:9", "nodeDown", "critical", {"node": "n"}), "en")
        self.assertFalse(h.engine.send(device, push, force=True))
        self.assertIsNotNone(h.store.device(body["deviceId"]).disabled)
        status, view = call("GET", f"{h.url}/v1/device", token=body["deviceToken"])
        self.assertTrue(view["device"]["disabled"])
        # a new token from the app enables the device again
        call("PUT", f"{h.url}/v1/device", {"address": "ExponentPushToken[relaytestdevice0002]"},
             token=body["deviceToken"])
        self.assertIsNone(h.store.device(body["deviceId"]).disabled)


class RealtimeTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.addCleanup(self.h.close)

    def emit(self, sid: str, event: str, *args):
        self.h.panel.state.queue_for(self.h.panel.state.servers[sid]["uuid"]).put({"event": event, "args": list(args)})

    def test_crash_on_the_console_socket(self):
        h = self.h
        h.register("expo", EXPO_TOKEN)
        panel = h.store.panel("main")
        h.poller.poll_panel(panel)  # starts the sockets
        self.assertTrue(wait_for(lambda: h.realtime.live("main") == {"a1b2c3d4", "e5f6a7b8"}), h.realtime.live("main"))
        self.assertEqual(h.panel.state.origins[-1], h.panel.url)

        # an exit followed by Wings' crash message: "crashed", within seconds
        self.emit("a1b2c3d4", "status", "offline")
        self.emit("a1b2c3d4", "daemon message", "---------- Detected server process in a crashed state! ----------")
        self.assertTrue(wait_for(lambda: len(h.expo()) == 1, timeout=5))
        self.assertEqual(h.expo()[0]["body"], "Main: Survival crashed.")

        # a stop someone asked for (stopping -> offline) is not reported, by the socket or the poll
        self.emit("e5f6a7b8", "status", "stopping")
        self.emit("e5f6a7b8", "status", "offline")
        h.server_state("e5f6a7b8", state="offline")
        time.sleep(0.6)
        h.poller.poll_panel(panel)
        self.assertEqual(len(h.expo()), 1)

        # an exit without a crash message: "stopped or crashed" after the wait
        self.emit("e5f6a7b8", "status", "running")
        time.sleep(0.3)
        self.emit("e5f6a7b8", "status", "offline")
        self.assertTrue(wait_for(lambda: len(h.expo()) == 2, timeout=10))
        self.assertEqual(h.expo()[1]["body"], "Main: Creative stopped or crashed.")

    def test_sockets_follow_the_panel(self):
        h = self.h
        panel = h.store.panel("main")
        h.poller.poll_panel(panel)
        self.assertTrue(wait_for(lambda: h.realtime.count() == 2))
        h.store.update_panel("main", realtime=False)
        h.poller.poll_panel(h.store.panel("main"))
        self.assertEqual(h.realtime.count(), 0)
        h.store.update_panel("main", realtime=True)
        h.poller.poll_panel(h.store.panel("main"))
        self.assertEqual(h.realtime.count(), 2)
        h.store.remove_panel("main")
        h.poller.run_round()
        self.assertEqual(h.realtime.count(), 0)


if __name__ == "__main__":
    unittest.main()
