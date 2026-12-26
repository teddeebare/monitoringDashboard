"""The new agents' port: who it accepts, and what it refuses."""

import asyncio
import hashlib
import json
import logging
import socket
import ssl
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

import agent_receive
import audit
import main

PASSWORD = "correct horse battery staple"

SENSOR = {"id": "net:eth0:rx_errors", "kind": "count", "value_type": "counter", "unit": "",
          "label": "Receive errors", "source": "net", "device": "eth0"}


class Agent:
    """Signs requests the way the real agent does."""

    def __init__(self, client, name="box"):
        self.client, self.name = client, name
        self.key = Ed25519PrivateKey.generate()
        self.public = self.key.public_key().public_bytes(serialization.Encoding.Raw,
                                                         serialization.PublicFormat.Raw)
        self.id = hashlib.sha256(self.public).hexdigest()
        self.number = 0

    def headers(self, method, path, body, sent=None, nonce=None):
        self.number += 1
        sent = str(int(time.time()) if sent is None else sent)
        nonce = nonce or hashlib.sha256(f"{self.id}{self.number}".encode()).hexdigest()[:32]
        signature = self.key.sign(agent_receive.message(method, path, sent, nonce, body)).hex()
        return {"X-Agent-Id": self.id, "X-Agent-Time": sent, "X-Agent-Nonce": nonce,
                "X-Agent-Signature": signature}

    def send(self, method, path, data, **signing):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        return self.client.request(method, path, content=body,
                                   headers=self.headers(method, path, body, **signing))

    def enrol(self, **signing):
        return self.send("POST", "/api/agent/v2/enrol", {
            "name": self.name, "public_key": self.public.hex(), "version": "0.1.0",
            "platform": "linux x86_64"}, **signing)

    def catalogue(self, sensors=(SENSOR,)):
        return self.send("PUT", "/api/agent/v2/catalogue", {"sensors": list(sensors)})

    def samples(self, series, **signing):
        return self.send("POST", "/api/agent/v2/samples", {"series": series}, **signing)


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setenv("WYRMWATCH_AGENT_TLS", str(tmp_path / "tls"))
    monkeypatch.setattr(main, "client_ip", lambda request: "192.168.1.10")
    main.init_db()
    agent_receive.reset()
    admin = TestClient(main.app)
    token = admin.post("/api/auth/register", json={"username": "admin", "password": PASSWORD}).json()["token"]
    admin.headers["Authorization"] = f"Bearer {token}"
    yield admin
    agent_receive.reset()


@pytest.fixture
def port(dashboard):
    return TestClient(agent_receive.app)


def approved(dashboard, port, name="box"):
    agent = Agent(port, name)
    assert agent.enrol().json() == {"state": "pending"}
    assert dashboard.post(f"/api/agents-v2/{agent.id}/approve").status_code == 200
    return agent


def readings(dashboard, agent):
    reply = dashboard.get(f"/api/agents-v2/{agent.id}/readings")
    assert reply.status_code == 200
    return {sensor["id"]: sensor["reading"] for sensor in reply.json()["sensors"]}


def events(event):
    conn = __import__("sqlite3").connect(main.DB_PATH)
    try:
        return conn.execute("SELECT detail FROM audit_log WHERE event = ?", (event,)).fetchall()
    finally:
        conn.close()


def test_an_agent_is_heard_only_after_an_admin_approves_it(dashboard, port):
    agent = Agent(port)
    assert agent.catalogue().status_code == 401          # never asked to join
    assert agent.enrol().json() == {"state": "pending"}
    assert agent.enrol().json() == {"state": "pending"}  # asking again adds nothing
    assert agent.catalogue().status_code == 403
    listed = dashboard.get("/api/agents-v2").json()["agents"]
    assert [(a["name"], a["state"]) for a in listed] == [("box", "pending")]
    assert listed[0]["fingerprint"].replace(" ", "") == agent.id[:16]

    assert dashboard.post(f"/api/agents-v2/{agent.id}/approve").status_code == 200
    assert agent.catalogue().json() == {"ok": True, "left_out": 0}
    sent = agent.samples([{"id": SENSOR["id"], "points": [[1000, 1], [3000, 3], [2000, 2]]}])
    assert sent.json() == {"ok": True, "left_out": 0, "want_catalogue": False, "saved": True,
                           "hold": {"sensors": [], "seconds": 86400}, "watching": False, "modules": {}}
    assert readings(dashboard, agent) == {SENSOR["id"]: [3000, 3]}
    assert len(events("agent_enrol_requested")) == 1 and len(events("agent_approved")) == 1


