"""What is kept from the new agents: the choices, and the readings chosen.

The choices (which agent each machine's data comes from, which readings are
saved, how many and for how long) live with the other settings. The saved
readings are in a database of their own, agents.db beside history.db, so it can
be emptied or deleted without touching the dashboard's history.

A reading is saved only when its machine is set to the new agent and it was
chosen. Everything else is held in memory by agent_receive.py and forgotten.
"""

import contextlib
import json
import os
import sqlite3
import time

from envvars import env

SOURCES = ("classic", "new")

# limit: readings saved per machine. keep_days: how long they are kept.
# hold_hours: how long an agent holds them while it cannot get them here.
DEFAULT_STORAGE = {"limit": 5, "keep_days": 7, "hold_hours": 24}
STORAGE_BOUNDS = {"limit": (1, 50), "keep_days": (1, 90), "hold_hours": (1, 72)}

# Seconds between a module's readings while nobody is looking; 0 is off.
MODULE_EVERY = (0, 10, 30, 60, 300, 900, 3600)
USUAL_EVERY = 10

AHEAD_SECONDS = 90      # how far ahead of this clock a reading's time may be
PRUNE_SECONDS = 3600
RECENT_SECONDS = 3600   # what the Settings page draws
RECENT_POINTS = 400

_pruned = 0.0
# Why the last attempt to save failed, for the Settings page.
error = None


# --- The choices ------------------------------------------------------------------

@contextlib.contextmanager
def _settings(db_path: str):
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
            yield conn
    finally:
        conn.close()


def _read(db_path: str, key: str) -> dict:
    with _settings(db_path) as db:
        row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else {}


def _write(db_path: str, key: str, value: dict):
    with _settings(db_path) as db:
        db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))


def storage(db_path: str) -> dict:
    return {**DEFAULT_STORAGE, **_read(db_path, "agent_storage")}


def set_storage(db_path: str, chosen: dict):
    _write(db_path, "agent_storage", chosen)


def sources(db_path: str) -> dict:
    """{machine name in lower case: "new"}. Anything not listed is classic."""
    return _read(db_path, "agent_sources")


def source_of(chosen: dict, name: str) -> str:
    return chosen.get(name.casefold(), "classic")


def set_source(db_path: str, name: str, source: str):
    chosen = sources(db_path)
    if source == "classic":
        chosen.pop(name.casefold(), None)
    else:
        chosen[name.casefold()] = source
    _write(db_path, "agent_sources", chosen)


def tracked(db_path: str) -> dict:
    """{agent id: [the readings chosen, as {id, label, unit, device}]}. The
    description is kept so the list still reads well before the agent is heard."""
    return _read(db_path, "agent_tracked")


def set_tracked(db_path: str, agent_id: str, chosen: list):
    everyone = tracked(db_path)
    if chosen:
        everyone[agent_id] = chosen
    else:
        everyone.pop(agent_id, None)
    _write(db_path, "agent_tracked", everyone)


def module_choices(db_path: str) -> dict:
    """{agent id: {module: seconds}} for those not left as usual."""
    return _read(db_path, "agent_modules")


def modules_for(db_path: str, agent_id: str):
    """What to tell an agent, or None when it cannot be read just now (the
    agent then carries on as it was)."""
    try:
        return module_choices(db_path).get(agent_id, {})
    except (sqlite3.Error, ValueError):
        return None


def set_module_choices(db_path: str, agent_id: str, choices: dict):
    everyone = module_choices(db_path)
    kept = {name: every for name, every in choices.items() if every != USUAL_EVERY}
    if kept:
        everyone[agent_id] = kept
    else:
        everyone.pop(agent_id, None)
    _write(db_path, "agent_modules", everyone)


# --- The saved readings -----------------------------------------------------------

def path(db_path: str) -> str:
    return env("AGENT_DB") or os.path.join(os.path.dirname(os.path.abspath(db_path)), "agents.db")


