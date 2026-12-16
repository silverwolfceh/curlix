"""Flows router: CRUD /api/flows + /api/flows/run (workflow execution).

A flow is a small graph of "request" and "setvar" nodes. Running a flow uses a
single requests.Session so cookies set by one request (Set-Cookie) are carried
automatically to later requests, matching normal browser/session semantics.
Variable substitution reuses the same {{VAR}} token convention as the main app.
"""
import asyncio
import logging
import re
import threading
from typing import Optional

import requests
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

from .db import (
    list_flows, get_flow, create_flow, update_flow, delete_flow,
    create_flow_run, list_flow_runs, get_flow_run, clear_flow_runs,
)
from .auth import get_user_id
from .models import FlowRunRequest

logger = logging.getLogger("curlix.flows")
from .proxy import configure_session, send_via_session

router = APIRouter()

# Active flow stop signals: (user_id + ":" + flow_id) -> threading.Event
_ACTIVE_FLOW_STOPS: dict[str, threading.Event] = {}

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


def extract_cookie_value(cookie_name: str, cookies: dict, session_cookies: dict, headers: dict) -> Optional[str]:
    """Extract a cookie value by name from response cookies, session cookies, or Set-Cookie headers."""
    if not cookie_name:
        return None
    name_clean = cookie_name.strip()
    if cookies and name_clean in cookies:
        return cookies[name_clean]
    if cookies:
        for k, v in cookies.items():
            if k.lower() == name_clean.lower():
                return v
    if session_cookies and name_clean in session_cookies:
        return session_cookies[name_clean]
    if session_cookies:
        for k, v in session_cookies.items():
            if k.lower() == name_clean.lower():
                return v
    # Parse from Set-Cookie header (supports multiple cookies in single or separate headers)
    for k, v in (headers or {}).items():
        if k.lower() == "set-cookie":
            pattern = rf"(?:^|[;,]\s*){re.escape(name_clean)}=([^;,\s]+)"
            m = re.search(pattern, str(v), re.IGNORECASE)
            if m:
                val = m.group(1).strip()
                if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                    val = val[1:-1]
                return val
    return None


def apply_extract_rules(rules, status, headers, body, variables: dict, cookies: dict = None, session_cookies: dict = None):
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
            elif source == "cookie":
                value = extract_cookie_value(expr, cookies or {}, session_cookies or {}, headers or {})
            elif source == "regex":
                m = re.search(expr, body or "")
                if m:
                    value = m.group(1) if m.groups() else m.group(0)
                else:
                    # Also search formatted headers string
                    headers_str = "\n".join(f"{k}: {v}" for k, v in (headers or {}).items())
                    m = re.search(expr, headers_str)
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


class ResponseHelper:
    """Convenience helper representing the prior HTTP response."""
    def __init__(self, status: int, headers: dict, cookies: dict, body: str, json_data):
        self.status_code = status or 0
        self.status = status or 0
        self.headers = dict(headers or {})
        self.cookies = dict(cookies or {})
        self.text = str(body or "")
        self.body = self.text
        self._json_data = json_data
        self.ok = 200 <= (status or 0) < 400

    def json(self):
        if self._json_data is not None:
            return self._json_data
        if self.text:
            import json as _json
            return _json.loads(self.text)
        return None

    def soup(self, parser="html.parser"):
        from bs4 import BeautifulSoup as _BeautifulSoup
        return _BeautifulSoup(self.text, parser)

    def __repr__(self):
        return f"<Response [{self.status_code}]>"


_ALLOWED_CODE_MODULES = {"json", "bs4"}
_FORBIDDEN_CODE_ATTRS = {
    "__subclasses__", "__globals__", "__code__", "__closure__",
    "__builtins__", "__dict__", "__mro__", "__bases__", "__base__",
    "__class__", "__getattribute__", "sys", "os", "subprocess",
    "modules", "io", "warnings", "codecs",
}
_FORBIDDEN_CODE_NAMES = {
    "open", "eval", "exec", "compile", "breakpoint", "exit", "quit",
    "input", "help", "vars", "__builtins__", "__import__",
}


