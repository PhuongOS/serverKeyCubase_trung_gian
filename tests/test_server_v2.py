# -*- coding: utf-8 -*-
"""Bộ kiểm thử toàn diện cho sever-cubase v2 (SQLite WAL, Importer chống trùng,
Legacy Cubase PR XOR/JSON, API v2 chuẩn LPS, Đồng bộ LPS & Hạ cấp Pro, Backup JSON & Admin GUI API).
"""
from __future__ import annotations

import io
import json
import os
from datetime import datetime, timedelta

import pytest

import chuyen_doi
from server_v2.app import create_app
from server_v2.backup_service import create_json_backup, ensure_daily_backup, rotate_daily_backups
from server_v2.config import ServerConfig, VN_TZ
from server_v2.importer import analyze_import, execute_import
from server_v2.license_logic import (
    compute_lps_hwid_hash,
    evaluate_entitlement,
    fmt_vn,
    now_vn,
    xor_decrypt,
)
from server_v2.lps_sync import LpsAdminClient, downgrade_expired_pro, sync_licenses

REAL_BACKUP_PATH = r"c:\Users\NTH\Downloads\pls-key-default-rtdb-export.json"

SAMPLE_LPS_DEVICE = {
    "fingerprint": "fp_a1b2c3d4e5f678901234567890abcdef",
    "hwidHash": compute_lps_hwid_hash("MB-UUID-001", "CPU-ID-001", "DISK-SN-001"),
    "motherboardUuid": "MB-UUID-001",
    "deviceName": "STUDIO-PC-01",
    "platform": "win32",
    "arch": "x64",
    "currentVersion": "2.0.36",
    "isVirtualMachine": False,
    "hardwareInfo": {
        "cpuModel": "AMD Ryzen 5 8600G",
        "cpuCores": "12",
        "ramTotal": "17179869184",
        "gpuModel": "AMD Radeon 760M Graphics",
        "diskSerial": "DISK-SN-001",
        "macAddress": "08:bf:b8:a5:1d:c9",
        "hostname": "STUDIO-PC-01",
        "osBuild": "10.0.19045",
    },
}


def _sample_firebase_backup() -> dict:
    now = now_vn()
    pro_active_exp = fmt_vn(now + timedelta(days=45))
    pro_expired_exp = fmt_vn(now - timedelta(days=10))
    base_expired_exp = fmt_vn(now - timedelta(days=5))
    perp_exp = fmt_vn(now + timedelta(days=36500))
    return {
        "active": {
            "admin": {
                "k1": {
                    "key": "CBPR-AAAA1111BBBB2222",
                    "software_type": "Cubase PR",
                    "customer_name": "Khách Pro Còn Hạn",
                    "activated": True,
                    "activated_at": "2026-01-01 10:00:00",
                    "duration": "Vĩnh viễn",
                    "expires_at": perp_exp,
                    "is_pro": True,
                    "pro_duration": "1 năm",
                    "pro_expires_at": pro_active_exp,
                    "machine_id": "LEGACY-MID-1",
                    "hardware_id": "LEGACY-HWID-1",
                },
                "k2": {
                    "key": "CBPR-CCCC3333DDDD4444",
                    "software_type": "Cubase PR",
                    "customer_name": "Khách Pro Hết Hạn",
                    "activated": True,
                    "activated_at": "2025-01-01 10:00:00",
                    "duration": "Vĩnh viễn",
                    "expires_at": perp_exp,
                    "is_pro": True,
                    "pro_duration": "1 năm",
                    "pro_expires_at": pro_expired_exp,
                    "machine_id": "LEGACY-MID-2",
                },
                "k3": {
                    "key": "CBPR-EEEE5555FFFF6666",
                    "software_type": "Cubase PR",
                    "customer_name": "Key Chưa Kích Hoạt Thiếu Expires",
                    "activated": False,
                    "duration": "Vĩnh viễn",
                    "is_pro": True,
                    "pro_duration": "7 ngày",
                    "pro_expires_at": pro_active_exp,
                },
                "k4": {
                    "key": "CBPR-EXPD777788889999",
                    "software_type": "Cubase PR",
                    "customer_name": "Bản Nền Hết Hạn",
                    "activated": True,
                    "activated_at": "2025-01-01 10:00:00",
                    "duration": "1 năm",
                    "expires_at": base_expired_exp,
                    "is_pro": False,
                    "machine_id": "LEGACY-MID-4",
                },
                "k_mac": {
                    "key": "CBMAC-SKIP000011112222",
                    "software_type": "Cubase MacOS",
                    "customer_name": "Khách MacOS Bỏ Qua",
                    "activated": True,
                    "duration": "Vĩnh viễn",
                    "expires_at": perp_exp,
                    "is_pro": False,
                    "machine_id": "MAC-1",
                },
            }
        },
        "active_s1": {
            "admin": {
                "s1": {
                    "key": "S1PR-SKIP111122223333",
                    "software_type": "Studio One Pro",
                    "customer_name": "Khách S1 Bỏ Qua",
                    "activated": True,
                    "duration": "Vĩnh viễn",
                    "expires_at": perp_exp,
                    "is_pro": True,
                }
            }
        },
        "active_reaper": {
            "admin": {
                "r1": {
                    "key": "RPPR-SKIP111122223333",
                    "software_type": "Reaper Pro",
                    "customer_name": "Khách Reaper Bỏ Qua",
                    "activated": True,
                    "duration": "Vĩnh viễn",
                    "expires_at": perp_exp,
                    "is_pro": True,
                }
            }
        },
        "users": {"truongnt": {"points": 10}},
    }


