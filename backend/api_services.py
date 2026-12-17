"""The monitored services and the electricity price, edited on the Settings page."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request

import main
import serviceconfig
import tariff

router = APIRouter()
_lock = asyncio.Lock()


def _answer(entries: list) -> dict:
    live = {s.get("name"): s for s in main.services_list}
    return {"services": [{**e, "online": bool(live.get(e["name"], {}).get("online"))} for e in entries]}


@router.get("/api/services/config")
async def get_config(current_user: str = Depends(main.require_admin)):
    try:
        entries = await asyncio.to_thread(serviceconfig.read, main.SERVICES_DIR)
    except serviceconfig.ConfigError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    return _answer(entries)


@router.put("/api/services/config")
async def put_config(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    """Replace the whole list. It takes effect at once, without a restart."""
    try:
        entries = serviceconfig.clean(payload.get("services"))
    except serviceconfig.ConfigError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    async with _lock:
        before = {s.get("name") for s in main.services_list}
        try:
            await asyncio.to_thread(serviceconfig.write, main.SERVICES_DIR, entries)
        except OSError as e:
            raise HTTPException(status_code=500, detail=f"Could not save the list: {e.strerror or e}") from None
        await main.apply_services(entries)
    after = {e["name"] for e in entries}
    changes = [f"{len(entries)} services"]
    changes += [f"added {name}" for name in sorted(after - before)]
    changes += [f"removed {name}" for name in sorted(before - after)]
    await main.audit_event(request, "services_changed", username=current_user, actor=current_user,
                           detail="; ".join(changes)[:300])
    return _answer(entries)


@router.get("/api/settings/tariff")
async def get_tariff(current_user: str = Depends(main.get_current_user)):
    """Everyone signed in: the Devices page works the cost out from it."""
    return await asyncio.to_thread(tariff.read, main.DB_PATH)


@router.put("/api/settings/tariff")
async def put_tariff(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    try:
        entry = tariff.clean(payload)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    await asyncio.to_thread(tariff.write, main.DB_PATH, entry)
    await main.audit_event(request, "tariff_changed", username=current_user, actor=current_user,
                           detail=f"{entry['off_peak']}/{entry['peak']} per kWh")
    return entry
