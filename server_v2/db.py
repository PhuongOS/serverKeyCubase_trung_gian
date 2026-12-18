# -*- coding: utf-8 -*-
"""Lớp truy cập SQLite (WAL mode) cho sever-cubase v2."""
from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

from werkzeug.security import generate_password_hash

from .config import DEFAULT_LPS_CUBASE_MAPPING, DEFAULT_LPS_REGISTRATION_POLICY, ServerConfig
from .license_logic import fmt_vn, now_vn

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS licenses (
    license_key TEXT PRIMARY KEY,
    source_type TEXT NOT NULL DEFAULT 'LEGACY_IMPORT',
    software_type TEXT NOT NULL DEFAULT 'Cubase PR',
    created_by TEXT DEFAULT 'admin',
    created_at TEXT,

    customer_name TEXT DEFAULT '',
    email TEXT,
    email_verified INTEGER NOT NULL DEFAULT 0,
    password_plaintext TEXT,
    password_hash TEXT,
    auth_mode TEXT NOT NULL DEFAULT 'KEY_ONLY',

    activated INTEGER NOT NULL DEFAULT 0,
    activated_at TEXT,
    duration TEXT DEFAULT 'Vĩnh viễn',
    expires_at TEXT,
    is_base_perpetual INTEGER NOT NULL DEFAULT 0,

    is_pro INTEGER NOT NULL DEFAULT 0,
    pro_duration TEXT,
    pro_expires_at TEXT,
    is_pro_perpetual INTEGER NOT NULL DEFAULT 0,
    pro_downgrade_at TEXT,
    pro_expired INTEGER NOT NULL DEFAULT 0,
    pro_expired_at TEXT,
    revoked INTEGER NOT NULL DEFAULT 0,

    legacy_machine_id TEXT,
    legacy_hardware_id TEXT,
    legacy_hardware_info_json TEXT,
    legacy_status TEXT,

    lps_fingerprint TEXT,
    lps_hwid_hash TEXT,
    lps_hardware_info_json TEXT,
    lps_motherboard_uuid TEXT,
    lps_device_name TEXT,
    lps_platform TEXT,
    lps_arch TEXT,
    lps_is_vm INTEGER,
    lps_vm_vendor TEXT,
    lps_device_updated_at TEXT,

    last_seen_at TEXT,
    last_app_version TEXT,
    last_ip TEXT,
    profile_updated_at TEXT,

    lps_user_id TEXT,
    lps_license_id TEXT,
    lps_license_key TEXT,
    lps_license_pro_old TEXT,
    lps_tier TEXT,
    lps_sync_status TEXT NOT NULL DEFAULT 'PENDING_EMAIL',
    lps_synced_at TEXT,
    lps_downgraded_at TEXT,
    lps_sync_error TEXT,
    skip_lps_registration INTEGER NOT NULL DEFAULT 0,

    notes TEXT DEFAULT '',
    raw_legacy_json TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_licenses_email ON licenses(email);
CREATE INDEX IF NOT EXISTS idx_licenses_sync_status ON licenses(lps_sync_status);
CREATE INDEX IF NOT EXISTS idx_licenses_lps_hwid ON licenses(lps_hwid_hash);
CREATE INDEX IF NOT EXISTS idx_licenses_legacy_mid ON licenses(legacy_machine_id);
CREATE INDEX IF NOT EXISTS idx_licenses_legacy_hwid ON licenses(legacy_hardware_id);

CREATE TABLE IF NOT EXISTS import_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    mode TEXT NOT NULL,
    total_scanned INTEGER NOT NULL DEFAULT 0,
    inserted_count INTEGER NOT NULL DEFAULT 0,
    updated_count INTEGER NOT NULL DEFAULT 0,
    duplicate_skipped INTEGER NOT NULL DEFAULT 0,
    other_product_skipped INTEGER NOT NULL DEFAULT 0,
    warning_count INTEGER NOT NULL DEFAULT 0,
    details_json TEXT,
    actor TEXT DEFAULT 'admin',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target_key TEXT,
    ip_address TEXT,
    details_json TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_target ON audit_logs(target_key);

CREATE TABLE IF NOT EXISTS admin_users (
    username TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'ADMIN',
    created_at TEXT NOT NULL,
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

DEFAULT_SETTINGS: dict[str, Any] = {
    "lps_mapping": DEFAULT_LPS_CUBASE_MAPPING,
    "lps_registration_policy": DEFAULT_LPS_REGISTRATION_POLICY,
    "direct_register_policy": {
        "default_base_duration": "Vĩnh viễn",
        "default_pro_trial_days": 0,
        "require_lps_verified": False,
    },
    "backup_policy": {
        "daily_enabled": True,
        "hour_vn": 3,
        "retention_days": 30,
        "include_passwords_in_daily": False,
    },
}


class Database:
    """Quản lý kết nối SQLite WAL an toàn cho đa luồng / Gunicorn."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def readonly(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    def init_schema(self, config: ServerConfig) -> None:
        now_s = fmt_vn(now_vn())
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)
            # Tự động nâng cấp cột mới cho DB SQLite cũ mà không mất dữ liệu
            existing_cols = {r["name"] for r in conn.execute("PRAGMA table_info(licenses)").fetchall()}
            if "skip_lps_registration" not in existing_cols:
                conn.execute("ALTER TABLE licenses ADD COLUMN skip_lps_registration INTEGER NOT NULL DEFAULT 0")
            for k, val in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO app_settings(key, value_json, updated_at) VALUES (?, ?, ?)",
                    (k, json.dumps(val, ensure_ascii=False), now_s),
                )
            # Tạo tài khoản admin mặc định nếu chưa có
            row = conn.execute("SELECT COUNT(*) AS c FROM admin_users").fetchone()
            if row["c"] == 0:
                pwd = config.admin_password
                if not pwd:
                    pwd = secrets.token_urlsafe(12)
                    config.generated_admin_password = pwd
                conn.execute(
                    "INSERT INTO admin_users(username, password_hash, role, created_at) VALUES (?, ?, 'ADMIN', ?)",
                    (config.admin_username, generate_password_hash(pwd), now_s),
                )

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self.readonly() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return default
            try:
                return json.loads(row["value_json"])
            except ValueError:
                return default

    def set_setting(self, key: str, value: Any) -> None:
        now_s = fmt_vn(now_vn())
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO app_settings(key, value_json, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), now_s),
            )

    def log_audit(
        self,
        actor: str,
        action: str,
        target_key: str | None = None,
        ip_address: str | None = None,
        details: dict[str, Any] | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        now_s = fmt_vn(now_vn())
        payload = json.dumps(details, ensure_ascii=False) if details is not None else None
        if conn is not None:
            conn.execute(
                "INSERT INTO audit_logs(actor, action, target_key, ip_address, details_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (actor, action, target_key, ip_address, payload, now_s),
            )
            return
        with self.transaction() as c:
            c.execute(
                "INSERT INTO audit_logs(actor, action, target_key, ip_address, details_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (actor, action, target_key, ip_address, payload, now_s),
            )


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None
