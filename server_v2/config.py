# -*- coding: utf-8 -*-
"""Cấu hình trung tâm cho sever-cubase v2."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from datetime import timedelta, timezone

VN_TZ = timezone(timedelta(hours=7))
DT_FMT = "%Y-%m-%d %H:%M:%S"

TARGET_SOFTWARE_TYPE = "Cubase PR"
TARGET_KEY_PREFIX = "CBPR-"
STUDIO_ONE_SOFTWARE_TYPE = "Studio One Pro"
STUDIO_ONE_KEY_PREFIX = "SOPR-"
SUPPORTED_PRODUCTS = {
    TARGET_SOFTWARE_TYPE: TARGET_KEY_PREFIX,
    STUDIO_ONE_SOFTWARE_TYPE: STUDIO_ONE_KEY_PREFIX,
}
PREFIX_TO_SOFTWARE = {prefix: sw for sw, prefix in SUPPORTED_PRODUCTS.items()}
PERPETUAL_YEAR_THRESHOLD = 2100
XOR_KEY = "plskey@lamphatstudio"

DURATION_DAYS = {
    "7 ngày": 7,
    "1 tháng": 30,
    "3 tháng": 90,
    "6 tháng": 180,
    "1 năm": 365,
    "Vĩnh viễn": 36500,
}

# 8 khóa phần cứng chuẩn LPS Center (RegisterDeviceRequestDto / contract §XII.4)
LPS_HARDWARE_INFO_KEYS = (
    "cpuModel",
    "cpuCores",
    "ramTotal",
    "gpuModel",
    "diskSerial",
    "macAddress",
    "hostname",
    "osBuild",
)

# Mặc định đo trên LPS Admin 01/11/2026 cho Cubase PR (= lps-livevocal)
DEFAULT_LPS_ADMIN_URL = "https://admin.teamlps.io.vn"
DEFAULT_LPS_API_URL = "https://api.teamlps.io.vn"
DEFAULT_LPS_CUBASE_MAPPING = {
    "listing_id": "e8a90f5a-8863-4fcf-8a34-a24680159063",
    "software_child_id": "",
    "basic_tier_id": "4353cf3f-a06b-43b0-b456-e96efec58d6d",
    "pro_tier_id": "25798913-814b-4ee8-b3c9-5ec31c4917ce",
}

DEFAULT_LPS_STUDIO_ONE_MAPPING = {
    "listing_id": "",
    "software_child_id": "",
    "basic_tier_id": "",
    "pro_tier_id": "",
}

VALID_LPS_REG_SCOPES = ("OFF", "SELECTED", "ALL")

DEFAULT_LPS_REGISTRATION_POLICY = {
    "enabled": True,
    "target_scope": "ALL",
    "require_verified_on_lps": True,
    "check_lps_live_on_verify": True,
    "lps_check_cache_minutes": 10,
    "prompt_mode": "mandatory",
    "custom_message": "Vui lòng đăng ký tài khoản LPS Center để tiếp tục sử dụng.",
}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class ServerConfig:
    data_dir: str = field(default_factory=lambda: os.getenv("DATA_DIR", os.path.join(os.getcwd(), "data_v2")))
    db_path: str = ""
    backup_dir: str = ""
    secret_key: str = field(default_factory=lambda: os.getenv("SECRET_KEY", ""))
    admin_username: str = field(default_factory=lambda: os.getenv("ADMIN_USERNAME", "admin"))
    admin_password: str = field(default_factory=lambda: os.getenv("ADMIN_PASSWORD", ""))
    cookie_secure: bool = field(default_factory=lambda: _env_bool("COOKIE_SECURE", False))
    lps_admin_url: str = field(default_factory=lambda: os.getenv("LPS_ADMIN_URL", DEFAULT_LPS_ADMIN_URL).rstrip("/"))
    lps_api_url: str = field(default_factory=lambda: os.getenv("LPS_API_URL", DEFAULT_LPS_API_URL).rstrip("/"))
    lps_staff_email: str = field(default_factory=lambda: os.getenv("LPS_STAFF_EMAIL", "").strip())
    lps_staff_password: str = field(default_factory=lambda: os.getenv("LPS_STAFF_PASSWORD", ""))
    backup_hour_vn: int = field(default_factory=lambda: int(os.getenv("BACKUP_HOUR_VN", "3")))
    backup_retention_days: int = field(default_factory=lambda: int(os.getenv("BACKUP_RETENTION_DAYS", "30")))
    backup_include_passwords: bool = field(default_factory=lambda: _env_bool("BACKUP_INCLUDE_PASSWORDS", False))
    enable_scheduler: bool = field(default_factory=lambda: _env_bool("ENABLE_SCHEDULER", True))
    max_content_length: int = 32 * 1024 * 1024  # 32 MB cho upload file JSON backup lớn
    generated_admin_password: str = ""

    def __post_init__(self) -> None:
        os.makedirs(self.data_dir, exist_ok=True)
        if not self.db_path:
            self.db_path = os.path.join(self.data_dir, "server_v2.db")
        if not self.backup_dir:
            self.backup_dir = os.path.join(self.data_dir, "backups")
        os.makedirs(self.backup_dir, exist_ok=True)
        if not self.secret_key:
            secret_file = os.path.join(self.data_dir, ".secret_key")
            if os.path.exists(secret_file):
                with open(secret_file, "r", encoding="utf-8") as f:
                    self.secret_key = f.read().strip()
            if not self.secret_key:
                self.secret_key = secrets.token_hex(32)
                try:
                    with open(secret_file, "w", encoding="utf-8") as f:
                        f.write(self.secret_key)
                except OSError:
                    pass
