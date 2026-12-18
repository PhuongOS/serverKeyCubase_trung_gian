# -*- coding: utf-8 -*-
"""Dịch vụ chuyển đổi (dich_vu_chuyen_doi/app.py): JSON thường, giới hạn tần suất, không lên khi thiếu khoá hay cầm khoá pls-key."""
import importlib.util
import json
import os
import sys

import pytest

GOC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(GOC, "dich_vu_chuyen_doi"))
sys.path.append(os.path.join(GOC, "tests"))
# Nạp theo đường dẫn: thư mục gốc cũng có app.py (server CŨ, import là khởi tạo Firebase thật).
_spec = importlib.util.spec_from_file_location("dich_vu_app", os.path.join(GOC, "dich_vu_chuyen_doi", "app.py"))
dich_vu_app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dich_vu_app)
GIOI_HAN, create_app = dich_vu_app.GIOI_HAN, dich_vu_app.create_app

from chuyen_doi_bp import bam_may  # noqa: E402
from test_update_remote import FakeDB  # noqa: E402

KEY = "CBPR-ABCDEFGH12345678"


@pytest.fixture
def dv():
    store = {"may": {KEY: {"m": bam_may("M1")}}}
    db = FakeDB(store)
    return create_app(env={}, db=db).test_client(), db, store


def test_thieu_khoa_firebase_thi_khong_khoi_dong():
    with pytest.raises(RuntimeError, match="FIREBASE_KEY_JSON"):
        create_app(env={})


def test_cam_khoa_pls_key_thi_khong_khoi_dong():
    with pytest.raises(RuntimeError, match="khoa pls-key"):
        create_app(env={"FIREBASE_KEY_JSON": json.dumps({"project_id": "pls-key"})})


def test_healthz_va_json_thuong_chi_ghi_nhanh_moi(dv):
    c, db, store = dv
    assert c.get("/healthz").get_json() == {"ok": True}
    r = c.post("/chuyen_doi/dang_ky", json={"key": KEY.lower(), "machine_id": "M1", "email": "A@b.co"})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "email": "a@b.co"}  # JSON đọc thẳng, không XOR
    assert [x for x in db.log if x[0] != "get"] == [("update", f"lps_migration/{KEY}")]
    assert store["may"] == {KEY: {"m": bam_may("M1")}}


def test_gioi_han_tan_suat_theo_ip(dv):
    c, _, _ = dv
    for _ in range(GIOI_HAN):
        assert c.post("/chuyen_doi/trang_thai", json={"key": KEY, "machine_id": "M1"}).status_code == 200
    assert c.post("/chuyen_doi/trang_thai", json={"key": KEY, "machine_id": "M1"}).status_code == 429
    assert c.post("/chuyen_doi/trang_thai", json={"key": KEY, "machine_id": "M1"},
                  headers={"X-Real-IP": "1.2.3.4"}).status_code == 200
    assert c.get("/healthz").status_code == 200


def test_doi_may_sau_khi_xuat_lai_bang(dv):
    c, _, store = dv
    hoi = lambda m: c.post("/chuyen_doi/trang_thai", json={"key": KEY, "machine_id": m})  # noqa: E731
    assert hoi("M1").status_code == 200
    store["may"][KEY] = {"m": bam_may("M2")}  # admin reset máy, chạy lại `xuat-may --that`
    assert hoi("M2").status_code == 200
    assert hoi("M1").status_code == 403
    assert json.loads(hoi("SAI").data)["message"] == "Key khong thuoc may nay"
