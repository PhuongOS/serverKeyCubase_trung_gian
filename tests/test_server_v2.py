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
                    "key": "SOPR-1111222233334444",
                    "software_type": "Studio One Pro",
                    "customer_name": "Khách Studio One Pro",
                    "activated": True,
                    "activated_at": "2026-01-01 10:00:00",
                    "duration": "Vĩnh viễn",
                    "expires_at": perp_exp,
                    "is_pro": True,
                    "pro_duration": "1 năm",
                    "pro_expires_at": pro_active_exp,
                    "machine_id": "031b021c040d05381706350700080009",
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

    # Dry-run preview (hỗ trợ Cubase PR + Studio One Pro; bỏ qua MacOS + Reaper)
    preview = analyze_import(db, sample, mode="insert_only")
    assert preview["new_count"] == 5
    assert preview["product_breakdown"] == {"Cubase PR": 4, "Studio One Pro": 1}
    assert preview["other_product_skipped"] == 2  # 1 MacOS + 1 Reaper
    assert preview["duplicate_in_db_count"] == 0

    # Import lần 1
    res1 = execute_import(db, sample, filename="backup1.json", mode="insert_only")
    assert res1["inserted_count"] == 5
    assert res1["other_product_skipped"] == 2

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
    assert res2["duplicate_skipped"] == 5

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
    assert res["inserted_count"] == 654  # 633 Cubase PR + 21 Studio One Pro
    assert res["product_breakdown"] == {"Cubase PR": 633, "Studio One Pro": 21}
    assert res["other_product_skipped"] == 7  # 2 MacOS + 5 Reaper

    # Re-import không thêm key nào
    res2 = execute_import(db, real_data, filename="pls-key-default-rtdb-export.json", mode="insert_only", now=fixed_now)
    assert res2["inserted_count"] == 0
    assert res2["duplicate_skipped"] == 654

    # So sánh từng key Cubase PR & Studio One Pro với chuyen_doi.quyen() gốc
    raw_by_key = {}
    for _, _, _, rec in chuyen_doi.cac_key(real_data):
        if rec.get("software_type") in ("Cubase PR", "Studio One Pro"):
            raw_by_key[rec["key"].strip().upper()] = rec

    with db.readonly() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM licenses").fetchall()]

    assert len(rows) == 654
    assert sum(1 for r in rows if r["software_type"] == "Cubase PR") == 633
    assert sum(1 for r in rows if r["software_type"] == "Studio One Pro") == 21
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

    # Máy khác kích hoạt cùng key -> HTTP 200 kèm success=False (tránh client báo sai là lỗi kết nối mạng)
    r_other = client.post(
        "/activate_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-EEEE5555FFFF6666", "machine_id": "OTHER-PC-MID"},
    )
    assert r_other.status_code == 200
    assert r_other.get_json()["success"] is False

    # Key MacOS không còn hỗ trợ -> HTTP 200 kèm success=False
    r_mac = client.post(
        "/activate_license",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBMAC-SKIP000011112222", "machine_id": "MAC-1"},
    )
    assert r_mac.status_code == 200
    assert r_mac.get_json()["success"] is False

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
    assert r_imp.get_json()["inserted_count"] == 5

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


# ------------------------------------------------------------------
# 7. Cấp Key dạng cũ (không cần Email) & Chỉ định từng tài khoản (SELECTED)
# ------------------------------------------------------------------
def test_legacy_key_only_single_batch_and_activation_flow(v2_app):
    client = v2_app.test_client()
    headers = _admin_login(client)

    # 1. Cấp 1 key dạng cũ (không email, kể cả có truyền email cũng bị bỏ qua ở mode legacy_key_only)
    r_one = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "mode": "legacy_key_only",
            "customer_name": "Chị Cẩm Tú",
            "email": "should-be-ignored@gmail.com",
            "duration": "1 năm",
            "pro_duration": "7 ngày",
            "require_lps_registration": True,
            "notes": "Khách Zalo",
        },
    )
    assert r_one.status_code == 201
    body = r_one.get_json()
    assert body["count"] == 1
    it = body["item"]
    key = it["license_key"]
    assert key.startswith("CBPR-")
    assert it["source_type"] == "LEGACY_ISSUED"
    assert it["auth_mode"] == "KEY_ONLY"
    assert it["email"] is None
    assert it["has_password"] is False
    assert it["activated"] is False
    assert it["expires_at"] is None  # Chỉ tính hạn bản nền khi khách kích hoạt
    assert it["is_pro"] is True
    assert it["pro_duration"] == "7 ngày"
    assert it["pro_days_remaining"] == 7
    assert it["require_lps_registration"] is True
    assert it["lps_reg_rule"] == "require"
    assert it["lps_sync_status"] == "PENDING_EMAIL"

    # 2. Cấp hàng loạt 4 key dạng cũ (Pro Vĩnh viễn)
    r_batch = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "mode": "legacy_key_only",
            "customer_name": "Đợt 1",
            "duration": "Vĩnh viễn",
            "pro_duration": "Vĩnh viễn",
            "quantity": 4,
            "require_lps_registration": False,
        },
    )
    assert r_batch.status_code == 201
    b_data = r_batch.get_json()
    assert b_data["count"] == 4
    keys_batch = [x["license_key"] for x in b_data["items"]]
    assert len(set(keys_batch)) == 4
    assert all(x["is_pro_perpetual"] is True and x["email"] is None for x in b_data["items"])

    # 3. Khách kích hoạt key đầu tiên trên máy thật (kèm lps_device 8 trường)
    act = client.post(
        "/activate_license",
        headers={"X-Plain-Json": "1"},
        json={
            "key": key,
            "machine_id": "NEW-LEGACY-MID-1",
            "hardware_id": "NEW-HWID-1",
            "lps_device": {
                "hwidHash": "a" * 64,
                "fingerprint": "a" * 64,
                "hardwareInfo": {
                    "cpuModel": "Intel Core i5-14600KF",
                    "cpuCores": "14",
                    "ramTotal": "32 GB",
                    "gpuModel": "RTX 4060",
                    "diskSerial": "DISK-123",
                    "macAddress": "AA:BB:CC:DD:EE:FF",
                    "hostname": "STUDIO-PC",
                    "osBuild": "Windows 11",
                },
            },
        },
    )
    assert act.status_code == 200
    a_json = act.get_json()
    assert a_json["success"] is True
    assert a_json["expires_at"] is not None  # Đã tính hạn 1 năm từ lúc kích hoạt
    assert a_json["is_pro"] is True
    assert a_json["lps_registration"]["show_form"] is True


