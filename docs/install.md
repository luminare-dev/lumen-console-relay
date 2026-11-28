# Installation

## Requirements

- Docker with the compose plugin, or Python 3.11+ with pip;
- a host name for the relay with a TLS certificate and a reverse proxy (Apache, nginx, Caddy);
- outbound https to the panel, its nodes (Wings port) and Expo or your ntfy server.

Memory: about 30 to 40 MB with a few dozen console sockets; the compose file caps the container
at 96 MB.

## Docker Compose

```bash
git clone https://github.com/luminare-dev/lumen-console-relay /opt/lumen-console-relay
cd /opt/lumen-console-relay
sudo install -d -m 700 /etc/lumen-console-relay
sudo install -m 600 examples/relay.env /etc/lumen-console-relay/relay.env
docker compose -f deploy/compose.yaml build
docker compose -f deploy/compose.yaml run --rm --no-deps relay genkey
sudoedit /etc/lumen-console-relay/relay.env      # RELAY_SECRET_KEY, RELAY_PUBLIC_URL, NTFY_* or EXPO_*
docker compose -f deploy/compose.yaml up -d
docker compose -f deploy/compose.yaml logs -f relay
```

The env file path can be changed with `RELAY_ENV_FILE=/path docker compose …`. Data lives in the
`relay-data` volume.

### Panels and pairing

```bash
alias relay='docker compose -f /opt/lumen-console-relay/deploy/compose.yaml exec relay lumen-relay'
relay panel add --id main --name "Main" --url https://panel.example.org --application-key
relay panel check main
relay pair                     # one-time code, valid 15 minutes, plus link and QR code
relay status
```

Read [panel-access.md](panel-access.md) before creating the keys. `qrencode` is not in the
image; run `relay pair --no-qr` and pipe the link into `qrencode -t ansiutf8` on the host, or
type the code into the app.

## Reverse proxy

Point a host name (for example `relay.example.org`) at the server and add the proxy lines:

- Apache: [deploy/apache-relay.conf](../deploy/apache-relay.conf) inside the HTTPS virtual host
  (KeyHelp: the subdomain's custom Apache directives);
- nginx: [deploy/nginx-relay.conf](../deploy/nginx-relay.conf).

Check with `curl https://relay.example.org/healthz` (`{"ok": true}`).

## Without Docker

```bash
sudo useradd --system --home /var/lib/lumen-console-relay --create-home lumen-relay
sudo -u lumen-relay python3 -m venv /var/lib/lumen-console-relay/venv
sudo -u lumen-relay /var/lib/lumen-console-relay/venv/bin/pip install \
  --require-hashes --only-binary=:all: -r requirements.txt
sudo cp -r lumen_relay /opt/lumen-console-relay/
```

`/etc/systemd/system/lumen-console-relay.service`:

```ini
[Unit]
Description=Lumen Console Relay
After=network-online.target
Wants=network-online.target

[Service]
User=lumen-relay
EnvironmentFile=/etc/lumen-console-relay/relay.env
Environment=RELAY_DATA_DIR=/var/lib/lumen-console-relay RELAY_LISTEN=127.0.0.1:2590 RELAY_TRUST_PROXY=true
Environment=PYTHONPATH=/opt/lumen-console-relay MALLOC_ARENA_MAX=2
ExecStart=/var/lib/lumen-console-relay/venv/bin/python -m lumen_relay serve
Restart=on-failure
MemoryMax=128M
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=/var/lib/lumen-console-relay

[Install]
WantedBy=multi-user.target
```

## Upgrades and backups

```bash
cd /opt/lumen-console-relay && git pull && docker compose -f deploy/compose.yaml up -d --build
```

The schema is created and upgraded on start. Back up the `relay-data` volume and, separately,
the env file: the database is useless without `RELAY_SECRET_KEY`.

## Uninstall

```bash
docker compose -f deploy/compose.yaml down -v     # removes the container and the data volume
sudo rm -r /etc/lumen-console-relay
```

Then delete the relay's API keys on the panel and the relay's ntfy user.