@pytest.fixture()
def v2_app(tmp_path):
    cfg = ServerConfig(
        data_dir=str(tmp_path / "data"),
        admin_username="admin",
        admin_password="TestAdminPassword123!",
        secret_key="test-secret-key-fixed",
        enable_scheduler=False,
    )
    app = create_app(cfg)
    app.config["TESTING"] = True
    return app


def _admin_login(client):
    r = client.post("/admin/api/login", json={"username": "admin", "password": "TestAdminPassword123!"})
    assert r.status_code == 200
    data = r.get_json()
    return {"X-CSRF-Token": data["csrf_token"]}


# ------------------------------------------------------------------
# 1. Importer chống trùng lặp, không ghi đè & lọc chỉ Cubase PR
# ------------------------------------------------------------------
def test_importer_filters_cubase_pr_and_never_overwrites_existing(v2_app):
    db = v2_app.extensions["server_v2_db"]
    sample = _sample_firebase_backup()

    # Dry-run preview
    preview = analyze_import(db, sample, mode="insert_only")
    assert preview["new_count"] == 4
    assert preview["other_product_skipped"] == 3  # 1 MacOS + 1 S1 + 1 Reaper
    assert preview["duplicate_in_db_count"] == 0

    # Import lần 1
    res1 = execute_import(db, sample, filename="backup1.json", mode="insert_only")
    assert res1["inserted_count"] == 4
    assert res1["other_product_skipped"] == 3

    # Mô phỏng khách bổ sung email, password chuẩn LPS & mã máy LPS cho key k1
    with db.transaction() as conn:
        conn.execute(
            """
            UPDATE licenses
            SET email = 'khach1@gmail.com', password_plaintext = 'LpsPass1234!',
                lps_hwid_hash = 'LPS-HWID-SAVED', lps_sync_status = 'READY_TO_SYNC'
            WHERE license_key = 'CBPR-AAAA1111BBBB2222'
            """
        )

    # Import lại CÙNG file lần 2 (cả 2 chế độ) -> không trùng, không ghi đè email/password/LPS
    res2 = execute_import(db, sample, filename="backup2.json", mode="insert_only")
    assert res2["inserted_count"] == 0
    assert res2["duplicate_skipped"] == 4

    # Thêm 1 trường gốc hardware_id vào sample cho k2, chạy fill_missing -> chỉ lấp trường thiếu ở k2, không đụng k1
    sample["active"]["admin"]["k2"]["hardware_id"] = "NEW-LEGACY-HWID-2"
    res3 = execute_import(db, sample, filename="backup3.json", mode="fill_missing")
    assert res3["inserted_count"] == 0
    assert res3["updated_count"] == 1

    with db.readonly() as conn:
        k1 = dict(conn.execute("SELECT * FROM licenses WHERE license_key = 'CBPR-AAAA1111BBBB2222'").fetchone())
        k2 = dict(conn.execute("SELECT * FROM licenses WHERE license_key = 'CBPR-CCCC3333DDDD4444'").fetchone())
        assert k1["email"] == "khach1@gmail.com"
        assert k1["password_plaintext"] == "LpsPass1234!"
        assert k1["lps_hwid_hash"] == "LPS-HWID-SAVED"
        assert k1["lps_sync_status"] == "READY_TO_SYNC"
        assert k2["legacy_hardware_id"] == "NEW-LEGACY-HWID-2"