def test_targeted_selected_scope_and_bulk_rollout(v2_app):
    db = v2_app.extensions["server_v2_db"]
    execute_import(db, _sample_firebase_backup())
    client = v2_app.test_client()
    headers = _admin_login(client)

    # Tạo thêm 2 key cấp dạng cũ để test filter theo nguồn & mốc ngày
    r_new = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={"mode": "legacy_key_only", "customer_name": "Khách mới", "duration": "Vĩnh viễn", "pro_duration": "Không có", "quantity": 2},
    ).get_json()
    new_keys = [x["license_key"] for x in r_new["items"]]

    # Chuyển phạm vi sang SELECTED (chỉ các tài khoản được chỉ định mới mở Form)
    r_scope = client.post("/admin/api/lps-registration/toggle", headers=headers, json={"target_scope": "SELECTED"})
    assert r_scope.status_code == 200
    assert r_scope.get_json()["lps_registration_policy"]["target_scope"] == "SELECTED"
    assert r_scope.get_json()["lps_registration_policy"]["enabled"] is True

    # Chưa chỉ định key nào -> cả Key 1 và Key 2 đều show_form=False
    v1_before = client.post("/verify_license", headers={"X-Plain-Json": "1"}, json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"}).get_json()
    assert v1_before["lps_registration"]["target_scope"] == "SELECTED"
    assert v1_before["lps_registration"]["show_form"] is False
    assert v1_before["lps_registration"]["targeted"] is False

    # Chỉ định đích danh Key 1 qua PATCH lps_reg_rule="require"
    p1 = client.patch("/admin/api/licenses/CBPR-AAAA1111BBBB2222", headers=headers, json={"lps_reg_rule": "require"})
    assert p1.status_code == 200
    assert p1.get_json()["item"]["lps_reg_rule"] == "require"
    assert p1.get_json()["item"]["will_show_lps_form"] is True

    # Kiểm tra lại: Key 1 mở Form, Key 2 vẫn KHÔNG mở Form!
    v1_after = client.post("/verify_license", headers={"X-Plain-Json": "1"}, json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"}).get_json()
    v2_after = client.post("/verify_license", headers={"X-Plain-Json": "1"}, json={"key": "CBPR-CCCC3333DDDD4444", "machine_id": "LEGACY-MID-2"}).get_json()
    assert v1_after["lps_registration"]["show_form"] is True
    assert v1_after["lps_registration"]["targeted"] is True
    assert v2_after["lps_registration"]["show_form"] is False
    assert v2_after["lps_registration"]["targeted"] is False

    # Tắt toàn bộ (OFF) -> ngay cả Key 1 đang chỉ định cũng không mở Form
    client.post("/admin/api/lps-registration/toggle", headers=headers, json={"target_scope": "OFF"})
    v1_off = client.post("/verify_license", headers={"X-Plain-Json": "1"}, json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"}).get_json()
    assert v1_off["lps_registration"]["target_scope"] == "OFF"
    assert v1_off["lps_registration"]["show_form"] is False

    # Bật lại SELECTED, khách của Key 1 bổ sung email verified -> tự động tắt show_form cho Key 1
    client.post("/admin/api/lps-registration/toggle", headers=headers, json={"target_scope": "SELECTED"})
    bind = client.post(
        "/v2/license/bind-email",
        json={
            "key": "CBPR-AAAA1111BBBB2222",
            "machine_id": "LEGACY-MID-1",
            "email": "khach1_bosung@gmail.com",
            "password": "Password123",
            "email_verified": True,
        },
    )
    assert bind.status_code == 200
    v1_done = client.post("/verify_license", headers={"X-Plain-Json": "1"}, json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"}).get_json()
    assert v1_done["lps_registration"]["has_lps_account"] is True
    assert v1_done["lps_registration"]["show_form"] is False

    # Bulk chỉ định theo bộ lọc (source_type=LEGACY_ISSUED, dry_run trước rồi áp dụng thật)
    b_dry = client.post(
        "/admin/api/licenses/bulk-lps-registration",
        headers=headers,
        json={"filter": {"source_type": "LEGACY_ISSUED", "only_without_email": True, "limit": 1}, "rule": "require", "dry_run": True},
    ).get_json()
    assert b_dry["matched_count"] == 1
    assert b_dry["updated_count"] == 0

    b_real = client.post(
        "/admin/api/licenses/bulk-lps-registration",
        headers=headers,
        json={"filter": {"source_type": "LEGACY_ISSUED", "only_without_email": True}, "rule": "require", "dry_run": False},
    ).get_json()
    assert b_real["matched_count"] == 2
    assert b_real["updated_count"] == 2
    assert set(b_real["keys"]) == set(new_keys)

    # Kiểm tra các bộ lọc mới trên GET /admin/api/licenses và /stats
    lst_targeted = client.get("/admin/api/licenses?filter=targeted_reg", headers=headers).get_json()
    assert lst_targeted["total"] >= 3
    lst_legacy = client.get("/admin/api/licenses?filter=legacy_issued", headers=headers).get_json()
    assert lst_legacy["total"] == 2
    lst_unact = client.get("/admin/api/licenses?filter=unactivated", headers=headers).get_json()
    assert lst_unact["total"] >= 2

    st = client.get("/admin/api/stats", headers=headers).get_json()
    assert st["target_scope"] == "SELECTED"
    assert st["legacy_issued_keys"] == 2
    assert st["targeted_registration"] >= 3
    # 2 key mới chưa có email đang được chỉ định -> will_show_lps_form == 2 (vì Key 1 đã bổ sung email xong!)
    assert st["will_show_lps_form"] == 2


def test_bulk_enable_by_exact_count_waves_and_priority(v2_app):
    db = v2_app.extensions["server_v2_db"]
    client = v2_app.test_client()
    headers = _admin_login(client)

    # Bắt đầu từ trạng thái OFF để test auto_switch_to_selected
    client.post("/admin/api/lps-registration/toggle", headers=headers, json={"target_scope": "OFF"})

    # Tạo 6 key chưa có email + 1 key đã có email + 1 key thu hồi + 1 key miễn trừ
    created = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={"mode": "legacy_key_only", "customer_name": "Pool", "duration": "Vĩnh viễn", "pro_duration": "Không có", "quantity": 9},
    ).get_json()["items"]
    keys = [x["license_key"] for x in created]

    with db.transaction() as conn:
        # 6 key hợp lệ chưa email với last_seen_at & is_pro khác nhau
        conn.execute("UPDATE licenses SET last_seen_at = '2026-12-18 22:00:00', is_pro = 0 WHERE license_key = ?", (keys[0],))
        conn.execute("UPDATE licenses SET last_seen_at = '2026-12-18 21:00:00', is_pro = 0 WHERE license_key = ?", (keys[1],))
        conn.execute("UPDATE licenses SET last_seen_at = '2026-12-18 10:00:00', is_pro = 1, pro_expires_at = '2027-12-18 00:00:00' WHERE license_key = ?", (keys[2],))
        conn.execute("UPDATE licenses SET last_seen_at = '2026-12-17 10:00:00', is_pro = 1, pro_expires_at = '2027-12-18 00:00:00' WHERE license_key = ?", (keys[3],))
        conn.execute("UPDATE licenses SET last_seen_at = '2026-12-16 10:00:00', is_pro = 0 WHERE license_key = ?", (keys[4],))
        conn.execute("UPDATE licenses SET last_seen_at = '2026-12-15 10:00:00', is_pro = 0 WHERE license_key = ?", (keys[5],))
        # 3 key bị loại khỏi pool chưa có email
        conn.execute("UPDATE licenses SET email = 'da_co@gmail.com', email_verified = 1 WHERE license_key = ?", (keys[6],))
        conn.execute("UPDATE licenses SET revoked = 1 WHERE license_key = ?", (keys[7],))
        conn.execute("UPDATE licenses SET skip_lps_registration = 1 WHERE license_key = ?", (keys[8],))

    # Đợt 1 (Dry-Run): lọc N=2 theo hoạt động gần nhất -> phải ra đúng keys[0], keys[1]
    w1_dry = client.post(
        "/admin/api/licenses/bulk-lps-registration",
        headers=headers,
        json={
            "rule": "require",
            "dry_run": True,
            "filter": {"only_without_email": True, "only_not_targeted": True, "order_by": "last_seen_desc", "limit": 2},
        },
    ).get_json()
    assert w1_dry["matched_count"] == 2
    assert w1_dry["updated_count"] == 0
    assert w1_dry["keys"] == [keys[0], keys[1]]
    assert w1_dry["pool_stats"]["available_without_email"] == 6
    assert w1_dry["pool_stats"]["already_targeted_without_email"] == 0
    assert w1_dry["pool_stats"]["current_target_scope"] == "OFF"

    # Đợt 1 (Thật) + auto_switch_to_selected=True
    w1_real = client.post(
        "/admin/api/licenses/bulk-lps-registration",
        headers=headers,
        json={
            "rule": "require",
            "dry_run": False,
            "auto_switch_to_selected": True,
            "filter": {"only_without_email": True, "only_not_targeted": True, "order_by": "last_seen_desc", "limit": 2},
        },
    ).get_json()
    assert w1_real["updated_count"] == 2
    assert w1_real["keys"] == [keys[0], keys[1]]
    assert w1_real["auto_switched_to_selected"] is True
    assert w1_real["pool_stats"]["current_target_scope"] == "SELECTED"
    assert w1_real["pool_stats"]["already_targeted_without_email"] == 2
    assert w1_real["pool_stats"]["available_without_email"] == 4

    # Đợt 2: lọc N=3 ưu tiên gói Pro -> phải lấy 2 key Pro (keys[2], keys[3]) + 1 key còn lại (keys[4]), KHÔNG trùng đợt 1!
    w2_real = client.post(
        "/admin/api/licenses/bulk-lps-registration",
        headers=headers,
        json={
            "rule": "require",
            "dry_run": False,
            "filter": {"only_without_email": True, "only_not_targeted": True, "order_by": "pro_first", "limit": 3},
        },
    ).get_json()
    assert w2_real["updated_count"] == 3
    assert set(w2_real["keys"]).isdisjoint({keys[0], keys[1]})
    assert w2_real["keys"][:2] == [keys[2], keys[3]]
    assert w2_real["pool_stats"]["already_targeted_without_email"] == 5
    assert w2_real["pool_stats"]["available_without_email"] == 1

    # Đợt 3: nhập N=10 lớn hơn số còn lại (1) -> chỉ bật nốt keys[5]
    w3_real = client.post(
        "/admin/api/licenses/bulk-lps-registration",
        headers=headers,
        json={
            "rule": "require",
            "dry_run": False,
            "filter": {"only_without_email": True, "only_not_targeted": True, "order_by": "random", "limit": 10},
        },
    ).get_json()
    assert w3_real["updated_count"] == 1
    assert w3_real["keys"] == [keys[5]]
    assert w3_real["pool_stats"]["already_targeted_without_email"] == 6
    assert w3_real["pool_stats"]["available_without_email"] == 0

    # Kiểm tra /stats khớp pool
    st = client.get("/admin/api/stats", headers=headers).get_json()
    assert st["missing_email_targeted"] == 6
    assert st["missing_email_available"] == 0
    assert st["target_scope"] == "SELECTED"


# ------------------------------------------------------------------
# 8. Thời gian hết hạn tùy chỉnh khi tạo key + Thống kê tháng & Báo cáo Excel
# ------------------------------------------------------------------
def test_create_legacy_key_with_custom_expiry_dates(v2_app):
    client = v2_app.test_client()
    headers = _admin_login(client)

    r_ok = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "mode": "legacy_key_only",
            "customer_name": "Khách hẹn ngày cụ thể",
            "duration": "Ngày cụ thể",
            "expires_at": "2028-06-30",
            "pro_duration": "Ngày cụ thể",
            "pro_expires_at": "2027-06-30",
        },
    )
    assert r_ok.status_code == 201
    it = r_ok.get_json()["item"]
    assert it["email"] is None
    assert it["source_type"] == "LEGACY_ISSUED"
    assert it["expires_at"] == "2028-06-30 23:59:59"
    assert it["is_pro"] is True
    assert it["pro_expires_at"] == "2027-06-30 23:59:59"
    assert it["pro_days_remaining"] > 0

    # Từ chối ngày ở quá khứ
    r_past = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "mode": "legacy_key_only",
            "duration": "Vĩnh viễn",
            "pro_duration": "Ngày cụ thể",
            "pro_expires_at": "2020-01-01",
        },
    )
    assert r_past.status_code == 400


