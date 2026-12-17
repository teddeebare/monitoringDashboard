"""The second step: nothing changes until a phone code unlocks the session."""

import base64
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

import lock
import lock_reset
import main

PASSWORD = "correct horse battery staple"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "history.db"))
    main.init_db()
    return TestClient(main.app)


@pytest.fixture
def admin(client):
    answer = client.post("/api/auth/register", json={"username": "admin", "password": PASSWORD})
    assert answer.status_code == 200, answer.text
    return sign_in(client)


def sign_in(client):
    answer = client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
    assert answer.status_code == 200, answer.text
    return {"Authorization": f"Bearer {answer.json()['token']}"}


def code(secret, offset=0):
    return lock.code_at(secret, int(time.time() // lock.STEP) + offset)


def enrol(client, headers):
    """Set up the phone code; returns the key. Leaves this session unlocked,
    with the current code used up."""
    setup = client.post("/api/lock/setup", json={"current_password": PASSWORD}, headers=headers)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    confirm = client.post("/api/lock/confirm", json={"code": code(secret)}, headers=headers)
    assert confirm.status_code == 200, confirm.text
    return secret


def change(client, headers):
    """An ordinary change: any would do."""
    return client.put("/api/dashboard", json={"revision": revision(client, headers), "groups": []}, headers=headers)


def revision(client, headers):
    return client.get("/api/dashboard", headers=headers).json()["revision"]


def expire(headers):
    """As if the idle time had passed."""
    conn = sqlite3.connect(main.DB_PATH)
    with conn:
        conn.execute("UPDATE sessions SET unlocked_until = ? WHERE unlocked_until IS NOT NULL", (time.time() - 1,))
    conn.close()


def test_codes_match_the_published_examples():
    # RFC 6238 appendix B, SHA-1, the last six of its eight digits.
    secret = base64.b32encode(b"12345678901234567890").decode()
    for at, expected in ((59, "287082"), (1111111109, "081804"), (2000000000, "279037")):
        assert lock.code_at(secret, at // 30) == expected


def test_without_a_phone_code_nothing_changes(client, admin):
    assert change(client, admin).status_code == 200
    assert client.get("/api/auth/agent-key", headers=admin).status_code == 200


def test_setup_draws_a_qr_code(client, admin, monkeypatch):
    setup = client.post("/api/lock/setup", json={"current_password": PASSWORD}, headers=admin).json()
    assert setup["qr"].startswith("data:image/svg+xml")
    # A server that could not install the library still sets up, by typing the key.
    monkeypatch.setattr(lock, "segno", None)
    setup = client.post("/api/lock/setup", json={"current_password": PASSWORD}, headers=admin).json()
    assert setup["qr"] is None and setup["secret"]


def test_a_new_session_can_look_but_not_change(client, admin):
    secret = enrol(client, admin)
    other = sign_in(client)
    assert client.get("/api/dashboard", headers=other).status_code == 200
    assert client.get("/api/lock", headers=other).json()["unlocked"] is False
    assert change(client, other).status_code == 423
    assert client.get("/api/auth/agent-key", headers=other).status_code == 423
    assert client.post("/api/stream/ticket", headers=other).status_code == 200
    assert client.post("/api/lock/unlock", json={"code": code(secret, 1)}, headers=other).status_code == 200
    assert change(client, other).status_code == 200
    assert client.get("/api/auth/agent-key", headers=other).status_code == 200


@pytest.mark.parametrize("method, path", [
    ("post", "/api/files/delete"), ("post", "/api/files/empty"), ("post", "/api/files/ticket"),
    ("post", "/api/backup/download"), ("post", "/api/agent-key/rotate"), ("put", "/api/services/config"),
    ("post", "/api/crowdsec/test"), ("post", "/api/sessions/revoke-others"), ("delete", "/api/devices/box"),
    ("put", "/api/settings/lock"), ("post", "/api/lock/setup"), ("delete", "/api/lock"),
])
def test_locked_requests(client, admin, method, path):
    enrol(client, admin)
    expire(admin)
    answer = client.request(method.upper(), path, json={}, headers=admin)
    assert answer.status_code == 423, answer.text


def test_the_unlock_ends_when_the_page_is_not_used(client, admin):
    enrol(client, admin)
    assert change(client, admin).status_code == 200
    expire(admin)
    assert change(client, admin).status_code == 423
    # Using the page does not bring an ended unlock back.
    assert client.post("/api/lock/touch", headers=admin).json()["unlocked"] is False


def test_use_starts_the_idle_time_again_and_looking_does_not(client, admin):
    enrol(client, admin)
    conn = sqlite3.connect(main.DB_PATH)
    with conn:
        conn.execute("UPDATE sessions SET unlocked_until = ?", (time.time() + 20,))
    conn.close()
    assert client.get("/api/lock", headers=admin).json()["seconds_left"] <= 20
    assert client.post("/api/lock/touch", headers=admin).json()["seconds_left"] > 250


def test_lock_now(client, admin):
    enrol(client, admin)
    assert client.post("/api/lock/now", headers=admin).json()["unlocked"] is False
    assert change(client, admin).status_code == 423


def test_a_code_works_once(client, admin):
    secret = enrol(client, admin)
    other = sign_in(client)
    used = code(secret, 1)
    assert client.post("/api/lock/unlock", json={"code": used}, headers=other).status_code == 200
    third = sign_in(client)
    assert client.post("/api/lock/unlock", json={"code": used}, headers=third).status_code == 403
    assert change(client, third).status_code == 423


def test_wrong_codes_are_limited(client, admin):
    secret = enrol(client, admin)
    expire(admin)
    wrong = "000000" if code(secret) != "000000" else "111111"
    for _ in range(5):
        assert client.post("/api/lock/unlock", json={"code": wrong}, headers=admin).status_code == 403
    assert client.post("/api/lock/unlock", json={"code": code(secret, 1)}, headers=admin).status_code == 429


def test_secrets_are_left_out_while_locked(client, admin):
    assert client.post("/api/checkins", json={"name": "Backup", "every": 3600, "grace": 600},
                       headers=admin).status_code == 200
    client.put("/api/settings/statuspage", json={"enabled": True}, headers=admin)
    enrol(client, admin)
    assert client.get("/api/checkins", headers=admin).json()[0]["token"]
    assert client.get("/api/backup", headers=admin).json()["key"]
    assert client.get("/api/settings/statuspage", headers=admin).json()["token"]
    expire(admin)
    assert "token" not in client.get("/api/checkins", headers=admin).json()[0]
    assert client.get("/api/backup", headers=admin).json()["key"] is None
    assert client.get("/api/settings/statuspage", headers=admin).json()["token"] == ""


def test_machines_are_not_affected(client, admin):
    enrol(client, admin)
    expire(admin)
    key = main.get_agent_auth_key()
    report = client.post("/api/report", json={"hostname": "lock-test"}, headers={"X-Agent-Key": key})
    main.devices.pop("lock-test", None)
    assert report.status_code == 200, report.text


def test_how_long_a_sign_in_lasts(client, admin):
    assert client.get("/api/lock", headers=admin).json()["signin_days"] == 14
    assert client.put("/api/settings/lock", json={"signin_days": 2, "idle_minutes": 10},
                      headers=admin).status_code == 200
    conn = sqlite3.connect(main.DB_PATH)
    longest = lambda: conn.execute("SELECT MAX(expires_at - created_at) FROM sessions").fetchone()[0]
    assert longest() <= 2 * 86400 + 1    # existing sign-ins are cut short
    sign_in(client)
    assert longest() <= 2 * 86400 + 1
    conn.close()
    assert client.get("/api/lock", headers=admin).json()["idle_minutes"] == 10


def test_a_shorter_idle_time_applies_to_the_unlock_already_running(client, admin):
    enrol(client, admin)
    assert client.get("/api/lock", headers=admin).json()["seconds_left"] > 250
    assert client.put("/api/settings/lock", json={"idle_minutes": 1}, headers=admin).status_code == 200
    assert client.get("/api/lock", headers=admin).json()["seconds_left"] <= 60


@pytest.mark.parametrize("payload", [{}, {"signin_days": 0}, {"signin_days": 91}, {"idle_minutes": "5"},
                                     {"idle_minutes": True}, {"idle_minutes": 61}])
def test_bad_times_are_refused(client, admin, payload):
    assert client.put("/api/settings/lock", json=payload, headers=admin).status_code == 400


def test_turning_it_off(client, admin):
    enrol(client, admin)
    assert client.request("DELETE", "/api/lock", json={"current_password": "not it"},
                          headers=admin).status_code == 403
    assert client.request("DELETE", "/api/lock", json={"current_password": PASSWORD},
                          headers=admin).status_code == 200
    assert client.get("/api/lock", headers=sign_in(client)).json()["enrolled"] is False


def test_the_lost_phone_reset(client, admin, monkeypatch):
    enrol(client, admin)
    monkeypatch.setattr(lock_reset, "DB_PATH", main.DB_PATH)
    assert lock_reset.main() == 0
    assert change(client, sign_in(client)).status_code == 200


def test_a_renamed_account_keeps_its_phone_code(client, admin):
    enrol(client, admin)
    renamed = client.put("/api/auth/account", json={"current_password": PASSWORD, "username": "owner"},
                         headers=admin)
    assert renamed.status_code == 200, renamed.text
    headers = {"Authorization": f"Bearer {renamed.json()['token']}"}
    assert change(client, headers).status_code == 423
