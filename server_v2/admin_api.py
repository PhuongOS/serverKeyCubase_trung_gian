# -*- coding: utf-8 -*-
"""Admin REST API (/admin/api/*) có bảo vệ đăng nhập phiên, CSRF token, rate limit và audit log."""
from __future__ import annotations

import io
import json
import os
import secrets
import time
from collections import Counter, defaultdict, deque
from datetime import timedelta
from functools import wraps
from typing import Any

from flask import Blueprint, jsonify, request, send_file, send_from_directory, session
from werkzeug.security import check_password_hash, generate_password_hash

from .backup_service import create_json_backup, list_backups
from .config import (
    DEFAULT_LPS_CUBASE_MAPPING,
    DEFAULT_LPS_REGISTRATION_POLICY,
    DEFAULT_LPS_STUDIO_ONE_MAPPING,
    DURATION_DAYS,
    SUPPORTED_PRODUCTS,
    ServerConfig,
    TARGET_SOFTWARE_TYPE,
    VALID_LPS_REG_SCOPES,
)
from .db import Database, row_to_dict
from .excel_reports import (
    aggregate_monthly_stats,
    build_email_supplemented_workbook,
    build_monthly_keys_workbook,
)
from .importer import analyze_import, execute_import
from .legacy_api import resolve_lps_registration
from .license_logic import (
    build_lps_registration_signal,
    calculate_base_expiry_from_duration,
    compute_pro_days_remaining,
    evaluate_entitlement,
    fmt_vn,
    generate_license_key,
    get_license_reg_rule,
    is_valid_email,
    normalize_email,
    normalize_key,
    normalize_lps_registration_policy,
    now_vn,
    parse_vn_datetime,
    validate_key_prefix_for_software,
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
        "require_lps_registration": bool(row.get("require_lps_registration")),
        "lps_reg_rule": get_license_reg_rule(row),
        "has_lps_account": reg["has_lps_account"],
        "will_show_lps_form": reg["show_form"],
        "target_scope": reg["target_scope"],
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
        return normalize_lps_registration_policy(db.get_setting("lps_registration_policy"))

    def _compute_missing_email_pool_stats(conn, reg_policy: dict[str, Any]) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_no_email,
                SUM(CASE WHEN require_lps_registration = 1 AND skip_lps_registration = 0 THEN 1 ELSE 0 END) AS already_targeted,
                SUM(CASE WHEN skip_lps_registration = 1 THEN 1 ELSE 0 END) AS exempt_count,
                SUM(CASE WHEN require_lps_registration = 0 AND skip_lps_registration = 0 THEN 1 ELSE 0 END) AS available_count
            FROM licenses
            WHERE revoked = 0
              AND (email IS NULL OR TRIM(email) = '')
              AND lps_sync_status NOT IN ('SYNCED', 'DOWNGRADED')
            """
        ).fetchone()
        return {
            "total_without_email": int(row["total_no_email"] or 0),
            "already_targeted_without_email": int(row["already_targeted"] or 0),
            "exempt_without_email": int(row["exempt_count"] or 0),
            "available_without_email": int(row["available_count"] or 0),
            "current_target_scope": reg_policy.get("target_scope", "ALL"),
        }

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
        software_counts: Counter[str] = Counter()
        pro_counts: Counter[str] = Counter()
        activated = unactivated = revoked = 0
        has_email = email_verified = has_password = has_lps_device = has_lps_hw8 = 0
        has_lps_account = exempt_reg = targeted_reg = will_show_form = 0
        missing_email_targeted = missing_email_available = 0
        legacy_issued_keys = 0
        expiring_7d = expiring_30d = due_downgrade = 0

        for r in rows:
            ent = evaluate_entitlement(r, now=now)
            reg = build_lps_registration_signal(r, policy=reg_policy)
            sync_counts[r.get("lps_sync_status") or "PENDING_EMAIL"] += 1
            src = r.get("source_type") or "LEGACY_IMPORT"
            source_counts[src] += 1
            software_counts[r.get("software_type") or TARGET_SOFTWARE_TYPE] += 1
            if src == "LEGACY_ISSUED":
                legacy_issued_keys += 1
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
            if reg["targeted"]:
                targeted_reg += 1
            if reg["show_form"]:
                will_show_form += 1
            is_missing_email_pool = (
                not r.get("revoked")
                and not (r.get("email") or "").strip()
                and (r.get("lps_sync_status") or "PENDING_EMAIL") not in ("SYNCED", "DOWNGRADED")
            )
            if is_missing_email_pool:
                if r.get("skip_lps_registration"):
                    pass
                elif r.get("require_lps_registration"):
                    missing_email_targeted += 1
                else:
                    missing_email_available += 1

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
                "missing_email_targeted": missing_email_targeted,
                "missing_email_available": missing_email_available,
                "email_verified": email_verified,
                "has_password": has_password,
                "has_lps_device": has_lps_device,
                "has_lps_hwinfo": has_lps_hw8,
                "sync_counts": dict(sync_counts),
                "source_counts": dict(source_counts),
                "software_counts": dict(software_counts),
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
                "target_scope": reg_policy.get("target_scope", "ALL"),
                "has_lps_account": has_lps_account,
                "exempt_registration": exempt_reg,
                "targeted_registration": targeted_reg,
                "legacy_issued_keys": legacy_issued_keys,
                "will_show_lps_form": will_show_form,
            }
        )

    @bp.route("/stats/monthly", methods=["GET"])
    @require_admin
    def stats_monthly():
        year = (request.args.get("year") or "ALL").strip()
        source = (request.args.get("source") or "ALL").strip()
        event_type = (request.args.get("event_type") or "ALL").strip().upper()
        software_type = (request.args.get("software_type") or "ALL").strip()
        now = now_vn()
        with db.readonly() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM licenses").fetchall()]
            transactions = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM license_transactions ORDER BY created_at DESC, id DESC"
                ).fetchall()
            ]
        data = aggregate_monthly_stats(
            rows,
            transactions=transactions,
            year=year,
            source_filter=source,
            event_type=event_type,
            software_filter=software_type,
            now=now,
        )
        return jsonify({"ok": True, **data})

    @bp.route("/reports/monthly-keys.xlsx", methods=["GET"])
    @require_admin
    def export_monthly_keys_excel():
        year = (request.args.get("year") or "ALL").strip()
        month = (request.args.get("month") or "").strip()
        source = (request.args.get("source") or "ALL").strip()
        event_type = (request.args.get("event_type") or "ALL").strip().upper()
        software_type = (request.args.get("software_type") or "ALL").strip()
        now = now_vn()
        with db.readonly() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM licenses").fetchall()]
            transactions = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM license_transactions ORDER BY created_at DESC, id DESC"
                ).fetchall()
            ]
        xlsx_bytes = build_monthly_keys_workbook(
            rows,
            transactions=transactions,
            year=year,
            month=month or None,
            source_filter=source,
            event_type=event_type,
            software_filter=software_type,
            now=now,
        )
        scope_tag = month or (year if year.upper() != "ALL" else "all")
        filename = f"bao_cao_tong_hop_key_{scope_tag}_{now.strftime('%Y%m%d')}.xlsx"
        db.log_audit(
            actor=session["admin_user"],
            action="EXPORT_MONTHLY_EXCEL",
            ip_address=_client_ip(),
            details={
                "year": year,
                "month": month,
                "source": source,
                "event_type": event_type,
                "software_type": software_type,
                "filename": filename,
            },
        )
        return send_file(
            io.BytesIO(xlsx_bytes),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=filename,
        )

    @bp.route("/reports/email-supplemented.xlsx", methods=["GET"])
    @require_admin
    def export_email_supplemented_excel():
        verified_only = (request.args.get("verified_only") or "0").strip().lower() in ("1", "true", "yes")
        sync_status = (request.args.get("sync_status") or "ALL").strip().upper()
        software_type = (request.args.get("software_type") or "ALL").strip()
        include_passwords = (request.args.get("include_passwords") or "0").strip().lower() in ("1", "true", "yes")
        now = now_vn()
        with db.readonly() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM licenses").fetchall()]
        xlsx_bytes, summary = build_email_supplemented_workbook(
            rows,
            verified_only=verified_only,
            sync_status_filter=sync_status,
            software_filter=software_type,
            include_passwords=include_passwords,
            now=now,
        )
        filename = f"tai_khoan_bo_sung_email_{now.strftime('%Y%m%d_%H%M')}.xlsx"
        db.log_audit(
            actor=session["admin_user"],
            action="EXPORT_EMAIL_REPORT_WITH_PASSWORDS" if include_passwords else "EXPORT_EMAIL_REPORT",
            ip_address=_client_ip(),
            details={
                "verified_only": verified_only,
                "sync_status": sync_status,
                "software_type": software_type,
                "include_passwords": include_passwords,
                "total_exported": summary["total_exported"],
                "filename": filename,
            },
        )
        return send_file(
            io.BytesIO(xlsx_bytes),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=filename,
        )

    @bp.route("/lps-registration/toggle", methods=["POST"])
    @require_admin
    def toggle_lps_registration():
        data = request.get_json(silent=True) or {}
        cur = _get_reg_policy()
        raw_scope = str(data.get("target_scope") or "").strip().upper()
        if raw_scope:
            if raw_scope not in VALID_LPS_REG_SCOPES:
                return jsonify({"ok": False, "message": "Phạm vi không hợp lệ (OFF | SELECTED | ALL)"}), 400
            cur["target_scope"] = raw_scope
            cur["enabled"] = raw_scope != "OFF"
        elif "enabled" in data:
            new_enabled = bool(data["enabled"])
            cur["enabled"] = new_enabled
            cur["target_scope"] = "ALL" if new_enabled else "OFF"
        else:
            new_enabled = not bool(cur.get("enabled", True))
            cur["enabled"] = new_enabled
            cur["target_scope"] = "ALL" if new_enabled else "OFF"
        if "prompt_mode" in data and data["prompt_mode"] in ("mandatory", "optional"):
            cur["prompt_mode"] = data["prompt_mode"]
        cur = normalize_lps_registration_policy(cur)
        db.set_setting("lps_registration_policy", cur)
        db.log_audit(
            actor=session["admin_user"],
            action="TOGGLE_LPS_REGISTRATION_FORM",
            ip_address=_client_ip(),
            details={
                "enabled": cur["enabled"],
                "target_scope": cur["target_scope"],
                "prompt_mode": cur.get("prompt_mode"),
            },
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
        sw_filter = (request.args.get("software_type") or "ALL").strip()
        sort = (request.args.get("sort") or "updated_desc").strip()
        page = max(1, int(request.args.get("page") or 1))
        page_size = min(200, max(10, int(request.args.get("page_size") or 50)))

        order_sql = "created_at DESC, license_key ASC" if sort == "created_desc" else "updated_at DESC, license_key ASC"
        with db.readonly() as conn:
            rows = [dict(r) for r in conn.execute(f"SELECT * FROM licenses ORDER BY {order_sql}").fetchall()]

        items: list[dict[str, Any]] = []
        for r in rows:
            s = _serialize_license_summary(r, now, reg_policy=reg_policy)
            if sw_filter and sw_filter.upper() != "ALL" and (s.get("software_type") or "").strip().lower() != sw_filter.lower():
                continue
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
            elif flt == "targeted_reg" and not (s["require_lps_registration"] and not s["skip_lps_registration"]):
                continue
            elif flt == "will_show_form" and not s["will_show_lps_form"]:
                continue
            elif flt == "legacy_issued" and s["source_type"] != "LEGACY_ISSUED":
                continue
            elif flt == "unactivated" and s["activated"]:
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
        mode = str(data.get("mode") or "standard").strip().lower()
        is_legacy_mode = mode == "legacy_key_only"
        software_type = str(data.get("software_type") or TARGET_SOFTWARE_TYPE).strip()
        if software_type not in SUPPORTED_PRODUCTS:
            return jsonify({"ok": False, "message": f"Phần mềm không được hỗ trợ: {software_type}"}), 400
        expected_prefix = SUPPORTED_PRODUCTS[software_type]

        customer_name = str(data.get("customer_name") or "").strip()
        email = None if is_legacy_mode else (normalize_email(data.get("email")) or None)
        password = None if is_legacy_mode else (data.get("password") or None)
        duration = str(data.get("duration") or "Vĩnh viễn").strip()
        custom_expires_raw = str(data.get("expires_at") or "").strip()
        custom_pro_expires_raw = str(data.get("pro_expires_at") or "").strip()

        if duration != "Ngày cụ thể" and duration not in DURATION_DAYS:
            return jsonify({"ok": False, "message": f"Thời hạn bản nền không hợp lệ: {duration}"}), 400

        pro_duration_in = str(data.get("pro_duration") or "").strip()
        is_pro = bool(data.get("is_pro", False))
        is_pro_perpetual = bool(data.get("is_pro_perpetual", False))
        pro_days = int(data.get("pro_days") or 0)
        notes = str(data.get("notes") or "").strip()
        try:
            amount_vnd = max(0, int(data.get("amount_vnd") or 0))
        except (TypeError, ValueError):
            amount_vnd = 0
        quantity = int(data.get("quantity") or 1)
        if quantity < 1 or quantity > 50:
            return jsonify({"ok": False, "message": "Số lượng key mỗi lần tạo phải từ 1 đến 50"}), 400
        if quantity > 1 and data.get("license_key"):
            return jsonify({"ok": False, "message": "Không thể nhập key thủ công khi tạo hàng loạt"}), 400

        skip_reg = bool(data.get("skip_lps_registration", False))
        require_reg = bool(data.get("require_lps_registration", False)) and not skip_reg

        if email and not is_valid_email(email):
            return jsonify({"ok": False, "message": "Email không hợp lệ"}), 400
        if password:
            err = validate_lps_password(password)
            if err:
                return jsonify({"ok": False, "message": err}), 400

        now = now_vn()
        now_s = fmt_vn(now)

        def _parse_end_of_day(raw_str: str):
            s = raw_str.strip()
            if len(s) == 10 and s[4] == "-" and s[7] == "-":
                s = f"{s} 23:59:59"
            return parse_vn_datetime(s)

        # Thời hạn bản nền (hỗ trợ chọn ngày hết hạn cụ thể)
        if custom_expires_raw or duration == "Ngày cụ thể":
            if not custom_expires_raw:
                return jsonify({"ok": False, "message": "Vui lòng chọn ngày hết hạn bản nền cụ thể"}), 400
            exp_dt = _parse_end_of_day(custom_expires_raw)
            if exp_dt is None:
                return jsonify({"ok": False, "message": "Ngày hết hạn bản nền không hợp lệ (YYYY-MM-DD hoặc YYYY-MM-DD HH:MM:SS)"}), 400
            if exp_dt <= now:
                return jsonify({"ok": False, "message": "Ngày hết hạn bản nền phải lớn hơn thời điểm hiện tại"}), 400
            expires_str = fmt_vn(exp_dt)
            is_base_perp = exp_dt.year >= 2100
            if duration == "Ngày cụ thể":
                duration = "Vĩnh viễn" if is_base_perp else f"Đến {expires_str[:10]}"
        elif is_legacy_mode:
            # Khớp server cũ: key chưa kích hoạt để expires_at = NULL, chỉ bắt đầu đếm hạn khi khách kích hoạt
            is_base_perp = duration == "Vĩnh viễn"
            expires_str = None
        else:
            exp_dt, is_base_perp = calculate_base_expiry_from_duration(duration, now)
            expires_str = fmt_vn(exp_dt) if exp_dt else None

        # Thời hạn gói Pro (hỗ trợ chọn ngày hết hạn Pro cụ thể hoặc preset server cũ)
        pro_expires_str = None
        pro_duration = None
        if pro_duration_in == "Ngày cụ thể" or (custom_pro_expires_raw and pro_duration_in not in ("Không có", "Vĩnh viễn")):
            if not custom_pro_expires_raw:
                return jsonify({"ok": False, "message": "Vui lòng chọn ngày hết hạn gói Pro cụ thể"}), 400
            pe_dt = _parse_end_of_day(custom_pro_expires_raw)
            if pe_dt is None:
                return jsonify({"ok": False, "message": "Ngày hết hạn Pro không hợp lệ (YYYY-MM-DD hoặc YYYY-MM-DD HH:MM:SS)"}), 400
            if pe_dt <= now:
                return jsonify({"ok": False, "message": "Ngày hết hạn Pro phải lớn hơn thời điểm hiện tại"}), 400
            is_pro = True
            is_pro_perpetual = pe_dt.year >= 2100
            pro_expires_str = fmt_vn(pe_dt)
            days_left = max(1, (pe_dt.date() - now.date()).days)
            pro_duration = "Vĩnh viễn" if is_pro_perpetual else f"{days_left} ngày (đến {pro_expires_str[:10]})"
        elif pro_duration_in and pro_duration_in != "Không có":
            if pro_duration_in == "Vĩnh viễn":
                is_pro = True
                is_pro_perpetual = True
                pro_duration = "Vĩnh viễn"
                pro_expires_str = fmt_vn(now + timedelta(days=36500))
            elif pro_duration_in in DURATION_DAYS:
                is_pro = True
                is_pro_perpetual = False
                pro_duration = pro_duration_in
                pro_expires_str = fmt_vn(now + timedelta(days=DURATION_DAYS[pro_duration_in]))
            elif pro_duration_in == "Tùy chỉnh":
                if pro_days <= 0:
                    return jsonify({"ok": False, "message": "Nhập số ngày Pro tùy chỉnh > 0"}), 400
                is_pro = True
                is_pro_perpetual = False
                pro_duration = f"{pro_days} ngày"
                pro_expires_str = fmt_vn(now + timedelta(days=pro_days))
            else:
                return jsonify({"ok": False, "message": f"Gói Pro không hợp lệ: {pro_duration_in}"}), 400
        elif is_pro:
            if is_pro_perpetual:
                pro_duration = "Vĩnh viễn"
                pro_expires_str = fmt_vn(now + timedelta(days=36500))
            elif pro_days > 0:
                pro_duration = f"{pro_days} ngày"
                pro_expires_str = fmt_vn(now + timedelta(days=pro_days))
            else:
                return jsonify({"ok": False, "message": "Chọn số ngày Pro > 0 hoặc Pro vĩnh viễn"}), 400

        reg_policy = _get_reg_policy()
        created_rows: list[dict[str, Any]] = []
        with db.transaction() as conn:
            for idx in range(quantity):
                if quantity == 1 and data.get("license_key"):
                    key = normalize_key(data.get("license_key"))
                    if not validate_key_prefix_for_software(key, software_type):
                        return jsonify({"ok": False, "message": f"Key của {software_type} phải bắt đầu bằng {expected_prefix}"}), 400
                    if conn.execute("SELECT 1 FROM licenses WHERE license_key = ?", (key,)).fetchone():
                        return jsonify({"ok": False, "message": f"Key {key} đã tồn tại"}), 409
                else:
                    key = generate_license_key(software_type)
                    while conn.execute("SELECT 1 FROM licenses WHERE license_key = ?", (key,)).fetchone():
                        key = generate_license_key(software_type)

                item_name = f"{customer_name} #{idx + 1}" if (customer_name and quantity > 1) else customer_name
                row_data: dict[str, Any] = {
                    "license_key": key,
                    "source_type": "LEGACY_ISSUED" if is_legacy_mode else "ADMIN_CREATED",
                    "software_type": software_type,
                    "created_by": session["admin_user"],
                    "created_at": now_s,
                    "customer_name": item_name,
                    "email": email,
                    "email_verified": 1 if (not is_legacy_mode and data.get("email_verified")) else 0,
                    "password_plaintext": password,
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
                    "skip_lps_registration": 1 if skip_reg else 0,
                    "require_lps_registration": 1 if require_reg else 0,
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
                db.record_transaction(
                    license_key=key,
                    event_type="NEW_PURCHASE",
                    customer_name=item_name,
                    email=email,
                    source_type=row_data["source_type"],
                    package_label=(pro_duration or "Pro") if is_pro else duration,
                    days_added=int(pro_days or 0) if (is_pro and not is_pro_perpetual and pro_days > 0) else 0,
                    old_pro_expires_at=None,
                    new_pro_expires_at=pro_expires_str if is_pro else None,
                    amount_vnd=amount_vnd,
                    note=notes or ("Tạo key mẫu cũ" if is_legacy_mode else "Tạo key mới"),
                    actor=session["admin_user"],
                    created_at=now_s,
                    conn=conn,
                )
                created_rows.append(row_data)

            db.log_audit(
                actor=session["admin_user"],
                action="ADMIN_CREATE_LEGACY_KEY" if is_legacy_mode else "ADMIN_CREATE_KEY",
                target_key=created_rows[0]["license_key"] if quantity == 1 else f"BATCH:{quantity}",
                ip_address=_client_ip(),
                details={
                    "mode": mode,
                    "count": quantity,
                    "keys": [r["license_key"] for r in created_rows],
                    "email": email,
                    "duration": duration,
                    "is_pro": is_pro,
                    "pro_duration": pro_duration,
                    "require_lps_registration": require_reg,
                },
                conn=conn,
            )

        serialized = [_serialize_license_detail(r, now, reg_policy=reg_policy) for r in created_rows]
        return jsonify({"ok": True, "item": serialized[0], "items": serialized, "count": len(serialized)}), 201

    @bp.route("/licenses/bulk-lps-registration", methods=["POST"])
    @require_admin
    def bulk_lps_registration():
        """Chỉ định hàng loạt quy tắc yêu cầu bổ sung Email theo danh sách key hoặc theo mốc/số lượng N."""
        data = request.get_json(silent=True) or {}
        rule = str(data.get("rule") or "").strip().lower()
        if rule not in ("require", "default", "exempt"):
            return jsonify({"ok": False, "message": "Quy tắc không hợp lệ (require | default | exempt)"}), 400

        dry_run = bool(data.get("dry_run", False))
        auto_switch_to_selected = bool(data.get("auto_switch_to_selected", False))
        keys_in = data.get("keys")
        flt = data.get("filter") if isinstance(data.get("filter"), dict) else None

        if not keys_in and not flt:
            return jsonify({"ok": False, "message": "Cần cung cấp danh sách keys hoặc bộ lọc filter"}), 400

        req_val = 1 if rule == "require" else 0
        skip_val = 1 if rule == "exempt" else 0
        now = now_vn()
        now_s = fmt_vn(now)
        reg_policy = _get_reg_policy()
        auto_switched = False

        select_cols = (
            "license_key, customer_name, email, source_type, created_at, activated, "
            "last_seen_at, is_pro, pro_duration, pro_expires_at, is_pro_perpetual, "
            "require_lps_registration, skip_lps_registration"
        )
        order_map = {
            "last_seen_desc": "COALESCE(last_seen_at, '') DESC, COALESCE(created_at, '') DESC, license_key ASC",
            "created_desc": "COALESCE(created_at, '') DESC, license_key ASC",
            "created_asc": "COALESCE(created_at, '') ASC, license_key ASC",
            "pro_first": "is_pro DESC, is_pro_perpetual DESC, COALESCE(pro_expires_at, '') DESC, COALESCE(last_seen_at, '') DESC, license_key ASC",
            "random": "RANDOM()",
        }

        with db.transaction() as conn:
            if isinstance(keys_in, list) and keys_in:
                norm_keys = [normalize_key(k) for k in keys_in if normalize_key(k)]
                if not norm_keys:
                    return jsonify({"ok": False, "message": "Danh sách key trống"}), 400
                placeholders = ", ".join(["?"] * len(norm_keys))
                matched_rows = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT {select_cols} FROM licenses WHERE license_key IN ({placeholders}) ORDER BY COALESCE(last_seen_at, '') DESC, created_at DESC",
                        norm_keys,
                    ).fetchall()
                ]
            else:
                sql = f"SELECT {select_cols} FROM licenses WHERE revoked = 0"
                params: list[Any] = []
                created_from = str(flt.get("created_from") or "").strip()
                created_to = str(flt.get("created_to") or "").strip()
                src = str(flt.get("source_type") or "ALL").strip()
                sw_flt = str(flt.get("software_type") or "ALL").strip()
                only_without_email = bool(flt.get("only_without_email", True))
                only_activated = bool(flt.get("only_activated", False))
                only_pro = bool(flt.get("only_pro", False))
                only_not_targeted = bool(flt.get("only_not_targeted", rule == "require"))
                order_by = str(flt.get("order_by") or "last_seen_desc").strip().lower()
                if order_by not in order_map:
                    return jsonify({"ok": False, "message": f"Thứ tự sắp xếp không hợp lệ: {order_by}"}), 400
                limit = int(flt.get("limit") or 0)

                if created_from:
                    ts_from = f"{created_from} 00:00:00" if len(created_from) == 10 else created_from
                    sql += " AND COALESCE(created_at, '') >= ?"
                    params.append(ts_from)
                if created_to:
                    ts_to = f"{created_to} 23:59:59" if len(created_to) == 10 else created_to
                    sql += " AND COALESCE(created_at, '') <= ?"
                    params.append(ts_to)
                if src and src != "ALL":
                    sql += " AND source_type = ?"
                    params.append(src)
                if sw_flt and sw_flt.upper() != "ALL":
                    sql += " AND software_type = ?"
                    params.append(sw_flt)
                if only_without_email:
                    sql += " AND (email IS NULL OR TRIM(email) = '') AND lps_sync_status NOT IN ('SYNCED', 'DOWNGRADED')"
                if only_activated:
                    sql += " AND activated = 1"
                if only_pro:
                    sql += " AND is_pro = 1"
                if only_not_targeted:
                    sql += " AND require_lps_registration = 0 AND skip_lps_registration = 0"
                sql += f" ORDER BY {order_map[order_by]}"
                if limit > 0:
                    sql += " LIMIT ?"
                    params.append(min(1000, limit))
                matched_rows = [dict(r) for r in conn.execute(sql, params).fetchall()]

            target_keys = [r["license_key"] for r in matched_rows]
            updated_count = 0
            if not dry_run and target_keys:
                placeholders = ", ".join(["?"] * len(target_keys))
                cur_exec = conn.execute(
                    f"""
                    UPDATE licenses
                    SET require_lps_registration = ?, skip_lps_registration = ?, updated_at = ?
                    WHERE license_key IN ({placeholders})
                    """,
                    [req_val, skip_val, now_s, *target_keys],
                )
                updated_count = cur_exec.rowcount
                if auto_switch_to_selected and rule == "require" and updated_count > 0 and reg_policy.get("target_scope") != "SELECTED":
                    reg_policy = normalize_lps_registration_policy({**reg_policy, "target_scope": "SELECTED", "enabled": True})
                    conn.execute(
                        """
                        INSERT INTO app_settings(key, value_json, updated_at) VALUES (?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                        """,
                        ("lps_registration_policy", json.dumps(reg_policy, ensure_ascii=False), now_s),
                    )
                    auto_switched = True
                db.log_audit(
                    actor=session["admin_user"],
                    action="ADMIN_BULK_LPS_REG_RULE",
                    target_key=target_keys[0] if len(target_keys) == 1 else f"BATCH:{len(target_keys)}",
                    ip_address=_client_ip(),
                    details={
                        "rule": rule,
                        "updated_count": updated_count,
                        "mode": "keys" if keys_in else "filter",
                        "filter": flt if not keys_in else None,
                        "auto_switched_to_selected": auto_switched,
                    },
                    conn=conn,
                )

            pool_stats = _compute_missing_email_pool_stats(conn, reg_policy)

        sample_out = []
        for r in matched_rows[:200]:
            pro_eval = compute_pro_days_remaining(
                is_pro=bool(r.get("is_pro")),
                pro_expires_at=r.get("pro_expires_at"),
                pro_duration=r.get("pro_duration"),
                is_pro_perpetual_flag=bool(r.get("is_pro_perpetual")),
                now=now,
            )
            sample_out.append(
                {
                    "license_key": r["license_key"],
                    "customer_name": r.get("customer_name") or "",
                    "email": r.get("email"),
                    "source_type": r.get("source_type"),
                    "created_at": r.get("created_at"),
                    "activated": bool(r.get("activated")),
                    "last_seen_at": r.get("last_seen_at"),
                    "is_pro": pro_eval["is_pro_active"],
                    "pro_status": pro_eval["pro_status"],
                    "pro_days_remaining": pro_eval["pro_days_remaining"],
                    "require_lps_registration": bool(r.get("require_lps_registration")),
                }
            )

        return jsonify(
            {
                "ok": True,
                "dry_run": dry_run,
                "rule": rule,
                "matched_count": len(target_keys),
                "updated_count": updated_count,
                "auto_switched_to_selected": auto_switched,
                "pool_stats": pool_stats,
                "keys": target_keys,
                "sample": sample_out,
            }
        )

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
            transactions = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM license_transactions WHERE license_key = ? ORDER BY created_at DESC, id DESC LIMIT 50",
                    (norm,),
                ).fetchall()
            ]
        for a in audits:
            a["details"] = _parse_json_safe(a.pop("details_json", None))
        return jsonify(
            {
                "ok": True,
                "item": _serialize_license_detail(row, now, reg_policy=_get_reg_policy()),
                "audit_logs": audits,
                "transactions": transactions,
            }
        )

    @bp.route("/licenses/<key>/transactions", methods=["GET"])
    @require_admin
    def get_license_transactions(key: str):
        norm = normalize_key(key)
        with db.readonly() as conn:
            row = conn.execute("SELECT 1 FROM licenses WHERE license_key = ?", (norm,)).fetchone()
            txs = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM license_transactions WHERE license_key = ? ORDER BY created_at DESC, id DESC LIMIT 100",
                    (norm,),
                ).fetchall()
            ]
        if not row and not txs:
            return jsonify({"ok": False, "message": "Không tìm thấy key"}), 404
        return jsonify({"ok": True, "license_key": norm, "transactions": txs})

    @bp.route("/licenses/<key>", methods=["DELETE"])
    @require_admin
    def delete_license(key: str):
        norm = normalize_key(key)
        body = request.get_json(silent=True) or {}
        force = (
            (request.args.get("force") or "").strip().lower() in ("1", "true", "yes")
            or bool(body.get("force", False))
        )
        with db.transaction() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (norm,)).fetchone())
            if not row:
                return jsonify({"ok": False, "message": "Không tìm thấy key"}), 404
            if row.get("lps_sync_status") in ("SYNCED", "DOWNGRADED") and not force:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "requires_force": True,
                            "lps_sync_status": row.get("lps_sync_status"),
                            "message": (
                                f"Key {norm} đang ở trạng thái {row.get('lps_sync_status')} trên LPS Center. "
                                "Vui lòng xác nhận xóa bắt buộc (force=true) nếu chắc chắn muốn xóa khỏi server cục bộ."
                            ),
                        }
                    ),
                    409,
                )
            snapshot = {
                "license_key": row.get("license_key"),
                "customer_name": row.get("customer_name"),
                "email": row.get("email"),
                "source_type": row.get("source_type"),
                "software_type": row.get("software_type"),
                "duration": row.get("duration"),
                "expires_at": row.get("expires_at"),
                "is_pro": row.get("is_pro"),
                "pro_duration": row.get("pro_duration"),
                "pro_expires_at": row.get("pro_expires_at"),
                "activated": row.get("activated"),
                "lps_sync_status": row.get("lps_sync_status"),
                "lps_license_id": row.get("lps_license_id"),
                "created_at": row.get("created_at"),
                "notes": row.get("notes"),
            }
            conn.execute("DELETE FROM licenses WHERE license_key = ?", (norm,))
            db.log_audit(
                actor=session["admin_user"],
                action="ADMIN_DELETE_LICENSE",
                target_key=norm,
                ip_address=_client_ip(),
                details={"force": force, "snapshot": snapshot},
                conn=conn,
            )
        if account_checker and row.get("email"):
            account_checker.clear_cache(row.get("email"))
        return jsonify({"ok": True, "deleted_key": norm, "message": f"Đã xóa key {norm}"})

    @bp.route("/licenses/bulk-delete", methods=["POST"])
    @require_admin
    def bulk_delete_licenses():
        data = request.get_json(silent=True) or {}
        raw_keys = data.get("keys")
        if not isinstance(raw_keys, list) or not raw_keys:
            return jsonify({"ok": False, "message": "Vui lòng chọn ít nhất 1 key để xóa"}), 400
        if len(raw_keys) > 200:
            return jsonify({"ok": False, "message": "Chỉ cho phép xóa tối đa 200 key mỗi lần"}), 400
        force = bool(data.get("force", False))

        seen: set[str] = set()
        norm_keys: list[str] = []
        for k in raw_keys:
            nk = normalize_key(k)
            if nk and nk not in seen:
                seen.add(nk)
                norm_keys.append(nk)
        if not norm_keys:
            return jsonify({"ok": False, "message": "Danh sách key không hợp lệ"}), 400

        deleted_keys: list[str] = []
        skipped_synced: list[str] = []
        not_found: list[str] = []
        deleted_emails: list[str] = []
        snapshots: list[dict[str, Any]] = []

        with db.transaction() as conn:
            for nk in norm_keys:
                row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (nk,)).fetchone())
                if not row:
                    not_found.append(nk)
                    continue
                if row.get("lps_sync_status") in ("SYNCED", "DOWNGRADED") and not force:
                    skipped_synced.append(nk)
                    continue
                conn.execute("DELETE FROM licenses WHERE license_key = ?", (nk,))
                deleted_keys.append(nk)
                if row.get("email"):
                    deleted_emails.append(str(row["email"]))
                snapshots.append(
                    {
                        "license_key": nk,
                        "customer_name": row.get("customer_name"),
                        "email": row.get("email"),
                        "lps_sync_status": row.get("lps_sync_status"),
                    }
                )
            if deleted_keys:
                db.log_audit(
                    actor=session["admin_user"],
                    action="ADMIN_BULK_DELETE_LICENSE",
                    target_key=f"BATCH:{len(deleted_keys)}",
                    ip_address=_client_ip(),
                    details={
                        "force": force,
                        "deleted_count": len(deleted_keys),
                        "deleted_keys": deleted_keys,
                        "skipped_synced": skipped_synced,
                        "not_found": not_found,
                        "snapshots": snapshots[:50],
                    },
                    conn=conn,
                )

        if account_checker:
            for em in deleted_emails:
                account_checker.clear_cache(em)

        return jsonify(
            {
                "ok": True,
                "deleted_count": len(deleted_keys),
                "deleted_keys": deleted_keys,
                "skipped_synced": skipped_synced,
                "not_found": not_found,
            }
        )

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

            if "duration" in data:
                dur_val = str(data["duration"] or "").strip()
                if dur_val:
                    updates["duration"] = dur_val
                    if dur_val == "Vĩnh viễn":
                        updates["is_base_perpetual"] = 1
                    changed_fields.append("duration")

            if "software_type" in data:
                sw_val = str(data["software_type"] or "").strip()
                if sw_val:
                    updates["software_type"] = sw_val
                    changed_fields.append("software_type")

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

            if "lps_reg_rule" in data:
                rule_val = str(data["lps_reg_rule"] or "default").strip().lower()
                if rule_val not in ("default", "require", "exempt"):
                    return jsonify({"ok": False, "message": "Quy tắc lps_reg_rule không hợp lệ"}), 400
                updates["require_lps_registration"] = 1 if rule_val == "require" else 0
                updates["skip_lps_registration"] = 1 if rule_val == "exempt" else 0
                changed_fields.append(f"lps_reg_rule:{rule_val}")
            else:
                if "skip_lps_registration" in data:
                    is_skip = 1 if data["skip_lps_registration"] else 0
                    updates["skip_lps_registration"] = is_skip
                    if is_skip:
                        updates["require_lps_registration"] = 0
                    changed_fields.append("skip_lps_registration")
                if "require_lps_registration" in data:
                    is_req = 1 if data["require_lps_registration"] else 0
                    updates["require_lps_registration"] = is_req
                    if is_req:
                        updates["skip_lps_registration"] = 0
                    changed_fields.append("require_lps_registration")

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

            pro_add_tx_info: dict[str, Any] | None = None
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
                had_pro_before = bool(row.get("is_pro")) or bool(row.get("pro_expires_at"))
                pro_add_tx_info = {
                    "event_type": "PRO_RENEWAL" if had_pro_before else "PRO_UPGRADE",
                    "days_added": add_days,
                    "package_label": f"+{add_days} ngày",
                    "old_pro_expires_at": row.get("pro_expires_at"),
                    "new_pro_expires_at": updates["pro_expires_at"],
                    "note": str(data.get("renew_note") or "Cộng ngày Pro từ form Sửa key").strip(),
                }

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

            if pro_add_tx_info:
                db.record_transaction(
                    license_key=norm,
                    event_type=pro_add_tx_info["event_type"],
                    customer_name=final_row.get("customer_name") or "",
                    email=final_row.get("email"),
                    source_type=final_row.get("source_type") or "",
                    package_label=pro_add_tx_info["package_label"],
                    days_added=pro_add_tx_info["days_added"],
                    old_pro_expires_at=pro_add_tx_info["old_pro_expires_at"],
                    new_pro_expires_at=pro_add_tx_info["new_pro_expires_at"],
                    amount_vnd=0,
                    note=pro_add_tx_info["note"],
                    actor=session["admin_user"],
                    created_at=now_s,
                    conn=conn,
                )

            db.log_audit(
                actor=session["admin_user"],
                action="ADMIN_UPDATE_LICENSE",
                target_key=norm,
                ip_address=_client_ip(),
                details={"changed_fields": changed_fields},
                conn=conn,
            )

        return jsonify({"ok": True, "item": _serialize_license_detail(final_row, now, reg_policy=_get_reg_policy())})

    @bp.route("/licenses/<key>/renew-pro", methods=["POST"])
    @require_admin
    def renew_license_pro(key: str):
        norm = normalize_key(key)
        data = request.get_json(silent=True) or {}
        mode = str(data.get("mode") or "preset").strip().lower()
        calc_from = str(data.get("calc_from") or "auto").strip().lower()
        if calc_from not in ("auto", "now"):
            return jsonify({"ok": False, "message": "calc_from phải là 'auto' hoặc 'now'"}), 400
        try:
            amount_vnd = max(0, int(data.get("amount_vnd") or 0))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "message": "Số tiền (amount_vnd) không hợp lệ"}), 400
        note = str(data.get("note") or "").strip()

        now = now_vn()
        now_s = fmt_vn(now)

        with db.transaction() as conn:
            row = row_to_dict(conn.execute("SELECT * FROM licenses WHERE license_key = ?", (norm,)).fetchone())
            if not row:
                return jsonify({"ok": False, "message": "Không tìm thấy key"}), 404

            cur_ent = evaluate_entitlement(row, now=now)
            old_pro_expires_at = row.get("pro_expires_at")
            had_pro_before = bool(row.get("is_pro")) or bool(old_pro_expires_at)

            if calc_from == "auto" and cur_ent["is_pro_active"] and not cur_ent["is_pro_perpetual"] and cur_ent["pro_expires_dt"]:
                base_start = cur_ent["pro_expires_dt"]
            else:
                base_start = now

            if mode == "preset":
                preset = str(data.get("preset") or "").strip()
                if preset == "Vĩnh viễn":
                    is_pro_perp = True
                    days_added = 36500
                    new_pe = now + timedelta(days=36500)
                    package_label = "Vĩnh viễn"
                elif preset in DURATION_DAYS:
                    days_added = int(DURATION_DAYS[preset])
                    new_pe = base_start + timedelta(days=days_added)
                    is_pro_perp = new_pe.year >= 2100
                    package_label = preset
                else:
                    return jsonify({"ok": False, "message": f"Gói gia hạn Pro không hợp lệ: {preset}"}), 400
            elif mode == "add_days":
                try:
                    days_added = int(data.get("days") or 0)
                except (TypeError, ValueError):
                    return jsonify({"ok": False, "message": "Số ngày cộng thêm không hợp lệ"}), 400
                if days_added <= 0 or days_added > 36500:
                    return jsonify({"ok": False, "message": "Số ngày cộng thêm phải từ 1 đến 36500"}), 400
                new_pe = base_start + timedelta(days=days_added)
                is_pro_perp = new_pe.year >= 2100
                package_label = f"+{days_added} ngày"
            elif mode == "exact_date":
                raw_date = str(data.get("exact_date") or "").strip()
                if not raw_date:
                    return jsonify({"ok": False, "message": "Vui lòng chọn ngày hết hạn Pro cụ thể"}), 400
                if len(raw_date) == 10 and raw_date[4] == "-" and raw_date[7] == "-":
                    raw_date = f"{raw_date} 23:59:59"
                parsed = parse_vn_datetime(raw_date)
                if parsed is None:
                    return jsonify({"ok": False, "message": "Ngày hết hạn Pro không hợp lệ (YYYY-MM-DD hoặc YYYY-MM-DD HH:MM:SS)"}), 400
                if parsed <= now:
                    return jsonify({"ok": False, "message": "Ngày hết hạn Pro mới phải lớn hơn thời điểm hiện tại"}), 400
                new_pe = parsed
                is_pro_perp = new_pe.year >= 2100
                ref_start = (
                    cur_ent["pro_expires_dt"]
                    if (cur_ent["is_pro_active"] and not cur_ent["is_pro_perpetual"] and cur_ent["pro_expires_dt"] and new_pe > cur_ent["pro_expires_dt"])
                    else now
                )
                days_added = max(1, (new_pe.date() - ref_start.date()).days)
                package_label = "Vĩnh viễn" if is_pro_perp else f"Đến {fmt_vn(new_pe)[:10]}"
            else:
                return jsonify({"ok": False, "message": f"Chế độ gia hạn không hợp lệ: {mode}"}), 400

            new_pro_expires_str = fmt_vn(new_pe)
            updates: dict[str, Any] = {
                "is_pro": 1,
                "is_pro_perpetual": 1 if is_pro_perp else 0,
                "pro_expired": 0,
                "pro_expired_at": None,
                "pro_duration": package_label,
                "pro_expires_at": new_pro_expires_str,
                "updated_at": now_s,
            }
            merged = {**row, **updates}
            new_ent = evaluate_entitlement(merged, now=now)
            updates["pro_downgrade_at"] = new_ent["pro_downgrade_at"]
            if merged.get("lps_sync_status") not in ("SYNCED", "DOWNGRADED"):
                updates["lps_tier"] = "PRO"

            set_sql = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(f"UPDATE licenses SET {set_sql} WHERE license_key = ?", [*updates.values(), norm])
            final_row = {**row, **updates}

            event_type = "PRO_RENEWAL" if had_pro_before else "PRO_UPGRADE"
            tx_id = db.record_transaction(
                license_key=norm,
                event_type=event_type,
                customer_name=final_row.get("customer_name") or "",
                email=final_row.get("email"),
                source_type=final_row.get("source_type") or "",
                package_label=package_label,
                days_added=days_added,
                old_pro_expires_at=old_pro_expires_at,
                new_pro_expires_at=new_pro_expires_str,
                amount_vnd=amount_vnd,
                note=note or ("Gia hạn Pro" if event_type == "PRO_RENEWAL" else "Nâng cấp lên Pro"),
                actor=session["admin_user"],
                created_at=now_s,
                conn=conn,
            )
            tx_row = row_to_dict(conn.execute("SELECT * FROM license_transactions WHERE id = ?", (tx_id,)).fetchone())

            db.log_audit(
                actor=session["admin_user"],
                action="ADMIN_RENEW_PRO",
                target_key=norm,
                ip_address=_client_ip(),
                details={
                    "event_type": event_type,
                    "mode": mode,
                    "calc_from": calc_from,
                    "package_label": package_label,
                    "days_added": days_added,
                    "old_pro_expires_at": old_pro_expires_at,
                    "new_pro_expires_at": new_pro_expires_str,
                    "amount_vnd": amount_vnd,
                    "note": note,
                    "transaction_id": tx_id,
                },
                conn=conn,
            )

        return jsonify(
            {
                "ok": True,
                "item": _serialize_license_detail(final_row, now, reg_policy=_get_reg_policy()),
                "transaction": tx_row,
            }
        )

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
                "lps_mapping_s1": db.get_setting("lps_mapping_s1", DEFAULT_LPS_STUDIO_ONE_MAPPING),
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
        for k in ("lps_mapping", "lps_mapping_s1", "lps_registration_policy", "direct_register_policy", "backup_policy"):
            if k in data and isinstance(data[k], dict):
                val = data[k]
                if k == "lps_registration_policy":
                    cur_pol = _get_reg_policy()
                    merged_pol = {**cur_pol, **val}
                    raw_scope = str(val.get("target_scope") or "").strip().upper()
                    if raw_scope:
                        if raw_scope not in VALID_LPS_REG_SCOPES:
                            return jsonify({"ok": False, "message": "Phạm vi không hợp lệ (OFF | SELECTED | ALL)"}), 400
                        merged_pol["target_scope"] = raw_scope
                        merged_pol["enabled"] = raw_scope != "OFF"
                    elif "enabled" in val:
                        en = bool(val["enabled"])
                        merged_pol["enabled"] = en
                        if not en:
                            merged_pol["target_scope"] = "OFF"
                        elif cur_pol.get("target_scope") == "OFF":
                            merged_pol["target_scope"] = "ALL"
                    val = normalize_lps_registration_policy(merged_pol)
                db.set_setting(k, val)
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
