"""The Overview page's layout: named groups, each holding tiles.

One layout for everyone who signs in; admins change it. It is kept as order and
size, never as positions on a screen, so the page can reflow to any width.

A tile is {id, type, size, title, options}. The server does not need to know the
types: the page draws them (frontend/js/dashboard-tiles.js), and one it does not
know is kept as it is, so going back to an older version loses nothing."""

import json
import re
import sqlite3

KEY = "dashboard_layout"
SIZES = ("compact", "normal", "wide", "large", "full")
WIDTHS = ("narrow", "regular", "wide")     # how wide a group's columns are
MAX_GROUPS = 30
MAX_TILES = 200
MAX_OPTIONS = 2000      # characters of JSON per tile

ID = re.compile(r"[a-z0-9-]{1,32}")
TYPE = re.compile(r"[a-z][a-z0-9-]{0,30}")


class Conflict(Exception):
    """The layout was saved by someone else since it was read."""


def _text(raw: dict, key: str, label: str, most: int, needed: bool) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text")
    value = value.strip()
    if len(value) > most or (needed and not value):
        raise ValueError(f"{label} needs {'1' if needed else '0'} to {most} characters")
    return value


def _id(raw: dict, seen: set, label: str) -> str:
    value = raw.get("id")
    if not isinstance(value, str) or not ID.fullmatch(value) or value in seen:
        raise ValueError(f"{label} needs an id of its own")
    seen.add(value)
    return value


def _tile(raw, seen: set) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("A tile is not a tile")
    kind = raw.get("type")
    if not isinstance(kind, str) or not TYPE.fullmatch(kind):
        raise ValueError("A tile has no usable type")
    size = raw.get("size", "normal")
    if size not in SIZES:
        raise ValueError(f"A tile's size must be one of {', '.join(SIZES)}")
    options = raw.get("options", {})
    if not isinstance(options, dict) or len(json.dumps(options)) > MAX_OPTIONS:
        raise ValueError("A tile's options are too large or not options")
    return {"id": _id(raw, seen, "A tile"), "type": kind, "size": size,
            "title": _text(raw, "title", "A tile's name", 60, False), "options": options}


def clean(groups) -> list:
    """The groups, checked and tidied."""
    if not isinstance(groups, list) or len(groups) > MAX_GROUPS:
        raise ValueError(f"Send a list of up to {MAX_GROUPS} groups")
    result, group_ids, tile_ids = [], set(), set()
    for raw in groups:
        if not isinstance(raw, dict) or not isinstance(raw.get("tiles", []), list):
            raise ValueError("A group is not a group")
        width = raw.get("width", "regular")
        if width not in WIDTHS:
            raise ValueError(f"A group's column width must be one of {', '.join(WIDTHS)}")
        result.append({"id": _id(raw, group_ids, "A group"),
                       "name": _text(raw, "name", "A group's name", 40, True), "width": width,
                       "tiles": [_tile(t, tile_ids) for t in raw.get("tiles", [])]})
        if len(tile_ids) > MAX_TILES:
            raise ValueError(f"A dashboard holds up to {MAX_TILES} tiles")
    return result


def _stored(conn) -> dict:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (KEY,)).fetchone()
    if not row:
        return {"revision": 0, "groups": []}
    try:
        saved = json.loads(row[0])
        return {"revision": int(saved["revision"]), "groups": clean(saved["groups"])}
    except (KeyError, TypeError) as e:
        raise ValueError(f"the saved layout is damaged ({e})") from None


def read(db_path: str) -> dict:
    """The saved layout, or an empty one. A saved layout that cannot be read is
    an error (ValueError), so that saving cannot silently replace it."""
    conn = sqlite3.connect(db_path)
    try:
        return _stored(conn)
    finally:
        conn.close()


def write(db_path: str, revision: int, groups: list) -> dict:
    """Save cleaned groups over the layout that had this revision."""
    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            current = _stored(conn)["revision"]
            if current != revision:
                raise Conflict
            saved = {"revision": current + 1, "groups": groups}
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                         (KEY, json.dumps(saved)))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        return saved
    finally:
        conn.close()
