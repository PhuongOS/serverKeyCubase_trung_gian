# -*- coding: utf-8 -*-
"""Logic thuần về bản quyền, tính ngày Pro còn lại (UTC+7), mã hóa XOR và chuẩn hóa thiết bị LPS."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import string
from datetime import datetime, timedelta
from typing import Any

from flask import make_response, request

from .config import (
    DEFAULT_LPS_REGISTRATION_POLICY,
    DT_FMT,
    DURATION_DAYS,
    LPS_HARDWARE_INFO_KEYS,
    PERPETUAL_YEAR_THRESHOLD,
    PREFIX_TO_SOFTWARE,
    SUPPORTED_PRODUCTS,
    TARGET_KEY_PREFIX,
    TARGET_SOFTWARE_TYPE,
    VALID_LPS_REG_SCOPES,
    VN_TZ,
    XOR_KEY,
)

try:
    from unidecode import unidecode
except ImportError:  # pragma: no cover - fallback khi chưa cài unidecode
    def unidecode(text: str) -> str:
        return text


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
KEY_RE = re.compile(r"^[A-Z0-9-]{4,64}$")
LPS_MIN_PASSWORD_LEN = 8
VINH_VIEN = "VINH_VIEN"


def now_vn() -> datetime:
    return datetime.now(VN_TZ)


def fmt_vn(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=VN_TZ)
    else:
        dt = dt.astimezone(VN_TZ)
    return dt.strftime(DT_FMT)


def parse_vn_datetime(value: Any) -> datetime | None:
    """Đọc chuỗi ngày giờ (UTC+7 mặc định hoặc ISO 8601) -> datetime có tzinfo UTC+7."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(VN_TZ) if value.tzinfo else value.replace(tzinfo=VN_TZ)
    text = str(value).strip()
    if not text or text == "Vĩnh viễn":
        return None
    iso_text = (text[:-1] + "+00:00") if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso_text)
        return dt.astimezone(VN_TZ) if dt.tzinfo else dt.replace(tzinfo=VN_TZ)
    except ValueError:
        pass
    for fmt in (DT_FMT, "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=VN_TZ)
        except ValueError:
            continue
    return None


def is_perpetual_dt(dt: datetime | None) -> bool:
    return dt is not None and dt.year >= PERPETUAL_YEAR_THRESHOLD


def normalize_key(key: Any) -> str:
    return str(key or "").strip().upper()


def normalize_email(email: Any) -> str:
    return str(email or "").strip().lower()


def is_valid_email(email: str) -> bool:
    return bool(email) and len(email) <= 254 and bool(EMAIL_RE.match(email))


def validate_lps_password(password: Any) -> str | None:
    """Kiểm tra mật khẩu đạt chuẩn LPS Center (SignUpRequestDto: tối thiểu 8 ký tự). Trả lỗi hoặc None."""
    if not isinstance(password, str) or len(password) < LPS_MIN_PASSWORD_LEN:
        return f"Mật khẩu chuẩn LPS phải có ít nhất {LPS_MIN_PASSWORD_LEN} ký tự"
    if len(password) > 128:
        return "Mật khẩu tối đa 128 ký tự"
    return None


def normalize_device_id(value: Any) -> str:
    return str(value or "").strip().upper().replace(" ", "").replace("-", "")


def device_ids_match(stored: Any, incoming: Any) -> bool:
    a, b = normalize_device_id(stored), normalize_device_id(incoming)
    return bool(a and b) and hmac.compare_digest(a, b)


def compute_lps_hwid_hash(motherboard_uuid: str, cpu_id: str, primary_disk_serial: str) -> str:
    """Công thức chuẩn Swagger LPS Center: SHA256(motherboardUuid + cpuId + primaryDiskSerial)."""
    raw = f"{(motherboard_uuid or '').strip()}{(cpu_id or '').strip()}{(primary_disk_serial or '').strip()}"
    if not raw:
        return ""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def detect_software_from_key(key: Any) -> str | None:
    norm = normalize_key(key)
    for prefix, sw in PREFIX_TO_SOFTWARE.items():
        if norm.startswith(prefix) and len(norm) > len(prefix):
            return sw
    return None


def validate_key_prefix_for_software(key: Any, software_type: str) -> bool:
    prefix = SUPPORTED_PRODUCTS.get(str(software_type or "").strip())
    if not prefix:
        return False
    norm = normalize_key(key)
    return norm.startswith(prefix) and len(norm) > len(prefix)


def generate_license_key(software_type: str = TARGET_SOFTWARE_TYPE, length: int = 16) -> str:
    prefix = SUPPORTED_PRODUCTS.get(str(software_type or "").strip(), TARGET_KEY_PREFIX)
    alphabet = string.ascii_uppercase + string.digits
    body = "".join(secrets.choice(alphabet) for _ in range(length))
    return f"{prefix}{body}"


def generate_cbpr_key(length: int = 16) -> str:
    return generate_license_key(TARGET_SOFTWARE_TYPE, length=length)


def calculate_base_expiry_from_duration(duration: str | None, start: datetime) -> tuple[datetime | None, bool]:
    days = DURATION_DAYS.get(str(duration or "").strip())
    if days is None:
        return None, False
    if days >= 36500:
        return start + timedelta(days=36500), True
    return start + timedelta(days=days), False


def compute_pro_days_remaining(
    is_pro: bool,
    pro_expires_at: Any,
    pro_duration: str | None = None,
    is_pro_perpetual_flag: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Tính trạng thái Pro động theo ngày lịch Việt Nam (UTC+7), khớp 100% `license_thuan.py` của app."""
    now = now or now_vn()
    if not is_pro:
        return {
            "is_pro_active": False,
            "is_pro_perpetual": False,
            "pro_expires_dt": None,
            "pro_days_remaining": 0,
            "pro_status": "NONE",
        }
    pe_str = str(pro_expires_at or "").strip()
    if is_pro_perpetual_flag or not pe_str or pe_str == "Vĩnh viễn" or str(pro_duration or "").strip() == "Vĩnh viễn":
        return {
            "is_pro_active": True,
            "is_pro_perpetual": True,
            "pro_expires_dt": None,
            "pro_days_remaining": None,
            "pro_status": "PERPETUAL",
        }
    dt = parse_vn_datetime(pe_str)
    if dt is None:
        return {
            "is_pro_active": False,
            "is_pro_perpetual": False,
            "pro_expires_dt": None,
            "pro_days_remaining": 0,
            "pro_status": "INVALID_DATE",
        }
    if is_perpetual_dt(dt):
        return {
            "is_pro_active": True,
            "is_pro_perpetual": True,
            "pro_expires_dt": dt,
            "pro_days_remaining": None,
            "pro_status": "PERPETUAL",
        }
    if now >= dt:
        return {
            "is_pro_active": False,
            "is_pro_perpetual": False,
            "pro_expires_dt": dt,
            "pro_days_remaining": 0,
            "pro_status": "EXPIRED",
        }
    days = max(0, (dt.date() - now.date()).days)
    return {
        "is_pro_active": True,
        "is_pro_perpetual": False,
        "pro_expires_dt": dt,
        "pro_days_remaining": days,
        "pro_status": "ACTIVE",
    }


def evaluate_entitlement(rec: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """Tính quyền tổng hợp cho 1 bản ghi license (tương thích 100% quyen() của chuyen_doi.py)."""
    now = now or now_vn()
    base_dt: datetime | None = None
    base_perpetual = bool(rec.get("is_base_perpetual"))
    warning = ""

    expires_raw = rec.get("expires_at")
    activated_raw = rec.get("activated_at")
    duration = rec.get("duration")

    if expires_raw:
        parsed = parse_vn_datetime(expires_raw)
        if parsed is None:
            return {
                "base_valid": False,
                "base_expired": False,
                "base_perpetual": False,
                "base_expires_dt": None,
                "lps_action": "DUYET",
                "lps_tier": "BASIC",
                "pro_downgrade_at": None,
                "warning": f"expires_at sai định dạng: {expires_raw}",
                **compute_pro_days_remaining(False, None, now=now),
            }
        base_dt = parsed
        if is_perpetual_dt(parsed):
            base_perpetual = True
    elif activated_raw and duration in DURATION_DAYS:
        act_dt = parse_vn_datetime(activated_raw)
        if act_dt is not None:
            base_dt, base_perpetual = calculate_base_expiry_from_duration(duration, act_dt)
    elif not rec.get("activated") and duration in DURATION_DAYS:
        d = DURATION_DAYS[duration]
        if d >= 36500:
            base_perpetual = True
            base_dt = None
        else:
            base_dt = now + timedelta(days=d)
    elif base_perpetual:
        base_dt = None
    else:
        warning = "Không xác định được hạn bản nền"
        return {
            "base_valid": False,
            "base_expired": False,
            "base_perpetual": False,
            "base_expires_dt": None,
            "lps_action": "DUYET",
            "lps_tier": "BASIC",
            "pro_downgrade_at": None,
            "warning": warning,
            **compute_pro_days_remaining(False, None, now=now),
        }

    base_expired = (not base_perpetual) and (base_dt is not None) and (now >= base_dt)
    pro_eval = compute_pro_days_remaining(
        is_pro=bool(rec.get("is_pro")),
        pro_expires_at=rec.get("pro_expires_at"),
        pro_duration=rec.get("pro_duration"),
        is_pro_perpetual_flag=bool(rec.get("is_pro_perpetual")),
        now=now,
    )

    if base_expired:
        lps_action = "BO"
        lps_tier = "BASIC"
        pro_downgrade_at = None
        warning = "Bản nền đã hết hạn"
    elif pro_eval["pro_status"] == "INVALID_DATE":
        lps_action = "DUYET"
        lps_tier = "BASIC"
        pro_downgrade_at = None
        warning = f"pro_expires_at sai định dạng: {rec.get('pro_expires_at')}"
    else:
        lps_action = "CAP"
        lps_tier = "PRO" if pro_eval["is_pro_active"] else "BASIC"
        pro_downgrade_at = None
        if lps_tier == "PRO" and not pro_eval["is_pro_perpetual"] and pro_eval["pro_expires_dt"] is not None:
            if base_perpetual or (base_dt is not None and pro_eval["pro_expires_dt"] < base_dt):
                pro_downgrade_at = pro_eval["pro_expires_dt"].isoformat()

    return {
        "base_valid": not base_expired,
        "base_expired": base_expired,
        "base_perpetual": base_perpetual,
        "base_expires_dt": base_dt,
        "lps_action": lps_action,
        "lps_tier": lps_tier,
        "pro_downgrade_at": pro_downgrade_at,
        "warning": warning,
        **pro_eval,
    }


def sanitize_lps_device_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Trích xuất và chuẩn hóa thông tin thiết bị chuẩn LPS Center từ payload app gửi lên.

    Hỗ trợ nhận cả dạng lồng `payload["lps_device"]` lẫn trường top-level (`hwidHash`, `fingerprint`, `hardwareInfo`).
    """
    if not isinstance(payload, dict):
        return {}
    src = payload.get("lps_device") if isinstance(payload.get("lps_device"), dict) else payload

    fingerprint = str(src.get("fingerprint") or src.get("lps_fingerprint") or "").strip()
    hwid_hash = str(src.get("hwidHash") or src.get("lps_hwid_hash") or "").strip()
    motherboard_uuid = str(src.get("motherboardUuid") or src.get("lps_motherboard_uuid") or "").strip()
    device_name = str(src.get("deviceName") or src.get("name") or src.get("lps_device_name") or "").strip()
    platform = str(src.get("platform") or src.get("lps_platform") or "").strip()
    arch = str(src.get("arch") or src.get("lps_arch") or "").strip()
    app_version = str(src.get("currentVersion") or src.get("app_version") or payload.get("app_version") or "").strip()

    is_vm_raw = src.get("isVirtualMachine")
    if is_vm_raw is None:
        is_vm_raw = src.get("lps_is_vm")
    is_vm = None if is_vm_raw is None else (1 if bool(is_vm_raw) else 0)
    vm_vendor = str(src.get("vmVendor") or src.get("lps_vm_vendor") or "").strip()

    raw_hw = src.get("hardwareInfo") if isinstance(src.get("hardwareInfo"), dict) else None
    hw_clean: dict[str, str] = {}
    if raw_hw:
        for k in LPS_HARDWARE_INFO_KEYS:
            if k in raw_hw and raw_hw[k] is not None:
                hw_clean[k] = str(raw_hw[k]).strip()

    # Nếu chưa có hwidHash nhưng client gửi motherboardUuid + cpuId + diskSerial thì tự tính chuẩn LPS
    if not hwid_hash and motherboard_uuid:
        cpu_id = str(src.get("cpuId") or "").strip()
        disk_serial = str(src.get("diskSerial") or hw_clean.get("diskSerial") or "").strip()
        if cpu_id or disk_serial:
            hwid_hash = compute_lps_hwid_hash(motherboard_uuid, cpu_id, disk_serial)

    out: dict[str, Any] = {}
    if fingerprint:
        out["lps_fingerprint"] = fingerprint
    if hwid_hash:
        out["lps_hwid_hash"] = hwid_hash
    if hw_clean:
        out["lps_hardware_info_json"] = json.dumps(hw_clean, ensure_ascii=False)
    if motherboard_uuid:
        out["lps_motherboard_uuid"] = motherboard_uuid
    if device_name:
        out["lps_device_name"] = device_name
    elif hw_clean.get("hostname"):
        out["lps_device_name"] = hw_clean["hostname"]
    if platform:
        out["lps_platform"] = platform
    if arch:
        out["lps_arch"] = arch
    if is_vm is not None:
        out["lps_is_vm"] = is_vm
    if vm_vendor:
        out["lps_vm_vendor"] = vm_vendor
    if app_version:
        out["last_app_version"] = app_version
    return out


def normalize_lps_registration_policy(policy: dict[str, Any] | None) -> dict[str, Any]:
    """Chuẩn hóa chính sách bật/tắt & phạm vi Form đăng ký LPS Center (tương thích ngược tuyệt đối)."""
    raw = policy if isinstance(policy, dict) else {}
    explicit_scope = str(raw.get("target_scope") or "").strip().upper()
    if explicit_scope in VALID_LPS_REG_SCOPES:
        scope = "OFF" if (raw.get("enabled") is False and explicit_scope != "OFF") else explicit_scope
    elif "enabled" in raw:
        scope = "ALL" if bool(raw["enabled"]) else "OFF"
    else:
        scope = str(DEFAULT_LPS_REGISTRATION_POLICY.get("target_scope", "ALL"))

    out = {**DEFAULT_LPS_REGISTRATION_POLICY, **raw}
    out["target_scope"] = scope
    out["enabled"] = scope != "OFF"
    return out


def get_license_reg_rule(row: dict[str, Any]) -> str:
    """Trả về quy tắc áp dụng Form đăng ký LPS của 1 key: 'exempt' | 'require' | 'default'."""
    if row.get("skip_lps_registration"):
        return "exempt"
    if row.get("require_lps_registration"):
        return "require"
    return "default"


def build_lps_registration_signal(
    row: dict[str, Any],
    policy: dict[str, Any] | None = None,
    live_check: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Tính tín hiệu điều khiển việc App LiveVocal có mở Form đăng ký tài khoản LPS Center hay không."""
    pol = normalize_lps_registration_policy(policy)
    scope = pol["target_scope"]
    feature_enabled = scope != "OFF"
    key_exempt = bool(row.get("skip_lps_registration"))
    key_required = bool(row.get("require_lps_registration")) and not key_exempt
    rule = "exempt" if key_exempt else ("require" if key_required else "default")
    require_verified = bool(pol.get("require_verified_on_lps", True))

    has_email = bool(row.get("email"))
    email_verified = bool(row.get("email_verified"))
    has_lps_user = bool(row.get("lps_user_id"))
    sync_status = row.get("lps_sync_status") or "PENDING_EMAIL"
    lps_synced = sync_status in ("SYNCED", "DOWNGRADED")

    has_lps_account = (
        lps_synced
        or ((has_lps_user or has_email) and (email_verified or not require_verified))
    )
    if not feature_enabled or key_exempt or has_lps_account:
        show_form = False
    elif scope == "ALL":
        show_form = True
    elif scope == "SELECTED":
        show_form = key_required
    else:
        show_form = False

    return {
        "feature_enabled": feature_enabled,
        "target_scope": scope,
        "targeted": key_required,
        "rule": rule,
        "show_form": show_form,
        "exempt": key_exempt,
        "prompt_mode": str(pol.get("prompt_mode") or "mandatory"),
        "has_lps_account": has_lps_account,
        "email": row.get("email"),
        "email_verified": email_verified,
        "lps_user_id": row.get("lps_user_id"),
        "message": str(pol.get("custom_message") or DEFAULT_LPS_REGISTRATION_POLICY["custom_message"]),
        "checked_live": bool(live_check and live_check.get("checked")),
    }


def build_migration_signal(
    row: dict[str, Any],
    policy: dict[str, Any] | None = None,
    live_check: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Tạo khối `migration` trả kèm trong /verify_license & /activate_license (đồng bộ với công tắc bật/tắt)."""
    reg = build_lps_registration_signal(row, policy=policy, live_check=live_check)
    has_email = bool(row.get("email"))
    has_lps_hwid = bool(row.get("lps_hwid_hash"))
    has_lps_fp = bool(row.get("lps_fingerprint"))
    has_lps_hwinfo = bool(row.get("lps_hardware_info_json"))
    sync_status = row.get("lps_sync_status") or "PENDING_EMAIL"
    lps_synced = sync_status in ("SYNCED", "DOWNGRADED")

    missing = []
    if not has_email:
        missing.append("email")
    if not has_lps_hwid:
        missing.append("lps_hwid_hash")
    if not has_lps_hwinfo:
        missing.append("lps_hardware_info")

    return {
        "require_email": reg["show_form"],
        "feature_enabled": reg["feature_enabled"],
        "target_scope": reg["target_scope"],
        "targeted": reg["targeted"],
        "prompt_mode": reg["prompt_mode"],
        "has_lps_account": reg["has_lps_account"],
        "require_lps_device": not (has_lps_hwid or has_lps_fp),
        "has_email": has_email,
        "email": row.get("email"),
        "email_verified": bool(row.get("email_verified")),
        "lps_synced": lps_synced,
        "lps_sync_status": sync_status,
        "missing_fields": missing,
    }


def _strip_accents_in_messages(data: Any) -> Any:
    if isinstance(data, dict):
        return {
            k: (unidecode(v) if k == "message" and isinstance(v, str) else _strip_accents_in_messages(v))
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [_strip_accents_in_messages(i) for i in data]
    return data


def xor_encrypt(text: str, key: str = XOR_KEY) -> str:
    data_bytes = text.encode("utf-8")
    key_bytes = key.encode("utf-8")
    encrypted = bytes(b ^ key_bytes[i % len(key_bytes)] for i, b in enumerate(data_bytes))
    return base64.b64encode(encrypted).decode("utf-8")


def xor_decrypt(encoded: str, key: str = XOR_KEY) -> str:
    encrypted = base64.b64decode(encoded)
    key_bytes = key.encode("utf-8")
    decrypted = bytes(b ^ key_bytes[i % len(key_bytes)] for i, b in enumerate(encrypted))
    return decrypted.decode("utf-8")


def legacy_response(payload: dict[str, Any], status: int = 200):
    """Trả về XOR (tương thích tuyệt đối app cũ) hoặc JSON thuần nếu client gửi `X-Plain-Json: 1`."""
    want_plain = (
        request.headers.get("X-Plain-Json") == "1"
        or request.args.get("plain") == "1"
    )
    if want_plain:
        resp = make_response(json.dumps(payload, ensure_ascii=False), status)
        resp.headers["Content-Type"] = "application/json; charset=utf-8"
        return resp
    cleaned = _strip_accents_in_messages(payload)
    encoded = xor_encrypt(json.dumps(cleaned, ensure_ascii=False))
    resp = make_response(encoded, status)
    resp.headers["Content-Type"] = "text/plain; charset=utf-8"
    return resp
