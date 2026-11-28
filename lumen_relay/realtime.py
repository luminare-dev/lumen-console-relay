"""Mode (b): one console socket per watched server, for crash and stop events within seconds.

The relay asks the panel for console credentials (GET .../websocket, needs the subuser
permission websocket.connect), connects to Wings with the panel's Origin, authenticates and
reads only "status", "daemon message" and the token events. It never sends commands.

- running/starting -> offline without "stopping" in between: the server exited on its own.
  Wings follows a crash with a daemon message ("... crashed state ..."); if one arrives within
  CRASH_WAIT seconds the push says "crashed", otherwise "stopped or crashed".
- running -> stopping -> offline is a stop someone asked for and is not reported.
- The token is renewed on "token expiring"; a lost socket reconnects with a growing pause.

The poller keeps running next to the sockets: it covers disk, memory, backups and nodes, closes
the stop alerts once the server runs again, and skips its own stop rule for servers with a live
socket.
"""

from __future__ import annotations

import json
import logging
import threading
import time

from .config import Config
from .engine import Engine
from .evaluate import Alert
from .http import HttpError
from .panel import Server
from .poller import client_for
from .store import Panel, Store
from .wsproto import WebSocket, WebSocketClosed

log = logging.getLogger("lumen_relay.realtime")

CRASH_WAIT = 5.0
CRASH_TEXT = "crashed state"
SUSPENDED = 4409


class Watcher(threading.Thread):
    def __init__(self, hub: Realtime, panel_id: str, server: Server):
        super().__init__(name=f"ws-{panel_id}-{server.identifier}", daemon=True)
        self.hub = hub
        self.panel_id = panel_id
        self.server = server
        self.stop = threading.Event()
        self.live = False

    def run(self) -> None:
        pause = 5.0
        while not self.stop.is_set():
            try:
                self.session()
                pause = 5.0
            except WebSocketClosed as exc:
                if exc.code == SUSPENDED:
                    log.info("%s: suspended, socket closed", self.name)
                    pause = 600.0
                else:
                    log.debug("%s: closed: %s", self.name, exc)
            except (HttpError, OSError, ValueError) as exc:
                log.debug("%s: %s", self.name, exc)
            finally:
                self.live = False
            self.stop.wait(pause)
            pause = min(pause * 2, 300.0)

    def session(self) -> None:
        store, config = self.hub.store, self.hub.config
        panel = store.panel(self.panel_id)
        if panel is None or not panel.client_key:
            self.stop.set()
            return
        client = client_for(panel, config)
        token, url = client.websocket(self.server)
        ws = WebSocket.connect(url, origin=panel.origin, allow_ws=config.insecure_test_mode)
        try:
            ws.send_text(json.dumps({"event": "auth", "args": [token]}))
            ws.settimeout(1.0)
            state = store.states(panel.id).get(self.server.identifier)
            stopping = False
            pending: float | None = None  # time of an unexpected offline, waiting for a crash message
            while not self.stop.is_set():
                if pending is not None and time.monotonic() - pending > CRASH_WAIT:
                    self.report(panel, crashed=False)
                    pending = None
                try:
                    message = json.loads(ws.recv())
                except TimeoutError:
                    continue
                except ValueError:
                    continue
                event = message.get("event")
                args = message.get("args") or []
                if event == "auth success":
                    self.live = True
                elif event == "status" and args:
                    new = str(args[0])
                    if new == "stopping":
                        stopping = True
                    elif new == "offline":
                        if state in ("running", "starting") and not stopping:
                            pending = time.monotonic()
                        stopping = False
                    elif new in ("starting", "running"):
                        stopping = False
                    state = new
                    store.set_state(panel.id, self.server.identifier, new)
                elif event == "daemon message" and args and CRASH_TEXT in str(args[0]).lower():
                    if pending is not None or state == "offline":
                        self.report(panel, crashed=True)
                        pending = None
                elif event == "token expiring":
                    token, _ = client.websocket(self.server)
                    ws.send_text(json.dumps({"event": "auth", "args": [token]}))
                elif event in ("token expired", "jwt error"):
                    raise WebSocketClosed(4001, event)
        finally:
            ws.close()

    def report(self, panel: Panel, crashed: bool) -> None:
        alert = Alert(f"stopped:{self.server.identifier}", "serverStopped", "critical",
                      {"server": self.server.name, "serverId": self.server.identifier, "crashed": crashed})
        self.hub.engine.event(panel, alert)


class Realtime:
    def __init__(self, store: Store, engine: Engine, config: Config):
        self.store = store
        self.engine = engine
        self.config = config
        self._watchers: dict[tuple[str, str], Watcher] = {}
        self._lock = threading.Lock()

    def live(self, panel_id: str) -> set[str]:
        with self._lock:
            return {sid for (pid, sid), w in self._watchers.items() if pid == panel_id and w.live}

    def sync(self, panel: Panel, servers: list[Server]) -> None:
        """Starts sockets for the panel's watchable servers and stops the ones no longer listed."""
        on = self.config.realtime and panel.realtime and panel.client_key
        wanted = {s.identifier: s for s in servers} if on else {}
        with self._lock:
            for key in [k for k in self._watchers if k[0] == panel.id and k[1] not in wanted]:
                self._watchers.pop(key).stop.set()
            for sid, server in wanted.items():
                key = (panel.id, sid)
                if key in self._watchers and self._watchers[key].is_alive():
                    continue
                if len(self._watchers) >= self.config.max_sockets:
                    log.warning("RELAY_MAX_SOCKETS (%s) reached; %s is watched by polling only",
                                self.config.max_sockets, sid)
                    continue
                watcher = Watcher(self, panel.id, server)
                self._watchers[key] = watcher
                watcher.start()

    def prune(self, panel_ids: set[str]) -> None:
        with self._lock:
            for key in [k for k in self._watchers if k[0] not in panel_ids]:
                self._watchers.pop(key).stop.set()

    def count(self) -> int:
        with self._lock:
            return len(self._watchers)

    def stop_all(self) -> None:
        with self._lock:
            for watcher in self._watchers.values():
                watcher.stop.set()
            self._watchers.clear()
