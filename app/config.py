"""App configuration: FastAPI instance, DB init, default admin bootstrap, logging."""
import logging
import os
import sys
import time
import warnings
from logging.handlers import RotatingFileHandler

import urllib3
from urllib3.exceptions import InsecureRequestWarning
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from .db import init_db, get_settings, save_settings

# ── Suppress InsecureRequestWarning & noisy connection open/closed logs ───────
urllib3.disable_warnings(InsecureRequestWarning)
warnings.filterwarnings("ignore", category=InsecureRequestWarning)
logging.getLogger("websockets").setLevel(logging.WARNING)
logging.getLogger("websockets.server").setLevel(logging.WARNING)
logging.getLogger("websockets.protocol").setLevel(logging.WARNING)

# ── Detailed Logging Setup (Console + Rotating File) ─────────────────────────
LOG_FILE = os.environ.get("CURLIX_LOG_FILE", "curlix.log")
LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)

# Formatter
formatter = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)

# Ensure console handler with our format exists
if not any(not isinstance(h, RotatingFileHandler) for h in root_logger.handlers):
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)
else:
    for h in root_logger.handlers:
        h.setFormatter(formatter)

# Ensure rotating file handler (10MB max, 3 backups, UTF-8)
if not any(isinstance(h, RotatingFileHandler) for h in root_logger.handlers):
    file_handler = RotatingFileHandler(LOG_FILE, maxBytes=10 * 1024 * 1024, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

logger = logging.getLogger("curlix.config")


def create_app() -> FastAPI:
    """App factory: init DB, bootstrap default admin, configure CORS, and logging middleware."""
    app = FastAPI()

    init_db()

    # Auto-create default admin on first run
    settings = get_settings()
    admin = settings.get("admin")
    if not admin:
        import hashlib, secrets
        salt = secrets.token_hex(16)
        pw_hash = f"{salt}${hashlib.sha256((salt + 'admin').encode()).hexdigest()}"
        settings["admin"] = {"username": "admin", "password_hash": pw_hash}
        save_settings(settings)
        logger.info("Created default admin user")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Detailed HTTP request duration and status logging
    http_logger = logging.getLogger("curlix.http")

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        path = request.url.path
        start_time = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - start_time) * 1000

        # Only log API endpoints to avoid static file asset spam
        if path.startswith("/api/"):
            client_ip = request.client.host if request.client else "unknown"
            query = f"?{request.url.query}" if request.url.query else ""
            http_logger.info(
                "%s %s%s -> %d (%.1fms, client: %s)",
                request.method, path, query, response.status_code, elapsed_ms, client_ip
            )
        return response

    return app