@pytest.mark.skipif(not os.path.exists(REAL_BACKUP_PATH), reason="Không tìm thấy file backup thật trên đĩa")
def test_importer_real_661_backup_and_entitlement_parity(v2_app):
    """Đối soát 100% quyền tính được trên 633 key Cubase PR thật so với chuyen_doi.quyen()."""
    db = v2_app.extensions["server_v2_db"]
    with open(REAL_BACKUP_PATH, "r", encoding="utf-8") as f:
        real_data = json.load(f)

    fixed_now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=VN_TZ)
    res = execute_import(db, real_data, filename="pls-key-default-rtdb-export.json", mode="insert_only", now=fixed_now)
    assert res["inserted_count"] == 633
    assert res["other_product_skipped"] == 28  # 2 MacOS + 21 S1 + 5 Reaper

    # Re-import không thêm key nào
    res2 = execute_import(db, real_data, filename="pls-key-default-rtdb-export.json", mode="insert_only", now=fixed_now)
    assert res2["inserted_count"] == 0
    assert res2["duplicate_skipped"] == 633

    # So sánh từng key Cubase PR với chuyen_doi.quyen() gốc
    raw_by_key = {}
    for _, _, _, rec in chuyen_doi.cac_key(real_data):
        if rec.get("software_type") == "Cubase PR":
            raw_by_key[rec["key"].strip().upper()] = rec

    with db.readonly() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM licenses").fetchall()]

    assert len(rows) == 633
    mismatches = []
    for row in rows:
        k = row["license_key"]
        q_old = chuyen_doi.quyen(raw_by_key[k], fixed_now)
        q_new = evaluate_entitlement(row, now=fixed_now)
        expected_tier = "PRO" if q_old["pro"] else "BASIC"
        if q_old["hanh_dong"] != q_new["lps_action"] or (q_old["hanh_dong"] == "CAP" and expected_tier != q_new["lps_tier"]):
            mismatches.append((k, q_old, q_new))
    assert mismatches == []


