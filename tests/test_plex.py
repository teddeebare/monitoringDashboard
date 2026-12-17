"""Plex: what is playing and how, from inside or outside, what was added,
posters through the server and only for listed items, who sees it, and the
refused-token alert."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from fastapi.testclient import TestClient

import alerting
import main
import plex

PASSWORD = "first-password"
TOKEN = "abcdefghij0123456789"
MOVIES, SHOWS, PRIVATE = "1", "2", "3"
JPEG = b"\xff\xd8\xff\xe0poster"


def episode(n, day):
    return {"ratingKey": str(100 + n), "type": "episode", "title": f"Episode {n}", "grandparentTitle": "The Show",
            "grandparentRatingKey": "500", "parentIndex": 2, "index": n, "addedAt": 1_000_000 + day,
            "duration": 2_700_000}


class FakePlex:
    def __init__(self):
        self.token = TOKEN
        self.resizer = True
        self.sessions = [
            {**episode(3, 10), "viewOffset": 600_000, "User": {"title": "aunty"},
             "Player": {"title": "Living room", "product": "Plex for LG", "state": "playing"},
             "Session": {"id": "s1", "bandwidth": 8200, "location": "wan"},
             "TranscodeSession": {"videoDecision": "transcode", "audioDecision": "copy", "videoCodec": "h264",
                                  "audioCodec": "aac", "height": 720, "progress": 12.5,
                                  "transcodeHwEncoding": "vaapi"}},
            {"ratingKey": "900", "type": "movie", "title": "A Film", "year": 1999, "duration": 7_200_000,
             "viewOffset": 0, "User": {"title": "admin"},
             "Player": {"title": "Shield", "product": "Plex for Android", "state": "paused"},
             "Session": {"id": "s2", "location": "lan"}},
        ]
        self.items = {
            MOVIES: [{"ratingKey": "901", "type": "movie", "title": "New Film", "year": 2026, "addedAt": 1_000_012}],
            SHOWS: [episode(1, 9), episode(2, 11), episode(3, 10)],
            PRIVATE: [{"ratingKey": "902", "type": "movie", "title": "Private Film", "addedAt": 1_000_013}],
        }
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, code, body, kind="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.end_headers()
                self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

            def box(self, **content):
                self.reply(200, {"MediaContainer": content})

            def do_GET(self):
                fake.requests.append(self.path)
                if self.headers.get("X-Plex-Token") != fake.token:
                    return self.reply(401, {})
                parts = urlsplit(self.path)
                path, query = parts.path, parse_qs(parts.query)
                if path == "/":
                    return self.box(version="1.41.3.9314-a0bfb8370", friendlyName="gandalf")
                if path == "/status/sessions":
                    return self.box(size=len(fake.sessions), Metadata=fake.sessions)
                if path == "/library/sections":
                    return self.box(Directory=[{"key": MOVIES, "title": "Movies", "type": "movie"},
                                               {"key": SHOWS, "title": "Shows", "type": "show"},
                                               {"key": PRIVATE, "title": "Private", "type": "movie"}])
                if path.startswith("/library/sections/"):
                    key = path.split("/")[3]
                    if query["X-Plex-Container-Size"] == ["0"]:
                        total = {MOVIES: 812, SHOWS: 140, PRIVATE: 2}[key]
                        if key == SHOWS and query.get("type") == ["4"]:
                            total = 9321
                        return self.box(size=0, totalSize=total)
                    return self.box(Metadata=fake.items[key])
                if path == "/photo/:/transcode":
                    if not fake.resizer or not unquote(query["url"][0]).startswith("/library/metadata/"):
                        return self.reply(404, {})
                    return self.reply(200, JPEG, "image/jpeg")
                if path.startswith("/library/metadata/") and path.endswith("/thumb"):
                    return self.reply(200, JPEG, "image/jpeg")
                self.reply(404, {})

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def fake():
    server = FakePlex()
    yield server
    server.close()


@pytest.fixture
def c(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "history.db"))
    main.init_db()
    main.plex_status.reset()
    main.alert_engine.active.clear()
    main.alert_engine.pending.clear()

    async def no_delivery(title, message, tone):
        pass
    monkeypatch.setattr(main, "deliver", no_delivery)
    client = TestClient(main.app)
    token = client.post("/api/auth/register", json={"username": "admin", "password": PASSWORD}).json()["token"]
    client.headers["Authorization"] = f"Bearer {token}"
    return client


def viewer(c):
    c.post("/api/users", json={"username": "hermes", "password": "viewer-pass-1", "role": "viewer",
                               "current_password": PASSWORD})
    token = c.post("/api/auth/login", json={"username": "hermes", "password": "viewer-pass-1"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def configure(c, fake, **extra):
    r = c.put("/api/settings/plex", json={"enabled": True, "url": fake.url + "/", "key": TOKEN, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_token_never_comes_back_and_only_admins_set_it(c, fake):
    saved = configure(c, fake)
    assert saved["has_key"] is True and saved["url"] == fake.url and TOKEN not in json.dumps(saved)
    assert [lib["name"] for lib in saved["libraries"]] == ["Movies", "Shows", "Private"]
    assert TOKEN not in json.dumps(c.get("/api/plex").json())
    assert not any(TOKEN in path for path in fake.requests)      # in a header, never in an address
    for bad in ({"url": "plex.lan"}, {"key": "a b"}, {"show": "all"}, {"hidden_libraries": ["../x"]}):
        assert c.put("/api/settings/plex", json=bad).status_code == 400, bad
    v = viewer(c)
    assert c.get("/api/settings/plex", headers=v).status_code == 403
    assert c.post("/api/plex/test", json={}, headers=v).status_code == 403


def test_the_connection_test(c, fake):
    r = c.post("/api/plex/test", json={"url": fake.url, "key": TOKEN}).json()
    assert (r["ok"], r["version"], r["server"], r["playing"], len(r["libraries"])) == \
        (True, "1.41.3.9314", "gandalf", 2, 3)
    r = c.post("/api/plex/test", json={"url": fake.url, "key": "wrong-token"})
    assert r.status_code == 502 and "refused" in r.json()["detail"]


def test_what_is_playing_and_how(c, fake):
    configure(c, fake)
    data = c.get("/api/plex").json()
    assert data["counts"] == {"movies": 814, "series": 140, "episodes": 9321, "albums": None, "songs": None,
                              "books": None}
    first, second = data["playing"]
    assert first["user"] == "aunty" and first["device"] == "Living room" and first["position"] == 600
    assert first["remote"] is True and first["mbps"] == 8.2
    assert first["item"] == {"id": "103", "type": "Episode", "title": "The Show",
                             "subtitle": "S02E03 · Episode 3", "poster": "500", "runtime": 2700}
    assert first["method"] == "Transcode"
    assert first["transcode"]["hardware"] == "vaapi" and first["transcode"]["video_direct"] is False
    assert first["transcode"]["audio_direct"] is True and first["transcode"]["height"] == 720
    assert second["paused"] is True and second["transcode"] is None and second["remote"] is False
    assert second["method"] == "Direct play" and second["mbps"] is None
    # An address on the server itself is not offered as a link.
    assert data["url"] == ""


def test_recently_added_groups_episodes_and_leaves_out_hidden_libraries(c, fake):
    configure(c, fake)
    recent = c.get("/api/plex").json()["recent"]
    assert [(r["title"], r["subtitle"]) for r in recent] == [
        ("Private Film", ""), ("New Film", "2026"), ("The Show", "3 new episodes")]
    configure(c, fake, hidden_libraries=[PRIVATE])
    recent = c.get("/api/plex").json()["recent"]
    assert [r["title"] for r in recent] == ["New Film", "The Show"]


def test_posters_only_for_what_was_listed_and_who_may_see(c, fake):
    configure(c, fake)
    assert c.get("/api/plex/posters/500").status_code == 404        # not listed yet
    c.get("/api/plex")
    r = c.get("/api/plex/posters/500")
    assert r.status_code == 200 and r.content == JPEG
    assert c.get("/api/plex/posters/777").status_code == 404        # never listed
    fake.resizer = False                                            # falls back to the stored picture
    assert c.get("/api/plex/posters/900").content == JPEG
    v = viewer(c)
    seen = c.get("/api/plex", headers=v).json()
    assert seen["shown"] is False and seen["playing"] is None and seen["recent"] is None
    assert seen["counts"]["movies"] == 814
    assert "aunty" not in json.dumps(seen) and "The Show" not in json.dumps(seen)
    assert c.get("/api/plex/posters/500", headers=v).status_code == 404
    c.put("/api/settings/plex", json={"show": "off"})
    assert c.get("/api/plex").json()["playing"] is None


def test_a_refused_token_alerts_after_ten_minutes(c, fake):
    configure(c, fake)
    fake.token = "rotated"
    asyncio.run(main.poll_plex())
    status = main.plex_status
    reading = status.refusing
    assert reading.refused is True
    engine = alerting.AlertEngine(started_at=0)
    assert engine.check_plex(reading.failing_since + 60, status, plex.REFUSED_AFTER) == []
    [(kind, alert)] = engine.check_plex(reading.failing_since + plex.REFUSED_AFTER, status, plex.REFUSED_AFTER)
    assert alert["title"] == "Plex refuses the dashboard" and alert["kind"] == "plex"
    fake.token = TOKEN
    asyncio.run(main.poll_plex())
    [(kind, alert)] = engine.check_plex(reading.failing_since or 0, status, plex.REFUSED_AFTER)
    assert kind == "resolved"
