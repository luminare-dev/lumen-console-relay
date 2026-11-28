"""SQLite storage: panels, devices, subscriptions, pairing codes and alert state.

One connection, shared by the threads behind a lock; the relay does few writes, so this is
simpler than a pool and keeps memory low. Secrets are stored sealed (see crypto.Box).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .crypto import Box, digest

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS panels (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  origin TEXT NOT NULL UNIQUE,
  flavor TEXT NOT NULL DEFAULT 'pterodactyl',
  client_key BLOB,
  application_key BLOB,
  all_servers INTEGER NOT NULL DEFAULT 0,
  realtime INTEGER NOT NULL DEFAULT 1,
  enabled INTEGER NOT NULL DEFAULT 1,
  thresholds TEXT,
  created_at INTEGER NOT NULL,
  last_poll_at INTEGER,
  last_error TEXT
);
CREATE TABLE IF NOT EXISTS devices (
  id TEXT PRIMARY KEY,
  token_hash TEXT NOT NULL UNIQUE,
  transport TEXT NOT NULL,
  address BLOB NOT NULL,
  platform TEXT NOT NULL DEFAULT '',
  label TEXT NOT NULL DEFAULT '',
  language TEXT NOT NULL DEFAULT 'en',
  panels TEXT NOT NULL DEFAULT '*',
  created_at INTEGER NOT NULL,
  last_seen_at INTEGER NOT NULL,
  disabled TEXT
);
CREATE TABLE IF NOT EXISTS subscriptions (
  device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
  panel_id TEXT NOT NULL REFERENCES panels(id) ON DELETE CASCADE,
  events TEXT NOT NULL,
  PRIMARY KEY (device_id, panel_id)
);
CREATE TABLE IF NOT EXISTS pairing (
  code_hash TEXT PRIMARY KEY,
  panels TEXT NOT NULL,
  expires_at INTEGER NOT NULL,
  uses_left INTEGER NOT NULL,
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
  panel_id TEXT NOT NULL REFERENCES panels(id) ON DELETE CASCADE,
  alert_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  severity TEXT NOT NULL,
  params TEXT NOT NULL,
  opened_at INTEGER NOT NULL,
  closed_at INTEGER,
  notified_at INTEGER,
  PRIMARY KEY (panel_id, alert_id)
);
CREATE TABLE IF NOT EXISTS states (
  panel_id TEXT NOT NULL REFERENCES panels(id) ON DELETE CASCADE,
  server TEXT NOT NULL,
  state TEXT,
  PRIMARY KEY (panel_id, server)
);
CREATE TABLE IF NOT EXISTS deliveries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id TEXT NOT NULL,
  at INTEGER NOT NULL,
  ok INTEGER NOT NULL,
  detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS deliveries_device_at ON deliveries (device_id, at);
"""

# The app's per-panel alert switches; each alert kind belongs to one of them.
EVENTS = ("offline", "resources", "backups", "nodes")
KIND_EVENT = {
    "serverStopped": "offline",
    "serverUnreachable": "offline",
    "disk": "resources",
    "memory": "resources",
    "backup": "backups",
    "nodeDown": "nodes",
    "nodeAllocated": "nodes",
}
TRANSPORTS = ("expo", "ntfy")


@dataclass
class Panel:
    id: str
    name: str
    origin: str
    flavor: str
    client_key: str | None
    application_key: str | None
    all_servers: bool
    realtime: bool
    enabled: bool
    thresholds: dict[str, int] = field(default_factory=dict)
    last_poll_at: int | None = None
    last_error: str | None = None

    def public(self) -> dict:
        """What a paired device may see: no keys."""
        return {"id": self.id, "name": self.name, "origin": self.origin, "flavor": self.flavor,
                "realtime": self.realtime, "nodes": self.application_key is not None,
                "thresholds": self.thresholds}


@dataclass
class Device:
    id: str
    transport: str
    address: str
    platform: str
    label: str
    language: str
    created_at: int
    last_seen_at: int
    disabled: str | None
    panels: list[str] = field(default_factory=list)  # the panels the pairing allowed; ["*"] = all

    def may_see(self, panel_id: str) -> bool:
        return "*" in self.panels or panel_id in self.panels


@dataclass
class OpenAlert:
    panel_id: str
    alert_id: str
    kind: str
    severity: str
    params: dict
    opened_at: int
    closed_at: int | None
    notified_at: int | None


