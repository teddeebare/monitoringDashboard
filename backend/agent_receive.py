"""Receives from the new agents, on a port of its own.

The port serves HTTPS (TLS 1.3 only) with a certificate the dashboard makes for
itself, and has these few routes and nothing else of the dashboard. Every
request is signed with the agent's own key, which an admin approves once.

Everything that arrives is treated as hostile: the signature is checked before
the body is read as anything, the body has a size limit and a fixed shape, and
what passes is only ever held as data. The latest of each reading is kept in
memory; only those an admin chose are saved (agent_store.py).

An agent sends every reading only while someone is looking at them on the
Settings page; otherwise just the saved ones.

docs: wyrmwatch-agent's docs/PROTOCOL.md.
"""

import asyncio
import contextlib
import datetime
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import socket
import sqlite3
import ssl
import threading
import time

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, HTTPException, Request
import uvicorn

from envvars import env

import agent_store
import audit

DEFAULT_SETTINGS = {"enabled": False, "port": 9096, "host": "0.0.0.0"}

SKEW = 90                    # seconds an agent's clock may be out
MAX_BODY = 2 * 1024 * 1024   # a catalogue of a large server is a tenth of this
MAX_ENROL_BODY = 4096
MAX_SENSORS = 5000
MAX_POINTS = 100             # per sensor in one request
LIVE_SPAN_MS = 30_000        # older than a report's newest by this is not a current reading
MAX_PENDING = 20
MAX_MODULES = 32
WATCH_SECONDS = 15           # someone is still looking this long after a page last asked
PENDING_SECONDS = 24 * 3600
BODY_SECONDS = 15            # to deliver a request's body
ENROLS_PER_MINUTE = 10       # from one address

KINDS = frozenset(("temperature", "fan", "voltage", "current", "power", "energy", "percent", "bytes",
                   "rate", "time", "frequency", "count", "state", "text"))
VALUE_TYPES = frozenset(("gauge", "counter", "state", "text"))
UNITS = frozenset(("", "C", "rpm", "V", "A", "W", "J", "%", "B", "B/s", "s", "Hz"))
SENSOR_KEYS = frozenset(("id", "kind", "value_type", "unit", "label", "source", "device",
                         "wraps_at", "attributes"))

HEX = {length: re.compile(r"[0-9a-f]{%d}" % length) for length in (32, 64, 128)}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,62}")
MODULE = re.compile(r"[a-z_]{1,32}")
MODULE_KEYS = frozenset(("name", "sources", "sensors", "cost_ms", "why_not"))


# --- The dashboard's certificate -------------------------------------------------

def tls_directory() -> Path:
    return Path(env("AGENT_TLS") or Path.home() / ".config/wyrmwatch/agent-tls")


def _write_private(path: Path, data: bytes):
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "wb") as out:
        out.write(data)


# The listener and an admin's request can both want the certificate the first time.
_certificate_lock = threading.Lock()


def certificate() -> tuple:
    """(certificate file, key file, SHA-256 fingerprint), made on first use.
    Agents are given the fingerprint and accept this certificate only."""
    directory = tls_directory()
    cert_file, key_file = directory / "cert.pem", directory / "key.pem"
    with _certificate_lock:
        if not (cert_file.exists() and key_file.exists()):
            _make_certificate(directory, cert_file, key_file)
    cert = x509.load_pem_x509_certificate(cert_file.read_bytes())
    der = cert.public_bytes(serialization.Encoding.DER)
    return cert_file, key_file, hashlib.sha256(der).hexdigest()


