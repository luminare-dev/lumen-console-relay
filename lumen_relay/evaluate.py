"""The app's alert rules (lumen-console src/alerts/evaluate.ts), ported one to one.

Alert ids are the app's ids, so the relay and the phone's own check agree on what one problem is.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

MIB = 1024 * 1024


def js_round(value: float) -> int:
    """Math.round: halves go up (Python's round() goes to the even number)."""
    return math.floor(value + 0.5)


@dataclass(frozen=True)
class Thresholds:
    disk_percent: int = 90
    memory_percent: int = 95
    node_percent: int = 95


@dataclass
class Alert:
    id: str
    kind: str
    severity: str  # warning | critical
    params: dict = field(default_factory=dict)


@dataclass
class ServerSnapshot:
    identifier: str
    name: str
    node: str
    status: str | None
    state: str | None = None
    error: str | None = None
    disk_bytes: int | None = None
    disk_limit_mib: int = 0
    memory_bytes: int | None = None
    memory_limit_mib: int = 0
    latest_backup: dict | None = None  # {uuid, name, failed}


@dataclass
class NodeSnapshot:
    id: int
    name: str
    maintenance: bool
    reachable: bool | None
    memory_percent: float
    disk_percent: float


@dataclass
class Settings:
    """The app's per-panel switches (PanelAlertSettings) for one evaluation."""

    offline: bool = True
    resources: bool = True
    backups: bool = True
    nodes: bool = True


def node_allocation(memory: int, disk: int, allocated_memory: int, allocated_disk: int) -> tuple[float, float]:
    def pct(used: int, total: int) -> float:
        return used / total * 100 if total > 0 else 0.0

    return pct(allocated_memory, memory), pct(allocated_disk, disk)


def evaluate(servers: list[ServerSnapshot], nodes: list[NodeSnapshot] | None, previous: dict[str, str | None],
             settings: Settings, th: Thresholds) -> list[Alert]:
    alerts: list[Alert] = []
    down = {n.name for n in nodes or [] if n.reachable is False and not n.maintenance}

    for s in servers:
        if s.status is not None:
            continue  # suspended, installing, restoring: nothing to watch
        if s.error == "daemon":
            if settings.offline and s.node not in down:
                alerts.append(Alert(f"unreachable:{s.identifier}", "serverUnreachable", "critical",
                                    {"server": s.name, "node": s.node, "serverId": s.identifier}))
            continue
        if settings.offline and s.state == "offline" and previous.get(s.identifier) in ("running", "starting"):
            alerts.append(Alert(f"stopped:{s.identifier}", "serverStopped", "critical",
                                {"server": s.name, "serverId": s.identifier}))
        if settings.resources:
            if s.disk_limit_mib and s.disk_bytes is not None:
                percent = s.disk_bytes / (s.disk_limit_mib * MIB) * 100
                if percent >= th.disk_percent:
                    alerts.append(Alert(f"disk:{s.identifier}", "disk", "critical" if percent >= 100 else "warning",
                                        {"server": s.name, "percent": js_round(percent), "serverId": s.identifier}))
            if s.state == "running" and s.memory_limit_mib and s.memory_bytes is not None:
                percent = s.memory_bytes / (s.memory_limit_mib * MIB) * 100
                if percent >= th.memory_percent:
                    alerts.append(Alert(f"memory:{s.identifier}", "memory", "warning",
                                        {"server": s.name, "percent": js_round(percent), "serverId": s.identifier}))
        if settings.backups and s.latest_backup and s.latest_backup.get("failed"):
            alerts.append(Alert(f"backup:{s.identifier}:{s.latest_backup['uuid']}", "backup", "warning",
                                {"server": s.name, "backup": s.latest_backup.get("name", ""),
                                 "serverId": s.identifier}))

    if settings.nodes:
        for n in nodes or []:
            if n.maintenance:
                continue
            if n.reachable is False:
                alerts.append(Alert(f"node:{n.id}", "nodeDown", "critical", {"node": n.name, "nodeId": n.id}))
            worst = max(n.memory_percent, n.disk_percent)
            if worst >= th.node_percent:
                what = "disk" if n.disk_percent >= n.memory_percent else "memory"
                alerts.append(Alert(f"node-alloc:{n.id}:{what}", "nodeAllocated", "warning",
                                    {"node": n.name, "percent": js_round(worst), "what": what, "nodeId": n.id}))

    order = {"critical": 0, "warning": 1}
    return sorted(alerts, key=lambda a: order[a.severity])
