# -*- coding: utf-8 -*-
"""Lớp truy cập SQLite (WAL mode) cho sever-cubase v2."""
from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

from werkzeug.security import generate_password_hash

from .config import (
    DEFAULT_LPS_CUBASE_MAPPING,
    DEFAULT_LPS_REGISTRATION_POLICY,
    DEFAULT_LPS_STUDIO_ONE_MAPPING,
    ServerConfig,
)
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
    require_lps_registration INTEGER NOT NULL DEFAULT 0,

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

CREATE TABLE IF NOT EXISTS license_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    license_key TEXT NOT NULL,
    event_type TEXT NOT NULL,
    event_month TEXT NOT NULL,
    customer_name TEXT DEFAULT '',
    email TEXT,
    source_type TEXT DEFAULT '',
    package_label TEXT DEFAULT '',
    days_added INTEGER DEFAULT 0,
    old_pro_expires_at TEXT,
    new_pro_expires_at TEXT,
    amount_vnd INTEGER DEFAULT 0,
    note TEXT DEFAULT '',
    actor TEXT DEFAULT 'admin',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tx_key ON license_transactions(license_key);
CREATE INDEX IF NOT EXISTS idx_tx_type_month ON license_transactions(event_type, event_month);
CREATE INDEX IF NOT EXISTS idx_tx_created ON license_transactions(created_at DESC);
"""

DEFAULT_SETTINGS: dict[str, Any] = {
    "lps_mapping": DEFAULT_LPS_CUBASE_MAPPING,
    "lps_mapping_s1": DEFAULT_LPS_STUDIO_ONE_MAPPING,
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
            if "require_lps_registration" not in existing_cols:
                conn.execute("ALTER TABLE licenses ADD COLUMN require_lps_registration INTEGER NOT NULL DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_licenses_req_reg ON licenses(require_lps_registration)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_licenses_software_type ON licenses(software_type)")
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
            # Backfill idempotent bảng license_transactions cho các key và lịch sử gia hạn cũ
            self._backfill_transactions_locked(conn, now_s)

    def _backfill_transactions_locked(self, conn: sqlite3.Connection, now_s: str) -> None:
        # 1) Đảm bảo mọi key đang tồn tại đều có ít nhất 1 giao dịch NEW_PURCHASE (idempotent)
        missing_rows = conn.execute(
            """
            SELECT l.license_key, l.created_at, l.updated_at, l.customer_name, l.email,
                   l.source_type, l.duration, l.is_pro, l.pro_duration, l.pro_expires_at, l.created_by
            FROM licenses l
            WHERE NOT EXISTS (
                SELECT 1 FROM license_transactions t
                WHERE t.license_key = l.license_key AND t.event_type = 'NEW_PURCHASE'
            )
            """
        ).fetchall()
        for r in missing_rows:
            ts = (r["created_at"] or r["updated_at"] or now_s).strip()
            event_month = ts[:7] if len(ts) >= 7 and ts[4] == "-" else now_s[:7]
            is_pro = bool(r["is_pro"])
            pkg = (r["pro_duration"] or "Pro") if is_pro else (r["duration"] or "Vĩnh viễn")
            conn.execute(
                """
                INSERT INTO license_transactions(
                    license_key, event_type, event_month, customer_name, email,
                    source_type, package_label, days_added, old_pro_expires_at,
                    new_pro_expires_at, amount_vnd, note, actor, created_at
                ) VALUES (?, 'NEW_PURCHASE', ?, ?, ?, ?, ?, 0, NULL, ?, 0, ?, ?, ?)
                """,
                (
                    r["license_key"],
                    event_month,
                    r["customer_name"] or "",
                    r["email"] or None,
                    r["source_type"] or "",
                    pkg,
                    r["pro_expires_at"] if is_pro else None,
                    "Backfill từ dữ liệu key hiện có",
                    r["created_by"] or "admin",
                    ts,
                ),
            )

        # 2) Một lần duy nhất: backfill các lần cộng ngày Pro cũ từ audit_logs
        flag = conn.execute(
            "SELECT value_json FROM app_settings WHERE key = 'tx_audit_backfill_v1_done'"
        ).fetchone()
        if flag is None:
            audit_rows = conn.execute(
                """
                SELECT actor, target_key, details_json, created_at
                FROM audit_logs
                WHERE action = 'ADMIN_UPDATE_LICENSE'
                  AND target_key IS NOT NULL
                  AND details_json LIKE '%pro_add_days:%'
                ORDER BY created_at ASC
                """
            ).fetchall()
            for ar in audit_rows:
                try:
                    details = json.loads(ar["details_json"] or "{}")
                except ValueError:
                    continue
                changes = details.get("changed_fields") or details.get("changes") or []
                days_added = 0
                for ch in changes:
                    if isinstance(ch, str) and ch.startswith("pro_add_days:"):
                        try:
                            days_added = int(ch.split(":", 1)[1].strip())
                        except ValueError:
                            days_added = 0
                        break
                if days_added <= 0:
                    continue
                ts = (ar["created_at"] or now_s).strip()
                event_month = ts[:7] if len(ts) >= 7 and ts[4] == "-" else now_s[:7]
                key = ar["target_key"]
                exists = conn.execute(
                    """
                    SELECT 1 FROM license_transactions
                    WHERE license_key = ? AND event_type = 'PRO_RENEWAL' AND created_at = ?
                    LIMIT 1
                    """,
                    (key, ts),
                ).fetchone()
                if exists:
                    continue
                lic = conn.execute(
                    "SELECT customer_name, email, source_type, pro_expires_at FROM licenses WHERE license_key = ?",
                    (key,),
                ).fetchone()
                conn.execute(
                    """
                    INSERT INTO license_transactions(
                        license_key, event_type, event_month, customer_name, email,
                        source_type, package_label, days_added, old_pro_expires_at,
                        new_pro_expires_at, amount_vnd, note, actor, created_at
                    ) VALUES (?, 'PRO_RENEWAL', ?, ?, ?, ?, ?, ?, NULL, ?, 0, ?, ?, ?)
                    """,
                    (
                        key,
                        event_month,
                        (lic["customer_name"] if lic else "") or "",
                        (lic["email"] if lic else None),
                        (lic["source_type"] if lic else "") or "",
                        f"+{days_added} ngày",
                        days_added,
                        (lic["pro_expires_at"] if lic else None),
                        "Backfill từ audit_logs (pro_add_days)",
                        ar["actor"] or "admin",
                        ts,
                    ),
                )
            conn.execute(
                """
                INSERT INTO app_settings(key, value_json, updated_at) VALUES ('tx_audit_backfill_v1_done', 'true', ?)
                ON CONFLICT(key) DO UPDATE SET value_json = 'true', updated_at = excluded.updated_at
                """,
                (now_s,),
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

    def record_transaction(
        self,
        *,
        license_key: str,
        event_type: str,
        customer_name: str = "",
        email: str | None = None,
        source_type: str = "",
        package_label: str = "",
        days_added: int = 0,
        old_pro_expires_at: str | None = None,
        new_pro_expires_at: str | None = None,
        amount_vnd: int = 0,
        note: str = "",
        actor: str = "admin",
        created_at: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        ts = (created_at or fmt_vn(now_vn())).strip()
        event_month = ts[:7] if len(ts) >= 7 and ts[4] == "-" else fmt_vn(now_vn())[:7]
        params = (
            license_key,
            event_type,
            event_month,
            customer_name or "",
            email or None,
            source_type or "",
            package_label or "",
            int(days_added or 0),
            old_pro_expires_at,
            new_pro_expires_at,
            max(0, int(amount_vnd or 0)),
            note or "",
            actor or "admin",
            ts,
        )
        sql = """
            INSERT INTO license_transactions(
                license_key, event_type, event_month, customer_name, email,
                source_type, package_label, days_added, old_pro_expires_at,
                new_pro_expires_at, amount_vnd, note, actor, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        if conn is not None:
            cur = conn.execute(sql, params)
            return int(cur.lastrowid or 0)
        with self.transaction() as c:
            cur = c.execute(sql, params)
            return int(cur.lastrowid or 0)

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
