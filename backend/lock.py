"""The second step: a code from a phone before anything can be changed.

Signing in lets you look. Once an account has a phone code set up, every
request that changes something is refused with 423 until the session has been
unlocked with a code. The unlock lasts while the page is being used and ends
after `idle_minutes` without use. An account without a phone code behaves as
before.

Codes are ordinary TOTP (RFC 6238: SHA-1, 6 digits, 30 seconds), so any
authenticator app works. The server's clock and the phone's must roughly agree.
The QR code for setting up is drawn here with segno; without it, setup still
works by typing the key.

This module also holds how long a sign-in lasts, the other half of the same
Settings section.
"""

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import struct
import urllib.parse
from typing import Optional

import auth

try:
    import segno
except ImportError:     # an update that could not install it must not stop the dashboard
    segno = None

STEP = 30           # seconds a code stands for
DIGITS = 6
DRIFT = 1           # steps either side accepted, for clocks a little apart
ISSUER = "Wyrmwatch"

SETTINGS_KEY = "lock"
DEFAULT_SETTINGS = {"idle_minutes": 5, "signin_days": auth.SESSION_DAYS}
RANGES = {"idle_minutes": (1, 60), "signin_days": (1, 90)}

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
# What a signed-in browser may still do while locked. Anything else that changes
# something is locked, so a new feature is covered without being listed.
OPEN_WHILE_LOCKED = {
    ("POST", "/api/stream/ticket"),     # the live updates
    ("POST", "/api/lock/unlock"),
    ("POST", "/api/lock/touch"),
    ("POST", "/api/lock/now"),
}
# Reading these hands out a secret, so they are locked like a change.
SECRET_READS = {"/api/auth/agent-key"}

COLUMNS = (("users", "totp_secret", "TEXT"), ("users", "totp_pending", "TEXT"),
           ("users", "totp_step", "INTEGER"), ("sessions", "unlocked_until", "REAL"))


