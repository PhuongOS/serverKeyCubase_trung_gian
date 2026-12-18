# -*- coding: utf-8 -*-
"""quyen() phải cấp đúng thứ verify_license / verify_pro_license đang cấp."""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pytest  # noqa: E402

from chuyen_doi import VINH_VIEN, VN, Lps, bam_may, bang_may, cac_key, dong_bo, ha_cap, nhan, quyen  # noqa: E402

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=VN)


def key(**kw):
    base = {"key": "CBPR-TEST", "software_type": "Cubase PR", "duration": "Vĩnh viễn", "activated": True,
            "activated_at": "2025-01-01 10:00:00", "expires_at": "2125-01-01 10:00:00", "is_pro": False}
    return {**base, **kw}


def test_vinh_vien_khong_pro():
    assert quyen(key(), NOW) == {"nen": VINH_VIEN, "pro": None, "hanh_dong": "CAP", "ly_do": ""}


def test_pro_con_han_giu_dung_ngay():
    q = quyen(key(is_pro=True, pro_duration="1 năm", pro_expires_at="2027-03-05 08:00:00"), NOW)
    assert q["pro"] == datetime(2027, 3, 5, 8, 0, tzinfo=VN)


def test_pro_het_han_chi_con_ban_nen():
    q = quyen(key(is_pro=True, pro_duration="7 ngày", pro_expires_at="2026-10-01 08:00:00"), NOW)
    assert (q["hanh_dong"], q["nen"], q["pro"]) == ("CAP", VINH_VIEN, None)


def test_pro_vinh_vien_va_pro_khong_ngay():
    assert quyen(key(is_pro=True, pro_duration="Vĩnh viễn", pro_expires_at="2125-09-07 17:12:02"), NOW)["pro"] == VINH_VIEN
    # verify_pro_license: is_pro mà không có ngày -> has_pro = True
    assert quyen(key(is_pro=True, pro_expires_at=None), NOW)["pro"] == VINH_VIEN


def test_is_pro_false_thi_khong_pro_du_ngay_con_han():
    # verify_pro_license trả has_pro = is_pro, không nhìn ngày khi is_pro False
    assert quyen(key(is_pro=False, pro_expired=True, pro_expires_at="2027-01-01 00:00:00"), NOW)["pro"] is None


def test_status_inactive_van_con_quyen():
    # 'inactive' = admin reset máy; verify_license không xét status
    q = quyen(key(status="inactive", activated=False, deactivated_at="2026-01-01 00:00:00"), NOW)
    assert (q["hanh_dong"], q["nen"]) == ("CAP", VINH_VIEN)


def test_admin_dat_han_ban_nen():
    q = quyen(key(expires_at="2027-09-04 23:59:59", expiry_date="2027-09-04"), NOW)
    assert q["nen"] == datetime(2027, 9, 4, 23, 59, 59, tzinfo=VN)
    assert quyen(key(expires_at="2026-07-14 23:59:59"), NOW)["hanh_dong"] == "BO"


def test_chua_kich_hoat_khong_expires_at():
    q = quyen(key(activated=False, activated_at=None, expires_at=None, duration="1 năm"), NOW)
    assert q["nen"] == datetime(2027, 11, 1, 12, 0, tzinfo=VN)
    assert quyen(key(activated=False, activated_at=None, expires_at=None), NOW)["nen"] == VINH_VIEN


def test_ngay_sai_hoac_san_pham_la_thi_duyet():
    assert quyen(key(expires_at="khong-phai-ngay"), NOW)["hanh_dong"] == "DUYET"
    assert quyen(key(is_pro=True, pro_expires_at="2027"), NOW)["hanh_dong"] == "DUYET"
    assert quyen(key(software_type="Cubase 99"), NOW)["hanh_dong"] == "DUYET"


