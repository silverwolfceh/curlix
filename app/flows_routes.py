"""Flows router: CRUD /api/flows + /api/flows/run (workflow execution).

A flow is a small graph of "request" and "setvar" nodes. Running a flow uses a
single requests.Session so cookies set by one request (Set-Cookie) are carried
automatically to later requests, matching normal browser/session semantics.
Variable substitution reuses the same {{VAR}} token convention as the main app.
"""
import asyncio
import logging
import re
from typing import Optional

import requests
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

from .db import (
    list_flows, get_flow, create_flow, update_flow, delete_flow,
    create_flow_run, list_flow_runs, get_flow_run, clear_flow_runs,
)
from .auth import get_user_id
from .models import FlowRunRequest

logger = logging.getLogger(__name__)
from .proxy import configure_session, send_via_session

router = APIRouter()

_VAR_RE = re.compile(r"\{\{(\w+)\}\}")

# Headers that describe THIS request's body, not the caller's identity/session —
# these should never silently leak onto later, unrelated requests in the flow.
_NON_PERSISTENT_HEADERS = {"content-type", "content-length", "content-md5", "host", "transfer-encoding"}


# ── CRUD ──────────────────────────────────────────────────────────────────────

@router.get("/api/flows")
async def get_flows(request: Request):
    await get_user_id(request)
    return list_flows(request.state.user_id)


@router.post("/api/flows")
async def create_flow_api(request: Request, data: dict):
    await get_user_id(request)
    fid = create_flow(
        request.state.user_id,
        name=data.get("name", ""),
        graph=data.get("graph"),
    )
    return {"id": fid}


@router.get("/api/flows/{flow_id}")
async def get_flow_api(request: Request, flow_id: int):
    await get_user_id(request)
    return get_flow(request.state.user_id, flow_id)


@router.put("/api/flows/{flow_id}")
async def update_flow_api(request: Request, flow_id: int, data: dict):
    await get_user_id(request)
    update_flow(
        request.state.user_id, flow_id,
        name=data.get("name", ""),
        graph=data.get("graph"),
    )
    return {"ok": True}


@router.delete("/api/flows/{flow_id}")
async def delete_flow_api(request: Request, flow_id: int):
    await get_user_id(request)
    delete_flow(request.state.user_id, flow_id)
    return {"ok": True}


# ── Export / Import ─────────────────────────────────────────────────────────

@router.get("/api/flows/export/{flow_id}")
async def export_flow_api(request: Request, flow_id: int):
    await get_user_id(request)
    flow = get_flow(request.state.user_id, flow_id)
    if not flow:
        raise HTTPException(status_code=404, detail="Flow not found")
    return {
        "flow_id": flow["id"],
        "name": flow["name"],
        "graph": flow["graph"],
        "exported_at": flow["updated_at"],
    }


@router.post("/api/flows/import")
async def import_flows_api(request: Request):
    await get_user_id(request)
    data = await request.json()
    imported = []
    for item in data.get("flows", []):
        name = item.get("name", "Imported")
        graph = item.get("graph", {"nodes": [], "edges": []})
        fid = create_flow(request.state.user_id, name, graph)
        imported.append({"id": fid, "name": name})
    return {"ok": True, "imported": imported}


# ── Run history ───────────────────────────────────────────────────────────

@router.get("/api/flows/{flow_id}/runs")
async def list_flow_runs_api(request: Request, flow_id: int):
    await get_user_id(request)
    return list_flow_runs(request.state.user_id, flow_id)


@router.get("/api/flows/{flow_id}/runs/{run_id}")
async def get_flow_run_api(request: Request, flow_id: int, run_id: int):
    await get_user_id(request)
    run = get_flow_run(request.state.user_id, run_id)
    if not run or run["flow_id"] != flow_id:
        raise HTTPException(status_code=404, detail="Run not found")
    return run


@router.delete("/api/flows/{flow_id}/runs")
async def clear_flow_runs_api(request: Request, flow_id: int):
    await get_user_id(request)
    clear_flow_runs(request.state.user_id, flow_id)
    return {"ok": True}


# ── Variable substitution & extraction ───────────────────────────────────────

def resolve_vars(value, variables: dict):
    """Replace {{NAME}} tokens in a string using the running variable map."""
    if not isinstance(value, str):
        return value
    return _VAR_RE.sub(lambda m: str(variables.get(m.group(1), m.group(0))), value)


def resolve_dict(d: Optional[dict], variables: dict) -> dict:
    if not d:
        return {}
    return {resolve_vars(k, variables): resolve_vars(v, variables) for k, v in d.items()}


