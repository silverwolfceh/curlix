"""Settings router: GET/POST /api/settings.

Admin sees the full settings object (minus tokens). Non-admin gets a safe
subset — AI config + boolean key-present flag + proxy config, never the key
value itself — so the homepage can render the AI hint without exposing the
admin-configured key.
"""
import logging
from fastapi import APIRouter, Request, HTTPException

from .db import get_settings, save_settings
from .auth import get_admin_from_request, hash_password, get_active_tokens

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/api/settings")
async def get_settings_api(request: Request):
    settings = get_settings()
    admin = get_admin_from_request(request)
    if admin:
        settings.pop("admin_tokens", None)
        return settings

    ai_key = settings.get("ai_key") or settings.get("ai-key") or ""
    return {
        "ai_base": settings.get("ai_base") or settings.get("ai-base") or "",
        "ai_key_set": bool(ai_key),
        "ai_model": settings.get("ai_model") or settings.get("ai-model") or "gpt-4o-mini",
        "ai_call": settings.get("ai_call") or settings.get("ai-call") or "responses",
        "ai_response_style": settings.get("ai_response_style") or settings.get("ai-response-style") or "strict_json",
        "proxy_url": settings.get("proxy_url") or "",
        "proxy_user": settings.get("proxy_user") or "",
        "proxy_pass": settings.get("proxy_pass") or "",
        "api_version": settings.get("ai_version") or settings.get("ai-version") or "",
    }


@router.post("/api/settings")
async def save_settings_api(request: Request, data: dict):
    admin = get_admin_from_request(request)
    if not admin:
        raise HTTPException(403, "Admin access required")

    # Special: saving admin credentials
    if "admin_username" in data or "admin_password" in data:
        current = get_settings().get("admin", {}) or {}
        new_username = data.get("admin_username") or current.get("username") or "admin"
        new_password = data.get("admin_password") or ""
        pw_hash = hash_password(new_password) if new_password else current.get("password_hash", "")
        settings = get_settings()
        settings["admin"] = {"username": new_username, "password_hash": pw_hash}
        settings["admin_tokens"] = get_active_tokens()
        settings.pop("admin_username", None)
        settings.pop("admin_password", None)
        save_settings(settings)
        return {"ok": True}

    # Normal settings
    settings = get_settings()
    for k, v in data.items():
        if k in ("admin_username", "admin_password"):
            continue
        if isinstance(v, (dict, list)):
            import json as _json
            settings[k] = _json.dumps(v)
        else:
            settings[k] = v
    save_settings(settings)
    return {"ok": True}


# ── Cloudflare D1 Management Routes ──────────────────────────────────────────

@router.get("/api/admin/d1-status")
async def d1_status_api(request: Request):
    admin = get_admin_from_request(request)
    if not admin:
        raise HTTPException(403, "Admin access required")
    from .db import get_d1_config, DEFAULT_D1_ACCOUNT_ID, DEFAULT_D1_DATABASE_ID
    cfg = get_d1_config()
    if cfg:
        tok = cfg.get("api_token", "")
        masked_tok = (tok[:4] + "..." + tok[-4:]) if len(tok) > 8 else ("***" if tok else "")
        is_active = bool(cfg.get("active", False))
        return {
            "configured": True,
            "active": is_active,
            "active_mode": "d1" if is_active else "local",
            "account_id": cfg.get("account_id") or DEFAULT_D1_ACCOUNT_ID,
            "database_id": cfg.get("database_id") or DEFAULT_D1_DATABASE_ID,
            "api_token_preview": masked_tok,
            "source": cfg.get("source", "file"),
        }
    return {
        "configured": False,
        "active": False,
        "active_mode": "local",
        "account_id": DEFAULT_D1_ACCOUNT_ID,
        "database_id": DEFAULT_D1_DATABASE_ID,
        "api_token_preview": "",
        "source": "local",
    }


@router.post("/api/admin/d1-set-mode")
async def d1_set_mode_api(request: Request, data: dict):
    admin = get_admin_from_request(request)
    if not admin:
        raise HTTPException(403, "Admin access required")
    from .db import set_d1_active_mode, init_db
    mode = str(data.get("mode") or "").strip().lower()
    if mode not in ("local", "d1"):
        raise HTTPException(400, "Invalid mode. Must be 'local' or 'd1'.")
    set_d1_active_mode(mode == "d1")
    init_db()
    return {"ok": True, "active_mode": mode, "message": f"Active database switched to {mode.upper()}."}


@router.post("/api/admin/d1-migrate")
async def d1_migrate_api(request: Request, data: dict = None):
    admin = get_admin_from_request(request)
    if not admin:
        raise HTTPException(403, "Admin access required")
    from .db import migrate_local_to_d1
    exclude = (data or {}).get("exclude_keys") or ["NTPASS"]
    try:
        report = migrate_local_to_d1(exclude_keys=exclude)
        return {
            "ok": True,
            "migrated": report,
            "skipped": exclude,
            "message": "Local database successfully migrated to Cloudflare D1!",
        }
    except Exception as e:
        logger.error("Migration to D1 failed: %s", e)
        raise HTTPException(500, f"Migration failed: {e}")


@router.post("/api/admin/d1-test")
async def d1_test_api(request: Request, data: dict):
    admin = get_admin_from_request(request)
    if not admin:
        raise HTTPException(403, "Admin access required")
    from .db import test_d1_connection, DEFAULT_D1_ACCOUNT_ID, DEFAULT_D1_DATABASE_ID
    acc = str(data.get("account_id") or "").strip() or DEFAULT_D1_ACCOUNT_ID
    db_id = str(data.get("database_id") or "").strip() or DEFAULT_D1_DATABASE_ID
    token = str(data.get("api_token") or "").strip()
    if not token:
        raise HTTPException(400, "Cloudflare API Token is required")
    res = test_d1_connection(acc, db_id, token)
    return res


@router.post("/api/admin/d1-config")
async def d1_config_api(request: Request, data: dict):
    admin = get_admin_from_request(request)
    if not admin:
        raise HTTPException(403, "Admin access required")
    from .db import test_d1_connection, save_d1_config, init_db, DEFAULT_D1_ACCOUNT_ID, DEFAULT_D1_DATABASE_ID
    acc = str(data.get("account_id") or "").strip() or DEFAULT_D1_ACCOUNT_ID
    db_id = str(data.get("database_id") or "").strip() or DEFAULT_D1_DATABASE_ID
    token = str(data.get("api_token") or "").strip()
    active = data.get("active", None)
    if not token:
        raise HTTPException(400, "Cloudflare API Token is required")

    test_res = test_d1_connection(acc, db_id, token)
    if not test_res.get("ok"):
        raise HTTPException(400, f"Connection failed: {test_res.get('message')}")

    save_d1_config(acc, db_id, token, active=active)

    try:
        init_db()
    except Exception as e:
        logger.error("D1 init_db failed: %s", e)
        raise HTTPException(500, f"Connected, but table initialization failed: {e}")

    return {"ok": True, "message": "Successfully saved Cloudflare D1 credentials and verified connection!"}


@router.post("/api/admin/d1-disconnect")
async def d1_disconnect_api(request: Request):
    admin = get_admin_from_request(request)
    if not admin:
        raise HTTPException(403, "Admin access required")
    from .db import remove_d1_config, init_db
    remove_d1_config()
    init_db()
    return {"ok": True, "message": "Removed D1 credentials. Switched back to local SQLite database."}
