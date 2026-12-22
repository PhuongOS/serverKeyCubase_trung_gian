# -*- coding: utf-8 -*-
"""Import database backup JSON (Firebase RTDB export hoặc danh sách phẳng) — chống trùng, không ghi đè."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from typing import Any

from .config import (
    STUDIO_ONE_KEY_PREFIX,
    STUDIO_ONE_SOFTWARE_TYPE,
    SUPPORTED_PRODUCTS,
    TARGET_SOFTWARE_TYPE,
)
from .db import Database
from .license_logic import (
    evaluate_entitlement,
    fmt_vn,
    normalize_email,
    normalize_key,
    now_vn,
)

# Các trường gốc có thể được điền bổ sung ở chế độ fill_missing (tuyệt đối KHÔNG đụng email/password/LPS)
SAFE_LEGACY_BACKFILL_FIELDS = (
    "customer_name",
    "created_at",
    "created_by",
    "activated_at",
    "duration",
    "expires_at",
    "pro_duration",
    "pro_expires_at",
    "legacy_machine_id",
    "legacy_hardware_id",
    "legacy_hardware_info_json",
    "legacy_status",
)


def extract_records_from_json(raw_data: Any) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Tách danh sách bản ghi key từ file export Firebase RTDB hoặc JSON phẳng.

    Hỗ trợ:
      1. Export Firebase RTDB chuẩn: `{"active": {"admin": {"id": {...}}}, "active_s1": ..., "active_reaper": ...}`
      2. Export dạng backup của server_v2: `{"licenses": [{...}, ...]}`
      3. Danh sách phẳng: `[{...}, ...]`
    """
    records: list[dict[str, Any]] = []
    branch_counts: Counter[str] = Counter()

    if isinstance(raw_data, list):
        for item in raw_data:
            if isinstance(item, dict) and (item.get("key") or item.get("license_key")):
                records.append({"_branch": "flat", "_creator": item.get("created_by") or "import", **item})
                branch_counts["flat"] += 1
        return records, dict(branch_counts)

    if not isinstance(raw_data, dict):
        raise ValueError("File JSON không đúng cấu trúc (cần Object hoặc Array)")

    # Định dạng backup của chính server_v2
    if isinstance(raw_data.get("licenses"), list):
        for item in raw_data["licenses"]:
            if isinstance(item, dict) and (item.get("license_key") or item.get("key")):
                records.append({"_branch": "v2_backup", "_creator": item.get("created_by") or "import", **item})
                branch_counts["v2_backup"] += 1
        return records, dict(branch_counts)

    # Định dạng export Firebase RTDB (pls-key)
    for branch in ("active", "active_s1", "active_reaper"):
        branch_data = raw_data.get(branch)
        if not isinstance(branch_data, dict):
            continue
        for creator, items in branch_data.items():
            if not isinstance(items, dict):
                continue
            for item_id, rec in items.items():
                if isinstance(rec, dict) and rec.get("key"):
                    records.append({"_branch": branch, "_creator": creator, "_legacy_id": item_id, **rec})
                    branch_counts[branch] += 1

    return records, dict(branch_counts)


