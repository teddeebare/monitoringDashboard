"""The electricity price behind the running cost, as set on the Settings page.

Until it is saved, the defaults in weekly.TARIFF (and frontend/js/config.js)
apply. Prices are per kWh; `gst` is the share of tax to add on top."""

import json
import math
import sqlite3

import weekly

KEY = "power_tariff"


def _number(payload: dict, name: str, label: str, top: float) -> float:
    value = payload.get(name)
    if (not isinstance(value, (int, float)) or isinstance(value, bool)
            or not math.isfinite(value) or not 0 <= value <= top):
        raise ValueError(f"{label} must be a number from 0 to {top:g}")
    return float(value)


def _whole(values, low: int, high: int, label: str) -> list:
    if not isinstance(values, list) or not all(
            isinstance(v, int) and not isinstance(v, bool) and low <= v <= high for v in values):
        raise ValueError(f"{label} must be whole numbers from {low} to {high}")
    return values


def clean(payload: dict) -> dict:
    hours = _whole(payload.get("peak_hours"), 0, 24, "Peak hours")
    if len(hours) != 2 or hours[0] > hours[1]:
        raise ValueError("Peak hours need a start and a later end")
    return {"peak": _number(payload, "peak", "The peak price", 100),
            "off_peak": _number(payload, "off_peak", "The price", 100),
            "gst": _number(payload, "gst", "The tax share", 1),
            "peak_hours": hours,
            "peak_months": sorted(set(_whole(payload.get("peak_months"), 1, 12, "Peak months")))}


def stored(conn) -> dict:
    """The saved tariff, else the default."""
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (KEY,)).fetchone()
        if row:
            return clean(json.loads(row[0]))
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        pass
    default = weekly.TARIFF
    return {**default, "peak_hours": list(default["peak_hours"]), "peak_months": list(default["peak_months"])}


def read(db_path: str) -> dict:
    conn = sqlite3.connect(db_path)
    try:
        return stored(conn)
    finally:
        conn.close()


def write(db_path: str, tariff: dict):
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                         (KEY, json.dumps(tariff)))
    finally:
        conn.close()
