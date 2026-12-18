# -*- coding: utf-8 -*-
"""Test cho update_remote.py — LỚP cập nhật từ xa cộng thêm.

Trọng tâm hai nhóm:
  1. Hàm thuần: tách phiên bản, chuẩn hoá URL, chia nhóm phát dần, quyết định manifest.
  2. Tính CỘNG THÊM: sau mọi thao tác ghi, các nhánh CŨ (users/active/updates_pc/latest)
     phải còn NGUYÊN từng byte — đây là ràng buộc "không mất database".
"""
import os
import sys
import json
import copy

import pytest
from flask import Flask, make_response

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import update_remote as ur


# ---------------------------------------------------------------------------
# Firebase giả — dict lồng nhau + nhật ký mọi lần ghi
# ---------------------------------------------------------------------------

class FakeRef:
    def __init__(self, store, path, log):
        self._store = store
        self._path = path          # list các đoạn đường
        self._log = log            # list (op, "a/b/c")

    def child(self, key):
        return FakeRef(self._store, self._path + [str(key)], self._log)

    def _node(self, create=False):
        cur = self._store
        for seg in self._path[:-1] if self._path else []:
            if seg not in cur or not isinstance(cur[seg], dict):
                if not create:
                    return None, None
                cur[seg] = {}
            cur = cur[seg]
        return cur, (self._path[-1] if self._path else None)

    def get(self):
        cur = self._store
        for seg in self._path:
            if not isinstance(cur, dict) or seg not in cur:
                return None
            cur = cur[seg]
        return copy.deepcopy(cur)

    def set(self, value):
        self._log.append(("set", "/".join(self._path)))
        if not self._path:
            self._store.clear()
            self._store.update(copy.deepcopy(value))
            return
        parent, last = self._node(create=True)
        parent[last] = copy.deepcopy(value)

    def update(self, d):
        self._log.append(("update", "/".join(self._path)))
        cur = self._store
        for seg in self._path:
            if seg not in cur or not isinstance(cur[seg], dict):
                cur[seg] = {}
            cur = cur[seg]
        cur.update(copy.deepcopy(d))


class FakeDB:
    def __init__(self, store):
        self.store = store
        self.log = []

    def reference(self, path):
        segs = [s for s in path.strip("/").split("/") if s]
        return FakeRef(self.store, segs, self.log)


def _store_ban_dau():
    """Trạng thái DB giống production (rút gọn): có users/active/updates_pc/latest."""
    return {
        "users": {"u1": {"username": "admin", "role": "admin", "points": 999}},
        "active": {"u1": {"k1": {"key": "CBPR-XXXX", "machine_id": "M1"}}},
        "updates_pc": {
            "latest": {          # nhánh CŨ — client cũ vẫn đọc; PHẢI còn nguyên
                "version": "1.8.0",
                "file_name": "Cubase_PR_1_8_0.7z",
                "mandatory": True,
                "download_url": "https://drive.google.com/uc?id=OLD",
            },
        },
    }


# ---------------------------------------------------------------------------
# Fixtures: app Flask có blueprint, dùng xor giả (JSON thuần để đọc được)
# ---------------------------------------------------------------------------

def _xor_gia(data):
    # Giả lập xor_response nhưng trả JSON thuần để test đọc được.
    resp = make_response(json.dumps(data, ensure_ascii=False))
    resp.headers["Content-Type"] = "application/json"
    return resp


def _token_gia(f):
    from functools import wraps

    @wraps(f)
    def wrap(*a, **k):
        return f("admin", *a, **k)
    return wrap


@pytest.fixture
def moi_truong():
    store = _store_ban_dau()
    db = FakeDB(store)
    app = Flask(__name__)
    bp = ur.create_update_remote_blueprint(
        db, _xor_gia, _token_gia, lambda u: True, san_pham="pc")
    app.register_blueprint(bp)
    return app.test_client(), db, store


def _json(resp):
    return json.loads(resp.data)


# ---------------------------------------------------------------------------
# 1. HÀM THUẦN
# ---------------------------------------------------------------------------

def test_tach_phien_ban():
    assert ur._tach_phien_ban("1.8.2") == (1, 8, 2)
    assert ur._tach_phien_ban("1.8.2-beta") == (1, 8, 2)
    assert ur._tach_phien_ban("bad") is None
    assert ur._moi_hon("1.8.3", "1.8.2") is True
    assert ur._moi_hon("1.8.2", "1.8.2") is False
    assert ur._moi_hon("1.8.1", "1.8.2") is False


def test_chuan_hoa_url_drive():
    url, canh_bao = ur.chuan_hoa_download_url(
        "https://drive.google.com/uc?export=download&id=ABC123")
    assert url == ("https://drive.usercontent.google.com/download"
                   "?id=ABC123&export=download&confirm=t")
    assert canh_bao is None


def test_chuan_hoa_url_github_giu_nguyen():
    u = "https://github.com/x/y/releases/download/v1/app.7z"
    url, canh_bao = ur.chuan_hoa_download_url(u)
    assert url == u and canh_bao is None


def test_chuan_hoa_url_host_la_canh_bao():
    url, canh_bao = ur.chuan_hoa_download_url("https://evil.example/app.7z")
    assert canh_bao is not None


def test_nhom_phat_dan_on_dinh():
    # Cùng (máy, bản) -> luôn cùng số.
    a = ur._nhom_phat_dan("M1", "1.9.0")
    b = ur._nhom_phat_dan("M1", "1.9.0")
    assert a == b and 0 <= a < 100


