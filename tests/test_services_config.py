"""Editing the monitored services from Settings."""

import asyncio
import json
import urllib.error

import pytest
from fastapi.testclient import TestClient

import audit
import main
import serviceconfig

ONE = {"name": "Plex", "url": "http://10.0.0.1:32400", "icon": "fa-play", "category": "Media"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    async def answers(service):
        service["online"], service["latency"] = "down" not in service["url"], 1.0

    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setattr(main, "SERVICES_DIR", str(tmp_path))
    monkeypatch.setattr(main, "services_list", [])
    monkeypatch.setattr(main, "ping_service", answers)
    main.init_db()
    c = TestClient(main.app)
    token = c.post("/api/auth/register", json={"username": "tester", "password": "secret-1234"}).json()["token"]
    c.headers["Authorization"] = f"Bearer {token}"
    return c


def save(client, *services):
    return client.put("/api/services/config", json={"services": list(services)})


def test_saving_writes_the_file_and_takes_effect_at_once(client, tmp_path):
    reply = save(client, ONE, {"name": "Gone", "url": "https://down.example"})
    assert reply.status_code == 200, reply.text
    assert [(s["name"], s["online"]) for s in reply.json()["services"]] == [("Plex", True), ("Gone", False)]
    assert [s["name"] for s in main.services_list] == ["Plex", "Gone"]
    stored = json.loads((tmp_path / "services.local.json").read_text())
    assert stored[1] == {"name": "Gone", "url": "https://down.example", "icon": "fa-server",
                         "category": "General", "gateway_down": True}
    save(client, ONE)
    assert [s["name"] for s in main.services_list] == ["Plex"]
    assert len(json.loads((tmp_path / "services.local.json.bak").read_text())) == 2
    assert "services_changed" in audit.EVENTS
    assert client.get("/api/services/config").json()["services"][0]["url"] == ONE["url"]


@pytest.mark.parametrize("bad", [
    {"name": "", "url": "http://a"}, {"name": "x", "url": "a.example"}, {"name": "x", "url": "file:///etc/passwd"},
    {"name": "x", "url": "http://"}, {"name": "x", "url": "http://a:99999"}, {"name": "x", "url": "http://a b"},
    {"name": "x", "url": "http://a", "icon": 'fa-x" onclick="'}, "text"])
def test_a_bad_entry_changes_nothing(client, tmp_path, bad):
    assert save(client, ONE, bad).status_code == 400
    assert not (tmp_path / "services.local.json").exists() and main.services_list == []


def test_names_are_unique(client):
    assert save(client, ONE, {**ONE, "name": "plex"}).status_code == 400


def test_a_file_that_cannot_be_read_is_reported_not_replaced(client, tmp_path):
    (tmp_path / "services.local.json").write_text("[{broken")
    reply = client.get("/api/services/config")
    assert reply.status_code == 409 and "cannot be read" in reply.json()["detail"]


def test_only_admins(client):
    anonymous = TestClient(main.app)
    assert anonymous.get("/api/services/config").status_code == 401
    assert anonymous.put("/api/services/config", json={"services": []}).status_code == 401


@pytest.mark.parametrize("code, ticked, online", [
    (502, True, False), (503, True, False), (504, True, False), (502, False, True),
    (401, True, True), (404, True, True), (500, True, True)])
def test_gateway_errors_count_as_down(monkeypatch, code, ticked, online):
    def fail(request, timeout):
        raise urllib.error.HTTPError(request.full_url, code, "no", {}, None)

    monkeypatch.setattr(main._service_opener, "open", fail)
    service = {"url": "http://10.0.0.1", "gateway_down": ticked}
    asyncio.run(main.ping_service(service))
    assert service["online"] is online
