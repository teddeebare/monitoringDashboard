"""The Files page's endpoints (files.py does the work). Admins only: these read
and change files on the dashboard's machine."""

import asyncio
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse

import auth
import files
import main

router = APIRouter()
tickets = files.DownloadTickets()
jobs = files.Jobs()
PICK_MAX = 500   # items picked at once


def _text(payload: dict, field: str, default=None) -> str:
    value = payload.get(field, default)
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{field} is missing")
    return value


async def _run(work, *args):
    """Do file work off the event loop, turning a refusal into its status."""
    try:
        return await asyncio.to_thread(work, *args)
    except files.FileError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None


async def _root(name: str):
    config = await asyncio.to_thread(files.load_config)
    try:
        return config, files.find_root(config, name)
    except files.FileError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None


@router.get("/api/files/roots")
async def roots(current_user: str = Depends(main.require_admin)):
    config = await asyncio.to_thread(files.load_config)
    return {"roots": [{"name": r["name"], "write": r["write"]} for r in config["roots"]],
            "max_upload": config["max_upload"], "error": config["error"]}


@router.get("/api/files/list")
async def list_folder(root: str = Query(...), path: str = Query(""),
                      current_user: str = Depends(main.require_admin)):
    _, found = await _root(root)
    return await _run(files.listing, found, path)


@router.post("/api/files/folder")
async def new_folder(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    name, path = _text(payload, "name"), _text(payload, "path", "")
    _, root = await _root(_text(payload, "root"))
    await _run(files.make_folder, root, path, name)
    await main.audit_event(request, "file_changed", username=current_user, actor=current_user,
                           detail=f"new folder {root['name']}/{path}/{name}".replace("//", "/"))
    return {"ok": True}


@router.post("/api/files/rename")
async def rename(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    path, name = _text(payload, "path"), _text(payload, "name")
    _, root = await _root(_text(payload, "root"))
    await _run(files.rename, root, path, name)
    await main.audit_event(request, "file_changed", username=current_user, actor=current_user,
                           detail=f"renamed {root['name']}/{path} to {name}")
    return {"ok": True}


def _paths(payload: dict) -> list:
    paths = payload.get("paths")
    if not (isinstance(paths, list) and 0 < len(paths) <= PICK_MAX and all(isinstance(p, str) for p in paths)):
        raise HTTPException(status_code=400, detail=f"Pick between 1 and {PICK_MAX} items")
    return paths


def _start(label: str, work) -> dict:
    try:
        return jobs.start(label, work)
    except files.FileError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None


@router.post("/api/files/paste")
async def paste(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    """Copy or move the picked items into another folder, as a background job."""
    paths, into, cut = _paths(payload), _text(payload, "into", ""), payload.get("cut") is True
    _, root = await _root(_text(payload, "root"))
    _, to_root = await _root(_text(payload, "to_root"))
    work = await _run(files.paste_plan, root, paths, to_root, into, cut)
    what = paths[0].rsplit("/", 1)[-1] if len(paths) == 1 else f"{len(paths)} items"
    job = _start(f"{'Moving' if cut else 'Copying'} {what}", work)
    await main.audit_event(request, "file_changed", username=current_user, actor=current_user,
                           detail=f"{'move' if cut else 'copy'} {what}: {root['name']}/{paths[0]} "
                                  f"into {to_root['name']}/{into}")
    return {"job": job}


@router.post("/api/files/delete")
async def delete(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    """Into the trash at once. For good (inside a bin) runs as a job, since a
    large folder on a network share takes a while."""
    paths = _paths(payload)
    _, root = await _root(_text(payload, "root"))
    if not root["write"]:
        raise HTTPException(status_code=403, detail=f"{root['name']} is read-only")
    later = [p for p in paths
             if await _run(files.is_for_good, root, p) or p.rstrip("/").rsplit("/", 1)[-1] in files.BINS]
    for path in paths:
        if path not in later:
            await _run(files.delete, root, path)
            await main.audit_event(request, "file_deleted", username=current_user, actor=current_user,
                                   detail=f"{root['name']}/{path} moved to the trash")
    job = None
    if later:
        def work(progress):
            for number, path in enumerate(later, 1):
                files.delete(root, path)
                progress(number, len(later))

        what = later[0].rsplit("/", 1)[-1] if len(later) == 1 else f"{len(later)} items"
        job = _start(f"Deleting {what} for good", work)
        for path in later:
            await main.audit_event(request, "file_deleted", username=current_user, actor=current_user,
                                   detail=f"{root['name']}/{path} deleted for good")
    return {"ok": True, "job": job}


@router.post("/api/files/empty")
async def empty_bin(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    path = _text(payload, "path")
    _, root = await _root(_text(payload, "root"))
    await _run(files.bin_folder, root, path)
    job = _start(f"Emptying {path or root['name']}", lambda progress: files.empty(root, path, progress))
    await main.audit_event(request, "file_deleted", username=current_user, actor=current_user,
                           detail=f"emptied {root['name']}/{path}")
    return {"job": job}


@router.get("/api/files/jobs/{job_id}")
async def job_status(job_id: str, current_user: str = Depends(main.require_admin)):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="The server no longer knows that job (was it restarted?)")
    return job


@router.put("/api/files/upload")
async def upload(request: Request, root: str = Query(...), path: str = Query(""), name: str = Query(...),
                 current_user: str = Depends(main.require_admin)):
    """The file is the raw request body, written as it arrives. This path alone
    is let past the body cap (main.HardeningMiddleware); the sign-in is checked
    before any of the body is read."""
    config, found = await _root(root)
    receiving = await _run(files.Upload, found, path, name, config["max_upload"])
    try:
        async for chunk in request.stream():
            if chunk:
                await _run(receiving.write, chunk)
        await _run(receiving.finish)
    finally:
        receiving.discard()
    await main.audit_event(request, "file_uploaded", username=current_user, actor=current_user,
                           detail=f"{found['name']}/{path}/{name}".replace("//", "/"))
    return {"ok": True}


@router.post("/api/files/ticket")
async def download_ticket(payload: dict, authorization: str = Header(None),
                          current_user: str = Depends(main.require_admin)):
    path = _text(payload, "path")
    _, root = await _root(_text(payload, "root"))
    await _run(files.file_for_download, root, path)
    session = auth.session_key(main.bearer_token(authorization))
    return {"ticket": tickets.issue(session, root["name"], path, time.time())}


@router.get("/api/files/download")
async def download(request: Request, ticket: str = Query(None)):
    found = tickets.redeem(ticket, time.time())
    user = await asyncio.to_thread(main.verify_session_key, found[0]) if found else None
    if not user or await asyncio.to_thread(main.user_role, user) != "admin":
        raise HTTPException(status_code=401, detail="This download link has expired")
    _, root = await _root(found[1])
    real = await _run(files.file_for_download, root, found[2])
    await main.audit_event(request, "file_downloaded", username=user, actor=user,
                           detail=f"{root['name']}/{found[2]}")
    # Always saved, never shown: an uploaded page must not run on this origin.
    return FileResponse(real, filename=found[2].rstrip("/").rsplit("/", 1)[-1],
                        media_type="application/octet-stream")