def test_quyet_dinh_min_supported_ep_buoc():
    man = {"version": "2.0.0", "sha256": "a" * 64,
           "min_supported_version": "1.9.0",
           "download_url": "https://drive.google.com/uc?id=X"}
    ket = ur.quyet_dinh_manifest("1.8.2", man, machine_id="M1")
    assert ket["update_available"] and ket["force"] and ket["mandatory"]
    assert ket["sha256"] == "a" * 64
    assert ket["download_url"].startswith("https://drive.usercontent.google.com")


def test_quyet_dinh_chan_ha_cap_tru_khi_cho_phep():
    man = {"version": "1.7.0", "sha256": "b" * 64,
           "download_url": "https://drive.google.com/uc?id=X"}
    assert ur.quyet_dinh_manifest("1.8.2", man)["update_available"] is False
    man["allow_downgrade"] = True
    assert ur.quyet_dinh_manifest("1.8.2", man)["update_available"] is True


def test_quyet_dinh_phat_dan_loai_may_ngoai_nhom():
    man = {"version": "1.9.0", "sha256": "c" * 64,
           "download_url": "https://drive.usercontent.google.com/download?id=X"}
    # percent=0 -> không máy nào tới lượt.
    ket = ur.quyet_dinh_manifest("1.8.2", man, machine_id="M1", rollout_percent=0)
    assert ket["update_available"] is False


# ---------------------------------------------------------------------------
# 2. TÍNH CỘNG THÊM — nhánh cũ phải còn nguyên
# ---------------------------------------------------------------------------

def _publish(client, **kw):
    body = {"version": "1.9.0", "channel": "stable",
            "download_url": "https://drive.google.com/uc?id=NEW",
            "file_id": "Cubase_PR_1_9_0.7z", "file_size": 111,
            "sha256": "d" * 64, "changelog": "moi"}
    body.update(kw)
    return client.post("/admin/update/pc/publish", json=body)


def test_publish_khong_dung_latest_hay_users(moi_truong):
    client, db, store = moi_truong
    latest_truoc = copy.deepcopy(store["updates_pc"]["latest"])
    users_truoc = copy.deepcopy(store["users"])
    active_truoc = copy.deepcopy(store["active"])

    resp = _publish(client)
    assert resp.status_code == 200

    # Nhánh CŨ còn NGUYÊN từng byte.
    assert store["updates_pc"]["latest"] == latest_truoc
    assert store["users"] == users_truoc
    assert store["active"] == active_truoc

    # Nhánh MỚI có manifest.
    man = store["updates_pc"]["channels"]["stable"]
    assert man["version"] == "1.9.0" and man["sha256"] == "d" * 64
    assert man["download_url"].startswith("https://drive.usercontent.google.com")

    # KHÔNG một lệnh ghi nào chạm vào latest/users/active/history.
    for op, path in db.log:
        assert not path.startswith("users")
        assert not path.startswith("active")
        assert path != "updates_pc/latest"
        assert not path.startswith("updates_pc/latest/")
        assert not path.startswith("updates_pc/history")


def test_publish_thieu_sha256_bi_tu_choi(moi_truong):
    client, db, store = moi_truong
    resp = client.post("/admin/update/pc/publish", json={
        "version": "1.9.0", "download_url": "https://drive.google.com/uc?id=N"})
    assert resp.status_code == 400
    assert "channels" not in store["updates_pc"]   # không ghi gì cả


def test_publish_sha256_sai_dinh_dang(moi_truong):
    client, _, _ = moi_truong
    resp = _publish(client, sha256="khong-phai-hex")
    assert resp.status_code == 400


def test_manifest_tra_sha256_va_url_chuan(moi_truong):
    client, _, _ = moi_truong
    _publish(client)
    resp = client.get("/update/pc/manifest?current_version=1.8.2&machine_id=M9")
    d = _json(resp)
    assert d["update_available"] and d["sha256"] == "d" * 64
    assert d["download_url"].startswith("https://drive.usercontent.google.com")


def test_manifest_ghi_device_khong_dung_nhanh_khac(moi_truong):
    client, db, store = moi_truong
    _publish(client)
    client.get("/update/pc/manifest?current_version=1.8.2&machine_id=MABC&key=CBPR-Z")
    assert "MABC" in store["devices"]["pc"]
    assert store["devices"]["pc"]["MABC"]["current_version"] == "1.8.2"
    # users/active vẫn nguyên
    assert store["users"]["u1"]["role"] == "admin"


def test_report_result_ghi_dung_cho(moi_truong):
    client, db, store = moi_truong
    r = client.post("/update/pc/report_result", json={
        "machine_id": "MZ", "version": "1.9.0", "ok": True, "message": "xong"})
    assert r.status_code == 200
    assert store["devices"]["pc"]["MZ"]["last_result"]["ok"] is True


def test_rollout_va_devices_admin(moi_truong):
    client, db, store = moi_truong
    _publish(client)
    assert client.post("/admin/update/pc/rollout",
                       json={"channel": "stable", "percent": 25}).status_code == 200
    assert store["updates_pc"]["rollout"]["stable"]["percent"] == 25
    # devices admin đếm phân bố
    client.get("/update/pc/manifest?current_version=1.8.0&machine_id=MA")
    client.get("/update/pc/manifest?current_version=1.8.2&machine_id=MB")
    d = _json(client.get("/admin/update/pc/devices"))
    assert d["tong"] >= 2 and "1.8.0" in d["phan_bo_phien_ban"]
