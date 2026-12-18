# -*- coding: utf-8 -*-
"""Kiểm khói server update_remote local: gọi HTTP thật, giải mã XOR, in kết quả.

Cần run_local.py đang chạy ở 127.0.0.1:5055.
Chạy:  python smoke_local.py
"""
import base64
import json
import sys

import requests

BASE = "http://127.0.0.1:5055"
KEY = b"plskey@lamphatstudio"
ADMIN = {"Authorization": "Bearer devtoken", "Content-Type": "application/json"}


def xor_decode(text):
    try:
        enc = base64.b64decode(text)
        return json.loads(bytes([b ^ KEY[i % len(KEY)]
                                 for i, b in enumerate(enc)]).decode("utf-8"))
    except Exception:
        return {"<khong giai ma duoc>": text[:80]}


def show(ten, resp, xor=True):
    body = xor_decode(resp.text) if xor else resp.json()
    print(f"\n>>> {ten}  [HTTP {resp.status_code}]")
    print(json.dumps(body, ensure_ascii=False, indent=2)[:900])
    return body


loi = []

def kiem(dieu_kien, mo_ta):
    dau = "OK  " if dieu_kien else "SAI "
    print(f"    [{dau}] {mo_ta}")
    if not dieu_kien:
        loi.append(mo_ta)


print("=" * 70)
print("KIEM KHOI update_remote LOCAL")
print("=" * 70)

# 1. Chua co manifest -> khong co ban
b = show("manifest khi chua publish", requests.get(
    f"{BASE}/update/pc/manifest?current_version=1.8.2&machine_id=M9"))
kiem(b.get("update_available") is False, "chua publish thi khong chao ban nao")

# 2. Auth: thieu token bi tu choi
r = requests.post(f"{BASE}/admin/update/pc/publish", json={"version": "1.9.0"})
kiem(r.status_code == 401, "publish thieu token -> 401")

# 3. Publish thieu sha256 -> tu choi
b = show("publish thieu sha256", requests.post(
    f"{BASE}/admin/update/pc/publish", headers=ADMIN,
    json={"version": "1.9.0", "download_url": "https://drive.google.com/uc?id=N"}))
kiem(_ := True, "")  # chi xem
r = requests.post(f"{BASE}/admin/update/pc/publish", headers=ADMIN,
                  json={"version": "1.9.0", "download_url": "x"})
kiem(r.status_code == 400, "publish thieu sha256 -> 400")

# 4. Publish that len kenh beta, mandatory + min_supported
b = show("publish 1.9.0 (beta, bat buoc, min_supported 1.8.0)", requests.post(
    f"{BASE}/admin/update/pc/publish", headers=ADMIN, json={
        "version": "1.9.0", "channel": "beta",
        "download_url": "https://drive.google.com/uc?export=download&id=DRIVE999",
        "file_id": "Cubase_PR_1_9_0.7z", "file_name": "Cubase_PR_1_9_0.7z",
        "file_size": 230000000, "sha256": "a" * 64,
        "changelog": "Ban thu nghiem", "mandatory": True,
        "min_supported_version": "1.8.0"}))
man = b.get("manifest", {})
kiem(man.get("download_url", "").startswith("https://drive.usercontent.google.com"),
     "download_url tu doi drive.google.com -> drive.usercontent.google.com")

# 5. Manifest kenh beta cho may cu -> co ban, co sha256, force
b = show("manifest beta, may dang 1.8.2", requests.get(
    f"{BASE}/update/pc/manifest?current_version=1.8.2&machine_id=MBETA&channel=beta"))
kiem(b.get("update_available") is True, "beta: co ban de chao")
kiem(b.get("sha256") == "a" * 64, "beta: tra dung sha256")
kiem(b.get("mandatory") is True, "beta: co co mandatory")
kiem(b.get("download_url", "").startswith("https://drive.usercontent.google.com"),
     "beta: url da chuan hoa")