def _record_to_db_fields(rec: dict[str, Any], now: datetime) -> tuple[dict[str, Any], list[str]]:
    """Chuyển 1 bản ghi JSON nguồn sang bản ghi chuẩn hóa của bảng `licenses`."""
    warnings: list[str] = []
    key = normalize_key(rec.get("license_key") or rec.get("key"))
    branch = rec.get("_branch", "")
    raw_sw = str(rec.get("software_type") or "").strip()
    if branch == "active_s1" or key.startswith(STUDIO_ONE_KEY_PREFIX):
        software_type = STUDIO_ONE_SOFTWARE_TYPE
    else:
        software_type = raw_sw or TARGET_SOFTWARE_TYPE

    hw_info = rec.get("hardware_info")
    if isinstance(hw_info, (dict, list)):
        hw_info_json = json.dumps(hw_info, ensure_ascii=False)
    elif isinstance(hw_info, str) and hw_info.strip():
        hw_info_json = hw_info.strip()
    else:
        hw_info_json = rec.get("legacy_hardware_info_json")

    eval_input = {
        "activated": bool(rec.get("activated")),
        "activated_at": rec.get("activated_at"),
        "duration": rec.get("duration"),
        "expires_at": rec.get("expires_at"),
        "is_base_perpetual": bool(rec.get("is_base_perpetual")),
        "is_pro": bool(rec.get("is_pro")),
        "pro_duration": rec.get("pro_duration"),
        "pro_expires_at": rec.get("pro_expires_at"),
        "is_pro_perpetual": bool(rec.get("is_pro_perpetual")),
    }
    ent = evaluate_entitlement(eval_input, now=now)
    if ent["warning"]:
        warnings.append(ent["warning"])

    # Nếu key chưa kích hoạt thiếu expires_at nhưng duration = "Vĩnh viễn", đánh dấu rõ cảnh báo nhẹ
    if not rec.get("expires_at") and not rec.get("activated"):
        warnings.append(f"Key chưa kích hoạt, thiếu expires_at (duration={rec.get('duration')})")

    email = normalize_email(rec.get("email")) or None
    sync_status = rec.get("lps_sync_status")
    if not sync_status:
        if ent["lps_action"] == "BO":
            sync_status = "EXPIRED_SKIP"
        elif email:
            sync_status = "READY_TO_SYNC"
        else:
            sync_status = "PENDING_EMAIL"

    raw_clean = {k: v for k, v in rec.items() if not k.startswith("_")}
    db_row = {
        "license_key": key,
        "source_type": rec.get("source_type") or "LEGACY_IMPORT",
        "software_type": software_type,
        "created_by": str(rec.get("created_by") or rec.get("_creator") or "admin"),
        "created_at": rec.get("created_at"),
        "customer_name": str(rec.get("customer_name") or "").strip(),
        "email": email,
        "email_verified": 1 if rec.get("email_verified") else 0,
        "password_plaintext": rec.get("password_plaintext") or None,
        "password_hash": rec.get("password_hash") or None,
        "auth_mode": rec.get("auth_mode") or ("KEY_WITH_EMAIL" if email else "KEY_ONLY"),
        "activated": 1 if rec.get("activated") else 0,
        "activated_at": rec.get("activated_at"),
        "duration": rec.get("duration") or "Vĩnh viễn",
        "expires_at": rec.get("expires_at"),
        "is_base_perpetual": 1 if ent["base_perpetual"] else 0,
        "is_pro": 1 if ent["is_pro_active"] else 0,
        "pro_duration": rec.get("pro_duration"),
        "pro_expires_at": rec.get("pro_expires_at"),
        "is_pro_perpetual": 1 if ent["is_pro_perpetual"] else 0,
        "pro_downgrade_at": ent["pro_downgrade_at"],
        "pro_expired": 1 if (rec.get("pro_expired") or ent["pro_status"] == "EXPIRED") else 0,
        "pro_expired_at": rec.get("pro_expired_at"),
        "revoked": 1 if rec.get("revoked") else 0,
        "legacy_machine_id": rec.get("legacy_machine_id") or rec.get("machine_id") or None,
        "legacy_hardware_id": rec.get("legacy_hardware_id") or rec.get("hardware_id") or None,
        "legacy_hardware_info_json": hw_info_json,
        "legacy_status": rec.get("legacy_status") or rec.get("status") or None,
        "lps_fingerprint": rec.get("lps_fingerprint") or None,
        "lps_hwid_hash": rec.get("lps_hwid_hash") or None,
        "lps_hardware_info_json": rec.get("lps_hardware_info_json") or None,
        "lps_motherboard_uuid": rec.get("lps_motherboard_uuid") or None,
        "lps_device_name": rec.get("lps_device_name") or None,
        "lps_platform": rec.get("lps_platform") or None,
        "lps_arch": rec.get("lps_arch") or None,
        "lps_is_vm": rec.get("lps_is_vm"),
        "lps_vm_vendor": rec.get("lps_vm_vendor") or None,
        "lps_device_updated_at": rec.get("lps_device_updated_at") or None,
        "lps_user_id": rec.get("lps_user_id") or None,
        "lps_license_id": rec.get("lps_license_id") or None,
        "lps_license_key": rec.get("lps_license_key") or None,
        "lps_tier": rec.get("lps_tier") or ent["lps_tier"],
        "lps_sync_status": sync_status,
        "lps_synced_at": rec.get("lps_synced_at") or None,
        "notes": str(rec.get("notes") or ""),
        "raw_legacy_json": json.dumps(raw_clean, ensure_ascii=False),
        "updated_at": fmt_vn(now),
    }
    return db_row, warnings