def _make_certificate(directory: Path, cert_file: Path, key_file: Path):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for stale in (cert_file, key_file):
        stale.unlink(missing_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "wyrmwatch-dashboard")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=365 * 30))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("wyrmwatch-dashboard")]), False)
            .sign(key, hashes.SHA256()))
    _write_private(key_file, key.private_bytes(serialization.Encoding.PEM,
                                               serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
    _write_private(cert_file, cert.public_bytes(serialization.Encoding.PEM))


# --- What is stored: settings and which agents there are ------------------------

@contextlib.contextmanager
def database(db_path: str):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS agents_v2 (
                id TEXT PRIMARY KEY, public_key TEXT NOT NULL, name TEXT NOT NULL,
                platform TEXT NOT NULL, version TEXT NOT NULL, state TEXT NOT NULL,
                requested_at REAL NOT NULL, approved_at REAL, approved_by TEXT)""")
            conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
            yield conn
    finally:
        conn.close()


def read_settings(db_path: str) -> dict:
    with database(db_path) as db:
        row = db.execute("SELECT value FROM settings WHERE key = 'agent_receiving'").fetchone()
    return {**DEFAULT_SETTINGS, **(json.loads(row[0]) if row else {})}


def write_settings(db_path: str, settings: dict):
    with database(db_path) as db:
        db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('agent_receiving', ?)",
                   (json.dumps(settings),))


def agents(db_path: str) -> list:
    with database(db_path) as db:
        return [dict(row) for row in db.execute("SELECT * FROM agents_v2 ORDER BY requested_at")]


def agent(db_path: str, agent_id: str):
    with database(db_path) as db:
        row = db.execute("SELECT * FROM agents_v2 WHERE id = ?", (agent_id,)).fetchone()
    return dict(row) if row else None


def approve(db_path: str, agent_id: str, by: str) -> bool:
    with database(db_path) as db:
        return db.execute("UPDATE agents_v2 SET state = 'approved', approved_at = ?, approved_by = ? "
                          "WHERE id = ?", (time.time(), by, agent_id)).rowcount == 1


def revoke(db_path: str, agent_id: str) -> bool:
    """The row is kept, so the same key cannot quietly ask to join again."""
    live.pop(agent_id, None)
    with database(db_path) as db:
        return db.execute("UPDATE agents_v2 SET state = 'revoked' WHERE id = ?", (agent_id,)).rowcount == 1


def forget(db_path: str, agent_id: str) -> bool:
    live.pop(agent_id, None)
    with database(db_path) as db:
        return db.execute("DELETE FROM agents_v2 WHERE id = ?", (agent_id,)).rowcount == 1


def short(agent_id: str) -> str:
    """The part of a fingerprint a person compares: the agent prints the same."""
    return " ".join(agent_id[i:i + 4] for i in range(0, 16, 4))


# --- What is only in memory -------------------------------------------------------

# agent id -> {"sensors": {id: sensor}, "values": {id: [ms, value]}, "modules": [module],
#              "seen": time, "listed": when the catalogue arrived}
live: dict = {}

_watched: dict = {}         # agent id -> when a page last asked for its readings

_nonces: dict = {}          # (agent id, nonce) -> when it may be forgotten
_enrols: dict = {}          # address -> times of recent enrol requests
_started = time.time()


def reset():
    """For tests: forget everything held in memory."""
    global _started
    live.clear()
    _watched.clear()
    _nonces.clear()
    _enrols.clear()
    _started = 0.0


def watch(agent_id: str):
    """A page has asked for this agent's readings: someone is looking."""
    _watched[agent_id] = time.monotonic()


def watching(agent_id: str) -> bool:
    return agent_id in _watched and time.monotonic() - _watched[agent_id] < WATCH_SECONDS


# --- Checking a request -----------------------------------------------------------

def message(method: str, path: str, sent: str, nonce: str, body: bytes) -> bytes:
    """What an agent signs."""
    return "\n".join(("wyrmwatch-agent/2", method, path, sent, nonce,
                      hashlib.sha256(body).hexdigest())).encode()


def _refused(status: int = 401, detail: str = "Not accepted"):
    return HTTPException(status, detail)


def _signed_headers(request: Request) -> tuple:
    """The four headers, when they are well formed and timely."""
    agent_id = request.headers.get("x-agent-id", "")
    sent = request.headers.get("x-agent-time", "")
    nonce = request.headers.get("x-agent-nonce", "")
    signature = request.headers.get("x-agent-signature", "")
    if not (HEX[64].fullmatch(agent_id) and HEX[32].fullmatch(nonce) and HEX[128].fullmatch(signature)
            and re.fullmatch(r"[0-9]{1,12}", sent)):
        raise _refused()
    # Nothing signed before this process started: the used numbers are gone.
    if abs(time.time() - int(sent)) > SKEW or int(sent) < int(_started):
        raise _refused(detail="Not accepted: check the clock")
    return agent_id, sent, nonce, signature


async def _body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise _refused(413, "Too large")
    chunks = []

    async def take():
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise _refused(413, "Too large")
            chunks.append(chunk)

    try:
        await asyncio.wait_for(take(), BODY_SECONDS)
    except asyncio.TimeoutError:
        raise _refused(408, "Too slow") from None
    return b"".join(chunks)


def _verify(public_key: str, signature: str, signed: bytes):
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key)).verify(bytes.fromhex(signature), signed)
    except (InvalidSignature, ValueError):
        raise _refused() from None


