"""Saved requests router: CRUD /api/saved-requests."""
import logging
import re
from fastapi import APIRouter, Request

from .db import (
    list_requests, get_request, create_request, update_request, delete_request,
)
from .auth import get_user_id

logger = logging.getLogger(__name__)

router = APIRouter()

_VALID_METHOD_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")

def sanitize_method(method: str) -> str:
    m = str(method or "GET").strip().upper()
    if not _VALID_METHOD_RE.match(m):
        return "GET"
    return m


@router.get("/api/saved-requests")
async def get_saved_requests(request: Request):
    await get_user_id(request)
    return list_requests(request.state.user_id)


@router.post("/api/saved-requests")
async def create_saved_request(request: Request, data: dict):
    await get_user_id(request)
    rid = create_request(
        request.state.user_id,
        name=str(data.get("name") or "").strip(),
        method=sanitize_method(data.get("method")),
        url=str(data.get("url") or "").strip(),
        headers=data.get("headers", {}),
        body=data.get("body", ""),
        tags=data.get("tags"),
        cookies=data.get("cookies", {}),
        ai_desc=data.get("ai_desc", ""),
    )
    return {"id": rid}


@router.get("/api/saved-requests/{req_id}")
async def get_saved_request(request: Request, req_id: int):
    await get_user_id(request)
    return get_request(request.state.user_id, req_id)


@router.put("/api/saved-requests/{req_id}")
async def update_saved_request(request: Request, req_id: int, data: dict):
    await get_user_id(request)
    update_request(
        request.state.user_id, req_id,
        name=str(data.get("name") or "").strip(),
        method=sanitize_method(data.get("method")),
        url=str(data.get("url") or "").strip(),
        headers=data.get("headers", {}),
        body=data.get("body", ""),
        tags=data.get("tags"),
        cookies=data.get("cookies", {}),
        ai_desc=data.get("ai_desc", ""),
    )
    return {"ok": True}


@router.delete("/api/saved-requests/{req_id}")
async def delete_saved_request(request: Request, req_id: int):
    await get_user_id(request)
    delete_request(request.state.user_id, req_id)
    return {"ok": True}
