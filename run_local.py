# -*- coding: utf-8 -*-
"""Chạy server update_remote Ở LOCAL để test — KHÔNG chạm Firebase production.

Vì sao KHÔNG chạy thẳng app.py: app.py khởi tạo Firebase trỏ vào RTDB production
(pls-key). Gọi publish/manifest khi đó sẽ GHI node test vào database thật.

Nên harness này:
  - dựng database TRONG BỘ NHỚ (FakeDB) — mọi lệnh ghi nằm trong tiến trình này,
    tắt là mất, không ra ngoài;
  - dùng XOR y hệt app.py (client giải mã được, đúng định dạng dây);
  - auth dev: Authorization: Bearer devtoken -> current_user='admin';
  - nạp sẵn dữ liệu giống production (users/active/updates_pc/latest có mandatory)
    để nhìn tận mắt: sau khi publish, các nhánh CŨ có còn nguyên không.

Chạy:  python run_local.py           (lắng nghe 127.0.0.1:5055)
       SEED_BACKUP=backups/<ban-sao-luu>.json python run_local.py   (nạp dữ liệu thật vào bộ nhớ)
Có cả /chuyen_doi/dang_ky và /chuyen_doi/trang_thai (chuyen_doi_bp.py); trang thử: /chuyen-doi
(app -> LPS giả -> server trung gian -> chuyen_doi.dong_bo -> LPS giả, ghi lại từng request).
"""
from __future__ import annotations

import base64
import copy
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from flask import Flask, make_response, jsonify, request, send_file
from functools import wraps
from unidecode import unidecode

from update_remote import create_update_remote_blueprint

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "dich_vu_chuyen_doi"))
from chuyen_doi_bp import create_chuyen_doi_blueprint  # noqa: E402

PORT = 5055
VN_TZ = timezone(timedelta(hours=7))
XOR_KEY = "plskey@lamphatstudio"


# ---- XOR y hệt app.py ------------------------------------------------------

def xor_encrypt(data, key=XOR_KEY):
    db_ = data.encode("utf-8")
    kb = key.encode("utf-8")
    enc = bytes([b ^ kb[i % len(kb)] for i, b in enumerate(db_)])
    return base64.b64encode(enc).decode("utf-8")


def xor_response(data):
    def _bo_dau(d):
        if isinstance(d, dict):
            for k, v in d.items():
                d[k] = unidecode(v) if (k == "message" and isinstance(v, str)) else _bo_dau(v)
            return d
        if isinstance(d, list):
            return [_bo_dau(x) for x in d]
        return d
    data = _bo_dau(copy.deepcopy(data))
    encoded = xor_encrypt(json.dumps(data, ensure_ascii=False))
    resp = make_response(encoded)
    resp.headers["Content-Type"] = "text/plain"
    return resp


# ---- Firebase giả trong bộ nhớ --------------------------------------------

class FakeRef:
    def __init__(self, store, path):
        self._s = store
        self._p = path

    def child(self, key):
        return FakeRef(self._s, self._p + [str(key)])

    def get(self):
        cur = self._s
        for seg in self._p:
            if not isinstance(cur, dict) or seg not in cur:
                return None
            cur = cur[seg]
        return copy.deepcopy(cur)

    def set(self, value):
        if not self._p:
            self._s.clear(); self._s.update(copy.deepcopy(value)); return
        cur = self._s
        for seg in self._p[:-1]:
            if seg not in cur or not isinstance(cur[seg], dict):
                cur[seg] = {}
            cur = cur[seg]
        cur[self._p[-1]] = copy.deepcopy(value)

    def update(self, d):
        cur = self._s
        for seg in self._p:
            if seg not in cur or not isinstance(cur[seg], dict):
                cur[seg] = {}
            cur = cur[seg]
        cur.update(copy.deepcopy(d))


class FakeDB:
    def __init__(self, store):
        self.store = store

    def reference(self, path):
        segs = [s for s in path.strip("/").split("/") if s]
        return FakeRef(self.store, segs)


# ---- LPS GIẢ trong bộ nhớ ---------------------------------------------------

class _Tl:
    """Phản hồi giống requests.Response, đủ cho chuyen_doi.Lps._j."""
    def __init__(self, method, url, data, ma=200):
        self.ok, self.status_code, self._d = ma < 400, ma, data
        self.text = json.dumps(data, ensure_ascii=False)
        self.request = type("Rq", (), {"method": method, "url": url})

    def json(self):
        return {"data": self._d}