# ------------------------------------------------------------------
# 2. Legacy Cubase PR APIs (XOR/JSON, tín hiệu require_email, tự cập nhật LPS HWID)
# ------------------------------------------------------------------
def test_legacy_verify_xor_require_email_and_auto_lps_device_update(v2_app):
    db = v2_app.extensions["server_v2_db"]
    execute_import(db, _sample_firebase_backup())
    client = v2_app.test_client()

    # 2a. App cũ gọi /verify_license mặc định -> trả về XOR, chứa pro_days_remaining + migration.require_email=True
    r = client.post(
        "/verify_license",
        json={
            "key": "CBPR-AAAA1111BBBB2222",
            "machine_id": "LEGACY-MID-1",
            "hardware_id": "LEGACY-HWID-1",
            "lps_device": SAMPLE_LPS_DEVICE,
        },
    )
    assert r.status_code == 200
    assert "text/plain" in r.headers["Content-Type"]
    decoded = json.loads(xor_decrypt(r.get_data(as_text=True)))
    assert decoded["valid"] is True
    assert decoded["is_pro"] is True
    assert 44 <= decoded["pro_days_remaining"] <= 46
    assert decoded["migration"]["require_email"] is True
    assert decoded["migration"]["require_lps_device"] is False  # Đã tự cập nhật ngay trong request này!

    # Kiểm tra DB đã tự lưu 8 trường phần cứng chuẩn LPS + hwidHash
    with db.readonly() as conn:
        row = dict(conn.execute("SELECT * FROM licenses WHERE license_key = 'CBPR-AAAA1111BBBB2222'").fetchone())
    assert row["lps_hwid_hash"] == SAMPLE_LPS_DEVICE["hwidHash"]
    assert row["lps_fingerprint"] == SAMPLE_LPS_DEVICE["fingerprint"]
    assert json.loads(row["lps_hardware_info_json"])["cpuModel"] == "AMD Ryzen 5 8600G"
    assert row["last_app_version"] == "2.0.36"

    # 2b. Chống chiếm quyền: gửi lps_hwid_hash khác sau khi đã gắn -> không ghi đè + ghi audit LPS_DEVICE_MISMATCH
    r_hijack = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={
            "key": "CBPR-AAAA1111BBBB2222",
            "machine_id": "LEGACY-MID-1",
            "lps_device": {**SAMPLE_LPS_DEVICE, "hwidHash": "DIFFERENT-MACHINE-HASH"},
        },
    )
    assert r_hijack.status_code == 200
    with db.readonly() as conn:
        row2 = dict(conn.execute("SELECT * FROM licenses WHERE license_key = 'CBPR-AAAA1111BBBB2222'").fetchone())
        mismatch_log = conn.execute("SELECT * FROM audit_logs WHERE action = 'LPS_DEVICE_MISMATCH'").fetchone()
    assert row2["lps_hwid_hash"] == SAMPLE_LPS_DEVICE["hwidHash"]
    assert mismatch_log is not None

    # 2c. Tự lành machine_id mới khi khớp qua hardware_id (sau cài lại Windows)
    r_heal = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "REINSTALLED-WIN-MID", "hardware_id": "LEGACY-HWID-1"},
    )
    assert r_heal.get_json()["valid"] is True
    with db.readonly() as conn:
        row3 = dict(conn.execute("SELECT * FROM licenses WHERE license_key = 'CBPR-AAAA1111BBBB2222'").fetchone())
    assert row3["legacy_machine_id"] == "REINSTALLED-WIN-MID"

    # 2d. Bản nền hết hạn -> valid=False
    r_exp = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-EXPD777788889999", "machine_id": "LEGACY-MID-4"},
    )
    assert r_exp.get_json()["valid"] is False
    assert r_exp.get_json()["expired"] is True


def test_legacy_activate_and_verify_pro(v2_app):
    db = v2_app.extensions["server_v2_db"]
    execute_import(db, _sample_firebase_backup())
    client = v2_app.test_client()

    # Kích hoạt key chưa kích hoạt thiếu expires_at (CBPR-EEEE...)
    r = client.post(
        "/activate_license",
        headers={"X-Plain-Json": "1"},
        json={
            "key": "CBPR-EEEE5555FFFF6666",
            "machine_id": "NEW-PC-MID",
            "hardware_id": "NEW-PC-HWID",
            "lps_device": SAMPLE_LPS_DEVICE,
        },
    )
    body = r.get_json()
    assert r.status_code == 200
    assert body["success"] is True
    assert body["expires_at"] is not None
    assert body["is_pro"] is True

    # Máy khác kích hoạt cùng key -> 400 từ chối
    r_other = client.post(
        "/activate_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-EEEE5555FFFF6666", "machine_id": "OTHER-PC-MID"},
    )
    assert r_other.status_code == 400
    assert r_other.get_json()["success"] is False

    # Key MacOS không còn hỗ trợ -> 400
    r_mac = client.post(
        "/activate_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBMAC-SKIP000011112222", "machine_id": "MAC-1"},
    )
    assert r_mac.status_code == 400

    # /verify_pro_license trên key có Pro đã hết hạn -> has_pro=False và cập nhật DB
    r_pro = client.post(
        "/verify_pro_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-CCCC3333DDDD4444", "machine_id": "LEGACY-MID-2"},
    )
    assert r_pro.get_json()["valid"] is True
    assert r_pro.get_json()["has_pro"] is False
    assert r_pro.get_json()["pro_days_remaining"] == 0