def test_monthly_stats_and_monthly_excel_export(v2_app):
    import io
    from openpyxl import load_workbook

    db = v2_app.extensions["server_v2_db"]
    client = v2_app.test_client()
    headers = _admin_login(client)

    # Tạo 3 key mới và đặt các tháng tạo khác nhau
    items = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={"mode": "legacy_key_only", "customer_name": "Theo tháng", "duration": "Vĩnh viễn", "pro_duration": "1 năm", "quantity": 3},
    ).get_json()["items"]
    with db.transaction() as conn:
        conn.execute("UPDATE licenses SET created_at = '2026-10-15 10:00:00' WHERE license_key = ?", (items[0]["license_key"],))
        conn.execute("UPDATE licenses SET created_at = '2026-12-02 10:00:00' WHERE license_key = ?", (items[1]["license_key"],))
        conn.execute("UPDATE licenses SET created_at = '2026-12-18 10:00:00' WHERE license_key = ?", (items[2]["license_key"],))

    ms = client.get("/admin/api/stats/monthly?year=2026&source=NEW_V2_ONLY", headers=headers).get_json()
    assert ms["ok"] is True
    assert ms["totals"]["total"] == 3
    by_m = {m["month"]: m["total"] for m in ms["months"]}
    assert by_m["2026-12"] == 2
    assert by_m["2026-10"] == 1

    # Tải Excel riêng tháng 2026-12 (file thống nhất 4 sheet)
    resp = client.get("/admin/api/reports/monthly-keys.xlsx?month=2026-12&source=NEW_V2_ONLY", headers=headers)
    assert resp.status_code == 200
    assert "spreadsheetml.sheet" in resp.content_type
    wb = load_workbook(io.BytesIO(resp.data))
    assert wb.sheetnames == [
        "Tong_hop_theo_thang",
        "Chi_tiet_giao_dich",
        "Chi_tiet_tung_key",
        "Tong_hop_theo_khach",
        "Gia_Hạn",
    ]
    ws_detail = wb["Chi_tiet_tung_key"]
    # 4 dòng đầu là tiêu đề + header -> có đúng 2 dòng dữ liệu (row 5 và 6)
    assert ws_detail.max_row == 6


