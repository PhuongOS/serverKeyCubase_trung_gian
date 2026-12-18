# -*- coding: utf-8 -*-
"""Cập nhật từ xa cho THP Pro — LỚP CỘNG THÊM, không sửa gì bản có sẵn.

VÌ SAO LÀ MỘT MODULE RIÊNG, KHÔNG SỬA THẲNG app.py / server.py
==============================================================
Đo 08/09/2026: bản server đang chạy tại api.thpteam.sbs KHÁC mọi bản trên đĩa
(nó có `mandatory`, `file_name`, và cả nhánh MoMo `orders`/`payments` mà không
file nào trên đĩa có). Deploy đè một bản trên đĩa lên là mất các thứ đang sống.

Nên toàn bộ phần mới nằm ở đây, dưới dạng Flask Blueprint. Anh chỉ thêm HAI dòng
vào bản server THẬT (dù nó ở đâu):

    from update_remote import create_update_remote_blueprint
    app.register_blueprint(create_update_remote_blueprint(
        db, xor_response, token_required, is_admin))

KHÔNG một dòng nào của app.py/server.py bị đổi. KHÔNG một endpoint cũ nào bị thay.

NÓ CHẠM VÀO FIREBASE Ở ĐÂU — VÀ KHÔNG CHẠM VÀO ĐÂU
==================================================
CHỈ đọc/ghi các nhánh MỚI:
    updates_<sp>/channels/<kênh>            manifest mỗi kênh (stable/beta/…)
    updates_<sp>/channels_history/<kênh>/*  lịch sử từng bản
    updates_<sp>/rollout/<kênh>             {percent} phát dần
    devices/<sp>/<machine_id>               máy nào đang ở bản nào

TUYỆT ĐỐI KHÔNG đụng:
    users · active · active_s1 · active_reaper · orders · payments
    updates_<sp>/latest · updates_<sp>/history   (đường client CŨ vẫn đọc)

Mọi lệnh ghi đều dùng .child(...).set()/.update() trên nhánh MỚI — không bao giờ
.set() lên một nhánh cha đang có dữ liệu khác.

BỐN VIỆC ANH ĐÃ CHỌN, MODULE NÀY LÀM:
  1. sha256 + bắt buộc/quay lui   -> manifest trả `sha256`,`mandatory`,`force`,`allow_downgrade`
  2. server biết máy nào ở bản nào -> /report_version + /report_result -> devices/
  3. phát dần theo kênh/beta        -> channels/ + rollout/ (chia nhóm ổn định theo machine_id)
  4. phát hành một nút              -> /admin/.../publish (+ /compute_sha256 để server tự băm)
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone, timedelta

from flask import Blueprint, request

# ---------------------------------------------------------------------------
# Hằng số
# ---------------------------------------------------------------------------

#: Kênh mặc định khi client/khách không nói rõ.
KENH_MAC_DINH = "stable"

#: Host được phép cho download_url — GIỐNG HỆT danh sách trong client
#: (midi_controller/components/loi/kiem_ban_tai.py). Server chuẩn hoá về đây để
#: client không từ chối. Đổi ở một chỗ thì nhớ đổi cả hai.
HOST_TAI_HOP_LE = (
    "drive.usercontent.google.com",
    "github.com",
    "objects.githubusercontent.com",
)

#: Độ dài một mã băm SHA-256 viết hex.
DAI_SHA256 = 64
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")


# ---------------------------------------------------------------------------
# Hàm thuần — không chạm mạng, không chạm Firebase (dễ test)
# ---------------------------------------------------------------------------

def _tach_phien_ban(v):
    """'1.8.2' -> (1,8,2). Bỏ hậu tố -beta/+build. None nếu không đọc được.

    Không dùng thư viện semver để tránh khác biệt API giữa các bản của nó —
    và để KHỚP đúng cách client tự tách (updater_new.parse_version).
    """
    if not isinstance(v, str):
        return None
    s = v.strip()
    for dau in ("-", "+"):
        if dau in s:
            s = s.split(dau, 1)[0]
    phan = s.split(".")
    try:
        return tuple(int(x) for x in phan) if phan and all(
            p != "" for p in phan) else None
    except (ValueError, TypeError):
        return None


def _moi_hon(moi, cu):
    """True nếu `moi` > `cu` theo số phiên bản. False nếu không đọc được bên nào."""
    a, b = _tach_phien_ban(moi), _tach_phien_ban(cu)
    if a is None or b is None:
        return False
    return a > b


def _thap_hon(a_ver, b_ver):
    a, b = _tach_phien_ban(a_ver), _tach_phien_ban(b_ver)
    if a is None or b is None:
        return False
    return a < b


def _lay_drive_id(url):
    """Rút file-id của Google Drive từ mọi dạng URL. None nếu không có.

    Nhận: ...?id=XXXX  ·  /d/XXXX/  ·  /file/d/XXXX  ·  /download?...id=XXXX
    """
    if not isinstance(url, str) or not url:
        return None
    m = re.search(r"[?&]id=([A-Za-z0-9_-]+)", url)
    if m:
        return m.group(1)
    m = re.search(r"/(?:file/)?d/([A-Za-z0-9_-]+)", url)
    if m:
        return m.group(1)
    return None


def _host_cua(url):
    """Lấy host của một https URL. None nếu không phải https hoặc không đọc được.

    Cắt tay để khỏi phụ thuộc urllib; bỏ 'user:pass@' để không bị nguỵ trang host.
    """
    if not isinstance(url, str):
        return None
    s = url.strip()
    if not s.lower().startswith("https://"):
        return None
    con = s[len("https://"):]
    for dau in ("/", "?", "#"):
        i = con.find(dau)
        if i >= 0:
            con = con[:i]
    if "@" in con:
        con = con.rsplit("@", 1)[1]
    if ":" in con:
        con = con.split(":", 1)[0]
    con = con.strip().rstrip(".").lower()
    return con or None


def _host_khop(host):
    if not host:
        return False
    return any(host == h or host.endswith("." + h) for h in HOST_TAI_HOP_LE)


def chuan_hoa_download_url(url, file_id=None):
    """Đổi URL về dạng client CHẤP NHẬN. Trả (url_moi, canh_bao|None).

    - drive.google.com/uc?...id=X   -> drive.usercontent.google.com/download?id=X...
    - đã là usercontent/github      -> giữ nguyên
    - không rút được id, host lạ    -> giữ nguyên + cảnh báo (client sẽ tự chặn)

    LÝ DO (mục B trong VIEC-CAN-ANH-DUYET.md): server đang trả `drive.google.com`,
    client chỉ cho `drive.usercontent.google.com`. Chuẩn hoá tại server = không
    phải build lại client cho riêng lỗi này.
    """
    host = _host_cua(url)
    if host in ("drive.google.com", "drive.usercontent.google.com"):
        did = _lay_drive_id(url)
        if did:
            return (
                "https://drive.usercontent.google.com/download"
                f"?id={did}&export=download&confirm=t",
                None,
            )
        return url, "Khong rut duoc Drive file-id tu download_url"
    if _host_khop(host):
        return url, None
    return url, f"download_url host khong nam trong danh sach cho phep: {host!r}"


def _nhom_phat_dan(machine_id, version):
    """Chia máy vào nhóm 0..99 ỔN ĐỊNH theo (machine_id, version).

    Cùng một máy + cùng một bản luôn ra cùng số -> không nhấp nháy giữa các lần
    hỏi. Trộn theo version để mỗi bản phát ra một tập máy khác nhau (công bằng).
    """
    khoa = f"{machine_id}:{version}".encode("utf-8", "replace")
    return int(hashlib.md5(khoa).hexdigest(), 16) % 100


def quyet_dinh_manifest(current_version, manifest, machine_id=None,
                        rollout_percent=None):
    """Trái tim: từ manifest một kênh, quyết định trả gì cho client.

    Trả dict ĐÃ gồm sha256/mandatory/force. Hàm thuần — test kỹ ở đây.
    """
    if not manifest or not manifest.get("version"):
        return {"update_available": False, "message": "No updates found"}

    target = manifest.get("version")
    min_sup = manifest.get("min_supported_version")
    mandatory = bool(manifest.get("mandatory", False))
    allow_downgrade = bool(manifest.get("allow_downgrade", False))

    # Phát dần: nếu máy nằm ngoài nhóm % thì coi như CHƯA tới lượt.
    if (rollout_percent is not None and rollout_percent < 100
            and machine_id):
        if _nhom_phat_dan(machine_id, target) >= rollout_percent:
            return {"update_available": False,
                    "message": "Not in rollout cohort yet"}

    # Bắt buộc: máy quá cũ so với min_supported_version -> ép cập nhật.
    force = False
    if min_sup and _thap_hon(current_version, min_sup):
        force = True
        mandatory = True

    # Có bản để chào không?
    if allow_downgrade:
        co_ban = (target != current_version)   # cho phép cả lùi (quay lui)
    else:
        co_ban = _moi_hon(target, current_version)

    if not co_ban:
        return {"update_available": False,
                "message": "You have the latest version."}

    url_moi, canh_bao = chuan_hoa_download_url(
        manifest.get("download_url", ""), manifest.get("file_id"))

    ket = {
        "update_available": True,
        "version": target,
        "changelog": manifest.get("changelog", ""),
        "download_url": url_moi,
        "file_id": manifest.get("file_id", ""),
        "file_name": manifest.get("file_name", manifest.get("file_id", "")),
        "file_size": manifest.get("file_size", 0),
        "sha256": manifest.get("sha256", ""),
        "mandatory": mandatory,
        "force": force,
        "allow_downgrade": allow_downgrade,
    }
    if canh_bao:
        ket["_warning"] = canh_bao
    return ket


def _gio_vn():
    return datetime.now(timezone(timedelta(hours=7)))


def _dau_thoi_gian():
    return _gio_vn().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Nhà máy tạo Blueprint
# ---------------------------------------------------------------------------

def create_update_remote_blueprint(db, xor_response, token_required, is_admin,
                                    *, san_pham="pc", requests_lib=None):
    """Tạo Blueprint cập nhật từ xa.

    Tham số TIÊM VÀO (không import lại để khỏi đoán vị trí trong bản thật):
      db            firebase_admin.db (module có .reference)
      xor_response  hàm mã hoá phản hồi GIỐNG các endpoint cũ (client giải mã được)
      token_required decorator xác thực JWT của bản thật (truyền current_user vào)
      is_admin      hàm kiểm quyền admin của bản thật
      san_pham      'pc' -> nhánh updates_pc; đổi được sang 's1'/'reaper'/'mac'
      requests_lib  (tuỳ chọn) thư viện requests, để /compute_sha256 tự tải & băm
    """
    goc = f"updates_{san_pham}"
    bp = Blueprint(f"update_remote_{san_pham}", __name__)

    def ref_kenh(kenh):
        return db.reference(goc).child("channels").child(kenh)

    def ref_rollout(kenh):
        return db.reference(goc).child("rollout").child(kenh)

    def ref_devices():
        return db.reference("devices").child(san_pham)

    def _ghi_device_best_effort(machine_id, data):
        # Ghi hồ sơ máy nhưng KHÔNG bao giờ để lỗi ghi làm hỏng phản hồi chính.
        if not machine_id:
            return
        try:
            ref_devices().child(str(machine_id)).update(data)
        except Exception:
            pass

    # ----- CÔNG KHAI: client gọi ------------------------------------------

    @bp.route(f"/update/{san_pham}/manifest", methods=["GET"])
    def manifest():
        current_version = request.args.get("current_version", "1.0.0")
        machine_id = request.args.get("machine_id")
        key = request.args.get("key")
        kenh = request.args.get("channel") or KENH_MAC_DINH

        try:
            man = ref_kenh(kenh).get()
        except Exception as e:
            return xor_response({"update_available": False,
                                 "message": f"Server error: {e}"})

        # Chưa có manifest kênh này -> lùi về 'stable' nếu đang hỏi kênh khác.
        if not man and kenh != KENH_MAC_DINH:
            try:
                man = ref_kenh(KENH_MAC_DINH).get()
            except Exception:
                man = None

        try:
            percent = None
            r = ref_rollout(kenh).get()
            if isinstance(r, dict):
                percent = r.get("percent")
        except Exception:
            percent = None

        ket = quyet_dinh_manifest(current_version, man, machine_id, percent)

        # Gấp hồ sơ máy vào ngay lần hỏi (không cần client gọi riêng).
        _ghi_device_best_effort(machine_id, {
            "current_version": current_version,
            "channel": kenh,
            "key": key,
            "last_seen": _dau_thoi_gian(),
        })
        return xor_response(ket)

    @bp.route(f"/update/{san_pham}/report_version", methods=["POST"])
    def report_version():
        data = request.get_json(silent=True) or {}
        machine_id = data.get("machine_id")
        if not machine_id:
            return xor_response({"ok": False, "message": "Thieu machine_id"}), 400
        _ghi_device_best_effort(machine_id, {
            "current_version": data.get("version", ""),
            "channel": data.get("channel", KENH_MAC_DINH),
            "key": data.get("key"),
            "os": data.get("os", ""),
            "last_seen": _dau_thoi_gian(),
        })
        return xor_response({"ok": True})

    @bp.route(f"/update/{san_pham}/report_result", methods=["POST"])
    def report_result():
        data = request.get_json(silent=True) or {}
        machine_id = data.get("machine_id")
        if not machine_id:
            return xor_response({"ok": False, "message": "Thieu machine_id"}), 400
        try:
            ref_devices().child(str(machine_id)).child("last_result").set({
                "version": data.get("version", ""),
                "ok": bool(data.get("ok", False)),
                "message": data.get("message", ""),
                "at": _dau_thoi_gian(),
            })
        except Exception as e:
            return xor_response({"ok": False, "message": str(e)}), 500
        return xor_response({"ok": True})

    # ----- ADMIN: cần token + quyền admin ---------------------------------

    @bp.route(f"/admin/update/{san_pham}/publish", methods=["POST"])
    @token_required
    def publish(current_user):
        if not is_admin(current_user):
            return xor_response({"message": "Unauthorized"}), 401
        data = request.get_json(silent=True) or {}

        version = data.get("version")
        if not version or _tach_phien_ban(version) is None:
            return xor_response(
                {"message": "Thieu hoac sai 'version' (vd 1.8.3)"}), 400

        kenh = data.get("channel") or KENH_MAC_DINH
        download_url = data.get("download_url", "")
        file_id = data.get("file_id", "")
        if not download_url and not file_id:
            return xor_response(
                {"message": "Can 'download_url' hoac 'file_id'"}), 400

        sha256 = (data.get("sha256") or "").strip().lower()
        cho_thieu_bam = bool(data.get("allow_no_hash", False))
        if sha256:
            if not _HEX64.match(sha256):
                return xor_response(
                    {"message": "sha256 phai la 64 ky tu hex"}), 400
        elif not cho_thieu_bam:
            return xor_response({
                "message": "Thieu sha256. Goi /compute_sha256 truoc, hoac dat "
                           "allow_no_hash=true cho duong Drive cu (KHONG khuyen)."
            }), 400

        url_moi, canh_bao = chuan_hoa_download_url(download_url, file_id)

        manifest = {
            "version": version,
            "download_url": url_moi,
            "file_id": file_id,
            "file_name": data.get("file_name", file_id),
            "file_size": data.get("file_size", 0),
            "sha256": sha256,
            "changelog": data.get("changelog", ""),
            "mandatory": bool(data.get("mandatory", False)),
            "min_supported_version": data.get("min_supported_version") or "",
            "allow_downgrade": bool(data.get("allow_downgrade", False)),
            "channel": kenh,
            "release_date": data.get("release_date") or _gio_vn().strftime("%Y-%m-%d"),
            "published_by": current_user,
            "published_at": _dau_thoi_gian(),
        }

        safe_ver = version.replace(".", "_")
        try:
            # Chỉ ghi vào channels/<kenh> và channels_history — KHÔNG đụng latest.
            ref_kenh(kenh).set(manifest)
            (db.reference(goc).child("channels_history").child(kenh)
                .child(safe_ver).set(manifest))
        except Exception as e:
            return xor_response({"message": f"Loi ghi: {e}"}), 500

        ket = {"message": f"Da phat hanh {version} len kenh '{kenh}'",
               "manifest": manifest}
        if canh_bao:
            ket["warning"] = canh_bao
        return xor_response(ket)

    @bp.route(f"/admin/update/{san_pham}/channels", methods=["GET"])
    @token_required
    def xem_channels(current_user):
        if not is_admin(current_user):
            return xor_response({"message": "Unauthorized"}), 401
        try:
            chans = db.reference(goc).child("channels").get() or {}
            rollout = db.reference(goc).child("rollout").get() or {}
        except Exception as e:
            return xor_response({"message": str(e)}), 500
        return xor_response({"channels": chans, "rollout": rollout})

    @bp.route(f"/admin/update/{san_pham}/rollout", methods=["POST"])
    @token_required
    def dat_rollout(current_user):
        if not is_admin(current_user):
            return xor_response({"message": "Unauthorized"}), 401
        data = request.get_json(silent=True) or {}
        kenh = data.get("channel") or KENH_MAC_DINH
        try:
            percent = int(data.get("percent"))
        except (TypeError, ValueError):
            return xor_response({"message": "percent phai la so 0..100"}), 400
        if not (0 <= percent <= 100):
            return xor_response({"message": "percent phai trong 0..100"}), 400
        try:
            ref_rollout(kenh).set({"percent": percent,
                                   "updated_at": _dau_thoi_gian(),
                                   "updated_by": current_user})
        except Exception as e:
            return xor_response({"message": str(e)}), 500
        return xor_response({"message": f"Kenh '{kenh}' phat cho {percent}% may"})

    @bp.route(f"/admin/update/{san_pham}/devices", methods=["GET"])
    @token_required
    def xem_devices(current_user):
        if not is_admin(current_user):
            return xor_response({"message": "Unauthorized"}), 401
        try:
            devs = ref_devices().get() or {}
        except Exception as e:
            return xor_response({"message": str(e)}), 500
        # Đếm phân bố theo phiên bản -> trả lời 'ai còn ở 1.8.0'.
        phan_bo = {}
        for d in devs.values():
            if isinstance(d, dict):
                v = d.get("current_version", "?")
                phan_bo[v] = phan_bo.get(v, 0) + 1
        return xor_response({"tong": len(devs),
                             "phan_bo_phien_ban": phan_bo,
                             "devices": devs})

    @bp.route(f"/admin/update/{san_pham}/compute_sha256", methods=["POST"])
    @token_required
    def compute_sha256(current_user):
        if not is_admin(current_user):
            return xor_response({"message": "Unauthorized"}), 401
        req = requests_lib
        if req is None:
            try:
                import requests as req  # noqa
            except Exception:
                return xor_response({
                    "message": "Server chua cai 'requests' -> khong tu bam duoc. "
                               "Tu tinh sha256 roi truyen vao publish."}), 501
        data = request.get_json(silent=True) or {}
        url = data.get("download_url", "")
        if not url and data.get("file_id"):
            url, _ = chuan_hoa_download_url("", data.get("file_id"))
        url, _ = chuan_hoa_download_url(url, data.get("file_id"))
        if not url:
            return xor_response({"message": "Thieu download_url/file_id"}), 400
        try:
            h = hashlib.sha256()
            tong = 0
            with req.get(url, stream=True, timeout=120) as r:
                r.raise_for_status()
                for chunk in r.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        h.update(chunk)
                        tong += len(chunk)
        except Exception as e:
            return xor_response({"message": f"Loi tai de bam: {e}"}), 502
        return xor_response({"sha256": h.hexdigest(), "file_size": tong})

    return bp