def analyze_import(
    db: Database,
    raw_data: Any,
    mode: str = "insert_only",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Phân tích trước khi import (Dry-Run). Không ghi bất cứ gì vào DB.

    mode:
      - `insert_only`: chỉ thêm các key `Cubase PR` chưa tồn tại, bỏ qua toàn bộ key trùng.
      - `fill_missing`: thêm key mới + với key đã tồn tại chỉ lấp trường gốc đang NULL/rỗng
        (tuyệt đối KHÔNG ghi đè email, password, lps_*, hay bất kỳ trường nào đã có giá trị).
    """
    if mode not in ("insert_only", "fill_missing"):
        raise ValueError("Chế độ import không hợp lệ (chọn insert_only hoặc fill_missing)")

    now = now or now_vn()
    records, branch_counts = extract_records_from_json(raw_data)

    with db.readonly() as conn:
        existing_rows = {
            r["license_key"]: dict(r)
            for r in conn.execute("SELECT * FROM licenses").fetchall()
        }

    seen_in_file: set[str] = set()
    to_insert: list[dict[str, Any]] = []
    to_backfill: list[tuple[str, dict[str, Any]]] = []
    duplicates_in_db: list[str] = []
    duplicates_in_file: list[str] = []
    other_products: Counter[str] = Counter()
    product_breakdown: Counter[str] = Counter()
    warnings_list: list[dict[str, Any]] = []
    pro_summary: Counter[str] = Counter()

    for rec in records:
        key = normalize_key(rec.get("license_key") or rec.get("key"))
        if not key:
            continue

        # Nhận Cubase PR (active / CBPR-) và Studio One Pro (active_s1 / SOPR-); bỏ Reaper, Cubase MacOS
        branch = rec.get("_branch", "")
        sw = str(rec.get("software_type") or "").strip()
        if branch == "active_s1" or key.startswith(STUDIO_ONE_KEY_PREFIX):
            effective_sw = STUDIO_ONE_SOFTWARE_TYPE
        else:
            effective_sw = sw

        if branch == "active_reaper" or effective_sw not in SUPPORTED_PRODUCTS:
            other_products[sw or branch or "UNKNOWN"] += 1
            continue

        if key in seen_in_file:
            duplicates_in_file.append(key)
            continue
        seen_in_file.add(key)

        db_row, warns = _record_to_db_fields(rec, now)
        product_breakdown[db_row["software_type"]] += 1
        if warns:
            warnings_list.append({"key": key, "customer_name": db_row["customer_name"], "warnings": warns})

        if db_row["is_pro"]:
            pro_summary["pro_perpetual" if db_row["is_pro_perpetual"] else "pro_active_dated"] += 1
        elif db_row["pro_expired"]:
            pro_summary["pro_expired"] += 1
        else:
            pro_summary["basic_only"] += 1

        if key in existing_rows:
            duplicates_in_db.append(key)
            if mode == "fill_missing":
                cur = existing_rows[key]
                patch: dict[str, Any] = {}
                for field in SAFE_LEGACY_BACKFILL_FIELDS:
                    if (cur.get(field) in (None, "")) and (db_row.get(field) not in (None, "")):
                        patch[field] = db_row[field]
                if patch:
                    to_backfill.append((key, patch))
        else:
            to_insert.append(db_row)

    return {
        "mode": mode,
        "total_scanned": len(records),
        "branch_counts": branch_counts,
        "target_software": ", ".join(SUPPORTED_PRODUCTS.keys()),
        "supported_products": list(SUPPORTED_PRODUCTS.keys()),
        "product_breakdown": dict(product_breakdown),
        "new_count": len(to_insert),
        "duplicate_in_db_count": len(duplicates_in_db),
        "duplicate_in_file_count": len(duplicates_in_file),
        "backfill_count": len(to_backfill),
        "other_product_skipped": sum(other_products.values()),
        "other_product_breakdown": dict(other_products),
        "warning_count": len(warnings_list),
        "warnings_sample": warnings_list[:50],
        "pro_summary": dict(pro_summary),
        "sample_new_keys": [
            {
                "license_key": r["license_key"],
                "software_type": r["software_type"],
                "customer_name": r["customer_name"],
                "duration": r["duration"],
                "is_pro": bool(r["is_pro"]),
                "pro_expires_at": r["pro_expires_at"],
                "lps_sync_status": r["lps_sync_status"],
            }
            for r in to_insert[:20]
        ],
        "_to_insert": to_insert,
        "_to_backfill": to_backfill,
    }


def execute_import(
    db: Database,
    raw_data: Any,
    filename: str = "upload.json",
    mode: str = "insert_only",
    actor: str = "admin",
    ip_address: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Thực thi import không ghi đè vào SQLite trong một giao dịch ACID."""
    now = now or now_vn()
    now_s = fmt_vn(now)
    plan = analyze_import(db, raw_data, mode=mode, now=now)
    to_insert: list[dict[str, Any]] = plan["_to_insert"]
    to_backfill: list[tuple[str, dict[str, Any]]] = plan["_to_backfill"]

    inserted = 0
    updated = 0

    with db.transaction() as conn:
        if to_insert:
            cols = list(to_insert[0].keys())
            placeholders = ", ".join(["?"] * len(cols))
            col_sql = ", ".join(cols)
            sql = f"INSERT OR IGNORE INTO licenses ({col_sql}) VALUES ({placeholders})"
            for row in to_insert:
                cur = conn.execute(sql, [row[c] for c in cols])
                if cur.rowcount > 0:
                    inserted += 1

        for key, patch in to_backfill:
            patch_with_ts = {**patch, "updated_at": now_s}
            set_sql = ", ".join(f"{k} = ?" for k in patch_with_ts)
            cur = conn.execute(
                f"UPDATE licenses SET {set_sql} WHERE license_key = ?",
                [*patch_with_ts.values(), key],
            )
            if cur.rowcount > 0:
                updated += 1

        summary = {
            "mode": mode,
            "filename": filename,
            "total_scanned": plan["total_scanned"],
            "inserted_count": inserted,
            "updated_count": updated,
            "duplicate_skipped": plan["duplicate_in_db_count"] + plan["duplicate_in_file_count"],
            "product_breakdown": plan["product_breakdown"],
            "other_product_skipped": plan["other_product_skipped"],
            "other_product_breakdown": plan["other_product_breakdown"],
            "warning_count": plan["warning_count"],
            "pro_summary": plan["pro_summary"],
        }

        cur = conn.execute(
            """
            INSERT INTO import_jobs(
                filename, mode, total_scanned, inserted_count, updated_count,
                duplicate_skipped, other_product_skipped, warning_count,
                details_json, actor, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                filename,
                mode,
                plan["total_scanned"],
                inserted,
                updated,
                summary["duplicate_skipped"],
                plan["other_product_skipped"],
                plan["warning_count"],
                json.dumps(
                    {
                        "product_breakdown": plan["product_breakdown"],
                        "other_product_breakdown": plan["other_product_breakdown"],
                        "pro_summary": plan["pro_summary"],
                        "warnings_sample": plan["warnings_sample"][:20],
                    },
                    ensure_ascii=False,
                ),
                actor,
                now_s,
            ),
        )
        summary["job_id"] = cur.lastrowid

        db.log_audit(
            actor=actor,
            action="IMPORT_JSON",
            ip_address=ip_address,
            details={k: summary[k] for k in ("job_id", "filename", "mode", "inserted_count", "updated_count", "duplicate_skipped", "other_product_skipped")},
            conn=conn,
        )

    return summary
