"""The new agents, as an admin sees them: switching receiving on, approving and
revoking, which agent each machine's data comes from, which readings are saved,
and the live readings.

Endpoints only: what agents themselves call is in agent_receive.py, on its own
port.
"""

import asyncio
import ipaddress

from fastapi import APIRouter, Depends, HTTPException, Request

import agent_receive
import agent_store

import main

router = APIRouter()


def _overview() -> dict:
    settings = agent_receive.read_settings(main.DB_PATH)
    listening = agent_receive.listener.port
    agents = []
    for row in agent_receive.agents(main.DB_PATH):
        held = agent_receive.live.get(row["id"], {})
        agents.append({
            "id": row["id"], "fingerprint": agent_receive.short(row["id"]), "name": row["name"],
            "platform": row["platform"], "version": row["version"], "state": row["state"],
            "requested_at": row["requested_at"], "approved_by": row["approved_by"],
            "last_seen": held.get("seen"), "sensors": len(held.get("sensors", {}))})
    receiving = {**settings, "listening": listening is not None, "error": agent_receive.listener.error,
                 "fingerprint": None}
    if settings["enabled"]:
        try:
            receiving["fingerprint"] = agent_receive.certificate()[2]
        except (OSError, ValueError) as error:  # say why, rather than fail the whole page
            receiving["error"] = str(error)
    return {"receiving": receiving, "agents": agents, "machines": _machines(agents),
            "storage": {**agent_store.storage(main.DB_PATH), "error": agent_store.error}}


def _machines(agents: list) -> list:
    """Every machine either kind of agent reports for, matched by name, and which
    of the two its data is taken from."""
    chosen, tracked = agent_store.sources(main.DB_PATH), agent_store.tracked(main.DB_PATH)
    machines = {}
    for name, device in list(main.devices.items()):
        machines[name.casefold()] = {"name": name, "classic": True, "classic_seen": device.get("last_seen"),
                                     "agent_id": None, "new_seen": None}
    # Where one name has been approved twice, the one heard from most recently.
    for agent in sorted(agents, key=lambda a: a["last_seen"] or 0):
        if agent["state"] != "approved":
            continue
        machine = machines.setdefault(agent["name"].casefold(), {
            "name": agent["name"], "classic": False, "classic_seen": None})
        machine["agent_id"], machine["new_seen"] = agent["id"], agent["last_seen"]
    for key, machine in machines.items():
        machine["source"] = agent_store.source_of(chosen, key)
        machine["tracked"] = len(tracked.get(machine["agent_id"], []))
    return [machines[key] for key in sorted(machines)]


@router.get("/api/agents-v2")
async def get_agents(current_user: str = Depends(main.require_admin)):
    return await asyncio.to_thread(_overview)


