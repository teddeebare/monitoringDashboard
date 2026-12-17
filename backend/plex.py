"""Plex: who is watching what right now, whether it plays directly or is
transcoded (and on what hardware), from inside or outside the network, and
what was added recently. Shown on the Media page.

Read with a Plex token the admin saves under Settings. The token and address
stay on this server; posters come through it too, and only those of items it
has just listed (GET /api/plex/posters/<id>).

What it hands the page has the same shape as jellyfin.py's, so one panel draws
both, and who sees it is chosen the same way. Plex being down is its service
probe's job; here the server alerts only when Plex refuses the token.

A server set to require secure connections refuses plain http from the network
but still answers on its own machine: on the same machine as this dashboard,
use http://127.0.0.1:32400.
"""

import re
import urllib.parse
from typing import List, Optional

from apiclient import ApiError, as_int, call, load_settings, save_settings
from jellyfin import Status  # noqa: F401 (same readings and poster bookkeeping)

POLL_EVERY = 30
REFUSED_AFTER = 600
RECENT_SHOWN = 12
IMAGE_MAX = 4 * 1024 * 1024

VISIBILITY = ("admins", "everyone", "off")
DEFAULT_SETTINGS = {"enabled": False, "url": "", "key": "", "show": "admins", "hidden_libraries": []}
ITEM_ID = re.compile(r"^[0-9]{1,12}$")
# Library type -> the Plex item type listed as "recently added" (movie, episode, album).
RECENT_TYPES = {"movie": 1, "show": 4, "artist": 9}


# --- Settings -------------------------------------------------------------------

def read_settings(db_path: str) -> dict:
    return load_settings(db_path, "plex", DEFAULT_SETTINGS)


def write_settings(db_path: str, settings: dict):
    save_settings(db_path, "plex", settings)


def public_settings(settings: dict) -> dict:
    return {"enabled": settings["enabled"], "url": settings["url"], "show": settings["show"],
            "hidden_libraries": settings["hidden_libraries"], "has_key": bool(settings["key"])}


def ready(settings: dict) -> bool:
    return bool(settings["enabled"] and settings["url"] and settings["key"])


# --- Talking to Plex ------------------------------------------------------------

def _get(url: str, token: str, path: str, **kwargs):
    headers = {"X-Plex-Token": token, "X-Plex-Client-Identifier": "wyrmwatch-dashboard",
               "X-Plex-Product": "Wyrmwatch"}
    return call("Plex", url, path, headers, **kwargs)


def _container(data) -> dict:
    found = data.get("MediaContainer") if isinstance(data, dict) else None
    return found if isinstance(found, dict) else {}


def _rows(data, key: str = "Metadata") -> List[dict]:
    rows = _container(data).get(key)
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _id(value) -> Optional[str]:
    text = str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    return text if ITEM_ID.match(text) else None


def _text(value, longest: int = 200) -> str:
    return str(value)[:longest] if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


def describe(item: dict) -> dict:
    """An item as the page shows it: a title, a line under it, and whose poster."""
    kind = item.get("type")
    title, subtitle, poster = _text(item.get("title")), "", _id(item.get("ratingKey"))
    if kind == "episode":
        series = _text(item.get("grandparentTitle"))
        season, episode = as_int(item.get("parentIndex")), as_int(item.get("index"))
        code = f"S{season:02d}E{episode:02d}" if season is not None and episode is not None else ""
        title, subtitle = series or title, " · ".join(p for p in (code, _text(item.get("title"))) if p)
        poster = _id(item.get("grandparentRatingKey")) or poster
    elif kind == "track":
        artist, album = _text(item.get("grandparentTitle"), 60), _text(item.get("parentTitle"))
        subtitle = " · ".join(p for p in (artist, album) if p)
        poster = _id(item.get("parentRatingKey")) or poster
    elif kind == "album":
        subtitle = _text(item.get("parentTitle"))
    elif as_int(item.get("year")):
        subtitle = str(as_int(item["year"]))
    return {"id": _id(item.get("ratingKey")), "type": _text(kind, 40).title(), "title": title,
            "subtitle": subtitle, "poster": poster, "runtime": (as_int(item.get("duration")) or 0) / 1000 or None}


