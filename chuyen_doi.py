# -*- coding: utf-8 -*-
"""Chuyển khách từ server cũ (Firebase pls-key) sang LPS Center — xem KE-HOACH-CHUYEN-DOI-LPS.md.

Quyền của một key = đúng thứ /verify_license (app.py) đang cấp hôm nay. Không xét
`status`: 'inactive' chỉ là admin reset máy (activated=False), verify không đọc nó.

    python chuyen_doi.py sao-luu                  # đọc TOÀN BỘ pls-key + DB chuyển đổi -> backups/ (chỉ đọc)
    python chuyen_doi.py xuat-may [--that]        # pls-key/active -> may/<key> (mã máy đã băm) ở DB chuyển đổi
    python chuyen_doi.py bao-cao <backup.json>    # bảng key -> quyền sẽ cấp, ghi CSV vào backups/
    python chuyen_doi.py nhan <key> <email>       # chạy khô: in việc sẽ làm cho 1 khách
    python chuyen_doi.py nhan <key> <email> --that   # CẤP THẬT trên LPS + ghi lps_migration/<key>
    python chuyen_doi.py dong-bo [--that]         # cấp cho mọi key app đã gửi email (lps_migration/<key>/email)
    python chuyen_doi.py ha-cap [--that]          # hằng ngày: Pro hết hạn -> cấp Cơ bản, thu hồi Pro

Pro cũ có hạn được cấp "Gói nâng cao" tới hạn bản nền; đến ngày Pro cũ hết, `ha-cap` cấp license
"Gói cơ bản" mới rồi thu hồi license nâng cao (LPS không đổi được gói của license — roadmap T1b).

Hai database: pls-key (key.json) CHỈ ĐỌC; lps_migration/ và may/ nằm ở DB chuyển đổi riêng (key-chuyen-doi.json).
"""
from __future__ import annotations

import csv
import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "dich_vu_chuyen_doi"))  # append: thư mục đó có app.py riêng
from chuyen_doi_bp import MAY, bam_may  # noqa: E402  cùng một hàm băm với dịch vụ

VN = timezone(timedelta(hours=7))
FMT = "%Y-%m-%d %H:%M:%S"
NHANH = ("active", "active_s1", "active_reaper")
VINH_VIEN = "VINH_VIEN"
NAM_VINH_VIEN = 2100  # server cũ ghi "Vĩnh viễn" = +100 năm (2125, 2126…)
THOI_HAN = {"7 ngày": 7, "1 tháng": 30, "3 tháng": 90, "6 tháng": 180, "1 năm": 365, "Vĩnh viễn": 36500}
SAN_PHAM = {"Cubase PR", "Cubase MacOS", "Studio One Pro", "Reaper Pro"}
# Nhánh MỚI (Q13 roadmap app): app ghi email, script ghi trạng thái cấp. Ở DB chuyển đổi riêng, không ở pls-key.
MIG = "lps_migration"
DB_CHUYEN_DOI = "https://n8nagent-470308-default-rtdb.asia-southeast1.firebasedatabase.app/"

LPS = "https://admin.teamlps.io.vn"
# Đo trên Admin 01/11/2026. Mới làm Cubase PR (= lps-livevocal); S1/Reaper/Mac để sau.
LPS_SP = {"Cubase PR": {"listing": "e8a90f5a-8863-4fcf-8a34-a24680159063",
                        "BASIC": "4353cf3f-a06b-43b0-b456-e96efec58d6d",
                        "PRO": "25798913-814b-4ee8-b3c9-5ec31c4917ce"}}


def _ngay(s):
    t = datetime.strptime(s, FMT).replace(tzinfo=VN)
    return VINH_VIEN if t.year >= NAM_VINH_VIEN else t


