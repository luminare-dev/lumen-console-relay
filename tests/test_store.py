"""Encryption at rest, pairing codes, devices, subscriptions and alert state."""

import sqlite3
import unittest

from lumen_relay import config as configmod
from lumen_relay.crypto import Box, DecryptError, new_key, normalize_code, pairing_code
from lumen_relay.store import Store

from .helpers import temp_dir


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class CryptoTest(unittest.TestCase):
    def test_round_trip_and_context(self):
        box = Box(configmod.decode_key(new_key()))
        blob = box.seal("secret", "panel:a:client_key")
        self.assertEqual(box.open(blob, "panel:a:client_key"), "secret")
        with self.assertRaises(DecryptError):
            box.open(blob, "panel:b:client_key")  # copied to another row
        with self.assertRaises(DecryptError):
            Box(configmod.decode_key(new_key())).open(blob, "panel:a:client_key")

    def test_old_key_still_opens(self):
        old, new = configmod.decode_key(new_key()), configmod.decode_key(new_key())
        blob = Box(old).seal("v", "c")
        self.assertEqual(Box(new, old).open(blob, "c"), "v")

    def test_pairing_codes(self):
        code = pairing_code()
        self.assertRegex(code, r"^[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$")
        self.assertEqual(normalize_code(code.lower().replace("-", " ")), code)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = temp_dir()
        self.clock = Clock()
        self.key = configmod.decode_key(new_key())
        self.store = Store(self.dir / "r.sqlite3", Box(self.key), clock=self.clock)
        self.addCleanup(self.store.close)

    def test_keys_are_not_in_the_file_in_clear(self):
        self.store.add_panel("main", "Main", "https://p.example.org", "pterodactyl", "ptlc_" + "c" * 43, None)
        self.store.add_device("d1", "tok", "expo", "ExponentPushToken[abcdefghijklmnop]", "ios", "", "en", ["*"])
        raw = (self.dir / "r.sqlite3").read_bytes() + (self.dir / "r.sqlite3-wal").read_bytes()
        self.assertNotIn(b"ptlc_", raw)
        self.assertNotIn(b"ExponentPushToken", raw)
        self.assertNotIn(b"tok\x00", raw)
        self.assertEqual(self.store.panel("main").client_key, "ptlc_" + "c" * 43)
        self.assertEqual(oct((self.dir / "r.sqlite3").stat().st_mode & 0o777), "0o600")

    def test_rekey(self):
        self.store.add_panel("main", "Main", "https://p.example.org", "pterodactyl", "k1", "k2")
        self.store.add_device("d1", "tok", "ntfy", "lumenrelay_" + "x" * 20, "android", "", "de", ["*"])
        new = configmod.decode_key(new_key())
        rotated = Store(self.dir / "r.sqlite3", Box(new, self.key))
        self.assertEqual(rotated.reseal_all(), 3)
        only_new = Store(self.dir / "r.sqlite3", Box(new))
        self.assertEqual(only_new.panel("main").application_key, "k2")
        self.assertEqual(only_new.device("d1").address, "lumenrelay_" + "x" * 20)

    def test_pairing_is_one_time_and_expires(self):
        self.store.add_pairing("AAAA-BBBB-CCCC", ["main"], 60, 1)
        self.assertEqual(self.store.use_pairing("AAAA-BBBB-CCCC"), ["main"])
        self.assertIsNone(self.store.use_pairing("AAAA-BBBB-CCCC"))
        self.store.add_pairing("DDDD-EEEE-FFFF", ["*"], 60, 5)
        self.clock.t += 61
        self.assertIsNone(self.store.use_pairing("DDDD-EEEE-FFFF"))
        rows = sqlite3.connect(self.dir / "r.sqlite3").execute("SELECT code_hash FROM pairing").fetchall()
        self.assertTrue(all("AAAA" not in r[0] for r in rows))

    def test_subscriptions_and_cascade(self):
        self.store.add_panel("main", "Main", "https://p.example.org", "pterodactyl", "k", None)
        self.store.add_device("d1", "tok", "expo", "ExponentPushToken[abcdefghijklmnop]", "ios", "", "en", ["main"])
        self.store.set_subscriptions("d1", {"main": ["offline", "nodes"]})
        self.assertEqual(self.store.subscriptions("d1"), {"main": ["offline", "nodes"]})
        self.assertEqual(len(self.store.subscribers("main")), 1)
        self.store.update_device("d1", disabled="gone")
        self.assertEqual(self.store.subscribers("main"), [])
        self.store.remove_panel("main")
        self.assertEqual(self.store.subscriptions("d1"), {})
        self.assertEqual(self.store.device_by_token("tok").id, "d1")
        self.assertIsNone(self.store.device_by_token("other"))

    def test_alert_reopen_keeps_notified_time(self):
        self.store.add_panel("main", "Main", "https://p.example.org", "pterodactyl", "k", None)
        self.store.open_alert("main", "stopped:s1", "serverStopped", "critical", {"server": "S"})
        self.store.mark_notified("main", "stopped:s1")
        self.store.close_alert("main", "stopped:s1")
        self.assertEqual(self.store.alerts("main"), {})
        self.clock.t += 10
        self.store.open_alert("main", "stopped:s1", "serverStopped", "critical", {"server": "S"})
        alert = self.store.alerts("main")["stopped:s1"]
        self.assertEqual(alert.notified_at, 1_000_000)
        self.assertEqual(alert.opened_at, 1_000_010)


class ConfigTest(unittest.TestCase):
    def test_key_formats_and_errors(self):
        key = new_key()
        self.assertEqual(len(configmod.decode_key(key)), 32)
        self.assertEqual(len(configmod.decode_key("ab" * 32)), 32)
        with self.assertRaises(configmod.ConfigError):
            configmod.decode_key("short")
        with self.assertRaises(configmod.ConfigError):
            configmod.load({})
        with self.assertRaises(configmod.ConfigError):
            configmod.load({"RELAY_SECRET_KEY": key, "NTFY_URL": "http://ntfy.example.org"})
        with self.assertRaises(configmod.ConfigError):
            configmod.load({"RELAY_SECRET_KEY": key, "RELAY_REGISTRATION_SECRET": "short"})
        with self.assertRaises(configmod.ConfigError):
            configmod.load({"RELAY_SECRET_KEY": key, "RELAY_POLL_SECONDS": "2"})
        cfg = configmod.load({"RELAY_SECRET_KEY": key, "NTFY_URL": "https://ntfy.example.org/"})
        self.assertEqual(cfg.ntfy_url, "https://ntfy.example.org")
        self.assertEqual(cfg.transports, ["expo", "ntfy"])
        self.assertEqual(configmod.load({"RELAY_SECRET_KEY": key, "EXPO_ENABLED": "false"}).transports, [])


if __name__ == "__main__":
    unittest.main()
