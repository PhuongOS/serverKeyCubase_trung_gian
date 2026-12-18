# -*- coding: utf-8 -*-
import ast
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import giam_sat  # noqa: E402
from chuyen_doi import VN, bam_may  # noqa: E402

NOW = datetime(2026, 11, 3, 12, 0, tzinfo=VN)


def _k(key, may="M"):
    return {"key": key, "software_type": "Cubase PR", "expires_at": "2125-01-01 00:00:00", "machine_id": may}


DB = {"active": {"admin": {"a": _k("K-CHUA"), "b": _k("K-CHO"), "c": _k("K-CHO-LAU"), "d": _k("K-XONG"),
                           "e": _k("K-DUNG"), "f": _k("K-CHUA"),                    # f: trùng key - đếm một lần
                           "g": {**_k("K-MAC"), "software_type": "Cubase MacOS"}}},   # LPS chưa nhận Mac
      "active_s1": {"admin": {"x": _k("S1-KHAC")}}}                         # không phải Cubase: bỏ
MIG = {"K-CHO": {"email": "a@x.vn", "email_luc": "2026-11-03 10:00:00"},
       "K-CHO-LAU": {"email": "b@x.vn", "email_luc": "2026-11-01 10:00:00"},
       "K-XONG": {"email": "c@x.vn", "trang_thai": "XONG", "goi": "BASIC", "license_id": "L1"},
       "K-DUNG": {"email": "d@x.vn", "trang_thai": "DANG_CAP"},
       "K-DA-XOA": {"email": "e@x.vn", "trang_thai": "XONG"}}


def test_tong_hop_dem_trang_thai_va_canh_bao():
    may = {k: {"m": bam_may("M")} for k in ("K-CHUA", "K-CHO", "K-CHO-LAU", "K-XONG")}   # thiếu K-DUNG
    d = giam_sat.tong_hop(DB, MIG, may, NOW)
    assert d["dem"]["key"] == 6 and d["dem"]["du_dieu_kien"] == 5
    assert (d["dem"]["Chưa đăng ký"], d["dem"]["Chờ cấp"], d["dem"]["Đã cấp"], d["dem"]["Dừng giữa chừng"]) == (2, 2, 1, 1)
    assert d["dem"]["lech_may"] == 2   # K-DUNG, K-MAC thieu
    cb = "\n".join(d["canh_bao"])
    assert "xuat-may --that" in cb and "K-CHO-LAU" in cb and "K-CHO:" not in cb   # chờ < 1 ngày thì chưa báo
    assert "K-DUNG: trang_thai = DANG_CAP" in cb and "K-DA-XOA" in cb
    dong = {r["key"]: r for r in d["dong"]}
    assert dong["K-DUNG"]["may"] == "thiếu" and dong["K-XONG"]["license_id"] == "L1"


def test_may_lech_khi_admin_reset_may():
    d = giam_sat.tong_hop({"active": {"a": {"x": _k("K", may="MOI")}}}, {}, {"K": {"m": bam_may("CU")}}, NOW)
    assert d["dong"][0]["may"] == "lệch" and d["dem"]["lech_may"] == 1


def test_trang_hien_du_lieu_va_loi(monkeypatch):
    monkeypatch.setattr(giam_sat, "_suc_khoe", lambda: "chạy")
    monkeypatch.setattr(giam_sat, "_doc_live", lambda *a: DB)
    monkeypatch.setattr(giam_sat, "_ref", lambda p: type("R", (), {"get": lambda s: MIG if p == giam_sat.MIG else {}})())
    html = giam_sat.app.test_client().get("/").get_data(as_text=True)
    assert "K-CHO-LAU" in html and "c@x.vn" in html

    def hong(*a):
        raise RuntimeError("mat mang")
    monkeypatch.setattr(giam_sat, "_doc_live", hong)
    html = giam_sat.app.test_client().get("/").get_data(as_text=True)
    assert "Không đọc được Firebase: mat mang" in html


def test_chi_doc_khong_goi_ham_ghi_firebase():
    cay = ast.parse(open(giam_sat.__file__, encoding="utf-8").read())
    goi = {n.func.attr for n in ast.walk(cay) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not goi & {"set", "update", "push", "delete", "transaction", "set_if_unchanged"}
    assert '"127.0.0.1"' in open(giam_sat.__file__, encoding="utf-8").read()