def test_email_supplemented_excel_dynamic_pro_countdown_330_to_300(v2_app):
    import io
    from openpyxl import load_workbook
    from server_v2.excel_reports import build_email_supplemented_workbook

    db = v2_app.extensions["server_v2_db"]
    client = v2_app.test_client()
    headers = _admin_login(client)

    t0 = datetime(2026, 12, 18, 10, 0, 0, tzinfo=VN_TZ)
    pro_exp_dt = t0 + timedelta(days=330)
    pro_exp_str = pro_exp_dt.strftime("%Y-%m-%d 23:59:59")

    # Tạo 1 key đã bổ sung email (Pro còn đúng 330 ngày tại t0) và 1 key chưa có email
    r_has = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "customer_name": "Anh Hùng 330d",
            "email": "hung330@gmail.com",
            "password": "Password123",
            "email_verified": True,
            "duration": "Vĩnh viễn",
            "pro_duration": "Ngày cụ thể",
            "pro_expires_at": pro_exp_str,
        },
    ).get_json()["item"]
    client.post(
        "/admin/api/licenses",
        headers=headers,
        json={"mode": "legacy_key_only", "customer_name": "Chưa Email", "duration": "Vĩnh viễn", "pro_duration": "Không có"},
    )

    with db.readonly() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM licenses").fetchall()]

    # Xuất tại T0 -> phải ra đúng 330 ngày (và chỉ có 1 dòng tài khoản đã có Email)
    xlsx_t0, sum_t0 = build_email_supplemented_workbook(rows, now=t0)
    assert sum_t0["total_exported"] == 1
    wb0 = load_workbook(io.BytesIO(xlsx_t0))
    ws0 = wb0["Tai_khoan_bo_sung_Email"]
    headers_row = [ws0.cell(row=4, column=c).value for c in range(1, ws0.max_column + 1)]
    assert "Mật khẩu chuẩn LPS" not in headers_row
    rem_col = headers_row.index("Số ngày Pro còn lại (tại ngày xuất)") + 1
    status_col = headers_row.index("Trạng thái Pro (tại ngày xuất)") + 1
    assert ws0.cell(row=5, column=rem_col).value == 330
    assert ws0.cell(row=5, column=status_col).value == "Pro còn hạn"

    # Xuất sau 30 ngày (T0 + 30d) -> phải tự trừ đúng còn 300 ngày!
    xlsx_t30, _ = build_email_supplemented_workbook(rows, now=t0 + timedelta(days=30))
    ws30 = load_workbook(io.BytesIO(xlsx_t30))["Tai_khoan_bo_sung_Email"]
    assert ws30.cell(row=5, column=rem_col).value == 300

    # Xuất sau 331 ngày -> quá hạn -> còn 0 ngày & Hết hạn Pro!
    xlsx_exp, _ = build_email_supplemented_workbook(rows, now=t0 + timedelta(days=331))
    ws_exp = load_workbook(io.BytesIO(xlsx_exp))["Tai_khoan_bo_sung_Email"]
    assert ws_exp.cell(row=5, column=rem_col).value == 0
    assert ws_exp.cell(row=5, column=status_col).value == "Hết hạn Pro"

    # Test HTTP endpoint với include_passwords=1 -> có cột mật khẩu & ghi Audit Log
    resp_pwd = client.get("/admin/api/reports/email-supplemented.xlsx?include_passwords=1", headers=headers)
    assert resp_pwd.status_code == 200
    ws_pwd = load_workbook(io.BytesIO(resp_pwd.data))["Tai_khoan_bo_sung_Email"]
    h_pwd = [ws_pwd.cell(row=4, column=c).value for c in range(1, ws_pwd.max_column + 1)]
    assert "Mật khẩu chuẩn LPS" in h_pwd
    pwd_col = h_pwd.index("Mật khẩu chuẩn LPS") + 1
    assert ws_pwd.cell(row=5, column=pwd_col).value == "Password123"
    assert r_has["license_key"] == ws_pwd.cell(row=5, column=2).value

    audits = client.get("/admin/api/audit?action=EXPORT_EMAIL_REPORT_WITH_PASSWORDS", headers=headers).get_json()["items"]
    assert len(audits) == 1