def _use_once(agent_id: str, nonce: str, sent: str):
    """Only after the signature holds, so strangers cannot fill the list."""
    now = time.time()
    if len(_nonces) > 1000:
        for key in [k for k, until in _nonces.items() if until < now]:
            del _nonces[key]
    if (agent_id, nonce) in _nonces:
        raise _refused(409, "Already used")
    _nonces[(agent_id, nonce)] = int(sent) + SKEW + 1


async def signed_body(request: Request, db_path: str) -> tuple:
    """(agent row, body) for a request from an approved agent."""
    agent_id, sent, nonce, signature = _signed_headers(request)
    row = await asyncio.to_thread(agent, db_path, agent_id)
    if row is None:
        raise _refused()
    body = await _body(request, MAX_BODY)
    _verify(row["public_key"], signature, message(request.method, request.url.path, sent, nonce, body))
    _use_once(agent_id, nonce, sent)
    if row["state"] != "approved":
        raise _refused(403, row["state"])
    return row, body


# --- Checking what was sent -------------------------------------------------------

def _no_constants(_name):
    raise ValueError("not a number")


def parse(body: bytes) -> dict:
    try:
        data = json.loads(body.decode("utf-8"), parse_constant=_no_constants)
    except (ValueError, RecursionError):
        raise _refused(400, "Not JSON") from None
    if not isinstance(data, dict):
        raise _refused(400, "Not the expected shape")
    return data


def _text(value, longest: int, empty: bool = False) -> bool:
    return (isinstance(value, str) and (empty or value != "") and len(value) <= longest
            and value.isprintable())


