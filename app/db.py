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

DEFAULT_D1_ACCOUNT_ID = "94ccb06b5dae99c1455332dfb8f47530"
DEFAULT_D1_DATABASE_ID = "666714b9-e300-4b25-8cd5-c28a9bda3047"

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
    env_active = os.environ.get("CLOUDFLARE_D1_ACTIVE") or os.environ.get("D1_ACTIVE")

    if acc and db_id and token:
        is_active = env_active.lower() in ("1", "true", "yes") if env_active is not None else False
        return {
            "account_id": acc.strip(),
            "database_id": db_id.strip(),
            "api_token": token.strip(),
            "active": is_active,
            "source": "env",
        }

    # 2. Local config file next to DB_PATH
    cfg_file = get_d1_config_path()
    if os.path.isfile(cfg_file):
        try:
            with open(cfg_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                acc = str(data.get("account_id") or "").strip() or DEFAULT_D1_ACCOUNT_ID
                db_id = str(data.get("database_id") or "").strip() or DEFAULT_D1_DATABASE_ID
                token = str(data.get("api_token") or "").strip()
                if token:
                    return {
                        "account_id": acc,
                        "database_id": db_id,
                        "api_token": token,
                        "active": bool(data.get("active", False)),
                        "source": "file",
                    }
        except Exception as e:
            logger.warning("Could not read d1_config.json: %s", e)

    return None


def save_d1_config(account_id: str, database_id: str, api_token: str, active: Optional[bool] = None):
    cfg_file = get_d1_config_path()
    current_active = False
    if os.path.isfile(cfg_file):
        try:
            with open(cfg_file, "r", encoding="utf-8") as f:
                current_active = bool(json.load(f).get("active", False))
        except Exception:
            pass

    data = {
        "account_id": account_id.strip() if account_id and account_id.strip() else DEFAULT_D1_ACCOUNT_ID,
        "database_id": database_id.strip() if database_id and database_id.strip() else DEFAULT_D1_DATABASE_ID,
        "api_token": api_token.strip(),
        "active": current_active if active is None else bool(active),
        "updated_at": datetime.utcnow().isoformat(),
    }
    with open(cfg_file, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def set_d1_active_mode(active: bool):
    cfg_file = get_d1_config_path()
    if not os.path.isfile(cfg_file):
        raise RuntimeError("No Cloudflare D1 configuration found. Please save credentials first.")
    with open(cfg_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    data["active"] = bool(active)
    data["updated_at"] = datetime.utcnow().isoformat()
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
    account_id = account_id.strip() if account_id and account_id.strip() else DEFAULT_D1_ACCOUNT_ID
    database_id = database_id.strip() if database_id and database_id.strip() else DEFAULT_D1_DATABASE_ID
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
    """Get database connection: Cloudflare D1 if configured and active, otherwise local SQLite."""
    d1_cfg = get_d1_config()
    if d1_cfg and d1_cfg.get("active"):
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


def migrate_local_to_d1(exclude_keys=("NTPASS",)) -> dict:
    """Smart-merge all local data from SQLite (curlix.db) to Cloudflare D1.

    Uses natural keys to update existing records or insert new ones without ID collisions:
    - env_vars: matched on (user_id, key)
    - saved_requests: matched on (user_id, name)
    - collections: matched on (user_id, name)
    - flows: matched on flow UUID
    - flow_runs: matched on run UUID
    - users: matched on user UUID
    - history: deduplicated on (user_id, method, url, created_at)
    Records existing in Cloudflare D1 that are not in local are safely preserved.
    """
    d1_cfg = get_d1_config()
    if not d1_cfg:
        raise RuntimeError("Cloudflare D1 credentials are not configured.")

    if not os.path.isfile(DB_PATH):
        raise RuntimeError(f"Local database not found at {DB_PATH}")

    local_conn = sqlite3.connect(DB_PATH)
    local_conn.row_factory = sqlite3.Row
    d1_conn = D1Connection(d1_cfg["account_id"], d1_cfg["database_id"], d1_cfg["api_token"])

    # Ensure tables and indexes exist on D1
    d1_conn.executescript("""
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
            cookies TEXT,
            ai_desc TEXT,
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
            request_cookies TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS env_vars (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            iv TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS collections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            name TEXT NOT NULL,
            request_ids TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS flows (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            name TEXT NOT NULL,
            graph TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS flow_runs (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            flow_id TEXT NOT NULL,
            flow_name TEXT,
            ok INTEGER,
            results TEXT,
            started_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
        CREATE INDEX IF NOT EXISTS idx_saved_requests_user ON saved_requests(user_id);
        CREATE INDEX IF NOT EXISTS idx_history_user ON history(user_id);
        CREATE INDEX IF NOT EXISTS idx_env_vars_user ON env_vars(user_id);
        CREATE INDEX IF NOT EXISTS idx_aliases_handle ON user_aliases(handle);
        CREATE INDEX IF NOT EXISTS idx_flow_runs_flow ON flow_runs(flow_id);
    """)

    report = {}

    # 1. users: match on id
    local_users = local_conn.execute("SELECT id, role, username, password_hash, env_salt, created_at FROM users").fetchall()
    d1_users = {u["id"]: u for u in d1_conn.execute("SELECT id, role, username FROM users").fetchall()}
    users_merged = 0
    for u in local_users:
        if u["id"] in d1_users:
            d1_conn.execute(
                "UPDATE users SET role = ?, username = ?, password_hash = ?, env_salt = ? WHERE id = ?",
                (u["role"], u["username"], u["password_hash"], u["env_salt"], u["id"])
            )
        else:
            d1_conn.execute(
                "INSERT INTO users (id, role, username, password_hash, env_salt, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (u["id"], u["role"], u["username"], u["password_hash"], u["env_salt"], u["created_at"])
            )
        users_merged += 1
    report["users"] = users_merged

    # 2. user_aliases: match on user_id
    local_aliases = local_conn.execute("SELECT user_id, handle FROM user_aliases").fetchall()
    for a in local_aliases:
        d1_conn.execute(
            "INSERT OR REPLACE INTO user_aliases (user_id, handle) VALUES (?, ?)",
            (a["user_id"], a["handle"])
        )
    report["user_aliases"] = len(local_aliases)

    # 3. settings: match on key
    local_settings = local_conn.execute("SELECT key, value FROM settings").fetchall()
    for s in local_settings:
        d1_conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (s["key"], s["value"])
        )
    report["settings"] = len(local_settings)

    # 4. env_vars: SMART MERGE on (user_id, key) — excludes exclude_keys (e.g. NTPASS)
    excluded = list(exclude_keys)
    if excluded:
        placeholders = ",".join("?" for _ in excluded)
        sql_vars = f"SELECT id, user_id, key, value, iv FROM env_vars WHERE key NOT IN ({placeholders})"
        local_vars = local_conn.execute(sql_vars, tuple(excluded)).fetchall()
    else:
        local_vars = local_conn.execute("SELECT id, user_id, key, value, iv FROM env_vars").fetchall()

    d1_vars_map = {(v["user_id"], v["key"]): v["id"] for v in d1_conn.execute("SELECT id, user_id, key FROM env_vars").fetchall()}
    vars_updated = 0
    vars_inserted = 0
    for v in local_vars:
        pair = (v["user_id"], v["key"])
        if pair in d1_vars_map:
            d1_id = d1_vars_map[pair]
            d1_conn.execute(
                "UPDATE env_vars SET value = ?, iv = ? WHERE id = ?",
                (v["value"], v["iv"], d1_id)
            )
            vars_updated += 1
        else:
            d1_conn.execute(
                "INSERT INTO env_vars (user_id, key, value, iv) VALUES (?, ?, ?, ?)",
                (v["user_id"], v["key"], v["value"], v["iv"])
            )
            vars_inserted += 1
    report["env_vars"] = vars_updated + vars_inserted
    report["env_vars_updated"] = vars_updated
    report["env_vars_new"] = vars_inserted

    # 5. saved_requests: SMART MERGE on (user_id, name)
    local_saved = local_conn.execute(
        "SELECT id, user_id, name, method, url, headers, body, tags, created_at, updated_at, cookies, ai_desc FROM saved_requests"
    ).fetchall()
    d1_reqs_map = {(r["user_id"], r["name"]): r["id"] for r in d1_conn.execute("SELECT id, user_id, name FROM saved_requests").fetchall()}
    reqs_updated = 0
    reqs_inserted = 0
    for r in local_saved:
        pair = (r["user_id"], r["name"])
        if pair in d1_reqs_map:
            d1_id = d1_reqs_map[pair]
            d1_conn.execute(
                "UPDATE saved_requests SET method = ?, url = ?, headers = ?, body = ?, tags = ?, updated_at = ?, cookies = ?, ai_desc = ? WHERE id = ?",
                (r["method"], r["url"], r["headers"], r["body"], r["tags"], r["updated_at"], r["cookies"], r["ai_desc"], d1_id)
            )
            reqs_updated += 1
        else:
            d1_conn.execute(
                "INSERT INTO saved_requests (user_id, name, method, url, headers, body, tags, created_at, updated_at, cookies, ai_desc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (r["user_id"], r["name"], r["method"], r["url"], r["headers"], r["body"], r["tags"], r["created_at"], r["updated_at"], r["cookies"], r["ai_desc"])
            )
            reqs_inserted += 1
    report["saved_requests"] = reqs_updated + reqs_inserted
    report["saved_requests_updated"] = reqs_updated
    report["saved_requests_new"] = reqs_inserted

    # 6. collections: SMART MERGE on (user_id, name)
    local_cols = local_conn.execute("SELECT id, user_id, name, request_ids, created_at FROM collections").fetchall()
    d1_cols_map = {(c["user_id"], c["name"]): c["id"] for c in d1_conn.execute("SELECT id, user_id, name FROM collections").fetchall()}
    for c in local_cols:
        pair = (c["user_id"], c["name"])
        if pair in d1_cols_map:
            d1_id = d1_cols_map[pair]
            d1_conn.execute("UPDATE collections SET request_ids = ? WHERE id = ?", (c["request_ids"], d1_id))
        else:
            d1_conn.execute(
                "INSERT INTO collections (user_id, name, request_ids, created_at) VALUES (?, ?, ?, ?)",
                (c["user_id"], c["name"], c["request_ids"], c["created_at"])
            )
    report["collections"] = len(local_cols)

    # 7. flows: SMART MERGE on UUID id
    local_flows = local_conn.execute("SELECT id, user_id, name, graph, created_at, updated_at FROM flows").fetchall()
    d1_flows_set = {f["id"] for f in d1_conn.execute("SELECT id FROM flows").fetchall()}
    flows_updated = 0
    flows_inserted = 0
    for f in local_flows:
        if f["id"] in d1_flows_set:
            d1_conn.execute(
                "UPDATE flows SET name = ?, graph = ?, updated_at = ? WHERE id = ?",
                (f["name"], f["graph"], f["updated_at"], f["id"])
            )
            flows_updated += 1
        else:
            d1_conn.execute(
                "INSERT INTO flows (id, user_id, name, graph, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (f["id"], f["user_id"], f["name"], f["graph"], f["created_at"], f["updated_at"])
            )
            flows_inserted += 1
    report["flows"] = flows_updated + flows_inserted
    report["flows_updated"] = flows_updated
    report["flows_new"] = flows_inserted

    # 8. flow_runs: SMART MERGE on UUID id
    local_runs = local_conn.execute("SELECT id, user_id, flow_id, flow_name, ok, results, started_at FROM flow_runs").fetchall()
    d1_runs_set = {r["id"] for r in d1_conn.execute("SELECT id FROM flow_runs").fetchall()}
    runs_added = 0
    for fr in local_runs:
        if fr["id"] not in d1_runs_set:
            d1_conn.execute(
                "INSERT INTO flow_runs (id, user_id, flow_id, flow_name, ok, results, started_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (fr["id"], fr["user_id"], fr["flow_id"], fr["flow_name"], fr["ok"], fr["results"], fr["started_at"])
            )
            runs_added += 1
    report["flow_runs"] = len(local_runs)
    report["flow_runs_new"] = runs_added

    # 9. history: DEDUPLICATE on (user_id, method, url, created_at)
    local_hist = local_conn.execute(
        "SELECT id, user_id, name, method, url, request_headers, request_body, response_status, response_headers, response_body, created_at, request_cookies FROM history ORDER BY id ASC"
    ).fetchall()
    d1_hist_set = {(h["user_id"], h["method"], h["url"], h["created_at"]) for h in d1_conn.execute("SELECT user_id, method, url, created_at FROM history ORDER BY id DESC LIMIT 500").fetchall()}
    hist_added = 0
    for h in local_hist:
        sig = (h["user_id"], h["method"], h["url"], h["created_at"])
        if sig not in d1_hist_set:
            d1_conn.execute(
                "INSERT INTO history (user_id, name, method, url, request_headers, request_body, response_status, response_headers, response_body, created_at, request_cookies) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (h["user_id"], h["name"], h["method"], h["url"], h["request_headers"], h["request_body"], h["response_status"], h["response_headers"], h["response_body"], h["created_at"], h["request_cookies"])
            )
            d1_hist_set.add(sig)
            hist_added += 1
    report["history"] = len(local_hist)
    report["history_new"] = hist_added

    local_conn.close()
    return report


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