class FakeLps:
    def __init__(self, khach=True):
        self.khach, self.goi = khach, []

    def tim_khach(self, email):
        return {"id": "u1", "email": email, "emailVerifiedAt": "2026-11-01"} if self.khach else None

    def cap(self, user_id, sp, goi, het_han, ghi_chu):
        self.goi.append(("cap", user_id, sp, goi, het_han))
        return f"lic{len(self.goi)}"

    def thu_hoi(self, lic):
        self.goi.append(("thu_hoi", lic))


def _ghi(store):
    return lambda k, d: store.setdefault(k, {}).update(d)


def test_nhan_chay_kho_va_chan_key_da_nhan():
    db = {"active": {"dl": {"t1": key()}}, "lps_migration": {"CBPR-TEST": {"trang_thai": "DANG_CAP"}}}
    with pytest.raises(SystemExit, match="DA DUOC NHAN"):
        nhan(db, "cbpr-test", "a@b.c", NOW)
    db["lps_migration"] = {"CBPR-TEST": {"email": "a@b.c"}}  # app mới gửi email, chưa cấp -> cấp được
    assert nhan(db, " cbpr-test ", "a@b.c", NOW)["goi"] == "BASIC"
    assert len(list(cac_key(db))) == 1


def test_nhan_that_pro_co_han():
    db = {"active": {"dl": {"t1": key(is_pro=True, pro_expires_at="2027-03-05 08:00:00")}}}
    lps, store = FakeLps(), {}
    r = nhan(db, "CBPR-TEST", "a@b.c", NOW, lps, _ghi(store))
    assert lps.goi == [("cap", "u1", "Cubase PR", "PRO", None)]  # nâng cao, không hạn tới khi ha-cap
    assert store["CBPR-TEST"]["trang_thai"] == "XONG" and store["CBPR-TEST"]["license_id"] == "lic1"
    assert r["pro_den"] == "2027-03-05T08:00:00+07:00"


def test_nhan_that_khong_co_tai_khoan_thi_khong_ghi_gi():
    lps, store = FakeLps(khach=False), {}
    with pytest.raises(SystemExit, match="tu dang ky"):
        nhan({"active": {"dl": {"t1": key()}}}, "CBPR-TEST", "a@b.c", NOW, lps, _ghi(store))
    assert store == {} and lps.goi == []


def test_nhan_chua_ho_tro_san_pham_khac():
    with pytest.raises(SystemExit, match="chi lam Cubase PR"):
        nhan({"active_s1": {"dl": {"t1": key(software_type="Studio One Pro")}}}, "CBPR-TEST", "a@b.c", NOW)


def test_ha_cap_cap_co_ban_truoc_roi_thu_hoi_pro():
    # Không có nen_den: Firebase xoá trường null (đo thật ở T3, 01/11)
    rec = {"trang_thai": "XONG", "goi": "PRO", "pro_den": "2026-10-31T08:00:00+07:00",
           "user_id": "u1", "san_pham": "Cubase PR", "license_id": "licPro"}
    db = {"lps_migration": {"K1": rec,
                        "K2": {**rec, "pro_den": "2027-01-01T00:00:00+07:00"},  # chưa tới hạn
                        "K3": {**rec, "pro_den": None}}}  # Pro vĩnh viễn
    lps, store = FakeLps(), {}
    assert [k for k, _ in ha_cap(db, NOW, lps, _ghi(store))] == ["K1"]
    assert lps.goi == [("cap", "u1", "Cubase PR", "BASIC", None), ("thu_hoi", "licPro")]
    assert store["K1"]["trang_thai"] == "DA_HA_CAP" and store["K1"]["license_id"] == "lic1"
    # chạy lại hôm sau: không làm lại
    db["lps_migration"]["K1"].update(store["K1"])
    assert ha_cap(db, NOW, FakeLps(), _ghi({})) == []


