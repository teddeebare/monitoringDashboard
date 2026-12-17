"""Unlocking for changes and how long a sign-in lasts (see lock.py).

What is locked is decided in main.get_current_user, the one place every signed-in
request passes, so these routes need no checks of their own for that.
"""

import asyncio
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Request

import auth
import lock
import main

router = APIRouter()


def _session(authorization: str) -> str:
    return auth.session_key(main.bearer_token(authorization))


def _state(username: str, key: str) -> dict:
    enrolled = lock.enrolled(main.DB_PATH, username)
    left = lock.seconds_left(main.DB_PATH, key, time.time()) if enrolled else 0
    return {"enrolled": enrolled, "unlocked": left > 0, "seconds_left": left, **lock.settings(main.DB_PATH)}


async def _check_code(request: Request, username: str, code, verify) -> None:
    """Run `verify(code)` under the unlock limiter; raises unless it succeeds."""
    ip = main.client_ip(request)
    wait = main.unlock_limiter.begin(ip, username, time.time())
    if wait:
        await main.audit_lockout(request, username, wait, "phone code")
        raise main.too_many_attempts(wait)
    cleaned = lock.clean_code(code)
    if not cleaned or not await asyncio.to_thread(verify, cleaned):
        await main.audit_event(request, "unlock_failed", username=username)
        # 403, not 401: the session is fine, and 401 would bounce the page to sign-in.
        raise HTTPException(status_code=403, detail="That code is wrong or already used. Try the next one.")
    main.unlock_limiter.succeeded(ip, username)


@router.get("/api/lock")
async def get_lock(authorization: str = Header(None), current_user: str = Depends(main.get_current_user)):
    """Reading this does not count as using the page."""
    return await asyncio.to_thread(_state, current_user, _session(authorization))


@router.post("/api/lock/unlock")
async def unlock(payload: dict, request: Request, authorization: str = Header(None),
                 current_user: str = Depends(main.get_current_user)):
    """{"code": "123456"}"""
    key = _session(authorization)
    await _check_code(request, current_user, payload.get("code"),
                      lambda code: lock.unlock(main.DB_PATH, current_user, key, code, time.time()))
    await main.audit_event(request, "unlocked", username=current_user)
    return await asyncio.to_thread(_state, current_user, key)


@router.post("/api/lock/touch")
async def touch(authorization: str = Header(None), current_user: str = Depends(main.get_current_user)):
    """The page is being used: start the idle time again, if still unlocked."""
    key = _session(authorization)
    await asyncio.to_thread(lock.extend, main.DB_PATH, key, time.time())
    return await asyncio.to_thread(_state, current_user, key)


@router.post("/api/lock/now")
async def lock_now(authorization: str = Header(None), current_user: str = Depends(main.get_current_user)):
    key = _session(authorization)
    await asyncio.to_thread(lock.lock_now, main.DB_PATH, key)
    return await asyncio.to_thread(_state, current_user, key)


@router.post("/api/lock/setup")
async def setup(payload: dict, request: Request, current_user: str = Depends(main.require_admin)):
    """{"current_password": "..."}: a new key for the authenticator app. Replacing
    a phone needs the session unlocked, like any other change."""
    await main.confirm_password(request, current_user, payload.get("current_password"), "set up a phone code")
    secret = await asyncio.to_thread(lock.start_setup, main.DB_PATH, current_user)
    uri = lock.otpauth_uri(secret, current_user)
    return {"secret": secret, "uri": uri, "qr": lock.qr_image(uri), "account": current_user}


@router.post("/api/lock/confirm")
async def confirm(payload: dict, request: Request, authorization: str = Header(None),
                  current_user: str = Depends(main.require_admin)):
    """{"code": "123456"} from the key just set up, which puts it in force."""
    key = _session(authorization)
    await _check_code(request, current_user, payload.get("code"),
                      lambda code: lock.confirm_setup(main.DB_PATH, current_user, key, code, time.time()))
    await main.audit_event(request, "lock_enabled", username=current_user, actor=current_user)
    return await asyncio.to_thread(_state, current_user, key)


@router.delete("/api/lock")
async def disable(payload: dict, request: Request, authorization: str = Header(None),
                  current_user: str = Depends(main.require_admin)):
    """{"current_password": "..."}"""
    await main.confirm_password(request, current_user, payload.get("current_password"), "turn off the phone code")
    await asyncio.to_thread(lock.remove, main.DB_PATH, current_user)
    await main.audit_event(request, "lock_disabled", username=current_user, actor=current_user)
    return await asyncio.to_thread(_state, current_user, _session(authorization))


@router.put("/api/settings/lock")
async def save_settings(payload: dict, request: Request, authorization: str = Header(None),
                        current_user: str = Depends(main.require_admin)):
    """{"idle_minutes": 5, "signin_days": 14}: the fields present change."""
    change = {name: payload[name] for name in lock.RANGES if name in payload}
    if not change:
        raise HTTPException(status_code=400, detail="Nothing to change")
    problem = lock.settings_problem(change)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    await asyncio.to_thread(lock.save_settings, main.DB_PATH, change, time.time())
    await main.audit_event(request, "lock_settings_changed", username=current_user, actor=current_user,
                           detail=", ".join(f"{name} {value}" for name, value in change.items()))
    return await asyncio.to_thread(_state, current_user, _session(authorization))
