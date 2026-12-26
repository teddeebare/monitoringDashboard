"""What is saved from the new agents, and the choices that decide it."""

import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

import agent_receive
import agent_store
import audit
import main

from test_agent_receive import PASSWORD, SENSOR, approved, dashboard, port  # noqa: F401  (fixtures)

TEMPERATURE = {"id": "hwmon:board:temp1", "kind": "temperature", "value_type": "gauge", "unit": "C",
               "label": "Inlet", "source": "hwmon", "device": "board"}
MODEL = {"id": "cpu:cpu:model", "kind": "text", "value_type": "text", "unit": "",
         "label": "Model", "source": "cpu", "device": "cpu"}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(agent_store, "error", None)
    monkeypatch.setattr(agent_store, "_pruned", 0.0)
    monkeypatch.setattr(main, "devices", {})


def now_ms(ago: float = 0) -> int:
    return int((time.time() - ago) * 1000)


@pytest.fixture
def box(dashboard, port):
    """An approved agent that has listed three readings."""
    agent = approved(dashboard, port)
    assert agent.catalogue([SENSOR, TEMPERATURE, MODEL]).status_code == 200
    return agent


def choose(dashboard, agent, *sensors):
    return dashboard.put(f"/api/agents-v2/{agent.id}/tracked", json={"sensors": [s["id"] for s in sensors]})


def use(dashboard, source, name="box"):
    return dashboard.put("/api/agents-v2/sources", json={"name": name, "source": source})


def report(agent, **values):
    """One report carrying a temperature, and whatever else is given."""
    points = {TEMPERATURE["id"]: [[now_ms(), 21.5]], SENSOR["id"]: [[now_ms(), 4]], **values}
    reply = agent.samples([{"id": key, "points": value} for key, value in points.items()])
    assert reply.status_code == 200
    return reply.json()


def saved(dashboard, agent) -> dict:
    reply = dashboard.get(f"/api/agents-v2/{agent.id}/saved")
    assert reply.status_code == 200
    return {entry["id"]: entry for entry in reply.json()["readings"]}


def test_nothing_is_saved_until_the_machine_uses_the_new_agent(dashboard, box):
    assert choose(dashboard, box, TEMPERATURE).status_code == 200
    report(box)
    assert saved(dashboard, box)[TEMPERATURE["id"]]["count"] == 0

    assert use(dashboard, "new").status_code == 200
    report(box)
    entry = saved(dashboard, box)[TEMPERATURE["id"]]
    assert (entry["count"], entry["recent"][-1][1], entry["label"], entry["unit"]) == (1, 21.5, "Inlet", "C")


def test_only_the_chosen_readings_are_saved_with_every_point_sent(dashboard, box):
    choose(dashboard, box, TEMPERATURE, MODEL)
    use(dashboard, "new")
    report(box, **{TEMPERATURE["id"]: [[now_ms(20), 20], [now_ms(10), 21]], MODEL["id"]: [[now_ms(), "Example CPU"]]})
    held = saved(dashboard, box)
    assert set(held) == {TEMPERATURE["id"], MODEL["id"]}
    assert [value for _, value in held[TEMPERATURE["id"]]["recent"]] == [20, 21]
    assert held[MODEL["id"]]["recent"][-1][1] == "Example CPU"
    # The chosen readings are in a database of their own.
    history = sqlite3.connect(main.DB_PATH)
    assert history.execute("SELECT name FROM sqlite_master WHERE name = 'samples'").fetchall() == []
    history.close()


def test_the_same_report_twice_is_saved_once(dashboard, box):
    choose(dashboard, box, TEMPERATURE)
    use(dashboard, "new")
    point = [[now_ms(), 30]]
    report(box, **{TEMPERATURE["id"]: point})
    report(box, **{TEMPERATURE["id"]: point})
    assert saved(dashboard, box)[TEMPERATURE["id"]]["count"] == 1