def _validate_code_ast(tree):
    import ast
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in _ALLOWED_CODE_MODULES:
                    raise ImportError(
                        f"Importing module '{alias.name}' is not allowed in Code node. "
                        f"Only 'json' and 'bs4' are permitted."
                    )
        elif isinstance(node, ast.ImportFrom):
            if not node.module:
                raise ImportError("Relative imports are not allowed in Code node.")
            root = node.module.split(".")[0]
            if root not in _ALLOWED_CODE_MODULES:
                raise ImportError(
                    f"Importing from '{node.module}' is not allowed in Code node. "
                    f"Only 'json' and 'bs4' are permitted."
                )
        elif isinstance(node, ast.Attribute):
            if node.attr in _FORBIDDEN_CODE_ATTRS:
                raise PermissionError(
                    f"Access to attribute '{node.attr}' is forbidden for security in Code node."
                )
        elif isinstance(node, ast.Name):
            if node.id in _FORBIDDEN_CODE_NAMES:
                raise PermissionError(
                    f"Use of '{node.id}' is forbidden for security in Code node."
                )


def execute_code_node(code_str: str, variables: dict, headers: dict, cookies: dict, body: str, status: int):
    """Execute a user Python script to transform data and set/update flow variables."""
    import ast
    import builtins
    import contextlib
    import io
    import json as _json
    import traceback
    import bs4 as _bs4
    from bs4 import BeautifulSoup as _BeautifulSoup

    stdout_buf = io.StringIO()

    # Make json.load tolerant so passing a string (e.g. json.load(body)) works without error
    if not getattr(_json.load, "_is_tolerant", False):
        _orig_json_load = _json.load
        def _tolerant_json_load(fp, *args, **kwargs):
            if isinstance(fp, (str, bytes)):
                return _json.loads(fp, *args, **kwargs)
            return _orig_json_load(fp, *args, **kwargs)
        _tolerant_json_load._is_tolerant = True
        _json.load = _tolerant_json_load

    json_data = None
    json_parse_error = None
    if body:
        try:
            json_data = _json.loads(body)
        except Exception as _je:
            json_parse_error = str(_je)

    resp_obj = ResponseHelper(
        status=status,
        headers=headers,
        cookies=cookies,
        body=body,
        json_data=json_data,
    )

    # Restrict builtins and provide safe __import__ allowing only json and bs4
    _orig_import = builtins.__import__
    def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
        if not name:
            raise ImportError("Import name cannot be empty.")
        root = name.split(".")[0]
        if root not in _ALLOWED_CODE_MODULES:
            raise ImportError(
                f"Importing module '{name}' is not allowed in Code node. "
                f"Only 'json' and 'bs4' are permitted."
            )
        return _orig_import(name, globals, locals, fromlist, level)

    _orig_getattr = builtins.getattr
    def _safe_getattr(obj, name, *args):
        if str(name) in _FORBIDDEN_CODE_ATTRS:
            raise AttributeError(f"Access to attribute '{name}' is forbidden for security in Code node.")
        return _orig_getattr(obj, name, *args)

    builtins_dict = dict(builtins.__dict__)
    for fn in _FORBIDDEN_CODE_NAMES:
        builtins_dict.pop(fn, None)
    builtins_dict["__import__"] = _safe_import
    builtins_dict["getattr"] = _safe_getattr
    builtins_dict["print"] = lambda *args, **kw: print(*args, file=kw.pop("file", stdout_buf), **kw)

    script_variables = dict(variables or {})
    script_cookies = dict(cookies or {})
    script_headers = dict(headers or {})

    script_globals = {
        "__name__": "__main__",
        "__file__": "code_node.py",
        "__builtins__": builtins_dict,
        # Strictly allow json and bs4
        "json": _json,
        "bs4": _bs4,
        "BeautifulSoup": _BeautifulSoup,
        # Injected response & context data
        "variables": script_variables,
        "headers": script_headers,
        "cookies": script_cookies,
        "body": str(body or ""),
        "status": int(status or 0),
        "json_data": json_data,
        "response": resp_obj,
        "resp": resp_obj,
    }

    raw_code = (code_str or "").strip()
    if not raw_code:
        return True, None, "", dict(variables or {}), {}

    initial_keys = set(script_globals.keys())

    # Determine whether the script is a complete Python file or a snippet with top-level return
    code_obj = None
    is_wrapped = False
    try:
        tree = ast.parse(raw_code)
        _validate_code_ast(tree)
        code_obj = compile(tree, "code_node.py", "exec")
    except SyntaxError as se:
        if "return" in str(se):
            # Snippet uses top-level return statement -> wrap in function entrypoint
            lines = raw_code.splitlines()
            wrapped_code = (
                "def _user_entrypoint():\n"
                "    global variables, result\n"
                + "\n".join("    " + line for line in lines)
                + "\n_ret_val = _user_entrypoint()"
            )
            try:
                tree_wrapped = ast.parse(wrapped_code)
                _validate_code_ast(tree_wrapped)
                code_obj = compile(tree_wrapped, "code_node.py", "exec")
                is_wrapped = True
            except Exception as e_wrap:
                return False, f"SyntaxError in code: {e_wrap}", stdout_buf.getvalue(), dict(variables or {}), {}
        else:
            return False, f"SyntaxError: {se}", stdout_buf.getvalue(), dict(variables or {}), {}
    except Exception as e_parse:
        return False, f"{type(e_parse).__name__}: {e_parse}", stdout_buf.getvalue(), dict(variables or {}), {}

    try:
        # Redirect sys.stdout and sys.stderr to capture user prints and logging
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stdout_buf):
            exec(code_obj, script_globals)

        new_vars = dict(variables or {})

        def _format_var(val):
            if val is None:
                return ""
            if isinstance(val, str):
                return val
            if isinstance(val, (dict, list)):
                try:
                    return _json.dumps(val)
                except Exception:
                    return str(val)
            return str(val)

        # 1. Check returned dictionary (if wrapped entrypoint was executed)
        ret = script_globals.get("_ret_val")
        if isinstance(ret, dict):
            for k, v in ret.items():
                new_vars[str(k)] = _format_var(v)

        # 2. Check directly mutated or reassigned `variables` dict
        cur_vars = script_globals.get("variables")
        if isinstance(cur_vars, dict):
            for k, v in cur_vars.items():
                new_vars[str(k)] = _format_var(v)

        # 3. Check explicit `result` dict assigned in script
        res_var = script_globals.get("result")
        if isinstance(res_var, dict):
            for k, v in res_var.items():
                new_vars[str(k)] = _format_var(v)

        # 4. If main() was defined and result wasn't set, invoke main() if 0-arg callable
        if not is_wrapped and not isinstance(res_var, dict) and not isinstance(ret, dict):
            main_fn = script_globals.get("main")
            if callable(main_fn):
                try:
                    main_ret = main_fn()
                    if isinstance(main_ret, dict):
                        for k, v in main_ret.items():
                            new_vars[str(k)] = _format_var(v)
                except TypeError:
                    pass

        # 5. Capture any newly assigned top-level script variables (e.g. buildresult = ...)
        if not is_wrapped and not isinstance(res_var, dict) and not isinstance(ret, dict):
            import types
            for k, v in script_globals.items():
                if k.startswith("_") or k in initial_keys:
                    continue
                if isinstance(v, (types.ModuleType, types.FunctionType)) or callable(v):
                    continue
                if k not in new_vars and isinstance(v, (str, int, float, bool, dict, list)):
                    new_vars[str(k)] = _format_var(v)

        # Determine which variables were actually modified or added in this execution
        initial_vars_map = dict(variables or {})
        modified_vars = {
            k: v for k, v in new_vars.items()
            if k not in initial_vars_map or initial_vars_map[k] != v
        }

        return True, None, stdout_buf.getvalue(), new_vars, modified_vars

    except Exception as e:
        tb_lines = traceback.format_exception(type(e), e, e.__traceback__)
        user_tb = "".join(line for line in tb_lines if "flows_routes.py" not in line)
        err_msg = user_tb.strip() if user_tb.strip() else str(e)
        if isinstance(e, TypeError) and "'NoneType' object is not subscriptable" in str(e):
            if json_data is None:
                if not body:
                    err_msg += "\n\n[Tip] `json_data` is None because the response body is empty. Ensure the preceding Request node has been executed."
                elif json_parse_error:
                    err_msg += f"\n\n[Tip] `json_data` is None because the response body could not be parsed as JSON ({json_parse_error}). Status: {status}, Body preview: {body[:200]!r}"
        return False, err_msg, stdout_buf.getvalue(), dict(variables or {}), {}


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


