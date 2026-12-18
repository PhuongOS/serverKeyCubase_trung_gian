# -*- coding: utf-8 -*-
"""Đăng ký chuyển sang LPS Center (xem KE-HOACH-CHUYEN-DOI-LPS.md, mục 4c).

App cũ (2.0.28) tạo tài khoản LPS cho khách rồi gửi về đây: key khách GÕ LẠI + mã máy + email.
Chỉ nhận khi key có thật và mã máy khớp máy đã kích hoạt key đó — tức là đúng chủ key.

`db` là DATABASE CHUYỂN ĐỔI RIÊNG, KHÔNG phải pls-key — dịch vụ không cầm khoá pls-key nào:
    may/<KEY>           = {m: bam_may(machine_id), h: bam_may(hardware_id)}   chuyen_doi.py xuat-may chép từ
                          pls-key/active (chỉ đọc bên đó); `h` chỉ có khi key đã có hardware_id
    lps_migration/<KEY> = {email, email_luc}    dịch vụ ghi; chuyen_doi.py ghi tiếp khi cấp license

Nhận máy giống `verify_device_identity` của server cũ: khớp hardware_id HOẶC machine_id. Server cũ ưu tiên
hardware_id và không cập nhật machine_id khi khớp bằng hardware_id, nên machine_id trong DB có thể đã cũ.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from datetime import datetime, timedelta, timezone

from flask import Blueprint, request

VN = timezone(timedelta(hours=7))
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
KEY = re.compile(r"^[A-Z0-9-]{1,64}$")  # key đi thẳng vào đường dẫn Firebase: chặn '/', '.', '#'…
MAY = "may"


def bam_may(ma) -> str:
    """Băm mã máy: lộ DB chuyển đổi cũng không lộ cặp key + mã máy (đủ để dùng license trên server cũ).
    Chuẩn hoá y `normalize_id` của server cũ trước khi băm."""
    m = str(ma or "").strip().upper().replace(" ", "").replace("-", "")
    return hashlib.sha256(m.encode("utf-8")).hexdigest() if m else ""


def _khop(bam, ma) -> bool:
    return bool(bam) and hmac.compare_digest(str(bam), bam_may(ma))


def create_chuyen_doi_blueprint(db, xor_response):
    bp = Blueprint("chuyen_doi", __name__)

    def _xac_minh(data):
        """-> (KEY, None) hoặc (None, (phan_hoi, ma_loi))."""
        key = str(data.get("key") or "").strip().upper()
        machine_id, hardware_id = data.get("machine_id"), data.get("hardware_id")
        if not key or not (bam_may(machine_id) or bam_may(hardware_id)):
            return None, (xor_response({"ok": False, "message": "Thieu key hoac machine_id"}), 400)
        may = db.reference(MAY).child(key).get() if KEY.match(key) else None
        if may is None:
            return None, (xor_response({"ok": False, "message": "Key khong dung"}), 404)
        may = may if isinstance(may, dict) else {}
        if not (_khop(may.get("h"), hardware_id) or _khop(may.get("m"), machine_id)):
            return None, (xor_response({"ok": False, "message": "Key khong thuoc may nay"}), 403)
        return key, None

    def _ho_so(key):
        return db.reference("lps_migration").child(key).get() or {}

    @bp.route("/chuyen_doi/dang_ky", methods=["POST"])
    def dang_ky():
        data = request.get_json(silent=True) or {}
        key, loi = _xac_minh(data)
        if loi:
            return loi
        email = str(data.get("email") or "").strip().lower()
        if len(email) > 254 or not EMAIL.match(email):
            return xor_response({"ok": False, "message": "Email khong hop le"}), 400
        hs = _ho_so(key)
        if hs.get("trang_thai"):
            # Đã (đang) cấp license LPS theo email cũ — đổi email lúc này sẽ lệch với LPS.
            return xor_response({"ok": False, "message": "Key da chuyen sang LPS, lien he ho tro de doi email",
                                 "email": hs.get("email")}), 409
        try:
            db.reference(f"lps_migration/{key}").update({
                "email": email,
                "email_luc": datetime.now(VN).strftime("%Y-%m-%d %H:%M:%S"),
            })
        except Exception as e:
            return xor_response({"ok": False, "message": f"Loi ghi: {e}"}), 500
        return xor_response({"ok": True, "email": email})

    @bp.route("/chuyen_doi/trang_thai", methods=["POST"])
    def trang_thai():
        key, loi = _xac_minh(request.get_json(silent=True) or {})
        if loi:
            return loi
        hs = _ho_so(key)
        return xor_response({"ok": True, "da_dang_ky": bool(hs.get("email")), "email": hs.get("email"),
                             "da_chuyen": hs.get("trang_thai") not in (None, "DANG_CAP")})

    return bp