def migrate(cursor):
    for table, name, kind in COLUMNS:
        if name not in {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


def needs_unlock(method: str, path: str) -> bool:
    if method in SAFE_METHODS:
        return path in SECRET_READS
    return (method, path) not in OPEN_WHILE_LOCKED


# --- Codes -----------------------------------------------------------------------

def new_secret() -> str:
    """160 bits, in the base32 authenticator apps expect."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii")


def code_at(secret: str, step: int) -> str:
    key = base64.b32decode(secret)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10 ** DIGITS).zfill(DIGITS)


def clean_code(code) -> Optional[str]:
    """The six digits of what was typed ("123 456" too), or None."""
    if not isinstance(code, str):
        return None
    digits = "".join(code.split())
    return digits if len(digits) == DIGITS and digits.isascii() and digits.isdigit() else None


def match_step(secret: str, code: str, now: float, after: Optional[int] = None) -> Optional[int]:
    """The time step `code` belongs to, ignoring steps up to `after` (codes
    already used), or None."""
    current = int(now // STEP)
    for step in range(current - DRIFT, current + DRIFT + 1):
        if after is not None and step <= after:
            continue
        if hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def otpauth_uri(secret: str, username: str) -> str:
    label = urllib.parse.quote(f"{ISSUER}:{username}")
    return f"otpauth://totp/{label}?" + urllib.parse.urlencode({"secret": secret, "issuer": ISSUER})


def qr_image(uri: str) -> Optional[str]:
    """The setup address as a QR code (an SVG data: URI), or None without segno.
    Black on white in either theme, with the quiet border scanners need."""
    if segno is None:
        return None
    return segno.make_qr(uri, error="m").svg_data_uri(scale=4, border=4, dark="#000", light="#fff")


# --- Settings ----------------------------------------------------------------------

def read_settings(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (SETTINGS_KEY,)).fetchone()
    try:
        stored = json.loads(row[0]) if row else {}
    except ValueError:
        stored = {}
    result = dict(DEFAULT_SETTINGS)
    for name, (low, high) in RANGES.items():
        value = stored.get(name)
        if type(value) is int and low <= value <= high:
            result[name] = value
    return result


def settings_problem(change: dict) -> Optional[str]:
    for name, value in change.items():
        low, high = RANGES[name]
        if type(value) is not int or not low <= value <= high:
            return f"{name} must be a whole number from {low} to {high}"
    return None


def save_settings(db_path: str, change: dict, now: float) -> dict:
    """Also cuts short any sign-in or unlock already running that now lasts longer
    than allowed."""
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            settings = {**read_settings(conn), **change}
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                         (SETTINGS_KEY, json.dumps(settings)))
            if "signin_days" in change:
                length = settings["signin_days"] * 86400
                conn.execute("UPDATE sessions SET expires_at = MIN(expires_at, COALESCE(created_at, ?) + ?)",
                             (now, length))
            if "idle_minutes" in change:
                conn.execute("UPDATE sessions SET unlocked_until = MIN(unlocked_until, ?) "
                             "WHERE unlocked_until IS NOT NULL", (now + settings["idle_minutes"] * 60,))
        return settings
    finally:
        conn.close()


def settings(db_path: str) -> dict:
    conn = sqlite3.connect(db_path)
    try:
        return read_settings(conn)
    finally:
        conn.close()


# --- State of an account and a session -----------------------------------------------

def _one(db_path: str, sql: str, args: tuple):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql, args).fetchone()
    finally:
        conn.close()


def _write(db_path: str, sql: str, args: tuple) -> int:
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            return conn.execute(sql, args).rowcount
    finally:
        conn.close()


def enrolled(db_path: str, username: str) -> bool:
    row = _one(db_path, "SELECT totp_secret FROM users WHERE username = ?", (username,))
    return bool(row and row[0])


def seconds_left(db_path: str, session_key: str, now: float) -> int:
    row = _one(db_path, "SELECT unlocked_until FROM sessions WHERE token = ?", (session_key,))
    return max(0, int(row[0] - now)) if row and row[0] else 0


def extend(db_path: str, session_key: str, now: float) -> bool:
    """Used just now: if the session is still unlocked, start the idle time
    again and return True."""
    until = now + settings(db_path)["idle_minutes"] * 60
    return _write(db_path, "UPDATE sessions SET unlocked_until = ? WHERE token = ? AND unlocked_until > ?",
                  (until, session_key, now)) == 1


def lock_now(db_path: str, session_key: str):
    _write(db_path, "UPDATE sessions SET unlocked_until = NULL WHERE token = ?", (session_key,))


def _open(db_path: str, session_key: str, now: float):
    until = now + settings(db_path)["idle_minutes"] * 60
    _write(db_path, "UPDATE sessions SET unlocked_until = ? WHERE token = ?", (until, session_key))


def unlock(db_path: str, username: str, session_key: str, code: str, now: float) -> bool:
    """Unlock this session if `code` is right and has not been used before."""
    row = _one(db_path, "SELECT totp_secret, totp_step FROM users WHERE username = ?", (username,))
    if not row or not row[0]:
        return False
    step = match_step(row[0], code, now, after=row[1])
    if step is None:
        return False
    # Only the first of two simultaneous requests with one code gets in.
    if _write(db_path, "UPDATE users SET totp_step = ? WHERE username = ? "
                       "AND (totp_step IS NULL OR totp_step < ?)", (step, username, step)) != 1:
        return False
    _open(db_path, session_key, now)
    return True


def start_setup(db_path: str, username: str) -> str:
    """A new secret, not in force until a code from it is confirmed."""
    secret = new_secret()
    _write(db_path, "UPDATE users SET totp_pending = ? WHERE username = ?", (secret, username))
    return secret


def confirm_setup(db_path: str, username: str, session_key: str, code: str, now: float) -> bool:
    row = _one(db_path, "SELECT totp_pending FROM users WHERE username = ?", (username,))
    if not row or not row[0]:
        return False
    step = match_step(row[0], code, now)
    if step is None:
        return False
    _write(db_path, "UPDATE users SET totp_secret = ?, totp_pending = NULL, totp_step = ? WHERE username = ?",
           (row[0], step, username))
    _open(db_path, session_key, now)
    return True


def remove(db_path: str, username: Optional[str] = None) -> int:
    """Turn the phone code off, for one account or (None) every account."""
    sql = "UPDATE users SET totp_secret = NULL, totp_pending = NULL, totp_step = NULL"
    if username is None:
        return _write(db_path, sql + " WHERE totp_secret IS NOT NULL", ())
    return _write(db_path, sql + " WHERE username = ?", (username,))