def test_a_sensor_that_stops_reading_shows_no_reading(dashboard, port):
    agent = approved(dashboard, port)
    agent.catalogue()
    agent.samples([{"id": SENSOR["id"], "points": [[1000, 5]]}])
    agent.samples([])
    assert readings(dashboard, agent) == {SENSOR["id"]: None}


MODULE = {"name": "network", "sources": ["net"], "sensors": 1, "cost_ms": 0.4, "why_not": ""}


def test_the_agent_hears_that_someone_is_looking(dashboard, port, monkeypatch):
    agent = approved(dashboard, port)
    agent.catalogue()
    assert agent.samples([]).json()["watching"] is False
    readings(dashboard, agent)
    assert agent.samples([]).json()["watching"] is True
    monkeypatch.setattr(agent_receive, "WATCH_SECONDS", 0)
    assert agent.samples([]).json()["watching"] is False
    monkeypatch.setattr(agent_receive, "WATCH_SECONDS", 15)
    agent_receive._watched.clear()
    assert dashboard.get(f"/api/agents-v2/{agent.id}/values").status_code == 200
    assert agent.samples([]).json()["watching"] is True


def test_a_part_report_leaves_the_other_readings_as_they_were(dashboard, port):
    agent = approved(dashboard, port)
    other = {**SENSOR, "id": "net:eth0:tx_errors"}
    agent.catalogue([SENSOR, other])
    agent.samples([{"id": SENSOR["id"], "points": [[5000, 1]]}, {"id": other["id"], "points": [[5000, 2]]}])
    part = agent.send("POST", "/api/agent/v2/samples",
                      {"series": [{"id": SENSOR["id"], "points": [[9000, 3]]}], "partial": True})
    assert part.status_code == 200
    assert readings(dashboard, agent) == {SENSOR["id"]: [9000, 3], other["id"]: [5000, 2]}
    # One caught up on late does not take the place of a newer one.
    agent.send("POST", "/api/agent/v2/samples",
               {"series": [{"id": SENSOR["id"], "points": [[6000, 9]]}], "partial": True})
    assert readings(dashboard, agent)[SENSOR["id"]] == [9000, 3]
    assert agent.send("POST", "/api/agent/v2/samples", {"series": [], "partial": "yes"}).status_code == 400


def test_an_agent_tells_its_modules_and_is_told_what_to_run(dashboard, port):
    agent = approved(dashboard, port)
    agent.catalogue()
    odd = [{**MODULE, "name": "Not A Name"}, {**MODULE, "extra": 1}, {**MODULE, "cost_ms": -1}, "network"]
    sent = agent.send("PUT", "/api/agent/v2/modules", {"modules": [MODULE, *odd]})
    assert sent.json() == {"ok": True, "left_out": 4}
    listed = dashboard.get(f"/api/agents-v2/{agent.id}/readings").json()["modules"]
    assert listed == [{**MODULE, "every": 10}]

    url = f"/api/agents-v2/{agent.id}/modules"
    assert dashboard.put(url, json={"modules": {"network": 0, "memory": 60, "power": 10}}).status_code == 200
    assert agent.samples([]).json()["modules"] == {"network": 0, "memory": 60}
    assert dashboard.get(f"/api/agents-v2/{agent.id}/readings").json()["modules"][0]["every"] == 0
    for wrong in ({"network": 7}, {"network": False}, {"Net Work": 10}, [], None):
        assert dashboard.put(url, json={"modules": wrong}).status_code == 400
    assert port.put(url, json={"modules": {}}).status_code == 404     # not on the agents' port
    assert len(events("agent_modules_changed")) == 1


def test_the_signed_text_is_the_one_the_agent_signs():
    """The agent's tests hold the same text."""
    assert agent_receive.message("POST", "/api/agent/v2/samples", "1700000000", "00ff", b"{}") == (
        b"wyrmwatch-agent/2\nPOST\n/api/agent/v2/samples\n1700000000\n00ff\n"
        b"44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a")


