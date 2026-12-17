"""Connecting an app under Settings also puts it on the Services list, so that
it is entered once.

It watches the saving of the integration settings from outside, so none of
their own code takes part. An app is added when it is newly connected, not on
every save: one removed from the list stays removed. When a connected app's
address changes, the entries that pointed at the old one follow it. An app
already listed, by name or by address, is left as it is.
"""

import asyncio
import json
import sqlite3
import urllib.parse
from typing import Dict, List, Optional

from fastapi import Request

import serviceconfig

PREFIX = "/api/settings/"
# Settings name -> (name on the Services list, icon, group).
APPS = {
    "immich": ("Immich", "fa-images", "Media"),
    "plex": ("Plex", "fa-play", "Media"),
    "jellyfin": ("Jellyfin", "fa-play", "Media"),
    "seerr": ("Seerr", "fa-inbox", "Media"),
    "tdarr": ("Tdarr", "fa-gears", "Media"),
    "navidrome": ("Navidrome", "fa-music", "Media"),
    "backrest": ("Backrest", "fa-database", "General"),
    "scrutiny": ("Scrutiny", "fa-database", "General"),
    "netalertx": ("NetAlertX", "fa-network-wired", "Network"),
    "speedtest": ("Speedtest Tracker", "fa-chart-line", "Network"),
    "omniroute": ("OmniRoute", "fa-server", "AI"),
    "openwebui": ("Open WebUI", "fa-globe", "AI"),
    "ollama": ("Ollama", "fa-server", "AI"),
}
ARR_ICONS = {"sonarr": "fa-tv", "radarr": "fa-film", "lidarr": "fa-music", "readarr": "fa-book",
             "whisparr": "fa-film", "prowlarr": "fa-magnifying-glass-plus", "bazarr": "fa-film"}


def connected(key: str, settings: Optional[dict]) -> Dict[str, dict]:
    """The apps these settings connect to, by something that stays the same when
    the app is renamed or moved."""
    settings = settings or {}
    found = {}

    def add(ident, name, url, icon, category):
        if url:
            found[ident] = {"name": str(name)[:60], "url": url, "icon": icon, "category": category}

    if key == "downloads":
        for app in settings.get("apps") or []:
            if app.get("enabled"):
                add(app.get("id"), app.get("name") or str(app.get("kind", "")).title(), app.get("url"),
                    ARR_ICONS.get(app.get("kind"), "fa-server"), "Downloads")
        qbit = settings.get("qbit") or {}
        if qbit.get("enabled"):
            add("qbit", "qBittorrent", qbit.get("url"), "fa-download", "Downloads")
    elif key in APPS and settings.get("enabled"):
        name, icon, category = APPS[key]
        add(key, name, settings.get("url"), icon, category)
    return found


def _origin(url: str):
    """Where an address leads, however this machine was written."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    return ("127.0.0.1" if host in ("localhost", "::1") else host), port


def _moved(entry_url: str, new_url: str) -> str:
    """The entry's own path, at the app's new address."""
    old, new = urllib.parse.urlsplit(entry_url), urllib.parse.urlsplit(new_url)
    return urllib.parse.urlunsplit((new.scheme, new.netloc, old.path, old.query, ""))


def plan(before: Dict[str, dict], after: Dict[str, dict], services: List[dict]):
    """(the list as it should be, names added, names moved)."""
    result, added, moved = [dict(s) for s in services], [], []
    for ident, app in after.items():
        old = before.get(ident)
        if old is None:
            listed = any(s["name"].lower() == app["name"].lower() or _origin(s["url"]) == _origin(app["url"])
                         for s in result)
            if not listed and len(result) < serviceconfig.MAX_SERVICES:
                result.append({**app, "gateway_down": True})
                added.append(app["name"])
        elif _origin(old["url"]) != _origin(app["url"]):
            for entry in result:
                if _origin(entry["url"]) == _origin(old["url"]):
                    entry["url"] = _moved(entry["url"], app["url"])
                    moved.append(entry["name"])
    return result, added, moved


def _read(db_path: str, key: str) -> Optional[dict]:
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    finally:
        conn.close()
    return json.loads(row[0]) if row else None


class AutoServices:
    """Plain ASGI (see HardeningMiddleware). The list is brought up to date
    before the answer goes out, so the page that saved can read it at once."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        key = scope["path"][len(PREFIX):] if scope["type"] == "http" and scope["path"].startswith(PREFIX) else ""
        if scope.get("method") != "PUT" or (key not in APPS and key != "downloads"):
            return await self.app(scope, receive, send)
        import main
        try:
            before = await asyncio.to_thread(_read, main.DB_PATH, key)
        except Exception as e:
            # Without the old settings there is no telling what is new. Saving
            # still goes ahead: it may be what repairs them.
            print(f"Could not read the {key} settings: {e}")
            return await self.app(scope, receive, send)

        async def then_list(message):
            if message["type"] == "http.response.start" and message.get("status") == 200:
                try:
                    await self.update(main, scope, key, before)
                except Exception as e:          # the settings are saved either way
                    print(f"Could not add to the services list: {e}")
            await send(message)

        await self.app(scope, receive, then_list)

    async def update(self, main, scope, key: str, before: Optional[dict]):
        import api_services
        after = await asyncio.to_thread(_read, main.DB_PATH, key)
        old, new = connected(key, before), connected(key, after)
        if old == new:
            return
        async with api_services._lock:
            services = await asyncio.to_thread(serviceconfig.read, main.SERVICES_DIR)
            result, added, moved = plan(old, new, services)
            if not added and not moved:
                return
            entries = serviceconfig.clean(result)
            await asyncio.to_thread(serviceconfig.write, main.SERVICES_DIR, entries)
            await main.apply_services(entries)
        request = Request(scope)
        username = main.verify_session_token(main.bearer_token(request.headers.get("authorization")))
        changes = [f"added {name}" for name in added] + [f"moved {name}" for name in moved]
        await main.audit_event(request, "services_changed", username=username, actor=username,
                               detail="; ".join(changes)[:300])
