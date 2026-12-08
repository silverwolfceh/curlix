"""User account auth router: register, login, logout, me.

Account sessions live in a 30-day `opm_session` cookie. Env-var encryption salt
is returned at login/register so the client can derive the AES-GCM key from the
password (server never sees plaintext env values).
"""
import base64
import logging
import os

from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import JSONResponse

from .auth import (
    hash_password, verify_password,
    issue_user_session, invalidate_user_session, validate_user_session,
    get_user_id,
)
from .db import create_account, get_account_by_username, get_user_env_salt
from .models import UserRegisterRequest, UserLoginRequest, UserChangePasswordRequest

logger = logging.getLogger(__name__)

router = APIRouter()

_SESSION_MAX_AGE = 30 * 24 * 3600


def _set_session_cookie(resp, token):
    resp.set_cookie(
        "opm_session", token, path="/", httponly=True,
        samesite="lax", max_age=_SESSION_MAX_AGE,
    )


@router.post("/api/user/register")
async def register(body: UserRegisterRequest):
    username = body.username.strip()
    if len(username) < 3:
        raise HTTPException(400, "Username must be at least 3 characters")
    if not username.replace("_", "").replace("-", "").isalnum():
        raise HTTPException(400, "Username can only contain letters, numbers, underscores, hyphens")
    
    auth_token = body.auth_key or body.password
    if not auth_token or len(auth_token) < 6:
        raise HTTPException(400, "Password or auth token must be provided and valid")
    if get_account_by_username(username):
        raise HTTPException(409, "Username already taken")

    env_salt = body.env_salt or base64.b64encode(os.urandom(16)).decode()
    pw_hash = hash_password(auth_token)
    user_id = create_account(username, pw_hash, env_salt)
    token = issue_user_session(user_id, username)
    resp = JSONResponse({"ok": True, "user_id": user_id, "username": username, "env_salt": env_salt})
    _set_session_cookie(resp, token)
    return resp


@router.post("/api/user/login")
async def login(body: UserLoginRequest):
    username = body.username.strip()
    acct = get_account_by_username(username)
    auth_token = body.auth_key or body.password
    if not acct or not acct.get("password_hash") or not auth_token or not verify_password(acct["password_hash"], auth_token):
        raise HTTPException(401, "Invalid credentials")
    token = issue_user_session(acct["id"], acct["username"])
    resp = JSONResponse({
        "ok": True,
        "user_id": acct["id"],
        "username": acct["username"],
        "env_salt": acct.get("env_salt") or "",
    })
    _set_session_cookie(resp, token)
    return resp


@router.post("/api/user/logout")
async def logout(request: Request):
    token = request.cookies.get("opm_session")
    if token:
        invalidate_user_session(token)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("opm_session", path="/")
    return resp


@router.get("/api/user/me")
async def me(request: Request):
    token = request.cookies.get("opm_session")
    session = validate_user_session(token) if token else None
    if not session:
        raise HTTPException(401, "Not logged in")
    salt = get_user_env_salt(session["user_id"])
    return {"user_id": session["user_id"], "username": session["username"], "env_salt": salt or ""}


@router.post("/api/user/change-password")
async def change_password_api(request: Request, body: UserChangePasswordRequest):
    """Zero-knowledge password change: atomic credential and vault re-encryption update."""
    await get_user_id(request)
    user_id = request.state.user_id

    from .db import get_db
    conn = get_db()
    row = conn.execute("SELECT id, username, password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row or not row["password_hash"]:
        conn.close()
        raise HTTPException(404, "User account not found")

    stored_hash = row["password_hash"]
    if not verify_password(stored_hash, body.old_auth_key):
        conn.close()
        raise HTTPException(401, "Incorrect current password")

    new_hash = hash_password(body.new_auth_key)
    try:
        conn.execute("UPDATE users SET password_hash = ?, env_salt = ? WHERE id = ?", (new_hash, body.new_env_salt, user_id))
        conn.execute("DELETE FROM env_vars WHERE user_id = ?", (user_id,))
        for v in body.vars:
            key = v.get("key", v.get("k"))
            val = v.get("value", v.get("v"))
            iv = v.get("iv")
            if key:
                conn.execute("INSERT INTO env_vars (user_id, key, value, iv) VALUES (?, ?, ?, ?)", (user_id, key, val, iv))
        conn.commit()
    finally:
        conn.close()

    return {"ok": True, "env_salt": body.new_env_salt}
