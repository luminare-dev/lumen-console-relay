"""Shared test helpers: a config for a temporary data folder and small HTTP calls."""

from __future__ import annotations

import json
import shutil
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from lumen_relay import config as configmod
from lumen_relay.crypto import Box, new_key
from lumen_relay.store import Store

KEY = new_key()


def temp_dir() -> Path:
    path = Path(tempfile.mkdtemp(prefix="relay-test-"))
    unittest.addModuleCleanup(shutil.rmtree, path, ignore_errors=True)
    return path


def make_config(data_dir: Path, **env) -> configmod.Config:
    base = {"RELAY_SECRET_KEY": KEY, "RELAY_DATA_DIR": str(data_dir), "RELAY_LISTEN": "127.0.0.1:0",
            "RELAY_INSECURE_TEST_MODE": "true", "RELAY_POLL_SECONDS": "1"}
    base.update({k: str(v) for k, v in env.items()})
    return configmod.load(base)


def make_store(cfg: configmod.Config) -> Store:
    return Store(cfg.db_path, Box(cfg.secret_key, cfg.old_secret_key))


def call(method: str, url: str, payload=None, token: str | None = None, content_type="application/json"):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", content_type)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read()
            return resp.status, (json.loads(body) if body else None)
    except urllib.error.HTTPError as exc:
        body = exc.read()
        return exc.code, (json.loads(body) if body else None)


def wait_for(predicate, timeout: float = 10.0, step: float = 0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(step)
    return predicate()
