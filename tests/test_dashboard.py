"""The Dashboard page's saved layout, and that it is the front page."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

import audit
import dashboard
import main

TILE = {"id": "t1", "type": "blank", "size": "wide", "title": "First", "options": {}}
GROUP = {"id": "g1", "name": "Media", "tiles": [TILE]}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "history.db"))
    main.init_db()
    c = TestClient(main.app)
    token = c.post("/api/auth/register", json={"username": "tester", "password": "secret-1234"}).json()["token"]
    c.headers["Authorization"] = f"Bearer {token}"
    return c


def save(client, revision, *groups):
    return client.put("/api/dashboard", json={"revision": revision, "groups": list(groups)})


def test_starts_empty_then_keeps_what_is_saved(client):
    assert client.get("/api/dashboard").json() == {"revision": 0, "groups": []}
    reply = save(client, 0, GROUP, {"id": "g2", "name": "Empty", "tiles": []})
    assert reply.status_code == 200, reply.text
    assert reply.json()["revision"] == 1
    assert client.get("/api/dashboard").json() == reply.json()
    assert reply.json()["groups"][0]["tiles"] == [TILE]
    assert "dashboard_changed" in audit.EVENTS


def test_a_tile_of_a_type_this_version_does_not_know_is_kept(client):
    later = {**TILE, "type": "from-later", "options": {"host": "alpha"}}
    assert save(client, 0, {**GROUP, "tiles": [later]}).status_code == 200
    assert client.get("/api/dashboard").json()["groups"][0]["tiles"] == [later]


def test_saving_over_a_newer_layout_is_refused(client):
    assert save(client, 0, GROUP).status_code == 200
    reply = save(client, 0, {**GROUP, "name": "Stale"})
    assert reply.status_code == 409
    assert client.get("/api/dashboard").json()["groups"][0]["name"] == "Media"


@pytest.mark.parametrize("bad", [
    "text", {**GROUP, "name": ""}, {**GROUP, "name": "x" * 41}, {**GROUP, "id": "G 1"},
    {**GROUP, "id": "g1\n"}, {**GROUP, "tiles": "none"},
    {**GROUP, "tiles": [TILE, TILE]},
    {**GROUP, "tiles": [{**TILE, "size": "huge"}]},
    {**GROUP, "tiles": [{**TILE, "type": 'x" onclick="'}]},
    {**GROUP, "tiles": [{**TILE, "title": 7}]},
    {**GROUP, "tiles": [{**TILE, "options": {"x": "y" * 3000}}]}])
def test_a_bad_layout_changes_nothing(client, bad):
    assert save(client, 0, bad).status_code == 400
    assert client.get("/api/dashboard").json() == {"revision": 0, "groups": []}


def test_too_many_tiles_are_refused(client):
    tiles = [{**TILE, "id": f"t{n}"} for n in range(dashboard.MAX_TILES + 1)]
    assert save(client, 0, {**GROUP, "tiles": tiles}).status_code == 400


def test_the_revision_is_required(client):
    assert client.put("/api/dashboard", json={"groups": []}).status_code == 400


def test_a_damaged_layout_is_reported_not_replaced(client):
    conn = sqlite3.connect(main.DB_PATH)
    with conn:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                     (dashboard.KEY, json.dumps({"groups": []})))
    conn.close()
    assert client.get("/api/dashboard").status_code == 409
    assert save(client, 0, GROUP).status_code == 400


def test_only_signed_in_accounts_read_and_only_admins_save(client):
    anonymous = TestClient(main.app)
    assert anonymous.get("/api/dashboard").status_code == 401
    assert anonymous.put("/api/dashboard", json={"revision": 0, "groups": []}).status_code == 401
    conn = sqlite3.connect(main.DB_PATH)
    with conn:
        conn.execute("UPDATE users SET role = 'viewer'")
    conn.close()
    assert client.get("/api/dashboard").status_code == 200
    assert save(client, 0, GROUP).status_code == 403


def test_the_dashboard_is_the_front_page(client):
    reply = client.get("/", follow_redirects=False)
    assert reply.status_code == 307 and reply.headers["location"] == "dashboard.html"
    assert "Dashboard" in client.get("/dashboard.html").text
    assert client.get("/index.html").status_code == 200
