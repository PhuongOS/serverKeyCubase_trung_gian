# -*- coding: utf-8 -*-
"""Đồng bộ bản quyền từ sever-cubase v2 sang LPS Center Admin API & hạ cấp Pro hết hạn."""
from __future__ import annotations

from datetime import datetime
import threading
import time
from typing import Any

import requests

from .config import (
    DEFAULT_LPS_ADMIN_URL,
    DEFAULT_LPS_CUBASE_MAPPING,
    DEFAULT_LPS_STUDIO_ONE_MAPPING,
    STUDIO_ONE_SOFTWARE_TYPE,
    ServerConfig,
    TARGET_SOFTWARE_TYPE,
)
from .db import Database, row_to_dict
from .license_logic import evaluate_entitlement, fmt_vn, now_vn, parse_vn_datetime


class LpsAdminClient:
    """Client gọi API Admin của LPS Center bằng phiên cookie back-office."""

    def __init__(self, base_url: str = DEFAULT_LPS_ADMIN_URL, session: requests.Session | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.s = session or requests.Session()
        self.s.headers.setdefault("User-Agent", "LPS-ServerV2-Sync/2.0")
        self.admin_email: str = ""
        self.authenticated: bool = False

    def _json_data(self, resp: requests.Response) -> Any:
        if not resp.ok:
            raise RuntimeError(f"{resp.request.method} {resp.url} -> HTTP {resp.status_code}: {resp.text[:300]}")
        if not resp.text:
            return None
        body = resp.json()
        if isinstance(body, dict) and "data" in body:
            return body["data"]
        return body

    def login(self, email: str, password: str) -> dict[str, Any]:
        data = self._json_data(
            self.s.post(
                f"{self.base_url}/api/admin/auth/login",
                json={"email": email.strip(), "password": password},
                timeout=30,
            )
        )
        self.admin_email = email.strip()
        self.authenticated = True
        return data or {}

    def check_session(self) -> bool:
        if not self.authenticated:
            return False
        try:
            r = self.s.get(f"{self.base_url}/api/admin/auth/session", timeout=15)
            if r.ok:
                return True
            # Thử rotate session nếu 401
            if r.status_code == 401:
                rr = self.s.post(f"{self.base_url}/api/admin/auth/refresh", timeout=15)
                if rr.ok:
                    return True
        except Exception:
            pass
        self.authenticated = False
        return False

    def find_customer(self, email: str, timeout: float = 30.0) -> dict[str, Any] | None:
        rows = self._json_data(
            self.s.get(f"{self.base_url}/api/admin/customers", params={"search": email}, timeout=timeout)
        ) or []
        if isinstance(rows, dict) and isinstance(rows.get("items"), list):
            rows = rows["items"]
        matched = [c for c in rows if isinstance(c, dict) and (c.get("email") or "").strip().lower() == email.strip().lower()]
        return matched[0] if len(matched) == 1 else None

    def grant_license_via_manual_order(
        self,
        user_id: str,
        listing_id: str,
        tier_id: str,
        expires_at_iso: str | None,
        note: str,
    ) -> dict[str, Any]:
        """Tạo đơn 0đ (CASH, markPaid=True) gắn đúng gói -> đặt lại expiresAt chính xác."""
        order = self._json_data(
            self.s.post(
                f"{self.base_url}/api/admin/marketplace/orders/manual",
                json={
                    "userId": user_id,
                    "listingId": listing_id,
                    "tierId": tier_id,
                    "paymentMethod": "CASH",
                    "amountVnd": 0,
                    "markPaid": True,
                    "note": note,
                },
                timeout=30,
            )
        )
        if not isinstance(order, dict):
            raise RuntimeError("Phản hồi orders/manual không hợp lệ")

        lic_id = order.get("licenseId")
        if not lic_id and order.get("id"):
            order_detail = self._json_data(
                self.s.get(f"{self.base_url}/api/admin/marketplace/orders/{order['id']}", timeout=30)
            )
            if isinstance(order_detail, dict):
                lic_id = order_detail.get("licenseId")
        if not lic_id:
            raise RuntimeError(f"Đơn {order.get('id')} không sinh licenseId")

        patched = self._json_data(
            self.s.patch(
                f"{self.base_url}/api/licenses/{lic_id}",
                json={"expiresAt": expires_at_iso},
                timeout=30,
            )
        )
        lic_key = patched.get("key") if isinstance(patched, dict) else None
        return {"license_id": lic_id, "license_key": lic_key, "order_id": order.get("id")}

    def revoke_license(self, license_id: str) -> None:
        self._json_data(self.s.post(f"{self.base_url}/api/licenses/{license_id}/revoke", timeout=30))


class LpsAccountChecker:
    """Truy vấn trạng thái tài khoản khách trên LPS Center kèm cache TTL (không làm chậm /verify_license)."""

    def __init__(self, config: ServerConfig, client: LpsAdminClient | None = None) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._client: LpsAdminClient | None = client
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def attach_client(self, client: LpsAdminClient | None) -> None:
        with self._lock:
            self._client = client

    def clear_cache(self, email: str | None = None) -> None:
        with self._lock:
            if email:
                self._cache.pop(email.strip().lower(), None)
            else:
                self._cache.clear()

    def is_configured(self) -> bool:
        with self._lock:
            if self._client is not None and self._client.authenticated:
                return True
        return bool(self.config.lps_staff_email and self.config.lps_staff_password)

    def _ensure_client(self) -> LpsAdminClient | None:
        with self._lock:
            if self._client is not None and self._client.authenticated:
                return self._client
        if not (self.config.lps_staff_email and self.config.lps_staff_password):
            return None
        c = LpsAdminClient(self.config.lps_admin_url)
        c.login(self.config.lps_staff_email, self.config.lps_staff_password)
        with self._lock:
            self._client = c
        return c

    def check_email(
        self,
        email: str,
        *,
        cache_minutes: int = 10,
        timeout: float = 2.5,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """-> {checked, found, verified, user_id, from_cache, error}. Không bao giờ ném ngoại lệ."""
        norm = (email or "").strip().lower()
        if not norm:
            return {"checked": False, "found": False, "verified": False, "user_id": None, "from_cache": False, "error": "empty_email"}

        ttl = max(0, int(cache_minutes)) * 60
        now_m = time.monotonic()
        if not force_refresh and ttl > 0:
            with self._lock:
                cached = self._cache.get(norm)
                if cached and (now_m - cached[0]) < ttl:
                    return {**cached[1], "from_cache": True}

        try:
            client = self._ensure_client()
            if client is None:
                return {"checked": False, "found": False, "verified": False, "user_id": None, "from_cache": False, "error": "not_connected"}
            try:
                customer = client.find_customer(norm, timeout=timeout)
            except RuntimeError as exc:
                # Nếu phiên STAFF hết hạn (401) và có biến môi trường thì đăng nhập lại 1 lần
                if "HTTP 401" in str(exc) and self.config.lps_staff_email and self.config.lps_staff_password:
                    client.authenticated = False
                    client = self._ensure_client()
                    customer = client.find_customer(norm, timeout=timeout) if client else None
                else:
                    raise

            res = {
                "checked": True,
                "found": bool(customer),
                "verified": bool(customer and customer.get("emailVerifiedAt")),
                "user_id": customer.get("id") if customer else None,
                "from_cache": False,
                "error": None,
            }
            if ttl > 0:
                with self._lock:
                    self._cache[norm] = (now_m, res)
            return res
        except Exception as exc:
            return {"checked": False, "found": False, "verified": False, "user_id": None, "from_cache": False, "error": str(exc)[:200]}


def _expires_iso(ent: dict[str, Any]) -> str | None:
    if ent["base_perpetual"] or ent["base_expires_dt"] is None:
        return None
    return ent["base_expires_dt"].isoformat()


def _resolve_lps_mapping_for_software(db: Database, software_type: str | None) -> tuple[dict[str, Any], str]:
    """Lấy đúng cấu hình ánh xạ LPS Center theo từng sản phẩm (tuyệt đối không cấp nhầm chéo sản phẩm)."""
    sw = str(software_type or TARGET_SOFTWARE_TYPE).strip()
    if sw == STUDIO_ONE_SOFTWARE_TYPE:
        m = db.get_setting("lps_mapping_s1", DEFAULT_LPS_STUDIO_ONE_MAPPING) or DEFAULT_LPS_STUDIO_ONE_MAPPING
        return m, STUDIO_ONE_SOFTWARE_TYPE
    if sw == TARGET_SOFTWARE_TYPE:
        m = db.get_setting("lps_mapping", DEFAULT_LPS_CUBASE_MAPPING) or DEFAULT_LPS_CUBASE_MAPPING
        return m, TARGET_SOFTWARE_TYPE
    return {}, sw


def sync_licenses(
    db: Database,
    *,
    keys: list[str] | None = None,
    lps_client: LpsAdminClient | None = None,
    dry_run: bool = True,
    actor: str = "admin",
    ip_address: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Đồng bộ 1 hoặc nhiều key sang LPS Center (mặc định dry_run=True an toàn)."""
    now = now or now_vn()
    now_s = fmt_vn(now)

    with db.readonly() as conn:
        if keys:
            norm_keys = [k.strip().upper() for k in keys if str(k).strip()]
            if not norm_keys:
                rows = []
            else:
                ph = ", ".join(["?"] * len(norm_keys))
                rows = [dict(r) for r in conn.execute(f"SELECT * FROM licenses WHERE license_key IN ({ph})", norm_keys).fetchall()]
        else:
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT * FROM licenses
                    WHERE revoked = 0
                      AND email IS NOT NULL AND trim(email) != ''
                      AND lps_sync_status IN ('READY_TO_SYNC', 'ERROR')
                    ORDER BY updated_at ASC
                    """
                ).fetchall()
            ]

    if not dry_run:
        if lps_client is None or not lps_client.authenticated:
            raise RuntimeError("Chưa đăng nhập phiên Admin LPS Center")

    results: list[dict[str, Any]] = []
    counts = {"total": len(rows), "synced": 0, "will_sync": 0, "skipped": 0, "errors": 0}

    for row in rows:
        key = row["license_key"]
        sw = str(row.get("software_type") or TARGET_SOFTWARE_TYPE).strip()
        mapping, _ = _resolve_lps_mapping_for_software(db, sw)
        email = (row.get("email") or "").strip().lower()
        status = row.get("lps_sync_status") or "PENDING_EMAIL"
        item: dict[str, Any] = {
            "key": key,
            "software_type": sw,
            "customer_name": row.get("customer_name") or "",
            "email": email,
            "has_lps_password": bool(row.get("password_plaintext")),
            "status_before": status,
            "tier": "",
            "expires_at_iso": None,
            "pro_downgrade_at": None,
            "result": "",
            "lps_license_id": row.get("lps_license_id") or "",
            "message": "",
        }

        if row.get("revoked"):
            item.update(result="SKIPPED", message="Key đã bị thu hồi")
            counts["skipped"] += 1
            results.append(item)
            continue

        if status in ("SYNCING", "SYNCED", "DOWNGRADING", "DOWNGRADED"):
            item.update(result="SKIPPED", message=f"Trạng thái hiện tại: {status} (không cấp trùng)")
            counts["skipped"] += 1
            results.append(item)
            continue

        if not email:
            item.update(result="SKIPPED", message="Chưa có email khách hàng")
            counts["skipped"] += 1
            results.append(item)
            continue

        if not mapping.get("listing_id") or not mapping.get("basic_tier_id") or not mapping.get("pro_tier_id"):
            item.update(
                result="SKIPPED",
                message=f"Chưa cấu hình ánh xạ sản phẩm LPS (listing_id / tier_id) cho {sw}",
            )
            counts["skipped"] += 1
            results.append(item)
            continue

        ent = evaluate_entitlement(row, now=now)
        if ent["lps_action"] == "BO":
            item.update(result="SKIPPED", message="Bản nền đã hết hạn")
            counts["skipped"] += 1
            if not dry_run:
                with db.transaction() as conn:
                    conn.execute(
                        "UPDATE licenses SET lps_sync_status = 'EXPIRED_SKIP', updated_at = ? WHERE license_key = ?",
                        (now_s, key),
                    )
            results.append(item)
            continue

        if ent["lps_action"] != "CAP":
            item.update(result="ERROR", message=ent["warning"] or "Cần duyệt tay")
            counts["errors"] += 1
            results.append(item)
            continue

        tier = ent["lps_tier"]
        exp_iso = _expires_iso(ent)
        pro_down = ent["pro_downgrade_at"]
        item.update(tier=tier, expires_at_iso=exp_iso, pro_downgrade_at=pro_down)

        if dry_run:
            item.update(
                result="WILL_SYNC",
                message=f"Sẽ cấp gói {tier}, hạn {'Vĩnh viễn' if exp_iso is None else exp_iso}"
                + (f", hạ về BASIC lúc {pro_down}" if pro_down else ""),
            )
            counts["will_sync"] += 1
            results.append(item)
            continue

        # Chạy thật lên LPS Center
        try:
            customer = lps_client.find_customer(email)
            if not customer:
                msg = f"Chưa có tài khoản LPS cho email {email} (khách cần đăng ký OTP trên LPS)"
                item.update(result="ERROR", message=msg)
                counts["errors"] += 1
                with db.transaction() as conn:
                    conn.execute(
                        "UPDATE licenses SET lps_sync_status = 'ERROR', lps_sync_error = ?, updated_at = ? WHERE license_key = ?",
                        (msg, now_s, key),
                    )
                results.append(item)
                continue

            if not customer.get("emailVerifiedAt"):
                msg = f"Tài khoản LPS {email} chưa xác minh OTP email"
                item.update(result="ERROR", message=msg)
                counts["errors"] += 1
                with db.transaction() as conn:
                    conn.execute(
                        "UPDATE licenses SET lps_sync_status = 'ERROR', lps_sync_error = ?, updated_at = ? WHERE license_key = ?",
                        (msg, now_s, key),
                    )
                results.append(item)
                continue

            # Khóa SYNCING trước khi gọi tạo đơn -> tuyệt đối không cấp trùng nếu đứt mạng giữa chừng
            with db.transaction() as conn:
                conn.execute(
                    """
                    UPDATE licenses
                    SET lps_user_id = ?, lps_tier = ?, pro_downgrade_at = ?,
                        lps_sync_status = 'SYNCING', lps_sync_error = NULL, updated_at = ?
                    WHERE license_key = ?
                    """,
                    (customer["id"], tier, pro_down, now_s, key),
                )

            tier_id = mapping["pro_tier_id"] if tier == "PRO" else mapping["basic_tier_id"]
            granted = lps_client.grant_license_via_manual_order(
                user_id=customer["id"],
                listing_id=mapping["listing_id"],
                tier_id=tier_id,
                expires_at_iso=exp_iso,
                note=f"Chuyen doi tu sever-cubase v2: {key}",
            )

            with db.transaction() as conn:
                conn.execute(
                    """
                    UPDATE licenses
                    SET lps_license_id = ?, lps_license_key = ?, email_verified = 1,
                        lps_sync_status = 'SYNCED', lps_synced_at = ?, lps_sync_error = NULL, updated_at = ?
                    WHERE license_key = ?
                    """,
                    (granted["license_id"], granted.get("license_key"), now_s, now_s, key),
                )
                db.log_audit(
                    actor=actor,
                    action="LPS_SYNC_SUCCESS",
                    target_key=key,
                    ip_address=ip_address,
                    details={
                        "email": email,
                        "lps_user_id": customer["id"],
                        "lps_license_id": granted["license_id"],
                        "tier": tier,
                        "expires_at_iso": exp_iso,
                        "pro_downgrade_at": pro_down,
                    },
                    conn=conn,
                )

            item.update(
                result="SYNCED",
                lps_license_id=granted["license_id"],
                message=f"Đã cấp license LPS ({tier})",
            )
            counts["synced"] += 1
        except Exception as exc:
            err_msg = str(exc)[:300]
            item.update(result="ERROR", message=err_msg)
            counts["errors"] += 1
            with db.transaction() as conn:
                conn.execute(
                    "UPDATE licenses SET lps_sync_error = ?, updated_at = ? WHERE license_key = ?",
                    (err_msg, now_s, key),
                )
                db.log_audit(
                    actor=actor,
                    action="LPS_SYNC_ERROR",
                    target_key=key,
                    ip_address=ip_address,
                    details={"email": email, "error": err_msg},
                    conn=conn,
                )
        results.append(item)

    return {"dry_run": dry_run, "counts": counts, "results": results}


def downgrade_expired_pro(
    db: Database,
    *,
    lps_client: LpsAdminClient | None = None,
    dry_run: bool = True,
    actor: str = "admin",
    ip_address: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Hạ cấp các key Pro đã hết hạn trên LPS về Gói Cơ bản (cấp BASIC trước, thu hồi PRO sau)."""
    now = now or now_vn()
    now_s = fmt_vn(now)

    with db.readonly() as conn:
        candidates = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM licenses
                WHERE lps_sync_status IN ('SYNCED', 'DOWNGRADING')
                  AND lps_tier = 'PRO'
                  AND pro_downgrade_at IS NOT NULL
                  AND trim(pro_downgrade_at) != ''
                """
            ).fetchall()
        ]

    due: list[dict[str, Any]] = []
    for row in candidates:
        dt = parse_vn_datetime(row.get("pro_downgrade_at"))
        if dt is not None and dt <= now:
            due.append(row)

    if not dry_run:
        if lps_client is None or not lps_client.authenticated:
            raise RuntimeError("Chưa đăng nhập phiên Admin LPS Center")

    results: list[dict[str, Any]] = []
    counts = {"due": len(due), "downgraded": 0, "skipped": 0, "errors": 0}

    for row in due:
        key = row["license_key"]
        sw = str(row.get("software_type") or TARGET_SOFTWARE_TYPE).strip()
        mapping, _ = _resolve_lps_mapping_for_software(db, sw)
        ent = evaluate_entitlement(row, now=now)
        base_exp_iso = _expires_iso(ent)
        item = {
            "key": key,
            "software_type": sw,
            "email": row.get("email") or "",
            "pro_downgrade_at": row.get("pro_downgrade_at"),
            "old_license_id": row.get("lps_license_id") or "",
            "new_license_id": "",
            "result": "",
            "message": "",
        }

        if row.get("lps_sync_status") == "DOWNGRADING":
            item.update(result="SKIPPED", message="Lần trước dừng giữa chừng (DOWNGRADING) — kiểm tay trên LPS Admin")
            counts["skipped"] += 1
            results.append(item)
            continue

        if not mapping.get("listing_id") or not mapping.get("basic_tier_id"):
            item.update(result="SKIPPED", message=f"Chưa cấu hình ánh xạ LPS (listing_id / basic_tier_id) cho {sw}")
            counts["skipped"] += 1
            results.append(item)
            continue

        if dry_run:
            item.update(
                result="WILL_DOWNGRADE",
                message=f"Sẽ cấp BASIC (hạn {'Vĩnh viễn' if base_exp_iso is None else base_exp_iso}) rồi thu hồi {row.get('lps_license_id')}",
            )
            results.append(item)
            continue

        try:
            with db.transaction() as conn:
                conn.execute(
                    "UPDATE licenses SET lps_sync_status = 'DOWNGRADING', updated_at = ? WHERE license_key = ?",
                    (now_s, key),
                )

            granted = lps_client.grant_license_via_manual_order(
                user_id=row["lps_user_id"],
                listing_id=mapping["listing_id"],
                tier_id=mapping["basic_tier_id"],
                expires_at_iso=base_exp_iso,
                note=f"Chuyen doi: Pro het han, ha ve Co ban: {key}",
            )
            lps_client.revoke_license(row["lps_license_id"])

            with db.transaction() as conn:
                conn.execute(
                    """
                    UPDATE licenses
                    SET lps_sync_status = 'DOWNGRADED', lps_tier = 'BASIC',
                        is_pro = 0, pro_expired = 1, pro_expired_at = ?,
                        lps_license_pro_old = ?, lps_license_id = ?, lps_license_key = ?,
                        lps_downgraded_at = ?, lps_sync_error = NULL, updated_at = ?
                    WHERE license_key = ?
                    """,
                    (
                        now_s,
                        row["lps_license_id"],
                        granted["license_id"],
                        granted.get("license_key"),
                        now_s,
                        now_s,
                        key,
                    ),
                )
                db.log_audit(
                    actor=actor,
                    action="LPS_PRO_DOWNGRADE",
                    target_key=key,
                    ip_address=ip_address,
                    details={"old_license_id": row["lps_license_id"], "new_license_id": granted["license_id"]},
                    conn=conn,
                )

            item.update(result="DOWNGRADED", new_license_id=granted["license_id"], message="Đã hạ về Gói Cơ bản")
            counts["downgraded"] += 1
        except Exception as exc:
            err_msg = str(exc)[:300]
            item.update(result="ERROR", message=err_msg)
            counts["errors"] += 1
            with db.transaction() as conn:
                conn.execute(
                    "UPDATE licenses SET lps_sync_error = ?, updated_at = ? WHERE license_key = ?",
                    (err_msg, now_s, key),
                )
        results.append(item)

    return {"dry_run": dry_run, "counts": counts, "results": results}