class Store:
    def __init__(self, path: Path | str, box: Box, clock=time.time):
        self.box = box
        self.clock = clock
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute("PRAGMA busy_timeout=5000")
            self._db.executescript(SCHEMA)
            self._db.execute("INSERT OR IGNORE INTO meta VALUES ('schema', ?)", (str(SCHEMA_VERSION),))
        if str(path) != ":memory:":
            Path(path).chmod(0o600)

    def now(self) -> int:
        return int(self.clock())

    def _q(self, sql: str, args: Iterable = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, tuple(args)).fetchall()

    def _x(self, sql: str, args: Iterable = ()) -> int:
        with self._lock:
            return self._db.execute(sql, tuple(args)).rowcount

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # --- panels ------------------------------------------------------------------------------

    def _panel(self, row: sqlite3.Row) -> Panel:
        def unseal(col: str) -> str | None:
            blob = row[col]
            return None if blob is None else self.box.open(blob, f"panel:{row['id']}:{col}")

        return Panel(id=row["id"], name=row["name"], origin=row["origin"], flavor=row["flavor"],
                     client_key=unseal("client_key"), application_key=unseal("application_key"),
                     all_servers=bool(row["all_servers"]), realtime=bool(row["realtime"]),
                     enabled=bool(row["enabled"]), thresholds=json.loads(row["thresholds"] or "{}"),
                     last_poll_at=row["last_poll_at"], last_error=row["last_error"])

    def add_panel(self, panel_id: str, name: str, origin: str, flavor: str, client_key: str | None,
                  application_key: str | None, all_servers: bool = False, realtime: bool = True,
                  thresholds: dict[str, int] | None = None) -> None:
        seal = self.box.seal
        self._x("INSERT INTO panels (id, name, origin, flavor, client_key, application_key, all_servers, realtime, "
                "thresholds, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (panel_id, name, origin, flavor,
                 seal(client_key, f"panel:{panel_id}:client_key") if client_key else None,
                 seal(application_key, f"panel:{panel_id}:application_key") if application_key else None,
                 int(all_servers), int(realtime), json.dumps(thresholds or {}), self.now()))

    def update_panel(self, panel_id: str, **fields) -> None:
        allowed = {"name", "enabled", "realtime", "all_servers", "thresholds", "client_key", "application_key",
                   "flavor", "last_poll_at", "last_error"}
        sets, args = [], []
        for name, value in fields.items():
            if name not in allowed:
                raise KeyError(name)
            if name in ("client_key", "application_key"):
                value = None if value is None else self.box.seal(value, f"panel:{panel_id}:{name}")
            elif name == "thresholds":
                value = json.dumps(value)
            elif isinstance(value, bool):
                value = int(value)
            sets.append(f"{name} = ?")
            args.append(value)
        if sets:
            sql = f"UPDATE panels SET {', '.join(sets)} WHERE id = ?"  # noqa: S608 - column names from `allowed`
            self._x(sql, [*args, panel_id])

    def panels(self, enabled_only: bool = False) -> list[Panel]:
        sql = ("SELECT * FROM panels WHERE enabled = 1 ORDER BY name" if enabled_only
               else "SELECT * FROM panels ORDER BY name")
        return [self._panel(r) for r in self._q(sql)]

    def panel(self, panel_id: str) -> Panel | None:
        rows = self._q("SELECT * FROM panels WHERE id = ?", (panel_id,))
        return self._panel(rows[0]) if rows else None

    def remove_panel(self, panel_id: str) -> bool:
        return self._x("DELETE FROM panels WHERE id = ?", (panel_id,)) > 0

    def reseal_all(self) -> int:
        """Re-encrypts every sealed value with the current key (after a key rotation)."""
        count = 0
        with self._lock:
            for row in self._db.execute("SELECT * FROM panels").fetchall():
                for col in ("client_key", "application_key"):
                    if row[col] is not None:
                        ctx = f"panel:{row['id']}:{col}"
                        value = self.box.seal(self.box.open(row[col], ctx), ctx)
                        sql = f"UPDATE panels SET {col} = ? WHERE id = ?"  # noqa: S608 - fixed column names
                        self._db.execute(sql, (value, row["id"]))
                        count += 1
            for row in self._db.execute("SELECT id, address FROM devices").fetchall():
                ctx = f"device:{row['id']}:address"
                self._db.execute("UPDATE devices SET address = ? WHERE id = ?",
                                 (self.box.seal(self.box.open(row["address"], ctx), ctx), row["id"]))
                count += 1
        return count

    # --- pairing -----------------------------------------------------------------------------

    def add_pairing(self, code: str, panel_ids: list[str], ttl_seconds: int, uses: int) -> None:
        now = self.now()
        self._x("DELETE FROM pairing WHERE expires_at < ? OR uses_left <= 0", (now,))
        self._x("INSERT INTO pairing VALUES (?, ?, ?, ?, ?)",
                (digest(code), ",".join(panel_ids), now + ttl_seconds, uses, now))

    def use_pairing(self, code: str) -> list[str] | None:
        """Consumes one use of a pairing code; returns its panel ids ("*" = all) or None."""
        now = self.now()
        with self._lock:
            rows = self._db.execute("SELECT panels FROM pairing WHERE code_hash = ? AND expires_at >= ? "
                                    "AND uses_left > 0", (digest(code), now)).fetchall()
            if not rows:
                return None
            self._db.execute("UPDATE pairing SET uses_left = uses_left - 1 WHERE code_hash = ?", (digest(code),))
            return [p for p in rows[0]["panels"].split(",") if p]

    def pairings(self) -> list[dict]:
        return [dict(r) for r in self._q("SELECT panels, expires_at, uses_left, created_at FROM pairing "
                                         "WHERE expires_at >= ? AND uses_left > 0", (self.now(),))]

    # --- devices -----------------------------------------------------------------------------

    def _device(self, row: sqlite3.Row) -> Device:
        return Device(id=row["id"], transport=row["transport"],
                      address=self.box.open(row["address"], f"device:{row['id']}:address"),
                      platform=row["platform"], label=row["label"], language=row["language"],
                      created_at=row["created_at"], last_seen_at=row["last_seen_at"], disabled=row["disabled"],
                      panels=[p for p in row["panels"].split(",") if p])

    def add_device(self, device_id: str, device_token: str, transport: str, address: str, platform: str,
                   label: str, language: str, panels: list[str]) -> None:
        now = self.now()
        self._x("INSERT INTO devices (id, token_hash, transport, address, platform, label, language, panels, "
                "created_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (device_id, digest(device_token), transport, self.box.seal(address, f"device:{device_id}:address"),
                 platform, label, language, ",".join(panels), now, now))

    def device_by_token(self, device_token: str) -> Device | None:
        rows = self._q("SELECT * FROM devices WHERE token_hash = ?", (digest(device_token),))
        if not rows:
            return None
        self._x("UPDATE devices SET last_seen_at = ? WHERE id = ?", (self.now(), rows[0]["id"]))
        return self._device(rows[0])

    def device(self, device_id: str) -> Device | None:
        rows = self._q("SELECT * FROM devices WHERE id = ?", (device_id,))
        return self._device(rows[0]) if rows else None

    def devices(self) -> list[Device]:
        return [self._device(r) for r in self._q("SELECT * FROM devices ORDER BY created_at")]

    def update_device(self, device_id: str, address: str | None = None, language: str | None = None,
                      label: str | None = None, disabled: str | None | bool = False) -> None:
        if address is not None:
            self._x("UPDATE devices SET address = ?, disabled = NULL WHERE id = ?",
                    (self.box.seal(address, f"device:{device_id}:address"), device_id))
        if language is not None:
            self._x("UPDATE devices SET language = ? WHERE id = ?", (language, device_id))
        if label is not None:
            self._x("UPDATE devices SET label = ? WHERE id = ?", (label, device_id))
        if disabled is not False:
            self._x("UPDATE devices SET disabled = ? WHERE id = ?", (disabled, device_id))

    def remove_device(self, device_id: str) -> bool:
        return self._x("DELETE FROM devices WHERE id = ?", (device_id,)) > 0

    def set_subscriptions(self, device_id: str, subs: dict[str, list[str]]) -> None:
        with self._lock:
            self._db.execute("BEGIN")
            try:
                self._db.execute("DELETE FROM subscriptions WHERE device_id = ?", (device_id,))
                for panel_id, events in subs.items():
                    self._db.execute("INSERT INTO subscriptions VALUES (?, ?, ?)",
                                     (device_id, panel_id, ",".join(events)))
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def subscriptions(self, device_id: str) -> dict[str, list[str]]:
        rows = self._q("SELECT panel_id, events FROM subscriptions WHERE device_id = ?", (device_id,))
        return {r["panel_id"]: [e for e in r["events"].split(",") if e] for r in rows}

    def subscribers(self, panel_id: str) -> list[tuple[Device, list[str]]]:
        rows = self._q("SELECT d.*, s.events FROM devices d JOIN subscriptions s ON s.device_id = d.id "
                       "WHERE s.panel_id = ? AND d.disabled IS NULL", (panel_id,))
        return [(self._device(r), [e for e in r["events"].split(",") if e]) for r in rows]

    def log_delivery(self, device_id: str, ok: bool, detail: str) -> None:
        now = self.now()
        self._x("INSERT INTO deliveries (device_id, at, ok, detail) VALUES (?, ?, ?, ?)",
                (device_id, now, int(ok), detail[:200]))
        self._x("DELETE FROM deliveries WHERE at < ?", (now - 7 * 86400,))

    def deliveries_since(self, device_id: str, since: int) -> int:
        return self._q("SELECT COUNT(*) AS n FROM deliveries WHERE device_id = ? AND at >= ? AND ok = 1",
                       (device_id, since))[0]["n"]

    def recent_deliveries(self, limit: int = 20) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM deliveries ORDER BY id DESC LIMIT ?", (limit,))]

    # --- alert state -------------------------------------------------------------------------

    def _alert(self, row: sqlite3.Row) -> OpenAlert:
        return OpenAlert(panel_id=row["panel_id"], alert_id=row["alert_id"], kind=row["kind"], severity=row["severity"],
                         params=json.loads(row["params"]), opened_at=row["opened_at"], closed_at=row["closed_at"],
                         notified_at=row["notified_at"])

    def alerts(self, panel_id: str, open_only: bool = True) -> dict[str, OpenAlert]:
        sql = ("SELECT * FROM alerts WHERE panel_id = ? AND closed_at IS NULL" if open_only
               else "SELECT * FROM alerts WHERE panel_id = ?")
        return {r["alert_id"]: self._alert(r) for r in self._q(sql, (panel_id,))}

    def alert(self, panel_id: str, alert_id: str) -> OpenAlert | None:
        rows = self._q("SELECT * FROM alerts WHERE panel_id = ? AND alert_id = ?", (panel_id, alert_id))
        return self._alert(rows[0]) if rows else None

    def open_alert(self, panel_id: str, alert_id: str, kind: str, severity: str, params: dict) -> None:
        self._x("INSERT INTO alerts (panel_id, alert_id, kind, severity, params, opened_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (panel_id, alert_id) DO UPDATE SET kind = excluded.kind, severity = excluded.severity, "
                "params = excluded.params, "
                "opened_at = CASE WHEN closed_at IS NULL THEN opened_at ELSE excluded.opened_at END, "
                "closed_at = NULL",
                (panel_id, alert_id, kind, severity, json.dumps(params), self.now()))

    def close_alert(self, panel_id: str, alert_id: str) -> None:
        self._x("UPDATE alerts SET closed_at = ? WHERE panel_id = ? AND alert_id = ? AND closed_at IS NULL",
                (self.now(), panel_id, alert_id))

    def mark_notified(self, panel_id: str, alert_id: str) -> None:
        self._x("UPDATE alerts SET notified_at = ? WHERE panel_id = ? AND alert_id = ?",
                (self.now(), panel_id, alert_id))

    def prune_alerts(self, older_than: int) -> None:
        self._x("DELETE FROM alerts WHERE closed_at IS NOT NULL AND closed_at < ?", (older_than,))

    def states(self, panel_id: str) -> dict[str, str | None]:
        rows = self._q("SELECT server, state FROM states WHERE panel_id = ?", (panel_id,))
        return {r["server"]: r["state"] for r in rows}

    def set_states(self, panel_id: str, states: dict[str, str | None]) -> None:
        with self._lock:
            self._db.execute("BEGIN")
            try:
                self._db.execute("DELETE FROM states WHERE panel_id = ?", (panel_id,))
                self._db.executemany("INSERT INTO states VALUES (?, ?, ?)",
                                     [(panel_id, server, state) for server, state in states.items()])
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def set_state(self, panel_id: str, server: str, state: str | None) -> None:
        self._x("INSERT INTO states VALUES (?, ?, ?) "
                "ON CONFLICT (panel_id, server) DO UPDATE SET state = excluded.state",
                (panel_id, server, state))