def parse_sessions(data) -> List[dict]:
    """GET /status/sessions: what each player is playing."""
    playing = []
    for item in _rows(data):
        player, session = _dict(item.get("Player")), _dict(item.get("Session"))
        tc = _dict(item.get("TranscodeSession"))
        video, audio = tc.get("videoDecision"), tc.get("audioDecision")
        if "transcode" in (video, audio):
            method = "Transcode"
        elif "copy" in (video, audio):
            method = "Direct stream"
        else:
            method = "Direct play"
        transcode = None
        if method == "Transcode":
            hardware = tc.get("transcodeHwEncoding") or tc.get("transcodeHwDecoding")
            progress = tc.get("progress")
            transcode = {
                "video_direct": video != "transcode", "audio_direct": audio != "transcode",
                "video_codec": _text(tc.get("videoCodec"), 20), "audio_codec": _text(tc.get("audioCodec"), 20),
                "height": as_int(tc.get("height")), "bitrate": None,
                "hardware": _text(hardware, 20) if isinstance(hardware, str) else "",
                "reasons": [],          # Plex does not say why
                "progress": progress if isinstance(progress, (int, float)) else None,
            }
        offset = as_int(item.get("viewOffset"))
        kbps = as_int(session.get("bandwidth"))
        playing.append({
            "session": _text(session.get("id") or item.get("sessionKey"), 64),
            "user": _text(_dict(item.get("User")).get("title"), 60),
            "client": _text(player.get("product"), 60), "device": _text(player.get("title"), 60),
            "item": describe(item),
            "position": offset / 1000 if offset is not None else None,
            "paused": player.get("state") == "paused", "method": method, "transcode": transcode,
            "remote": session.get("location") == "wan",
            "mbps": round(kbps / 1000, 1) if kbps else None,
        })
    return playing


def fetch_sessions(url: str, token: str) -> List[dict]:
    return parse_sessions(_get(url, token, "/status/sessions"))


def group_recent(items: List[dict], shown: int = RECENT_SHOWN) -> List[dict]:
    """Newest first; a show's new episodes are one entry ("3 new episodes")."""
    items = sorted(items, key=lambda i: as_int(i.get("addedAt")) or 0, reverse=True)
    out, by_series = [], {}
    for item in items:
        entry = describe(item)
        if not entry["id"]:
            continue
        series = _id(item.get("grandparentRatingKey")) if item.get("type") == "episode" else None
        if series and series in by_series:
            by_series[series]["count"] += 1
            continue
        entry.update(added=as_int(item.get("addedAt")) or 0, count=1)
        if series:
            by_series[series] = entry
        out.append(entry)
    for entry in by_series.values():
        if entry["count"] > 1:
            entry["subtitle"] = f"{entry['count']} new episodes"
    return out[:shown]


def _page(url: str, token: str, key: str, size: int, extra: str = "") -> dict:
    return _get(url, token, f"/library/sections/{key}/all?X-Plex-Container-Start=0"
                            f"&X-Plex-Container-Size={size}{extra}") or {}


def fetch_library(url: str, token: str, hidden: List[str]) -> dict:
    """{"version", "server", "counts", "libraries", "recent"}."""
    info = _container(_get(url, token, "/"))
    libraries = [{"id": _id(d.get("key")), "name": _text(d.get("title"), 80), "type": _text(d.get("type"), 40)}
                 for d in _rows(_get(url, token, "/library/sections"), "Directory") if _id(d.get("key"))]
    counts = {"movies": None, "series": None, "episodes": None, "albums": None, "songs": None, "books": None}

    def add(name: str, page: dict):
        total = as_int(_container(page).get("totalSize"))
        if total is not None:
            counts[name] = (counts[name] or 0) + total

    items = []
    for lib in libraries:
        kind = lib["type"]
        if kind not in RECENT_TYPES:
            continue
        if kind == "movie":
            add("movies", _page(url, token, lib["id"], 0))
        elif kind == "show":
            add("series", _page(url, token, lib["id"], 0))
            add("episodes", _page(url, token, lib["id"], 0, "&type=4"))
        else:
            add("albums", _page(url, token, lib["id"], 0, "&type=9"))
        if lib["id"] not in hidden:
            items += _rows(_page(url, token, lib["id"], 30, f"&type={RECENT_TYPES[kind]}&sort=addedAt:desc"))
    return {"version": _text(info.get("version"), 40).split("-")[0], "server": _text(info.get("friendlyName"), 80),
            "counts": counts, "libraries": libraries, "recent": group_recent(items)}


def fetch_poster(url: str, token: str, item_id: str):
    """A poster-sized copy from Plex's image resizer, or the stored picture."""
    thumb = f"/library/metadata/{item_id}/thumb"
    try:
        data, kind = _get(url, token, "/photo/:/transcode?width=240&height=360&minSize=1&upscale=1&url="
                          + urllib.parse.quote(thumb, safe=""), binary=True, limit=IMAGE_MAX)
    except ApiError:
        data, kind = _get(url, token, thumb, binary=True, limit=IMAGE_MAX)
    kind = kind.split(";")[0].strip().lower()
    if kind not in ("image/jpeg", "image/webp", "image/png"):
        raise ApiError(f"Plex sent {kind or 'something'} instead of an image")
    return data, kind
