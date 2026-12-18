# -*- coding: utf-8 -*-
"""Dịch vụ chuyển đổi khách THP Pro -> LPS (C1, mục 4c của KE-HOACH-CHUYEN-DOI-LPS.md).

Làm ĐÚNG MỘT VIỆC: app 2.0.28 gửi {key, machine_id, email}; kiểm đúng chủ key (key có thật, mã máy khớp)
rồi ghi email vào `lps_migration/<KEY>`. Cấp license LPS KHÔNG làm ở đây (chuyen_doi.py dong-bo).
KHÔNG ghép vào api.thpteam.sbs: server cũ để nguyên.

KHÔNG cầm khoá pls-key: chỉ nối DATABASE CHUYỂN ĐỔI RIÊNG (dự án N8nAgent). Mã máy để đối chiếu nằm ở
`may/` của DB đó, do `chuyen_doi.py xuat-may --that` chép (đã băm) từ pls-key. Lộ máy CapRover cũng không đụng được pls-key.

Biến môi trường:
    FIREBASE_KEY_JSON   nội dung tệp key-chuyen-doi.json. BẮT BUỘC — thiếu, hoặc là khoá pls-key, thì không khởi động.
    FIREBASE_DB_URL     mặc định là DB chuyển đổi riêng.

Production (CapRover, xem Dockerfile):  gunicorn "app:create_app()"
Chạy thử local với dữ liệu sao lưu: run_local.py ở thư mục cha (cùng blueprint, DB giả trong bộ nhớ).
"""
from __future__ import annotations

import json
import os
import time
from collections import defaultdict, deque

from flask import Flask, jsonify, request

from chuyen_doi_bp import create_chuyen_doi_blueprint

DB_URL_MAC_DINH = "https://n8nagent-470308-default-rtdb.asia-southeast1.firebasedatabase.app/"
GIOI_HAN, CUA_SO = 30, 60   # mỗi IP tối đa 30 yêu cầu / 60 giây


def _firebase(env):
    raw = env.get("FIREBASE_KEY_JSON")
    if not raw:
        raise RuntimeError("Thieu FIREBASE_KEY_JSON - dich vu khong khoi dong")
    khoa = json.loads(raw)
    if khoa.get("project_id") == "pls-key":
        raise RuntimeError("FIREBASE_KEY_JSON la khoa pls-key - dich vu chi duoc cam khoa DB chuyen doi rieng")
    import firebase_admin
    from firebase_admin import credentials, db
    if not firebase_admin._apps:
        firebase_admin.initialize_app(credentials.Certificate(khoa),
                                      {"databaseURL": env.get("FIREBASE_DB_URL") or DB_URL_MAC_DINH})
    return db


def create_app(env=None, db=None):
    env = os.environ if env is None else env
    db = db or _firebase(env)
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 4096  # yêu cầu chỉ có key + mã máy + email
    luot = defaultdict(deque)

    @app.before_request
    def _gioi_han_tan_suat():
        if request.path == "/healthz":
            return None
        # shortcut: tin X-Real-IP do nginx của CapRover đặt; đổi proxy khác thì xem lại.
        ip = request.headers.get("X-Real-IP") or request.remote_addr
        q, bay_gio = luot[ip], time.monotonic()
        while q and bay_gio - q[0] > CUA_SO:
            q.popleft()
        if len(q) >= GIOI_HAN:
            return jsonify({"ok": False, "message": "Qua nhieu yeu cau, thu lai sau"}), 429
        q.append(bay_gio)
        return None

    @app.route("/healthz")
    def healthz():
        return jsonify({"ok": True})

    # Phản hồi JSON thường qua HTTPS: app 2.0.28 là mã mới, không cần lớp XOR của server cũ.
    app.register_blueprint(create_chuyen_doi_blueprint(db, jsonify))
    return app