def test_times_outside_what_is_kept_are_left_out(dashboard, box):
    choose(dashboard, box, TEMPERATURE)
    use(dashboard, "new")
    report(box, **{TEMPERATURE["id"]: [[1000, 1], [now_ms(-3600), 2], [now_ms(8 * 86400), 3], [now_ms(), 4]]})
    assert [value for _, value in saved(dashboard, box)[TEMPERATURE["id"]]["recent"]] == [4]


def test_a_restart_of_the_dashboard_loses_nothing_chosen(dashboard, box):
    choose(dashboard, box, TEMPERATURE)
    use(dashboard, "new")
    agent_receive.live.clear()   # as after a restart: the list of readings is gone
    assert report(box)["want_catalogue"] is True
    assert saved(dashboard, box)[TEMPERATURE["id"]]["count"] == 1


def test_no_more_than_the_limit_can_be_chosen(dashboard, box):
    assert dashboard.put("/api/agents-v2/storage", json={"limit": 1}).status_code == 200
    reply = choose(dashboard, box, TEMPERATURE, MODEL)
    assert (reply.status_code, reply.json()["detail"]) == (400, "Choose no more than 1 readings")
    assert choose(dashboard, box, TEMPERATURE).status_code == 200


def test_lowering_the_limit_saves_only_the_first_chosen(dashboard, box):
    choose(dashboard, box, TEMPERATURE, SENSOR)
    use(dashboard, "new")
    dashboard.put("/api/agents-v2/storage", json={"limit": 1})
    report(box)
    held = saved(dashboard, box)
    assert (held[TEMPERATURE["id"]]["count"], held[SENSOR["id"]]["count"]) == (1, 0)


def test_only_listed_readings_and_known_machines_can_be_chosen(dashboard, box):
    assert choose(dashboard, box, {"id": "made:up"}).status_code == 400
    assert dashboard.put(f"/api/agents-v2/{box.id}/tracked", json={"sensors": "x"}).status_code == 400
    assert use(dashboard, "new", "elsewhere").status_code == 404
    assert use(dashboard, "other").status_code == 400
    for field, value in (("limit", 0), ("limit", 51), ("keep_days", 91), ("keep_days", True)):
        assert dashboard.put("/api/agents-v2/storage", json={field: value}).status_code == 400, (field, value)


def test_machines_show_both_kinds_of_agent_and_their_source(dashboard, box, monkeypatch):
    monkeypatch.setattr(main, "devices", {"Box": {"last_seen": 1.0}, "old": {"last_seen": 2.0}})
    machines = {m["name"]: m for m in dashboard.get("/api/agents-v2").json()["machines"]}
    assert set(machines) == {"Box", "old"}   # one machine, though the two agents spell it differently
    assert (machines["Box"]["classic"], machines["Box"]["agent_id"], machines["Box"]["source"]) == (True, box.id, "classic")
    assert (machines["old"]["classic"], machines["old"]["agent_id"]) == (True, None)
    assert use(dashboard, "new", "old").status_code == 409   # nothing there to take data from
    assert use(dashboard, "new", "box").status_code == 200
    assert [m["source"] for m in dashboard.get("/api/agents-v2").json()["machines"]] == ["new", "classic"]
    assert use(dashboard, "classic", "box").status_code == 200
    assert agent_store.sources(main.DB_PATH) == {}


def test_saved_readings_can_be_deleted_and_go_with_a_forgotten_agent(dashboard, box):
    choose(dashboard, box, TEMPERATURE)
    use(dashboard, "new")
    report(box)
    assert dashboard.delete(f"/api/agents-v2/{box.id}/saved").json() == {"deleted": 1}
    assert saved(dashboard, box)[TEMPERATURE["id"]]["count"] == 0
    report(box)
    assert dashboard.delete(f"/api/agents-v2/{box.id}").status_code == 200
    assert agent_store.tracked(main.DB_PATH) == {}
    conn = sqlite3.connect(agent_store.path(main.DB_PATH))
    assert conn.execute("SELECT COUNT(*) FROM samples").fetchone()[0] == 0
    conn.close()


