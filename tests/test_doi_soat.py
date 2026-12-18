# -*- coding: utf-8 -*-
"""doi_soat phải khớp chuyen_doi khi đúng, và LỆCH khi chuyen_doi tính sai."""
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chuyen_doi  # noqa: E402
from doi_soat import doi_chieu, mong_doi  # noqa: E402

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=chuyen_doi.VN)


def key(**kw):
    return {"key": "CBPR-T", "software_type": "Cubase PR", "expires_at": "2125-01-01 10:00:00", "is_pro": False, **kw}


def test_mong_doi_theo_luat_cu():
    assert mong_doi(key(), NOW) == {"cap": True, "goi": "BASIC", "het_han": None, "pro_den": None}
    assert mong_doi(key(is_pro=True, pro_expires_at="2027-10-18 17:35:09"), NOW)["pro_den"] == "2027-10-18T17:35:09+07:00"
    assert mong_doi(key(is_pro=True, pro_expires_at="2026-10-01 00:00:00"), NOW)["goi"] == "BASIC"  # Pro đã hết
    assert mong_doi(key(is_pro=False, pro_expires_at="2027-01-01 00:00:00"), NOW)["goi"] == "BASIC"  # bị gỡ Pro
    assert mong_doi(key(expires_at="2026-07-14 23:59:59"), NOW)["cap"] is False


def test_doi_chieu_bat_duoc_quyen_sai(monkeypatch):
    db = {"active": {"dl": {"t1": key(is_pro=True, pro_expires_at="2027-03-05 08:00:00")}}}
    assert [d["khop"] for d in doi_chieu(db, NOW)] == [True]
    goc = chuyen_doi.quyen

    def lech(k, n):
        r = goc(k, n)
        r["pro"] -= timedelta(hours=1)
        return r
    monkeypatch.setattr(chuyen_doi, "quyen", lech)
    assert [d["khop"] for d in doi_chieu(db, NOW)] == [False]
