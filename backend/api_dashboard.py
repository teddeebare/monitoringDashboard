"""The Overview page's saved layout, and the site's front page."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

import dashboard
import main

router = APIRouter()


@router.get("/", include_in_schema=False)
async def front_page():
    """The Overview opens first. Relative, so a proxy serving under a path still works."""
    return RedirectResponse("index.html")


@router.get("/dashboard.html", include_in_schema=False)
async def old_dashboard_page():
    """The Dashboard page became the Overview; bookmarks and installed copies still arrive here."""
    return RedirectResponse("index.html")


@router.get("/api/dashboard")
async def get_dashboard(current_user: str = Depends(main.get_current_user)):
    try:
        return await asyncio.to_thread(dashboard.read, main.DB_PATH)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=f"The dashboard cannot be opened: {e}") from None


@router.put("/api/dashboard")
async def put_dashboard(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    """Replace the layout. The revision it was read at goes with it."""
    revision = payload.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool):
        raise HTTPException(status_code=400, detail="Send the revision the layout was read at")
    try:
        groups = dashboard.clean(payload.get("groups"))
        saved = await asyncio.to_thread(dashboard.write, main.DB_PATH, revision, groups)
    except dashboard.Conflict:
        raise HTTPException(status_code=409, detail="The dashboard was changed somewhere else. "
                                                    "Cancel, then make your change again.") from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    tiles = sum(len(g["tiles"]) for g in saved["groups"])
    await main.audit_event(request, "dashboard_changed", username=current_user, actor=current_user,
                           detail=f"{len(saved['groups'])} groups, {tiles} tiles")
    return saved
