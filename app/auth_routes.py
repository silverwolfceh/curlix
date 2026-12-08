"""Auth router: login, logout, admin check."""
import logging
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import JSONResponse

from .db import get_settings
from .auth import verify_password, issue_token, invalidate_token
from .models import LoginRequest

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/api/login")
async def login(body: LoginRequest):
    """Login as admin. Returns session token (set as cookie)."""
    username = body.username.strip().lower()
    password = body.password

    # 1. System root admin in settings
    settings = get_settings()
    admin = settings.get("admin", {})
    if admin.get("username", "").strip().lower() == username and verify_password(admin.get("password_hash", ""), password):
        token = issue_token(username)
        resp = JSONResponse({"ok": True, "username": username, "token": token})
        resp.set_cookie("opm_admin_token", token, path="/", httponly=True, samesite="lax")
        return resp

    # 2. Promoted user account in SQLite with role == 'admin'
    from .db import get_account_by_username
    from .auth import issue_user_session
    acct = get_account_by_username(username)
    if acct and acct.get("role") == "admin" and acct.get("password_hash"):
        stored_hash = acct["password_hash"]
        matched = False
        if verify_password(stored_hash, password):
            matched = True
        else:
            # Check derived zero-knowledge auth_key
            import hashlib, base64
            salt = f"curlix:auth:{username}".encode("utf-8")
            bits = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100000, 32)
            ak = base64.b64encode(bits).decode("ascii")
            if verify_password(stored_hash, ak):
                matched = True

        if matched:
            token = issue_token(acct["username"])
            user_session_token = issue_user_session(acct["id"], acct["username"])
            resp = JSONResponse({"ok": True, "username": acct["username"], "token": token})
            resp.set_cookie("opm_admin_token", token, path="/", httponly=True, samesite="lax")
            resp.set_cookie("opm_session", user_session_token, path="/", httponly=True, samesite="lax", max_age=30 * 24 * 3600)
            return resp

    raise HTTPException(401, "Invalid credentials")


@router.post("/api/logout")
async def logout(request: Request):
    """Logout admin."""
    token = request.cookies.get("opm_admin_token")
    if token:
        invalidate_token(token)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("opm_admin_token", path="/")
    return resp


@router.get("/api/admin/check")
async def admin_check(request: Request):
    """Check if current session is admin."""
    from .auth import get_admin_from_request
    admin = get_admin_from_request(request)
    if admin:
        return {"admin": True, "username": admin["username"]}
    return {"admin": False}
