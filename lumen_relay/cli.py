"""Command line: lumen-relay serve | genkey | panel ... | pair | device ... | status | rekey.

Panel keys are read from a prompt or from standard input, never from the command line, so they
do not end up in the shell history or the process list.
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import re
import shutil
import signal
import subprocess
import sys
import threading
from datetime import UTC, datetime
from urllib.parse import urlencode

from . import __version__, crypto
from . import config as configmod
from .api import Relay, make_server
from .crypto import Box
from .engine import Engine
from .evaluate import Settings, evaluate
from .http import HttpError
from .messages import alert_text
from .panel import PanelClient, normalize_origin
from .poller import Poller, client_for, thresholds_for
from .realtime import Realtime
from .store import Store
from .transports import Push, transports

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
log = logging.getLogger("lumen_relay")


def open_store(cfg: configmod.Config) -> Store:
    return Store(cfg.db_path, Box(cfg.secret_key, cfg.old_secret_key))


def read_secret(prompt: str, stdin: bool) -> str:
    if stdin:
        return sys.stdin.readline().strip()
    return getpass.getpass(prompt).strip()


def when(ts: int | None) -> str:
    return "never" if not ts else datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M UTC")


# --- serve -----------------------------------------------------------------------------------

def cmd_serve(cfg: configmod.Config, args) -> int:
    threading.stack_size(512 * 1024)  # many console sockets, little memory each
    store = open_store(cfg)
    engine = Engine(store, transports(cfg), cfg.cooldown_minutes, cfg.device_max_per_hour)
    realtime = Realtime(store, engine, cfg) if cfg.realtime and cfg.max_sockets > 0 else None
    poller = Poller(store, engine, cfg, realtime)
    server = make_server(Relay(store, engine, cfg))
    poll_thread = threading.Thread(target=poller.run, name="poller", daemon=True)
    if not args.no_poll:
        poll_thread.start()

    def stop(signum, frame):  # noqa: ARG001
        log.info("stopping")
        poller.stop.set()
        if realtime:
            realtime.stop_all()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info("lumen-console-relay %s on %s:%s, transports: %s, %s panels, %s devices", __version__,
             cfg.listen_host, cfg.listen_port, ", ".join(cfg.transports) or "none", len(store.panels()),
             len(store.devices()))
    if not cfg.transports:
        log.warning("no push transport: set EXPO_ENABLED=true or NTFY_URL")
    server.serve_forever(poll_interval=1.0)
    server.server_close()
    store.close()
    return 0


# --- panels ----------------------------------------------------------------------------------

def cmd_panel_add(cfg, args) -> int:
    if not ID_RE.match(args.id):
        print("error: --id uses a-z, 0-9 and - (up to 32 characters)", file=sys.stderr)
        return 2
    try:
        origin = normalize_origin(args.url, allow_http=cfg.insecure_test_mode)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    client_key = read_secret("Client API key of the relay account: ", args.keys_stdin) or None
    app_key = None
    if args.application_key:
        app_key = read_secret("Application API key (read access to nodes; empty for none): ", args.keys_stdin) or None
    if not client_key and not app_key:
        print("error: a client key or an application key is needed", file=sys.stderr)
        return 2
    flavor = "pterodactyl"
    client = PanelClient(origin, client_key, app_key, allow_http=cfg.insecure_test_mode)
    if not args.no_check:
        try:
            if client_key:
                account = client.account()
                flavor = client.detect_flavor()
                admin = ""
                if account.get("admin"):
                    admin = " (root admin: prefer a dedicated account, see docs/panel-access.md)"
                print(f"client key ok: account {account.get('username', '?')}{admin}, panel {flavor}")
            if app_key:
                client.nodes()
                print("application key ok: nodes readable")
        except HttpError as exc:
            print(f"error: the panel refused the key or cannot be reached: {exc}", file=sys.stderr)
            return 1
    thresholds = {k: v for k, v in (("disk", args.disk), ("memory", args.memory), ("node", args.node)) if v}
    store = open_store(cfg)
    try:
        store.add_panel(args.id, args.name or args.id, origin, flavor, client_key, app_key,
                        all_servers=args.all_servers, realtime=not args.no_realtime, thresholds=thresholds)
    except Exception as exc:  # noqa: BLE001 - sqlite3.IntegrityError and friends
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"panel {args.id} added ({origin}); keys stored encrypted")
    return 0


def cmd_panel_set(cfg, args) -> int:
    store = open_store(cfg)
    panel = store.panel(args.id)
    if panel is None:
        print(f"error: no panel {args.id}", file=sys.stderr)
        return 1
    fields: dict = {}
    if args.name:
        fields["name"] = args.name
    if args.enable or args.disable:
        fields["enabled"] = bool(args.enable)
    if args.realtime:
        fields["realtime"] = args.realtime == "on"
    if args.client_key:
        fields["client_key"] = read_secret("New client API key (empty removes it): ", args.keys_stdin) or None
    if args.application_key:
        fields["application_key"] = read_secret("New application API key (empty removes it): ", args.keys_stdin) or None
    th = dict(panel.thresholds)
    for name in ("disk", "memory", "node"):
        if getattr(args, name):
            th[name] = getattr(args, name)
    if th != panel.thresholds:
        fields["thresholds"] = th
    store.update_panel(args.id, **fields)
    print(f"panel {args.id} updated: {', '.join(fields) or 'nothing'}")
    return 0


def cmd_panel_list(cfg, args) -> int:
    store = open_store(cfg)
    rows = store.panels()
    if args.json:
        print(json.dumps([{**p.public(), "enabled": p.enabled, "lastPollAt": p.last_poll_at, "lastError": p.last_error,
                           "clientKey": p.client_key is not None} for p in rows], indent=2))
        return 0
    for p in rows:
        keys = "+".join(k for k, v in (("client", p.client_key), ("application", p.application_key)) if v)
        print(f"{p.id:16} {p.name:20} {p.origin:36} {p.flavor:11} keys={keys or '-'} "
              f"realtime={'on' if p.realtime else 'off'} {'enabled' if p.enabled else 'disabled'} "
              f"last poll {when(p.last_poll_at)}{' error ' + p.last_error if p.last_error else ''}")
    if not rows:
        print("no panels yet: lumen-relay panel add --id main --url https://panel.example.org")
    return 0


def cmd_panel_remove(cfg, args) -> int:
    store = open_store(cfg)
    if not store.remove_panel(args.id):
        print(f"error: no panel {args.id}", file=sys.stderr)
        return 1
    print(f"panel {args.id} removed with its keys, alert state and subscriptions")
    return 0


def cmd_panel_check(cfg, args) -> int:
    """One round without pushes: prints what the relay sees and which alerts are open."""
    store = open_store(cfg)
    panel = store.panel(args.id)
    if panel is None:
        print(f"error: no panel {args.id}", file=sys.stderr)
        return 1
    client = client_for(panel, cfg)
    poller = Poller(store, Engine(store, {}), cfg)
    try:
        servers = client.servers(panel.all_servers, cfg.max_servers) if panel.client_key else []
    except HttpError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    snaps = [poller._server(client, s, True) for s in servers]
    nodes = [poller._node(client, n) for n in client.nodes()] if panel.application_key else None
    print(f"{len(servers)} servers, {f'{len(nodes)} nodes' if nodes is not None else 'no node access'}")
    for s in snaps:
        print(f"  {s.identifier:10} {s.name[:30]:30} {s.status or s.state or s.error or '?'}")
    for alert in evaluate(snaps, nodes, store.states(panel.id), Settings(), thresholds_for(panel, cfg)):
        print(f"  ALERT {alert.severity}: {alert_text(alert, panel.name, 'en')}")
    return 0


# --- pairing and devices ---------------------------------------------------------------------

def cmd_pair(cfg, args) -> int:
    store = open_store(cfg)
    known = {p.id for p in store.panels()}
    panels = ["*"] if args.panels == "all" else [p.strip() for p in args.panels.split(",") if p.strip()]
    unknown = [p for p in panels if p != "*" and p not in known]
    if unknown or not panels:
        print(f"error: unknown panels: {', '.join(unknown) or '(none given)'}", file=sys.stderr)
        return 2
    code = crypto.pairing_code()
    store.add_pairing(code, panels, args.ttl * 60, args.uses)
    print(f"Pairing code: {code}  (valid {args.ttl} min, {args.uses} use{'s' if args.uses > 1 else ''}, "
          f"panels: {', '.join(panels).replace('*', 'all')})")
    if cfg.public_url:
        link = "lumenconsole://relay?" + urlencode({"url": cfg.public_url, "code": code})
        print(f"Link for the app: {link}")
        qr = shutil.which("qrencode")
        if qr and not args.no_qr:
            subprocess.run([qr, "-t", "ansiutf8", link], check=False)
        elif not args.no_qr:
            print("(install qrencode to print the link as a QR code)")
    else:
        print("Set RELAY_PUBLIC_URL to print a link and QR code for the app.")
    return 0


def cmd_device_list(cfg, args) -> int:
    store = open_store(cfg)
    for d in store.devices():
        subs = store.subscriptions(d.id)
        print(f"{d.id:14} {d.transport:5} {d.platform:8} {d.label[:24]:24} {d.language} "
              f"last seen {when(d.last_seen_at)} "
              f"panels {','.join(f'{k}[{len(v)}]' for k, v in subs.items()) or '-'}"
              f"{' DISABLED: ' + d.disabled if d.disabled else ''}")
    return 0


def cmd_device_remove(cfg, args) -> int:
    store = open_store(cfg)
    if not store.remove_device(args.id):
        print(f"error: no device {args.id}", file=sys.stderr)
        return 1
    print(f"device {args.id} removed")
    return 0


def cmd_device_test(cfg, args) -> int:
    store = open_store(cfg)
    device = store.device(args.id)
    if device is None:
        print(f"error: no device {args.id}", file=sys.stderr)
        return 1
    engine = Engine(store, transports(cfg), cfg.cooldown_minutes, cfg.device_max_per_hour)
    ok = engine.send(device, Push("Lumen Console", "Test from lumen-relay.", "warning", {}), force=True)
    print("sent" if ok else "failed; see lumen-relay status for the transport's answer")
    return 0 if ok else 1


def cmd_status(cfg, args) -> int:
    store = open_store(cfg)
    print(f"lumen-console-relay {__version__}; transports: {', '.join(cfg.transports) or 'none'}; "
          f"poll every {cfg.poll_seconds} s; realtime {'on' if cfg.realtime else 'off'}")
    cmd_panel_list(cfg, argparse.Namespace(json=False))
    print(f"{len(store.devices())} devices, {len(store.pairings())} open pairing codes")
    for p in store.panels():
        for a in store.alerts(p.id).values():
            print(f"  open since {when(a.opened_at)}: {p.id} {a.alert_id} ({a.severity})")
    for d in store.recent_deliveries(10):
        print(f"  push {when(d['at'])} device {d['device_id']}: {'ok' if d['ok'] else 'FAILED'} {d['detail']}")
    return 0


def cmd_rekey(cfg, args) -> int:
    if not cfg.old_secret_key:
        print("error: set RELAY_SECRET_KEY_OLD to the old key and RELAY_SECRET_KEY to the new one", file=sys.stderr)
        return 2
    count = open_store(cfg).reseal_all()
    print(f"{count} values encrypted with the new key; remove RELAY_SECRET_KEY_OLD now")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lumen-relay", description="Push relay for Lumen Console.")
    p.add_argument("--version", action="version", version=f"lumen-console-relay {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("serve", help="run the API, the poller and the console sockets")
    s.add_argument("--no-poll", action="store_true", help="API only (for tests)")
    s.set_defaults(func=cmd_serve)
    sub.add_parser("genkey", help="print a new RELAY_SECRET_KEY").set_defaults(func=None)
    sub.add_parser("status", help="panels, devices, open alerts, recent pushes").set_defaults(func=cmd_status)
    sub.add_parser("rekey", help="re-encrypt with a new RELAY_SECRET_KEY").set_defaults(func=cmd_rekey)

    panel = sub.add_parser("panel", help="manage watched panels").add_subparsers(dest="panel_command", required=True)
    a = panel.add_parser("add", help="add a panel (asks for the keys)")
    a.add_argument("--id", required=True, help="short id, for example main")
    a.add_argument("--name", help="display name (default the id)")
    a.add_argument("--url", required=True, help="the panel address, https://panel.example.org")
    a.add_argument("--application-key", action="store_true", help="also ask for an application key (node alerts)")
    a.add_argument("--all-servers", action="store_true", help="root admin key: watch every server (type=admin-all)")
    a.add_argument("--no-realtime", action="store_true", help="polling only, no console sockets")
    a.add_argument("--keys-stdin", action="store_true", help="read the keys from standard input, one per line")
    a.add_argument("--no-check", action="store_true", help="do not test the keys against the panel")
    for name in ("disk", "memory", "node"):
        a.add_argument(f"--{name}", type=int, help=f"{name} threshold in percent (default from the env file)")
    a.set_defaults(func=cmd_panel_add)
    st = panel.add_parser("set", help="change a panel")
    st.add_argument("id")
    st.add_argument("--name")
    st.add_argument("--enable", action="store_true")
    st.add_argument("--disable", action="store_true")
    st.add_argument("--realtime", choices=("on", "off"))
    st.add_argument("--client-key", action="store_true", help="replace the client key (asks)")
    st.add_argument("--application-key", action="store_true", help="replace the application key (asks)")
    st.add_argument("--keys-stdin", action="store_true")
    for name in ("disk", "memory", "node"):
        st.add_argument(f"--{name}", type=int)
    st.set_defaults(func=cmd_panel_set)
    ls = panel.add_parser("list")
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_panel_list)
    rm = panel.add_parser("remove")
    rm.add_argument("id")
    rm.set_defaults(func=cmd_panel_remove)
    ck = panel.add_parser("check", help="one round without pushes")
    ck.add_argument("id")
    ck.set_defaults(func=cmd_panel_check)

    pr = sub.add_parser("pair", help="make a one-time pairing code (and QR code) for the app")
    pr.add_argument("--panels", default="all", help="comma-separated panel ids, or all")
    pr.add_argument("--ttl", type=int, default=15, choices=range(1, 1441), metavar="MINUTES")
    pr.add_argument("--uses", type=int, default=1, choices=range(1, 51), metavar="N")
    pr.add_argument("--no-qr", action="store_true")
    pr.set_defaults(func=cmd_pair)

    dev = sub.add_parser("device", help="registered devices").add_subparsers(dest="device_command", required=True)
    dev.add_parser("list").set_defaults(func=cmd_device_list)
    for name, func in (("remove", cmd_device_remove), ("test", cmd_device_test)):
        d = dev.add_parser(name)
        d.add_argument("id")
        d.set_defaults(func=func)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "genkey":
        print(crypto.new_key())
        return 0
    try:
        cfg = configmod.load()
    except configmod.ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    logging.basicConfig(level=cfg.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return args.func(cfg, args)
