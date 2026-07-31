"""Proxy router: /api/proxy — sends HTTP requests server-side (avoids browser CORS).

Supports proxy, NTLM (Windows SSPI), Kerberos. SSL verification disabled for
corporate compatibility. Honors env proxies (HTTP_PROXY/HTTPS_PROXY) unless an
explicit proxy is requested — matches the generated.py script behavior.
"""
import asyncio
import base64
import logging
from urllib.parse import urlparse, urlunparse
from typing import Optional

import requests
from requests_kerberos import HTTPKerberosAuth, OPTIONAL
from requests_ntlm import HttpNtlmAuth
from fastapi import APIRouter, HTTPException

from .models import ProxyRequest

logger = logging.getLogger(__name__)
router = APIRouter()


def build_proxy_url(base: str, user: Optional[str], pwd: Optional[str]) -> str:
    """Embed proxy credentials into the proxy URL."""
    if user and pwd:
        p = urlparse(base)
        host_port = p.hostname + (f":{p.port}" if p.port else "")
        base = urlunparse(p._replace(netloc=f"{user}:{pwd}@{host_port}"))
    return base


def configure_session(session: requests.Session, req) -> None:
    """Apply proxy/auth settings (NTLM/Kerberos/explicit proxy) onto a session.

    `req` is any object with the same fields as ProxyRequest (use_ntlm,
    ntlm_user, ntlm_pass, use_kerberos, use_proxy, proxy_url, proxy_user,
    proxy_pass). Shared by /api/proxy and the flow runner so behavior matches
    generated.py exactly.
    """
    session.verify = False
    if req.use_ntlm:
        session.auth = HttpNtlmAuth(req.ntlm_user, req.ntlm_pass)
    elif req.use_kerberos:
        session.auth = HTTPKerberosAuth(mutual_authentication=OPTIONAL)
    else:
        session.auth = None

    # Only override proxies when an explicit proxy is requested; otherwise let
    # requests honor env (HTTP_PROXY/HTTPS_PROXY) — matches generated.py.
    if req.use_proxy and req.proxy_url:
        purl = build_proxy_url(req.proxy_url, req.proxy_user, req.proxy_pass)
        session.proxies = {"http": purl, "https": purl}


def send_via_session(session: requests.Session, method: str, url: str,
                      headers: Optional[dict] = None, cookies: Optional[dict] = None,
                      body: Optional[str] = None, body_b64: Optional[str] = None,
                      timeout: int = 30) -> dict:
    """Send one HTTP request through an already-configured session.

    Shared core used by /api/proxy and the flow runner so cookie/session
    handling and error behavior stay identical.
    """
    if body_b64:
        try:
            data = base64.b64decode(body_b64)
        except Exception as e:
            raise HTTPException(status_code=400, detail="Invalid body_b64: " + str(e))
    elif body:
        data = body.encode()
    else:
        data = None

    try:
        resp = session.request(
            method=method.upper(),
            url=url,
            headers=headers or {},
            cookies=cookies or {},
            data=data,
            allow_redirects=True,
            timeout=timeout,
            verify=False,
        )
    except requests.exceptions.RequestException as e:
        logger.error("proxy FAIL: %s", e)
        raise HTTPException(status_code=502, detail=str(e))

    return {
        "status": resp.status_code,
        "reason": resp.reason,
        "headers": dict(resp.headers),
        "body": resp.text,
        # Raw bytes (base64) alongside the decoded text so the frontend can
        # save exact binary content (images, PDFs, zips, ...) to a file
        # without relying on requests' guessed text encoding.
        "body_b64": base64.b64encode(resp.content).decode("ascii"),
    }


@router.post("/api/proxy")
async def proxy(req: ProxyRequest):
    session = requests.session()
    configure_session(session, req)
    return await asyncio.to_thread(
        send_via_session,
        session, req.method, req.url,
        req.headers, req.cookies, req.body, req.body_b64,
    )