class LpsGia:
    """Nhận ĐÚNG các request app (đăng ký) và chuyen_doi.Lps (cấp license) sẽ gửi LPS; GHI LẠI từng cái.
    Đóng vai requests.Session cho class Lps thật. Mã xác nhận email luôn là OTP."""
    OTP = "123456"

    def __init__(self):
        self.khach, self.cho, self.license, self.nhat_ky = {}, {}, {}, []

    def ghi(self, ai, method, url, body):
        an = {k: ("******** (an)" if k == "password" else v) for k, v in (body or {}).items()}
        self.nhat_ky.append({"luc": datetime.now(VN_TZ).strftime("%H:%M:%S"), "ai_gui": ai,
                             "method": method, "url": url, "body": an})

    # -- app gọi: POST /api/auth/sign-up rồi /sign-up/verify (đúng hợp đồng Swagger LPS) --
    def sign_up(self, b):
        self.ghi("app -> LPS", "POST", "/api/auth/sign-up", b)
        email = str(b.get("email") or "").strip().lower()
        if len(str(b.get("name") or "").strip()) < 2 or len(str(b.get("password") or "")) < 8 or "@" not in email:
            return 400, {"error": "VALIDATION_ERROR"}
        if (self.khach.get(email) or {}).get("emailVerifiedAt"):
            return 409, {"error": "EMAIL_EXISTS"}
        cid = f"ch-{len(self.cho) + 1}"
        self.cho[cid] = {"name": b["name"].strip(), "email": email}
        return 200, {"data": {"challengeId": cid}}

    def verify(self, b):
        self.ghi("app -> LPS", "POST", "/api/auth/sign-up/verify", b)
        ch = self.cho.get(b.get("challengeId"))
        if not ch or b.get("otp") != self.OTP:
            return 400, {"error": "OTP_INVALID"}
        self.khach[ch["email"]] = {"id": f"user-{len(self.khach) + 1}", "name": ch["name"], "email": ch["email"],
                                   "emailVerifiedAt": datetime.now(VN_TZ).isoformat()}
        return 200, {"ok": True}

    # -- chuyen_doi.Lps gọi (requests.Session) --
    def post(self, url, json=None, timeout=None):
        self.ghi("script dong-bo -> LPS", "POST", url, json)
        if url.endswith("/api/admin/auth/login"):
            return _Tl("POST", url, {})
        if url.endswith("/api/admin/marketplace/orders/manual"):
            lic = f"lic-{len(self.license) + 1}"
            # LPS thật: license mang hạn mặc định của gói (30 ngày) cho tới khi PATCH expiresAt
            self.license[lic] = {"id": lic, "userId": json["userId"], "tierId": json["tierId"],
                                 "expiresAt": (datetime.now(VN_TZ) + timedelta(days=30)).isoformat()}
            return _Tl("POST", url, {"id": f"don-{lic}", "licenseId": lic})
        return _Tl("POST", url, {"error": "khong ho tro"}, 404)

    def get(self, url, params=None, timeout=None):
        self.ghi("script dong-bo -> LPS", "GET", url, params)
        if url.endswith("/api/admin/customers"):
            s = str((params or {}).get("search") or "").lower()
            return _Tl("GET", url, [c for e, c in self.khach.items() if s in e])
        return _Tl("GET", url, {"error": "khong ho tro"}, 404)

    def patch(self, url, json=None, timeout=None):
        self.ghi("script dong-bo -> LPS", "PATCH", url, json)
        lic = self.license.get(url.rsplit("/", 1)[-1])
        if not lic:
            return _Tl("PATCH", url, {"error": "khong co license"}, 404)
        lic.update(json or {})
        return _Tl("PATCH", url, lic)


# ---- Auth dev --------------------------------------------------------------

def token_required(f):
    @wraps(f)
    def wrap(*a, **k):
        tok = request.headers.get("Authorization", "")
        if tok != "Bearer devtoken":
            return xor_response({"message": "Token is invalid"}), 401
        return f("admin", *a, **k)
    return wrap


def is_admin(username):
    return username == "admin"


# ---- Dữ liệu nạp sẵn giống production --------------------------------------

def seed():
    return {
        "users": {"u1": {"username": "admin", "role": "admin", "points": 999,
                          "password": "5f4dcc3b5aa765d61d8327deb882cf99"}},
        "active": {"u1": {"k1": {"key": "CBPR-DEMO", "machine_id": "M1",
                                 "is_pro": True}}},
        "orders": {"o1": {"momo_order_id": "MOMO123", "status": "paid"}},
        "payments": {"p1": {"momo_request_id": "REQ123", "status": "success"}},
        "updates_pc": {
            "latest": {"version": "1.8.0", "file_name": "Cubase_PR_1_8_0.7z",
                       "mandatory": True,
                       "download_url": "https://drive.google.com/uc?id=OLD"},
        },
    }