def quyen(k: dict, now: datetime) -> dict:
    """Một key cũ -> {nen, pro, hanh_dong, ly_do}. nen/pro: VINH_VIEN | datetime | None."""
    r = {"nen": None, "pro": None, "hanh_dong": "CAP", "ly_do": ""}
    if k.get("software_type") not in SAN_PHAM:
        return {**r, "hanh_dong": "DUYET", "ly_do": f"san pham la: {k.get('software_type')}"}
    try:
        # Bản nền: giống verify_license — expires_at trước, không có thì activated_at + duration.
        if k.get("expires_at"):
            r["nen"] = _ngay(k["expires_at"])
        elif k.get("activated_at") and k.get("duration") in THOI_HAN:
            t = datetime.strptime(k["activated_at"], FMT).replace(tzinfo=VN) + timedelta(days=THOI_HAN[k["duration"]])
            r["nen"] = VINH_VIEN if t.year >= NAM_VINH_VIEN else t
        elif not k.get("activated") and k.get("duration") in THOI_HAN:
            # Chưa kích hoạt: thời hạn tính từ lúc kích hoạt; trên LPS tính từ lúc nhận.
            d = THOI_HAN[k["duration"]]
            r["nen"] = VINH_VIEN if d >= 36500 else now + timedelta(days=d)
        else:
            return {**r, "hanh_dong": "DUYET", "ly_do": "khong xac dinh duoc han ban nen"}
    except ValueError:
        return {**r, "hanh_dong": "DUYET", "ly_do": f"ngay sai dinh dang: {k.get('expires_at')}"}
    if r["nen"] != VINH_VIEN and r["nen"] <= now:
        return {**r, "hanh_dong": "BO", "ly_do": "ban nen da het han"}

    # Pro: giống verify_pro_license — chỉ khi is_pro; không có ngày hết hạn = không hết hạn.
    if k.get("is_pro"):
        pe = k.get("pro_expires_at")
        if not pe or pe == "Vĩnh viễn" or k.get("pro_duration") == "Vĩnh viễn":
            r["pro"] = VINH_VIEN
        else:
            try:
                t = _ngay(pe)
            except ValueError:
                return {**r, "hanh_dong": "DUYET", "ly_do": f"pro_expires_at sai: {pe}"}
            r["pro"] = t if t == VINH_VIEN or t > now else None
    return r


def cac_key(db: dict):
    for nhanh in NHANH:
        for nguoi_tao, keys in (db.get(nhanh) or {}).items():
            for key_id, k in (keys or {}).items():
                if isinstance(k, dict) and k.get("key"):
                    yield nhanh, nguoi_tao, key_id, k


def _hien(v):
    return "" if v is None else v if v == VINH_VIEN else v.strftime(FMT)


def sao_luu(dich="backups"):
    du_lieu = _firebase().reference("/").get()
    os.makedirs(dich, exist_ok=True)
    luc = f"{datetime.now(VN):%Y%m%d_%H%M%S}"
    tep = os.path.join(dich, f"pls-key_backup_{luc}.json")
    with open(tep, "w", encoding="utf-8") as f:
        json.dump(du_lieu, f, ensure_ascii=False, indent=1)
    n = sum(1 for _ in cac_key(du_lieu))
    print(f"Da sao luu {n} key -> {tep}")
    tep_cd = os.path.join(dich, f"chuyen-doi_backup_{luc}.json")
    with open(tep_cd, "w", encoding="utf-8") as f:
        json.dump(_ref("/").get(), f, ensure_ascii=False, indent=1)
    print(f"Da sao luu DB chuyen doi -> {tep_cd}")
    return tep


def bang_may(db):
    """{KEY: {m, h}} mã máy đã băm của nhánh active (Cubase — nhánh duy nhất đang mở chuyển đổi)."""
    bang = {}
    for nhanh, _, _, k in cac_key(db):
        if nhanh == "active":
            may = {"m": bam_may(k.get("machine_id")), "h": bam_may(k.get("hardware_id"))}
            bang.setdefault(k["key"].strip().upper(), {t: v for t, v in may.items() if v})
    return bang


def bao_cao(tep_backup, now=None):
    now = now or datetime.now(VN)
    db = json.load(open(tep_backup, encoding="utf-8"))
    # lps_migration ở DB chuyển đổi -> đọc bản sao lưu cùng lượt (sao-luu ghi cặp tệp cùng giờ); bản cũ thì còn trong pls-key.
    tep_cd = tep_backup.replace("pls-key_backup_", "chuyen-doi_backup_")
    if tep_cd != tep_backup and os.path.exists(tep_cd):
        db[MIG] = (json.load(open(tep_cd, encoding="utf-8")) or {}).get(MIG)
    da_nhan = {k: r for k, r in (db.get(MIG) or {}).items() if r.get("trang_thai")}
    tep_csv = os.path.splitext(tep_backup)[0] + "_anh-xa.csv"
    dem = Counter()
    with open(tep_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["nhanh", "nguoi_tao", "key", "san_pham", "customer_name", "hanh_dong",
                    "nen_het_han", "pro_het_han", "ly_do", "da_nhan"])
        for nhanh, nguoi_tao, _, k in cac_key(db):
            q = quyen(k, now)
            goi = "PRO" if q["pro"] else "BASIC"
            dem[(k["software_type"], q["hanh_dong"], goi if q["hanh_dong"] == "CAP" else "-")] += 1
            w.writerow([nhanh, nguoi_tao, k["key"], k["software_type"], k.get("customer_name", ""),
                        q["hanh_dong"], _hien(q["nen"]), _hien(q["pro"]), q["ly_do"],
                        "x" if k["key"] in da_nhan else ""])
    print(f"Tinh tai {now:%Y-%m-%d %H:%M} (gio VN). Chi tiet: {tep_csv}")
    for (sp, hd, goi), n in sorted(dem.items()):
        print(f"  {sp:<15} {hd:<6} {goi:<6} {n}")
    return dem