def test_readings_are_held_in_memory_and_never_saved(dashboard, port):
    agent = approved(dashboard, port)
    agent.catalogue()
    agent.samples([{"id": SENSOR["id"], "points": [[1000, 987654321]]}])
    conn = __import__("sqlite3").connect(main.DB_PATH)
    try:
        assert "987654321" not in "\n".join(conn.iterdump())
    finally:
        conn.close()
    agent_receive.reset()   # a restart
    assert agent.samples([]).json()["want_catalogue"] is True


def test_a_changed_or_borrowed_request_is_refused(dashboard, port):
    agent, other = approved(dashboard, port), approved(dashboard, port, "other")
    path, body = "/api/agent/v2/catalogue", json.dumps({"sensors": [SENSOR]}).encode()
    good = agent.headers("PUT", path, body)
    assert port.put(path, content=body + b" ", headers=good).status_code == 401
    assert port.post("/api/agent/v2/samples", content=body, headers=good).status_code == 401
    assert port.put(path, content=body, headers={**good, "X-Agent-Id": other.id}).status_code == 401
    assert port.put(path, content=body, headers={**good, "X-Agent-Signature": "0" * 128}).status_code == 401
    assert port.put(path, content=body).status_code == 401
    assert port.put(path, content=body, headers=good).status_code == 200
    assert port.put(path, content=body, headers=good).status_code == 409   # replayed


@pytest.mark.parametrize("off_by", [-200, 200])
def test_a_request_from_the_wrong_time_is_refused(dashboard, port, off_by):
    agent = approved(dashboard, port)
    assert agent.samples([], sent=int(time.time()) + off_by).status_code == 401


def test_a_request_signed_before_the_dashboard_started_is_refused(dashboard, port, monkeypatch):
    agent = approved(dashboard, port)
    monkeypatch.setattr(agent_receive, "_started", time.time())
    assert agent.samples([], sent=int(time.time()) - 5).status_code == 401


def test_an_enrolment_must_prove_it_holds_the_key(dashboard, port):
    agent, other = Agent(port), Agent(port, "other")
    body = {"name": "box", "public_key": other.public.hex(), "version": "0.1.0", "platform": "linux"}
    assert agent.send("POST", "/api/agent/v2/enrol", body).status_code == 401
    assert dashboard.get("/api/agents-v2").json()["agents"] == []


@pytest.mark.parametrize("name", ["", "<script>alert(1)</script>", "a\nb", "x" * 64, "'; --"])
def test_a_name_that_is_not_a_plain_name_is_refused(dashboard, port, name):
    assert Agent(port, name).enrol().status_code == 400


def test_revoked_and_forgotten_agents_are_refused(dashboard, port):
    agent = approved(dashboard, port)
    agent.catalogue()
    assert dashboard.post(f"/api/agents-v2/{agent.id}/revoke").status_code == 200
    assert agent.catalogue().status_code == 403
    assert agent.enrol().json() == {"state": "revoked"}   # cannot quietly rejoin
    assert dashboard.get(f"/api/agents-v2/{agent.id}/readings").status_code == 404
    assert dashboard.delete(f"/api/agents-v2/{agent.id}").status_code == 200
    assert agent.catalogue().status_code == 401


def test_strangers_cannot_fill_the_dashboard(dashboard, port, monkeypatch):
    monkeypatch.setattr(agent_receive, "MAX_PENDING", 2)
    assert [Agent(port, f"a{n}").enrol().status_code for n in range(3)] == [200, 200, 429]
    agent_receive.reset()
    monkeypatch.setattr(agent_receive, "ENROLS_PER_MINUTE", 3)
    one = Agent(port)
    assert [one.enrol().status_code for _ in range(4)][-1] == 429


def test_too_much_is_refused(dashboard, port):
    agent = approved(dashboard, port)
    assert agent.send("PUT", "/api/agent/v2/catalogue", b"x" * (agent_receive.MAX_BODY + 1)).status_code == 413
    assert Agent(port).send("POST", "/api/agent/v2/enrol", b"x" * 5000).status_code == 413
    too_many = [dict(SENSOR, id=f"s{n}") for n in range(agent_receive.MAX_SENSORS + 1)]
    assert agent.catalogue(too_many).status_code == 400


