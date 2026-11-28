"""The command line against the mock panel: keys from standard input, pairing links, status."""

import contextlib
import io
import os
import unittest
from unittest import mock

from lumen_relay import cli
from lumen_relay.crypto import new_key

from .helpers import KEY, make_config, make_store, temp_dir
from .mocks import APPLICATION_KEY, CLIENT_KEY, MockPanel


class CliTest(unittest.TestCase):
    def setUp(self):
        self.panel = MockPanel().start()
        self.addCleanup(self.panel.stop)
        self.dir = temp_dir()
        self.env = {"RELAY_SECRET_KEY": KEY, "RELAY_DATA_DIR": str(self.dir), "RELAY_INSECURE_TEST_MODE": "true",
                    "RELAY_PUBLIC_URL": "https://relay.example.org", "PATH": ""}

    def run_cli(self, *argv, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch("sys.stdin", io.StringIO(stdin)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_panel_add_check_pair_status(self):
        code, out, err = self.run_cli("panel", "add", "--id", "main", "--url", self.panel.url, "--application-key",
                                      "--keys-stdin", "--disk", "80", stdin=f"{CLIENT_KEY}\n{APPLICATION_KEY}\n")
        self.assertEqual(code, 0, err)
        self.assertIn("client key ok: account relay", out)
        self.assertNotIn(CLIENT_KEY, out + err)
        store = make_store(make_config(self.dir))
        self.assertEqual(store.panel("main").thresholds, {"disk": 80})

        code, out, _ = self.run_cli("panel", "add", "--id", "bad", "--url", self.panel.url, "--keys-stdin",
                                    stdin="ptlc_wrong\n")
        self.assertEqual(code, 1)
        code, out, _ = self.run_cli("panel", "add", "--id", "Bad Id", "--url", self.panel.url, "--keys-stdin",
                                    stdin="k\n")
        self.assertEqual(code, 2)

        code, out, _ = self.run_cli("panel", "check", "main")
        self.assertEqual(code, 0)
        self.assertIn("2 servers, 1 nodes", out)

        code, out, _ = self.run_cli("pair", "--panels", "main", "--ttl", "5")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"Pairing code: [A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}")
        self.assertIn("lumenconsole://relay?url=https%3A%2F%2Frelay.example.org&code=", out)
        self.assertEqual(self.run_cli("pair", "--panels", "nope")[0], 2)

        code, out, _ = self.run_cli("status")
        self.assertIn("main", out)
        self.assertIn("1 open pairing codes", out)

        code, out, _ = self.run_cli("panel", "set", "main", "--realtime", "off", "--disable")
        self.assertEqual(code, 0)
        self.assertFalse(make_store(make_config(self.dir)).panel("main").realtime)
        self.assertEqual(self.run_cli("panel", "remove", "main")[0], 0)
        self.assertEqual(self.run_cli("panel", "remove", "main")[0], 1)

    def test_rekey_and_config_errors(self):
        self.run_cli("panel", "add", "--id", "main", "--url", self.panel.url, "--keys-stdin", "--no-check",
                     stdin=f"{CLIENT_KEY}\n")
        self.assertEqual(self.run_cli("rekey")[0], 2)
        new = new_key()
        self.env.update({"RELAY_SECRET_KEY": new, "RELAY_SECRET_KEY_OLD": KEY})
        code, out, _ = self.run_cli("rekey")
        self.assertEqual(code, 0)
        self.env.pop("RELAY_SECRET_KEY_OLD")
        code, out, _ = self.run_cli("panel", "list", "--json")
        self.assertIn('"clientKey": true', out)
        self.env["RELAY_SECRET_KEY"] = "nope"
        self.assertEqual(self.run_cli("status")[0], 2)

    def test_genkey_needs_no_config(self):
        self.env = {}
        code, out, _ = self.run_cli("genkey")
        self.assertEqual((code, len(out.strip())), (0, 43))


if __name__ == "__main__":
    unittest.main()
