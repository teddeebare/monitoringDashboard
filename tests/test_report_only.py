"""A node held to sending its report: nothing else from its address is answered."""

import pytest
from fastapi.testclient import TestClient

import main

NODE = "10.0.0.1"


@pytest.fixture
def limited(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "history.db"))
    main.init_db()
    monkeypatch.setattr(main, "REPORT_ONLY", main.report_only_networks(f"{NODE}, 192.0.2.0/24"))


def client(address):
    return TestClient(main.app, client=(address, 50000))


def test_the_node_can_send_its_report(limited):
    answer = client(NODE).post("/api/report", json={"hostname": "vps-test"},
                               headers={"X-Agent-Key": main.get_agent_auth_key()})
    main.devices.pop("vps-test", None)
    assert answer.status_code == 200, answer.text


@pytest.mark.parametrize("method, path", [
    ("GET", "/"), ("GET", "/dashboard.html"), ("GET", "/api/version"), ("GET", "/api/auth/status"),
    ("POST", "/api/auth/login"), ("POST", "/api/auth/register"), ("GET", "/api/report"),
    ("GET", "/api/backup/snapshot"), ("POST", "/api/report/"),
])
@pytest.mark.parametrize("address", [NODE, "192.0.2.9", f"::ffff:{NODE}"])
def test_the_node_reaches_nothing_else(limited, address, method, path):
    assert client(address).request(method, path, json={}).status_code == 404


def test_a_forwarded_header_does_not_lift_the_limit(limited):
    answer = client(NODE).get("/api/version", headers={"X-Forwarded-For": "192.168.1.10"})
    assert answer.status_code == 404


def test_other_addresses_are_not_limited(limited):
    assert client("192.168.1.10").get("/api/version").status_code == 200


def test_a_mistake_in_the_list_is_not_ignored():
    assert main.report_only_networks("") == []
    with pytest.raises(ValueError):
        main.report_only_networks("10.0.0.1, the vps")