@pytest.mark.parametrize("body", [
    b"not json", b"[1]", b"\xff\xfe", b'{"sensors": NaN}', b"[" * 100000, b'{"sensors": 1}',
    b'{"sensors": [], "run": "rm -rf /"}', b'{"sensors": "[]"}',
])
def test_a_body_of_the_wrong_shape_is_refused(dashboard, port, body):
    agent = approved(dashboard, port)
    assert agent.send("PUT", "/api/agent/v2/catalogue", body).status_code == 400


@pytest.mark.parametrize("change", [
    {"id": ""}, {"id": "x" * 201}, {"id": "a\x00b"}, {"id": 5}, {"kind": "shell"}, {"kind": ["count"]},
    {"unit": "<b>"}, {"label": "a\x1b[31m"}, {"command": "reboot"}, {"wraps_at": "soon"},
    {"attributes": {"max": "1; DROP TABLE agents_v2"}}, {"attributes": [1]}, {"device": {"$ne": None}},
])
def test_a_sensor_of_the_wrong_shape_is_left_out_and_the_rest_kept(dashboard, port, change):
    agent = approved(dashboard, port)
    reply = agent.catalogue([SENSOR, {**SENSOR, "id": "second", **change}])
    assert reply.json() == {"ok": True, "left_out": 1}
    assert list(readings(dashboard, agent)) == [SENSOR["id"]]


@pytest.mark.parametrize("points", [
    [], [[1]], [[1, None]], [[1, True]], [[1.5, 1]], [[-1, 1]], [[1, [1]]], [[1, "x" * 201]],
    [[1, "a\x00"]], [[1, 1]] * 101, "[[1, 1]]",
])
def test_a_reading_of_the_wrong_shape_is_left_out(dashboard, port, points):
    agent = approved(dashboard, port)
    agent.catalogue()
    reply = agent.samples([{"id": SENSOR["id"], "points": points}])
    assert reply.json()["left_out"] == 1
    assert readings(dashboard, agent) == {SENSOR["id"]: None}


def test_readings_for_sensors_never_listed_are_dropped(dashboard, port):
    agent = approved(dashboard, port)
    agent.catalogue()
    agent.samples([{"id": "made-up", "points": [[1, 1]]}])
    assert agent_receive.live[agent.id]["values"] == {}


def test_hostile_text_is_only_ever_data(dashboard, port):
    """Markup and SQL in a label are kept as the characters they are."""
    agent = approved(dashboard, port)
    label = "<img src=x onerror=alert(1)>'; DROP TABLE agents_v2; --"
    assert agent.catalogue([{**SENSOR, "label": label}]).json()["left_out"] == 0
    reply = dashboard.get(f"/api/agents-v2/{agent.id}/readings")
    assert reply.headers["content-type"] == "application/json"
    assert reply.json()["sensors"][0]["label"] == label
    assert len(dashboard.get("/api/agents-v2").json()["agents"]) == 1


def test_admin_routes_need_an_admin(dashboard, port):
    agent = approved(dashboard, port)
    nobody = TestClient(main.app)
    for method, path in (("GET", "/api/agents-v2"), ("PUT", "/api/agents-v2/settings"),
                         ("POST", f"/api/agents-v2/{agent.id}/approve"),
                         ("POST", f"/api/agents-v2/{agent.id}/revoke"),
                         ("DELETE", f"/api/agents-v2/{agent.id}"),
                         ("GET", f"/api/agents-v2/{agent.id}/readings")):
        assert nobody.request(method, path, json={}).status_code == 401, path


def test_the_two_servers_share_no_routes(dashboard, port):
    assert port.get("/api/agents-v2").status_code == 404
    assert port.get("/").status_code == 404
    assert port.post("/api/auth/login", json={}).status_code == 404
    assert dashboard.post("/api/agent/v2/enrol", json={}).status_code in (404, 405)