# 6. Kenh stable van rong -> may hoi stable khong nhan ban beta
b = show("manifest stable (chua publish stable)", requests.get(
    f"{BASE}/update/pc/manifest?current_version=1.8.2&machine_id=MS&channel=stable"))
kiem(b.get("update_available") is False, "beta KHONG ro ri sang stable")

# 7. Phat dan: publish stable 2.0.0, rollout 0% -> khong may nao nhan
requests.post(f"{BASE}/admin/update/pc/publish", headers=ADMIN, json={
    "version": "2.0.0", "channel": "stable",
    "download_url": "https://drive.usercontent.google.com/download?id=D2",
    "file_id": "Cubase_PR_2_0_0.7z", "sha256": "b" * 64})
requests.post(f"{BASE}/admin/update/pc/rollout", headers=ADMIN,
              json={"channel": "stable", "percent": 0})
b = show("manifest stable, rollout 0%", requests.get(
    f"{BASE}/update/pc/manifest?current_version=1.8.2&machine_id=MROLL&channel=stable"))
kiem(b.get("update_available") is False, "rollout 0%: chua toi luot")
requests.post(f"{BASE}/admin/update/pc/rollout", headers=ADMIN,
              json={"channel": "stable", "percent": 100})
b = requests.get(f"{BASE}/update/pc/manifest?current_version=1.8.2&machine_id=MROLL&channel=stable")
kiem(xor_decode(b.text).get("update_available") is True, "rollout 100%: nhan duoc")

# 8. Quay lui: publish 1.7.0 allow_downgrade -> may 1.8.2 nhan
requests.post(f"{BASE}/admin/update/pc/publish", headers=ADMIN, json={
    "version": "1.7.0", "channel": "rollback",
    "download_url": "https://drive.usercontent.google.com/download?id=D17",
    "file_id": "Cubase_PR_1_7_0.7z", "sha256": "c" * 64, "allow_downgrade": True})
b = show("manifest quay lui 1.7.0", requests.get(
    f"{BASE}/update/pc/manifest?current_version=1.8.2&machine_id=MRB&channel=rollback"))
kiem(b.get("update_available") is True and b.get("version") == "1.7.0",
     "allow_downgrade: chap nhan ban CU hon")

# 9. Bao ket qua cai
requests.post(f"{BASE}/update/pc/report_result", json={
    "machine_id": "MRB", "version": "1.7.0", "ok": True, "message": "cai xong"})
# 10. Admin xem devices
b = show("admin devices (ai o ban nao)", requests.get(
    f"{BASE}/admin/update/pc/devices", headers=ADMIN))
kiem(b.get("tong", 0) >= 1, "devices ghi nhan may da hoi")

# 11. RANG BUOC LON: nhanh CU con nguyen khong?
dump = show("DB trong bo nho (soi truc tiep)", requests.get(f"{BASE}/debug/_dump"), xor=False)
kiem(dump["updates_pc"]["latest"] == {
        "version": "1.8.0", "file_name": "Cubase_PR_1_8_0.7z", "mandatory": True,
        "download_url": "https://drive.google.com/uc?id=OLD"},
     "updates_pc/latest CON NGUYEN tung byte")
kiem(dump["users"]["u1"]["role"] == "admin", "users con nguyen")
kiem("k1" in dump["active"]["u1"], "active con nguyen")
kiem(dump["orders"]["o1"]["momo_order_id"] == "MOMO123", "orders (MoMo) con nguyen")
kiem(dump["payments"]["p1"]["status"] == "success", "payments con nguyen")
kiem("channels" in dump["updates_pc"] and "rollout" in dump["updates_pc"],
     "nhanh MOI channels/rollout da tao")
kiem("pc" in dump.get("devices", {}), "nhanh MOI devices/pc da tao")

print("\n" + "=" * 70)
if loi:
    print(f"KET QUA: {len(loi)} SAI")
    for x in loi:
        print("  - " + x)
    sys.exit(1)
print("KET QUA: TAT CA QUA — server local chay dung, khong cham nhanh cu")
sys.exit(0)
