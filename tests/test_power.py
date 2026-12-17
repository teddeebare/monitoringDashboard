"""The machine's own power meter, and the electricity price set in Settings."""

import os
import sys

import pytest
from fastapi.testclient import TestClient

import main
import report_shape
import tariff
import weekly

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir, "agent"))
import agent  # noqa: E402

FLAT = {"peak": 0.3, "off_peak": 0.3, "gst": 0, "peak_hours": [0, 0], "peak_months": []}


@pytest.mark.parametrize("sub", ["", "device"])
def test_the_meter_is_found_where_either_kernel_layout_puts_it(tmp_path, monkeypatch, sub):
    monkeypatch.setattr(agent, "HWMON", str(tmp_path))
    assert agent.get_system_power() is None
    other = tmp_path / "hwmon1"
    other.mkdir()
    (other / "name").write_text("coretemp\n")
    (other / "power1_average").write_text("5000000\n")
    assert agent.get_system_power() is None
    meter = tmp_path / "hwmon0" / sub
    meter.mkdir(parents=True)
    (meter / "name").write_text("power_meter\n")
    (meter / "power1_average").write_text("119000000\n")
    assert agent.get_system_power() == 119.0
    (meter / "power1_average").write_text("0\n")
    assert agent.get_system_power() is None


def test_the_report_keeps_the_reading():
    assert report_shape.SHAPE["system_power"] == report_shape.SHAPE["cpu_power"]


def test_the_price_is_saved_checked_and_used(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "history.db"))
    main.init_db()
    c = TestClient(main.app)
    assert c.get("/api/settings/tariff").status_code == 401
    token = c.post("/api/auth/register", json={"username": "tester", "password": "secret-1234"}).json()["token"]
    c.headers["Authorization"] = f"Bearer {token}"
    assert c.get("/api/settings/tariff").json()["peak"] == weekly.TARIFF["peak"]
    for bad in [{**FLAT, "peak": -1}, {**FLAT, "off_peak": "1"}, {**FLAT, "gst": 10},
                {**FLAT, "peak_hours": [21, 15]}, {**FLAT, "peak_months": [13]}, {}]:
        assert c.put("/api/settings/tariff", json=bad).status_code == 400, bad
    assert c.put("/api/settings/tariff", json=FLAT).status_code == 200
    assert c.get("/api/settings/tariff").json() == tariff.read(main.DB_PATH) == FLAT
    assert weekly.rate_at(0, tariff.read(main.DB_PATH)) == 0.3
