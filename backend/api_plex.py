"""Plex on the Media page and under Settings (plex.py).

Endpoints only: shared state and helpers live in main.py and are read from it
at call time.
"""

import asyncio
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

import plex
from apiclient import clean_secret, clean_url

import main

router = APIRouter()


def plex_allowed(username: str, settings: dict) -> bool:
    """Whether this account sees what is playing and what was added."""
    if not plex.ready(settings) or settings["show"] == "off":
        return False
    return settings["show"] == "everyone" or main.user_role(username) == "admin"


@router.get("/api/plex")
async def get_plex(current_user: str = Depends(main.get_current_user)):
    """The library's counts to any account; what is playing and what was
    added only to accounts the setting allows."""
    settings = await asyncio.to_thread(plex.read_settings, main.DB_PATH)
    status = main.plex_status
    library = status.library.data or {}
    shown = plex_allowed(current_user, settings)
    playing = recent = None
    if shown:
        playing = status.sessions.data or []
        recent = library.get("recent") or []
        status.hand_out([p["item"]["poster"] for p in playing] + [r["poster"] for r in recent])
    admin = main.user_role(current_user) == "admin"
    return {"status": status.public(), "version": library.get("version"), "server": library.get("server"),
            "counts": library.get("counts"), "shown": shown, "playing": playing, "recent": recent,
            "playing_at": status.sessions.checked if shown else None, "now": time.time(),
            # Plex's web app is at /web; an address on this machine means nothing to a browser elsewhere.
            "url": f"{settings['url']}/web" if admin and plex.ready(settings)
                   and "//127." not in settings["url"] and "//localhost" not in settings["url"] else ""}


@router.get("/api/plex/posters/{item_id}")
async def plex_poster(item_id: str, current_user: str = Depends(main.get_current_user)):
    """The poster of an item /api/plex has just listed; nothing else."""
    settings = await asyncio.to_thread(plex.read_settings, main.DB_PATH)
    status = main.plex_status
    if not plex_allowed(current_user, settings) or not plex.ITEM_ID.match(item_id) \
            or not status.may_serve(item_id):
        raise HTTPException(status_code=404, detail="No such poster")
    image = status.cached_image(item_id)
    if image is None:
        try:
            image = await asyncio.to_thread(plex.fetch_poster, settings["url"], settings["key"], item_id)
        except plex.ApiError as e:
            raise HTTPException(status_code=404 if e.status == 404 else 502, detail=f"Plex: {e}")
        status.keep_image(item_id, image)
    return Response(content=image[0], media_type=image[1], headers={"Cache-Control": "private, max-age=86400"})


def _plex_fields(payload: dict) -> dict:
    out = {}
    try:
        if "url" in payload:
            out["url"] = clean_url(payload["url"], "Plex")
        if payload.get("key") is not None:
            out["key"] = clean_secret(payload["key"], "Plex token")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)[:1].upper() + str(e)[1:])
    if "enabled" in payload:
        if not isinstance(payload["enabled"], bool):
            raise HTTPException(status_code=400, detail="enabled must be true or false")
        out["enabled"] = payload["enabled"]
    if "show" in payload:
        if payload["show"] not in plex.VISIBILITY:
            raise HTTPException(status_code=400, detail="show must be admins, everyone or off")
        out["show"] = payload["show"]
    if "hidden_libraries" in payload:
        hidden = payload["hidden_libraries"]
        if not isinstance(hidden, list) or len(hidden) > 100 or not all(
                isinstance(h, str) and plex.ITEM_ID.match(h) for h in hidden):
            raise HTTPException(status_code=400, detail="hidden_libraries must be a list of library ids")
        out["hidden_libraries"] = list(dict.fromkeys(hidden))
    return out


@router.get("/api/settings/plex")
async def get_plex_settings(current_user: str = Depends(main.require_admin)):
    settings = plex.public_settings(await asyncio.to_thread(plex.read_settings, main.DB_PATH))
    # The libraries as last read, for the "leave out of Recently added" list.
    settings["libraries"] = (main.plex_status.library.data or {}).get("libraries", [])
    return settings


@router.put("/api/settings/plex")
async def set_plex_settings(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    """{"enabled", "url", "key", "show", "hidden_libraries"}: the fields present
    change. A token left out or null keeps the stored one."""
    change = _plex_fields(payload)
    async with main._plex_settings_lock:
        def apply():
            settings = plex.read_settings(main.DB_PATH)
            changed = [k for k, v in change.items() if settings.get(k) != v]
            settings.update(change)
            plex.write_settings(main.DB_PATH, settings)
            return settings, changed
        settings, changed = await asyncio.to_thread(apply)
    if changed:
        names = {"key": "token", "show": "who sees it", "hidden_libraries": "libraries left out"}
        await main.audit_event(request, "plex_changed", username=current_user, actor=current_user,
                               detail=", ".join(names.get(k, k) for k in changed))
        if any(k in changed for k in ("enabled", "url", "key", "hidden_libraries")):
            await main.poll_plex(library=True)
    return await get_plex_settings(current_user)


@router.post("/api/plex/test")
async def test_plex(payload: dict, current_user: str = Depends(main.require_admin)):
    """Try Plex with the typed address and token, or the saved ones for any
    left blank: {"ok", "version", "server", "playing", "libraries"}."""
    typed = _plex_fields({k: payload[k] for k in ("url", "key") if payload.get(k)})
    settings = {**await asyncio.to_thread(plex.read_settings, main.DB_PATH), **typed}
    if not settings["url"] or not settings["key"]:
        raise HTTPException(status_code=400, detail="Enter Plex's address and a token first")
    try:
        library = await asyncio.to_thread(plex.fetch_library, settings["url"], settings["key"],
                                          settings["hidden_libraries"])
        playing = await asyncio.to_thread(plex.fetch_sessions, settings["url"], settings["key"])
    except plex.ApiError as e:
        raise HTTPException(status_code=502, detail=f"Plex: {e}")
    return {"ok": True, "version": library["version"], "server": library["server"], "playing": len(playing),
            "libraries": library["libraries"]}