def extract_jsonpath(obj, expr: str):
    """Tiny JSONPath-lite: $.a.b[0].c — dot access + numeric array indices."""
    expr = (expr or "").strip()
    if expr.startswith("$"):
        expr = expr[1:]
    if expr.startswith("."):
        expr = expr[1:]
    if not expr:
        return obj
    cur = obj
    for part in expr.split("."):
        m = re.match(r"^([^\[\]]*)((?:\[\d+\])*)$", part)
        if not m:
            return None
        name, idx_part = m.group(1), m.group(2)
        if name:
            if isinstance(cur, dict):
                cur = cur.get(name)
            else:
                return None
        for idx_str in re.findall(r"\[(\d+)\]", idx_part):
            i = int(idx_str)
            if isinstance(cur, list) and i < len(cur):
                cur = cur[i]
            else:
                return None
    return cur


def apply_extract_rules(rules, status, headers, body, variables: dict):
    """Apply a node's `extract` rules against a response, updating `variables`."""
    import json as _json
    for rule in rules or []:
        var = rule.get("var")
        source = rule.get("from")
        expr = rule.get("expr", "")
        if not var:
            continue
        value = None
        try:
            if source == "status":
                value = str(status)
            elif source == "header":
                for k, v in (headers or {}).items():
                    if k.lower() == expr.strip().lower():
                        value = v
                        break
            elif source == "regex":
                m = re.search(expr, body or "")
                if m:
                    value = m.group(1) if m.groups() else m.group(0)
            elif source == "body":
                try:
                    parsed = _json.loads(body or "null")
                except (ValueError, TypeError):
                    parsed = None
                value = extract_jsonpath(parsed, expr)
        except Exception:
            value = None
        if value is not None:
            variables[var] = value if isinstance(value, str) else str(value)


def topo_sort(nodes: list, edges: list) -> list:
    """Kahn's algorithm; ties broken by original node order for determinism."""
    node_ids = [n["id"] for n in nodes]
    id_index = {nid: i for i, nid in enumerate(node_ids)}
    graph = {nid: [] for nid in node_ids}
    incoming = {nid: 0 for nid in node_ids}
    for e in edges or []:
        f, t = e.get("from"), e.get("to")
        if f in graph and t in incoming:
            graph[f].append(t)
            incoming[t] += 1

    remaining = dict(incoming)
    available = sorted([nid for nid in node_ids if remaining[nid] == 0], key=id_index.get)
    order = []
    visited = set()
    while available:
        nid = available.pop(0)
        if nid in visited:
            continue
        visited.add(nid)
        order.append(nid)
        newly = []
        for nxt in graph[nid]:
            remaining[nxt] -= 1
            if remaining[nxt] == 0:
                newly.append(nxt)
        available = sorted(available + newly, key=id_index.get)

    # Leftover nodes (cycles / disconnected) appended in original order.
    for nid in node_ids:
        if nid not in visited:
            order.append(nid)
    return order


