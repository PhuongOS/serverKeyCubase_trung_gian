# -*- coding: utf-8 -*-
"""API v2 chuẩn LPS Center:
- Cơ chế 1: Bổ sung email / mật khẩu chuẩn LPS / thiết bị chuẩn LPS cho key cũ (/v2/license/bind-email)
- Tự nhận cập nhật thông tin máy chuẩn LPS mỗi khi mở app (/v2/device/sync)
- Cơ chế 2: Đăng ký trực tiếp bằng Email / Password & đăng nhập (/v2/auth/register, /v2/auth/login)
- Kiểm tra sức khỏe (/healthz)
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from flask import Blueprint, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

from .config import SUPPORTED_PRODUCTS, TARGET_SOFTWARE_TYPE
from .db import Database, row_to_dict
from .legacy_api import apply_safe_device_updates, match_device_ownership, resolve_lps_registration
from .license_logic import (
    calculate_base_expiry_from_duration,
    evaluate_entitlement,
    fmt_vn,
    generate_license_key,
    is_valid_email,
    normalize_email,
    normalize_key,
    now_vn,
    sanitize_lps_device_payload,
    validate_lps_password,
)
from .lps_sync import LpsAccountChecker


def _client_ip() -> str:
    return (request.headers.get("X-Real-IP") or request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()


def _entitlement_payload(
    row: dict[str, Any],
    ent: dict[str, Any],
    now_s: str,
    lps_reg: dict[str, Any],
    migration: dict[str, Any],
) -> dict[str, Any]:
    return {
        "key": row["license_key"],
        "software_type": row["software_type"],
        "customer_name": row.get("customer_name") or "",
        "email": row.get("email"),
        "email_verified": bool(row.get("email_verified")),
        "valid": ent["base_valid"] and not row.get("revoked"),
        "duration": row.get("duration"),
        "expires_at": row.get("expires_at"),
        "is_base_perpetual": ent["base_perpetual"],
        "is_pro": ent["is_pro_active"],
        "pro_duration": row.get("pro_duration"),
        "pro_expires_at": row.get("pro_expires_at"),
        "pro_days_remaining": ent["pro_days_remaining"],
        "is_pro_perpetual": ent["is_pro_perpetual"],
        "lps_sync_status": row.get("lps_sync_status"),
        "server_time": now_s,
        "server_timezone": "UTC+7",
        "lps_registration": lps_reg,
        "migration": migration,
    }


def create_v2_blueprint(db: Database, account_checker: LpsAccountChecker | None = None) -> Blueprint:
    bp = Blueprint("v2_api", __name__)

    @bp.route("/healthz", methods=["GET"])
    def healthz():
        with db.readonly() as conn:
            total = conn.execute("SELECT COUNT(*) AS c FROM licenses").fetchone()["c"]
        return jsonify({"ok": True, "db": "ok", "total_keys": total, "server_time": fmt_vn(now_vn())})

    @bp.route("/v2/license/bind-email", methods=["POST"])
    def bind_email():
        """Cơ chế 1: Khách có key cũ bổ sung email (+ mật khẩu chuẩn LPS + thiết bị chuẩn LPS)."""
        data = request.get_json(silent=True) or {}
        key = normalize_key(data.get("key"))
        email = normalize_email(data.get("email"))
        password = data.get("password")
        customer_name = str(data.get("customer_name") or data.get("name") or "").strip()
        lps_user_id = str(data.get("lps_user_id") or "").strip() or None
        email_verified = bool(data.get("email_verified", True))
        machine_id = data.get("machine_id")
        hardware_id = data.get("hardware_id")
        lps_device = sanitize_lps_device_payload(data)

        if not key or not is_valid_email(email):
            return jsonify({"ok": False, "message": "Thiếu key hoặc email không hợp lệ"}), 400

        if password is not None and password != "":
            pwd_err = validate_lps_password(password)
            if pwd_err:
                return jsonify({"ok": False, "message": pwd_err}), 400

        now = now_vn()
        now_s = fmt_vn(now)
        ip = _client_ip()

        with db.transaction() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (key,)).fetchone())
            if not row:
                return jsonify({"ok": False, "message": "Không tìm thấy key"}), 404
            if row.get("revoked"):
                return jsonify({"ok": False, "message": "Key đã bị thu hồi"}), 403

            matched, matched_by = match_device_ownership(
                row,
                machine_id=machine_id,
                hardware_id=hardware_id,
                lps_hwid_hash=lps_device.get("lps_hwid_hash"),
                lps_fingerprint=lps_device.get("lps_fingerprint"),
            )
            if not matched:
                return jsonify({"ok": False, "message": "Key không thuộc thiết bị này"}), 403

            if row.get("lps_sync_status") in ("SYNCING", "SYNCED", "DOWNGRADED") and normalize_email(row.get("email")) != email:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "message": "Key đã đồng bộ sang LPS Center, liên hệ hỗ trợ để đổi email",
                            "email": row.get("email"),
                        }
                    ),
                    409,
                )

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

            ent = evaluate_entitlement(row, now=now)
            next_status = row.get("lps_sync_status")
            if next_status not in ("SYNCING", "SYNCED", "DOWNGRADED"):
                next_status = "EXPIRED_SKIP" if ent["base_expired"] else "READY_TO_SYNC"

            updates: dict[str, Any] = {
                "email": email,
                "email_verified": 1 if email_verified else 0,
                "auth_mode": "KEY_WITH_EMAIL",
                "lps_sync_status": next_status,
                "profile_updated_at": now_s,
                "updated_at": now_s,
            }
            if customer_name:
                updates["customer_name"] = customer_name
            if lps_user_id:
                updates["lps_user_id"] = lps_user_id
            if password:
                updates["password_plaintext"] = password
                updates["password_hash"] = generate_password_hash(password)

            set_sql = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(f"UPDATE licenses SET {set_sql} WHERE license_key = ?", [*updates.values(), key])
            row = {**row, **updates}

            db.log_audit(
                actor="client",
                action="BIND_EMAIL",
                target_key=key,
                ip_address=ip,
                details={
                    "email": email,
                    "email_verified": email_verified,
                    "has_password": bool(password),
                    "has_lps_device": bool(lps_device),
                },
                conn=conn,
            )
            row, lps_reg, migration, _ = resolve_lps_registration(
                db, row, account_checker=account_checker, conn=conn, now_s=now_s, ip_address=ip
            )

        return jsonify({"ok": True, **_entitlement_payload(row, ent, now_s, lps_reg, migration)})

    @bp.route("/v2/device/sync", methods=["POST"])
    def sync_device():
        """Tự nhận cập nhật thông tin phần cứng chuẩn LPS & hoạt động theo key khi khách mở app."""
        data = request.get_json(silent=True) or {}
        key = normalize_key(data.get("key"))
        machine_id = data.get("machine_id")
        hardware_id = data.get("hardware_id")
        lps_device = sanitize_lps_device_payload(data)

        if not key or not (machine_id or hardware_id or lps_device.get("lps_hwid_hash")):
            return jsonify({"ok": False, "message": "Thiếu key hoặc mã thiết bị"}), 400

        now = now_vn()
        now_s = fmt_vn(now)
        ip = _client_ip()

        with db.transaction() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (key,)).fetchone())
            if not row:
                return jsonify({"ok": False, "message": "Không tìm thấy key"}), 404
            if row.get("revoked"):
                return jsonify({"ok": False, "message": "Key đã bị thu hồi"}), 403

            matched, matched_by = match_device_ownership(
                row,
                machine_id=machine_id,
                hardware_id=hardware_id,
                lps_hwid_hash=lps_device.get("lps_hwid_hash"),
                lps_fingerprint=lps_device.get("lps_fingerprint"),
            )
            if not matched:
                return jsonify({"ok": False, "message": "Thiết bị không khớp chủ key"}), 403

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
            row, lps_reg, migration, _ = resolve_lps_registration(
                db, row, account_checker=account_checker, conn=conn, now_s=now_s, ip_address=ip
            )

        return jsonify({"ok": True, "verification_method": verification_method, **_entitlement_payload(row, ent, now_s, lps_reg, migration)})

    @bp.route("/v2/auth/register", methods=["POST"])
    def register_direct():
        """Cơ chế 2: Đăng ký trực tiếp bằng Email / Password chuẩn LPS -> cấp key & lưu chuẩn LPS."""
        data = request.get_json(silent=True) or {}
        name = str(data.get("name") or data.get("customer_name") or "").strip()
        email = normalize_email(data.get("email"))
        password = data.get("password")
        lps_verified = bool(data.get("lps_verified", data.get("email_verified", False)))
        lps_user_id = str(data.get("lps_user_id") or "").strip() or None
        machine_id = str(data.get("machine_id") or "").strip() or None
        hardware_id = str(data.get("hardware_id") or "").strip() or None
        lps_device = sanitize_lps_device_payload(data)
        software_type = str(data.get("software_type") or TARGET_SOFTWARE_TYPE).strip()
        if software_type not in SUPPORTED_PRODUCTS:
            return jsonify({"ok": False, "message": f"Sản phẩm không được hỗ trợ: {software_type}"}), 400

        if len(name) < 2:
            return jsonify({"ok": False, "message": "Họ tên cần ít nhất 2 ký tự"}), 400
        if not is_valid_email(email):
            return jsonify({"ok": False, "message": "Email không hợp lệ"}), 400
        pwd_err = validate_lps_password(password)
        if pwd_err:
            return jsonify({"ok": False, "message": pwd_err}), 400

        policy = db.get_setting(
            "direct_register_policy",
            {"default_base_duration": "Vĩnh viễn", "default_pro_trial_days": 0, "require_lps_verified": False},
        )
        if policy.get("require_lps_verified") and not lps_verified:
            return jsonify({"ok": False, "message": "Email cần xác minh OTP trên LPS Center trước khi đăng ký"}), 400

        now = now_vn()
        now_s = fmt_vn(now)
        ip = _client_ip()

        with db.transaction() as conn:
            dup = conn.execute(
                "SELECT license_key FROM licenses WHERE lower(email) = ? LIMIT 1",
                (email,),
            ).fetchone()
            if dup:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "message": "Email này đã có trong hệ thống, vui lòng đăng nhập",
                            "code": "EMAIL_EXISTS",
                        }
                    ),
                    409,
                )

            # Sinh key theo sản phẩm (CBPR- hoặc SOPR-) duy nhất
            new_key = generate_license_key(software_type)
            while conn.execute("SELECT 1 FROM licenses WHERE license_key = ?", (new_key,)).fetchone():
                new_key = generate_license_key(software_type)

            duration = str(policy.get("default_base_duration") or "Vĩnh viễn")
            exp_dt, is_base_perpetual = calculate_base_expiry_from_duration(duration, now)
            expires_str = fmt_vn(exp_dt) if exp_dt else None

            trial_days = int(policy.get("default_pro_trial_days") or 0)
            is_pro = 1 if trial_days > 0 else 0
            pro_duration = f"{trial_days} ngày" if trial_days > 0 else None
            pro_exp_dt = (now + timedelta(days=trial_days)) if trial_days > 0 else None
            pro_expires_str = fmt_vn(pro_exp_dt) if pro_exp_dt else None
            pro_downgrade_at = pro_exp_dt.isoformat() if (pro_exp_dt and (is_base_perpetual or (exp_dt and pro_exp_dt < exp_dt))) else None

            has_device = bool(machine_id or hardware_id or lps_device.get("lps_hwid_hash") or lps_device.get("lps_fingerprint"))
            row_data: dict[str, Any] = {
                "license_key": new_key,
                "source_type": "DIRECT_REGISTER",
                "software_type": software_type,
                "created_by": "self_register",
                "created_at": now_s,
                "customer_name": name,
                "email": email,
                "email_verified": 1 if lps_verified else 0,
                "password_plaintext": password,
                "password_hash": generate_password_hash(password),
                "auth_mode": "EMAIL_PASSWORD",
                "activated": 1 if has_device else 0,
                "activated_at": now_s if has_device else None,
                "duration": duration,
                "expires_at": expires_str,
                "is_base_perpetual": 1 if is_base_perpetual else 0,
                "is_pro": is_pro,
                "pro_duration": pro_duration,
                "pro_expires_at": pro_expires_str,
                "is_pro_perpetual": 0,
                "pro_downgrade_at": pro_downgrade_at,
                "pro_expired": 0,
                "revoked": 0,
                "legacy_machine_id": machine_id,
                "legacy_hardware_id": hardware_id,
                "legacy_status": "activated" if has_device else None,
                "last_seen_at": now_s,
                "last_ip": ip,
                "profile_updated_at": now_s,
                "lps_user_id": lps_user_id,
                "lps_tier": "PRO" if is_pro else "BASIC",
                "lps_sync_status": "READY_TO_SYNC",
                "updated_at": now_s,
            }
            if lps_device:
                for field, val in lps_device.items():
                    if val not in (None, ""):
                        row_data[field] = val
                if any(k.startswith("lps_") for k in lps_device):
                    row_data["lps_device_updated_at"] = now_s

            cols = list(row_data.keys())
            placeholders = ", ".join(["?"] * len(cols))
            conn.execute(f"INSERT INTO licenses ({', '.join(cols)}) VALUES ({placeholders})", [row_data[c] for c in cols])

            db.record_transaction(
                license_key=new_key,
                event_type="NEW_PURCHASE",
                customer_name=row_data.get("customer_name") or "",
                email=email,
                source_type="DIRECT_REGISTER",
                package_label=row_data.get("pro_duration") if is_pro else (row_data.get("duration") or "Vĩnh viễn"),
                days_added=0,
                old_pro_expires_at=None,
                new_pro_expires_at=row_data.get("pro_expires_at") if is_pro else None,
                amount_vnd=0,
                note="Khách đăng ký trực tiếp từ app",
                actor="client",
                created_at=now_s,
                conn=conn,
            )

            db.log_audit(
                actor="client",
                action="DIRECT_REGISTER",
                target_key=new_key,
                ip_address=ip,
                details={"email": email, "lps_verified": lps_verified, "has_lps_device": bool(lps_device)},
                conn=conn,
            )

        ent = evaluate_entitlement(row_data, now=now)
        row_data, lps_reg, migration, _ = resolve_lps_registration(
            db, row_data, account_checker=account_checker, now_s=now_s, ip_address=ip
        )
        return jsonify({"ok": True, **_entitlement_payload(row_data, ent, now_s, lps_reg, migration)}), 201

    @bp.route("/v2/auth/login", methods=["POST"])
    def login_direct():
        """Đăng nhập trực tiếp bằng Email / Password cho khách đăng ký trực tiếp hoặc đã bổ sung mật khẩu."""
        data = request.get_json(silent=True) or {}
        email = normalize_email(data.get("email"))
        password = str(data.get("password") or "")
        machine_id = data.get("machine_id")
        hardware_id = data.get("hardware_id")
        lps_device = sanitize_lps_device_payload(data)

        if not is_valid_email(email) or not password:
            return jsonify({"ok": False, "message": "Thiếu email hoặc mật khẩu"}), 400

        now = now_vn()
        now_s = fmt_vn(now)
        ip = _client_ip()

        with db.transaction() as conn:
            row = row_to_dict(
                conn.execute(
                    "SELECT * FROM licenses WHERE lower(email) = ? ORDER BY updated_at DESC LIMIT 1",
                    (email,),
                ).fetchone()
            )
            if not row or not row.get("password_hash") or not check_password_hash(row["password_hash"], password):
                return jsonify({"ok": False, "message": "Sai email hoặc mật khẩu"}), 401
            if row.get("revoked"):
                return jsonify({"ok": False, "message": "Tài khoản / bản quyền đã bị thu hồi"}), 403

            # Nếu chưa gắn thiết bị thì gắn thiết bị hiện tại; nếu đã gắn thì kiểm tra khớp trước khi cập nhật
            has_bound = bool(row.get("legacy_machine_id") or row.get("legacy_hardware_id") or row.get("lps_hwid_hash"))
            incoming_any = bool(machine_id or hardware_id or lps_device.get("lps_hwid_hash"))
            if incoming_any:
                if not has_bound:
                    updates: dict[str, Any] = {
                        "activated": 1,
                        "activated_at": row.get("activated_at") or now_s,
                        "legacy_machine_id": str(machine_id).strip() if machine_id else None,
                        "legacy_hardware_id": str(hardware_id).strip() if hardware_id else None,
                        "last_seen_at": now_s,
                        "last_ip": ip,
                        "updated_at": now_s,
                    }
                    for field, val in lps_device.items():
                        if val not in (None, ""):
                            updates[field] = val
                    if any(k.startswith("lps_") for k in lps_device):
                        updates["lps_device_updated_at"] = now_s
                    set_sql = ", ".join(f"{k} = ?" for k in updates)
                    conn.execute(f"UPDATE licenses SET {set_sql} WHERE license_key = ?", [*updates.values(), row["license_key"]])
                    row = {**row, **updates}
                else:
                    matched, matched_by = match_device_ownership(
                        row,
                        machine_id=machine_id,
                        hardware_id=hardware_id,
                        lps_hwid_hash=lps_device.get("lps_hwid_hash"),
                        lps_fingerprint=lps_device.get("lps_fingerprint"),
                    )
                    if not matched:
                        return jsonify({"ok": False, "message": "Tài khoản đã kích hoạt trên thiết bị khác"}), 403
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

            ent = evaluate_entitlement(row, now=now)
            if ent["base_expired"]:
                return jsonify({"ok": False, "expired": True, "message": "Bản quyền đã hết hạn"}), 403
            row, lps_reg, migration, _ = resolve_lps_registration(
                db, row, account_checker=account_checker, conn=conn, now_s=now_s, ip_address=ip
            )

        return jsonify({"ok": True, **_entitlement_payload(row, ent, now_s, lps_reg, migration)})

    return bp
