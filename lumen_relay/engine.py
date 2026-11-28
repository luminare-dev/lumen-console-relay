"""Alert state and delivery: open and close alerts, de-duplicate, cool down, fan out to devices.

- An alert notifies once when it opens. While it stays open nothing more is sent.
- An alert that closes and opens again within RELAY_COOLDOWN_MINUTES of its last notification is
  not sent again (a server that flaps sends one push, not one per poll).
- Each device gets at most RELAY_DEVICE_MAX_PER_HOUR pushes; more than three new alerts for one
  device in one round become one summary push.
- A device whose address the transport reports as gone (Expo: DeviceNotRegistered) is disabled.
"""

from __future__ import annotations

import logging
import threading

from . import messages
from .evaluate import Alert
from .store import KIND_EVENT, Panel, Store
from .transports import Push, Transport

log = logging.getLogger("lumen_relay.engine")

SUMMARY_AFTER = 3


class Engine:
    def __init__(self, store: Store, transports: dict[str, Transport], cooldown_minutes: int = 30,
                 device_max_per_hour: int = 30):
        self.store = store
        self.transports = transports
        self.cooldown = cooldown_minutes * 60
        self.device_max = device_max_per_hour
        self._lock = threading.Lock()

    def apply(self, panel: Panel, current: list[Alert], covered_events: set[str] | None = None) -> list[Alert]:
        """A full evaluation: opens new alerts, closes the open ones of the covered events that are
        gone. Returns the alerts that were sent."""
        with self._lock:
            fresh = self._open(panel, current)
            ids = {a.id for a in current}
            covered = covered_events if covered_events is not None else set(KIND_EVENT.values())
            for alert_id, open_alert in self.store.alerts(panel.id).items():
                if alert_id not in ids and KIND_EVENT.get(open_alert.kind) in covered:
                    self.store.close_alert(panel.id, alert_id)
        self._deliver(panel, fresh)
        return fresh

    def event(self, panel: Panel, alert: Alert) -> list[Alert]:
        """A single event (console socket): opens the alert; the next poll closes it."""
        with self._lock:
            fresh = self._open(panel, [alert])
        self._deliver(panel, fresh)
        return fresh

    def _open(self, panel: Panel, current: list[Alert]) -> list[Alert]:
        now = self.store.now()
        fresh = []
        for alert in current:
            known = self.store.alert(panel.id, alert.id)
            if known and known.closed_at is None:
                continue
            self.store.open_alert(panel.id, alert.id, alert.kind, alert.severity, alert.params)
            if known and known.notified_at and now - known.notified_at < self.cooldown:
                log.info("cooldown: %s %s", panel.id, alert.id)
                continue
            self.store.mark_notified(panel.id, alert.id)
            fresh.append(alert)
        return fresh

    def _deliver(self, panel: Panel, alerts: list[Alert]) -> None:
        if not alerts:
            return
        for device, events in self.store.subscribers(panel.id):
            mine = [a for a in alerts if KIND_EVENT.get(a.kind) in events]
            if not mine:
                continue
            if len(mine) > SUMMARY_AFTER:
                severity = "critical" if any(a.severity == "critical" for a in mine) else "warning"
                pushes = [Push(messages.title(severity, device.language),
                               messages.text("summary", device.language, panel=panel.name, count=len(mine)),
                               severity, {"origin": panel.origin, "panel": panel.id})]
            else:
                pushes = [self.push_for(panel, a, device.language) for a in mine]
            for push in pushes:
                self.send(device, push)

    @staticmethod
    def push_for(panel: Panel, alert: Alert, language: str) -> Push:
        data = {"origin": panel.origin, "panel": panel.id, "alert": alert.id, "kind": alert.kind}
        if alert.params.get("serverId"):
            data["server"] = alert.params["serverId"]
        if alert.params.get("nodeId") is not None:
            data["node"] = str(alert.params["nodeId"])
        return Push(messages.title(alert.severity, language), messages.alert_text(alert, panel.name, language),
                    alert.severity, data)

    def send(self, device, push: Push, force: bool = False) -> bool:
        transport = self.transports.get(device.transport)
        if transport is None:
            self.store.log_delivery(device.id, False, f"transport {device.transport} is off")
            return False
        if not force and self.store.deliveries_since(device.id, self.store.now() - 3600) >= self.device_max:
            self.store.log_delivery(device.id, False, "dropped: device limit per hour reached")
            log.warning("device %s reached RELAY_DEVICE_MAX_PER_HOUR", device.id)
            return False
        result = transport.send(device.address, push)
        self.store.log_delivery(device.id, result.ok, result.detail)
        if result.gone:
            self.store.update_device(device.id, disabled="the push address is no longer valid")
            log.info("device %s disabled: %s", device.id, result.detail)
        elif not result.ok:
            log.warning("push to device %s failed: %s", device.id, result.detail)
        return result.ok
