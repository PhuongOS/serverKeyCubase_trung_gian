# -*- coding: utf-8 -*-
"""Trang giám sát chuyển đổi LPS — CHỈ ĐỌC, chỉ nghe 127.0.0.1 (xem KE-HOACH-CHUYEN-DOI-LPS.md).

    python giam_sat.py        # mở http://127.0.0.1:8877

Mỗi lần tải trang đọc trực tiếp pls-key/active (key.json) + lps_migration/, may/ (key-chuyen-doi.json).
Không có nút ghi nào: cấp / sửa vẫn bằng chuyen_doi.py, mỗi lần một lệnh.
"""
from __future__ import annotations

import os
import urllib.request
import webbrowser
from collections import Counter
from datetime import datetime, timedelta

from flask import Flask, render_template_string

from chuyen_doi import LPS_SP, MAY, MIG, VN, VINH_VIEN, _doc_live, _ref, bang_may, cac_key, quyen

DICH_VU = "https://lsp-chuyen-doi.lps.io.vn"
CHO_LAU = timedelta(days=1)
DA_CAP = ("XONG", "DA_HA_CAP")
THU_TU = ["Dừng giữa chừng", "Chờ cấp", "Đã cấp", "Chưa đăng ký"]


def _ngay(v):
    return "vĩnh viễn" if v == VINH_VIEN else v.strftime("%d/%m/%Y") if v else ""