def _iso(v):
    return None if v in (None, VINH_VIEN) else v.isoformat()


class Lps:
    """Gọi API Admin LPS bằng phiên đăng nhập admin (cookie)."""

    def __init__(self, session=None):
        import requests
        self.s = session or requests.Session()

    def _j(self, r):
        if not r.ok:
            raise RuntimeError(f"{r.request.method} {r.url} -> {r.status_code} {r.text[:300]}")
        return r.json().get("data")

    def dang_nhap(self, email, mat_khau):
        self._j(self.s.post(f"{LPS}/api/admin/auth/login", json={"email": email, "password": mat_khau}, timeout=30))

    def tim_khach(self, email):
        rows = self._j(self.s.get(f"{LPS}/api/admin/customers", params={"search": email}, timeout=30)) or []
        dung = [c for c in rows if (c.get("email") or "").lower() == email.lower()]
        return dung[0] if len(dung) == 1 else None

    def cap(self, user_id, san_pham, goi, het_han, ghi_chu):
        """Đơn thủ công 0đ gắn gói -> license (hạn mặc định của gói), rồi đặt lại expiresAt."""
        sp = LPS_SP[san_pham]
        don = self._j(self.s.post(f"{LPS}/api/admin/marketplace/orders/manual", timeout=30, json={
            "userId": user_id, "listingId": sp["listing"], "tierId": sp[goi], "paymentMethod": "CASH",
            "amountVnd": 0, "markPaid": True, "note": ghi_chu}))
        lic = don.get("licenseId") or self._j(self.s.get(f"{LPS}/api/admin/marketplace/orders/{don['id']}", timeout=30))["licenseId"]
        if not lic:
            raise RuntimeError(f"Don {don.get('id')} khong sinh license")
        self._j(self.s.patch(f"{LPS}/api/licenses/{lic}", json={"expiresAt": het_han}, timeout=30))
        return lic

    def thu_hoi(self, license_id):
        self._j(self.s.post(f"{LPS}/api/licenses/{license_id}/revoke", timeout=30))


def nhan(db, key, email, now=None, lps=None, ghi=None):
    """Cấp quyền cho 1 key. lps/ghi = None -> chạy khô. ghi(key, dict) cập nhật lps_migration/<key>."""
    now = now or datetime.now(VN)
    key = key.strip().upper()
    email = email.strip()
    tim = [k for _, _, _, k in cac_key(db) if k["key"].upper() == key]
    if not tim:
        sys.exit(f"Khong tim thay key {key}")
    cu = (db.get(MIG) or {}).get(key) or {}
    if cu.get("trang_thai"):  # bản ghi chỉ có email (app gửi) thì chưa cấp
        sys.exit(f"Key {key} DA DUOC NHAN (hoac dang cap do): {cu}")
    k = tim[0]
    q = quyen(k, now)
    print(f"Key {key} | {k['software_type']} | ten: {k.get('customer_name', '')} | email nhan: {email}")
    print(f"  -> {q['hanh_dong']} nen={_hien(q['nen'])} pro={_hien(q['pro']) or 'khong'} {q['ly_do']}")
    if q["hanh_dong"] != "CAP":
        sys.exit("Khong cap tu dong — chuyen nguoi duyet.")
    if k["software_type"] not in LPS_SP:
        sys.exit(f"{k['software_type']} chua chuyen sang LPS — hien chi lam Cubase PR.")
    goi = "PRO" if q["pro"] else "BASIC"
    # Pro hết trước bản nền -> ha-cap hạ về Cơ bản đúng ngày Pro cũ hết.
    pro_den = q["pro"] if goi == "PRO" and q["pro"] != VINH_VIEN and (q["nen"] == VINH_VIEN or q["pro"] < q["nen"]) else None
    ban_ghi = {"email": email, "san_pham": k["software_type"], "goi": goi,
               "nen_den": _iso(q["nen"]), "pro_den": _iso(pro_den)}
    print(f"  Cap: goi {goi}, het han {_hien(q['nen']) or 'vinh vien'}"
          + (f", ha ve Co ban luc {_hien(pro_den)}" if pro_den else ""))
    if lps is None:
        print("  [CHAY KHO] Chua ghi gi. Them --that de cap that.")
        return ban_ghi
    khach = lps.tim_khach(email)
    if not khach:
        sys.exit(f"Chua co tai khoan LPS dung email {email} — khach phai tu dang ky truoc.")
    if not khach.get("emailVerifiedAt"):
        sys.exit(f"Email {email} chua xac minh tren LPS — chua cap.")
    # Ghi DANG_CAP trước khi tạo đơn: lỗi giữa chừng thì chạy lại sẽ bị chặn, không cấp trùng.
    ghi(key, {**ban_ghi, "user_id": khach["id"], "trang_thai": "DANG_CAP", "luc": now.isoformat()})
    lic = lps.cap(khach["id"], k["software_type"], goi, ban_ghi["nen_den"], f"Chuyen doi tu server cu: {key}")
    ghi(key, {"license_id": lic, "trang_thai": "XONG"})
    print(f"  XONG: license {lic}")
    return {**ban_ghi, "license_id": lic}


