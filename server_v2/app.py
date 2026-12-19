# -*- coding: utf-8 -*-
"""Flask application factory cho sever-cubase v2 (thay thế server cũ & Web Admin Dashboard)."""
from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from datetime import timedelta

from flask import Flask, jsonify, request
from werkzeug.middleware.proxy_fix import ProxyFix

from .admin_api import create_admin_api_blueprint
from .admin_ui import create_admin_ui_blueprint
from .backup_service import start_backup_scheduler
from .config import ServerConfig
from .db import Database
from .legacy_api import create_legacy_blueprint
from .lps_sync import LpsAccountChecker
from .v2_api import create_v2_blueprint

log = logging.getLogger(__name__)

# Rate limit nhẹ cho API công khai (60 req / 60s mỗi IP)
PUBLIC_RATE_LIMIT = 120
PUBLIC_RATE_WINDOW = 60


def create_app(config: ServerConfig | None = None) -> Flask:
    cfg = config or ServerConfig()
    db = Database(cfg.db_path)
    db.init_schema(cfg)

    if cfg.generated_admin_password:
        log.warning(
            "=== TAI KHOAN ADMIN KHOI TAO LAN DAU === username=%s | password=%s (Dat ADMIN_PASSWORD trong .env de co dinh)",
            cfg.admin_username,
            cfg.generated_admin_password,
        )
        print(
            f"[SERVER-V2] Admin khoi tao lan dau -> username: {cfg.admin_username} | password: {cfg.generated_admin_password}"
        )

    app = Flask(__name__)
    # Nhận đúng scheme HTTPS, host và IP gốc khi chạy sau reverse proxy Nginx của CapRover
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.secret_key = cfg.secret_key
    app.config["MAX_CONTENT_LENGTH"] = cfg.max_content_length
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = cfg.cookie_secure
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=12)

    account_checker = LpsAccountChecker(cfg)
    app.extensions["server_v2_db"] = db
    app.extensions["server_v2_config"] = cfg
    app.extensions["server_v2_lps_checker"] = account_checker

    # Rate limiter cho các endpoint công khai (không chặn /admin và /healthz)
    hits: dict[str, deque[float]] = defaultdict(deque)

    @app.before_request
    def _rate_limit():
        if request.path.startswith("/admin") or request.path == "/healthz":
            return None
        ip = (request.headers.get("X-Real-IP") or request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()
        now_m = time.monotonic()
        q = hits[ip]
        while q and now_m - q[0] > PUBLIC_RATE_WINDOW:
            q.popleft()
        if len(q) >= PUBLIC_RATE_LIMIT:
            return jsonify({"ok": False, "valid": False, "message": "Quá nhiều yêu cầu, vui lòng thử lại sau"}), 429
        q.append(now_m)
        return None

    @app.after_request
    def _security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp

    app.register_blueprint(create_legacy_blueprint(db, account_checker))
    app.register_blueprint(create_v2_blueprint(db, account_checker))
    app.register_blueprint(create_admin_api_blueprint(db, cfg, account_checker))
    app.register_blueprint(create_admin_ui_blueprint())

    if cfg.enable_scheduler:
        app.extensions["backup_scheduler_stop"] = start_backup_scheduler(db, cfg)

    return app
