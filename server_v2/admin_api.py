# -*- coding: utf-8 -*-
"""Admin REST API (/admin/api/*) có bảo vệ đăng nhập phiên, CSRF token, rate limit và audit log."""
from __future__ import annotations

import json
import os
import secrets
import time
from collections import Counter, defaultdict, deque
from datetime import timedelta
from functools import wraps
from typing import Any

from flask import Blueprint, jsonify, request, send_from_directory, session
from werkzeug.security import check_password_hash, generate_password_hash

from .backup_service import create_json_backup, list_backups
from .config import DEFAULT_LPS_CUBASE_MAPPING, DEFAULT_LPS_REGISTRATION_POLICY, ServerConfig, TARGET_SOFTWARE_TYPE
from .db import Database, row_to_dict
from .importer import analyze_import, execute_import
from .legacy_api import resolve_lps_registration
from .license_logic import (
    build_lps_registration_signal,
    calculate_base_expiry_from_duration,
    evaluate_entitlement,
    fmt_vn,
    generate_cbpr_key,
    is_valid_email,
    normalize_email,
    normalize_key,
    now_vn,
    parse_vn_datetime,
    validate_lps_password,
)
from .lps_sync import LpsAccountChecker, LpsAdminClient, downgrade_expired_pro, sync_licenses

LOGIN_WINDOW_SEC = 300
LOGIN_MAX_ATTEMPTS = 10


