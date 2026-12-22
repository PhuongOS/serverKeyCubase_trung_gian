# -*- coding: utf-8 -*-
"""Tạo báo cáo thống kê theo tháng & danh sách tài khoản đã bổ sung Email dưới dạng Excel (.xlsx).

Tất cả số ngày Pro còn lại (`pro_days_remaining`) đều được tính ĐỘNG tại đúng thời điểm xuất báo cáo
`now` (UTC+7), đảm bảo nếu hôm nay khách còn 330 ngày thì sau 30 ngày xuất lại báo cáo sẽ tự động
trừ chính xác còn 300 ngày.
"""
from __future__ import annotations

import io
from collections import defaultdict
from datetime import datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .license_logic import evaluate_entitlement, fmt_vn, now_vn

SOURCE_LABELS = {
    "LEGACY_IMPORT": "Import server cũ",
    "LEGACY_ISSUED": "Cấp dạng cũ (v2)",
    "ADMIN_CREATED": "Admin tạo",
    "DIRECT_REGISTER": "Đăng ký trực tiếp",
}

SYNC_LABELS = {
    "PENDING_EMAIL": "Chờ bổ sung Email",
    "READY_TO_SYNC": "Sẵn sàng đồng bộ",
    "SYNCED": "Đã đồng bộ LPS",
    "DOWNGRADED": "Đã hạ Cơ bản",
    "SYNCING": "Đang đồng bộ dở",
    "DOWNGRADING": "Đang hạ cấp dở",
    "EXPIRED_SKIP": "Hết hạn (bỏ qua)",
    "ERROR": "Lỗi đồng bộ",
}

PRO_STATUS_LABELS = {
    "ACTIVE": "Pro còn hạn",
    "PERPETUAL": "Pro vĩnh viễn",
    "EXPIRED": "Hết hạn Pro",
    "NONE": "Không Pro (Cơ bản)",
    "INVALID_DATE": "Ngày Pro lỗi",
}

EVENT_TYPE_LABELS = {
    "NEW_PURCHASE": "Mua mới",
    "PRO_RENEWAL": "Gia hạn Pro",
    "PRO_UPGRADE": "Nâng cấp Pro",
}

_HEADER_FILL = PatternFill(start_color="0F766E", end_color="0F766E", fill_type="solid")
_SUB_FILL = PatternFill(start_color="F0FDFA", end_color="F0FDFA", fill_type="solid")
_TOTAL_FILL = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
_WARN_FILL = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
_DANGER_FILL = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
_OK_FILL = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
_NEW_FILL = PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid")
_UPGRADE_FILL = PatternFill(start_color="E0E7FF", end_color="E0E7FF", fill_type="solid")

_FONT_TITLE = Font(name="Calibri", size=14, bold=True, color="0F172A")
_FONT_META = Font(name="Calibri", size=10, italic=True, color="475569")
_FONT_HEADER = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
_FONT_BOLD = Font(name="Calibri", size=10, bold=True, color="0F172A")
_FONT_BODY = Font(name="Calibri", size=10, color="0F172A")

_THIN_SIDE = Side(style="thin", color="CBD5E1")
_CELL_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)


def _match_source_filter(source_type: str, source_filter: str) -> bool:
    sf = (source_filter or "ALL").strip().upper()
    if sf == "ALL":
        return True
    if sf == "NEW_V2_ONLY":
        return source_type in ("LEGACY_ISSUED", "ADMIN_CREATED", "DIRECT_REGISTER")
    return source_type == sf


def _match_software_filter(software_type: str | None, software_filter: str) -> bool:
    swf = (software_filter or "ALL").strip()
    if not swf or swf.upper() == "ALL":
        return True
    return str(software_type or "").strip().lower() == swf.lower()


def _extract_ym(created_at: str | None) -> str:
    s = str(created_at or "").strip()
    if len(s) >= 7 and s[4] == "-" and s[:4].isdigit() and s[5:7].isdigit():
        return s[:7]
    return "Không rõ"


def _match_event_type(ev: str, event_filter: str) -> bool:
    ef = (event_filter or "ALL").strip().upper()
    if ef == "ALL":
        return True
    ev_u = (ev or "").strip().upper()
    if ef == "PRO_RENEWAL":
        return ev_u in ("PRO_RENEWAL", "PRO_UPGRADE")
    return ev_u == ef


def _synthesize_transactions_from_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in rows:
        created = r.get("created_at") or ""
        is_pro = bool(r.get("is_pro"))
        out.append(
            {
                "license_key": r.get("license_key") or "",
                "event_type": "NEW_PURCHASE",
                "event_month": _extract_ym(created),
                "customer_name": r.get("customer_name") or "",
                "email": r.get("email"),
                "source_type": r.get("source_type") or "LEGACY_IMPORT",
                "package_label": (r.get("pro_duration") or "Pro") if is_pro else (r.get("duration") or "Vĩnh viễn"),
                "days_added": 0,
                "old_pro_expires_at": None,
                "new_pro_expires_at": r.get("pro_expires_at") if is_pro else None,
                "amount_vnd": 0,
                "note": r.get("notes") or "",
                "actor": r.get("created_by") or "admin",
                "created_at": created,
            }
        )
    return out


