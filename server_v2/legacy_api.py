# -*- coding: utf-8 -*-
"""Lớp API tương thích server cũ cho Cubase PR (/verify_license, /activate_license, /verify_pro_license)
và tương thích app 2.0.28–2.0.35 (/chuyen_doi/trang_thai, /chuyen_doi/dang_ky).
"""
from __future__ import annotations

import json
from typing import Any

from flask import Blueprint, jsonify, request
from werkzeug.security import generate_password_hash

from .config import (
    DEFAULT_LPS_REGISTRATION_POLICY,
    STUDIO_ONE_KEY_PREFIX,
    STUDIO_ONE_SOFTWARE_TYPE,
    TARGET_KEY_PREFIX,
    TARGET_SOFTWARE_TYPE,
)
from .db import Database, row_to_dict
from .license_logic import (
    KEY_RE,
    build_lps_registration_signal,
    build_migration_signal,
    calculate_base_expiry_from_duration,
    device_ids_match,
    evaluate_entitlement,
    fmt_vn,
    is_valid_email,
    legacy_response,
    normalize_email,
    normalize_key,
    normalize_lps_registration_policy,
    now_vn,
    sanitize_lps_device_payload,
    validate_lps_password,
)
from .lps_sync import LpsAccountChecker


def _client_ip() -> str:
    return (request.headers.get("X-Real-IP") or request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()


def match_device_ownership(
    row: dict[str, Any],
    machine_id: Any = None,
    hardware_id: Any = None,
    lps_hwid_hash: Any = None,
    lps_fingerprint: Any = None,
) -> tuple[bool, str]:
    """Đối chiếu máy chủ sở hữu key: ưu tiên lps_hwid_hash -> legacy_hardware_id -> legacy_machine_id."""
    if lps_hwid_hash and device_ids_match(row.get("lps_hwid_hash"), lps_hwid_hash):
        return True, "lps_hwid_hash"
    if lps_fingerprint and device_ids_match(row.get("lps_fingerprint"), lps_fingerprint):
        return True, "lps_fingerprint"
    if hardware_id and device_ids_match(row.get("legacy_hardware_id"), hardware_id):
        return True, "hardware_id"
    if machine_id and device_ids_match(row.get("legacy_machine_id"), machine_id):
        return True, "machine_id"
    return False, "mismatch"


def apply_safe_device_updates(
    db: Database,
    conn,
    row: dict[str, Any],
    *,
    machine_id: Any = None,
    hardware_id: Any = None,
    lps_device: dict[str, Any] | None = None,
    matched_by: str = "",
    ip_address: str = "",
    now_s: str = "",
) -> tuple[dict[str, Any], str]:
    """Tự động cập nhật thông tin máy chuẩn LPS + tự lành machine_id/hardware_id một cách an toàn."""
    updates: dict[str, Any] = {
        "last_seen_at": now_s,
        "last_ip": ip_address,
        "updated_at": now_s,
    }
    verification_method = matched_by or "legacy"

    # Tự lành legacy_machine_id khi khớp bằng hardware_id (vd sau cài lại Windows)
    if matched_by == "hardware_id" and machine_id and not device_ids_match(row.get("legacy_machine_id"), machine_id):
        updates["legacy_machine_id"] = str(machine_id).strip()

    # Nâng cấp lưu legacy_hardware_id lần đầu khi khớp bằng machine_id
    if matched_by == "machine_id" and hardware_id and not row.get("legacy_hardware_id"):
        updates["legacy_hardware_id"] = str(hardware_id).strip()
        verification_method = "upgraded"

    # Cập nhật tự động bộ thông tin thiết bị chuẩn LPS Center
    if lps_device:
        incoming_hwid = lps_device.get("lps_hwid_hash")
        stored_hwid = row.get("lps_hwid_hash")
        if incoming_hwid and stored_hwid and not device_ids_match(stored_hwid, incoming_hwid):
            # Chống chiếm quyền: không ghi đè lps_hwid_hash đã gắn với máy khác
            db.log_audit(
                actor="client",
                action="LPS_DEVICE_MISMATCH",
                target_key=row["license_key"],
                ip_address=ip_address,
                details={"stored_prefix": str(stored_hwid)[:12], "incoming_prefix": str(incoming_hwid)[:12]},
                conn=conn,
            )
        else:
            for field, val in lps_device.items():
                if val not in (None, ""):
                    updates[field] = val
            if any(k.startswith("lps_") for k in lps_device):
                updates["lps_device_updated_at"] = now_s

    set_sql = ", ".join(f"{k} = ?" for k in updates)
    conn.execute(f"UPDATE licenses SET {set_sql} WHERE license_key = ?", [*updates.values(), row["license_key"]])
    merged = {**row, **updates}
    return merged, verification_method


def resolve_lps_registration(
    db: Database,
    row: dict[str, Any],
    *,
    account_checker: LpsAccountChecker | None = None,
    conn=None,
    now_s: str = "",
    ip_address: str = "",
    force_live: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """Đánh giá key đã có tài khoản LPS chưa (Mức 1 SQLite + Mức 2 truy vấn LPS có cache).

    Trả về `(updated_row, lps_registration_signal, migration_signal, live_check_result)`.
    """
    policy = normalize_lps_registration_policy(db.get_setting("lps_registration_policy"))
    now_s = now_s or fmt_vn(now_vn())
    live_res: dict[str, Any] | None = None

    email = (row.get("email") or "").strip().lower()
    already_confirmed = (row.get("lps_sync_status") in ("SYNCED", "DOWNGRADED")) or (
        bool(row.get("lps_user_id")) and bool(row.get("email_verified"))
    )
    need_live = (
        account_checker is not None
        and bool(email)
        and (
            force_live
            or (
                bool(policy.get("enabled", True))
                and not bool(row.get("skip_lps_registration"))
                and bool(policy.get("check_lps_live_on_verify", True))
                and not already_confirmed
            )
        )
    )

    if need_live and account_checker is not None:
        live_res = account_checker.check_email(
            email,
            cache_minutes=int(policy.get("lps_check_cache_minutes", 10)),
            timeout=2.5,
            force_refresh=force_live,
        )
        if live_res.get("checked") and live_res.get("found") and live_res.get("verified"):
            user_id = live_res.get("user_id")
            updates: dict[str, Any] = {
                "email_verified": 1,
                "updated_at": now_s,
            }
            if user_id:
                updates["lps_user_id"] = user_id
            if row.get("lps_sync_status") in ("PENDING_EMAIL", "ERROR"):
                ent = evaluate_entitlement(row)
                updates["lps_sync_status"] = "EXPIRED_SKIP" if ent["base_expired"] else "READY_TO_SYNC"
                updates["lps_sync_error"] = None

            was_verified = bool(row.get("email_verified")) and bool(row.get("lps_user_id"))
            set_sql = ", ".join(f"{k} = ?" for k in updates)
            if conn is not None:
                conn.execute(f"UPDATE licenses SET {set_sql} WHERE license_key = ?", [*updates.values(), row["license_key"]])
                if not was_verified:
                    db.log_audit(
                        actor="lps_checker",
                        action="LPS_ACCOUNT_VERIFIED_LIVE",
                        target_key=row["license_key"],
                        ip_address=ip_address,
                        details={"email": email, "lps_user_id": user_id},
                        conn=conn,
                    )
            else:
                with db.transaction() as c:
                    c.execute(f"UPDATE licenses SET {set_sql} WHERE license_key = ?", [*updates.values(), row["license_key"]])
                    if not was_verified:
                        db.log_audit(
                            actor="lps_checker",
                            action="LPS_ACCOUNT_VERIFIED_LIVE",
                            target_key=row["license_key"],
                            ip_address=ip_address,
                            details={"email": email, "lps_user_id": user_id},
                            conn=c,
                        )
            row = {**row, **updates}

    lps_reg = build_lps_registration_signal(row, policy=policy, live_check=live_res)
    migration = build_migration_signal(row, policy=policy, live_check=live_res)
    return row, lps_reg, migration, live_res


def _build_legacy_s1_data_dict(row: dict[str, Any], ent: dict[str, Any]) -> dict[str, Any]:
    """Định dạng khối `data` tương thích 100% với /activate_license_s1 của server cũ."""
    hw_info = row.get("legacy_hardware_info_json")
    if isinstance(hw_info, str):
        try:
            hw_info = json.loads(hw_info)
        except ValueError:
            pass
    return {
        "key": row["license_key"],
        "software_type": row.get("software_type") or STUDIO_ONE_SOFTWARE_TYPE,
        "machine_id": row.get("legacy_machine_id"),
        "hardware_id": row.get("legacy_hardware_id"),
        "hardware_info": hw_info,
        "activated": bool(row.get("activated")),
        "activated_at": row.get("activated_at"),
        "duration": row.get("duration"),
        "expires_at": row.get("expires_at"),
        "is_pro": ent["is_pro_active"],
        "pro_duration": row.get("pro_duration"),
        "pro_expires_at": row.get("pro_expires_at"),
        "pro_days_remaining": ent["pro_days_remaining"],
        "customer_name": row.get("customer_name") or "",
        "created_at": row.get("created_at"),
        "created_by": row.get("created_by"),
    }


def create_legacy_blueprint(db: Database, account_checker: LpsAccountChecker | None = None) -> Blueprint:
    bp = Blueprint("legacy_api", __name__)

    def _verify_license_core(expected_software: str, expected_prefix: str):
        data = request.get_json(silent=True) or {}
        key = normalize_key(data.get("key"))
        machine_id = data.get("machine_id")
        hardware_id = data.get("hardware_id")
        lps_device = sanitize_lps_device_payload(data)

        if not key or not (machine_id or hardware_id or lps_device.get("lps_hwid_hash")):
            return legacy_response({"valid": False, "message": "Thiếu thông tin cần thiết"}, 400)

        if not key.startswith(expected_prefix) or len(key) <= len(expected_prefix):
            return legacy_response(
                {"valid": False, "message": f"Key không hợp lệ (chỉ hỗ trợ {expected_prefix})"},
                200,
            )

        now = now_vn()
        now_s = fmt_vn(now)
        ip = _client_ip()

        with db.transaction() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (key,)).fetchone())
            if not row:
                return legacy_response({"valid": False, "message": "Không tìm thấy license"}, 200)

            if row.get("software_type") != expected_software:
                return legacy_response(
                    {"valid": False, "message": f"Key không thuộc sản phẩm {expected_software}"},
                    200,
                )

            if row.get("revoked"):
                return legacy_response({"valid": False, "message": "License đã bị thu hồi"}, 200)

            if not row.get("activated") and not (row.get("legacy_machine_id") or row.get("legacy_hardware_id") or row.get("lps_hwid_hash")):
                return legacy_response({"valid": False, "message": "License chưa được kích hoạt trên máy này"}, 200)

            matched, matched_by = match_device_ownership(
                row,
                machine_id=machine_id,
                hardware_id=hardware_id,
                lps_hwid_hash=lps_device.get("lps_hwid_hash"),
                lps_fingerprint=lps_device.get("lps_fingerprint"),
            )
            if not matched:
                return legacy_response({"valid": False, "message": "License không hợp lệ cho máy tính này"}, 200)

            # Tự động cập nhật thiết bị chuẩn LPS & last_seen
            row, verification_method = apply_safe_device_updates(
                db,
                conn,
                row,
                machine_id=machine_id,
                hardware_id=hardware_id,
                lps_device=lps_device,
                matched_by=matched_by,
                ip_address=ip,
                now_s=now_s,
            )

            ent = evaluate_entitlement(row, now=now)

            # Nếu expires_at chưa có mà tính được thì lưu lại cho đồng nhất
            expires_str = row.get("expires_at")
            if not expires_str and ent["base_expires_dt"] is not None:
                expires_str = fmt_vn(ent["base_expires_dt"])
                conn.execute(
                    "UPDATE licenses SET expires_at = ?, updated_at = ? WHERE license_key = ?",
                    (expires_str, now_s, key),
                )

            if ent["base_expired"]:
                return legacy_response(
                    {
                        "valid": False,
                        "expired": True,
                        "message": "License đã hết hạn",
                        "activated_at": row.get("activated_at"),
                        "duration": row.get("duration"),
                        "expires_at": expires_str,
                        "server_time": now_s,
                        "server_timezone": "UTC+7",
                    },
                    200,
                )

            # Nếu Pro vừa hết hạn trong DB thì cập nhật cờ pro_expired
            if row.get("is_pro") and ent["pro_status"] == "EXPIRED":
                conn.execute(
                    "UPDATE licenses SET is_pro = 0, pro_expired = 1, pro_expired_at = ?, updated_at = ? WHERE license_key = ?",
                    (now_s, now_s, key),
                )
                row["is_pro"] = 0
                row["pro_expired"] = 1

            row, lps_reg, migration, _ = resolve_lps_registration(
                db, row, account_checker=account_checker, conn=conn, now_s=now_s, ip_address=ip
            )
            resp = {
                "valid": True,
                "message": "License hợp lệ",
                "software_type": row.get("software_type") or expected_software,
                "update_license": False,
                "activated_at": row.get("activated_at"),
                "duration": row.get("duration"),
                "expires_at": expires_str,
                "is_base_perpetual": ent["base_perpetual"],
                "is_pro": ent["is_pro_active"],
                "pro_duration": row.get("pro_duration"),
                "pro_expires_at": row.get("pro_expires_at"),
                "pro_days_remaining": ent["pro_days_remaining"],
                "is_pro_perpetual": ent["is_pro_perpetual"],
                "pro_expired": bool(ent["pro_status"] == "EXPIRED"),
                "server_time": now_s,
                "server_timezone": "UTC+7",
                "verification_method": verification_method,
                "lps_registration": lps_reg,
                "migration": migration,
            }
            return legacy_response(resp, 200)

    def _activate_license_core(
        expected_software: str,
        expected_prefix: str,
        *,
        include_legacy_data: bool = False,
        audit_action: str = "ACTIVATE_LICENSE",
    ):
        data = request.get_json(silent=True) or {}
        key = normalize_key(data.get("key"))
        machine_id = data.get("machine_id")
        hardware_id = data.get("hardware_id")
        hardware_info = data.get("hardware_info")
        lps_device = sanitize_lps_device_payload(data)

        if not key or not (machine_id or hardware_id or lps_device.get("lps_hwid_hash")):
            return legacy_response({"success": False, "message": "Thiếu thông tin key hoặc machine_id"}, 400)

        if not key.startswith(expected_prefix) or len(key) <= len(expected_prefix):
            return legacy_response(
                {"success": False, "message": f"Key không hợp lệ (chỉ hỗ trợ {expected_prefix})"},
                200,
            )

        now = now_vn()
        now_s = fmt_vn(now)
        ip = _client_ip()

        with db.transaction() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (key,)).fetchone())
            if not row:
                return legacy_response({"success": False, "message": "Key không hợp lệ"}, 200)

            if row.get("revoked"):
                return legacy_response({"success": False, "message": "Key đã bị thu hồi"}, 200)

            if row.get("software_type") != expected_software:
                return legacy_response(
                    {"success": False, "message": f"Key không thuộc sản phẩm {expected_software}"},
                    200,
                )

            ent = evaluate_entitlement(row, now=now)
            if ent["base_expired"]:
                return legacy_response({"success": False, "expired": True, "message": "Key đã hết hạn"}, 200)

            already_bound = bool(row.get("activated")) and bool(
                row.get("legacy_machine_id") or row.get("legacy_hardware_id") or row.get("lps_hwid_hash")
            )
            reactivated_same_machine = False
            if already_bound:
                matched, matched_by = match_device_ownership(
                    row,
                    machine_id=machine_id,
                    hardware_id=hardware_id,
                    lps_hwid_hash=lps_device.get("lps_hwid_hash"),
                    lps_fingerprint=lps_device.get("lps_fingerprint"),
                )
                if not matched:
                    return legacy_response({"success": False, "message": "Key đã được kích hoạt trên máy khác"}, 200)
                reactivated_same_machine = True
                row, _ = apply_safe_device_updates(
                    db,
                    conn,
                    row,
                    machine_id=machine_id,
                    hardware_id=hardware_id,
                    lps_device=lps_device,
                    matched_by=matched_by,
                    ip_address=ip,
                    now_s=now_s,
                )
            else:
                # Kích hoạt lần đầu hoặc kích hoạt lại sau khi admin reset máy
                expires_str = row.get("expires_at")
                is_base_perpetual = bool(row.get("is_base_perpetual"))
                if not expires_str:
                    exp_dt, is_perp = calculate_base_expiry_from_duration(row.get("duration") or "Vĩnh viễn", now)
                    if exp_dt is not None:
                        expires_str = fmt_vn(exp_dt)
                        is_base_perpetual = is_perp
                hw_json = (
                    json.dumps(hardware_info, ensure_ascii=False)
                    if isinstance(hardware_info, (dict, list))
                    else (str(hardware_info) if hardware_info else row.get("legacy_hardware_info_json"))
                )
                updates: dict[str, Any] = {
                    "activated": 1,
                    "activated_at": row.get("activated_at") or now_s,
                    "expires_at": expires_str,
                    "is_base_perpetual": 1 if is_base_perpetual else 0,
                    "legacy_machine_id": str(machine_id).strip() if machine_id else row.get("legacy_machine_id"),
                    "legacy_hardware_id": str(hardware_id).strip() if hardware_id else row.get("legacy_hardware_id"),
                    "legacy_hardware_info_json": hw_json,
                    "legacy_status": "activated",
                    "last_seen_at": now_s,
                    "last_ip": ip,
                    "updated_at": now_s,
                }
                if lps_device:
                    for field, val in lps_device.items():
                        if val not in (None, ""):
                            updates[field] = val
                    if any(k.startswith("lps_") for k in lps_device):
                        updates["lps_device_updated_at"] = now_s
                set_sql = ", ".join(f"{k} = ?" for k in updates)
                conn.execute(f"UPDATE licenses SET {set_sql} WHERE license_key = ?", [*updates.values(), key])
                row = {**row, **updates}
                db.log_audit(
                    actor="client",
                    action=audit_action,
                    target_key=key,
                    ip_address=ip,
                    details={"software_type": expected_software, "has_lps_device": bool(lps_device)},
                    conn=conn,
                )

            ent = evaluate_entitlement(row, now=now)
            row, lps_reg, migration, _ = resolve_lps_registration(
                db, row, account_checker=account_checker, conn=conn, now_s=now_s, ip_address=ip
            )
            payload: dict[str, Any] = {
                "success": True,
                "message": "Key đã được kích hoạt trước đó" if (include_legacy_data and reactivated_same_machine) else "Kích hoạt thành công",
                "software_type": row.get("software_type") or expected_software,
                "expires_at": row.get("expires_at"),
                "activated_at": row.get("activated_at"),
                "duration": row.get("duration"),
                "is_pro": ent["is_pro_active"],
                "pro_duration": row.get("pro_duration"),
                "pro_expires_at": row.get("pro_expires_at"),
                "pro_days_remaining": ent["pro_days_remaining"],
                "server_time": now_s,
                "server_timezone": "UTC+7",
                "lps_registration": lps_reg,
                "migration": migration,
            }
            if include_legacy_data:
                payload["data"] = _build_legacy_s1_data_dict(row, ent)
            return legacy_response(payload, 200)

    def _verify_pro_license_core(expected_software: str | None = None, expected_prefix: str | None = None):
        data = request.get_json(silent=True) or {}
        key = normalize_key(data.get("key"))
        machine_id = data.get("machine_id")
        hardware_id = data.get("hardware_id")
        lps_device = sanitize_lps_device_payload(data)

        if not key or not (machine_id or hardware_id or lps_device.get("lps_hwid_hash")):
            return legacy_response({"valid": False, "has_pro": False, "message": "Thiếu thông tin cần thiết"}, 400)

        if expected_prefix and (not key.startswith(expected_prefix) or len(key) <= len(expected_prefix)):
            return legacy_response(
                {"valid": False, "has_pro": False, "message": f"Key không hợp lệ (chỉ hỗ trợ {expected_prefix})"},
                200,
            )

        now = now_vn()
        now_s = fmt_vn(now)

        with db.transaction() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (key,)).fetchone())
            if not row or row.get("revoked"):
                return legacy_response({"valid": False, "has_pro": False, "message": "Không tìm thấy license"}, 200)

            if expected_software and row.get("software_type") != expected_software:
                return legacy_response(
                    {"valid": False, "has_pro": False, "message": f"Key không thuộc sản phẩm {expected_software}"},
                    200,
                )

            matched, _ = match_device_ownership(
                row,
                machine_id=machine_id,
                hardware_id=hardware_id,
                lps_hwid_hash=lps_device.get("lps_hwid_hash"),
                lps_fingerprint=lps_device.get("lps_fingerprint"),
            )
            if not matched:
                return legacy_response({"valid": False, "has_pro": False, "message": "License không hợp lệ cho máy tính này"}, 200)

            ent = evaluate_entitlement(row, now=now)
            if ent["base_expired"]:
                return legacy_response({"valid": False, "has_pro": False, "message": "License đã hết hạn"}, 200)

            if row.get("is_pro") and ent["pro_status"] == "EXPIRED":
                conn.execute(
                    "UPDATE licenses SET is_pro = 0, pro_expired = 1, pro_expired_at = ?, updated_at = ? WHERE license_key = ?",
                    (now_s, now_s, key),
                )

            return legacy_response(
                {
                    "valid": True,
                    "software_type": row.get("software_type"),
                    "has_pro": ent["is_pro_active"],
                    "is_pro": ent["is_pro_active"],
                    "pro_duration": row.get("pro_duration"),
                    "pro_expires_at": row.get("pro_expires_at"),
                    "pro_days_remaining": ent["pro_days_remaining"],
                    "is_pro_perpetual": ent["is_pro_perpetual"],
                    "server_time": now_s,
                    "server_timezone": "UTC+7",
                    "message": "License hợp lệ",
                },
                200,
            )

    @bp.route("/verify_license", methods=["POST"])
    def verify_license():
        return _verify_license_core(TARGET_SOFTWARE_TYPE, TARGET_KEY_PREFIX)

    @bp.route("/activate_license", methods=["POST"])
    def activate_license():
        return _activate_license_core(
            TARGET_SOFTWARE_TYPE,
            TARGET_KEY_PREFIX,
            include_legacy_data=False,
            audit_action="ACTIVATE_LICENSE",
        )

    @bp.route("/verify_pro_license", methods=["POST"])
    def verify_pro_license():
        return _verify_pro_license_core(expected_software=None, expected_prefix=None)

    # ------------------------------------------------------------------
    # Studio One Pro (SOPR-) — Tương thích 100% Tool-StudioOne
    # ------------------------------------------------------------------
    @bp.route("/verify_license_s1", methods=["POST"])
    def verify_license_s1():
        return _verify_license_core(STUDIO_ONE_SOFTWARE_TYPE, STUDIO_ONE_KEY_PREFIX)

    @bp.route("/activate_license_s1", methods=["POST"])
    def activate_license_s1():
        return _activate_license_core(
            STUDIO_ONE_SOFTWARE_TYPE,
            STUDIO_ONE_KEY_PREFIX,
            include_legacy_data=True,
            audit_action="ACTIVATE_LICENSE_S1",
        )

    @bp.route("/verify_pro_license_s1", methods=["POST"])
    def verify_pro_license_s1():
        return _verify_pro_license_core(STUDIO_ONE_SOFTWARE_TYPE, STUDIO_ONE_KEY_PREFIX)

    # ------------------------------------------------------------------
    # Tương thích trực tiếp cho app 2.0.28 – 2.0.35 (chuyen_doi_bp cũ)
    # ------------------------------------------------------------------
    def _verify_migration_caller(data: dict[str, Any]):
        key = normalize_key(data.get("key"))
        machine_id = data.get("machine_id")
        hardware_id = data.get("hardware_id")
        lps_device = sanitize_lps_device_payload(data)
        if not key or not (machine_id or hardware_id or lps_device.get("lps_hwid_hash")):
            return None, None, (jsonify({"ok": False, "message": "Thieu key hoac machine_id"}), 400)
        if not KEY_RE.match(key):
            return None, None, (jsonify({"ok": False, "message": "Key khong dung"}), 404)
        with db.readonly() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (key,)).fetchone())
        if not row:
            return None, None, (jsonify({"ok": False, "message": "Key khong dung"}), 404)
        matched, _ = match_device_ownership(
            row,
            machine_id=machine_id,
            hardware_id=hardware_id,
            lps_hwid_hash=lps_device.get("lps_hwid_hash"),
            lps_fingerprint=lps_device.get("lps_fingerprint"),
        )
        if not matched:
            return None, None, (jsonify({"ok": False, "message": "Key khong thuoc may nay"}), 403)
        return row, lps_device, None

    @bp.route("/chuyen_doi/trang_thai", methods=["POST"])
    def chuyen_doi_trang_thai():
        data = request.get_json(silent=True) or {}
        row, _, err = _verify_migration_caller(data)
        if err:
            return err
        row, lps_reg, _, _ = resolve_lps_registration(
            db, row, account_checker=account_checker, ip_address=_client_ip()
        )
        da_chuyen = row.get("lps_sync_status") in ("SYNCED", "DOWNGRADED")
        # Tương thích app 2.0.28–2.0.35: khi công tắc tắt hoặc đã có tài khoản LPS -> show_form=False -> da_dang_ky=True để app không mở hộp.
        return jsonify(
            {
                "ok": True,
                "da_dang_ky": not lps_reg["show_form"],
                "email": row.get("email"),
                "da_chuyen": da_chuyen,
                "show_form": lps_reg["show_form"],
                "feature_enabled": lps_reg["feature_enabled"],
                "has_lps_account": lps_reg["has_lps_account"],
                "prompt_mode": lps_reg["prompt_mode"],
            }
        )

    @bp.route("/chuyen_doi/dang_ky", methods=["POST"])
    def chuyen_doi_dang_ky():
        data = request.get_json(silent=True) or {}
        row, lps_device, err = _verify_migration_caller(data)
        if err:
            return err
        email = normalize_email(data.get("email"))
        if not is_valid_email(email):
            return jsonify({"ok": False, "message": "Email khong hop le"}), 400
        if row.get("lps_sync_status") in ("SYNCING", "SYNCED", "DOWNGRADED"):
            return (
                jsonify(
                    {
                        "ok": False,
                        "message": "Key da chuyen sang LPS, lien he ho tro de doi email",
                        "email": row.get("email"),
                    }
                ),
                409,
            )

        password = data.get("password")
        if password is not None and password != "":
            pwd_err = validate_lps_password(password)
            if pwd_err:
                return jsonify({"ok": False, "message": pwd_err}), 400

        now = now_vn()
        now_s = fmt_vn(now)
        ent = evaluate_entitlement(row, now=now)
        next_status = "EXPIRED_SKIP" if ent["base_expired"] else "READY_TO_SYNC"

        updates: dict[str, Any] = {
            "email": email,
            "email_verified": 1 if data.get("email_verified", True) else 0,
            "auth_mode": "KEY_WITH_EMAIL",
            "lps_sync_status": next_status,
            "profile_updated_at": now_s,
            "updated_at": now_s,
        }
        if password:
            updates["password_plaintext"] = password
            updates["password_hash"] = generate_password_hash(password)
        if lps_device and not (row.get("lps_hwid_hash") and lps_device.get("lps_hwid_hash") and not device_ids_match(row.get("lps_hwid_hash"), lps_device.get("lps_hwid_hash"))):
            for field, val in lps_device.items():
                if val not in (None, ""):
                    updates[field] = val
            if any(k.startswith("lps_") for k in lps_device):
                updates["lps_device_updated_at"] = now_s

        with db.transaction() as conn:
            set_sql = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE licenses SET {set_sql} WHERE license_key = ?",
                [*updates.values(), row["license_key"]],
            )
            db.log_audit(
                actor="client",
                action="CHUYEN_DOI_DANG_KY",
                target_key=row["license_key"],
                ip_address=_client_ip(),
                details={"email": email, "has_password": bool(password), "has_lps_device": bool(lps_device)},
                conn=conn,
            )

        return jsonify({"ok": True, "email": email})

    return bp