# ------------------------------------------------------------------
# 3. Hai cơ chế cấp key: Bind Email (Cơ chế 1) & Đăng ký trực tiếp (Cơ chế 2)
# ------------------------------------------------------------------
def test_mechanism_1_bind_email_and_chuyen_doi_compat(v2_app):
    db = v2_app.extensions["server_v2_db"]
    execute_import(db, _sample_firebase_backup())
    client = v2_app.test_client()

    # Tương thích app 2.0.28-2.0.35: /chuyen_doi/trang_thai
    st1 = client.post("/chuyen_doi/trang_thai", json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"}).get_json()
    assert st1["ok"] is True and st1["da_dang_ky"] is False

    # Bind email với mật khẩu ngắn < 8 ký tự -> 400 (sai chuẩn LPS)
    bad = client.post(
        "/v2/license/bind-email",
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1", "email": "a@gmail.com", "password": "123"},
    )
    assert bad.status_code == 400

    # Bind email hợp lệ kèm mật khẩu chuẩn LPS & thiết bị chuẩn LPS
    ok = client.post(
        "/v2/license/bind-email",
        json={
            "key": "CBPR-AAAA1111BBBB2222",
            "machine_id": "LEGACY-MID-1",
            "email": "Khach1@Gmail.com",
            "password": "LpsPassword@2026",
            "email_verified": True,
            "lps_device": SAMPLE_LPS_DEVICE,
        },
    )
    assert ok.status_code == 200
    body = ok.get_json()
    assert body["email"] == "khach1@gmail.com"
    assert body["lps_sync_status"] == "READY_TO_SYNC"
    assert body["migration"]["require_email"] is False

    # Sau khi bind email, /verify_license không còn yêu cầu bổ sung email nữa
    ver = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"},
    ).get_json()
    assert ver["migration"]["require_email"] is False
    assert ver["migration"]["has_email"] is True


def test_mechanism_2_direct_register_and_login(v2_app):
    client = v2_app.test_client()

    # Đăng ký mới bằng Email / Password chuẩn LPS + thiết bị chuẩn LPS
    r = client.post(
        "/v2/auth/register",
        json={
            "name": "Trần Minh Quân",
            "email": "quan@gmail.com",
            "password": "StrongLpsPassword99!",
            "lps_verified": True,
            "lps_device": SAMPLE_LPS_DEVICE,
        },
    )
    assert r.status_code == 201
    reg = r.get_json()
    assert reg["ok"] is True
    assert reg["key"].startswith("CBPR-")
    assert reg["lps_sync_status"] == "READY_TO_SYNC"
    assert reg["migration"]["require_email"] is False
    assert reg["migration"]["require_lps_device"] is False

    # Trùng email -> 409
    r_dup = client.post(
        "/v2/auth/register",
        json={"name": "Trần Minh Quân", "email": "quan@gmail.com", "password": "StrongLpsPassword99!"},
    )
    assert r_dup.status_code == 409

    # Đăng nhập đúng email/password trên cùng thiết bị
    r_login = client.post(
        "/v2/auth/login",
        json={"email": "quan@gmail.com", "password": "StrongLpsPassword99!", "lps_device": SAMPLE_LPS_DEVICE},
    )
    assert r_login.status_code == 200
    assert r_login.get_json()["key"] == reg["key"]

    # Đăng nhập sai mật khẩu -> 401
    r_bad = client.post("/v2/auth/login", json={"email": "quan@gmail.com", "password": "WrongPassword!"})
    assert r_bad.status_code == 401


# ------------------------------------------------------------------
# 4. Đồng bộ LPS Center & Hạ cấp Pro hết hạn (Mock LpsAdminClient)
# ------------------------------------------------------------------
class FakeLpsAdminClient(LpsAdminClient):
    def __init__(self):
        self.base_url = "https://mock.lps"
        self.admin_email = "admin@lps"
        self.authenticated = True
        self.customers = {
            "khach1@gmail.com": {"id": "user-uuid-1", "email": "khach1@gmail.com", "emailVerifiedAt": "2026-12-18T00:00:00Z"},
            "unverified@gmail.com": {"id": "user-uuid-2", "email": "unverified@gmail.com", "emailVerifiedAt": None},
        }
        self.granted = []
        self.revoked = []

    def find_customer(self, email, timeout=30.0):
        self.find_calls = getattr(self, "find_calls", 0) + 1
        return self.customers.get(email.lower())

    def grant_license_via_manual_order(self, user_id, listing_id, tier_id, expires_at_iso, note):
        idx = len(self.granted) + 1
        rec = {
            "license_id": f"lic-uuid-{idx}",
            "license_key": f"LPS-TEST-000{idx}",
            "user_id": user_id,
            "tier_id": tier_id,
            "expires_at_iso": expires_at_iso,
            "note": note,
        }
        self.granted.append(rec)
        return rec

    def revoke_license(self, license_id):
        self.revoked.append(license_id)