def aggregate_monthly_stats(
    rows: list[dict[str, Any]],
    *,
    transactions: list[dict[str, Any]] | None = None,
    year: str | None = None,
    source_filter: str = "ALL",
    event_type: str = "ALL",
    software_filter: str = "ALL",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Tổng hợp số lượng key tạo mới & lượt gia hạn Pro theo từng tháng `YYYY-MM`."""
    now = now or now_vn()
    year_clean = str(year or "ALL").strip()
    ev_clean = (event_type or "ALL").strip().upper()
    sw_clean = (software_filter or "ALL").strip()
    sw_by_key = {str(r.get("license_key") or ""): str(r.get("software_type") or "Cubase PR") for r in rows}
    years_set: set[str] = set()
    buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "month": "",
            "total": 0,
            "legacy_issued": 0,
            "admin_created": 0,
            "direct_register": 0,
            "legacy_import": 0,
            "pro_renewals": 0,
            "pro_upgrades": 0,
            "renew_total": 0,
            "renewed_days": 0,
            "total_transactions": 0,
            "total_amount_vnd": 0,
            "with_pro": 0,
            "activated": 0,
            "has_email": 0,
            "synced": 0,
        }
    )

    for r in rows:
        src = str(r.get("source_type") or "LEGACY_IMPORT")
        ym = _extract_ym(r.get("created_at"))
        if len(ym) == 7 and ym[:4].isdigit():
            years_set.add(ym[:4])

        if not _match_software_filter(r.get("software_type"), sw_clean):
            continue
        if not _match_source_filter(src, source_filter):
            continue
        if year_clean and year_clean.upper() != "ALL" and not ym.startswith(f"{year_clean}-"):
            continue

        if ev_clean in ("ALL", "NEW_PURCHASE"):
            b = buckets[ym]
            b["month"] = ym
            b["total"] += 1
            if src == "LEGACY_ISSUED":
                b["legacy_issued"] += 1
            elif src == "ADMIN_CREATED":
                b["admin_created"] += 1
            elif src == "DIRECT_REGISTER":
                b["direct_register"] += 1
            else:
                b["legacy_import"] += 1

            ent = evaluate_entitlement(r, now=now)
            if ent["is_pro_active"] or r.get("is_pro"):
                b["with_pro"] += 1
            if r.get("activated"):
                b["activated"] += 1
            if (r.get("email") or "").strip():
                b["has_email"] += 1
            if (r.get("lps_sync_status") or "") in ("SYNCED", "DOWNGRADED"):
                b["synced"] += 1

    tx_list = transactions if transactions is not None else []
    for tx in tx_list:
        ev = str(tx.get("event_type") or "").strip().upper()
        src = str(tx.get("source_type") or "LEGACY_IMPORT")
        tx_key = str(tx.get("license_key") or "")
        tx_sw = sw_by_key.get(tx_key) or ("Studio One Pro" if tx_key.startswith("SOPR-") else "Cubase PR")
        ym = str(tx.get("event_month") or "").strip() or _extract_ym(tx.get("created_at"))
        if len(ym) == 7 and ym[:4].isdigit():
            years_set.add(ym[:4])
        if not _match_software_filter(tx_sw, sw_clean):
            continue
        if not _match_source_filter(src, source_filter):
            continue
        if year_clean and year_clean.upper() != "ALL" and not ym.startswith(f"{year_clean}-"):
            continue
        if not _match_event_type(ev, ev_clean):
            continue

        amt = int(tx.get("amount_vnd") or 0)
        if ev == "PRO_RENEWAL":
            b = buckets[ym]
            b["month"] = ym
            b["pro_renewals"] += 1
            b["renew_total"] += 1
            b["renewed_days"] += int(tx.get("days_added") or 0)
            b["total_amount_vnd"] += amt
        elif ev == "PRO_UPGRADE":
            b = buckets[ym]
            b["month"] = ym
            b["pro_upgrades"] += 1
            b["renew_total"] += 1
            b["renewed_days"] += int(tx.get("days_added") or 0)
            b["total_amount_vnd"] += amt
        elif ev == "NEW_PURCHASE":
            if ym in buckets:
                buckets[ym]["total_amount_vnd"] += amt

    for b in buckets.values():
        b["total_transactions"] = b["total"] + b["pro_renewals"] + b["pro_upgrades"]

    months_sorted = sorted(
        buckets.values(),
        key=lambda x: (x["month"] != "Không rõ", x["month"]),
        reverse=True,
    )
    grand = {
        "total": sum(m["total"] for m in months_sorted),
        "legacy_issued": sum(m["legacy_issued"] for m in months_sorted),
        "admin_created": sum(m["admin_created"] for m in months_sorted),
        "direct_register": sum(m["direct_register"] for m in months_sorted),
        "legacy_import": sum(m["legacy_import"] for m in months_sorted),
        "pro_renewals": sum(m["pro_renewals"] for m in months_sorted),
        "pro_upgrades": sum(m["pro_upgrades"] for m in months_sorted),
        "renew_total": sum(m["renew_total"] for m in months_sorted),
        "renewed_days": sum(m["renewed_days"] for m in months_sorted),
        "total_transactions": sum(m["total_transactions"] for m in months_sorted),
        "total_amount_vnd": sum(m["total_amount_vnd"] for m in months_sorted),
        "with_pro": sum(m["with_pro"] for m in months_sorted),
        "activated": sum(m["activated"] for m in months_sorted),
        "has_email": sum(m["has_email"] for m in months_sorted),
        "synced": sum(m["synced"] for m in months_sorted),
    }

    return {
        "available_years": sorted(years_set, reverse=True),
        "year": year_clean or "ALL",
        "source": (source_filter or "ALL").upper(),
        "event_type": ev_clean,
        "software_type": sw_clean or "ALL",
        "months": months_sorted,
        "totals": grand,
        "server_time": fmt_vn(now),
    }


def _style_header_row(ws, row_idx: int, col_count: int) -> None:
    ws.row_dimensions[row_idx].height = 24
    for col in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=col)
        cell.fill = _HEADER_FILL
        cell.font = _FONT_HEADER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = _CELL_BORDER


def _autofit_columns(ws, min_width: int = 10, max_width: int = 44) -> None:
    for col_cells in ws.columns:
        col_letter = get_column_letter(col_cells[0].column)
        best = min_width
        for c in col_cells:
            if c.row <= 2:
                continue
            val = "" if c.value is None else str(c.value)
            length = max((len(line) for line in val.splitlines()), default=0)
            best = max(best, length + 3)
        ws.column_dimensions[col_letter].width = min(max_width, best)


def _format_pro_remaining_cell(ent: dict[str, Any]) -> tuple[Any, str]:
    """Trả về (giá trị ghi vào ô Số ngày Pro còn lại, nhãn trạng thái Pro)."""
    ps = ent["pro_status"]
    label = PRO_STATUS_LABELS.get(ps, ps)
    if ps == "PERPETUAL":
        return "Vĩnh viễn", label
    if ps == "ACTIVE":
        return int(ent["pro_days_remaining"] or 0), label
    return 0, label


def build_monthly_keys_workbook(
    rows: list[dict[str, Any]],
    *,
    transactions: list[dict[str, Any]] | None = None,
    year: str | None = None,
    month: str | None = None,
    source_filter: str = "ALL",
    event_type: str = "ALL",
    software_filter: str = "ALL",
    now: datetime | None = None,
) -> bytes:
    """Xuất 1 file Excel (.xlsx) duy nhất gồm 5 sheet:
    1. Tong_hop_theo_thang
    2. Chi_tiet_giao_dich (Mua mới / Gia hạn Pro / Nâng cấp Pro)
    3. Chi_tiet_tung_key (Từng key + số lần gia hạn + ngày Pro còn lại)
    4. Tong_hop_theo_khach (Gom theo khách: Chỉ mua mới / Có gia hạn Pro)
    5. Gia_Hạn (Chỉ liệt kê các bản gia hạn của khách đã gia hạn: Ngày mua đầu tiên, Ngày gia hạn, Số ngày gia hạn)
    """
    now = now or now_vn()
    now_s = fmt_vn(now)
    month_clean = str(month or "").strip()
    year_clean = str(year or "ALL").strip()
    ev_clean = (event_type or "ALL").strip().upper()
    sw_clean = (software_filter or "ALL").strip()

    all_tx = transactions if transactions is not None else _synthesize_transactions_from_rows(rows)
    lic_by_key: dict[str, dict[str, Any]] = {str(r.get("license_key") or ""): r for r in rows}

    # Thống kê lịch sử gia hạn & ngày mua đầu tiên theo từng key (toàn bộ giao dịch của key đó)
    first_purchase_by_key: dict[str, str] = {}
    for r in rows:
        rk = str(r.get("license_key") or "")
        rc = str(r.get("created_at") or "").strip()
        if rk and rc:
            first_purchase_by_key[rk] = rc

    key_renew_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"renew_count": 0, "last_renew_at": "", "renewed_days": 0, "amount_vnd": 0}
    )
    for tx in all_tx:
        k = str(tx.get("license_key") or "")
        ev = str(tx.get("event_type") or "").upper()
        ts = str(tx.get("created_at") or "").strip()
        key_renew_stats[k]["amount_vnd"] += int(tx.get("amount_vnd") or 0)
        if ev == "NEW_PURCHASE" and k and ts:
            cur_first = first_purchase_by_key.get(k)
            if not cur_first or ts < cur_first:
                first_purchase_by_key[k] = ts
        if ev in ("PRO_RENEWAL", "PRO_UPGRADE"):
            st = key_renew_stats[k]
            st["renew_count"] += 1
            st["renewed_days"] += int(tx.get("days_added") or 0)
            if ts > st["last_renew_at"]:
                st["last_renew_at"] = ts

    # Lọc giao dịch theo tháng / năm / nguồn / phần mềm / loại giao dịch
    filtered_tx: list[dict[str, Any]] = []
    for tx in all_tx:
        src = str(tx.get("source_type") or "LEGACY_IMPORT")
        tx_key = str(tx.get("license_key") or "")
        lic_ref = lic_by_key.get(tx_key)
        tx_sw = (lic_ref.get("software_type") if lic_ref else None) or ("Studio One Pro" if tx_key.startswith("SOPR-") else "Cubase PR")
        if not _match_software_filter(tx_sw, sw_clean):
            continue
        if not _match_source_filter(src, source_filter):
            continue
        ym = str(tx.get("event_month") or "").strip() or _extract_ym(tx.get("created_at"))
        if month_clean:
            if ym != month_clean:
                continue
        elif year_clean and year_clean.upper() != "ALL":
            if not ym.startswith(f"{year_clean}-"):
                continue
        ev = str(tx.get("event_type") or "").upper()
        if not _match_event_type(ev, ev_clean):
            continue
        filtered_tx.append(tx)
    filtered_tx.sort(key=lambda x: (str(x.get("created_at") or ""), int(x.get("id") or 0)), reverse=True)

    # Lọc danh sách key cho Sheet 1 & Sheet 3
    renewed_keys_in_scope = {
        str(tx.get("license_key") or "")
        for tx in filtered_tx
        if str(tx.get("event_type") or "").upper() in ("PRO_RENEWAL", "PRO_UPGRADE")
    }
    filtered_rows: list[dict[str, Any]] = []
    for r in rows:
        src = str(r.get("source_type") or "LEGACY_IMPORT")
        if not _match_software_filter(r.get("software_type"), sw_clean):
            continue
        if not _match_source_filter(src, source_filter):
            continue
        ym = _extract_ym(r.get("created_at"))
        in_period = True
        if month_clean:
            in_period = ym == month_clean
        elif year_clean and year_clean.upper() != "ALL":
            in_period = ym.startswith(f"{year_clean}-")

        k = str(r.get("license_key") or "")
        if ev_clean == "PRO_RENEWAL":
            if k not in renewed_keys_in_scope:
                continue
        else:
            if not in_period:
                continue
        filtered_rows.append(r)

    filtered_rows.sort(key=lambda x: (str(x.get("created_at") or ""), str(x.get("license_key") or "")), reverse=True)

    # Tính tổng hợp theo tháng khớp đúng bộ lọc hiện tại
    rows_for_agg = []
    for r in rows:
        src = str(r.get("source_type") or "LEGACY_IMPORT")
        if not _match_software_filter(r.get("software_type"), sw_clean):
            continue
        if not _match_source_filter(src, source_filter):
            continue
        ym = _extract_ym(r.get("created_at"))
        if month_clean:
            if ym != month_clean:
                continue
        elif year_clean and year_clean.upper() != "ALL":
            if not ym.startswith(f"{year_clean}-"):
                continue
        rows_for_agg.append(r)

    agg = aggregate_monthly_stats(
        rows_for_agg,
        transactions=filtered_tx,
        year="ALL",
        source_filter="ALL",
        event_type=ev_clean,
        now=now,
    )

    wb = Workbook()
    scope_desc = f"Tháng {month_clean}" if month_clean else (f"Năm {year_clean}" if year_clean.upper() != "ALL" else "Tất cả các tháng")

    # ================ Sheet 1: Tong_hop_theo_thang ================
    ws1 = wb.active
    ws1.title = "Tong_hop_theo_thang"
    ws1["A1"] = f"BÁO CÁO TỔNG HỢP KEY & GIA HẠN PRO THEO THÁNG ({scope_desc})"
    ws1["A1"].font = _FONT_TITLE
    ws1["A2"] = (
        f"Thời điểm xuất: {now_s} (UTC+7) · Nguồn: {source_filter or 'ALL'} · "
        f"Loại giao dịch: {ev_clean} · Gồm 5 sheet: Tổng hợp / Giao dịch / Từng key / Theo khách / Gia_Hạn."
    )
    ws1["A2"].font = _FONT_META

    headers1 = [
        "Tháng (YYYY-MM)",
        "Key mua mới",
        "Cấp dạng cũ (v2)",
        "Admin tạo",
        "Đăng ký trực tiếp",
        "Import server cũ",
        "Lượt gia hạn Pro",
        "Lượt nâng cấp Pro",
        "Tổng ngày Pro gia hạn",
        "Tổng giao dịch",
        "Doanh thu (VNĐ)",
        "Có gói Pro",
        "Đã kích hoạt",
        "Đã bổ sung Email",
        "Đã đồng bộ LPS",
    ]
    ws1.append([])
    ws1.append(headers1)
    _style_header_row(ws1, 4, len(headers1))

    for m in agg["months"]:
        ws1.append(
            [
                m["month"],
                m["total"],
                m["legacy_issued"],
                m["admin_created"],
                m["direct_register"],
                m["legacy_import"],
                m["pro_renewals"],
                m["pro_upgrades"],
                m["renewed_days"],
                m["total_transactions"],
                m["total_amount_vnd"],
                m["with_pro"],
                m["activated"],
                m["has_email"],
                m["synced"],
            ]
        )
        r_idx = ws1.max_row
        for c_idx in range(1, len(headers1) + 1):
            cell = ws1.cell(row=r_idx, column=c_idx)
            cell.font = _FONT_BODY
            cell.border = _CELL_BORDER
            cell.alignment = Alignment(horizontal="center" if c_idx == 1 else "right", vertical="center")
            if c_idx == 11:
                cell.number_format = "#,##0"

    t = agg["totals"]
    ws1.append(
        [
            "TỔNG CỘNG",
            t["total"],
            t["legacy_issued"],
            t["admin_created"],
            t["direct_register"],
            t["legacy_import"],
            t["pro_renewals"],
            t["pro_upgrades"],
            t["renewed_days"],
            t["total_transactions"],
            t["total_amount_vnd"],
            t["with_pro"],
            t["activated"],
            t["has_email"],
            t["synced"],
        ]
    )
    tot_row = ws1.max_row
    for c_idx in range(1, len(headers1) + 1):
        cell = ws1.cell(row=tot_row, column=c_idx)
        cell.font = _FONT_BOLD
        cell.fill = _TOTAL_FILL
        cell.border = _CELL_BORDER
        cell.alignment = Alignment(horizontal="center" if c_idx == 1 else "right", vertical="center")
        if c_idx == 11:
            cell.number_format = "#,##0"

    ws1.freeze_panes = "A5"
    ws1.auto_filter.ref = f"A4:{get_column_letter(len(headers1))}{max(4, tot_row - 1)}"
    _autofit_columns(ws1)

    # ================ Sheet 2: Chi_tiet_giao_dich ================
    ws2 = wb.create_sheet(title="Chi_tiet_giao_dich")
    ws2["A1"] = f"CHI TIẾT GIAO DỊCH MUA MỚI & GIA HẠN PRO ({scope_desc})"
    ws2["A1"].font = _FONT_TITLE
    ws2["A2"] = f"Thời điểm xuất: {now_s} (UTC+7) · Tổng số giao dịch: {len(filtered_tx)}"
    ws2["A2"].font = _FONT_META

    headers2 = [
        "STT",
        "Thời gian giao dịch",
        "Tháng",
        "Loại giao dịch",
        "Mã Key",
        "Tên khách hàng",
        "Email",
        "Nguồn key",
        "Phần mềm",
        "Gói / Thời hạn",
        "Số ngày cộng",
        "Hạn Pro trước",
        "Hạn Pro sau",
        "Số ngày Pro còn lại (lúc xuất)",
        "Số tiền (VNĐ)",
        "Người thực hiện",
        "Ghi chú",
    ]
    ws2.append([])
    ws2.append(headers2)
    _style_header_row(ws2, 4, len(headers2))

    for idx, tx in enumerate(filtered_tx, start=1):
        ev = str(tx.get("event_type") or "").upper()
        ev_label = EVENT_TYPE_LABELS.get(ev, ev)
        src = str(tx.get("source_type") or "LEGACY_IMPORT")
        k = str(tx.get("license_key") or "")
        lic = lic_by_key.get(k)
        sw_lbl = (lic.get("software_type") if lic else None) or ("Studio One Pro" if k.startswith("SOPR-") else "Cubase PR")
        if lic is not None:
            ent = evaluate_entitlement(lic, now=now)
            pro_rem_val, _ = _format_pro_remaining_cell(ent)
            pro_status = ent["pro_status"]
        else:
            pro_rem_val = "Key đã xóa"
            pro_status = "DELETED"

        ws2.append(
            [
                idx,
                tx.get("created_at") or "",
                tx.get("event_month") or _extract_ym(tx.get("created_at")),
                ev_label,
                k,
                tx.get("customer_name") or (lic.get("customer_name") if lic else "") or "",
                tx.get("email") or (lic.get("email") if lic else "") or "",
                SOURCE_LABELS.get(src, src),
                sw_lbl,
                tx.get("package_label") or "",
                int(tx.get("days_added") or 0),
                tx.get("old_pro_expires_at") or "",
                tx.get("new_pro_expires_at") or "",
                pro_rem_val,
                int(tx.get("amount_vnd") or 0),
                tx.get("actor") or "admin",
                tx.get("note") or "",
            ]
        )
        r_idx = ws2.max_row
        for c_idx in range(1, len(headers2) + 1):
            cell = ws2.cell(row=r_idx, column=c_idx)
            cell.font = _FONT_BODY
            cell.border = _CELL_BORDER
            if c_idx in (1, 3, 4, 9, 11, 14):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif c_idx == 15:
                cell.alignment = Alignment(horizontal="right", vertical="center")
                cell.number_format = "#,##0"

        ev_cell = ws2.cell(row=r_idx, column=4)
        if ev == "NEW_PURCHASE":
            ev_cell.fill = _NEW_FILL
        elif ev == "PRO_RENEWAL":
            ev_cell.fill = _WARN_FILL
        elif ev == "PRO_UPGRADE":
            ev_cell.fill = _UPGRADE_FILL

        rem_cell = ws2.cell(row=r_idx, column=14)
        if pro_status == "EXPIRED":
            rem_cell.fill = _DANGER_FILL
        elif pro_status == "ACTIVE" and isinstance(pro_rem_val, int) and pro_rem_val <= 30:
            rem_cell.fill = _WARN_FILL
        elif pro_status in ("ACTIVE", "PERPETUAL"):
            rem_cell.fill = _OK_FILL

    ws2.freeze_panes = "A5"
    ws2.auto_filter.ref = f"A4:{get_column_letter(len(headers2))}{max(4, ws2.max_row)}"
    _autofit_columns(ws2)

    # ================ Sheet 3: Chi_tiet_tung_key ================
    ws3 = wb.create_sheet(title="Chi_tiet_tung_key")
    ws3["A1"] = f"DANH SÁCH CHI TIẾT TỪNG KEY ({scope_desc})"
    ws3["A1"].font = _FONT_TITLE
    ws3["A2"] = f"Thời điểm xuất: {now_s} (UTC+7) · Tổng số key: {len(filtered_rows)}"
    ws3["A2"].font = _FONT_META

    headers3 = [
        "STT",
        "Mã Key",
        "Phân loại",
        "Số lần gia hạn Pro",
        "Lần gia hạn gần nhất",
        "Tháng tạo",
        "Ngày giờ tạo",
        "Nguồn",
        "Phần mềm",
        "Tên khách hàng",
        "Email",
        "Bản nền",
        "Hạn bản nền",
        "Trạng thái Pro (lúc xuất)",
        "Gói Pro hiện tại",
        "Ngày hết hạn Pro",
        "Số ngày Pro còn lại (lúc xuất)",
        "Kích hoạt",
        "Trạng thái đồng bộ LPS",
        "Ghi chú",
    ]
    ws3.append([])
    ws3.append(headers3)
    _style_header_row(ws3, 4, len(headers3))

    for idx, r in enumerate(filtered_rows, start=1):
        ent = evaluate_entitlement(r, now=now)
        pro_rem_val, pro_status_lbl = _format_pro_remaining_cell(ent)
        src = str(r.get("source_type") or "LEGACY_IMPORT")
        k = str(r.get("license_key") or "")
        rst = key_renew_stats.get(k) or {"renew_count": 0, "last_renew_at": ""}
        rc = int(rst["renew_count"])
        classify_lbl = f"Đã gia hạn Pro ({rc} lần)" if rc > 0 else "Mua mới"

        ws3.append(
            [
                idx,
                k,
                classify_lbl,
                rc,
                rst["last_renew_at"] or "",
                _extract_ym(r.get("created_at")),
                r.get("created_at") or "",
                SOURCE_LABELS.get(src, src),
                r.get("software_type") or "Cubase PR",
                r.get("customer_name") or "",
                r.get("email") or "",
                "Vĩnh viễn" if ent["base_perpetual"] else (r.get("duration") or ""),
                "Vĩnh viễn" if ent["base_perpetual"] else (r.get("expires_at") or "Tính khi kích hoạt"),
                pro_status_lbl,
                r.get("pro_duration") or ("Không có" if not r.get("is_pro") else ""),
                "Vĩnh viễn" if ent["is_pro_perpetual"] else (r.get("pro_expires_at") or ""),
                pro_rem_val,
                "Đã kích hoạt" if r.get("activated") else "Chưa kích hoạt",
                SYNC_LABELS.get(r.get("lps_sync_status") or "", r.get("lps_sync_status") or ""),
                r.get("notes") or "",
            ]
        )
        r_idx = ws3.max_row
        for c_idx in range(1, len(headers3) + 1):
            cell = ws3.cell(row=r_idx, column=c_idx)
            cell.font = _FONT_BODY
            cell.border = _CELL_BORDER
            if c_idx in (1, 3, 4, 6, 9, 17):
                cell.alignment = Alignment(horizontal="center", vertical="center")

        cls_cell = ws3.cell(row=r_idx, column=3)
        cls_cell.fill = _WARN_FILL if rc > 0 else _NEW_FILL

        pro_cell = ws3.cell(row=r_idx, column=17)
        if ent["pro_status"] == "EXPIRED":
            pro_cell.fill = _DANGER_FILL
        elif ent["pro_status"] == "ACTIVE" and isinstance(pro_rem_val, int) and pro_rem_val <= 30:
            pro_cell.fill = _WARN_FILL
        elif ent["pro_status"] in ("ACTIVE", "PERPETUAL"):
            pro_cell.fill = _OK_FILL

    ws3.freeze_panes = "A5"
    ws3.auto_filter.ref = f"A4:{get_column_letter(len(headers3))}{max(4, ws3.max_row)}"
    _autofit_columns(ws3)

    # ================ Sheet 4: Tong_hop_theo_khach ================
    ws4 = wb.create_sheet(title="Tong_hop_theo_khach")
    ws4["A1"] = f"TỔNG HỢP THEO KHÁCH HÀNG — MUA MỚI vs GIA HẠN PRO ({scope_desc})"
    ws4["A1"].font = _FONT_TITLE

    customers: dict[str, dict[str, Any]] = {}

    def _cust_bucket(email_raw: str | None, name_raw: str | None, key_fallback: str) -> dict[str, Any]:
        em = (email_raw or "").strip().lower()
        nm = (name_raw or "").strip()
        if em:
            cid = f"email:{em}"
        elif nm:
            cid = f"name:{nm.lower()}"
        else:
            cid = f"key:{key_fallback}"
        if cid not in customers:
            customers[cid] = {
                "customer_name": nm or "(Chưa có tên)",
                "email": em,
                "keys": [],
                "key_set": set(),
                "new_count": 0,
                "renew_count": 0,
                "renewed_days": 0,
                "amount_vnd": 0,
                "first_purchase_at": "",
                "last_renew_at": "",
                "active_pro_keys": 0,
            }
        b = customers[cid]
        if nm and b["customer_name"] == "(Chưa có tên)":
            b["customer_name"] = nm
        if em and not b["email"]:
            b["email"] = em
        return b

    # Gom từ danh sách key đã lọc
    for r in filtered_rows:
        k = str(r.get("license_key") or "")
        b = _cust_bucket(r.get("email"), r.get("customer_name"), k)
        if k and k not in b["key_set"]:
            b["key_set"].add(k)
            b["keys"].append(k)
            ent = evaluate_entitlement(r, now=now)
            if ent["is_pro_active"]:
                b["active_pro_keys"] += 1
        created = str(r.get("created_at") or "")
        if created and (not b["first_purchase_at"] or created < b["first_purchase_at"]):
            b["first_purchase_at"] = created

    # Gom giao dịch trong kỳ lọc để đếm mua mới & gia hạn Pro chính xác
    for tx in filtered_tx:
        k = str(tx.get("license_key") or "")
        lic = lic_by_key.get(k)
        em = tx.get("email") or (lic.get("email") if lic else None)
        nm = tx.get("customer_name") or (lic.get("customer_name") if lic else None)
        b = _cust_bucket(em, nm, k)
        if k and k not in b["key_set"]:
            b["key_set"].add(k)
            b["keys"].append(k)
            if lic is not None and evaluate_entitlement(lic, now=now)["is_pro_active"]:
                b["active_pro_keys"] += 1
        ev = str(tx.get("event_type") or "").upper()
        ts = str(tx.get("created_at") or "")
        b["amount_vnd"] += int(tx.get("amount_vnd") or 0)
        if ev == "NEW_PURCHASE":
            b["new_count"] += 1
            if ts and (not b["first_purchase_at"] or ts < b["first_purchase_at"]):
                b["first_purchase_at"] = ts
        elif ev in ("PRO_RENEWAL", "PRO_UPGRADE"):
            b["renew_count"] += 1
            b["renewed_days"] += int(tx.get("days_added") or 0)
            if ts and ts > b["last_renew_at"]:
                b["last_renew_at"] = ts

    cust_list = sorted(
        customers.values(),
        key=lambda c: (c["renew_count"], len(c["keys"]), c["last_renew_at"], c["first_purchase_at"]),
        reverse=True,
    )
    renew_cust_total = sum(1 for c in cust_list if c["renew_count"] > 0)
    new_only_cust_total = len(cust_list) - renew_cust_total
    ws4["A2"] = (
        f"Thời điểm xuất: {now_s} (UTC+7) · Tổng khách: {len(cust_list)} "
        f"(Có gia hạn Pro: {renew_cust_total} · Chỉ mua mới: {new_only_cust_total})"
    )
    ws4["A2"].font = _FONT_META

    headers4 = [
        "STT",
        "Tên khách hàng",
        "Email",
        "Phân loại khách",
        "Số key sở hữu",
        "Danh sách Mã Key",
        "Số lần mua mới",
        "Số lần gia hạn Pro",
        "Tổng ngày Pro đã gia hạn",
        "Tổng tiền (VNĐ)",
        "Ngày mua đầu tiên",
        "Ngày gia hạn gần nhất",
        "Số key Pro đang còn hạn",
    ]
    ws4.append([])
    ws4.append(headers4)
    _style_header_row(ws4, 4, len(headers4))

    for idx, c in enumerate(cust_list, start=1):
        has_renew = c["renew_count"] > 0
        cust_type = "Có gia hạn Pro" if has_renew else "Chỉ mua mới"
        ws4.append(
            [
                idx,
                c["customer_name"],
                c["email"],
                cust_type,
                len(c["keys"]),
                ", ".join(c["keys"]),
                c["new_count"],
                c["renew_count"],
                c["renewed_days"],
                c["amount_vnd"],
                c["first_purchase_at"],
                c["last_renew_at"],
                c["active_pro_keys"],
            ]
        )
        r_idx = ws4.max_row
        for c_idx in range(1, len(headers4) + 1):
            cell = ws4.cell(row=r_idx, column=c_idx)
            cell.font = _FONT_BODY
            cell.border = _CELL_BORDER
            if c_idx in (1, 4, 5, 7, 8, 9, 13):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif c_idx == 10:
                cell.alignment = Alignment(horizontal="right", vertical="center")
                cell.number_format = "#,##0"

        type_cell = ws4.cell(row=r_idx, column=4)
        type_cell.fill = _WARN_FILL if has_renew else _NEW_FILL

    ws4.freeze_panes = "A5"
    ws4.auto_filter.ref = f"A4:{get_column_letter(len(headers4))}{max(4, ws4.max_row)}"
    _autofit_columns(ws4)

    # ================ Sheet 5: Gia_Hạn (Chỉ các khách đã gia hạn) ================
    ws5 = wb.create_sheet(title="Gia_Hạn")
    renewal_txs = [
        tx
        for tx in filtered_tx
        if str(tx.get("event_type") or "").upper() in ("PRO_RENEWAL", "PRO_UPGRADE")
    ]
    total_renew_days = sum(int(tx.get("days_added") or 0) for tx in renewal_txs)
    total_renew_amount = sum(int(tx.get("amount_vnd") or 0) for tx in renewal_txs)
    unique_renew_keys = {str(tx.get("license_key") or "") for tx in renewal_txs if tx.get("license_key")}

    ws5["A1"] = f"DANH SÁCH KHÁCH HÀNG ĐÃ GIA HẠN ({scope_desc})"
    ws5["A1"].font = _FONT_TITLE
    ws5["A2"] = (
        f"Thời điểm xuất: {now_s} (UTC+7) · Tổng lượt gia hạn: {len(renewal_txs)} "
        f"(Số key đã gia hạn: {len(unique_renew_keys)} · Tổng ngày gia hạn: {total_renew_days} ngày)"
    )
    ws5["A2"].font = _FONT_META

    headers5 = [
        "STT",
        "Tên khách hàng",
        "Email",
        "Mã Key",
        "Phần mềm",
        "Loại gia hạn",
        "Ngày mua đầu tiên",
        "Ngày gia hạn",
        "Số ngày gia hạn",
        "Gói gia hạn",
        "Hạn Pro trước gia hạn",
        "Hạn Pro sau gia hạn",
        "Số ngày Pro còn lại (lúc xuất)",
        "Số tiền (VNĐ)",
        "Người thực hiện",
        "Ghi chú",
    ]
    ws5.append([])
    ws5.append(headers5)
    _style_header_row(ws5, 4, len(headers5))

    for idx, tx in enumerate(renewal_txs, start=1):
        ev = str(tx.get("event_type") or "").upper()
        ev_label = EVENT_TYPE_LABELS.get(ev, ev)
        k = str(tx.get("license_key") or "")
        lic = lic_by_key.get(k)
        sw_lbl = (lic.get("software_type") if lic else None) or ("Studio One Pro" if k.startswith("SOPR-") else "Cubase PR")
        first_buy_at = first_purchase_by_key.get(k) or (lic.get("created_at") if lic else "") or ""
        renew_at = str(tx.get("created_at") or "")
        days_added = int(tx.get("days_added") or 0)
        if lic is not None:
            ent = evaluate_entitlement(lic, now=now)
            pro_rem_val, _ = _format_pro_remaining_cell(ent)
            pro_status = ent["pro_status"]
        else:
            pro_rem_val = "Key đã xóa"
            pro_status = "DELETED"

        ws5.append(
            [
                idx,
                tx.get("customer_name") or (lic.get("customer_name") if lic else "") or "",
                tx.get("email") or (lic.get("email") if lic else "") or "",
                k,
                sw_lbl,
                ev_label,
                first_buy_at,
                renew_at,
                days_added,
                tx.get("package_label") or "",
                tx.get("old_pro_expires_at") or "",
                tx.get("new_pro_expires_at") or "",
                pro_rem_val,
                int(tx.get("amount_vnd") or 0),
                tx.get("actor") or "admin",
                tx.get("note") or "",
            ]
        )
        r_idx = ws5.max_row
        for c_idx in range(1, len(headers5) + 1):
            cell = ws5.cell(row=r_idx, column=c_idx)
            cell.font = _FONT_BODY
            cell.border = _CELL_BORDER
            if c_idx in (1, 5, 6, 7, 8, 9, 13):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif c_idx == 14:
                cell.alignment = Alignment(horizontal="right", vertical="center")
                cell.number_format = "#,##0"

        ev_cell = ws5.cell(row=r_idx, column=6)
        ev_cell.fill = _WARN_FILL if ev == "PRO_RENEWAL" else _UPGRADE_FILL

        rem_cell = ws5.cell(row=r_idx, column=13)
        if pro_status == "EXPIRED":
            rem_cell.fill = _DANGER_FILL
        elif pro_status == "ACTIVE" and isinstance(pro_rem_val, int) and pro_rem_val <= 30:
            rem_cell.fill = _WARN_FILL
        elif pro_status in ("ACTIVE", "PERPETUAL"):
            rem_cell.fill = _OK_FILL

    if renewal_txs:
        ws5.append(
            [
                "",
                "TỔNG CỘNG",
                "",
                f"{len(unique_renew_keys)} key",
                "",
                f"{len(renewal_txs)} lượt",
                "",
                "",
                total_renew_days,
                "",
                "",
                "",
                "",
                total_renew_amount,
                "",
                "",
            ]
        )
        tot5 = ws5.max_row
        for c_idx in range(1, len(headers5) + 1):
            cell = ws5.cell(row=tot5, column=c_idx)
            cell.font = _FONT_BOLD
            cell.fill = _TOTAL_FILL
            cell.border = _CELL_BORDER
            if c_idx in (4, 6, 9):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif c_idx == 14:
                cell.alignment = Alignment(horizontal="right", vertical="center")
                cell.number_format = "#,##0"
        filter_end5 = tot5 - 1
    else:
        filter_end5 = 4

    ws5.freeze_panes = "A5"
    ws5.auto_filter.ref = f"A4:{get_column_letter(len(headers5))}{max(4, filter_end5)}"
    _autofit_columns(ws5)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_email_supplemented_workbook(
    rows: list[dict[str, Any]],
    *,
    verified_only: bool = False,
    sync_status_filter: str = "ALL",
    software_filter: str = "ALL",
    include_passwords: bool = False,
    now: datetime | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Xuất file Excel (.xlsx) các tài khoản đã bổ sung Email, đồng bộ trừ ngày Pro động tại đúng thời điểm `now`.

    Trả về `(xlsx_bytes, summary_dict)`.
    """
    now = now or now_vn()
    now_s = fmt_vn(now)
    sync_flt = (sync_status_filter or "ALL").strip().upper()
    sw_flt = (software_filter or "ALL").strip()

    selected: list[tuple[dict[str, Any], dict[str, Any]]] = []
    pro_counts = {"ACTIVE": 0, "PERPETUAL": 0, "EXPIRED": 0, "NONE": 0}
    sync_counts: dict[str, int] = defaultdict(int)
    verified_count = 0

    for r in rows:
        if not _match_software_filter(r.get("software_type"), sw_flt):
            continue
        email = (r.get("email") or "").strip()
        if not email:
            continue
        if verified_only and not r.get("email_verified"):
            continue
        st = (r.get("lps_sync_status") or "PENDING_EMAIL").upper()
        if sync_flt != "ALL" and st != sync_flt:
            continue

        ent = evaluate_entitlement(r, now=now)
        selected.append((r, ent))
        ps = ent["pro_status"]
        pro_counts[ps if ps in pro_counts else "NONE"] += 1
        sync_counts[st] += 1
        if r.get("email_verified"):
            verified_count += 1

    selected.sort(
        key=lambda pair: (
            str(pair[0].get("profile_updated_at") or pair[0].get("updated_at") or ""),
            str(pair[0].get("license_key") or ""),
        ),
        reverse=True,
    )

    wb = Workbook()

    # ---------------- Sheet 1: Tong_hop ----------------
    ws1 = wb.active
    ws1.title = "Tong_hop"
    ws1["A1"] = "BÁO CÁO TÀI KHOẢN ĐÃ BỔ SUNG EMAIL (ĐỒNG BỘ HẠN PRO ĐỘNG)"
    ws1["A1"].font = _FONT_TITLE
    ws1["A2"] = (
        f"Thời điểm xuất báo cáo: {now_s} (UTC+7) · "
        "Số ngày Pro còn lại được tính động tại đúng ngày xuất báo cáo (tự động giảm theo số ngày đã trôi qua)."
    )
    ws1["A2"].font = _FONT_META

    summary_rows = [
        ("Thời điểm xuất báo cáo (UTC+7)", now_s),
        ("Bộ lọc xác minh OTP", "Chỉ đã xác minh OTP" if verified_only else "Tất cả tài khoản đã có Email"),
        ("Bộ lọc trạng thái đồng bộ LPS", sync_flt),
        ("Tổng số tài khoản đã bổ sung Email", len(selected)),
        ("Số tài khoản đã xác minh OTP", verified_count),
        ("Pro đang còn hạn (có ngày — tính tại ngày xuất)", pro_counts["ACTIVE"]),
        ("Pro vĩnh viễn", pro_counts["PERPETUAL"]),
        ("Pro đã hết hạn (tại ngày xuất)", pro_counts["EXPIRED"]),
        ("Không có gói Pro (Cơ bản)", pro_counts["NONE"]),
        ("Sẵn sàng đồng bộ LPS (READY_TO_SYNC)", sync_counts.get("READY_TO_SYNC", 0)),
        ("Đã đồng bộ lên LPS (SYNCED)", sync_counts.get("SYNCED", 0)),
        ("Đã hạ cấp về Cơ bản (DOWNGRADED)", sync_counts.get("DOWNGRADED", 0)),
        ("Lỗi đồng bộ (ERROR)", sync_counts.get("ERROR", 0)),
    ]

    ws1.append([])
    ws1.append(["Chỉ tiêu thống kê", "Giá trị"])
    _style_header_row(ws1, 4, 2)
    for k, v in summary_rows:
        ws1.append([k, v])
        r_idx = ws1.max_row
        c1, c2 = ws1.cell(row=r_idx, column=1), ws1.cell(row=r_idx, column=2)
        c1.font = _FONT_BOLD if "Tổng số" in k or "Thời điểm" in k else _FONT_BODY
        c2.font = _FONT_BOLD if "Tổng số" in k or "Thời điểm" in k else _FONT_BODY
        c1.border = _CELL_BORDER
        c2.border = _CELL_BORDER
        if "Tổng số" in k:
            c1.fill = _SUB_FILL
            c2.fill = _SUB_FILL
        c2.alignment = Alignment(horizontal="right" if isinstance(v, int) else "left", vertical="center")

    ws1.column_dimensions["A"].width = 48
    ws1.column_dimensions["B"].width = 34

    # ---------------- Sheet 2: Tai_khoan_bo_sung_Email ----------------
    ws2 = wb.create_sheet(title="Tai_khoan_bo_sung_Email")
    ws2["A1"] = "DANH SÁCH TÀI KHOẢN ĐÃ BỔ SUNG EMAIL & THỜI HẠN PRO TẠI THỜI ĐIỂM XUẤT"
    ws2["A1"].font = _FONT_TITLE
    ws2["A2"] = f"Tính đến: {now_s} (UTC+7) · Tổng số tài khoản: {len(selected)}"
    ws2["A2"].font = _FONT_META

    headers2 = [
        "STT",
        "Mã Key",
        "Tên khách hàng",
        "Email",
        "Xác minh OTP",
    ]
    if include_passwords:
        headers2.append("Mật khẩu chuẩn LPS")
    headers2.extend(
        [
            "Thời điểm bổ sung Email",
            "Nguồn key",
            "Phần mềm",
            "Bản nền",
            "Hạn bản nền",
            "Trạng thái Pro (tại ngày xuất)",
            "Gói Pro gốc",
            "Ngày hết hạn Pro",
            "Số ngày Pro còn lại (tại ngày xuất)",
            "Mốc hạ cấp Pro",
            "Gói đồng bộ LPS",
            "Trạng thái đồng bộ LPS",
            "LPS User ID",
            "LPS License ID",
            "LPS hwidHash",
            "Tên thiết bị",
            "Hoạt động cuối",
            "Ghi chú",
        ]
    )

    ws2.append([])
    ws2.append(headers2)
    _style_header_row(ws2, 4, len(headers2))
    pro_days_col = headers2.index("Số ngày Pro còn lại (tại ngày xuất)") + 1

    for idx, (r, ent) in enumerate(selected, start=1):
        pro_rem_val, pro_status_lbl = _format_pro_remaining_cell(ent)
        src = str(r.get("source_type") or "LEGACY_IMPORT")
        row_vals: list[Any] = [
            idx,
            r.get("license_key") or "",
            r.get("customer_name") or "",
            (r.get("email") or "").strip(),
            "Đã xác minh" if r.get("email_verified") else "Chưa xác minh",
        ]
        if include_passwords:
            row_vals.append(r.get("password_plaintext") or "")
        row_vals.extend(
            [
                r.get("profile_updated_at") or r.get("updated_at") or "",
                SOURCE_LABELS.get(src, src),
                r.get("software_type") or "Cubase PR",
                "Vĩnh viễn" if ent["base_perpetual"] else (r.get("duration") or ""),
                "Vĩnh viễn" if ent["base_perpetual"] else (r.get("expires_at") or ""),
                pro_status_lbl,
                r.get("pro_duration") or ("Không có" if not r.get("is_pro") else ""),
                "Vĩnh viễn" if ent["is_pro_perpetual"] else (r.get("pro_expires_at") or ""),
                pro_rem_val,
                ent["pro_downgrade_at"] or r.get("pro_downgrade_at") or "",
                r.get("lps_tier") or ent["lps_tier"],
                SYNC_LABELS.get(r.get("lps_sync_status") or "", r.get("lps_sync_status") or ""),
                r.get("lps_user_id") or "",
                r.get("lps_license_id") or "",
                r.get("lps_hwid_hash") or "",
                r.get("lps_device_name") or "",
                r.get("last_seen_at") or "",
                r.get("notes") or "",
            ]
        )
        ws2.append(row_vals)
        r_idx = ws2.max_row
        for c_idx in range(1, len(headers2) + 1):
            cell = ws2.cell(row=r_idx, column=c_idx)
            cell.font = _FONT_BODY
            cell.border = _CELL_BORDER
            if c_idx in (1, 5, pro_days_col):
                cell.alignment = Alignment(horizontal="center", vertical="center")

        p_cell = ws2.cell(row=r_idx, column=pro_days_col)
        if ent["pro_status"] == "EXPIRED":
            p_cell.fill = _DANGER_FILL
        elif ent["pro_status"] == "ACTIVE" and isinstance(pro_rem_val, int) and pro_rem_val <= 30:
            p_cell.fill = _WARN_FILL
        elif ent["pro_status"] in ("ACTIVE", "PERPETUAL"):
            p_cell.fill = _OK_FILL

    ws2.freeze_panes = "A5"
    ws2.auto_filter.ref = f"A4:{get_column_letter(len(headers2))}{max(4, ws2.max_row)}"
    _autofit_columns(ws2)

    buf = io.BytesIO()
    wb.save(buf)
    summary = {
        "exported_at": now_s,
        "total_exported": len(selected),
        "verified_count": verified_count,
        "pro_counts": pro_counts,
        "include_passwords": include_passwords,
    }
    return buf.getvalue(), summary
