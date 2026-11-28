"""The alert rules match the app's (lumen-console src/alerts/evaluate.ts and its tests)."""

import unittest

from lumen_relay.evaluate import (
    MIB,
    NodeSnapshot,
    ServerSnapshot,
    Settings,
    Thresholds,
    evaluate,
    js_round,
    node_allocation,
)

TH = Thresholds()


def server(**kw):
    base = {"identifier": "s1", "name": "Survival", "node": "Node One", "status": None, "state": "running",
            "disk_bytes": 0, "disk_limit_mib": 1000, "memory_bytes": 0, "memory_limit_mib": 1000}
    base.update(kw)
    return ServerSnapshot(**base)


class EvaluateTest(unittest.TestCase):
    def ids(self, servers, nodes=None, previous=None, settings=None, th=TH):
        return [a.id for a in evaluate(servers, nodes, previous or {}, settings or Settings(), th)]

    def test_stopped_only_after_running_or_starting(self):
        self.assertEqual(self.ids([server(state="offline")], previous={"s1": "running"}), ["stopped:s1"])
        self.assertEqual(self.ids([server(state="offline")], previous={"s1": "starting"}), ["stopped:s1"])
        self.assertEqual(self.ids([server(state="offline")], previous={"s1": "offline"}), [])
        self.assertEqual(self.ids([server(state="offline")], previous={}), [])

    def test_suspended_and_installing_are_not_watched(self):
        self.assertEqual(self.ids([server(status="suspended", state="offline", disk_bytes=10**12)],
                                  previous={"s1": "running"}), [])

    def test_unreachable_server_unless_its_node_is_down(self):
        self.assertEqual(self.ids([server(error="daemon")]), ["unreachable:s1"])
        nodes = [NodeSnapshot(1, "Node One", False, False, 0, 0)]
        self.assertEqual(self.ids([server(error="daemon")], nodes), ["node:1"])

    def test_disk_and_memory_thresholds(self):
        alerts = evaluate([server(disk_bytes=950 * MIB, memory_bytes=960 * MIB)], None, {}, Settings(), TH)
        self.assertEqual([(a.id, a.severity, a.params["percent"]) for a in alerts],
                         [("disk:s1", "warning", 95), ("memory:s1", "warning", 96)])
        full = evaluate([server(disk_bytes=1000 * MIB)], None, {}, Settings(), TH)
        self.assertEqual(full[0].severity, "critical")
        # memory only while running; no limit means no disk alert
        self.assertEqual(self.ids([server(state="offline", memory_bytes=999 * MIB)]), [])
        self.assertEqual(self.ids([server(disk_limit_mib=0, disk_bytes=10**12)]), [])

    def test_backup_id_includes_the_backup(self):
        snap = server(latest_backup={"uuid": "b-1", "name": "nightly", "failed": True})
        self.assertEqual(self.ids([snap]), ["backup:s1:b-1"])
        self.assertEqual(self.ids([server(latest_backup={"uuid": "b-1", "name": "n", "failed": False})]), [])

    def test_nodes(self):
        nodes = [NodeSnapshot(1, "A", False, False, 0, 0), NodeSnapshot(2, "B", False, True, 50, 97),
                 NodeSnapshot(3, "C", True, False, 200, 200)]
        alerts = evaluate([], nodes, {}, Settings(), TH)
        self.assertEqual([a.id for a in alerts], ["node:1", "node-alloc:2:disk"])
        self.assertEqual(alerts[1].params["what"], "disk")

    def test_switches(self):
        snaps = [server(state="offline", disk_bytes=999 * MIB)]
        off = Settings(offline=False, resources=False, backups=False, nodes=False)
        self.assertEqual(self.ids(snaps, previous={"s1": "running"}, settings=off), [])

    def test_critical_first(self):
        alerts = evaluate([server(state="offline", disk_bytes=950 * MIB)], None, {"s1": "running"}, Settings(), TH)
        self.assertEqual([a.severity for a in alerts], ["critical", "warning"])

    def test_rounding_like_math_round(self):
        self.assertEqual(js_round(94.5), 95)
        self.assertEqual(js_round(92.5), 93)
        self.assertEqual(node_allocation(0, 100, 10, 50), (0.0, 50.0))


if __name__ == "__main__":
    unittest.main()
