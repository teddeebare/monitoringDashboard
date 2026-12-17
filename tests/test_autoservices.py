"""A connected app joins the Services list: once, without duplicates, following
its address, and never at the cost of saving the settings."""

import pytest
from fastapi.testclient import TestClient

import autoservices
import main
import serviceconfig

PASSWORD = "first-password"
# Nothing listens on port 9 here, so the probes answer at once.
SONARR = {"kind": "sonarr", "name": "Sonarr", "url": "http://127.0.0.1:9", "key": "k" * 32, "enabled": True}


@pytest.fixture
def c(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "history.db"))
    main.init_db()
    monkeypatch.setattr(main, "services_list", [])
    client = TestClient(main.app)
    token = client.post("/api/auth/register", json={"username": "admin", "password": PASSWORD}).json()["token"]
    client.headers["Authorization"] = f"Bearer {token}"
    return client


def listed(c):
    return [(s["name"], s["url"]) for s in c.get("/api/services/config").json()["services"]]


def save_apps(c, *apps):
    r = c.put("/api/settings/downloads", json={"apps": list(apps)})
    assert r.status_code == 200, r.text
    return r.json()["apps"]


def test_a_new_app_is_added_once_and_stays_removed(c):
    apps = save_apps(c, SONARR)
    assert listed(c) == [("Sonarr", "http://127.0.0.1:9")]
    assert c.get("/api/services/config").json()["services"][0]["category"] == "Downloads"
    assert c.put("/api/services/config", json={"services": []}).status_code == 200
    save_apps(c, {**SONARR, "id": apps[0]["id"]})                # saved again: it was taken off on purpose
    assert listed(c) == []


def test_a_listed_app_is_not_added_twice_and_the_list_follows_a_move(c):
    there = [{"name": "Shows", "url": "http://localhost:9/sonarr", "icon": "fa-tv", "category": "Media"}]
    assert c.put("/api/services/config", json={"services": there}).status_code == 200
    apps = save_apps(c, SONARR)                                   # same place, written differently
    assert listed(c) == [("Shows", "http://localhost:9/sonarr")]
    save_apps(c, {**SONARR, "id": apps[0]["id"], "url": "http://127.0.0.1:19"})
    assert listed(c) == [("Shows", "http://127.0.0.1:19/sonarr")]


def test_other_integrations_join_when_switched_on(c):
    url = "http://127.0.0.1:9"
    assert c.put("/api/settings/tdarr", json={"enabled": False, "url": url}).status_code == 200
    assert listed(c) == []
    assert c.put("/api/settings/tdarr", json={"enabled": True}).status_code == 200
    assert listed(c) == [("Tdarr", url)]


def test_a_refused_save_or_an_unreadable_list_changes_nothing(c):
    assert c.put("/api/settings/tdarr", json={"enabled": "yes", "url": "http://127.0.0.1:9"}).status_code == 400
    assert listed(c) == []
    path = main.SERVICES_DIR + "/services.local.json"
    with open(path, "w", encoding="utf-8") as f:
        f.write("not json")
    save_apps(c, SONARR)                                          # the settings are still saved
    with open(path, encoding="utf-8") as f:
        assert f.read() == "not json"


def test_the_plan_names_each_group():
    assert autoservices.connected("plex", {"enabled": True, "url": "http://127.0.0.1:32400"})["plex"]["name"] == "Plex"
    assert autoservices.connected("plex", {"enabled": False, "url": "http://127.0.0.1:32400"}) == {}
    assert autoservices.connected("crowdsec", {"enabled": True, "url": "http://x:1"}) == {}
    full = [{"name": f"s{i}", "url": f"http://h{i}"} for i in range(serviceconfig.MAX_SERVICES)]
    after = autoservices.connected("plex", {"enabled": True, "url": "http://plex:32400"})
    assert autoservices.plan({}, after, full)[1] == []