# ------------------------------------------------------------------
# 9. Xóa / Sửa key, Gia hạn Pro & Xuất 1 file Excel 4 sheet
# ------------------------------------------------------------------
def test_delete_and_bulk_delete_licenses_with_synced_guard(v2_app):
    db = v2_app.extensions["server_v2_db"]
    client = v2_app.test_client()
    headers = _admin_login(client)

    created = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "mode": "legacy_key_only",
            "customer_name": "Khách xóa test",
            "duration": "Vĩnh viễn",
            "pro_duration": "1 tháng",
            "quantity": 3,
        },
    ).get_json()["items"]
    k_normal, k_synced, k_bulk_synced = [x["license_key"] for x in created]

    # Đánh dấu 2 key là SYNCED trên LPS
    with db.transaction() as conn:
        conn.execute("UPDATE licenses SET lps_sync_status = 'SYNCED' WHERE license_key IN (?, ?)", (k_synced, k_bulk_synced))

    # 1. Xóa key thường -> 200 OK, ghi audit snapshot, giữ nguyên license_transactions
    r_del = client.delete(f"/admin/api/licenses/{k_normal}", headers=headers)
    assert r_del.status_code == 200
    assert r_del.get_json()["deleted_key"] == k_normal
    assert client.get(f"/admin/api/licenses/{k_normal}", headers=headers).status_code == 404
    tx_after = client.get(f"/admin/api/licenses/{k_normal}/transactions", headers=headers)
    assert tx_after.status_code == 200
    assert len(tx_after.get_json()["transactions"]) == 1  # Vẫn giữ lịch sử mua mới

    del_audits = client.get("/admin/api/audit?action=ADMIN_DELETE_LICENSE", headers=headers).get_json()["items"]
    assert any(a["target_key"] == k_normal and a["details"]["snapshot"]["license_key"] == k_normal for a in del_audits)

    # 2. Xóa key SYNCED không có force -> 409 requires_force
    r_guard = client.delete(f"/admin/api/licenses/{k_synced}", headers=headers)
    assert r_guard.status_code == 409
    assert r_guard.get_json()["requires_force"] is True

    # 3. Xóa key SYNCED có force=1 -> 200 OK
    r_force = client.delete(f"/admin/api/licenses/{k_synced}?force=1", headers=headers)
    assert r_force.status_code == 200

    # 4. Bulk delete (1 key không tồn tại + 1 key SYNCED) khi force=False -> bỏ qua SYNCED
    r_bulk1 = client.post(
        "/admin/api/licenses/bulk-delete",
        headers=headers,
        json={"keys": [k_bulk_synced, "CBPR-NOTEXIST00000000"], "force": False},
    )
    assert r_bulk1.status_code == 200
    b1 = r_bulk1.get_json()
    assert b1["deleted_count"] == 0
    assert b1["skipped_synced"] == [k_bulk_synced]
    assert b1["not_found"] == ["CBPR-NOTEXIST00000000"]

    # Bulk delete với force=True -> xóa thành công
    r_bulk2 = client.post(
        "/admin/api/licenses/bulk-delete",
        headers=headers,
        json={"keys": [k_bulk_synced], "force": True},
    )
    assert r_bulk2.status_code == 200
    assert r_bulk2.get_json()["deleted_count"] == 1


