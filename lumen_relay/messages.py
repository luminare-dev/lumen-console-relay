"""Notification texts in English and German, the same sentences as the app."""

from __future__ import annotations

import re

from .evaluate import Alert

MESSAGES = {
    "en": {
        "serverStopped": "{panel}: {server} stopped or crashed.",
        "serverCrashed": "{panel}: {server} crashed.",
        "serverUnreachable": "{panel}: {server} cannot be reached (node {node}).",
        "disk": "{panel}: {server} uses {percent} % of its disk.",
        "memory": "{panel}: {server} uses {percent} % of its memory.",
        "backup": "{panel}: the latest backup of {server} ({backup}) failed.",
        "nodeDown": "{panel}: node {node} does not answer.",
        "nodeDisk": "{panel}: node {node} has {percent} % of its disk allocated.",
        "nodeMemory": "{panel}: node {node} has {percent} % of its memory allocated.",
        "title": "Lumen Console",
        "titleCritical": "Lumen Console: action needed",
        "summary": "{panel}: {count} new problems. Open the app for the list.",
        "test": "Test from the relay {relay}: notifications arrive on this device.",
    },
    "de": {
        "serverStopped": "{panel}: {server} wurde gestoppt oder ist abgestürzt.",
        "serverCrashed": "{panel}: {server} ist abgestürzt.",
        "serverUnreachable": "{panel}: {server} ist nicht erreichbar (Node {node}).",
        "disk": "{panel}: {server} belegt {percent} % seines Speicherplatzes.",
        "memory": "{panel}: {server} nutzt {percent} % seines Arbeitsspeichers.",
        "backup": "{panel}: Das letzte Backup von {server} ({backup}) ist fehlgeschlagen.",
        "nodeDown": "{panel}: Node {node} antwortet nicht.",
        "nodeDisk": "{panel}: Auf Node {node} sind {percent} % des Speicherplatzes vergeben.",
        "nodeMemory": "{panel}: Auf Node {node} sind {percent} % des Arbeitsspeichers vergeben.",
        "title": "Lumen Console",
        "titleCritical": "Lumen Console: Handlungsbedarf",
        "summary": "{panel}: {count} neue Probleme. Die Liste steht in der App.",
        "test": "Test vom Relay {relay}: Benachrichtigungen kommen auf diesem Gerät an.",
    },
}

PLACEHOLDER = re.compile(r"\{([a-zA-Z]+)\}")


def text(key: str, language: str, **params) -> str:
    table = MESSAGES.get(language, MESSAGES["en"])
    template = table.get(key, MESSAGES["en"][key])
    return PLACEHOLDER.sub(lambda m: str(params.get(m.group(1), m.group(0))), template)


def alert_key(alert: Alert) -> str:
    if alert.kind == "serverStopped" and alert.params.get("crashed"):
        return "serverCrashed"
    if alert.kind == "nodeAllocated":
        return "nodeDisk" if alert.params.get("what") == "disk" else "nodeMemory"
    return alert.kind


def alert_text(alert: Alert, panel_name: str, language: str) -> str:
    return text(alert_key(alert), language, **{**alert.params, "panel": panel_name})


def title(severity: str, language: str) -> str:
    return text("titleCritical" if severity == "critical" else "title", language)
