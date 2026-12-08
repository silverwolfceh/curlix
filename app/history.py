"""History router: list / add / clear / delete /api/history."""
import logging
import re
from fastapi import APIRouter, Request

from .db import list_history, add_history, clear_history, delete_history_entry
from .auth import get_user_id

logger = logging.getLogger(__name__)

router = APIRouter()

_VALID_METHOD_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")

def sanitize_method(method: str) -> str:
    m = str(method or "GET").strip().upper()
    if not _VALID_METHOD_RE.match(m):
        return "GET"
    return m


@router.get("/api/history")
async def get_history(request: Request, limit: int = 100, offset: int = 0):
    await get_user_id(request)
    return list_history(request.state.user_id, limit, offset)


@router.post("/api/history")
async def add_history_api(request: Request, data: dict):
    await get_user_id(request)
    add_history(
        request.state.user_id,
        str(data.get("name") or "").strip(),
        sanitize_method(data.get("method")),
        str(data.get("url") or "").strip(),
        data.get("request_headers") or "{}",
        data.get("request_body") or "",
        int(data.get("response_status") or 0),
        data.get("response_headers") or "{}",
        data.get("response_body") or "",
        data.get("request_cookies") or "{}",
    )
    return {"ok": True}


@router.delete("/api/history")
async def clear_user_history(request: Request):
    await get_user_id(request)
    clear_history(request.state.user_id)
    return {"ok": True}


@router.delete("/api/history/{h_id}")
async def delete_history_entry_api(request: Request, h_id: int):
    await get_user_id(request)
    delete_history_entry(request.state.user_id, h_id)
    return {"ok": True}