def test_receiving_is_off_until_switched_on(dashboard):
    overview = dashboard.get("/api/agents-v2").json()["receiving"]
    assert overview["enabled"] is False and overview["listening"] is False
    assert dashboard.put("/api/agents-v2/settings", json={"port": 80}).status_code == 400
    assert dashboard.put("/api/agents-v2/settings", json={"enabled": "yes"}).status_code == 400
    for bad in ("example.com", "", 1, "0.0.0.0; reboot"):
        assert dashboard.put("/api/agents-v2/settings", json={"host": bad}).status_code == 400, bad
    assert dashboard.put("/api/agents-v2/settings", json={"host": "127.0.0.1"}).status_code == 200
    assert "agent_receiving_changed" in audit.EVENTS


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_the_port_speaks_tls_1_3_only_and_closes_when_switched_off(dashboard):
    number = free_port()

    def handshake(version):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        context.minimum_version = context.maximum_version = version
        with socket.create_connection(("127.0.0.1", number), timeout=5) as raw:
            with context.wrap_socket(raw) as tls:
                return tls.version(), hashlib.sha256(tls.getpeercert(True)).hexdigest()

    async def run():
        listener = agent_receive.Listener()
        on = {"enabled": True, "port": number, "host": "127.0.0.1"}
        await listener.apply(on)
        assert listener.error is None and listener.port == number
        await asyncio.sleep(0.3)
        version, seen = await asyncio.to_thread(handshake, ssl.TLSVersion.TLSv1_3)
        assert version == "TLSv1.3" and seen == agent_receive.certificate()[2]
        with pytest.raises((ssl.SSLError, ConnectionError)):
            await asyncio.to_thread(handshake, ssl.TLSVersion.TLSv1_2)
        await listener.apply({**on, "enabled": False})
        with pytest.raises(OSError):
            await asyncio.to_thread(handshake, ssl.TLSVersion.TLSv1_3)

    asyncio.run(run())


def test_the_port_leaves_the_dashboards_request_log_alone(dashboard):
    access = logging.getLogger("uvicorn.access")
    kept, handler, before = [], logging.Handler(), access.level
    handler.emit = lambda record: kept.append(record.getMessage())
    access.addHandler(handler)
    access.setLevel(logging.INFO)

    def log(path, status):
        access.info('%s - "%s %s HTTP/%s" %d', "192.168.1.10:5000", "PUT", path, "1.1", status)

    async def run():
        listener = agent_receive.Listener()
        await listener.apply({"enabled": True, "port": free_port(), "host": "127.0.0.1"})
        try:
            assert handler in access.handlers and access.level == logging.INFO
            log("/api/report", 200)
            log("/api/agent/v2/samples", 200)
            log("/api/agent/v2/samples", 401)
        finally:
            await listener.stop()

    try:
        asyncio.run(run())
    finally:
        access.removeHandler(handler)
        access.setLevel(before)
    # An agent's accepted requests are left out; a refusal and everything else stay.
    assert len(kept) == 2 and "/api/report" in kept[0] and kept[1].endswith("401")


def test_a_port_already_taken_leaves_the_dashboard_running(dashboard):
    with socket.create_server(("127.0.0.1", 0)) as taken:
        async def run():
            listener = agent_receive.Listener()
            await listener.apply({"enabled": True, "port": taken.getsockname()[1], "host": "127.0.0.1"})
            assert listener.port is None and listener.error

        asyncio.run(run())


def test_the_certificate_is_made_once(dashboard):
    cert_file, key_file, fingerprint = agent_receive.certificate()
    assert agent_receive.certificate()[2] == fingerprint
    assert b"PRIVATE KEY" in key_file.read_bytes() and b"PRIVATE KEY" not in cert_file.read_bytes()


def test_a_certificate_that_cannot_be_written_is_reported(dashboard, tmp_path, monkeypatch):
    blocked = tmp_path / "a-file"
    blocked.write_text("not a folder")
    monkeypatch.setenv("WYRMWATCH_AGENT_TLS", str(blocked / "tls"))
    reply = dashboard.put("/api/agents-v2/settings", json={"enabled": True, "port": 9096, "host": "127.0.0.1"})
    assert reply.status_code == 200
    receiving = dashboard.get("/api/agents-v2").json()["receiving"]
    assert receiving["fingerprint"] is None and receiving["error"]