def _client_ip() -> str:
    return (request.headers.get("X-Real-IP") or request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()


def _parse_json_safe(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _serialize_license_summary(row: dict[str, Any], now, reg_policy: dict[str, Any] | None = None) -> dict[str, Any]:
    ent = evaluate_entitlement(row, now=now)
    reg = build_lps_registration_signal(row, policy=reg_policy)
    return {
        "license_key": row["license_key"],
        "source_type": row["source_type"],
        "software_type": row["software_type"],
        "customer_name": row.get("customer_name") or "",
        "email": row.get("email"),
        "email_verified": bool(row.get("email_verified")),
        "has_password": bool(row.get("password_plaintext") or row.get("password_hash")),
        "auth_mode": row.get("auth_mode"),
        "activated": bool(row.get("activated")),
        "activated_at": row.get("activated_at"),
        "duration": row.get("duration"),
        "expires_at": row.get("expires_at"),
        "is_base_perpetual": ent["base_perpetual"],
        "base_expired": ent["base_expired"],
        "is_pro": ent["is_pro_active"],
        "pro_duration": row.get("pro_duration"),
        "pro_expires_at": row.get("pro_expires_at"),
        "is_pro_perpetual": ent["is_pro_perpetual"],
        "pro_days_remaining": ent["pro_days_remaining"],
        "pro_status": ent["pro_status"],
        "pro_downgrade_at": ent["pro_downgrade_at"] or row.get("pro_downgrade_at"),
        "revoked": bool(row.get("revoked")),
        "skip_lps_registration": bool(row.get("skip_lps_registration")),
        "has_lps_account": reg["has_lps_account"],
        "will_show_lps_form": reg["show_form"],
        "has_legacy_device": bool(row.get("legacy_machine_id") or row.get("legacy_hardware_id")),
        "has_lps_device": bool(row.get("lps_hwid_hash") or row.get("lps_fingerprint")),
        "has_lps_hwinfo": bool(row.get("lps_hardware_info_json")),
        "lps_device_name": row.get("lps_device_name"),
        "lps_hwid_hash": row.get("lps_hwid_hash"),
        "lps_tier": row.get("lps_tier") or ent["lps_tier"],
        "lps_sync_status": row.get("lps_sync_status"),
        "lps_license_id": row.get("lps_license_id"),
        "lps_license_key": row.get("lps_license_key"),
        "lps_synced_at": row.get("lps_synced_at"),
        "lps_sync_error": row.get("lps_sync_error"),
        "last_seen_at": row.get("last_seen_at"),
        "last_app_version": row.get("last_app_version"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _serialize_license_detail(row: dict[str, Any], now, reg_policy: dict[str, Any] | None = None) -> dict[str, Any]:
    base = _serialize_license_summary(row, now, reg_policy=reg_policy)
    base.update(
        {
            "created_by": row.get("created_by"),
            "legacy_machine_id": row.get("legacy_machine_id"),
            "legacy_hardware_id": row.get("legacy_hardware_id"),
            "legacy_hardware_info": _parse_json_safe(row.get("legacy_hardware_info_json")),
            "legacy_status": row.get("legacy_status"),
            "lps_fingerprint": row.get("lps_fingerprint"),
            "lps_hardware_info": _parse_json_safe(row.get("lps_hardware_info_json")),
            "lps_motherboard_uuid": row.get("lps_motherboard_uuid"),
            "lps_platform": row.get("lps_platform"),
            "lps_arch": row.get("lps_arch"),
            "lps_is_vm": None if row.get("lps_is_vm") is None else bool(row.get("lps_is_vm")),
            "lps_vm_vendor": row.get("lps_vm_vendor"),
            "lps_device_updated_at": row.get("lps_device_updated_at"),
            "lps_user_id": row.get("lps_user_id"),
            "lps_license_pro_old": row.get("lps_license_pro_old"),
            "lps_downgraded_at": row.get("lps_downgraded_at"),
            "last_ip": row.get("last_ip"),
            "profile_updated_at": row.get("profile_updated_at"),
            "notes": row.get("notes") or "",
        }
    )
    return base


def create_admin_api_blueprint(
    db: Database,
    config: ServerConfig,
    account_checker: LpsAccountChecker | None = None,
) -> Blueprint:
    bp = Blueprint("admin_api", __name__, url_prefix="/admin/api")
    login_attempts: dict[str, deque[float]] = defaultdict(deque)
    # Phiên LPS Admin lưu riêng trong RAM theo session_sid, không ghi DB
    lps_clients: dict[str, LpsAdminClient] = {}

    def _get_reg_policy() -> dict[str, Any]:
        return {**DEFAULT_LPS_REGISTRATION_POLICY, **(db.get_setting("lps_registration_policy") or {})}

    def _get_lps_client() -> LpsAdminClient | None:
        sid = session.get("sid")
        if not sid:
            return None
        return lps_clients.get(sid)

    def require_admin(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not session.get("admin_user"):
                return jsonify({"ok": False, "message": "Chưa đăng nhập quản trị"}), 401
            if request.method in ("POST", "PUT", "PATCH", "DELETE"):
                token = request.headers.get("X-CSRF-Token") or ""
                expected = session.get("csrf_token") or ""
                if not expected or not secrets.compare_digest(token, expected):
                    return jsonify({"ok": False, "message": "Thiếu hoặc sai CSRF token"}), 403
            return fn(*args, **kwargs)

        return wrapper

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------
    @bp.route("/me", methods=["GET"])
    def me():
        user = session.get("admin_user")
        if not user:
            return jsonify({"authenticated": False})
        client = _get_lps_client()
        return jsonify(
            {
                "authenticated": True,
                "username": user,
                "csrf_token": session.get("csrf_token"),
                "lps_connected": bool(client and client.authenticated),
                "lps_admin_email": client.admin_email if (client and client.authenticated) else "",
                "server_time": fmt_vn(now_vn()),
            }
        )

    @bp.route("/login", methods=["POST"])
    def login():
        ip = _client_ip()
        now_mono = time.monotonic()
        q = login_attempts[ip]
        while q and now_mono - q[0] > LOGIN_WINDOW_SEC:
            q.popleft()
        if len(q) >= LOGIN_MAX_ATTEMPTS:
            return jsonify({"ok": False, "message": "Thử đăng nhập quá nhiều lần, vui lòng đợi 5 phút"}), 429

        data = request.get_json(silent=True) or {}
        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        if not username or not password:
            return jsonify({"ok": False, "message": "Nhập tên đăng nhập và mật khẩu"}), 400

        with db.transaction() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM admin_users WHERE username = ?", (username,)).fetchone())
            if not row or not check_password_hash(row["password_hash"], password):
                q.append(now_mono)
                db.log_audit(actor=username or "unknown", action="ADMIN_LOGIN_FAILED", ip_address=ip, conn=conn)
                return jsonify({"ok": False, "message": "Sai tài khoản hoặc mật khẩu"}), 401
            now_s = fmt_vn(now_vn())
            conn.execute("UPDATE admin_users SET last_login_at = ? WHERE username = ?", (now_s, username))
            db.log_audit(actor=username, action="ADMIN_LOGIN", ip_address=ip, conn=conn)

        session.clear()
        session.permanent = True
        session["admin_user"] = username
        session["sid"] = secrets.token_hex(16)
        session["csrf_token"] = secrets.token_hex(24)
        return jsonify(
            {
                "ok": True,
                "username": username,
                "csrf_token": session["csrf_token"],
            }
        )

    @bp.route("/logout", methods=["POST"])
    @require_admin
    def logout():
        sid = session.get("sid")
        if sid:
            lps_clients.pop(sid, None)
        db.log_audit(actor=session.get("admin_user", "admin"), action="ADMIN_LOGOUT", ip_address=_client_ip())
        session.clear()
        return jsonify({"ok": True})

    @bp.route("/change-password", methods=["POST"])
    @require_admin
    def change_password():
        data = request.get_json(silent=True) or {}
        cur_pwd = str(data.get("current_password") or "")
        new_pwd = str(data.get("new_password") or "")
        if len(new_pwd) < 8:
            return jsonify({"ok": False, "message": "Mật khẩu mới cần ít nhất 8 ký tự"}), 400
        username = session["admin_user"]
        with db.transaction() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM admin_users WHERE username = ?", (username,)).fetchone())
            if not row or not check_password_hash(row["password_hash"], cur_pwd):
                return jsonify({"ok": False, "message": "Mật khẩu hiện tại không đúng"}), 400
            conn.execute(
                "UPDATE admin_users SET password_hash = ? WHERE username = ?",
                (generate_password_hash(new_pwd), username),
            )
            db.log_audit(actor=username, action="ADMIN_CHANGE_PASSWORD", ip_address=_client_ip(), conn=conn)
        return jsonify({"ok": True, "message": "Đã đổi mật khẩu quản trị"})

    # ------------------------------------------------------------------
    # Dashboard Stats
    # ------------------------------------------------------------------
    @bp.route("/stats", methods=["GET"])
    @require_admin
    def stats():
        now = now_vn()
        reg_policy = _get_reg_policy()
        with db.readonly() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM licenses").fetchall()]
            last_import = row_to_dict(conn.execute("SELECT * FROM import_jobs ORDER BY id DESC LIMIT 1").fetchone())

        sync_counts: Counter[str] = Counter()
        source_counts: Counter[str] = Counter()
        pro_counts: Counter[str] = Counter()
        activated = unactivated = revoked = 0
        has_email = email_verified = has_password = has_lps_device = has_lps_hw8 = 0
        has_lps_account = exempt_reg = will_show_form = 0
        expiring_7d = expiring_30d = due_downgrade = 0

        for r in rows:
            ent = evaluate_entitlement(r, now=now)
            reg = build_lps_registration_signal(r, policy=reg_policy)
            sync_counts[r.get("lps_sync_status") or "PENDING_EMAIL"] += 1
            source_counts[r.get("source_type") or "LEGACY_IMPORT"] += 1
            if r.get("revoked"):
                revoked += 1
            if r.get("activated"):
                activated += 1
            else:
                unactivated += 1
            if r.get("email"):
                has_email += 1
            if r.get("email_verified"):
                email_verified += 1
            if r.get("password_plaintext") or r.get("password_hash"):
                has_password += 1
            if r.get("lps_hwid_hash") or r.get("lps_fingerprint"):
                has_lps_device += 1
            if r.get("lps_hardware_info_json"):
                has_lps_hw8 += 1
            if reg["has_lps_account"]:
                has_lps_account += 1
            if reg["exempt"]:
                exempt_reg += 1
            if reg["show_form"]:
                will_show_form += 1

            ps = ent["pro_status"]
            pro_counts[ps] += 1
            if ps == "ACTIVE" and ent["pro_days_remaining"] is not None:
                if ent["pro_days_remaining"] <= 7:
                    expiring_7d += 1
                if ent["pro_days_remaining"] <= 30:
                    expiring_30d += 1

            if r.get("lps_sync_status") == "SYNCED" and r.get("lps_tier") == "PRO" and r.get("pro_downgrade_at"):
                dt = parse_vn_datetime(r["pro_downgrade_at"])
                if dt is not None and dt <= now:
                    due_downgrade += 1

        backups = list_backups(config.backup_dir)
        client = _get_lps_client()
        total = len(rows)
        return jsonify(
            {
                "ok": True,
                "server_time": fmt_vn(now),
                "total_keys": total,
                "activated_keys": activated,
                "unactivated_keys": unactivated,
                "revoked_keys": revoked,
                "has_email": has_email,
                "missing_email": total - has_email,
                "email_verified": email_verified,
                "has_password": has_password,
                "has_lps_device": has_lps_device,
                "has_lps_hwinfo": has_lps_hw8,
                "sync_counts": dict(sync_counts),
                "source_counts": dict(source_counts),
                "pro_counts": {
                    "active_dated": pro_counts["ACTIVE"],
                    "perpetual": pro_counts["PERPETUAL"],
                    "expired": pro_counts["EXPIRED"],
                    "none": pro_counts["NONE"],
                    "expiring_7d": expiring_7d,
                    "expiring_30d": expiring_30d,
                    "due_downgrade": due_downgrade,
                },
                "last_import": last_import,
                "last_backup": backups[0] if backups else None,
                "total_backups": len(backups),
                "lps_connected": bool(client and client.authenticated),
                "lps_admin_email": client.admin_email if (client and client.authenticated) else "",
                "lps_live_checker_ready": bool(account_checker and account_checker.is_configured()),
                "lps_registration_policy": reg_policy,
                "has_lps_account": has_lps_account,
                "exempt_registration": exempt_reg,
                "will_show_lps_form": will_show_form,
            }
        )

    @bp.route("/lps-registration/toggle", methods=["POST"])
    @require_admin
    def toggle_lps_registration():
        data = request.get_json(silent=True) or {}
        cur = _get_reg_policy()
        new_enabled = bool(data["enabled"]) if "enabled" in data else (not bool(cur.get("enabled", True)))
        cur["enabled"] = new_enabled
        if "prompt_mode" in data and data["prompt_mode"] in ("mandatory", "optional"):
            cur["prompt_mode"] = data["prompt_mode"]
        db.set_setting("lps_registration_policy", cur)
        db.log_audit(
            actor=session["admin_user"],
            action="TOGGLE_LPS_REGISTRATION_FORM",
            ip_address=_client_ip(),
            details={"enabled": new_enabled, "prompt_mode": cur.get("prompt_mode")},
        )
        return jsonify({"ok": True, "lps_registration_policy": cur})

    # ------------------------------------------------------------------
    # Import JSON Backup
    # ------------------------------------------------------------------
    def _read_import_request():
        mode = "insert_only"
        filename = "upload.json"
        if request.files and "file" in request.files:
            f = request.files["file"]
            filename = os.path.basename(f.filename or "upload.json")
            mode = (request.form.get("mode") or "insert_only").strip()
            raw_bytes = f.read()
            raw_data = json.loads(raw_bytes.decode("utf-8-sig"))
        else:
            body = request.get_json(silent=True) or {}
            mode = str(body.get("mode") or "insert_only").strip()
            filename = os.path.basename(str(body.get("filename") or "upload.json"))
            raw_data = body.get("data")
            if raw_data is None:
                raise ValueError("Thiếu file JSON để import")
        return raw_data, filename, mode

    @bp.route("/import/preview", methods=["POST"])
    @require_admin
    def import_preview():
        try:
            raw_data, filename, mode = _read_import_request()
            plan = analyze_import(db, raw_data, mode=mode)
        except Exception as exc:
            return jsonify({"ok": False, "message": f"Không đọc được file JSON: {exc}"}), 400
        out = {k: v for k, v in plan.items() if not k.startswith("_")}
        out["filename"] = filename
        return jsonify({"ok": True, **out})

    @bp.route("/import/execute", methods=["POST"])
    @require_admin
    def import_execute():
        try:
            raw_data, filename, mode = _read_import_request()
            summary = execute_import(
                db,
                raw_data,
                filename=filename,
                mode=mode,
                actor=session["admin_user"],
                ip_address=_client_ip(),
            )
        except Exception as exc:
            return jsonify({"ok": False, "message": f"Lỗi khi import: {exc}"}), 400
        return jsonify({"ok": True, **summary})

    @bp.route("/import/history", methods=["GET"])
    @require_admin
    def import_history():
        with db.readonly() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM import_jobs ORDER BY id DESC LIMIT 50").fetchall()]
        for r in rows:
            r["details"] = _parse_json_safe(r.pop("details_json", None))
        return jsonify({"ok": True, "items": rows})

    # ------------------------------------------------------------------
    # Licenses & Customers CRUD
    # ------------------------------------------------------------------
    @bp.route("/licenses", methods=["GET"])
    @require_admin
    def list_licenses():
        now = now_vn()
        reg_policy = _get_reg_policy()
        q = (request.args.get("q") or "").strip().lower()
        flt = (request.args.get("filter") or "all").strip()
        page = max(1, int(request.args.get("page") or 1))
        page_size = min(200, max(10, int(request.args.get("page_size") or 50)))

        with db.readonly() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM licenses ORDER BY updated_at DESC, license_key ASC").fetchall()]

        items: list[dict[str, Any]] = []
        for r in rows:
            s = _serialize_license_summary(r, now, reg_policy=reg_policy)
            if q:
                hay = " ".join(
                    str(x or "").lower()
                    for x in (
                        s["license_key"],
                        s["customer_name"],
                        s["email"],
                        s["lps_hwid_hash"],
                        r.get("legacy_machine_id"),
                        r.get("legacy_hardware_id"),
                        s["lps_device_name"],
                        s["lps_license_key"],
                    )
                )
                if q not in hay:
                    continue

            if flt == "no_email" and s["email"]:
                continue
            elif flt == "ready_sync" and s["lps_sync_status"] not in ("READY_TO_SYNC", "ERROR"):
                continue
            elif flt == "synced" and s["lps_sync_status"] not in ("SYNCED", "DOWNGRADED"):
                continue
            elif flt == "direct" and s["source_type"] != "DIRECT_REGISTER":
                continue
            elif flt == "pro_active" and not s["is_pro"]:
                continue
            elif flt == "pro_expiring_30d" and not (
                s["pro_status"] == "ACTIVE" and s["pro_days_remaining"] is not None and s["pro_days_remaining"] <= 30
            ):
                continue
            elif flt == "pro_expired" and s["pro_status"] != "EXPIRED":
                continue
            elif flt == "no_lps_device" and s["has_lps_device"]:
                continue
            elif flt == "error" and s["lps_sync_status"] not in ("ERROR", "SYNCING", "DOWNGRADING"):
                continue
            elif flt == "revoked" and not s["revoked"]:
                continue

            items.append(s)

        total = len(items)
        start = (page - 1) * page_size
        paged = items[start : start + page_size]
        return jsonify(
            {
                "ok": True,
                "total": total,
                "page": page,
                "page_size": page_size,
                "pages": max(1, (total + page_size - 1) // page_size),
                "items": paged,
            }
        )

    @bp.route("/licenses", methods=["POST"])
    @require_admin
    def create_license():
        data = request.get_json(silent=True) or {}
        customer_name = str(data.get("customer_name") or "").strip()
        email = normalize_email(data.get("email")) or None
        password = data.get("password")
        duration = str(data.get("duration") or "Vĩnh viễn").strip()
        is_pro = bool(data.get("is_pro", False))
        is_pro_perpetual = bool(data.get("is_pro_perpetual", False))
        pro_days = int(data.get("pro_days") or 0)
        notes = str(data.get("notes") or "").strip()

        if email and not is_valid_email(email):
            return jsonify({"ok": False, "message": "Email không hợp lệ"}), 400
        if password:
            err = validate_lps_password(password)
            if err:
                return jsonify({"ok": False, "message": err}), 400

        now = now_vn()
        now_s = fmt_vn(now)
        exp_dt, is_base_perp = calculate_base_expiry_from_duration(duration, now)
        expires_str = fmt_vn(exp_dt) if exp_dt else None

        pro_expires_str = None
        pro_duration = None
        if is_pro:
            if is_pro_perpetual:
                pro_duration = "Vĩnh viễn"
                pro_expires_str = fmt_vn(now + timedelta(days=36500))
            elif pro_days > 0:
                pro_duration = f"{pro_days} ngày"
                pro_expires_str = fmt_vn(now + timedelta(days=pro_days))
            else:
                return jsonify({"ok": False, "message": "Chọn số ngày Pro > 0 hoặc Pro vĩnh viễn"}), 400

        with db.transaction() as conn:
            key = normalize_key(data.get("license_key")) or generate_cbpr_key()
            if not key.startswith("CBPR-"):
                return jsonify({"ok": False, "message": "Key phải bắt đầu bằng CBPR-"}), 400
            if conn.execute("SELECT 1 FROM licenses WHERE license_key = ?", (key,)).fetchone():
                return jsonify({"ok": False, "message": f"Key {key} đã tồn tại"}), 409

            row_data: dict[str, Any] = {
                "license_key": key,
                "source_type": "ADMIN_CREATED",
                "software_type": TARGET_SOFTWARE_TYPE,
                "created_by": session["admin_user"],
                "created_at": now_s,
                "customer_name": customer_name,
                "email": email,
                "email_verified": 1 if data.get("email_verified") else 0,
                "password_plaintext": password or None,
                "password_hash": generate_password_hash(password) if password else None,
                "auth_mode": "EMAIL_PASSWORD" if (email and password) else ("KEY_WITH_EMAIL" if email else "KEY_ONLY"),
                "activated": 0,
                "duration": duration,
                "expires_at": expires_str,
                "is_base_perpetual": 1 if is_base_perp else 0,
                "is_pro": 1 if is_pro else 0,
                "pro_duration": pro_duration,
                "pro_expires_at": pro_expires_str,
                "is_pro_perpetual": 1 if (is_pro and is_pro_perpetual) else 0,
                "pro_expired": 0,
                "revoked": 0,
                "lps_tier": "PRO" if is_pro else "BASIC",
                "lps_sync_status": "READY_TO_SYNC" if email else "PENDING_EMAIL",
                "notes": notes,
                "updated_at": now_s,
            }
            ent = evaluate_entitlement(row_data, now=now)
            row_data["pro_downgrade_at"] = ent["pro_downgrade_at"]

            cols = list(row_data.keys())
            conn.execute(
                f"INSERT INTO licenses ({', '.join(cols)}) VALUES ({', '.join(['?'] * len(cols))})",
                [row_data[c] for c in cols],
            )
            db.log_audit(
                actor=session["admin_user"],
                action="ADMIN_CREATE_KEY",
                target_key=key,
                ip_address=_client_ip(),
                details={"email": email, "duration": duration, "is_pro": is_pro, "pro_days": pro_days},
                conn=conn,
            )
        return jsonify({"ok": True, "item": _serialize_license_detail(row_data, now)}), 201

    @bp.route("/licenses/<key>", methods=["GET"])
    @require_admin
    def get_license_detail(key: str):
        norm = normalize_key(key)
        now = now_vn()
        with db.readonly() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (norm,)).fetchone())
            if not row:
                return jsonify({"ok": False, "message": "Không tìm thấy key"}), 404
            audits = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM audit_logs WHERE target_key = ? ORDER BY id DESC LIMIT 30",
                    (norm,),
                ).fetchall()
            ]
        for a in audits:
            a["details"] = _parse_json_safe(a.pop("details_json", None))
        return jsonify({"ok": True, "item": _serialize_license_detail(row, now, reg_policy=_get_reg_policy()), "audit_logs": audits})

    @bp.route("/licenses/<key>/check-lps", methods=["POST"])
    @require_admin
    def check_license_on_lps(key: str):
        """Kiểm tra trực tiếp tài khoản LPS cho email của key này (bỏ qua cache)."""
        norm = normalize_key(key)
        now = now_vn()
        now_s = fmt_vn(now)
        with db.readonly() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (norm,)).fetchone())
        if not row:
            return jsonify({"ok": False, "message": "Không tìm thấy key"}), 404
        if not row.get("email"):
            return jsonify({"ok": False, "message": "Key này chưa có email để kiểm tra trên LPS Center"}), 400
        if account_checker is None or not account_checker.is_configured():
            return jsonify({"ok": False, "message": "Chưa kết nối phiên Admin/Staff LPS Center (đăng nhập ở tab Đồng bộ LPS)"}), 400

        updated_row, lps_reg, _, live_res = resolve_lps_registration(
            db,
            row,
            account_checker=account_checker,
            now_s=now_s,
            ip_address=_client_ip(),
            force_live=True,
        )
        db.log_audit(
            actor=session["admin_user"],
            action="ADMIN_CHECK_LPS_ACCOUNT",
            target_key=norm,
            ip_address=_client_ip(),
            details=live_res,
        )
        return jsonify(
            {
                "ok": True,
                "live_check": live_res,
                "lps_registration": lps_reg,
                "item": _serialize_license_detail(updated_row, now, reg_policy=_get_reg_policy()),
            }
        )

    @bp.route("/licenses/<key>/reveal-password", methods=["POST"])
    @require_admin
    def reveal_password(key: str):
        norm = normalize_key(key)
        with db.transaction() as conn:
            row = row_to_dict(conn.execute("SELECT license_key, password_plaintext FROM licenses WHERE license_key = ?", (norm,)).fetchone())
            if not row:
                return jsonify({"ok": False, "message": "Không tìm thấy key"}), 404
            db.log_audit(
                actor=session["admin_user"],
                action="REVEAL_PASSWORD",
                target_key=norm,
                ip_address=_client_ip(),
                conn=conn,
            )
        return jsonify({"ok": True, "password_plaintext": row.get("password_plaintext") or ""})

    @bp.route("/licenses/<key>", methods=["PATCH"])
    @require_admin
    def update_license(key: str):
        norm = normalize_key(key)
        data = request.get_json(silent=True) or {}
        now = now_vn()
        now_s = fmt_vn(now)

        with db.transaction() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (norm,)).fetchone())
            if not row:
                return jsonify({"ok": False, "message": "Không tìm thấy key"}), 404

            updates: dict[str, Any] = {"updated_at": now_s}
            changed_fields: list[str] = []

            if "customer_name" in data:
                updates["customer_name"] = str(data["customer_name"] or "").strip()
                changed_fields.append("customer_name")

            if "notes" in data:
                updates["notes"] = str(data["notes"] or "").strip()
                changed_fields.append("notes")

            if "email" in data:
                new_email = normalize_email(data["email"]) or None
                if new_email and not is_valid_email(new_email):
                    return jsonify({"ok": False, "message": "Email không hợp lệ"}), 400
                updates["email"] = new_email
                updates["profile_updated_at"] = now_s
                changed_fields.append("email")
                if new_email and row.get("lps_sync_status") == "PENDING_EMAIL":
                    updates["lps_sync_status"] = "READY_TO_SYNC"
                    updates["auth_mode"] = "KEY_WITH_EMAIL" if row.get("auth_mode") == "KEY_ONLY" else row.get("auth_mode")
                elif not new_email and row.get("lps_sync_status") in ("READY_TO_SYNC", "ERROR"):
                    updates["lps_sync_status"] = "PENDING_EMAIL"
                if account_checker:
                    account_checker.clear_cache(new_email or row.get("email"))

            if "skip_lps_registration" in data:
                updates["skip_lps_registration"] = 1 if data["skip_lps_registration"] else 0
                changed_fields.append("skip_lps_registration")

            if "email_verified" in data:
                updates["email_verified"] = 1 if data["email_verified"] else 0
                changed_fields.append("email_verified")

            if "password" in data and data["password"] not in (None, ""):
                pwd = str(data["password"])
                err = validate_lps_password(pwd)
                if err:
                    return jsonify({"ok": False, "message": err}), 400
                updates["password_plaintext"] = pwd
                updates["password_hash"] = generate_password_hash(pwd)
                updates["profile_updated_at"] = now_s
                changed_fields.append("password")

            if "revoked" in data:
                updates["revoked"] = 1 if data["revoked"] else 0
                changed_fields.append("revoked")

            if "expires_at" in data:
                exp_val = str(data["expires_at"] or "").strip() or None
                if exp_val and parse_vn_datetime(exp_val) is None:
                    return jsonify({"ok": False, "message": "Định dạng expires_at không hợp lệ (YYYY-MM-DD HH:MM:SS)"}), 400
                updates["expires_at"] = exp_val
                dt = parse_vn_datetime(exp_val)
                updates["is_base_perpetual"] = 1 if (dt and dt.year >= 2100) else 0
                changed_fields.append("expires_at")

            if "is_base_perpetual" in data and data["is_base_perpetual"]:
                updates["is_base_perpetual"] = 1
                updates["duration"] = "Vĩnh viễn"
                updates["expires_at"] = fmt_vn(now + timedelta(days=36500))
                changed_fields.append("is_base_perpetual")

            # Cập nhật Pro
            if "is_pro" in data:
                updates["is_pro"] = 1 if data["is_pro"] else 0
                if not data["is_pro"]:
                    updates["is_pro_perpetual"] = 0
                changed_fields.append("is_pro")

            if "is_pro_perpetual" in data:
                if data["is_pro_perpetual"]:
                    updates["is_pro"] = 1
                    updates["is_pro_perpetual"] = 1
                    updates["pro_duration"] = "Vĩnh viễn"
                    updates["pro_expires_at"] = fmt_vn(now + timedelta(days=36500))
                    updates["pro_expired"] = 0
                else:
                    updates["is_pro_perpetual"] = 0
                changed_fields.append("is_pro_perpetual")

            if "pro_expires_at" in data and not data.get("is_pro_perpetual"):
                pe_val = str(data["pro_expires_at"] or "").strip() or None
                if pe_val and parse_vn_datetime(pe_val) is None:
                    return jsonify({"ok": False, "message": "Định dạng pro_expires_at không hợp lệ (YYYY-MM-DD HH:MM:SS)"}), 400
                updates["pro_expires_at"] = pe_val
                if pe_val:
                    pe_dt = parse_vn_datetime(pe_val)
                    if pe_dt and pe_dt > now:
                        updates["is_pro"] = 1
                        updates["pro_expired"] = 0
                changed_fields.append("pro_expires_at")

            if "pro_add_days" in data and int(data["pro_add_days"] or 0) > 0:
                add_days = int(data["pro_add_days"])
                cur_ent = evaluate_entitlement({**row, **updates}, now=now)
                base_start = cur_ent["pro_expires_dt"] if (cur_ent["is_pro_active"] and cur_ent["pro_expires_dt"]) else now
                new_pe = base_start + timedelta(days=add_days)
                updates["is_pro"] = 1
                updates["is_pro_perpetual"] = 0
                updates["pro_expired"] = 0
                updates["pro_expires_at"] = fmt_vn(new_pe)
                updates["pro_duration"] = f"+{add_days} ngày"
                changed_fields.append(f"pro_add_days:{add_days}")

            if "lps_sync_status" in data:
                allowed_statuses = ("PENDING_EMAIL", "READY_TO_SYNC", "SYNCED", "DOWNGRADED", "EXPIRED_SKIP", "ERROR")
                st = str(data["lps_sync_status"]).strip()
                if st not in allowed_statuses:
                    return jsonify({"ok": False, "message": "Trạng thái đồng bộ không hợp lệ"}), 400
                updates["lps_sync_status"] = st
                if st == "READY_TO_SYNC":
                    updates["lps_sync_error"] = None
                changed_fields.append("lps_sync_status")

            merged = {**row, **updates}
            ent = evaluate_entitlement(merged, now=now)
            updates["pro_downgrade_at"] = ent["pro_downgrade_at"]
            if merged.get("lps_sync_status") not in ("SYNCED", "DOWNGRADED"):
                updates["lps_tier"] = ent["lps_tier"]

            set_sql = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(f"UPDATE licenses SET {set_sql} WHERE license_key = ?", [*updates.values(), norm])
            final_row = {**row, **updates}

            db.log_audit(
                actor=session["admin_user"],
                action="ADMIN_UPDATE_LICENSE",
                target_key=norm,
                ip_address=_client_ip(),
                details={"changed_fields": changed_fields},
                conn=conn,
            )

        return jsonify({"ok": True, "item": _serialize_license_detail(final_row, now, reg_policy=_get_reg_policy())})

    @bp.route("/licenses/<key>/reset-device", methods=["POST"])
    @require_admin
    def reset_device(key: str):
        norm = normalize_key(key)
        now = now_vn()
        now_s = fmt_vn(now)
        with db.transaction() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (norm,)).fetchone())
            if not row:
                return jsonify({"ok": False, "message": "Không tìm thấy key"}), 404
            conn.execute(
                """
                UPDATE licenses
                SET activated = 0, legacy_status = 'inactive',
                    legacy_machine_id = NULL, legacy_hardware_id = NULL,
                    lps_fingerprint = NULL, lps_hwid_hash = NULL, lps_hardware_info_json = NULL,
                    lps_motherboard_uuid = NULL, lps_device_name = NULL, lps_device_updated_at = NULL,
                    updated_at = ?
                WHERE license_key = ?
                """,
                (now_s, norm),
            )
            updated_row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (norm,)).fetchone())
            db.log_audit(
                actor=session["admin_user"],
                action="ADMIN_RESET_DEVICE",
                target_key=norm,
                ip_address=_client_ip(),
                conn=conn,
            )
        return jsonify({"ok": True, "item": _serialize_license_detail(updated_row, now)})

    # ------------------------------------------------------------------
    # LPS Center Sync & Settings
    # ------------------------------------------------------------------
    @bp.route("/lps/status", methods=["GET"])
    @require_admin
    def lps_status():
        client = _get_lps_client()
        connected = bool(client and client.authenticated)
        return jsonify(
            {
                "ok": True,
                "connected": connected,
                "admin_email": client.admin_email if connected else "",
                "lps_admin_url": config.lps_admin_url,
                "mapping": db.get_setting("lps_mapping", DEFAULT_LPS_CUBASE_MAPPING),
            }
        )

    @bp.route("/lps/login", methods=["POST"])
    @require_admin
    def lps_login():
        data = request.get_json(silent=True) or {}
        email = str(data.get("email") or "").strip()
        password = str(data.get("password") or "")
        if not email or not password:
            return jsonify({"ok": False, "message": "Nhập email và mật khẩu Admin LPS"}), 400
        client = LpsAdminClient(config.lps_admin_url)
        try:
            client.login(email, password)
        except Exception as exc:
            return jsonify({"ok": False, "message": f"Đăng nhập LPS thất bại: {exc}"}), 401
        sid = session.setdefault("sid", secrets.token_hex(16))
        lps_clients[sid] = client
        if account_checker is not None:
            account_checker.attach_client(client)
        db.log_audit(
            actor=session["admin_user"],
            action="LPS_ADMIN_LOGIN",
            ip_address=_client_ip(),
            details={"lps_admin_email": email},
        )
        return jsonify({"ok": True, "connected": True, "admin_email": email})

    @bp.route("/lps/logout", methods=["POST"])
    @require_admin
    def lps_logout():
        sid = session.get("sid")
        if sid:
            lps_clients.pop(sid, None)
        if account_checker is not None:
            account_checker.attach_client(None)
        return jsonify({"ok": True, "connected": False})

    @bp.route("/lps/sync", methods=["POST"])
    @require_admin
    def lps_sync_run():
        data = request.get_json(silent=True) or {}
        keys = data.get("keys")
        dry_run = bool(data.get("dry_run", True))
        client = _get_lps_client()
        try:
            res = sync_licenses(
                db,
                keys=keys if isinstance(keys, list) else None,
                lps_client=client,
                dry_run=dry_run,
                actor=session["admin_user"],
                ip_address=_client_ip(),
            )
        except Exception as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
        return jsonify({"ok": True, **res})

    @bp.route("/lps/downgrade", methods=["POST"])
    @require_admin
    def lps_downgrade_run():
        data = request.get_json(silent=True) or {}
        dry_run = bool(data.get("dry_run", True))
        client = _get_lps_client()
        try:
            res = downgrade_expired_pro(
                db,
                lps_client=client,
                dry_run=dry_run,
                actor=session["admin_user"],
                ip_address=_client_ip(),
            )
        except Exception as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
        return jsonify({"ok": True, **res})

    @bp.route("/settings", methods=["GET"])
    @require_admin
    def get_settings():
        return jsonify(
            {
                "ok": True,
                "lps_mapping": db.get_setting("lps_mapping", DEFAULT_LPS_CUBASE_MAPPING),
                "lps_registration_policy": _get_reg_policy(),
                "direct_register_policy": db.get_setting("direct_register_policy", {}),
                "backup_policy": db.get_setting("backup_policy", {}),
            }
        )

    @bp.route("/settings", methods=["PUT"])
    @require_admin
    def put_settings():
        data = request.get_json(silent=True) or {}
        updated_keys = []
        for k in ("lps_mapping", "lps_registration_policy", "direct_register_policy", "backup_policy"):
            if k in data and isinstance(data[k], dict):
                db.set_setting(k, data[k])
                updated_keys.append(k)
        if "lps_registration_policy" in updated_keys and account_checker is not None:
            account_checker.clear_cache()
        db.log_audit(
            actor=session["admin_user"],
            action="ADMIN_UPDATE_SETTINGS",
            ip_address=_client_ip(),
            details={"keys": updated_keys},
        )
        return jsonify({"ok": True, "updated": updated_keys})

    # ------------------------------------------------------------------
    # Backups & Audit Logs
    # ------------------------------------------------------------------
    @bp.route("/backups", methods=["GET"])
    @require_admin
    def backups_list():
        return jsonify(
            {
                "ok": True,
                "items": list_backups(config.backup_dir),
                "backup_policy": db.get_setting("backup_policy", {}),
            }
        )

    @bp.route("/backups/create", methods=["POST"])
    @require_admin
    def backups_create():
        data = request.get_json(silent=True) or {}
        include_passwords = bool(data.get("include_passwords", False))
        info = create_json_backup(
            db,
            config.backup_dir,
            include_passwords=include_passwords,
            prefix="manual",
            actor=session["admin_user"],
            ip_address=_client_ip(),
        )
        return jsonify({"ok": True, "backup": info})

    @bp.route("/backups/<filename>/download", methods=["GET"])
    @require_admin
    def backups_download(filename: str):
        safe = os.path.basename(filename)
        if safe != filename or not safe.endswith(".json") or ".." in safe:
            return jsonify({"ok": False, "message": "Tên tệp không hợp lệ"}), 400
        full = os.path.join(config.backup_dir, safe)
        if not os.path.isfile(full):
            return jsonify({"ok": False, "message": "Không tìm thấy bản sao lưu"}), 404
        db.log_audit(
            actor=session["admin_user"],
            action="BACKUP_DOWNLOADED",
            ip_address=_client_ip(),
            details={"filename": safe},
        )
        return send_from_directory(config.backup_dir, safe, as_attachment=True, download_name=safe)

    @bp.route("/audit", methods=["GET"])
    @require_admin
    def audit_list():
        action = (request.args.get("action") or "").strip()
        q = (request.args.get("q") or "").strip()
        limit = min(200, max(10, int(request.args.get("limit") or 80)))
        sql = "SELECT * FROM audit_logs WHERE 1=1"
        params: list[Any] = []
        if action:
            sql += " AND action = ?"
            params.append(action)
        if q:
            sql += " AND (target_key LIKE ? OR actor LIKE ? OR details_json LIKE ?)"
            like = f"%{q}%"
            params.extend([like, like, like])
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with db.readonly() as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        for r in rows:
            r["details"] = _parse_json_safe(r.pop("details_json", None))
        return jsonify({"ok": True, "items": rows})

    return bp