def nhan_loat(db, dong, now=None, lps=None, ghi=None):
    """Nhiều khách một lượt. dong = [{key, email}]. Lỗi một dòng không dừng cả lượt."""
    now = now or datetime.now(VN)
    db[MIG] = dict(db.get(MIG) or {})  # bản sao: đánh dấu key đã xử lý trong lượt này
    kq = []
    for d in dong:
        key, email = (d.get("key") or "").strip().upper(), (d.get("email") or "").strip()
        dong_kq = {"key": key, "email": email, "ket_qua": "", "goi": "", "license_id": "", "ghi_chu": ""}
        try:
            r = nhan(db, key, email, now, lps, ghi)
            dong_kq.update(ket_qua="XONG" if lps else "SE_CAP", goi=r["goi"], license_id=r.get("license_id", ""))
        except SystemExit as e:
            dong_kq.update(ket_qua="LOI", ghi_chu=str(e))
        except Exception as e:  # lỗi mạng/API: ghi lại, làm dòng sau; key có thể kẹt DANG_CAP -> kiểm tay
            dong_kq.update(ket_qua="LOI_API", ghi_chu=str(e)[:300])
        if dong_kq["ket_qua"] != "LOI":
            db[MIG][key] = {"trang_thai": "TRONG_LUOT_NAY"}  # cùng key lặp lại trong lượt -> bị chặn
        kq.append(dong_kq)
    return kq


def dong_bo(db, now=None, lps=None, ghi=None):
    """Cấp cho mọi key app đã gửi email (lps_migration/<key>/email) mà chưa cấp."""
    dong = [{"key": k, "email": r["email"]} for k, r in sorted((db.get(MIG) or {}).items())
            if r.get("email") and not r.get("trang_thai")]
    return nhan_loat(db, dong, now, lps, ghi)


def _dong_bo_cli(lps=None, ghi=None):
    kq = dong_bo(_doc_live("active", MIG), lps=lps, ghi=ghi)
    os.makedirs("backups", exist_ok=True)
    ra = f"backups/dong-bo_{datetime.now(VN):%Y%m%d_%H%M%S}_{'that' if lps else 'chay-kho'}.csv"
    with open(ra, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["key", "email", "ket_qua", "goi", "license_id", "ghi_chu"])
        w.writeheader()
        w.writerows(kq)
    print(f"{Counter(r['ket_qua'] for r in kq)} -> {ra}")
    return kq