def test_pro_renewal_modes_and_transaction_history(v2_app):
    client = v2_app.test_client()
    headers = _admin_login(client)

    # Tạo key chưa có Pro (Cơ bản)
    it = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "customer_name": "Anh Minh Pro",
            "email": "minh.pro@gmail.com",
            "password": "Password123",
            "duration": "Vĩnh viễn",
            "pro_duration": "Không có",
        },
    ).get_json()["item"]
    key = it["license_key"]
    assert it["is_pro"] is False

    # 1. Nâng cấp Pro lần đầu (+1 tháng = 30 ngày) -> event_type = PRO_UPGRADE
    r1 = client.post(
        f"/admin/api/licenses/{key}/renew-pro",
        headers=headers,
        json={"mode": "preset", "preset": "1 tháng", "calc_from": "auto", "amount_vnd": 200000, "note": "Lên Pro lần đầu"},
    )
    assert r1.status_code == 200
    d1 = r1.get_json()
    assert d1["item"]["is_pro"] is True
    assert d1["item"]["pro_days_remaining"] == 30
    assert d1["transaction"]["event_type"] == "PRO_UPGRADE"
    assert d1["transaction"]["days_added"] == 30
    assert d1["transaction"]["amount_vnd"] == 200000

    # 2. Gia hạn tiếp +1 năm (auto cộng dồn từ hạn cũ 30 ngày -> ~395 ngày) -> PRO_RENEWAL
    r2 = client.post(
        f"/admin/api/licenses/{key}/renew-pro",
        headers=headers,
        json={"mode": "preset", "preset": "1 năm", "calc_from": "auto", "amount_vnd": 1500000, "note": "Gia hạn 1 năm"},
    )
    assert r2.status_code == 200
    d2 = r2.get_json()
    assert d2["item"]["pro_days_remaining"] == 395
    assert d2["transaction"]["event_type"] == "PRO_RENEWAL"
    assert d2["transaction"]["days_added"] == 365
    assert d2["transaction"]["old_pro_expires_at"] == d1["item"]["pro_expires_at"]

    # 3. Cộng số ngày tùy chỉnh (+15 ngày) tính từ hôm nay (calc_from=now -> 15 ngày)
    r3 = client.post(
        f"/admin/api/licenses/{key}/renew-pro",
        headers=headers,
        json={"mode": "add_days", "days": 15, "calc_from": "now", "note": "Reset 15d"},
    )
    assert r3.status_code == 200
    assert r3.get_json()["item"]["pro_days_remaining"] == 15

    # 4. Chọn ngày cụ thể
    r4 = client.post(
        f"/admin/api/licenses/{key}/renew-pro",
        headers=headers,
        json={"mode": "exact_date", "exact_date": "2028-12-31", "note": "Chốt cuối 2028"},
    )
    assert r4.status_code == 200
    assert r4.get_json()["item"]["pro_expires_at"] == "2028-12-31 23:59:59"

    # Kiểm tra lịch sử giao dịch của key (1 NEW_PURCHASE + 1 PRO_UPGRADE + 3 PRO_RENEWAL = 5)
    det = client.get(f"/admin/api/licenses/{key}", headers=headers).get_json()
    assert len(det["transactions"]) == 5
    ev_types = [t["event_type"] for t in det["transactions"]]
    assert ev_types.count("NEW_PURCHASE") == 1
    assert ev_types.count("PRO_UPGRADE") == 1
    assert ev_types.count("PRO_RENEWAL") == 3


def test_unified_4sheet_excel_new_vs_renewal_and_customers(v2_app):
    import io
    from openpyxl import load_workbook

    client = v2_app.test_client()
    headers = _admin_login(client)

    # Khách A: mua mới + gia hạn Pro 1 năm (1.500.000đ)
    ka = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "customer_name": "Nguyễn Văn Gia Hạn",
            "email": "giahan@gmail.com",
            "password": "Password123",
            "duration": "Vĩnh viễn",
            "pro_duration": "1 tháng",
            "amount_vnd": 500000,
        },
    ).get_json()["item"]["license_key"]
    client.post(
        f"/admin/api/licenses/{ka}/renew-pro",
        headers=headers,
        json={"mode": "preset", "preset": "1 năm", "amount_vnd": 1500000, "note": "Khách gia hạn năm 2"},
    )

    # Khách B: chỉ mua mới, không gia hạn
    kb = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "customer_name": "Trần Thị Mua Mới",
            "email": "muamoi@gmail.com",
            "password": "Password123",
            "duration": "Vĩnh viễn",
            "pro_duration": "Không có",
            "amount_vnd": 300000,
        },
    ).get_json()["item"]["license_key"]

    resp = client.get("/admin/api/reports/monthly-keys.xlsx?year=ALL&source=ALL&event_type=ALL", headers=headers)
    assert resp.status_code == 200
    wb = load_workbook(io.BytesIO(resp.data))
    assert wb.sheetnames == [
        "Tong_hop_theo_thang",
        "Chi_tiet_giao_dich",
        "Chi_tiet_tung_key",
        "Tong_hop_theo_khach",
        "Gia_Hạn",
    ]

    # Sheet 1: Tong_hop_theo_thang -> tổng cộng có 2 mua mới, 1 gia hạn Pro, 3 tổng GD, doanh thu 2.300.000
    ws1 = wb["Tong_hop_theo_thang"]
    tot_vals = [ws1.cell(row=ws1.max_row, column=c).value for c in range(1, 12)]
    assert tot_vals[0] == "TỔNG CỘNG"
    assert tot_vals[1] == 2  # Key mua mới
    assert tot_vals[6] == 1  # Lượt gia hạn Pro
    assert tot_vals[9] == 3  # Tổng giao dịch
    assert tot_vals[10] == 2300000  # Doanh thu

    # Sheet 2: Chi_tiet_giao_dich -> 3 dòng dữ liệu (row 5..7): 2 Mua mới + 1 Gia hạn Pro
    ws2 = wb["Chi_tiet_giao_dich"]
    assert ws2.max_row == 7
    ev_labels = [ws2.cell(row=r, column=4).value for r in range(5, 8)]
    assert ev_labels.count("Mua mới") == 2
    assert ev_labels.count("Gia hạn Pro") == 1

    # Sheet 3: Chi_tiet_tung_key -> 2 key, phân biệt rõ "Đã gia hạn Pro (1 lần)" vs "Mua mới"
    ws3 = wb["Chi_tiet_tung_key"]
    assert ws3.max_row == 6
    key_cls = {ws3.cell(row=r, column=2).value: ws3.cell(row=r, column=3).value for r in range(5, 7)}
    assert key_cls[ka] == "Đã gia hạn Pro (1 lần)"
    assert key_cls[kb] == "Mua mới"

    # Sheet 4: Tong_hop_theo_khach -> 2 khách, phân biệt rõ "Có gia hạn Pro" vs "Chỉ mua mới"
    ws4 = wb["Tong_hop_theo_khach"]
    assert ws4.max_row == 6
    cust_cls = {ws4.cell(row=r, column=3).value: ws4.cell(row=r, column=4).value for r in range(5, 7)}
    assert cust_cls["giahan@gmail.com"] == "Có gia hạn Pro"
    assert cust_cls["muamoi@gmail.com"] == "Chỉ mua mới"

    # Sheet 5: Gia_Hạn -> CHỈ liệt kê khách đã gia hạn (Khách A), KHÔNG có Khách B; đủ 3 cột bắt buộc
    ws5 = wb["Gia_Hạn"]
    h5 = [ws5.cell(row=4, column=c).value for c in range(1, ws5.max_column + 1)]
    assert "Ngày mua đầu tiên" in h5
    assert "Ngày gia hạn" in h5
    assert "Số ngày gia hạn" in h5
    # Row 5 là bản gia hạn của Khách A, Row 6 là dòng TỔNG CỘNG (không có Khách B)
    assert ws5.max_row == 6
    col_email5 = h5.index("Email") + 1
    col_key5 = h5.index("Mã Key") + 1
    col_first_buy = h5.index("Ngày mua đầu tiên") + 1
    col_renew_date = h5.index("Ngày gia hạn") + 1
    col_renew_days = h5.index("Số ngày gia hạn") + 1
    assert ws5.cell(row=5, column=col_email5).value == "giahan@gmail.com"
    assert ws5.cell(row=5, column=col_key5).value == ka
    assert bool(ws5.cell(row=5, column=col_first_buy).value)
    assert bool(ws5.cell(row=5, column=col_renew_date).value)
    assert ws5.cell(row=5, column=col_renew_days).value == 365
    # Dòng tổng cộng
    assert ws5.cell(row=6, column=2).value == "TỔNG CỘNG"
    assert ws5.cell(row=6, column=col_renew_days).value == 365