@router.put("/api/agents-v2/settings")
async def set_receiving(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    """{"enabled": true, "port": 9096, "host": "0.0.0.0"}: the fields present
    change. host is the address of the dashboard's machine to listen on."""
    settings = await asyncio.to_thread(agent_receive.read_settings, main.DB_PATH)
    if "enabled" in payload:
        if not isinstance(payload["enabled"], bool):
            raise HTTPException(status_code=400, detail="enabled must be true or false")
        settings["enabled"] = payload["enabled"]
    if "port" in payload:
        port = payload["port"]
        if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
            raise HTTPException(status_code=400, detail="port must be between 1024 and 65535")
        settings["port"] = port
    if "host" in payload:
        try:
            if not isinstance(payload["host"], str):
                raise ValueError
            settings["host"] = str(ipaddress.ip_address(payload["host"]))
        except ValueError:
            raise HTTPException(status_code=400, detail="host must be an IP address") from None
    await asyncio.to_thread(agent_receive.write_settings, main.DB_PATH, settings)
    await main.audit_event(request, "agent_receiving_changed", username=current_user, actor=current_user,
                           detail=f"{'on' if settings['enabled'] else 'off'}, {settings['host']} port {settings['port']}")
    await agent_receive.listener.apply(settings)
    return await asyncio.to_thread(_overview)


@router.put("/api/agents-v2/sources")
async def set_source(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    """{"name": "box", "source": "classic" or "new"}."""
    name, source = payload.get("name"), payload.get("source")
    if not isinstance(name, str) or source not in agent_store.SOURCES:
        raise HTTPException(status_code=400, detail="Give a machine and classic or new")
    machines = (await asyncio.to_thread(_overview))["machines"]
    machine = next((m for m in machines if m["name"].casefold() == name.casefold()), None)
    if machine is None:
        raise HTTPException(status_code=404, detail="Unknown machine")
    if source == "new" and not machine["agent_id"]:
        raise HTTPException(status_code=409, detail="No approved new agent reports for this machine")
    await asyncio.to_thread(agent_store.set_source, main.DB_PATH, machine["name"], source)
    await main.audit_event(request, "agent_source_changed", username=current_user, actor=current_user,
                           detail=f"{machine['name']}: {source} agent")
    return await asyncio.to_thread(_overview)


@router.put("/api/agents-v2/storage")
async def set_storage(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    """{"limit": 5, "keep_days": 7, "hold_hours": 24}: the fields present change."""
    chosen = await asyncio.to_thread(agent_store.storage, main.DB_PATH)
    for field, (low, high) in agent_store.STORAGE_BOUNDS.items():
        if field in payload:
            value = payload[field]
            if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
                raise HTTPException(status_code=400, detail=f"{field} must be between {low} and {high}")
            chosen[field] = value
    await asyncio.to_thread(agent_store.set_storage, main.DB_PATH, chosen)
    await main.audit_event(request, "agent_storage_changed", username=current_user, actor=current_user,
                           detail=f"{chosen['limit']} readings a machine, kept {chosen['keep_days']} days, "
                                  f"held {chosen['hold_hours']} hours")
    return await asyncio.to_thread(_overview)


async def _known(agent_id: str) -> dict:
    row = await asyncio.to_thread(agent_receive.agent, main.DB_PATH, agent_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Unknown agent")
    return row


@router.put("/api/agents-v2/{agent_id}/tracked")
async def set_tracked(agent_id: str, payload: dict, request: Request,
                      current_user: str = Depends(main.require_admin)):
    """{"sensors": [ids]}: the readings to save for this machine, replacing the list."""
    row = await _known(agent_id)
    wanted = payload.get("sensors")
    if not isinstance(wanted, list) or not all(isinstance(entry, str) for entry in wanted):
        raise HTTPException(status_code=400, detail="sensors must be a list of reading ids")
    wanted = list(dict.fromkeys(wanted))
    limit = (await asyncio.to_thread(agent_store.storage, main.DB_PATH))["limit"]
    if len(wanted) > limit:
        raise HTTPException(status_code=400, detail=f"Choose no more than {limit} readings")
    before = {entry["id"]: entry for entry in
              (await asyncio.to_thread(agent_store.tracked, main.DB_PATH)).get(agent_id, [])}
    listed = agent_receive.live.get(agent_id, {}).get("sensors", {})
    chosen = []
    for sensor_id in wanted:
        sensor = listed.get(sensor_id) or before.get(sensor_id)
        if sensor is None:
            raise HTTPException(status_code=400, detail="This agent has not listed one of those readings")
        chosen.append({key: sensor.get(key, "") for key in ("id", "label", "unit", "device", "value_type")})
    await asyncio.to_thread(agent_store.set_tracked, main.DB_PATH, agent_id, chosen)
    await main.audit_event(request, "agent_tracking_changed", username=current_user, actor=current_user,
                           detail=f"{row['name']}: {len(chosen)} readings")
    return await asyncio.to_thread(_overview)


@router.get("/api/agents-v2/{agent_id}/saved")
async def get_saved(agent_id: str, current_user: str = Depends(main.require_admin)):
    await _known(agent_id)
    return {"readings": await asyncio.to_thread(agent_store.saved, main.DB_PATH, agent_id)}


@router.delete("/api/agents-v2/{agent_id}/saved")
async def delete_saved(agent_id: str, request: Request, current_user: str = Depends(main.require_admin)):
    row = await _known(agent_id)
    gone = await asyncio.to_thread(agent_store.delete_saved, main.DB_PATH, agent_id)
    await main.audit_event(request, "agent_data_deleted", username=current_user, actor=current_user,
                           detail=f"{row['name']}: {gone} saved readings")
    return {"deleted": gone}


async def _change(action, event: str, agent_id: str, request: Request, current_user: str) -> dict:
    row = await asyncio.to_thread(agent_receive.agent, main.DB_PATH, agent_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Unknown agent")
    await asyncio.to_thread(action, main.DB_PATH, agent_id)
    await main.audit_event(request, event, username=current_user, actor=current_user,
                           detail=f"{row['name']} ({agent_receive.short(agent_id)})")
    return await asyncio.to_thread(_overview)


@router.post("/api/agents-v2/{agent_id}/approve")
async def approve(agent_id: str, request: Request, current_user: str = Depends(main.require_admin)):
    def action(db_path, which):
        agent_receive.approve(db_path, which, current_user)
    return await _change(action, "agent_approved", agent_id, request, current_user)


@router.post("/api/agents-v2/{agent_id}/revoke")
async def revoke(agent_id: str, request: Request, current_user: str = Depends(main.require_admin)):
    return await _change(agent_receive.revoke, "agent_revoked", agent_id, request, current_user)


@router.delete("/api/agents-v2/{agent_id}")
async def forget(agent_id: str, request: Request, current_user: str = Depends(main.require_admin)):
    def action(db_path, which):
        agent_receive.forget(db_path, which)
        agent_store.forget(db_path, which)
    return await _change(action, "agent_forgotten", agent_id, request, current_user)


def _heard(agent_id: str) -> dict:
    """What is in memory from an agent. Asking for it says someone is looking."""
    agent_receive.watch(agent_id)
    held = agent_receive.live.get(agent_id)
    if held is None:
        raise HTTPException(status_code=404, detail="Nothing received from this agent since the dashboard started")
    return held


@router.get("/api/agents-v2/{agent_id}/readings")
async def readings(agent_id: str, current_user: str = Depends(main.require_admin)):
    """Every sensor the agent listed, with its latest reading, and its modules."""
    held = _heard(agent_id)
    chosen = (await asyncio.to_thread(agent_store.module_choices, main.DB_PATH)).get(agent_id, {})
    return {"seen": held["seen"], "listed": held["listed"],
            "modules": [{**module, "every": chosen.get(module["name"], agent_store.USUAL_EVERY)}
                        for module in held["modules"]],
            "sensors": [{**sensor, "reading": held["values"].get(sensor_id)}
                        for sensor_id, sensor in held["sensors"].items()]}


@router.get("/api/agents-v2/{agent_id}/values")
async def values(agent_id: str, current_user: str = Depends(main.require_admin)):
    """The latest readings alone, to refresh a list already drawn. "listed"
    changes when the list itself has."""
    held = _heard(agent_id)
    return {"seen": held["seen"], "listed": held["listed"], "values": held["values"]}


@router.put("/api/agents-v2/{agent_id}/modules")
async def set_modules(agent_id: str, payload: dict, request: Request,
                      current_user: str = Depends(main.require_admin)):
    """{"modules": {name: seconds}}: 0 switches one off. A module not named runs as usual."""
    row = await _known(agent_id)
    choices = payload.get("modules")
    if not (isinstance(choices, dict) and len(choices) <= agent_receive.MAX_MODULES
            and all(agent_receive.MODULE.fullmatch(name) and type(every) is int
                    and every in agent_store.MODULE_EVERY for name, every in choices.items())):
        raise HTTPException(status_code=400, detail="Not a choice of modules")
    await asyncio.to_thread(agent_store.set_module_choices, main.DB_PATH, agent_id, choices)
    changed = [f"{name} {f'every {every} s' if every else 'off'}"
               for name, every in choices.items() if every != agent_store.USUAL_EVERY]
    await main.audit_event(request, "agent_modules_changed", username=current_user, actor=current_user,
                           detail=f"{row['name']}: {', '.join(changed) or 'all as usual'}")
    return {"ok": True}