def ha_cap(db, now=None, lps=None, ghi=None):
    """Pro cũ hết hạn -> cấp license Cơ bản mới rồi thu hồi license nâng cao (cấp trước, thu sau)."""
    now = now or datetime.now(VN)
    viec = [(key, r) for key, r in (db.get(MIG) or {}).items()
            if r.get("trang_thai") in ("XONG", "DANG_HA_CAP") and r.get("goi") == "PRO" and r.get("pro_den")
            and datetime.fromisoformat(r["pro_den"]) <= now]
    for key, r in viec:
        r = {"nen_den": None, **r}  # Firebase bỏ trường null: vĩnh viễn = không có nen_den
        print(f"{key}: Pro het {r['pro_den']} -> cap Co ban (het han {r['nen_den'] or 'vinh vien'}), thu hoi {r['license_id']}")
        if lps is None:
            continue
        if r["trang_thai"] == "DANG_HA_CAP":
            print("  BO QUA: lan truoc dung giua chung — kiem tay tren Admin.")
            continue
        ghi(key, {"trang_thai": "DANG_HA_CAP"})
        moi = lps.cap(r["user_id"], r["san_pham"], "BASIC", r["nen_den"], f"Chuyen doi: Pro het han, ha ve Co ban: {key}")
        lps.thu_hoi(r["license_id"])
        ghi(key, {"trang_thai": "DA_HA_CAP", "goi": "BASIC", "license_pro_cu": r["license_id"],
                  "license_id": moi, "ha_cap_luc": now.isoformat()})
    print(f"{len(viec)} key den han ha cap" + ("" if lps else " [CHAY KHO]"))
    return viec


def _firebase():
    import firebase_admin
    from firebase_admin import credentials, db
    if not firebase_admin._apps:
        firebase_admin.initialize_app(credentials.Certificate("key.json"), {
            "databaseURL": "https://pls-key-default-rtdb.asia-southeast1.firebasedatabase.app/"})
    return db


def _ref(path):
    """Tham chiếu ở DB CHUYỂN ĐỔI (key-chuyen-doi.json) — nơi duy nhất script này ghi."""
    import firebase_admin
    from firebase_admin import credentials, db
    try:
        app = firebase_admin.get_app("chuyen-doi")
    except ValueError:
        app = firebase_admin.initialize_app(credentials.Certificate("key-chuyen-doi.json"),
                                            {"databaseURL": DB_CHUYEN_DOI}, name="chuyen-doi")
    return db.reference(path, app=app)


def _chay_that():
    """Đăng nhập admin LPS + hàm ghi lps_migration/<key> (DB chuyển đổi).
    Có LPS_EMAIL/LPS_MAT_KHAU (lịch chạy ha-cap hằng ngày) thì dùng, không thì nhân viên tự gõ."""
    import getpass
    lps = Lps()
    email = os.getenv("LPS_EMAIL") or input("Email admin LPS: ").strip()
    lps.dang_nhap(email, os.getenv("LPS_MAT_KHAU") or getpass.getpass("Mat khau: "))
    return lps, lambda key, d: _ref(f"{MIG}/{key}").update(d)


def _doc_live(*nhanh):
    """Nhánh key cũ đọc từ pls-key; lps_migration đọc từ DB chuyển đổi."""
    return {n: (_ref(n) if n == MIG else _firebase().reference(n)).get() for n in nhanh}


def _xuat_may(that):
    bang = bang_may(_doc_live("active"))
    print(f"{len(bang)} key Cubase -> {MAY}/ (ma may da bam) o DB chuyen doi")
    if not that:
        print("[CHAY KHO] Chua ghi gi. Them --that de ghi.")
        return bang
    # Lịch chạy hằng ngày không ai trông: đọc pls-key hỏng/thiếu thì set() sẽ xoá bảng máy của mọi khách.
    co = len(_ref(MAY).get(shallow=True) or {})
    if len(bang) < co * 0.9:
        sys.exit(f"DUNG: chi doc duoc {len(bang)} key, bang may/ dang co {co} - khong ghi de. Kiem tay.")
    _ref(MAY).set(bang)  # thay cả bảng: key admin xoá / máy admin reset được cập nhật theo
    print("Da ghi.")
    return bang


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["sao-luu"]:
        sao_luu()
    elif a[:1] == ["xuat-may"]:
        _xuat_may(a[1:] == ["--that"])
    elif a[:1] == ["bao-cao"] and len(a) == 2:
        bao_cao(a[1])
    elif a[:1] == ["nhan"] and len(a) in (3, 4):
        lps, ghi = _chay_that() if a[3:] == ["--that"] else (None, None)
        nhan(_doc_live("active", MIG), a[1], a[2], lps=lps, ghi=ghi)
    elif a[:1] == ["dong-bo"]:
        lps, ghi = _chay_that() if a[1:] == ["--that"] else (None, None)
        _dong_bo_cli(lps, ghi)
    elif a[:1] == ["ha-cap"]:
        lps, ghi = _chay_that() if a[1:] == ["--that"] else (None, None)
        ha_cap(_doc_live(MIG), lps=lps, ghi=ghi)
    else:
        sys.exit(__doc__)