def test_old_readings_are_dropped(dashboard, box):
    choose(dashboard, box, TEMPERATURE)
    use(dashboard, "new")
    report(box)
    agent_store.prune(main.DB_PATH, time.time() + 8 * 86400)
    assert saved(dashboard, box)[TEMPERATURE["id"]]["count"] == 0


def test_a_problem_saving_is_shown_and_the_report_still_accepted(dashboard, box, monkeypatch, tmp_path):
    choose(dashboard, box, TEMPERATURE)
    use(dashboard, "new")
    monkeypatch.setenv("WYRMWATCH_AGENT_DB", str(tmp_path / "no such folder" / "agents.db"))
    assert report(box)["ok"] is True
    assert dashboard.get("/api/agents-v2").json()["storage"]["error"]


def test_every_change_is_audited(dashboard, box):
    choose(dashboard, box, TEMPERATURE)
    use(dashboard, "new")
    dashboard.put("/api/agents-v2/storage", json={"keep_days": 3})
    dashboard.delete(f"/api/agents-v2/{box.id}/saved")
    events = {row["event"] for row in audit.entries(main.DB_PATH)}
    assert {"agent_tracking_changed", "agent_source_changed", "agent_storage_changed",
            "agent_data_deleted"} <= events


def test_the_new_routes_need_an_admin(dashboard, box):
    nobody = TestClient(main.app)
    for method, path in (("PUT", "/api/agents-v2/sources"), ("PUT", "/api/agents-v2/storage"),
                         ("PUT", f"/api/agents-v2/{box.id}/tracked"),
                         ("GET", f"/api/agents-v2/{box.id}/saved"),
                         ("DELETE", f"/api/agents-v2/{box.id}/saved")):
        assert nobody.request(method, path, json={}).status_code == 401, path


def test_the_agent_is_told_what_to_hold(dashboard, box):
    choose(dashboard, box, TEMPERATURE, SENSOR)
    assert report(box)["hold"] == {"sensors": [], "seconds": 86400}   # still the classic agent's machine
    use(dashboard, "new")
    assert report(box)["hold"] == {"sensors": [TEMPERATURE["id"], SENSOR["id"]], "seconds": 86400}
    dashboard.put("/api/agents-v2/storage", json={"limit": 1, "hold_hours": 2})
    assert report(box)["hold"] == {"sensors": [TEMPERATURE["id"]], "seconds": 7200}
    assert dashboard.put("/api/agents-v2/storage", json={"hold_hours": 73}).status_code == 400


def test_a_report_that_could_not_be_saved_says_so(dashboard, box, monkeypatch, tmp_path):
    choose(dashboard, box, TEMPERATURE)
    use(dashboard, "new")
    assert report(box)["saved"] is True
    monkeypatch.setenv("WYRMWATCH_AGENT_DB", str(tmp_path / "no such folder" / "agents.db"))
    assert report(box)["saved"] is False   # so the agent keeps it


def test_catching_up_is_saved_and_not_shown_as_a_current_reading(dashboard, box):
    choose(dashboard, box, TEMPERATURE)
    use(dashboard, "new")
    late = [[now_ms(600), 18], [now_ms(590), 19], [now_ms(), 25]]
    stale = [[now_ms(600), 1]]   # a reading that has since stopped, sent late
    report(box, **{TEMPERATURE["id"]: late, SENSOR["id"]: stale})
    assert [value for _, value in saved(dashboard, box)[TEMPERATURE["id"]]["recent"]] == [18, 19, 25]
    listed = dashboard.get(f"/api/agents-v2/{box.id}/readings").json()["sensors"]
    live = {sensor["id"]: sensor["reading"] for sensor in listed}
    assert (live[TEMPERATURE["id"]][1], live[SENSOR["id"]]) == (25, None)
