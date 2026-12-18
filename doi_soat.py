# -*- coding: utf-8 -*-
"""Đối chiếu ĐỘC LẬP: ngày gốc trong Firebase  <->  thứ chuyen_doi.py sẽ gửi / đã gửi LPS.

Cố ý KHÔNG gọi quyen(): tính lại thẳng từ trường gốc theo luật verify_license / verify_pro_license,
để nếu quyen() sai thì bảng này lệch và lộ ra.

    python doi_soat.py <backup.json>      # chạy khô cho MỌI key Cubase PR -> backups/<backup>_doi-soat.csv
"""
from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import sys
from collections import Counter
from datetime import datetime

from chuyen_doi import FMT, LPS_SP, VN, cac_key, nhan


def _t(s):
    return datetime.strptime(s, FMT).replace(tzinfo=VN)


def mong_doi(k: dict, now: datetime) -> dict:
    """Từ bản ghi key gốc -> {cap, goi, het_han, pro_den} (ISO hoặc None = vĩnh viễn)."""
    try:
        nen = _t(k["expires_at"])
        if nen.year < 2100 and nen <= now:
            return {"cap": False, "ly_do": "ban thuong da het han"}
        pe = k.get("pro_expires_at")
        pro_vv = k.get("is_pro") and (not pe or pe == "Vĩnh viễn" or k.get("pro_duration") == "Vĩnh viễn"
                                      or _t(pe).year >= 2100)
        pro_con = bool(k.get("is_pro")) and (pro_vv or _t(pe) > now)
    except (KeyError, ValueError, TypeError) as e:
        return {"cap": None, "ly_do": f"khong doc duoc ngay goc: {e}"}
    het_han = None if nen.year >= 2100 else nen.isoformat()
    pro_den = (_t(pe).isoformat() if pro_con and not pro_vv and (het_han is None or _t(pe) < nen) else None)
    return {"cap": True, "goi": "PRO" if pro_con else "BASIC", "het_han": het_han, "pro_den": pro_den}


def doi_chieu(db: dict, now: datetime):
    """Mỗi key Cubase PR: gốc | mong đợi | chuyen_doi.nhan (chạy khô) | KHỚP?"""
    for nhanh, _, _, k in cac_key(db):
        if k.get("software_type") not in LPS_SP:
            continue
        md = mong_doi(k, now)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                r = nhan({"active": db.get("active")}, k["key"], "doi-soat@local", now)
            se = {"cap": True, "goi": r["goi"], "het_han": r["nen_den"], "pro_den": r["pro_den"]}
        except SystemExit as e:
            se = {"cap": False, "ly_do": str(e)}
        cot = ("cap", "goi", "het_han", "pro_den")
        yield {"key": k["key"], "expires_at": k.get("expires_at"), "is_pro": k.get("is_pro"),
               "pro_expires_at": k.get("pro_expires_at"), "pro_duration": k.get("pro_duration"),
               **{f"mong_doi_{c}": md.get(c) for c in cot}, **{f"se_gui_{c}": se.get(c) for c in cot},
               "khop": all(md.get(c) == se.get(c) for c in cot) if md["cap"] is not None else None,
               "ly_do": md.get("ly_do") or se.get("ly_do") or ""}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    now = datetime.now(VN)
    db = json.load(open(sys.argv[1], encoding="utf-8"))
    dong = list(doi_chieu(db, now))
    ra = os.path.splitext(sys.argv[1])[0] + "_doi-soat.csv"
    with open(ra, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(dong[0]))
        w.writeheader()
        w.writerows(dong)
    print(f"Tinh tai {now:%Y-%m-%d %H:%M} (gio VN), {len(dong)} key Cubase PR -> {ra}")
    print("  khop:", Counter(d["khop"] for d in dong))
    print("  se cap:", Counter((d["se_gui_cap"], d["se_gui_goi"]) for d in dong))
    for d in dong:
        if d["khop"] is not True:
            print("  LECH/KHONG KIEM:", d)
