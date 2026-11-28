"""Settings from the environment (one env file, see examples/relay.env).

Every setting has a default except RELAY_SECRET_KEY, which encrypts the panel keys and push
addresses at rest. Secrets are read only from the environment, never from the command line.
"""

from __future__ import annotations

import base64
import binascii
import os
from dataclasses import dataclass
from pathlib import Path

EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"


class ConfigError(ValueError):
    pass


def _int(env: dict[str, str], name: str, default: int, low: int, high: int) -> int:
    raw = env.get(name, "").strip()
    if raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a whole number, not {raw!r}") from exc
    if not low <= value <= high:
        raise ConfigError(f"{name} must be between {low} and {high}, not {value}")
    return value


def _bool(env: dict[str, str], name: str, default: bool) -> bool:
    raw = env.get(name, "").strip().lower()
    if raw == "":
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} must be true or false, not {raw!r}")


def decode_key(value: str, name: str = "RELAY_SECRET_KEY") -> bytes:
    """A 32-byte key, written as base64 (url-safe or standard) or 64 hex characters."""
    value = value.strip()
    if len(value) == 64:
        try:
            return bytes.fromhex(value)
        except ValueError:
            pass
    try:
        key = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_" if ("-" in value or "_" in value) else None,
                               validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ConfigError(f"{name} is not base64 or hex") from exc
    if len(key) != 32:
        raise ConfigError(f"{name} must be 32 bytes (lumen-relay genkey makes one), not {len(key)}")
    return key


@dataclass(frozen=True)
class Config:
    secret_key: bytes
    old_secret_key: bytes | None = None
    data_dir: Path = Path("/data")
    listen_host: str = "0.0.0.0"  # noqa: S104 - inside the container; compose publishes on 127.0.0.1 only
    listen_port: int = 8080
    public_url: str = ""
    trust_proxy: bool = False
    registration_secret: str = ""
    poll_seconds: int = 60
    backup_every: int = 10
    max_servers: int = 300
    realtime: bool = True
    max_sockets: int = 50
    cooldown_minutes: int = 30
    device_max_per_hour: int = 30
    pair_attempts_per_minute: int = 5
    disk_percent: int = 90
    memory_percent: int = 95
    node_percent: int = 95
    expo_enabled: bool = True
    expo_access_token: str = ""
    expo_push_url: str = EXPO_PUSH_URL
    ntfy_url: str = ""
    ntfy_token: str = ""
    ntfy_topic_prefix: str = "lumenrelay_"
    insecure_test_mode: bool = False
    log_level: str = "info"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "relay.sqlite3"

    @property
    def transports(self) -> list[str]:
        out = []
        if self.expo_enabled:
            out.append("expo")
        if self.ntfy_url:
            out.append("ntfy")
        return out


def _https_or_test(url: str, name: str, insecure: bool) -> str:
    url = url.strip().rstrip("/")
    if url and not url.startswith("https://") and not (insecure and url.startswith("http://")):
        raise ConfigError(f"{name} must start with https://")
    return url


def load(env: dict[str, str] | None = None, require_key: bool = True) -> Config:
    env = dict(os.environ if env is None else env)
    raw_key = env.get("RELAY_SECRET_KEY", "")
    if not raw_key:
        if require_key:
            raise ConfigError("RELAY_SECRET_KEY is not set (lumen-relay genkey makes one)")
        key = b"\0" * 32
    else:
        key = decode_key(raw_key)
    old = env.get("RELAY_SECRET_KEY_OLD", "")
    insecure = _bool(env, "RELAY_INSECURE_TEST_MODE", False)
    listen = env.get("RELAY_LISTEN", "0.0.0.0:8080")  # noqa: S104
    host, _, port = listen.rpartition(":")
    if not host or not port.isdigit():
        raise ConfigError(f"RELAY_LISTEN must be host:port, not {listen!r}")
    prefix = env.get("NTFY_TOPIC_PREFIX", "lumenrelay_")
    if not prefix or len(prefix) > 32 or not all(c.isalnum() or c in "_-" for c in prefix):
        raise ConfigError("NTFY_TOPIC_PREFIX may use letters, digits, - and _ (1 to 32 characters)")
    level = env.get("RELAY_LOG_LEVEL", "info").lower()
    if level not in ("debug", "info", "warning", "error"):
        raise ConfigError("RELAY_LOG_LEVEL must be debug, info, warning or error")
    secret = env.get("RELAY_REGISTRATION_SECRET", "")
    if secret and len(secret) < 24:
        raise ConfigError("RELAY_REGISTRATION_SECRET must be at least 24 characters (or empty for pairing codes only)")
    return Config(
        secret_key=key,
        old_secret_key=decode_key(old, "RELAY_SECRET_KEY_OLD") if old else None,
        data_dir=Path(env.get("RELAY_DATA_DIR", "/data")),
        listen_host=host.strip("[]"),
        listen_port=int(port),
        public_url=_https_or_test(env.get("RELAY_PUBLIC_URL", ""), "RELAY_PUBLIC_URL", insecure),
        trust_proxy=_bool(env, "RELAY_TRUST_PROXY", False),
        registration_secret=secret,
        poll_seconds=_int(env, "RELAY_POLL_SECONDS", 60, 10 if not insecure else 1, 3600),
        backup_every=_int(env, "RELAY_BACKUP_EVERY", 10, 1, 1000),
        max_servers=_int(env, "RELAY_MAX_SERVERS", 300, 1, 5000),
        realtime=_bool(env, "RELAY_REALTIME", True),
        max_sockets=_int(env, "RELAY_MAX_SOCKETS", 50, 0, 1000),
        cooldown_minutes=_int(env, "RELAY_COOLDOWN_MINUTES", 30, 0, 1440),
        device_max_per_hour=_int(env, "RELAY_DEVICE_MAX_PER_HOUR", 30, 1, 1000),
        pair_attempts_per_minute=_int(env, "RELAY_PAIR_ATTEMPTS_PER_MINUTE", 5, 1, 100),
        disk_percent=_int(env, "RELAY_DISK_PERCENT", 90, 50, 99),
        memory_percent=_int(env, "RELAY_MEMORY_PERCENT", 95, 50, 100),
        node_percent=_int(env, "RELAY_NODE_PERCENT", 95, 50, 150),
        expo_enabled=_bool(env, "EXPO_ENABLED", True),
        expo_access_token=env.get("EXPO_ACCESS_TOKEN", ""),
        expo_push_url=_https_or_test(env.get("EXPO_PUSH_URL", EXPO_PUSH_URL), "EXPO_PUSH_URL", insecure),
        ntfy_url=_https_or_test(env.get("NTFY_URL", ""), "NTFY_URL", insecure),
        ntfy_token=env.get("NTFY_TOKEN", ""),
        ntfy_topic_prefix=prefix,
        insecure_test_mode=insecure,
        log_level=level,
    )
