"""Database layer for Curlix v2 (Local SQLite & Cloudflare D1)."""

import logging
import sqlite3
import os
import sys
import json
import hashlib
import base64
from typing import Optional
from datetime import datetime

logger = logging.getLogger(__name__)

if getattr(sys, "frozen", False):
    DB_PATH = os.path.join(os.path.dirname(sys.executable), "curlix.db")
else:
    DB_PATH = os.path.join(os.path.dirname(__file__), "..", "curlix.db")


# ── Cloudflare D1 Driver (SQLite over HTTP) ──────────────────────────────────

class D1Row(dict):
    """A dictionary-like and indexable row object matching sqlite3.Row."""
    def __getitem__(self, item):
        if isinstance(item, int):
            return list(self.values())[item]
        return super().__getitem__(item)


class D1Cursor:
    """Cursor wrapper for Cloudflare D1 query results."""
    def __init__(self, conn, rows: list, last_row_id: int = 0, rowcount: int = 0):
        self.conn = conn
        self._rows = [D1Row(r) for r in rows] if rows else []
        self._idx = 0
        self.lastrowid = last_row_id or 0
        self.rowcount = rowcount or 0

    def fetchone(self):
        if self._idx < len(self._rows):
            r = self._rows[self._idx]
            self._idx += 1
            return r
        return None

    def fetchall(self):
        rem = self._rows[self._idx:]
        self._idx = len(self._rows)
        return rem

    def __iter__(self):
        return iter(self.fetchall())


class D1Connection:
    """Connection wrapper to Cloudflare D1 via official REST API."""
    def __init__(self, account_id: str, database_id: str, api_token: str):
        self.account_id = account_id.strip()
        self.database_id = database_id.strip()
        self.api_token = api_token.strip()
        self.endpoint = f"https://api.cloudflare.com/client/v4/accounts/{self.account_id}/d1/database/{self.database_id}/query"
        import requests as _requests
        self._session = _requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
            "User-Agent": "Curlix/2.0",
        })

    def execute(self, sql: str, params=()) -> D1Cursor:
        clean_sql = sql.strip().rstrip(";")
        upper_sql = clean_sql.upper()

        # Handle local SQLite pragmas gracefully on Cloudflare D1
        if upper_sql.startswith("PRAGMA JOURNAL_MODE") or upper_sql.startswith("PRAGMA SYNCHRONOUS"):
            return D1Cursor(self, [])

        clean_params = []
        if isinstance(params, (list, tuple)):
            for p in params:
                if p is None or isinstance(p, (str, int, float, bool)):
                    clean_params.append(p)
                elif isinstance(p, (dict, list)):
                    clean_params.append(json.dumps(p))
                else:
                    clean_params.append(str(p))

        payload = {"sql": clean_sql}
        if clean_params:
            payload["params"] = clean_params

        try:
            resp = self._session.post(self.endpoint, json=payload, timeout=30)
            if not resp.ok:
                if upper_sql.startswith("PRAGMA"):
                    return D1Cursor(self, [])
                raise RuntimeError(f"Cloudflare D1 HTTP {resp.status_code}: {resp.text}")

            data = resp.json()
            if not data.get("success"):
                if upper_sql.startswith("PRAGMA"):
                    return D1Cursor(self, [])
                errs = data.get("errors") or [data.get("messages")]
                raise RuntimeError(f"Cloudflare D1 query error: {errs}")

            result_list = data.get("result") or []
            first = result_list[0] if result_list else {}
            rows = first.get("results") or []
            meta = first.get("meta") or {}
            last_row_id = meta.get("last_row_id") or 0
            changes = meta.get("changes") or 0
            return D1Cursor(self, rows, last_row_id=last_row_id, rowcount=changes)
        except Exception as e:
            if upper_sql.startswith("PRAGMA"):
                return D1Cursor(self, [])
            raise

    def executescript(self, script: str):
        lines = []
        for line in script.splitlines():
            line_str = line.strip()
            if not line_str.startswith("--"):
                lines.append(line)
        cleaned = "\n".join(lines)
        statements = [s.strip() for s in cleaned.split(";") if s.strip()]
        for stmt in statements:
            self.execute(stmt)

    def commit(self):
        pass  # Auto-committed by D1

    def close(self):
        pass


def get_d1_config_path() -> str:
    config_dir = os.path.dirname(os.path.abspath(DB_PATH))
    return os.path.join(config_dir, "d1_config.json")


