"""Mode (a): poll every panel every RELAY_POLL_SECONDS and push on change.

One round per panel reads the server list, each server's /resources, the latest backup (every
RELAY_BACKUP_EVERY rounds) and, with an application key, the nodes plus a Wings probe. The
result goes through the app's rules (evaluate.py) and the engine.
"""

from __future__ import annotations

import logging
import threading

from .config import Config
from .engine import Engine
from .evaluate import NodeSnapshot, ServerSnapshot, Settings, Thresholds, evaluate, node_allocation
from .http import HttpError
from .panel import PanelClient, Server
from .store import Panel, Store

log = logging.getLogger("lumen_relay.poll")


def thresholds_for(panel: Panel, config: Config) -> Thresholds:
    t = panel.thresholds or {}
    return Thresholds(disk_percent=int(t.get("disk", config.disk_percent)),
                      memory_percent=int(t.get("memory", config.memory_percent)),
                      node_percent=int(t.get("node", config.node_percent)))


def client_for(panel: Panel, config: Config) -> PanelClient:
    return PanelClient(panel.origin, panel.client_key, panel.application_key, panel.flavor,
                       allow_http=config.insecure_test_mode)


class Poller:
    def __init__(self, store: Store, engine: Engine, config: Config, realtime=None):
        self.store = store
        self.engine = engine
        self.config = config
        self.realtime = realtime  # realtime.Realtime or None
        self.round = 0
        self.stop = threading.Event()

    def poll_panel(self, panel: Panel, with_backups: bool = True) -> list:
        """One round for one panel; returns the alerts that were sent."""
        client = client_for(panel, self.config)
        try:
            servers = client.servers(panel.all_servers, self.config.max_servers) if panel.client_key else []
        except HttpError as exc:
            self.store.update_panel(panel.id, last_poll_at=self.store.now(), last_error=exc.kind)
            log.warning("panel %s: server list failed: %s", panel.id, exc)
            return []
        covered = {"offline", "resources"} if panel.client_key else set()
        snaps = [self._server(client, s, with_backups) for s in servers]
        if with_backups and panel.client_key:
            covered.add("backups")
        nodes = None
        if panel.application_key:
            try:
                nodes = [self._node(client, n) for n in client.nodes()]
                covered.add("nodes")
            except HttpError as exc:
                log.warning("panel %s: node list failed: %s", panel.id, exc)
        previous = self.store.states(panel.id)
        # A server with a live console socket gets its stop alert from the socket, which can tell
        # a requested stop from an exit; the poll's own stop rule is skipped for it.
        live = self.realtime.live(panel.id) if self.realtime else set()
        rule_previous = {k: (None if k in live else v) for k, v in previous.items()}
        alerts = evaluate(snaps, nodes, rule_previous, Settings(), thresholds_for(panel, self.config))
        states = {s.identifier: s.state or previous.get(s.identifier) for s in snaps}
        self.store.set_states(panel.id, states)
        self.store.update_panel(panel.id, last_poll_at=self.store.now(), last_error=None)
        sent = self.engine.apply(panel, alerts, covered)
        if self.realtime:
            self.realtime.sync(panel, [s for s in servers if s.status is None])
        return sent

    @staticmethod
    def _server(client: PanelClient, server: Server, with_backups: bool) -> ServerSnapshot:
        snap = ServerSnapshot(identifier=server.identifier, name=server.name, node=server.node, status=server.status,
                              disk_limit_mib=server.disk_limit_mib, memory_limit_mib=server.memory_limit_mib)
        if server.status is not None:
            return snap
        try:
            r = client.resources(server)
            snap.state = r.get("current_state")
            res = r.get("resources") or {}
            snap.disk_bytes = res.get("disk_bytes")
            snap.memory_bytes = res.get("memory_bytes")
        except HttpError as exc:
            snap.error = exc.kind
        if with_backups and not snap.error and server.backup_limit > 0:
            try:
                latest = client.latest_backup(server)
                if latest:
                    snap.latest_backup = {"uuid": latest.get("uuid", ""), "name": latest.get("name", ""),
                                          "failed": latest.get("is_successful") is False}
            except HttpError:
                pass  # no backup permission on this server
        return snap

    @staticmethod
    def _node(client: PanelClient, node) -> NodeSnapshot:
        memory, disk = node_allocation(node.memory, node.disk, node.allocated_memory, node.allocated_disk)
        return NodeSnapshot(id=node.id, name=node.name, maintenance=node.maintenance,
                            reachable=None if node.maintenance else client.probe_node(node),
                            memory_percent=memory, disk_percent=disk)

    def run_round(self) -> None:
        with_backups = self.round % self.config.backup_every == 0
        self.round += 1
        panels = self.store.panels(enabled_only=True)
        for panel in panels:
            if self.stop.is_set():
                return
            try:
                self.poll_panel(panel, with_backups)
            except Exception:  # noqa: BLE001 - one broken panel must not stop the others
                log.exception("panel %s: round failed", panel.id)
        if self.realtime:
            self.realtime.prune({p.id for p in panels})
        self.store.prune_alerts(self.store.now() - 30 * 86400)

    def run(self) -> None:
        log.info("polling every %s s", self.config.poll_seconds)
        while not self.stop.is_set():
            self.run_round()
            self.stop.wait(self.config.poll_seconds)
