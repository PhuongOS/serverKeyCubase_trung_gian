# -*- coding: utf-8 -*-
"""Dịch vụ sao lưu JSON tự động hằng ngày & sao lưu theo yêu cầu cho sever-cubase v2."""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime
from typing import Any

from .config import ServerConfig
from .db import Database
from .license_logic import evaluate_entitlement, fmt_vn, now_vn

log = logging.getLogger(__name__)


def build_backup_payload(
    db: Database,
    *,
    include_passwords: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or now_vn()
    with db.readonly() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM licenses ORDER BY license_key ASC").fetchall()]
        settings = {
            r["key"]: json.loads(r["value_json"])
            for r in conn.execute("SELECT key, value_json FROM app_settings").fetchall()
        }

    exported_rows: list[dict[str, Any]] = []
    for r in rows:
        ent = evaluate_entitlement(r, now=now)
        item = dict(r)
        item["pro_days_remaining"] = ent["pro_days_remaining"]
        item["has_password"] = bool(item.get("password_plaintext") or item.get("password_hash"))
        if not include_passwords:
            item.pop("password_plaintext", None)
            item.pop("password_hash", None)
        exported_rows.append(item)

    return {
        "schema_version": 2,
        "exported_at": fmt_vn(now),
        "server_timezone": "UTC+7",
        "include_passwords": include_passwords,
        "total_licenses": len(exported_rows),
        "settings": settings,
        "licenses": exported_rows,
    }


def create_json_backup(
    db: Database,
    backup_dir: str,
    *,
    include_passwords: bool = False,
    filename: str | None = None,
    prefix: str = "manual",
    actor: str = "admin",
    ip_address: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or now_vn()
    os.makedirs(backup_dir, exist_ok=True)
    if not filename:
        filename = f"{prefix}_{now:%Y%m%d_%H%M%S}.json"
    safe_name = os.path.basename(filename)
    full_path = os.path.join(backup_dir, safe_name)
    tmp_path = full_path + ".tmp"

    payload = build_backup_payload(db, include_passwords=include_passwords, now=now)
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, full_path)

    size_bytes = os.path.getsize(full_path)
    db.log_audit(
        actor=actor,
        action="BACKUP_CREATED",
        ip_address=ip_address,
        details={
            "filename": safe_name,
            "total_licenses": payload["total_licenses"],
            "include_passwords": include_passwords,
            "size_bytes": size_bytes,
        },
    )
    return {
        "filename": safe_name,
        "path": full_path,
        "size_bytes": size_bytes,
        "total_licenses": payload["total_licenses"],
        "include_passwords": include_passwords,
        "created_at": payload["exported_at"],
    }


def list_backups(backup_dir: str) -> list[dict[str, Any]]:
    if not os.path.isdir(backup_dir):
        return []
    items: list[dict[str, Any]] = []
    for name in os.listdir(backup_dir):
        if not name.endswith(".json"):
            continue
        full = os.path.join(backup_dir, name)
        if not os.path.isfile(full):
            continue
        st = os.stat(full)
        mtime = datetime.fromtimestamp(st.st_mtime).astimezone(now_vn().tzinfo)
        items.append(
            {
                "filename": name,
                "kind": "daily" if name.startswith("daily_") else "manual",
                "size_bytes": st.st_size,
                "modified_at": fmt_vn(mtime),
            }
        )
    items.sort(key=lambda x: x["modified_at"], reverse=True)
    return items


def rotate_daily_backups(backup_dir: str, retention_days: int = 30) -> int:
    if not os.path.isdir(backup_dir) or retention_days <= 0:
        return 0
    dailies = sorted(
        f for f in os.listdir(backup_dir) if f.startswith("daily_") and f.endswith(".json")
    )
    removed = 0
    while len(dailies) > retention_days:
        oldest = dailies.pop(0)
        try:
            os.remove(os.path.join(backup_dir, oldest))
            removed += 1
        except OSError:
            pass
    return removed


def ensure_daily_backup(db: Database, config: ServerConfig, now: datetime | None = None) -> dict[str, Any] | None:
    """Chạy backup JSON hằng ngày (an toàn đa worker nhờ tệp đích cố định theo ngày + khóa DB)."""
    now = now or now_vn()
    policy = db.get_setting("backup_policy") or {}
    if not policy.get("daily_enabled", True):
        return None
    hour_vn = int(policy.get("hour_vn", config.backup_hour_vn))
    retention = int(policy.get("retention_days", config.backup_retention_days))
    include_pwd = bool(policy.get("include_passwords_in_daily", config.backup_include_passwords))

    today = now.strftime("%Y%m%d")
    filename = f"daily_{today}.json"
    full_path = os.path.join(config.backup_dir, filename)
    if os.path.exists(full_path):
        return None
    if now.hour < hour_vn:
        return None

    # Kiểm tra & đánh dấu ngày backup trong DB để tránh chạy chồng
    last_date = db.get_setting("last_daily_backup_date")
    if last_date == today and os.path.exists(full_path):
        return None

    info = create_json_backup(
        db,
        config.backup_dir,
        include_passwords=include_pwd,
        filename=filename,
        prefix="daily",
        actor="scheduler",
        now=now,
    )
    db.set_setting("last_daily_backup_date", today)
    rotate_daily_backups(config.backup_dir, retention_days=retention)
    return info


def start_backup_scheduler(db: Database, config: ServerConfig) -> threading.Event:
    """Khởi chạy luồng nền kiểm tra lịch sao lưu JSON hằng ngày mỗi 10 phút."""
    stop_event = threading.Event()

    def _loop() -> None:
        while not stop_event.is_set():
            try:
                ensure_daily_backup(db, config)
            except Exception as exc:  # pragma: no cover
                log.warning("Loi lich backup hang ngay: %s", exc)
            stop_event.wait(600)

    t = threading.Thread(target=_loop, name="DailyJsonBackupThread", daemon=True)
    t.start()
    return stop_event