def get_d1_config() -> Optional[dict]:
    # 1. Environment variables (highest priority)
    acc = os.environ.get("CLOUDFLARE_D1_ACCOUNT_ID") or os.environ.get("D1_ACCOUNT_ID") or os.environ.get("CLOUDFLARE_ACCOUNT_ID")
    db_id = os.environ.get("CLOUDFLARE_D1_DATABASE_ID") or os.environ.get("D1_DATABASE_ID")
    token = os.environ.get("CLOUDFLARE_D1_API_TOKEN") or os.environ.get("D1_API_TOKEN") or os.environ.get("CLOUDFLARE_API_TOKEN")

    if acc and db_id and token:
        return {"account_id": acc.strip(), "database_id": db_id.strip(), "api_token": token.strip(), "source": "env"}

    # 2. Local config file next to DB_PATH
    cfg_file = get_d1_config_path()
    if os.path.isfile(cfg_file):
        try:
            with open(cfg_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if data.get("account_id") and data.get("database_id") and data.get("api_token"):
                    return {
                        "account_id": str(data["account_id"]).strip(),
                        "database_id": str(data["database_id"]).strip(),
                        "api_token": str(data["api_token"]).strip(),
                        "source": "file",
                    }
        except Exception as e:
            logger.warning("Could not read d1_config.json: %s", e)

    return None


def save_d1_config(account_id: str, database_id: str, api_token: str):
    cfg_file = get_d1_config_path()
    data = {
        "account_id": account_id.strip(),
        "database_id": database_id.strip(),
        "api_token": api_token.strip(),
        "updated_at": datetime.utcnow().isoformat(),
    }
    with open(cfg_file, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def remove_d1_config():
    cfg_file = get_d1_config_path()
    if os.path.isfile(cfg_file):
        try:
            os.remove(cfg_file)
        except Exception as e:
            logger.warning("Could not remove d1_config.json: %s", e)


def test_d1_connection(account_id: str, database_id: str, api_token: str) -> dict:
    try:
        conn = D1Connection(account_id=account_id, database_id=database_id, api_token=api_token)
        cur = conn.execute("SELECT 1 AS connected")
        row = cur.fetchone()
        if row and (row.get("connected") == 1 or row[0] == 1):
            return {"ok": True, "message": "Successfully connected to Cloudflare D1!"}
        return {"ok": False, "message": "Unexpected response from Cloudflare D1 query."}
    except Exception as e:
        return {"ok": False, "message": str(e)}


# ── Database Connection Resolver ─────────────────────────────────────────────

def get_db():
    """Get database connection: Cloudflare D1 if configured, otherwise local SQLite."""
    d1_cfg = get_d1_config()
    if d1_cfg:
        return D1Connection(
            account_id=d1_cfg["account_id"],
            database_id=d1_cfg["database_id"],
            api_token=d1_cfg["api_token"],
        )

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    """Create tables if they don't exist."""
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            role TEXT DEFAULT 'user',
            username TEXT UNIQUE,
            password_hash TEXT,
            env_salt TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS user_aliases (
            user_id TEXT PRIMARY KEY,
            handle TEXT UNIQUE NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );

        CREATE TABLE IF NOT EXISTS saved_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            name TEXT,
            method TEXT,
            url TEXT,
            headers TEXT,
            body TEXT,
            tags TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            name TEXT,
            method TEXT,
            url TEXT,
            request_headers TEXT,
            request_body TEXT,
            response_status INTEGER,
            response_headers TEXT,
            response_body TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS env_vars (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            key TEXT,
            value TEXT,
            iv TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS collections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            name TEXT,
            request_ids TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS flows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            name TEXT,
            graph TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS flow_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            flow_id INTEGER NOT NULL,
            flow_name TEXT,
            ok INTEGER,
            results TEXT,
            started_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (flow_id) REFERENCES flows(id)
        );

        CREATE INDEX IF NOT EXISTS idx_aliases_handle ON user_aliases(handle);
        CREATE INDEX IF NOT EXISTS idx_flow_runs_flow ON flow_runs(flow_id);
    """)
    conn.commit()

    # ── Migrations: add cookie columns (idempotent) ──
    def _has_col(table, col):
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return any((r.get("name") if hasattr(r, "get") else r[1]) == col for r in rows)
    if not _has_col("saved_requests", "cookies"):
        conn.execute("ALTER TABLE saved_requests ADD COLUMN cookies TEXT")
    if not _has_col("saved_requests", "ai_desc"):
        conn.execute("ALTER TABLE saved_requests ADD COLUMN ai_desc TEXT")
    if not _has_col("history", "request_cookies"):
        conn.execute("ALTER TABLE history ADD COLUMN request_cookies TEXT")
    if not _has_col("users", "username"):
        conn.execute("ALTER TABLE users ADD COLUMN username TEXT")
    if not _has_col("users", "password_hash"):
        conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT")
    if not _has_col("users", "env_salt"):
        conn.execute("ALTER TABLE users ADD COLUMN env_salt TEXT")
    if not _has_col("env_vars", "iv"):
        conn.execute("ALTER TABLE env_vars ADD COLUMN iv TEXT")
    conn.commit()
    conn.close()


def ensure_user(user_id):
    """Create user and alias record if not exists. Returns created bool."""
    conn = get_db()
    user = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        conn.execute(
            "INSERT INTO users (id, role) VALUES (?, 'user')",
            (user_id,),
        )
        conn.execute(
            "INSERT INTO user_aliases (user_id, handle) VALUES (?, ?)",
            (user_id, user_id),
        )
        conn.commit()
        conn.close()
        return True
    conn.close()
    return False


def ensure_user_sync(user_id):
    """Lookup user by UUID or handle. Sets cookie via response if found."""
    conn = get_db()
    user = conn.execute(
        "SELECT u.id FROM users u JOIN user_aliases ua ON u.id = ua.user_id WHERE u.id = ? OR ua.handle = ?",
        (user_id, user_id),
    ).fetchone()
    if user:
        conn.close()
        return str(user["id"])
    conn.close()
    return None


def rename_user(user_id, new_handle):
    """Update user's alias handle. Returns True on success."""
    conn = get_db()
    conn.execute("UPDATE user_aliases SET handle = ? WHERE user_id = ?", (new_handle, user_id))
    conn.commit()
    conn.close()
    return True


def create_user(user_id, role="user"):
    """Create a user (and alias) without auto-creating."""
    conn = get_db()
    conn.execute("INSERT OR IGNORE INTO users (id, role) VALUES (?, ?)", (user_id, role))
    conn.execute(
        "INSERT OR IGNORE INTO user_aliases (user_id, handle) VALUES (?, ?)",
        (user_id, user_id),
    )
    conn.commit()
    conn.close()


def get_all_users():
    """List all users with their aliases."""
    conn = get_db()
    rows = conn.execute("""
        SELECT u.id, u.role, u.created_at, ua.handle
        FROM users u
        LEFT JOIN user_aliases ua ON u.id = ua.user_id
        ORDER BY u.created_at
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_user_role(user_id, role):
    conn = get_db()
    conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
    conn.commit()
    conn.close()


def delete_user(user_id):
    conn = get_db()
    conn.execute("DELETE FROM env_vars WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM saved_requests WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM history WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM collections WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM flows WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM user_aliases WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()


# ── Settings (shared) ─────────────────────────────────────────────────────────

def get_settings():
    conn = get_db()
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    conn.close()
    result = {}
    for r in rows:
        try:
            result[r["key"]] = json.loads(r["value"])
        except (json.JSONDecodeError, TypeError):
            result[r["key"]] = r["value"]
    return result


def save_settings(data):
    """data is a dict of key→value (already serializable)."""
    conn = get_db()
    for key, value in data.items():
        s = json.dumps(value) if not isinstance(value, str) else value
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, s))
    conn.commit()
    conn.close()


# ── Saved Requests (per user) ─────────────────────────────────────────────────

def list_requests(user_id):
    conn = get_db()
    rows = conn.execute(
        "SELECT id, name, method, url, headers, body, tags, cookies, ai_desc, created_at, updated_at FROM saved_requests WHERE user_id = ? ORDER BY updated_at DESC",
        (user_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_request(user_id, req_id):
    conn = get_db()
    row = conn.execute(
        "SELECT id, name, method, url, headers, body, tags, cookies, ai_desc, created_at, updated_at FROM saved_requests WHERE id = ? AND user_id = ?",
        (req_id, user_id),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def create_request(user_id, name, method, url, headers, body, tags=None, cookies=None, ai_desc=None):
    if headers and not isinstance(headers, str):
        headers = json.dumps(headers)
    if cookies and not isinstance(cookies, str):
        cookies = json.dumps(cookies)
    if isinstance(tags, list):
        tags = json.dumps(tags)
    conn = get_db()
    cur = conn.execute(
        """INSERT INTO saved_requests (user_id, name, method, url, headers, body, tags, cookies, ai_desc)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (user_id, name, method, url, headers or "{}", body or "", tags, cookies or "{}", ai_desc or ""),
    )
    conn.commit()
    rid = cur.lastrowid
    conn.close()
    return rid


def update_request(user_id, req_id, name, method, url, headers, body, tags=None, cookies=None, ai_desc=None):
    if headers and not isinstance(headers, str):
        headers = json.dumps(headers)
    if cookies and not isinstance(cookies, str):
        cookies = json.dumps(cookies)
    if isinstance(tags, list):
        tags = json.dumps(tags)
    conn = get_db()
    conn.execute(
        """UPDATE saved_requests SET name=?, method=?, url=?, headers=?, body=?, tags=?, cookies=?, ai_desc=?,
           updated_at=datetime('now') WHERE id=? AND user_id=?""",
        (name, method, url, headers or "{}", body or "", tags, cookies or "{}", ai_desc or "", req_id, user_id),
    )
    conn.commit()
    conn.close()


def delete_request(user_id, req_id):
    conn = get_db()
    conn.execute("DELETE FROM saved_requests WHERE id=? AND user_id=?", (req_id, user_id))
    conn.commit()
    conn.close()


# ── History (per user) ────────────────────────────────────────────────────────

def list_history(user_id, limit=100, offset=0):
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM history WHERE user_id = ? ORDER BY created_at DESC LIMIT ? OFFSET ?",
        (user_id, limit, offset),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_history_entry(user_id, h_id):
    conn = get_db()
    conn.execute("DELETE FROM history WHERE id=? AND user_id=?", (h_id, user_id))
    conn.commit()
    conn.close()


def clear_history(user_id):
    conn = get_db()
    conn.execute("DELETE FROM history WHERE user_id=?", (user_id,))
    conn.commit()
    conn.close()


def add_history(user_id, name, method, url, request_headers, request_body,
                response_status, response_headers, response_body, request_cookies=None):
    if request_headers and not isinstance(request_headers, str):
        request_headers = json.dumps(request_headers)
    if request_cookies and not isinstance(request_cookies, str):
        request_cookies = json.dumps(request_cookies)
    if isinstance(response_headers, dict):
        response_headers = json.dumps(response_headers)
    elif isinstance(response_headers, str):
        pass
    else:
        response_headers = str(response_headers)
    if not isinstance(response_body, str):
        response_body = str(response_body)
    conn = get_db()
    conn.execute(
        """INSERT INTO history (user_id, name, method, url, request_headers, request_body,
           request_cookies, response_status, response_headers, response_body)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (user_id, name, method, url,
         request_headers or "{}", request_body or "", request_cookies or "{}",
         response_status, response_headers or "{}", response_body or ""),
    )
    conn.commit()
    conn.close()


# ── Env Vars (per user) ──────────────────────────────────────────────────────

def list_env_vars(user_id):
    conn = get_db()
    rows = conn.execute(
        "SELECT id, key, value, iv FROM env_vars WHERE user_id = ? ORDER BY key",
        (user_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def save_env_vars(user_id, vars_list):
    """vars_list is [{key, value, iv}, ...]. Replaces all for user.
    Tolerates {k, v} aliases. iv is optional (encrypted-value nonce).
    Wrapped so a bad row never leaves a lock.
    """
    conn = get_db()
    try:
        conn.execute("DELETE FROM env_vars WHERE user_id=?", (user_id,))
        for v in vars_list:
            key = v.get("key", v.get("k"))
            value = v.get("value", v.get("v"))
            iv = v.get("iv")
            if not key:
                continue
            conn.execute(
                "INSERT INTO env_vars (user_id, key, value, iv) VALUES (?, ?, ?, ?)",
                (user_id, key, value, iv),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def delete_env_var(user_id, env_id):
    conn = get_db()
    conn.execute("DELETE FROM env_vars WHERE id=? AND user_id=?", (env_id, user_id))
    conn.commit()
    conn.close()


# ── Collections (per user) ────────────────────────────────────────────────────

def list_collections(user_id):
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM collections WHERE user_id = ? ORDER BY created_at DESC",
        (user_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def create_collection(user_id, name, request_ids=None):
    if request_ids and not isinstance(request_ids, str):
        request_ids = json.dumps(request_ids)
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO collections (user_id, name, request_ids) VALUES (?, ?, ?)",
        (user_id, name, request_ids or "[]"),
    )
    conn.commit()
    cid = cur.lastrowid
    conn.close()
    return cid


def update_collection(user_id, c_id, name, request_ids=None):
    if request_ids and not isinstance(request_ids, str):
        request_ids = json.dumps(request_ids)
    conn = get_db()
    conn.execute(
        "UPDATE collections SET name=?, request_ids=? WHERE id=? AND user_id=?",
        (name, request_ids or "[]", c_id, user_id),
    )
    conn.commit()
    conn.close()


def delete_collection(user_id, c_id):
    conn = get_db()
    conn.execute("DELETE FROM collections WHERE id=? AND user_id=?", (c_id, user_id))
    conn.commit()
    conn.close()


# ── Flows (per user) ──────────────────────────────────────────────────────────

def list_flows(user_id):
    conn = get_db()
    rows = conn.execute(
        "SELECT id, name, graph, created_at, updated_at FROM flows WHERE user_id = ? ORDER BY updated_at DESC",
        (user_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_flow(user_id, flow_id):
    conn = get_db()
    row = conn.execute(
        "SELECT id, name, graph, created_at, updated_at FROM flows WHERE id = ? AND user_id = ?",
        (flow_id, user_id),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def create_flow(user_id, name, graph=None):
    if graph and not isinstance(graph, str):
        graph = json.dumps(graph)
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO flows (user_id, name, graph) VALUES (?, ?, ?)",
        (user_id, name, graph or '{"nodes":[],"edges":[]}'),
    )
    conn.commit()
    fid = cur.lastrowid
    conn.close()
    return fid


def update_flow(user_id, flow_id, name, graph=None):
    if graph and not isinstance(graph, str):
        graph = json.dumps(graph)
    conn = get_db()
    conn.execute(
        "UPDATE flows SET name=?, graph=?, updated_at=datetime('now') WHERE id=? AND user_id=?",
        (name, graph or '{"nodes":[],"edges":[]}', flow_id, user_id),
    )
    conn.commit()
    conn.close()


def delete_flow(user_id, flow_id):
    conn = get_db()
    conn.execute("DELETE FROM flows WHERE id=? AND user_id=?", (flow_id, user_id))
    conn.commit()
    conn.close()


# ── Flow run history (per user, per flow) ────────────────────────────────────

MAX_FLOW_RUNS_PER_FLOW = 20


def create_flow_run(user_id, flow_id, flow_name, ok, results):
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO flow_runs (user_id, flow_id, flow_name, ok, results) VALUES (?, ?, ?, ?, ?)",
        (user_id, flow_id, flow_name, 1 if ok else 0, json.dumps(results)),
    )
    run_id = cur.lastrowid
    # Prune older runs beyond the cap so history doesn't grow unbounded.
    conn.execute(
        """DELETE FROM flow_runs WHERE flow_id=? AND user_id=? AND id NOT IN (
               SELECT id FROM flow_runs WHERE flow_id=? AND user_id=?
               ORDER BY id DESC LIMIT ?
           )""",
        (flow_id, user_id, flow_id, user_id, MAX_FLOW_RUNS_PER_FLOW),
    )
    conn.commit()
    conn.close()
    return run_id


def list_flow_runs(user_id, flow_id):
    conn = get_db()
    rows = conn.execute(
        "SELECT id, flow_id, flow_name, ok, started_at FROM flow_runs WHERE user_id=? AND flow_id=? ORDER BY id DESC",
        (user_id, flow_id),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_flow_run(user_id, run_id):
    conn = get_db()
    row = conn.execute(
        "SELECT id, flow_id, flow_name, ok, results, started_at FROM flow_runs WHERE user_id=? AND id=?",
        (user_id, run_id),
    ).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    d["results"] = json.loads(d["results"]) if d["results"] else []
    return d


def clear_flow_runs(user_id, flow_id):
    conn = get_db()
    conn.execute("DELETE FROM flow_runs WHERE user_id=? AND flow_id=?", (user_id, flow_id))
    conn.commit()
    conn.close()


# ── User accounts ────────────────────────────────────────────────────────────

def create_account(username, password_hash, env_salt):
    """Create a user account (with alias = username). Returns user_id."""
    user_id = hashlib.sha256(username.encode()).hexdigest()[:16]
    conn = get_db()
    conn.execute(
        "INSERT OR IGNORE INTO users (id, role, username, password_hash, env_salt) VALUES (?, 'user', ?, ?, ?)",
        (user_id, username, password_hash, env_salt),
    )
    conn.execute(
        "INSERT OR IGNORE INTO user_aliases (user_id, handle) VALUES (?, ?)",
        (user_id, username),
    )
    conn.commit()
    conn.close()
    return user_id


def get_account_by_username(username):
    conn = get_db()
    row = conn.execute(
        "SELECT id, username, password_hash, env_salt, role FROM users WHERE username = ?",
        (username,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_user_env_salt(user_id):
    conn = get_db()
    row = conn.execute("SELECT env_salt FROM users WHERE id = ?", (user_id,)).fetchone()
    conn.close()
    return row["env_salt"] if row else None