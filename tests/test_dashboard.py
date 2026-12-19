"""The Overview page's saved layout, and that it is the front page."""

import json
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import audit
import dashboard
import main

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"

TILE = {"id": "t1", "type": "blank", "size": "wide", "title": "First", "options": {}}
GROUP = {"id": "g1", "name": "Media", "width": "regular", "tiles": [TILE]}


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


def test_a_group_without_a_width_is_regular(client):
    bare = {"id": "g1", "name": "Media", "tiles": []}
    assert save(client, 0, bare).status_code == 200
    assert client.get("/api/dashboard").json()["groups"] == [{**bare, "width": "regular"}]


@pytest.mark.parametrize("bad", ["huge", "", 3, None])
def test_a_width_that_is_not_one_of_the_three_is_refused(client, bad):
    assert save(client, 0, {**GROUP, "width": bad}).status_code == 400


@pytest.mark.parametrize("width", ["narrow", "regular", "wide"])
def test_each_width_is_kept(client, width):
    assert save(client, 0, {**GROUP, "width": width}).status_code == 200
    assert client.get("/api/dashboard").json()["groups"][0]["width"] == width


def test_a_tile_can_span_the_full_width(client):
    assert save(client, 0, {**GROUP, "tiles": [{**TILE, "size": "full"}]}).status_code == 200


def test_the_overview_is_the_front_page(client):
    reply = client.get("/", follow_redirects=False)
    assert reply.status_code == 307 and reply.headers["location"] == "index.html"
    assert "Overview" in client.get("/index.html").text


def test_the_old_dashboard_address_goes_to_the_overview(client):
    reply = client.get("/dashboard.html", follow_redirects=False)
    assert reply.status_code == 307 and reply.headers["location"] == "index.html"
    assert not (FRONTEND / "dashboard.html").exists()


def test_every_part_a_tile_shows_is_on_the_page():
    """A kind of tile names a piece of index.html; one that is not there draws a note."""
    page = (FRONTEND / "index.html").read_text(encoding="utf8")
    tiles = (FRONTEND / "js" / "dashboard-tiles.js").read_text(encoding="utf8")
    named = set(re.findall(r"partKind\('([a-z-]+)'", tiles))
    on_page = set(re.findall(r'data-part="([a-z-]+)"', page))
    assert named and named == on_page
    # The default layout offers each piece once, and nothing else.
    placed = re.findall(r"tile\('([a-z-]+)'", tiles)
    assert sorted(placed) == sorted(named)
