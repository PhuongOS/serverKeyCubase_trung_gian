# -*- coding: utf-8 -*-
"""chuyen_doi_bp: chỉ đúng chủ key (key + mã máy băm ở may/) mới ghi được email, và chỉ ghi 2 trường mới."""
import copy
import json
import os
import sys

import pytest
from flask import Flask

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dich_vu_chuyen_doi"))

from chuyen_doi import bang_may  # noqa: E402
from chuyen_doi_bp import create_chuyen_doi_blueprint  # noqa: E402
from test_update_remote import FakeDB, _xor_gia  # noqa: E402

KEY = "CBPR-ABCDEFGH12345678"


@pytest.fixture
def mt():
    pls_key = {
        "active": {"admin": {"t1": {"key": KEY, "machine_id": "M1", "activated": True, "is_pro": True}},
                   "dl": {"t2": {"key": "CBPR-KHAC", "machine_id": "M2"}}},
        "active_s1": {"admin": {"t3": {"key": "S1-XXXX", "machine_id": "M3"}}},
    }
    store = {"may": bang_may(pls_key)}  # DB chuyển đổi: chỉ có bảng máy đã băm, không có key cũ
    assert "M1" not in json.dumps(store) and set(store["may"]) == {KEY, "CBPR-KHAC"}
    db = FakeDB(store)
    app = Flask(__name__)
    app.register_blueprint(create_chuyen_doi_blueprint(db, _xor_gia))
    return app.test_client(), db, store


def _post(c, url, **body):
    r = c.post(url, json=body)
    return r.status_code, json.loads(r.data)


def test_dang_ky_dung_chu_chi_ghi_2_truong(mt):
    c, db, store = mt
    truoc = copy.deepcopy(store)
    ma, kq = _post(c, "/chuyen_doi/dang_ky", key=" cbpr-abcdefgh12345678 ", machine_id="M1", email=" A@Gmail.com ")
    assert (ma, kq["ok"], kq["email"]) == (200, True, "a@gmail.com")
    hs = store.pop("lps_migration")[KEY]
    assert hs["email"] == "a@gmail.com" and hs["email_luc"]
    # Bảng máy còn nguyên từng byte; chỉ đúng 1 lệnh update vào nhánh mới
    assert store == truoc
    assert [x for x in db.log if x[0] != "get"] == [("update", f"lps_migration/{KEY}")]


@pytest.mark.parametrize("body,ma", [
    ({"key": KEY, "machine_id": "M-KHAC", "email": "a@b.co"}, 403),   # key đúng, máy khác -> mạo nhận
    ({"key": "CBPR-SAI", "machine_id": "M1", "email": "a@b.co"}, 404),
    ({"key": KEY, "machine_id": "M1", "email": "khong-phai-email"}, 400),
    ({"key": KEY, "email": "a@b.co"}, 400),
    ({"key": "S1-XXXX", "machine_id": "M3", "email": "a@b.co"}, 404),  # S1 chưa mở
    ({"key": "lps_migration/" + KEY, "machine_id": "M1", "email": "a@b.co"}, 404),  # key không thành đường dẫn
    ({"key": KEY + "/x", "machine_id": "M1", "email": "a@b.co"}, 404),
])
def test_tu_choi_khong_ghi_gi(mt, body, ma):
    c, db, _ = mt
    assert _post(c, "/chuyen_doi/dang_ky", **body)[0] == ma
    assert not [x for x in db.log if x[0] != "get"]


def test_da_chuyen_sang_lps_thi_khong_doi_email(mt):
    c, db, store = mt
    _post(c, "/chuyen_doi/dang_ky", key=KEY, machine_id="M1", email="a@b.co")
    store["lps_migration"][KEY]["trang_thai"] = "XONG"
    ma, kq = _post(c, "/chuyen_doi/dang_ky", key=KEY, machine_id="M1", email="moi@b.co")
    assert (ma, kq["email"]) == (409, "a@b.co")
    assert store["lps_migration"][KEY]["email"] == "a@b.co"
    assert _post(c, "/chuyen_doi/trang_thai", key=KEY, machine_id="M1")[1]["da_chuyen"] is True


def test_doi_email_khi_chua_chuyen_va_trang_thai(mt):
    c, _, _ = mt
    assert _post(c, "/chuyen_doi/trang_thai", key=KEY, machine_id="M1")[1] == {
        "ok": True, "da_dang_ky": False, "email": None, "da_chuyen": False}
    _post(c, "/chuyen_doi/dang_ky", key=KEY, machine_id="M1", email="sai@b.co")
    _post(c, "/chuyen_doi/dang_ky", key=KEY, machine_id="M1", email="dung@b.co")
    assert _post(c, "/chuyen_doi/trang_thai", key=KEY, machine_id="M1")[1]["email"] == "dung@b.co"
    assert _post(c, "/chuyen_doi/trang_thai", key=KEY, machine_id="M2")[0] == 403


def test_khop_hardware_id_khi_machine_id_da_troi():
    # Server cũ nhận máy bằng hardware_id và không sửa machine_id -> machine_id trong DB có thể đã cũ.
    store = {"may": bang_may({"active": {"a": {"t": {"key": KEY, "machine_id": "M-CU", "hardware_id": "HW-1"}}}})}
    db = FakeDB(store)
    app = Flask(__name__)
    app.register_blueprint(create_chuyen_doi_blueprint(db, _xor_gia))
    c = app.test_client()
    assert _post(c, "/chuyen_doi/trang_thai", key=KEY, machine_id="M-MOI", hardware_id="hw-1")[0] == 200
    assert _post(c, "/chuyen_doi/trang_thai", key=KEY, machine_id="M-CU")[0] == 200
    assert _post(c, "/chuyen_doi/trang_thai", key=KEY, machine_id="M-MOI", hardware_id="HW-KHAC")[0] == 403
    assert _post(c, "/chuyen_doi/trang_thai", key=KEY, hardware_id="HW1")[0] == 200  # chỉ gửi hardware_id