def _run_flow_sync(req: FlowRunRequest, on_event=None) -> list:
    """Blocking flow runner — executed in a worker thread.

    If `on_event` is given, it's called synchronously with a dict right
    before a node starts (`{"event": "node_start", ...}`) and right after it
    finishes (`{"event": "node_done", ...}`) so a caller (e.g. the WebSocket
    endpoint below) can stream real-time progress instead of waiting for the
    whole flow to finish.
    """
    def emit(evt, payload):
        if on_event:
            on_event({"event": evt, **payload})

    nodes = {n["id"]: n for n in req.graph.get("nodes", [])}
    order = topo_sort(req.graph.get("nodes", []), req.graph.get("edges", []))

    # Merge env vars into variables — flow-level extract/setvar vars take precedence
    variables = dict(req.env_vars or {})
    variables.update(dict(req.vars or {}))
    session = requests.Session()
    configure_session(session, req)

    results = []
    for nid in order:
        node = nodes.get(nid)
        if not node:
            continue
        ntype = node.get("type")
        title = node.get("title") or nid
        emit("node_start", {"id": nid, "type": ntype, "title": title})

        if ntype == "setvar":
            for v in node.get("vars", []):
                key = v.get("key")
                if key:
                    variables[key] = resolve_vars(v.get("value", ""), variables)
            result = {
                "id": nid, "type": "setvar", "title": title, "ok": True,
                "vars": dict(variables),
            }
            results.append(result)
            emit("node_done", result)
            continue

        if ntype == "request":
            r = node.get("request", {})
            method = resolve_vars(r.get("method", "GET"), variables)
            url = resolve_vars(r.get("url", ""), variables)
            headers = resolve_dict(r.get("headers"), variables)
            cookies = resolve_dict(r.get("cookies"), variables)
            body = resolve_vars(r.get("body", ""), variables)
            try:
                resp = send_via_session(session, method, url, headers, cookies, body)
                apply_extract_rules(node.get("extract"), resp["status"], resp["headers"], resp["body"], variables)
                # Carry this node's own headers/cookies forward onto the shared
                # session so later nodes inherit them automatically — e.g. an
                # Authorization header or manually-set cookie configured on
                # request 1 doesn't need to be repeated on request 2+. Server
                # `Set-Cookie` responses are already folded into session.cookies
                # by `requests` itself, on top of this.
                for k, v in headers.items():
                    if k.lower() not in _NON_PERSISTENT_HEADERS:
                        session.headers[k] = v
                if cookies:
                    session.cookies.update(cookies)
                result = {
                    "id": nid, "type": "request", "title": title, "ok": resp["status"] < 400,
                    "status": resp["status"], "reason": resp["reason"],
                    "response_headers": resp["headers"],
                    "response_body": resp["body"][:5000],
                    "response_body_b64": resp["body_b64"],
                    "vars": dict(variables),
                }
                results.append(result)
                emit("node_done", result)
            except Exception as e:
                result = {
                    "id": nid, "type": "request", "title": title, "ok": False,
                    "error": str(e), "vars": dict(variables),
                }
                results.append(result)
                emit("node_done", result)
                # Stop the chain on failure — downstream nodes likely depend on this response.
                break
            continue

        result = {"id": nid, "type": ntype, "title": title, "ok": False, "error": "Unknown node type"}
        results.append(result)
        emit("node_done", result)

    return results


def _persist_run(user_id: str, req: FlowRunRequest, results: list):
    """Save a completed run to history — only for flows that have actually
    been saved (have a `flow_id`); ad-hoc/unsaved runs aren't persisted.
    Best-effort: never let a history-write failure fail the run itself.
    """
    if not req.flow_id:
        return
    ok = all(r.get("ok") for r in results) if results else True
    try:
        create_flow_run(user_id, req.flow_id, req.flow_name or "", ok, results)
    except Exception:
        pass


@router.post("/api/flows/run")
async def run_flow_api(request: Request, req: FlowRunRequest):
    user_id = await get_user_id(request)
    results = await asyncio.to_thread(_run_flow_sync, req)
    _persist_run(user_id, req, results)
    return {"results": results}


@router.websocket("/api/flows/run-ws")
async def run_flow_ws(websocket: WebSocket):
    """Real-time flow runner: streams `node_start`/`node_done` events as each
    node actually executes, instead of waiting for the whole flow to finish.

    Protocol: client connects, sends one JSON message shaped like
    `FlowRunRequest`, then receives a stream of JSON events until `{"event":
    "done"}` (or `{"event": "error", ...}` on a bad payload), at which point
    the server closes the socket.
    """
    await websocket.accept()

    # `get_user_id` only touches `.cookies`/`.headers`/`.state`, all of which
    # WebSocket shares with Request (both extend Starlette's HTTPConnection).
    try:
        user_id = await get_user_id(websocket)
    except Exception:
        await websocket.send_json({"event": "error", "detail": "Login required"})
        await websocket.close(code=1008)
        return

    try:
        raw = await websocket.receive_json()
        req = FlowRunRequest(**raw)
    except (WebSocketDisconnect, RuntimeError):
        return
    except Exception as e:
        await websocket.send_json({"event": "error", "detail": "Invalid run request: " + str(e)})
        await websocket.close(code=1003)
        return

    loop = asyncio.get_event_loop()
    queue: asyncio.Queue = asyncio.Queue()
    run_results: list = []

    def on_event(evt):
        loop.call_soon_threadsafe(queue.put_nowait, evt)

    async def run_and_signal():
        try:
            run_results.extend(await asyncio.to_thread(_run_flow_sync, req, on_event))
        except Exception as e:
            on_event({"event": "error", "detail": str(e)})
        finally:
            on_event({"event": "done"})

    task = asyncio.create_task(run_and_signal())
    try:
        while True:
            evt = await queue.get()
            await websocket.send_json(evt)
            if evt.get("event") in ("done", "error"):
                _persist_run(user_id, req, run_results)
                break
    except WebSocketDisconnect:
        pass
    finally:
        task.cancel()
        await websocket.close()