def tong_hop(db, mig, may, now):
    """-> {dem, canh_bao, dong}. Hàm thuần: db = {"active": ...}, mig = lps_migration/, may = may/."""
    mig, may = mig or {}, may or {}
    dung = bang_may(db)                      # may/ đúng ra phải là thế này
    dem, canh_bao, dong, thay = Counter(), [], [], set()
    for nhanh, _, _, k in cac_key(db):
        key = k["key"].strip().upper()
        if nhanh != "active" or key in thay:
            continue
        thay.add(key)
        q, r = quyen(k, now), mig.get(key) or {}
        tt = r.get("trang_thai")
        trang = ("Đã cấp" if tt in DA_CAP else "Dừng giữa chừng" if tt
                 else "Chờ cấp" if r.get("email") else "Chưa đăng ký")
        dem["key"] += 1
        dem[trang] += 1
        if q["hanh_dong"] == "CAP" and k.get("software_type") in LPS_SP:   # sản phẩm LPS đã nhận
            dem["du_dieu_kien"] += 1
        if trang == "Chờ cấp" and r.get("email_luc"):
            luc = datetime.strptime(r["email_luc"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=VN)
            if now - luc > CHO_LAU:
                canh_bao.append(f"{key}: có email từ {r['email_luc']} mà chưa cấp → chạy dong-bo --that")
        if trang == "Dừng giữa chừng":
            canh_bao.append(f"{key}: trang_thai = {tt} → kiểm tay trên Admin LPS")
        dong.append({
            "key": key, "ten": k.get("customer_name", ""), "trang": trang,
            "quyen": q["hanh_dong"] if q["hanh_dong"] != "CAP" else ("PRO" if q["pro"] else "BASIC"),
            "nen": _ngay(q["nen"]), "pro": _ngay(q["pro"]), "ly_do": q["ly_do"],
            "may": "khớp" if may.get(key) == dung.get(key) else "thiếu" if key not in may else "lệch",
            "email": r.get("email", ""), "email_luc": r.get("email_luc", ""),
            "goi": r.get("goi", ""), "license_id": r.get("license_id", ""),
        })
    lech = sum(1 for d in dong if d["may"] != "khớp") + sum(1 for k in may if k not in dung)
    if lech:
        canh_bao.insert(0, f"Bảng may/ lệch {lech} key so với server cũ (khách mới / admin reset máy) "
                           "→ chạy python chuyen_doi.py xuat-may --that")
    for key in sorted(set(mig) - thay):
        canh_bao.append(f"{key}: có trong lps_migration nhưng không còn trong pls-key/active")
    dem["lech_may"] = lech
    dong.sort(key=lambda d: THU_TU.index(d["trang"]))   # việc cần làm lên đầu
    return {"dem": dem, "canh_bao": canh_bao, "dong": dong}


def _suc_khoe():
    try:
        with urllib.request.urlopen(DICH_VU + "/healthz", timeout=5) as r:
            return "chạy" if r.status == 200 else f"HTTP {r.status}"
    except Exception as e:                   # noqa: BLE001 - chỉ hiển thị
        return f"lỗi: {e}"


TRANG = """<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>Giám sát chuyển đổi LPS</title>
<style>
body{font:14px system-ui,sans-serif;margin:16px;background:#0f1424;color:#e6e9f2}
.o{display:inline-block;background:#1b2238;border-radius:8px;padding:10px 14px;margin:0 8px 8px 0;min-width:110px}
.o b{display:block;font-size:22px}.cb{background:#3a2a10;border-left:4px solid #f0a020;padding:8px 12px;margin:4px 0}
table{border-collapse:collapse;width:100%;margin-top:12px}th,td{white-space:nowrap;padding:5px 8px;border-bottom:1px solid #263050;text-align:left}
th{position:sticky;top:0;background:#1b2238}input,select{padding:6px;background:#1b2238;color:#e6e9f2;border:1px solid #33406a}
.loi{color:#ff7a7a}.ok{color:#7ee08a}
</style></head><body>
<h2>Giám sát chuyển đổi LPS <small>— đọc lúc {{ luc }} · dịch vụ: {{ suc_khoe }} · chỉ đọc</small></h2>
{% if loi %}<p class="loi">Không đọc được Firebase: {{ loi }}</p>{% else %}
<div>
<span class="o">Key nhánh active<b>{{ d.dem['key'] }}</b></span>
<span class="o">Đủ điều kiện cấp (Cubase PR)<b>{{ d.dem['du_dieu_kien'] }}</b></span>
<span class="o">Chưa đăng ký<b>{{ d.dem['Chưa đăng ký'] }}</b></span>
<span class="o">Chờ cấp<b>{{ d.dem['Chờ cấp'] }}</b></span>
<span class="o">Đã cấp<b class="ok">{{ d.dem['Đã cấp'] }}</b></span>
<span class="o">Dừng giữa chừng<b class="loi">{{ d.dem['Dừng giữa chừng'] }}</b></span>
<span class="o">may/ lệch<b>{{ d.dem['lech_may'] }}</b></span>
</div>
{% for c in d.canh_bao %}<div class="cb">{{ c }}</div>{% endfor %}
<p><input id="tim" placeholder="Tìm key, tên, email…" size="40">
<select id="loc"><option value="">Mọi trạng thái</option>
{% for t in ['Chưa đăng ký','Chờ cấp','Đã cấp','Dừng giữa chừng'] %}<option>{{ t }}</option>{% endfor %}</select>
<span id="so"></span></p>
<div style="overflow-x:auto"><table><thead><tr><th>Key</th><th>Tên khách</th><th>Trạng thái</th><th>Quyền cũ</th><th>Hạn nền</th><th>Hạn Pro</th>
<th>may/</th><th>Email LPS</th><th>Đăng ký lúc</th><th>Gói đã cấp</th><th>license_id</th></tr></thead><tbody>
{% for r in d.dong %}<tr data-t="{{ r.trang }}"><td>{{ r.key }}</td><td>{{ r.ten }}</td><td>{{ r.trang }}</td>
<td title="{{ r.ly_do }}">{{ r.quyen }}</td><td>{{ r.nen }}</td><td>{{ r.pro }}</td>
<td class="{{ '' if r.may == 'khớp' else 'loi' }}">{{ r.may }}</td><td>{{ r.email }}</td><td>{{ r.email_luc }}</td>
<td>{{ r.goi }}</td><td>{{ r.license_id }}</td></tr>{% endfor %}
</tbody></table></div>{% endif %}
<script>
const tim=document.getElementById('tim'),loc=document.getElementById('loc'),so=document.getElementById('so');
function lap(){const q=tim.value.toLowerCase();let n=0;
 for(const tr of document.querySelectorAll('tbody tr')){const hien=(!loc.value||tr.dataset.t===loc.value)&&tr.textContent.toLowerCase().includes(q);
  tr.style.display=hien?'':'none';n+=hien}so.textContent=n+' dòng'}
tim&&(tim.oninput=lap,loc.onchange=lap,lap());
</script></body></html>"""

app = Flask(__name__)


@app.get("/")
def trang():
    now, d, loi = datetime.now(VN), None, ""
    try:
        d = tong_hop(_doc_live("active"), _ref(MIG).get(), _ref(MAY).get(), now)
    except Exception as e:                   # noqa: BLE001 - hiện lỗi lên trang thay vì 500
        loi = str(e)
    return render_template_string(TRANG, d=d, loi=loi, luc=f"{now:%d/%m/%Y %H:%M}", suc_khoe=_suc_khoe())


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))     # key.json / key-chuyen-doi.json là đường dẫn tương đối
    webbrowser.open("http://127.0.0.1:8877")
    app.run(host="127.0.0.1", port=8877)    # chỉ máy này: trang có email khách
