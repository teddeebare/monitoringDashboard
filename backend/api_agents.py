"""The new agents, as an admin sees them: switching receiving on, approving and
revoking, and the live readings.

Endpoints only: what agents themselves call is in agent_receive.py, on its own
port.
"""

import asyncio
import ipaddress

from fastapi import APIRouter, Depends, HTTPException, Request

import agent_receive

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
    return {"receiving": receiving, "agents": agents}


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
    return await _change(agent_receive.forget, "agent_forgotten", agent_id, request, current_user)


@router.get("/api/agents-v2/{agent_id}/readings")
async def readings(agent_id: str, current_user: str = Depends(main.require_admin)):
    """Every sensor the agent listed, with its latest reading. Held in memory:
    none of it is saved."""
    held = agent_receive.live.get(agent_id)
    if held is None:
        raise HTTPException(status_code=404, detail="Nothing received from this agent since the dashboard started")
    return {"seen": held["seen"], "sensors": [
        {**sensor, "reading": held["values"].get(sensor_id)} for sensor_id, sensor in held["sensors"].items()]}