def test_lps_sync_and_pro_downgrade(v2_app):
    db = v2_app.extensions["server_v2_db"]
    execute_import(db, _sample_firebase_backup())
    with db.transaction() as conn:
        conn.execute(
            "UPDATE licenses SET email = 'khach1@gmail.com', lps_sync_status = 'READY_TO_SYNC' WHERE license_key = 'CBPR-AAAA1111BBBB2222'"
        )
        conn.execute(
            "UPDATE licenses SET email = 'unverified@gmail.com', lps_sync_status = 'READY_TO_SYNC' WHERE license_key = 'CBPR-CCCC3333DDDD4444'"
        )

    fake_lps = FakeLpsAdminClient()

    # Dry-run không gọi LPS, không đổi DB
    dry = sync_licenses(db, lps_client=fake_lps, dry_run=True)
    assert dry["counts"]["will_sync"] == 2
    assert len(fake_lps.granted) == 0

    # Chạy thật: k1 (verified, PRO) -> SYNCED; k2 (chưa verify OTP) -> ERROR
    real = sync_licenses(db, lps_client=fake_lps, dry_run=False)
    assert real["counts"]["synced"] == 1
    assert real["counts"]["errors"] == 1
    assert len(fake_lps.granted) == 1
    assert fake_lps.granted[0]["expires_at_iso"] is None  # bản nền vĩnh viễn

    # Chạy lại lần 2 -> k1 không bị cấp trùng
    real2 = sync_licenses(db, keys=["CBPR-AAAA1111BBBB2222"], lps_client=fake_lps, dry_run=False)
    assert real2["counts"]["skipped"] == 1
    assert len(fake_lps.granted) == 1

    # Giả lập tới ngày sau khi Pro của k1 hết hạn (+60 ngày) -> hạ cấp PRO -> BASIC
    future = now_vn() + timedelta(days=60)
    down = downgrade_expired_pro(db, lps_client=fake_lps, dry_run=False, now=future)
    assert down["counts"]["downgraded"] == 1
    assert len(fake_lps.granted) == 2  # license BASIC mới được cấp TRƯỚC
    assert fake_lps.revoked == ["lic-uuid-1"]  # license PRO cũ bị thu hồi SAU

    with db.readonly() as conn:
        k1 = dict(conn.execute("SELECT * FROM licenses WHERE license_key = 'CBPR-AAAA1111BBBB2222'").fetchone())
    assert k1["lps_sync_status"] == "DOWNGRADED"
    assert k1["lps_tier"] == "BASIC"
    assert k1["lps_license_id"] == "lic-uuid-2"
    assert k1["lps_license_pro_old"] == "lic-uuid-1"