def build_app():
    # SEED_BACKUP=<backups/...json>: nạp bản sao lưu thật vào BỘ NHỚ (vẫn không chạm production)
    tep = os.getenv("SEED_BACKUP")
    store = json.load(open(tep, encoding="utf-8")) if tep else seed()
    from chuyen_doi import MAY, bang_may
    store.setdefault(MAY, bang_may(store))  # như `xuat-may --that`; local gộp 2 DB vào một store
    db = FakeDB(store)
    app = Flask(__name__)
    app.register_blueprint(create_update_remote_blueprint(
        db, xor_response, token_required, is_admin, san_pham="pc"))
    app.register_blueprint(create_chuyen_doi_blueprint(db, xor_response))

    # Route CHỈ-LOCAL để soi database trong bộ nhớ (không có trong blueprint,
    # không lên production). Trả JSON thuần để mắt người đọc được.
    @app.route("/debug/_dump")
    def _dump():
        return jsonify(store)

    # UI test — phục vụ ngay từ server này để cùng origin (Artifact trên
    # claude.ai bị CSP chặn fetch tới 127.0.0.1 nên không dùng được).
    @app.route("/")
    def ui():
        return send_file(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      "test_ui.html"))

    # ---- Thử chuyển đổi đầu-cuối: app -> LPS giả + server trung gian -> chuyen_doi.dong_bo -> LPS giả ----
    lps = LpsGia()

    @app.route("/chuyen-doi")
    def ui_chuyen_doi():
        return send_file(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      "test_chuyen_doi.html"))

    @app.before_request
    def _ghi_app_goi_server_trung_gian():
        if request.path.startswith("/chuyen_doi/"):
            lps.ghi("app -> server trung gian", "POST", request.path, request.get_json(silent=True))

    @app.route("/lps-gia/api/auth/sign-up", methods=["POST"])
    def _sign_up():
        ma, data = lps.sign_up(request.get_json(silent=True) or {})
        return jsonify(data), ma

    @app.route("/lps-gia/api/auth/sign-up/verify", methods=["POST"])
    def _sign_up_verify():
        ma, data = lps.verify(request.get_json(silent=True) or {})
        return jsonify(data), ma

    @app.route("/debug/_dong_bo", methods=["POST"])
    def _dong_bo():
        # ĐÚNG code thật: chuyen_doi.dong_bo + class Lps thật; chỉ thay mạng bằng LpsGia.
        from chuyen_doi import LPS_SP, MIG, Lps, cac_key, dong_bo
        from doi_soat import mong_doi
        now = datetime.now(VN_TZ)
        that = Lps(lps)
        that.dang_nhap("admin-thu@local", "khong-dung")
        kq = dong_bo(copy.deepcopy(store), now, that,
                     lambda key, d: db.reference(f"{MIG}/{key}").update(d))
        ten_goi = {v: g for g, v in LPS_SP["Cubase PR"].items() if g != "listing"}
        goc = {k["key"]: k for _, _, _, k in cac_key(store)}
        bang = []
        for r in kq:
            k, hs = goc.get(r["key"], {}), (store.get(MIG) or {}).get(r["key"], {})
            lic = lps.license.get(r.get("license_id")) or {}
            co_tren_lps = {"cap": bool(lic), "goi": ten_goi.get(lic.get("tierId")),
                           "het_han": lic.get("expiresAt"), "pro_den": hs.get("pro_den")}
            md = mong_doi(k, now) if k else {}
            bang.append({**r, "goc": {f: k.get(f) for f in ("expires_at", "is_pro", "pro_expires_at", "pro_duration")},
                         "mong_doi": md, "tren_lps": co_tren_lps,
                         "khop": all(md.get(c) == co_tren_lps.get(c) for c in ("cap", "goi", "het_han", "pro_den"))})
        return jsonify({"bang": bang, "nhat_ky": lps.nhat_ky})

    @app.route("/debug/_doi_soat")
    def _doi_soat():
        from collections import Counter
        from doi_soat import doi_chieu
        dong = list(doi_chieu(store, datetime.now(VN_TZ)))
        return jsonify({"tong": len(dong), "khop": dict(Counter(str(d["khop"]) for d in dong)),
                        "se_cap": dict(Counter(f'{d["se_gui_cap"]}/{d["se_gui_goi"]}' for d in dong)),
                        "khong_khop_hoac_khong_cap": [d for d in dong if d["khop"] is not True or not d["se_gui_cap"]]})

    @app.route("/debug/_lps_gia")
    def _lps_gia():
        return jsonify({"nhat_ky": lps.nhat_ky, "khach": lps.khach, "license": lps.license})

    return app


if __name__ == "__main__":
    print(f"== update_remote LOCAL == http://127.0.0.1:{PORT}  (DB trong bo nho, KHONG cham production)")
    build_app().run(host="127.0.0.1", port=PORT, debug=False, use_reloader=False)