def _number(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _sensor(entry) -> bool:
    if not isinstance(entry, dict) or not set(entry) <= SENSOR_KEYS:
        return False
    attributes = entry.get("attributes", {})
    return (_text(entry.get("id"), 200) and len(entry["id"].encode()) <= 200
            and entry["id"] == entry["id"].strip()
            and isinstance(entry.get("kind"), str) and entry["kind"] in KINDS
            and isinstance(entry.get("value_type"), str) and entry["value_type"] in VALUE_TYPES
            and isinstance(entry.get("unit"), str) and entry["unit"] in UNITS
            and _text(entry.get("label"), 200, empty=True)
            and _text(entry.get("source"), 100, empty=True)
            and _text(entry.get("device"), 200, empty=True)
            and ("wraps_at" not in entry or _number(entry["wraps_at"]))
            and isinstance(attributes, dict) and len(attributes) <= 16
            and all(_text(k, 40) and _number(v) for k, v in attributes.items()))


def catalogue(data: dict) -> tuple:
    """({id: sensor}, how many were left out) from {"sensors": [...]}. An entry
    that is not the expected shape is left out, so one odd label on one drive
    does not blind the whole machine."""
    entries = data.get("sensors")
    if set(data) != {"sensors"} or not isinstance(entries, list) or len(entries) > MAX_SENSORS:
        raise _refused(400, "Not a catalogue")
    sensors = {}
    for entry in entries:
        if _sensor(entry):
            sensors.setdefault(entry["id"], entry)
    return sensors, len(entries) - len(sensors)


def _module(entry) -> bool:
    return (isinstance(entry, dict) and set(entry) == MODULE_KEYS
            and isinstance(entry["name"], str) and MODULE.fullmatch(entry["name"]) is not None
            and isinstance(entry["sources"], list) and len(entry["sources"]) <= 16
            and all(_text(source, 40) for source in entry["sources"])
            and isinstance(entry["sensors"], int) and not isinstance(entry["sensors"], bool)
            and 0 <= entry["sensors"] <= MAX_SENSORS
            and _number(entry["cost_ms"]) and entry["cost_ms"] >= 0
            and _text(entry["why_not"], 200, empty=True))


def modules(data: dict) -> tuple:
    """([module], how many were left out) from {"modules": [...]}."""
    entries = data.get("modules")
    if set(data) != {"modules"} or not isinstance(entries, list) or len(entries) > MAX_MODULES:
        raise _refused(400, "Not a list of modules")
    kept = [entry for entry in entries if _module(entry)]
    return kept, len(entries) - len(kept)


def _point(point) -> bool:
    return (isinstance(point, list) and len(point) == 2
            and isinstance(point[0], int) and not isinstance(point[0], bool) and 0 <= point[0] < 2 ** 53
            and (_number(point[1]) or _text(point[1], 200, empty=True)))


def samples(data: dict) -> tuple:
    """([(id, points)], how many series were left out) from
    {"series": [{"id": ..., "points": [...]}]}. "partial": true says that not
    every reading is in it, because nobody is looking."""
    series = data.get("series")
    if (not set(data) <= {"series", "partial"} or not isinstance(data.get("partial", False), bool)
            or not isinstance(series, list) or len(series) > MAX_SENSORS):
        raise _refused(400, "Not samples")
    kept = []
    for entry in series:
        if (isinstance(entry, dict) and set(entry) == {"id", "points"} and isinstance(entry["id"], str)
                and isinstance(entry["points"], list) and 0 < len(entry["points"]) <= MAX_POINTS
                and all(_point(point) for point in entry["points"])):
            kept.append((entry["id"], entry["points"]))
    return kept, len(series) - len(kept)


# --- The routes agents use --------------------------------------------------------

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def _database_path() -> str:
    import main
    return main.DB_PATH


def _enrol_allowed(address: str):
    now = time.time()
    if len(_enrols) >= 1000:
        for quiet in [a for a, times in _enrols.items() if now - times[-1] >= 60]:
            del _enrols[quiet]
    recent = [t for t in _enrols.get(address, []) if now - t < 60]
    if len(recent) >= ENROLS_PER_MINUTE or (address not in _enrols and len(_enrols) >= 1000):
        raise _refused(429, "Too many requests")
    _enrols[address] = recent + [now]


def _request_to_join(db_path: str, agent_id: str, data: dict) -> tuple:
    """(state, whether this is a new request)."""
    now = time.time()
    with database(db_path) as db:
        db.execute("DELETE FROM agents_v2 WHERE state = 'pending' AND requested_at < ?",
                   (now - PENDING_SECONDS,))
        row = db.execute("SELECT state FROM agents_v2 WHERE id = ?", (agent_id,)).fetchone()
        if row:
            return row["state"], False
        waiting = db.execute("SELECT COUNT(*) FROM agents_v2 WHERE state = 'pending'").fetchone()[0]
        if waiting >= MAX_PENDING:
            raise _refused(429, "Too many agents are waiting for approval")
        db.execute("INSERT INTO agents_v2 (id, public_key, name, platform, version, state, requested_at) "
                   "VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                   (agent_id, data["public_key"], data["name"], data["platform"], data["version"], now))
    return "pending", True


@app.post("/api/agent/v2/enrol")
async def enrol(request: Request):
    """Asks to join. Signed with the key being offered, which proves the agent
    holds its private half."""
    address = request.client.host if request.client else ""
    _enrol_allowed(address)
    agent_id, sent, nonce, signature = _signed_headers(request)
    body = await _body(request, MAX_ENROL_BODY)
    data = parse(body)
    if not (set(data) == {"name", "public_key", "version", "platform"}
            and all(isinstance(value, str) for value in data.values())
            and HEX[64].fullmatch(data["public_key"])
            and all(NAME.fullmatch(data[key]) for key in ("name", "version", "platform"))):
        raise _refused(400, "Not an enrolment")
    if hashlib.sha256(bytes.fromhex(data["public_key"])).hexdigest() != agent_id:
        raise _refused()
    _verify(data["public_key"], signature, message("POST", request.url.path, sent, nonce, body))
    _use_once(agent_id, nonce, sent)
    db_path = _database_path()
    state, new = await asyncio.to_thread(_request_to_join, db_path, agent_id, data)
    if new:
        await asyncio.to_thread(audit.record, db_path, "agent_enrol_requested", time.time(), ip=address,
                                detail=f"{data['name']} ({short(agent_id)})")
    return {"state": state}


@app.put("/api/agent/v2/catalogue")
async def put_catalogue(request: Request):
    row, body = await signed_body(request, _database_path())
    sensors, left_out = catalogue(parse(body))
    old = live.get(row["id"], {})
    now = time.time()
    live[row["id"]] = {"sensors": sensors, "seen": now, "listed": now, "modules": old.get("modules", []),
                       "values": {k: v for k, v in old.get("values", {}).items() if k in sensors}}
    return {"ok": True, "left_out": left_out}


@app.put("/api/agent/v2/modules")
async def put_modules(request: Request):
    row, body = await signed_body(request, _database_path())
    told, left_out = modules(parse(body))
    if row["id"] in live:     # otherwise the next report is asked for the catalogue first
        live[row["id"]].update(modules=told, listed=time.time())
    return {"ok": True, "left_out": left_out}


@app.post("/api/agent/v2/samples")
async def post_samples(request: Request):
    row, body = await signed_body(request, _database_path())
    data = parse(body)
    series, left_out = samples(data)
    # Before the catalogue is asked for again: after a restart the choices are
    # still known, so nothing chosen is lost.
    db_path = _database_path()
    reply = {"ok": True, "left_out": left_out, "watching": watching(row["id"]),
             "saved": await asyncio.to_thread(agent_store.keep, db_path, row, series)}
    choices = await asyncio.to_thread(agent_store.modules_for, db_path, row["id"])
    if choices is not None:
        reply["modules"] = choices
    hold = await asyncio.to_thread(agent_store.to_hold, db_path, row)
    if hold is not None:
        reply["hold"] = hold
    held = live.get(row["id"])
    if held is None:
        # A restart forgets the catalogue: ask for it again.
        return {**reply, "want_catalogue": True}
    held["seen"] = time.time()
    newest = {sensor_id: max(points, key=lambda point: point[0])
              for sensor_id, points in series if sensor_id in held["sensors"]}
    if data.get("partial"):
        # Nobody is looking: what is absent keeps its last value, which shows its age.
        for sensor_id, point in newest.items():
            if point[0] >= held["values"].get(sensor_id, point)[0]:
                held["values"][sensor_id] = point
    else:
        # Only what this report carried: a sensor that stopped reading shows no
        # reading, not its last one, nor one it is only now catching up on.
        latest = max((point[0] for point in newest.values()), default=0)
        held["values"] = {sensor_id: point for sensor_id, point in newest.items()
                          if point[0] >= latest - LIVE_SPAN_MS}
    return {**reply, "want_catalogue": False}


# --- The port ---------------------------------------------------------------------

class _QuietReports(logging.Filter):
    """The agents' port shares the dashboard's request log. Their accepted
    requests, one every few seconds each, are left out of it; refusals are not."""

    def filter(self, record):
        # uvicorn's request record: client, method, path, HTTP version, status.
        args = record.args
        return not (isinstance(args, tuple) and len(args) == 5
                    and str(args[2]).startswith("/api/agent/v2/") and args[4] < 400)


logging.getLogger("uvicorn.access").addFilter(_QuietReports())


class _Server(uvicorn.Server):
    """A second server in the dashboard's process: the first one keeps the
    signals."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


class Listener:
    """Opens and closes the agents' port as the settings say."""

    def __init__(self):
        self.server = None
        self.task = None
        self.port = None
        self.host = None
        self.error = None
        self.follower = None

    async def apply(self, settings: dict):
        host = settings.get("host", DEFAULT_SETTINGS["host"])
        wanted = settings["port"] if settings["enabled"] else None
        if wanted == self.port and host == self.host and (self.task is None or not self.task.done()):
            return
        await self.stop()
        if wanted is None:
            self.error = None
            return
        try:
            cert_file, key_file, _ = await asyncio.to_thread(certificate)
            # Bound here: uvicorn ends the whole process when a port is taken.
            family = socket.AF_INET6 if ":" in host else socket.AF_INET
            listening = socket.create_server((host, wanted), family=family)
        except (OSError, ValueError) as error:
            self.error = str(error)
            return

        def context(_config, _default):
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.minimum_version = ssl.TLSVersion.TLSv1_3
            tls.load_cert_chain(cert_file, key_file)
            return tls

        # No logging settings here: uvicorn's are for the whole process, so they
        # would change what the dashboard itself logs.
        config = uvicorn.Config(app, ssl_context_factory=context, lifespan="off", log_config=None,
                                server_header=False, limit_concurrency=64,
                                timeout_keep_alive=5, timeout_graceful_shutdown=3)
        self.server = _Server(config)
        self.task = asyncio.create_task(self.server.serve(sockets=[listening]))
        self.port, self.host, self.error = wanted, host, None

    async def stop(self):
        if self.task is not None:
            self.server.should_exit = True
            with contextlib.suppress(Exception):
                await self.task
        self.server = self.task = self.port = self.host = None

    def start(self, db_path: str):
        self.follower = asyncio.create_task(self._follow(db_path))

    async def close(self):
        if self.follower is not None:
            self.follower.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.follower
            self.follower = None
        await self.stop()

    async def _follow(self, db_path: str):
        """Follows the settings, so that a change made by any route takes hold."""
        while True:
            try:
                await self.apply(await asyncio.to_thread(read_settings, db_path))
            except Exception as error:  # the dashboard carries on without the port
                self.error = str(error)
            try:
                await asyncio.to_thread(agent_store.prune, db_path)
            except Exception as error:
                agent_store.error = str(error)
            await asyncio.sleep(3)


listener = Listener()