# ------------------------------------------------------------------
# 10. Hỗ trợ Studio One Pro (SOPR-): APIs, Isolation, Admin, LPS Guard, Excel
# ------------------------------------------------------------------
def test_studio_one_activation_verify_and_cross_product_isolation(v2_app):
    db = v2_app.extensions["server_v2_db"]
    execute_import(db, _sample_firebase_backup())
    client = v2_app.test_client()
    headers = _admin_login(client)

    # 1. Admin cấp key Studio One Pro dạng cũ (prefix SOPR-)
    r_s1 = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "mode": "legacy_key_only",
            "software_type": "Studio One Pro",
            "customer_name": "Khách S1 Mới",
            "duration": "1 năm",
            "pro_duration": "1 tháng",
        },
    )
    assert r_s1.status_code == 201
    s1_item = r_s1.get_json()["item"]
    s1_key = s1_item["license_key"]
    assert s1_key.startswith("SOPR-")
    assert s1_item["software_type"] == "Studio One Pro"
    assert s1_item["activated"] is False

    # Sai prefix thủ công so với software_type -> 400
    r_bad_prefix = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "software_type": "Studio One Pro",
            "license_key": "CBPR-WRONGPREFIX1234",
            "customer_name": "Sai Prefix",
        },
    )
    assert r_bad_prefix.status_code == 400

    # 2. Kích hoạt /activate_license_s1 mặc định trả XOR + cấu trúc legacy có trường `data`
    s1_mid = "031b021c040d05381706350700080009"
    r_act = client.post(
        "/activate_license_s1",
        json={"key": s1_key, "machine_id": s1_mid},
    )
    assert r_act.status_code == 200
    assert "text/plain" in r_act.headers["Content-Type"]
    act_body = json.loads(xor_decrypt(r_act.get_data(as_text=True)))
    assert act_body["success"] is True
    assert act_body["software_type"] == "Studio One Pro"
    assert isinstance(act_body["data"], dict)
    assert act_body["data"]["key"] == s1_key
    assert act_body["data"]["machine_id"] == s1_mid
    assert act_body["data"]["activated"] is True
    assert act_body["data"]["is_pro"] is True
    assert act_body["expires_at"] is not None

    # 3. Kích hoạt lại cùng máy (không phân biệt hoa/thường hex) -> thành công
    r_react = client.post(
        "/activate_license_s1",
        headers={"X-Plain-Json": "1"},
        json={"key": s1_key, "machine_id": s1_mid.upper()},
    )
    assert r_react.status_code == 200
    assert r_react.get_json()["success"] is True

    # 4. Máy khác kích hoạt cùng key S1 -> HTTP 200 kèm success=False
    r_other = client.post(
        "/activate_license_s1",
        headers={"X-Plain-Json": "1"},
        json={"key": s1_key, "machine_id": "ffffffffffffffffffffffffffffffff"},
    )
    assert r_other.status_code == 200
    assert r_other.get_json()["success"] is False

    # 5. /verify_license_s1 & /verify_pro_license_s1 hợp lệ
    r_ver = client.post(
        "/verify_license_s1",
        headers={"X-Plain-Json": "1"},
        json={"key": s1_key, "machine_id": s1_mid},
    )
    assert r_ver.status_code == 200
    ver = r_ver.get_json()
    assert ver["valid"] is True
    assert ver["software_type"] == "Studio One Pro"
    assert ver["is_pro"] is True
    assert 29 <= ver["pro_days_remaining"] <= 31

    r_pro_s1 = client.post(
        "/verify_pro_license_s1",
        headers={"X-Plain-Json": "1"},
        json={"key": s1_key, "machine_id": s1_mid},
    )
    assert r_pro_s1.status_code == 200
    assert r_pro_s1.get_json()["has_pro"] is True

    # /verify_pro_license chung cũng hỗ trợ key SOPR-
    r_pro_common = client.post(
        "/verify_pro_license",
        headers={"X-Plain-Json": "1"},
        json={"key": s1_key, "machine_id": s1_mid},
    )
    assert r_pro_common.status_code == 200
    assert r_pro_common.get_json()["has_pro"] is True

    # 6. Tách biệt sản phẩm nghiêm ngặt (Cross-Product Isolation)
    # 6a. Key Cubase PR gửi vào *_s1 -> bị từ chối
    r_cb_on_s1_act = client.post(
        "/activate_license_s1",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"},
    )
    assert r_cb_on_s1_act.status_code == 200
    assert r_cb_on_s1_act.get_json()["success"] is False

    r_cb_on_s1_ver = client.post(
        "/verify_license_s1",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"},
    )
    assert r_cb_on_s1_ver.get_json()["valid"] is False

    r_cb_on_s1_pro = client.post(
        "/verify_pro_license_s1",
        headers={"X-Plain-Json": "1"},
        json={"key": "CBPR-AAAA1111BBBB2222", "machine_id": "LEGACY-MID-1"},
    )
    assert r_cb_on_s1_pro.get_json()["valid"] is False

    # 6b. Key Studio One Pro gửi vào endpoint Cubase PR -> bị từ chối
    r_s1_on_cb_act = client.post(
        "/activate_license",
        headers={"X-Plain-Json": "1"},
        json={"key": s1_key, "machine_id": s1_mid},
    )
    assert r_s1_on_cb_act.status_code == 200
    assert r_s1_on_cb_act.get_json()["success"] is False

    r_s1_on_cb_ver = client.post(
        "/verify_license",
        headers={"X-Plain-Json": "1"},
        json={"key": s1_key, "machine_id": s1_mid},
    )
    assert r_s1_on_cb_ver.get_json()["valid"] is False


