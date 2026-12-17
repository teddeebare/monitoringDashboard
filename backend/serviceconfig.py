"""The list of monitored services as the Settings page edits it.

It lives in backend/services.local.json (git-ignored), the same file that can be
edited by hand. Saving keeps the previous version beside it as .bak."""

import json
import os
import re
import urllib.parse
from typing import List

MAX_SERVICES = 100
ICON = re.compile(r"^fa-[a-z0-9-]{1,40}$")


class ConfigError(ValueError):
    pass


def _entry(raw, number: int) -> dict:
    if not isinstance(raw, dict):
        raise ConfigError(f"Service {number} is not a service")

    def text(key, default=""):
        value = raw.get(key, default)
        if not isinstance(value, str):
            raise ConfigError(f"Service {number}: {key} must be text")
        return value.strip()

    name = text("name")
    if not 0 < len(name) <= 60:
        raise ConfigError(f"Service {number} needs a name of up to 60 characters")
    url = text("url")
    try:
        parts = urllib.parse.urlsplit(url)
        parts.port                                  # raises on a bad port
    except ValueError:
        parts = None
    if (parts is None or len(url) > 2000 or parts.scheme not in ("http", "https") or not parts.hostname
            or any(c.isspace() or ord(c) < 32 for c in url)):
        raise ConfigError(f"{name}: the address must look like http://192.168.1.10:8080 or https://example.com")
    icon = text("icon", "fa-server") or "fa-server"
    if not ICON.match(icon):
        raise ConfigError(f"{name}: the icon must be a Font Awesome name such as fa-film")
    category = text("category", "General") or "General"
    if len(category) > 40:
        raise ConfigError(f"{name}: the group name is too long")
    return {"name": name, "url": url, "icon": icon, "category": category,
            "gateway_down": raw.get("gateway_down", True) is not False}


def clean(entries) -> List[dict]:
    """The list, checked and tidied. Names are unique: history, alerts and the
    status page all go by name."""
    if not isinstance(entries, list) or len(entries) > MAX_SERVICES:
        raise ConfigError(f"Send a list of up to {MAX_SERVICES} services")
    result, seen = [], set()
    for number, raw in enumerate(entries, 1):
        entry = _entry(raw, number)
        if entry["name"].lower() in seen:
            raise ConfigError(f"Two services are called {entry['name']}")
        seen.add(entry["name"].lower())
        result.append(entry)
    return result


def _path(folder: str) -> str:
    local = os.path.join(folder, "services.local.json")
    return local if os.path.exists(local) else os.path.join(folder, "services.json")


def read(folder: str) -> List[dict]:
    """What is in the file now, hand edits included. A file that cannot be read
    is an error, so that saving cannot silently replace it."""
    path = _path(folder)
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            entries = json.load(f)
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise ValueError("it is not a list of services")
    except (OSError, ValueError) as e:
        raise ConfigError(f"{os.path.basename(path)} cannot be read ({e}). Fix it on the server first.") from None
    return [{"name": str(e.get("name", "")), "url": str(e.get("url", "")),
             "icon": str(e.get("icon") or "fa-server"), "category": str(e.get("category") or "General"),
             "gateway_down": e.get("gateway_down", True) is not False} for e in entries]


def write(folder: str, entries: List[dict]):
    """Replace services.local.json in one step, keeping the old one as .bak."""
    path = os.path.join(folder, "services.local.json")
    new = path + ".new"
    with open(new, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2, ensure_ascii=False)
        f.write("\n")
    if os.path.exists(path):
        with open(path, "rb") as old, open(path + ".bak", "wb") as kept:
            kept.write(old.read())
    os.replace(new, path)