def test_lps_cap_lay_license_tu_chi_tiet_don():
    class R:
        def __init__(self, data, ok=True):
            self.ok, self._d, self.status_code, self.text = ok, data, 200, ""

        def json(self):
            return {"data": self._d}

    class S:
        def __init__(self):
            self.goi = []

        def post(self, url, json=None, timeout=None):
            self.goi.append(("post", url, json))
            return R({"id": "o1", "licenseId": None})

        def get(self, url, params=None, timeout=None):
            return R({"licenseId": "L9"})

        def patch(self, url, json=None, timeout=None):
            self.goi.append(("patch", url, json))
            return R({})

    s = S()
    assert Lps(s).cap("u1", "Cubase PR", "BASIC", None, "n") == "L9"
    assert s.goi[0][2]["tierId"] == "4353cf3f-a06b-43b0-b456-e96efec58d6d" and s.goi[0][2]["amountVnd"] == 0
    assert s.goi[1] == ("patch", "https://admin.teamlps.io.vn/api/licenses/L9", {"expiresAt": None})


def test_email_chua_xac_minh_tren_lps_thi_khong_cap():
    class ChuaXacMinh(FakeLps):
        def tim_khach(self, email):
            return {"id": "u1", "email": email, "emailVerifiedAt": None}
    lps, store = ChuaXacMinh(), {}
    with pytest.raises(SystemExit, match="chua xac minh"):
        nhan({"active": {"dl": {"t1": key()}}}, "CBPR-TEST", "a@b.c", NOW, lps, _ghi(store))
    assert store == {} and lps.goi == []


def test_dong_bo_chi_cap_key_da_gui_email_va_chua_cap():
    db = {"active": {"dl": {"t1": key(key="CBPR-A"), "t2": key(key="CBPR-B"), "t3": key(key="CBPR-C")}},
          "lps_migration": {"CBPR-A": {"email": "a@b.c"},
                            "CBPR-B": {"email": "b@b.c", "trang_thai": "XONG", "license_id": "cu"}}}
    lps, store = FakeLps(), {}
    kq = dong_bo(db, NOW, lps, _ghi(store))
    assert [(r["key"], r["ket_qua"]) for r in kq] == [("CBPR-A", "XONG")]  # B đã cấp, C chưa gửi email
    assert lps.goi == [("cap", "u1", "Cubase PR", "BASIC", None)]
    assert store["CBPR-A"]["email"] == "a@b.c" and store["CBPR-A"]["trang_thai"] == "XONG"


def test_bang_may_chi_active_ma_may_da_bam():
    db = {"active": {"dl": {"t1": key(key=" cbpr-a ", machine_id=" m1 ", hardware_id="hw-1"),
                            "t2": key(key="CBPR-B", machine_id="M2")},
                     "dl2": {"t3": key(key="CBPR-A", machine_id="M9")}},
          "active_s1": {"dl": {"t4": key(key="S1-A", machine_id="M2")}}}
    bang = bang_may(db)
    # bản đầu thắng; S1 chưa mở; h chỉ có khi key có hardware_id
    assert bang == {"CBPR-A": {"m": bam_may("M1"), "h": bam_may("HW1")}, "CBPR-B": {"m": bam_may("M2")}}
    assert bam_may(" m-1 ") == bam_may("M1") != "M1" and len(bam_may("M1")) == 64  # chuẩn hoá như normalize_id
    assert bam_may("") == bam_may(None) == ""


def test_xuat_may_that_khong_ghi_de_khi_doc_thieu_key(monkeypatch):
    import chuyen_doi as c
    ghi = []

    class Ref:
        def get(self, shallow=False):
            return {f"K{i}": True for i in range(100)}

        def set(self, v):
            ghi.append(v)
    monkeypatch.setattr(c, "_ref", lambda p: Ref())
    monkeypatch.setattr(c, "_doc_live", lambda *a: {"active": {"a": {str(i): {"key": f"K{i}", "machine_id": "M"} for i in range(50)}}})
    with pytest.raises(SystemExit, match="khong ghi de"):
        c._xuat_may(True)
    assert not ghi
    monkeypatch.setattr(c, "_doc_live", lambda *a: {"active": {"a": {str(i): {"key": f"K{i}", "machine_id": "M"} for i in range(95)}}})
    c._xuat_may(True)
    assert len(ghi[0]) == 95                     # bớt ít (admin xoá key) vẫn ghi