def test_studio_one_lps_sync_guard_admin_filters_and_excel(v2_app):
    from openpyxl import load_workbook

    db = v2_app.extensions["server_v2_db"]
    client = v2_app.test_client()
    headers = _admin_login(client)

    # Tạo 1 key Cubase PR và 1 key Studio One Pro (đều có email verified sẵn sàng sync)
    cb = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "software_type": "Cubase PR",
            "customer_name": "Khách Cubase",
            "email": "khach1@gmail.com",
            "password": "Password123",
            "email_verified": True,
            "duration": "Vĩnh viễn",
            "pro_duration": "1 năm",
        },
    ).get_json()["item"]
    s1 = client.post(
        "/admin/api/licenses",
        headers=headers,
        json={
            "software_type": "Studio One Pro",
            "customer_name": "Khách S1",
            "email": "s1user@gmail.com",
            "password": "Password123",
            "email_verified": True,
            "duration": "Vĩnh viễn",
            "pro_duration": "1 năm",
        },
    ).get_json()["item"]

    # 1. Bộ lọc software_type trên Admin API & /stats
    st = client.get("/admin/api/stats", headers=headers).get_json()
    assert st["software_counts"]["Cubase PR"] == 1
    assert st["software_counts"]["Studio One Pro"] == 1

    lst_s1 = client.get("/admin/api/licenses?software_type=Studio%20One%20Pro", headers=headers).get_json()
    assert lst_s1["total"] == 1
    assert lst_s1["items"][0]["license_key"] == s1["license_key"]

    # 2. LPS Sync Safety Guard: chưa cấu hình lps_mapping_s1 -> S1 bị SKIP an toàn, KHÔNG cấp nhầm gói Cubase PR
    fake_lps = FakeLpsAdminClient()
    fake_lps.customers["s1user@gmail.com"] = {
        "id": "user-uuid-s1",
        "email": "s1user@gmail.com",
        "emailVerifiedAt": "2026-12-18T00:00:00Z",
    }
    res_guard = sync_licenses(db, lps_client=fake_lps, dry_run=False)
    assert res_guard["counts"]["synced"] == 1  # Chỉ Cubase PR được cấp
    assert res_guard["counts"]["skipped"] == 1  # Studio One Pro bị bỏ qua an toàn
    s1_res = next(x for x in res_guard["results"] if x["key"] == s1["license_key"])
    assert s1_res["result"] == "SKIPPED"
    assert "Studio One Pro" in s1_res["message"]

    # 3. Cấu hình lps_mapping_s1 qua PUT /admin/api/settings -> đồng bộ S1 dùng đúng tier/listing S1
    r_cfg = client.put(
        "/admin/api/settings",
        headers=headers,
        json={
            "lps_mapping_s1": {
                "listing_id": "s1-listing-uuid",
                "software_child_id": "s1-child-uuid",
                "basic_tier_id": "s1-basic-tier-uuid",
                "pro_tier_id": "s1-pro-tier-uuid",
            }
        },
    )
    assert r_cfg.status_code == 200
    assert "lps_mapping_s1" in r_cfg.get_json()["updated"]
    cfg_after = client.get("/admin/api/settings", headers=headers).get_json()
    assert cfg_after["lps_mapping_s1"]["listing_id"] == "s1-listing-uuid"

    res_s1_sync = sync_licenses(db, keys=[s1["license_key"]], lps_client=fake_lps, dry_run=False)
    assert res_s1_sync["counts"]["synced"] == 1
    assert fake_lps.granted[-1]["tier_id"] == "s1-pro-tier-uuid"

    # 4. Xuất Excel lọc theo software_type=Studio One Pro & có cột "Phần mềm"
    resp_m = client.get("/admin/api/reports/monthly-keys.xlsx?software_type=Studio%20One%20Pro", headers=headers)
    assert resp_m.status_code == 200
    wb_m = load_workbook(io.BytesIO(resp_m.data))
    ws_k = wb_m["Chi_tiet_tung_key"]
    headers_k = [ws_k.cell(row=4, column=c).value for c in range(1, ws_k.max_column + 1)]
    assert "Phần mềm" in headers_k
    assert ws_k.max_row == 5  # Đúng 1 dòng dữ liệu Studio One Pro
    assert ws_k.cell(row=5, column=headers_k.index("Phần mềm") + 1).value == "Studio One Pro"

    resp_e = client.get("/admin/api/reports/email-supplemented.xlsx?software_type=Studio%20One%20Pro", headers=headers)
    assert resp_e.status_code == 200
    ws_e = load_workbook(io.BytesIO(resp_e.data))["Tai_khoan_bo_sung_Email"]
    headers_e = [ws_e.cell(row=4, column=c).value for c in range(1, ws_e.max_column + 1)]
    assert "Phần mềm" in headers_e
    assert ws_e.max_row == 5
    assert ws_e.cell(row=5, column=headers_e.index("Phần mềm") + 1).value == "Studio One Pro"