def _run_flow_sync(req: FlowRunRequest, on_event=None, stop_event: Optional[threading.Event] = None) -> list:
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

    if req.target_node_id:
        # Run only this specific node
        if req.target_node_id in nodes:
            order = [req.target_node_id]
        else:
            order = []
    elif req.start_node_id:
        # Run starting from start_node_id and its downstream reachable nodes
        edges = req.graph.get("edges", [])
        adj = {}
        for e in edges:
            adj.setdefault(e.get("from"), []).append(e.get("to"))
        reachable = set()
        def dfs(cur):
            if cur in reachable:
                return
            reachable.add(cur)
            for nxt in adj.get(cur, []):
                dfs(nxt)
        dfs(req.start_node_id)
        order = [nid for nid in order if nid in reachable]

    # Merge env vars into variables — flow-level extract/setvar vars take precedence
    variables = dict(req.env_vars or {})
    variables.update(dict(req.vars or {}))
    session = requests.Session()
    configure_session(session, req)

    # Seed initial cookies and persistent headers from prior runs if provided
    if req.initial_cookies:
        session.cookies.update(req.initial_cookies)
    if req.initial_headers:
        for k, v in req.initial_headers.items():
            if k.lower() not in _NON_PERSISTENT_HEADERS:
                session.headers[k] = v

    last_status = req.initial_status or 0
    last_headers = dict(req.initial_headers or {})
    last_cookies = dict(req.initial_cookies or {})
    last_body = str(req.initial_body or "")

    # For targeted node runs, if initial_body is incomplete/truncated or empty,
    # recover the full uncorrupted response body from recent run history in DB
    if req.target_node_id and req.flow_id:
        needs_full_body = False
        trimmed = last_body.strip()
        if trimmed.startswith(("{", "[")):
            try:
                import json as _j
                _j.loads(trimmed)
            except Exception:
                needs_full_body = True
        elif not trimmed:
            needs_full_body = True

        if needs_full_body:
            try:
                edges = req.graph.get("edges", [])
                pred_ids = [e.get("from") for e in edges if e.get("to") == req.target_node_id]
                if pred_ids:
                    from .db import get_db
                    import json as _j, base64 as _b64
                    conn = get_db()
                    rows = conn.execute(
                        "SELECT results FROM flow_runs WHERE flow_id=? ORDER BY id DESC LIMIT 30",
                        (req.flow_id,),
                    ).fetchall()
                    conn.close()
                    for (r_json,) in rows:
                        r_list = _j.loads(r_json) if r_json else []
                        for item in r_list:
                            if item.get("id") in pred_ids:
                                candidate = item.get("response_body") or ""
                                if item.get("response_body_b64"):
                                    try:
                                        decoded = _b64.b64decode(item["response_body_b64"]).decode("utf-8", errors="ignore")
                                        if len(decoded) > len(candidate):
                                            candidate = decoded
                                    except Exception:
                                        pass
                                if candidate and len(candidate) > len(last_body):
                                    last_body = candidate
                                    if item.get("status"):
                                        last_status = item["status"]
                                    if item.get("response_headers"):
                                        last_headers.update(item["response_headers"])
                                    break
                        if len(last_body) > len(req.initial_body or ""):
                            break
            except Exception:
                pass

    flow_label = f"flow:{req.flow_id}" if req.flow_id else "flow:adhoc"
    logger.info("[%s] Run starting with %d node(s) (order: %s)", flow_label, len(order), order)

    results = []
    for nid in order:
        if stop_event and stop_event.is_set():
            logger.info("[%s] Execution stopped by user at node '%s'", flow_label, nid)
            emit("node_done", {
                "id": nid, "type": "stop", "title": "Stopped", "ok": False,
                "stopped": True, "error": "Execution stopped by user",
            })
            break

        node = nodes.get(nid)
        if not node:
            continue
        ntype = node.get("type")
        title = node.get("title") or nid

        if node.get("disabled") and not (req.target_node_id and req.target_node_id == nid):
            logger.info("[%s] Node '%s' (%s) skipped (disabled)", flow_label, title, nid)
            result = {
                "id": nid, "type": ntype, "title": title, "ok": True,
                "disabled": True, "skipped": True, "status": 0, "reason": "Disabled (skipped)",
                "vars": dict(variables),
            }
            results.append(result)
            emit("node_done", result)
            continue

        emit("node_start", {"id": nid, "type": ntype, "title": title})

        if ntype == "setvar":
            for v in node.get("vars", []):
                key = v.get("key")
                if key:
                    variables[key] = resolve_vars(v.get("value", ""), variables)
            set_keys = [v.get("key") for v in node.get("vars", []) if v.get("key")]
            logger.info("[%s] SetVar node '%s' updated vars: %s", flow_label, title, set_keys)
            result = {
                "id": nid, "type": "setvar", "title": title, "ok": True,
                "session_cookies": session.cookies.get_dict(),
                "session_headers": {k: v for k, v in session.headers.items() if k.lower() not in _NON_PERSISTENT_HEADERS},
                "vars": dict(variables),
            }
            results.append(result)
            emit("node_done", result)
            continue

        if ntype == "code":
            if stop_event and stop_event.is_set():
                break
            code_str = node.get("code", "")
            current_cookies = {**session.cookies.get_dict(), **last_cookies}
            ok, err, stdout_logs, updated_vars, modified_vars = execute_code_node(
                code_str=code_str,
                variables=variables,
                headers=last_headers,
                cookies=current_cookies,
                body=last_body,
                status=last_status,
            )
            variables.update(updated_vars)
            logger.info(
                "[%s] Code node '%s' -> %s (modified vars: %s)",
                flow_label, title, "OK" if ok else f"ERR: {err}", list(modified_vars.keys())
            )
            result = {
                "id": nid, "type": "code", "title": title, "ok": ok,
                "output": stdout_logs,
                "error": err,
                "session_cookies": session.cookies.get_dict(),
                "session_headers": {k: v for k, v in session.headers.items() if k.lower() not in _NON_PERSISTENT_HEADERS},
                "vars": dict(variables),
                "modified_vars": dict(modified_vars),
            }
            results.append(result)
            emit("node_done", result)
            if not ok:
                break
            continue

        if ntype == "request":
            if stop_event and stop_event.is_set():
                break
            r = node.get("request", {})
            method = resolve_vars(r.get("method", "GET"), variables)
            url = resolve_vars(r.get("url", ""), variables)
            headers = resolve_dict(r.get("headers"), variables)
            cookies = resolve_dict(r.get("cookies"), variables)
            body = resolve_vars(r.get("body", ""), variables)
            # Combine carried session headers (excluding requests internal defaults) with this node's resolved headers
            session_carried = {
                k: v for k, v in session.headers.items()
                if k.lower() not in {'user-agent', 'accept-encoding', 'connection'}
            }
            resolved_request_headers = {**session_carried, **headers}
            try:
                resp = send_via_session(session, method, url, headers, cookies, body)
                last_status = resp["status"]
                last_headers = dict(resp["headers"])
                last_cookies = dict(session.cookies.get_dict())
                last_body = str(resp["body"] or "")
                apply_extract_rules(
                    node.get("extract"),
                    resp["status"],
                    resp["headers"],
                    resp["body"],
                    variables,
                    cookies=resp.get("cookies", {}),
                    session_cookies=session.cookies.get_dict(),
                )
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
                    "request_url": url,
                    "request_method": method,
                    "request_headers": resolved_request_headers,
                    "actual_request_headers": resp.get("request_headers", {}),
                    "response_headers": resp["headers"],
                    "response_cookies": resp.get("cookies", {}),
                    "session_cookies": session.cookies.get_dict(),
                    "session_headers": {k: v for k, v in session.headers.items() if k.lower() not in _NON_PERSISTENT_HEADERS},
                    "response_body": str(resp.get("body") or ""),
                    "response_body_b64": resp.get("body_b64"),
                    "vars": dict(variables),
                }
                results.append(result)
                logger.info(
                    "[%s] Request node '%s' (%s) -> %d %s",
                    flow_label, title, nid, resp["status"], resp["reason"]
                )
                emit("node_done", result)
            except Exception as e:
                logger.error("[%s] Request node '%s' (%s) FAIL: %s", flow_label, title, nid, e)
                result = {
                    "id": nid, "type": "request", "title": title, "ok": False,
                    "request_url": url,
                    "request_method": method,
                    "request_headers": resolved_request_headers,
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

    logger.info("[%s] Run completed: %d node(s) executed", flow_label, len(results))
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


@router.post("/api/flows/{flow_id}/stop")
@router.post("/api/flows/stop")
async def stop_flow_api(request: Request, flow_id: Optional[int] = None):
    await get_user_id(request)
    user_id = request.state.user_id
    stopped = False
    for k, ev in list(_ACTIVE_FLOW_STOPS.items()):
        if k.startswith(f"{user_id}:"):
            ev.set()
            stopped = True
    return {"ok": True, "stopped": stopped}


@router.post("/api/flows/run")
async def run_flow_api(request: Request, req: FlowRunRequest):
    user_id = await get_user_id(request)
    key = f"{user_id}:{req.flow_id}" if req.flow_id else f"{user_id}:adhoc"
    stop_event = threading.Event()
    _ACTIVE_FLOW_STOPS[key] = stop_event
    try:
        results = await asyncio.to_thread(_run_flow_sync, req, None, stop_event)
        _persist_run(user_id, req, results)
        return {"results": results}
    finally:
        _ACTIVE_FLOW_STOPS.pop(key, None)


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
    stop_event = threading.Event()
    key = f"{user_id}:{req.flow_id}" if req.flow_id else f"{user_id}:adhoc"
    _ACTIVE_FLOW_STOPS[key] = stop_event

    def on_event(evt):
        loop.call_soon_threadsafe(queue.put_nowait, evt)

    async def run_and_signal():
        try:
            run_results.extend(await asyncio.to_thread(_run_flow_sync, req, on_event, stop_event))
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
        stop_event.set()
    finally:
        stop_event.set()
        task.cancel()
        _ACTIVE_FLOW_STOPS.pop(key, None)
        try:
            await websocket.close()
        except Exception:
            pass