# ------------------------------------------------------------------
# 5. Admin API Security (Auth, CSRF, Reveal Password Audit) & Daily JSON Backup
# ------------------------------------------------------------------
def test_admin_security_reveal_password_and_daily_backup(v2_app):
    db = v2_app.extensions["server_v2_db"]
    cfg = v2_app.extensions["server_v2_config"]
    client = v2_app.test_client()

    # Chưa đăng nhập -> 401
    assert client.get("/admin/api/stats").status_code == 401

    # Đăng nhập -> lấy CSRF token
    headers = _admin_login(client)

    # POST thiếu CSRF -> 403
    assert client.post("/admin/api/backups/create", json={}).status_code == 403

    # Upload JSON import qua Admin API
    raw_bytes = json.dumps(_sample_firebase_backup()).encode("utf-8")
    r_imp = client.post(
        "/admin/api/import/execute",
        headers=headers,
        data={"mode": "insert_only", "file": (io.BytesIO(raw_bytes), "test_export.json")},
        content_type="multipart/form-data",
    )
    assert r_imp.status_code == 200
    assert r_imp.get_json()["inserted_count"] == 4

    # Tạo key mới có password chuẩn LPS từ Admin GUI
    r_create = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "customer_name": "Khách Admin Tạo",
            "email": "admincreated@gmail.com",
            "password": "AdminSetPassword88!",
            "duration": "Vĩnh viễn",
            "is_pro": True,
            "pro_days": 30,
        },
    )
    assert r_create.status_code == 201
    created_key = r_create.get_json()["item"]["license_key"]

    # List & Detail KHÔNG lộ mật khẩu plaintext
    list_res = client.get("/admin/api/licenses?q=admincreated").get_json()
    assert list_res["total"] == 1
    assert "password_plaintext" not in list_res["items"][0]
    assert list_res["items"][0]["has_password"] is True

    # Bấm "Hiện MK" -> trả về password_plaintext + ghi audit log REVEAL_PASSWORD
    rev = client.post(f"/admin/api/licenses/{created_key}/reveal-password", headers=headers).get_json()
    assert rev["password_plaintext"] == "AdminSetPassword88!"
    with db.readonly() as conn:
        rev_log = conn.execute(
            "SELECT * FROM audit_logs WHERE action = 'REVEAL_PASSWORD' AND target_key = ?", (created_key,)
        ).fetchone()
    assert rev_log is not None

    # Backup mặc định (include_passwords=False) KHÔNG chứa password_plaintext
    bkp_safe = create_json_backup(db, cfg.backup_dir, include_passwords=False)
    with open(bkp_safe["path"], "r", encoding="utf-8") as f:
        bkp_data = json.load(f)
    created_in_bkp = next(x for x in bkp_data["licenses"] if x["license_key"] == created_key)
    assert "password_plaintext" not in created_in_bkp
    assert created_in_bkp["has_password"] is True

    # Daily backup + rotation
    t_run = datetime(2026, 12, 18, 4, 0, 0, tzinfo=VN_TZ)
    daily = ensure_daily_backup(db, cfg, now=t_run)
    assert daily is not None and daily["filename"] == "daily_20261218.json"
    # Gọi lại cùng ngày -> None (không ghi chồng)
    assert ensure_daily_backup(db, cfg, now=t_run) is None

    # Chống path traversal ở download backup
    assert client.get("/admin/api/backups/..%2Fserver_v2.db/download").status_code in (400, 404)

    # Reset thiết bị từ Admin API
    r_reset = client.post("/admin/api/licenses/CBPR-AAAA1111BBBB2222/reset-device", headers=headers)
    assert r_reset.status_code == 200
    assert r_reset.get_json()["item"]["activated"] is False
    assert r_reset.get_json()["item"]["has_legacy_device"] is False

    # Trang HTML /admin tải OK
    page = client.get("/admin")
    assert page.status_code == 200
    assert "Sever-Cubase v2" in page.get_data(as_text=True)


# ------------------------------------------------------------------
# 6. Công tắc Bật/Tắt Form đăng ký LPS & Truy vấn live tài khoản LPS
# ------------------------------------------------------------------
def test_lps_registration_global_toggle_and_per_key_exemption(v2_app):
    db = v2_app.extensions["server_v2_db"]
    execute_import(db, _sample_firebase_backup())
    client = v2_app.test_client()
    headers = _admin_login(client)

    # Mặc định đang BẬT -> key chưa có email nhận show_form=True trên cả /verify_license và /chuyen_doi/trang_thai
    v1 = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"},
    ).get_json()
    assert v1["valid"] is True
    assert v1["lps_registration"]["feature_enabled"] is True
    assert v1["lps_registration"]["show_form"] is True
    assert v1["migration"]["require_email"] is True

    cd1 = client.post(
        "/chuyen_doi/trang_thai",
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"},
    ).get_json()
    assert cd1["da_dang_ky"] is False
    assert cd1["show_form"] is True

    # Admin TẮT công tắc tổng -> mọi key lập tức nhận show_form=False (và da_dang_ky=True cho app 2.0.28-2.0.35)
    t_off = client.post("/admin/api/lps-registration/toggle", headers=headers, json={"enabled": False})
    assert t_off.status_code == 200
    assert t_off.get_json()["lps_registration_policy"]["enabled"] is False

    v2 = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"},
    ).get_json()
    assert v2["lps_registration"]["feature_enabled"] is False
    assert v2["lps_registration"]["show_form"] is False
    assert v2["migration"]["require_email"] is False

    cd2 = client.post(
        "/chuyen_doi/trang_thai",
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"},
    ).get_json()
    assert cd2["da_dang_ky"] is True
    assert cd2["show_form"] is False

    # Bật lại công tắc tổng, nhưng miễn riêng key CBPR-AAAA...
    client.post("/admin/api/lps-registration/toggle", headers=headers, json={"enabled": True})
    client.patch("/admin/api/licenses/CBPR-AAAA1111BBBB2222", headers=headers, json={"skip_lps_registration": True})

    v_exempt = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"},
    ).get_json()
    assert v_exempt["lps_registration"]["exempt"] is True
    assert v_exempt["lps_registration"]["show_form"] is False

    v_other = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-CCCC3333DDDD4444", "machine_id": "LEGACY-MID-2"},
    ).get_json()
    assert v_other["lps_registration"]["exempt"] is False
    assert v_other["lps_registration"]["show_form"] is True