@contextlib.contextmanager
def _samples(db_path: str):
    file = path(db_path)
    if not os.path.exists(file):
        os.close(os.open(file, os.O_WRONLY | os.O_CREAT, 0o600))
    conn = sqlite3.connect(file)
    try:
        with conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS samples (
                agent_id TEXT NOT NULL, sensor_id TEXT NOT NULL, time_ms INTEGER NOT NULL, value,
                PRIMARY KEY (agent_id, sensor_id, time_ms)) WITHOUT ROWID""")
            yield conn
    finally:
        conn.close()


def _wanted(db_path: str, agent: dict) -> list:
    """The ids of the readings to save for this agent, as things are set now."""
    if source_of(sources(db_path), agent["name"]) != "new":
        return []
    chosen = tracked(db_path).get(agent["id"], [])
    return [entry["id"] for entry in chosen[:storage(db_path)["limit"]]]


def to_hold(db_path: str, agent: dict):
    """What the agent is to hold until it hears it is saved, or None when that
    cannot be read just now (the agent then keeps the list it has)."""
    try:
        return {"sensors": _wanted(db_path, agent), "seconds": storage(db_path)["hold_hours"] * 3600}
    except (sqlite3.Error, ValueError):
        return None


def keep(db_path: str, agent: dict, series: list) -> bool:
    """Save what was chosen from one report: [(sensor id, [[ms, value], ...])].
    False when it could not be saved, so the agent holds on to it; the report
    is not turned away."""
    global error
    try:
        wanted = set(_wanted(db_path, agent))
        if not wanted:
            return True
        now = time.time()
        oldest = (now - storage(db_path)["keep_days"] * 86400) * 1000
        newest = (now + AHEAD_SECONDS) * 1000
        rows = [(agent["id"], sensor_id, point[0], point[1])
                for sensor_id, points in series if sensor_id in wanted
                for point in points if oldest <= point[0] <= newest]
        with _samples(db_path) as db:
            db.executemany("INSERT OR IGNORE INTO samples VALUES (?, ?, ?, ?)", rows)
        error = None
        return True
    except (OSError, sqlite3.Error, ValueError) as problem:
        error = str(problem)
        return False


def prune(db_path: str, now: float = None):
    """Drop what is older than it is to be kept, at most once an hour."""
    global _pruned
    now = time.time() if now is None else now
    if now - _pruned < PRUNE_SECONDS or not os.path.exists(path(db_path)):
        return
    _pruned = now
    with _samples(db_path) as db:
        db.execute("DELETE FROM samples WHERE time_ms < ?",
                   (int((now - storage(db_path)["keep_days"] * 86400) * 1000),))


def saved(db_path: str, agent_id: str) -> list:
    """For each chosen reading: how much is saved, and the last hour of it."""
    chosen = tracked(db_path).get(agent_id, [])
    if not os.path.exists(path(db_path)):
        return [{**entry, "count": 0, "first": None, "last": None, "recent": []} for entry in chosen]
    since = int((time.time() - RECENT_SECONDS) * 1000)
    out = []
    with _samples(db_path) as db:
        for entry in chosen:
            key = (agent_id, entry["id"])
            count, first, last = db.execute(
                "SELECT COUNT(*), MIN(time_ms), MAX(time_ms) FROM samples "
                "WHERE agent_id = ? AND sensor_id = ?", key).fetchone()
            recent = db.execute(
                "SELECT time_ms, value FROM samples WHERE agent_id = ? AND sensor_id = ? AND time_ms >= ? "
                "ORDER BY time_ms DESC LIMIT ?", (*key, since, RECENT_POINTS)).fetchall()
            out.append({**entry, "count": count, "first": first, "last": last,
                        "recent": [list(point) for point in reversed(recent)]})
    return out


def delete_saved(db_path: str, agent_id: str) -> int:
    if not os.path.exists(path(db_path)):
        return 0
    with _samples(db_path) as db:
        return db.execute("DELETE FROM samples WHERE agent_id = ?", (agent_id,)).rowcount


def forget(db_path: str, agent_id: str):
    set_tracked(db_path, agent_id, [])
    set_module_choices(db_path, agent_id, {})
    delete_saved(db_path, agent_id)