def test_live_lps_account_checker_auto_verify_cache_and_fallback(v2_app):
    db = v2_app.extensions["server_v2_db"]
    checker = v2_app.extensions["server_v2_lps_checker"]
    execute_import(db, _sample_firebase_backup())
    client = v2_app.test_client()
    headers = _admin_login(client)

    # Gán email chưa xác minh cho 2 key
    with db.transaction() as conn:
        conn.execute("UPDATE licenses SET email = 'khach1@gmail.com', email_verified = 0 WHERE license_key = 'CBPR-AAAA1111BBBB2222'")
        conn.execute("UPDATE licenses SET email = 'unverified@gmail.com', email_verified = 0 WHERE license_key = 'CBPR-CCCC3333DDDD4444'")

    fake_lps = FakeLpsAdminClient()
    checker.attach_client(fake_lps)

    # Key 1: LPS xác nhận đã có tài khoản + verify OTP -> tự cập nhật DB và tắt show_form!
    r1 = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"},
    ).get_json()
    assert r1["valid"] is True
    assert r1["lps_registration"]["has_lps_account"] is True
    assert r1["lps_registration"]["show_form"] is False
    assert r1["lps_registration"]["checked_live"] is True
    assert fake_lps.find_calls == 1

    # Lần check thứ 2 cho Key 1: đã lưu lps_user_id + email_verified=1 trong SQLite -> không gọi LPS nữa
    r1_again = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"},
    ).get_json()
    assert r1_again["lps_registration"]["show_form"] is False
    assert fake_lps.find_calls == 1

    # Key 2: trên LPS chưa verify OTP -> show_form=True; lần gọi thứ 2 đọc cache không tăng find_calls
    r2 = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-CCCC3333DDDD4444", "machine_id": "LEGACY-MID-2"},
    ).get_json()
    assert r2["lps_registration"]["has_lps_account"] is False
    assert r2["lps_registration"]["show_form"] is True
    assert fake_lps.find_calls == 2

    r2_cached = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-CCCC3333DDDD4444", "machine_id": "LEGACY-MID-2"},
    ).get_json()
    assert r2_cached["lps_registration"]["show_form"] is True
    assert fake_lps.find_calls == 2  # Dùng cache 10 phút!

    # Admin bấm kiểm tra trực tiếp -> force_refresh bỏ qua cache
    adm_chk = client.post("/admin/api/licenses/CBPR-CCCC3333DDDD4444/check-lps", headers=headers)
    assert adm_chk.status_code == 200
    assert adm_chk.get_json()["live_check"]["found"] is True
    assert adm_chk.get_json()["live_check"]["verified"] is False
    assert fake_lps.find_calls == 3

    # Giả lập LPS lỗi mạng -> /verify_license vẫn trả valid=True mượt mà, không lỗi 500
    class BrokenLps(FakeLpsAdminClient):
        def find_customer(self, email, timeout=30.0):
            raise TimeoutError("LPS timeout")

    checker.attach_client(BrokenLps())
    checker.clear_cache()
    r_fb = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-CCCC3333DDDD4444", "machine_id": "LEGACY-MID-2"},
    )
    assert r_fb.status_code == 200
    assert r_fb.get_json()["valid"] is True
    assert r_fb.get_json()["lps_registration"]["show_form"] is True
