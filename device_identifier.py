"""
Device Identifier - Quản lý việc xác định thiết bị duy nhất (Version 2.0 - Stable HWID)

Sử dụng công thức ổn định:
- CPU_ID (Win32_Processor.ProcessorId) 
- MB_SN (Win32_BaseBoard.SerialNumber fallback Win32_BIOS.SerialNumber)
- MB_UUID (Win32_ComputerSystemProduct.UUID)
- TPM_EK (Tuỳ chọn nếu có)

HWID = HMAC-SHA256(APP_SECRET, CPU+MB+UUID+TPM) -> HW1-<BASE32>

Persistent HWID Caching:
- Lưu vào nhiều nơi: ổ D:\\, Registry, %APPDATA%
- Tự động load lại nếu đã có, chỉ tạo mới khi cần
"""

import os
import stat
import hmac
import hashlib
import base64
import subprocess
import logging
import json
import platform
import socket
import ctypes
import winreg
from pathlib import Path
from datetime import datetime

# Constants
PLACEHOLDER_VALUES = {
    '', 'To Be Filled By O.E.M.', 'Default string', 'Not Available', 
    'Not Specified', 'TBD', 'System Serial Number', 'System Product Name',
    'None', 'Unknown', '0', 'N/A', 'Not Set'
}

# Windows API constants
IOCTL_STORAGE_DEVICE_PROPERTY = 0x2D1400
STORAGE_DEVICE_DESCRIPTOR_SIZE = 10240

# Thiết lập logging
logger = logging.getLogger(__name__)
handler = logging.StreamHandler()
formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
handler.setFormatter(formatter)
logger.addHandler(handler)
logger.setLevel(logging.INFO)

# Constants
APP_SECRET = os.environ.get("APP_SECRET", "LAMPHAT_STUDIO_HWID_V2").encode()

BAD_VALUES = {
    "", "UNKNOWN", "NONE", "TO BE FILLED BY O.E.M.", "DEFAULT STRING", 
    "0", "00000000", "System Serial Number", "System Product Name",
    "Not Specified", "Not Available", "FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF"
}

# Utility Functions
def _hidden_run(args, shell=False, timeout=15):
    """Run subprocess without showing a console window on Windows.
    Returns CompletedProcess with stdout/stderr captured as text.
    """
    startupinfo = None
    creationflags = 0
    if os.name == 'nt':
        try:
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0  # SW_HIDE
        except Exception:
            startupinfo = None
        try:
            creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        except Exception:
            creationflags = 0
    return subprocess.run(
        args,
        shell=shell,
        capture_output=True,
        text=True,
        timeout=timeout,
        startupinfo=startupinfo,
        creationflags=creationflags,
    )
def sanitize_hardware_string(x):
    """Chuẩn hoá chuỗi phần cứng: strip, uppercase, loại bỏ rác"""
    return x.strip().upper() if x else ""

def is_valid_hardware_string(x):
    """Kiểm tra chuỗi phần cứng có hợp lệ không"""
    x = sanitize_hardware_string(x)
    if not x or x in BAD_VALUES:
        return False
    # Loại bỏ chuỗi toàn số 0
    if set(x) <= {"0"}:
        return False
    return True

def run_command(cmd):
    """Chạy lệnh shell an toàn"""
    try:
        return _hidden_run(cmd, shell=True, timeout=10).stdout.strip()
    except Exception as e:
        logger.debug(f"Command failed: {cmd}, Error: {e}")
        return ""

def run_powershell_cim(ps_command):
    """Chạy lệnh PowerShell CIM an toàn"""
    try:
        cmd = f'powershell -NoProfile -WindowStyle Hidden -Command "{ps_command} 2>$null"'
        result = run_command(cmd)
        return sanitize_hardware_string(result)
    except Exception as e:
        logger.debug(f"PowerShell CIM failed: {ps_command}, Error: {e}")
        return ""

def run_wmic_fallback(wmic_query, field):
    """Fallback sử dụng WMIC khi PowerShell thất bại"""
    try:
        output = run_command(f"wmic {wmic_query} get {field} /value")
        for line in output.splitlines():
            if f"{field}=" in line:
                value = sanitize_hardware_string(line.split("=", 1)[1])
                if is_valid_hardware_string(value):
                    return value
    except Exception as e:
        logger.debug(f"WMIC failed: {wmic_query}, Error: {e}")
    return ""

# Core Hardware Identification Functions
def get_cpu_id():
    """Lấy CPU ProcessorId (ưu tiên CIM, fallback WMIC)"""
    # Thử PowerShell CIM trước
    cpu_id = run_powershell_cim("(Get-CimInstance Win32_Processor | Select -First 1 -Expand ProcessorId)")
    if is_valid_hardware_string(cpu_id):
        logger.info(f"CPU ID from CIM: {cpu_id}")
        return cpu_id
    
    # Fallback WMIC
    cpu_id = run_wmic_fallback("cpu", "ProcessorId")
    if is_valid_hardware_string(cpu_id):
        logger.info(f"CPU ID from WMIC: {cpu_id}")
        return cpu_id
    
    logger.warning("Could not get CPU ID")
    return ""

def get_motherboard_serial():
    """Lấy Motherboard Serial (ưu tiên BaseBoard, fallback BIOS)"""
    # Thử BaseBoard SerialNumber trước
    mb_sn = run_powershell_cim("(Get-CimInstance Win32_BaseBoard | Select -First 1 -Expand SerialNumber)")
    if is_valid_hardware_string(mb_sn):
        logger.info(f"Motherboard SN from BaseBoard: {mb_sn}")
        return mb_sn
    
    # Fallback BIOS SerialNumber
    mb_sn = run_powershell_cim("(Get-CimInstance Win32_BIOS | Select -First 1 -Expand SerialNumber)")
    if is_valid_hardware_string(mb_sn):
        logger.info(f"Motherboard SN from BIOS: {mb_sn}")
        return mb_sn
    
    # Fallback WMIC BaseBoard
    mb_sn = run_wmic_fallback("baseboard", "SerialNumber")
    if is_valid_hardware_string(mb_sn):
        logger.info(f"Motherboard SN from WMIC BaseBoard: {mb_sn}")
        return mb_sn
    
    # Fallback WMIC BIOS
    mb_sn = run_wmic_fallback("bios", "SerialNumber")
    if is_valid_hardware_string(mb_sn):
        logger.info(f"Motherboard SN from WMIC BIOS: {mb_sn}")
        return mb_sn
    
    logger.warning("Could not get Motherboard Serial")
    return ""

def get_system_uuid():
    """Lấy System UUID (Win32_ComputerSystemProduct.UUID)"""
    # Thử PowerShell CIM trước
    uuid = run_powershell_cim("(Get-CimInstance Win32_ComputerSystemProduct | Select -First 1 -Expand UUID)")
    if is_valid_hardware_string(uuid):
        logger.info(f"System UUID from CIM: {uuid}")
        return uuid
    
    # Fallback WMIC
    uuid = run_wmic_fallback("csproduct", "UUID")
    if is_valid_hardware_string(uuid):
        logger.info(f"System UUID from WMIC: {uuid}")
        return uuid
    
    logger.warning("Could not get System UUID")
    return ""

def get_tpm_endorsement_key_hash():
    """Lấy TPM Endorsement Key hash (tuỳ chọn)"""
    try:
        # Kiểm tra xem có TPM cmdlet không
        check_cmd = "(Get-Command Get-TpmEndorsementKeyInfo -ErrorAction SilentlyContinue) | Select -Expand Name"
        if "Get-TpmEndorsementKeyInfo" not in run_powershell_cim(check_cmd):
            logger.debug("TPM cmdlet not available")
            return ""
        
        # Lấy TPM EK info
        ek_info = run_powershell_cim("(Get-TpmEndorsementKeyInfo -Hash 'Sha256' -ErrorAction SilentlyContinue) | ConvertTo-Json")
        if ek_info and len(ek_info) > 20:  # JSON hợp lệ
            # Hash chuỗi JSON để đại diện EK (ổn định khi EK không đổi)
            tmp_hash = hashlib.sha1(ek_info.encode('utf-8')).hexdigest().upper()
            logger.info(f"TPM EK hash: {tmp_hash[:16]}...")
            return tmp_hash
        
    except Exception as e:
        logger.debug(f"TPM EK failed: {e}")
    
    return ""

def get_disk_serial_soft():
    """Lấy Disk Serial cho "ràng buộc mềm" (không dùng trong HWID chính)"""
    try:
        # Lấy disk serial từ WMI
        disk_sn = run_powershell_cim("(Get-CimInstance Win32_DiskDrive | Where-Object {$_.MediaType -eq 'Fixed hard disk media'} | Select -First 1 -Expand SerialNumber)")
        if is_valid_hardware_string(disk_sn):
            logger.info(f"Disk Serial (soft): {disk_sn}")
            return disk_sn
    except Exception as e:
        logger.debug(f"Disk serial failed: {e}")
    
    return ""

# HWID Generation Functions  
def base32_encode(data_bytes, take=26):
    """Base32 encode với tối ưu cho dễ đọc"""
    return base64.b32encode(data_bytes).decode().rstrip("=").replace("O", "0")[:take]

def hmac_sha256(message):
    """HMAC-SHA256 với APP_SECRET"""
    return hmac.new(APP_SECRET, message.encode("utf-8"), hashlib.sha256).digest()

def build_canonical_string(cpu_id, mb_sn, uuid, tpm_ek=""):
    """Xây dựng chuỗi canonical theo thứ tự cố định"""
    parts = []
    if cpu_id:  parts.append(f"CPU={cpu_id}")
    if mb_sn:   parts.append(f"MB={mb_sn}")
    if uuid:    parts.append(f"UUID={uuid}")
    if tmp_ek:  parts.append(f"TPM={tpm_ek}")
    return ";".join(parts)

def generate_stable_hwid():
    """
    Tạo HWID ổn định theo công thức đề xuất
    
    Returns:
        tuple: (hwid_string, metadata_dict)
    """
    try:
        # Lấy các thành phần phần cứng
        cpu_id = get_cpu_id()
        mb_sn = get_motherboard_serial()
        uuid = get_system_uuid()
        tpm_ek = get_tpm_endorsement_key_hash()
        disk_sn = get_disk_serial_soft()  # Chỉ để lưu, không dùng trong HWID
        
        logger.info(f"Hardware components - CPU: {bool(cpu_id)}, MB: {bool(mb_sn)}, UUID: {bool(uuid)}, TPM: {bool(tmp_ek)}")
        
        # Xây dựng chuỗi canonical
        canonical = build_canonical_string(cpu_id, mb_sn, uuid, tmp_ek)
        
        if not canonical:
            logger.error("No valid hardware components found for HWID generation")
            return "HW1-ERROR-NO-HARDWARE", {}
        
        # Tạo HMAC-SHA256
        version_canonical = f"v1|{canonical}"
        digest = hmac_sha256(version_canonical)
        
        # Encode Base32 với prefix
        hwid = "HW1-" + base32_encode(digest, take=24)
        
        # Metadata
        metadata = {
            "hwid": hwid,
            "version": "v1",
            "cpu_id": cpu_id,
            "mb_sn": mb_sn,
            "uuid": uuid,
            "tpm_ek": tmp_ek,
            "disk_sn": disk_sn,  # Soft binding
            "canonical": canonical,
            "generated_at": datetime.now().isoformat()
        }
        
        logger.info(f"Generated stable HWID: {hwid}")
        logger.debug(f"Canonical string: {canonical}")
        
        return hwid, metadata
        
    except Exception as e:
        logger.error(f"HWID generation failed: {e}")
        return "HW1-ERROR-GENERATION", {}

def generate_sub_hashes(cpu_id, mb_sn, uuid, tmp_ek=""):
    """
    Tạo các sub-hash để hỗ trợ matching khi thiếu một số thành phần
    
    Returns:
        dict: Các sub-hash với tên mô tả
    """
    sub_hashes = {}
    
    components = {"CPU": cpu_id, "MB": mb_sn, "UUID": uuid, "TPM": tmp_ek}
    valid_components = {k: v for k, v in components.items() if v}
    
    if len(valid_components) < 2:
        return sub_hashes
    
    # Tạo các kết hợp sub-hash
    combinations = [
        (["CPU", "MB", "UUID", "TPM"], "full"),
        (["CPU", "MB", "UUID"], "no_tpm"), 
        (["CPU", "MB"], "cpu_mb"),
        (["MB", "UUID"], "mb_uuid"),
        (["CPU", "UUID"], "cpu_uuid"),
        (["CPU"], "cpu_only"),
        (["MB"], "mb_only"),
        (["UUID"], "uuid_only")
    ]
    
    for combo, name in combinations:
        available_combo = [comp for comp in combo if comp in valid_components]
        if len(available_combo) >= 1:  # Ít nhất 1 thành phần
            combo_parts = [f"{comp}={valid_components[comp]}" for comp in available_combo]
            combo_canonical = ";".join(combo_parts)
            combo_digest = hmac_sha256(f"v1|{combo_canonical}")
            combo_hash = base32_encode(combo_digest, take=16)
            sub_hashes[name] = combo_hash
    
    return sub_hashes

# Backward Compatibility Functions
class DeviceIdentifier:
    """Quản lý việc thu thập và tạo device ID duy nhất"""
    
    def __init__(self):
        self.hostname = self.get_hostname()
        self.ip_address = self.get_ip_address()
        self._cache = {}  # Cache to prevent redundant calls
        
    def is_valid_value(self, value):
        """Kiểm tra xem giá trị có hợp lệ không (không phải placeholder)"""
        if not value or not isinstance(value, str):
            return False
        value = str(value).strip()
        return value not in PLACEHOLDER_VALUES and len(value) > 3
    
    def get_hostname(self):
        """Lấy hostname"""
        try:
            return socket.gethostname()
        except:
            return platform.node()
    
    def get_ip_address(self):
        """Lấy IP address chính"""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except:
            return "127.0.0.1"
    
    def get_bios_uuid_cim(self):
        """Lấy BIOS UUID qua CIM (ưu tiên nhất)"""
        if 'bios_uuid_cim' in self._cache:
            return self._cache['bios_uuid_cim']
            
        # Method 1: PowerShell CIM (Windows 8+)
        try:
            result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                                '(Get-CimInstance Win32_ComputerSystemProduct | Select-Object -First 1).UUID'], timeout=15)
            if result.returncode == 0:
                uuid_val = result.stdout.strip()
                if self.is_valid_value(uuid_val):
                    logger.info(f"Đã lấy BIOS UUID (PowerShell CIM): {uuid_val}")
                    self._cache['bios_uuid_cim'] = uuid_val
                    return uuid_val
        except Exception as e:
            logger.debug(f"PowerShell CIM failed: {e}")
        
        # Method 2: PowerShell WMI (Windows 7+)
        try:
            result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                                '(Get-WmiObject Win32_ComputerSystemProduct | Select-Object -First 1).UUID'], timeout=15)
            if result.returncode == 0:
                uuid_val = result.stdout.strip()
                if self.is_valid_value(uuid_val):
                    logger.info(f"Đã lấy BIOS UUID (PowerShell WMI): {uuid_val}")
                    self._cache['bios_uuid_cim'] = uuid_val
                    return uuid_val
        except Exception as e:
            logger.debug(f"PowerShell WMI failed: {e}")
        
        # Method 3: WMIC fallback (if available)
        try:
            result = _hidden_run(['wmic', 'csproduct', 'get', 'UUID', '/value'], timeout=10)
            for line in result.stdout.split('\n'):
                if line.startswith('UUID='):
                    uuid_val = line.split('=', 1)[1].strip()
                    if self.is_valid_value(uuid_val):
                        logger.info(f"Đã lấy BIOS UUID (WMIC): {uuid_val}")
                        self._cache['bios_uuid_cim'] = uuid_val
                        return uuid_val
        except Exception as e:
            logger.debug(f"WMIC UUID failed: {e}")
        
        # Method 4: Registry fallback
        try:
            result = _hidden_run(['reg', 'query', 'HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Cryptography', '/v', 'MachineGuid'], timeout=10)
            if result.returncode == 0:
                for line in result.stdout.split('\n'):
                    if 'MachineGuid' in line and 'REG_SZ' in line:
                        machine_guid = line.split('REG_SZ')[-1].strip()
                        if self.is_valid_value(machine_guid):
                            logger.info(f"Đã lấy Machine GUID (Registry): {machine_guid}")
                            self._cache['bios_uuid_cim'] = machine_guid
                            return machine_guid
        except Exception as e:
            logger.debug(f"Registry MachineGuid failed: {e}")
        
        self._cache['bios_uuid_cim'] = None
        return None
    
    def get_disk_serial_ioctl(self):
        """Lấy disk serial qua IOCTL (ưu tiên thứ 2)"""
        if 'disk_serial_ioctl' in self._cache:
            return self._cache['disk_serial_ioctl']
            
        try:
            # Mở handle tới ổ đĩa C:
            drive_handle = ctypes.windll.kernel32.CreateFileW(
                r"\\.\C:",
                0,  # Không cần quyền đọc/ghi
                3,  # FILE_SHARE_READ | FILE_SHARE_WRITE
                None,
                3,  # OPEN_EXISTING
                0,
                None
            )
            
            if drive_handle == -1:
                self._cache['disk_serial_ioctl'] = None
                return None
            
            # Tạo input buffer cho query
            input_buffer = ctypes.create_string_buffer(24)
            # Ghi property type
            ctypes.c_ulong.from_buffer(input_buffer, 0).value = IOCTL_STORAGE_DEVICE_PROPERTY
            ctypes.c_ulong.from_buffer(input_buffer, 4).value = 0  # Query type
            
            # Tạo output buffer
            output_buffer = ctypes.create_string_buffer(STORAGE_DEVICE_DESCRIPTOR_SIZE)
            bytes_returned = ctypes.c_ulong()
            
            # Gọi DeviceIoControl
            success = ctypes.windll.kernel32.DeviceIoControl(
                drive_handle,
                IOCTL_STORAGE_DEVICE_PROPERTY,
                input_buffer,
                24,
                output_buffer,
                STORAGE_DEVICE_DESCRIPTOR_SIZE,
                ctypes.byref(bytes_returned),
                None
            )
            
            ctypes.windll.kernel32.CloseHandle(drive_handle)
            
            if success and bytes_returned.value > 36:
                # Parse descriptor để lấy serial number
                serial_offset = ctypes.c_ulong.from_buffer(output_buffer, 20).value
                if serial_offset > 0 and serial_offset < bytes_returned.value:
                    serial_data = output_buffer[serial_offset:]
                    serial_str = serial_data.split(b'\x00')[0].decode('ascii', errors='ignore').strip()
                    if self.is_valid_value(serial_str):
                        logger.info(f"Đã lấy disk serial qua IOCTL: {serial_str}")
                        self._cache['disk_serial_ioctl'] = serial_str
                        return serial_str
                        
        except Exception as e:
            logger.warning(f"Lỗi khi lấy disk serial qua IOCTL: {e}")
        
        self._cache['disk_serial_ioctl'] = None
        return None
    
    def get_motherboard_serial(self):
        """Lấy motherboard serial number"""
        if 'motherboard_serial' in self._cache:
            return self._cache['motherboard_serial']
        
        # Method 1: PowerShell CIM BaseBoard (Windows 8+)
        try:
            result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                                '(Get-CimInstance Win32_BaseBoard | Select-Object -First 1).SerialNumber'], timeout=15)
            if result.returncode == 0:
                serial = result.stdout.strip()
                if self.is_valid_value(serial):
                    logger.info(f"Đã lấy motherboard serial (PowerShell CIM BaseBoard): {serial}")
                    self._cache['motherboard_serial'] = serial
                    return serial
        except Exception as e:
            logger.debug(f"PowerShell CIM BaseBoard failed: {e}")
        
        # Method 2: PowerShell CIM BIOS (Windows 8+)
        try:
            result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                                '(Get-CimInstance Win32_BIOS | Select-Object -First 1).SerialNumber'], timeout=15)
            if result.returncode == 0:
                serial = result.stdout.strip()
                if self.is_valid_value(serial):
                    logger.info(f"Đã lấy motherboard serial (PowerShell CIM BIOS): {serial}")
                    self._cache['motherboard_serial'] = serial
                    return serial
        except Exception as e:
            logger.debug(f"PowerShell CIM BIOS failed: {e}")
        
        # Method 3: PowerShell WMI BaseBoard (Windows 7+)
        try:
            result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                                '(Get-WmiObject Win32_BaseBoard | Select-Object -First 1).SerialNumber'], timeout=15)
            if result.returncode == 0:
                serial = result.stdout.strip()
                if self.is_valid_value(serial):
                    logger.info(f"Đã lấy motherboard serial (PowerShell WMI BaseBoard): {serial}")
                    self._cache['motherboard_serial'] = serial
                    return serial
        except Exception as e:
            logger.debug(f"PowerShell WMI BaseBoard failed: {e}")
        
        # Method 4: PowerShell WMI BIOS (Windows 7+)
        try:
            result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                                '(Get-WmiObject Win32_BIOS | Select-Object -First 1).SerialNumber'], timeout=15)
            if result.returncode == 0:
                serial = result.stdout.strip()
                if self.is_valid_value(serial):
                    logger.info(f"Đã lấy motherboard serial (PowerShell WMI BIOS): {serial}")
                    self._cache['motherboard_serial'] = serial
                    return serial
        except Exception as e:
            logger.debug(f"PowerShell WMI BIOS failed: {e}")
            
        # Method 5: WMIC BaseBoard fallback (if available)
        try:
            result = _hidden_run(['wmic', 'baseboard', 'get', 'SerialNumber', '/value'], timeout=10)
            for line in result.stdout.split('\n'):
                if line.startswith('SerialNumber='):
                    serial = line.split('=', 1)[1].strip()
                    if self.is_valid_value(serial):
                        logger.info(f"Đã lấy motherboard serial (WMIC BaseBoard): {serial}")
                        self._cache['motherboard_serial'] = serial
                        return serial
        except Exception as e:
            logger.debug(f"WMIC BaseBoard failed: {e}")
        
        # Method 6: WMIC BIOS fallback (if available)
        try:
            result = _hidden_run(['wmic', 'bios', 'get', 'SerialNumber', '/value'], timeout=10)
            for line in result.stdout.split('\n'):
                if line.startswith('SerialNumber='):
                    serial = line.split('=', 1)[1].strip()
                    if self.is_valid_value(serial):
                        logger.info(f"Đã lấy motherboard serial (WMIC BIOS): {serial}")
                        self._cache['motherboard_serial'] = serial
                        return serial
        except Exception as e:
            logger.debug(f"WMIC BIOS failed: {e}")
        
        self._cache['motherboard_serial'] = None
        return None
    
    def get_tpm_ek_hash(self):
        """Lấy TPM EK hash nếu có"""
        if 'tpm_ek' in self._cache:
            return self._cache['tmp_ek']
            
        try:
            result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 'Get-TpmEndorsementKeyInfo | Select-Object -ExpandProperty PublicKeyHash'], timeout=15)
            if result.returncode == 0:
                hash_val = result.stdout.strip()
                if self.is_valid_value(hash_val):
                    logger.info(f"Đã lấy TPM EK hash: {hash_val[:16]}...")
                    self._cache['tmp_ek'] = hash_val
                    return hash_val
        except Exception as e:
            logger.warning(f"Lỗi khi lấy TPM EK hash: {e}")
        
        self._cache['tmp_ek'] = None
        return None
    
    def get_cpu_id(self):
        """Lấy CPU ID"""
        if 'cpu_id' in self._cache:
            return self._cache['cpu_id']
        
        # Method 1: PowerShell CIM (Windows 8+)
        try:
            result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                                '(Get-CimInstance Win32_Processor | Select-Object -First 1).ProcessorId'], timeout=15)
            if result.returncode == 0:
                cpu_id = result.stdout.strip()
                if self.is_valid_value(cpu_id):
                    logger.info(f"Đã lấy CPU ID (PowerShell CIM): {cpu_id}")
                    self._cache['cpu_id'] = cpu_id
                    return cpu_id
        except Exception as e:
            logger.debug(f"PowerShell CIM CPU failed: {e}")
        
        # Method 2: PowerShell WMI (Windows 7+)
        try:
            result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                                '(Get-WmiObject Win32_Processor | Select-Object -First 1).ProcessorId'], timeout=15)
            if result.returncode == 0:
                cpu_id = result.stdout.strip()
                if self.is_valid_value(cpu_id):
                    logger.info(f"Đã lấy CPU ID (PowerShell WMI): {cpu_id}")
                    self._cache['cpu_id'] = cpu_id
                    return cpu_id
        except Exception as e:
            logger.debug(f"PowerShell WMI CPU failed: {e}")
            
        # Method 3: WMIC fallback (if available)
        try:
            result = _hidden_run(['wmic', 'cpu', 'get', 'ProcessorId', '/value'], timeout=10)
            for line in result.stdout.split('\n'):
                if line.startswith('ProcessorId='):
                    cpu_id = line.split('=', 1)[1].strip()
                    if self.is_valid_value(cpu_id):
                        logger.info(f"Đã lấy CPU ID (WMIC): {cpu_id}")
                        self._cache['cpu_id'] = cpu_id
                        return cpu_id
        except Exception as e:
            logger.debug(f"WMIC CPU failed: {e}")
        
        # Method 4: Registry fallback
        try:
            result = _hidden_run(['reg', 'query', 'HKEY_LOCAL_MACHINE\\HARDWARE\\DESCRIPTION\\System\\CentralProcessor\\0', '/v', 'ProcessorNameString'], timeout=10)
            if result.returncode == 0:
                for line in result.stdout.split('\n'):
                    if 'ProcessorNameString' in line and 'REG_SZ' in line:
                        cpu_name = line.split('REG_SZ')[-1].strip()
                        if cpu_name:
                            # Generate hash from CPU name as ID
                            cpu_id = hashlib.md5(cpu_name.encode()).hexdigest().upper()[:16]
                            logger.info(f"Đã lấy CPU ID (Registry hash): {cpu_id}")
                            self._cache['cpu_id'] = cpu_id
                            return cpu_id
        except Exception as e:
            logger.debug(f"Registry CPU failed: {e}")
        
        self._cache['cpu_id'] = None
        return None
    
    def get_mac_address(self):
        """Lấy MAC address của network adapter chính"""
        if 'mac_address' in self._cache:
            return self._cache['mac_address']
            
        try:
            result = _hidden_run(['getmac', '/fo', 'csv', '/nh'], timeout=10)
            lines = result.stdout.strip().split('\n')
            for line in lines:
                if line and ',' in line:
                    mac = line.split(',')[0].strip('"')
                    if self.is_valid_value(mac) and '-' in mac:
                        logger.info(f"Đã lấy MAC address: {mac}")
                        self._cache['mac_address'] = mac
                        return mac
        except Exception as e:
            logger.warning(f"Lỗi khi lấy MAC address: {e}")
        
        self._cache['mac_address'] = None
        return None
    
    def collect_identifiers(self):
        """Thu thập tất cả identifiers có thể - simplified to avoid blocking"""
        identifiers = {}
        
        # Basic info first (always available)
        identifiers['hostname'] = self.hostname
        identifiers['ip_address'] = self.ip_address
        
        # Try quick hardware info (with error handling)
        try:
            # Only try BIOS UUID if not already cached and failed
            if 'bios_uuid_cim' not in self._cache:
                identifiers['bios_uuid'] = self.get_bios_uuid_cim()
            elif self._cache['bios_uuid_cim']:
                identifiers['bios_uuid'] = self._cache['bios_uuid_cim']
        except Exception as e:
            logger.debug(f"BIOS UUID failed: {e}")
        
        try:
            # Only try MAC if not already cached
            if 'mac_address' not in self._cache:
                identifiers['mac_address'] = self.get_mac_address()
            elif self._cache['mac_address']:
                identifiers['mac_address'] = self._cache['mac_address']
        except Exception as e:
            logger.debug(f"MAC address failed: {e}")
        
        # Skip slow operations (motherboard, CPU, etc.) to avoid blocking
        logger.debug(f"Thu thập được {len(identifiers)} trường thông tin nhanh")
        return identifiers
    
    def get_primary_device_id(self):
        """Lấy primary device ID (ID ưu tiên cao nhất có sẵn)"""
        identifiers = self.collect_identifiers()
        
        # Thứ tự ưu tiên
        priority_order = [
            'bios_uuid',
            'disk_serial', 
            'motherboard_serial',
            'tmp_ek',
            'cpu_id',
            'mac_address',
            'hostname'
        ]
        
        for key in priority_order:
            if key in identifiers:
                return identifiers[key]
        
        # Fallback - tạo ID từ hostname + IP
        return f"{self.hostname}_{self.ip_address}"
    
    def get_all_identifiers(self):
        """Lấy tất cả device identifiers để search - with timeout"""
        logger.info("Thu thập toàn bộ thông tin nhận dạng thiết bị...")
        
        try:
            # Use threading timeout instead of signal (Windows compatible)
            import threading
            import time
            
            result_container = {'result': None, 'error': None}
            
            def collect_with_timeout():
                try:
                    result_container['result'] = self.collect_identifiers()
                except Exception as e:
                    result_container['error'] = e
            
            # Start collection in thread
            thread = threading.Thread(target=collect_with_timeout)
            thread.daemon = True
            thread.start()
            
            # Wait max 5 seconds
            thread.join(timeout=5.0)
            
            if thread.is_alive():
                logger.warning("Device identifier collection timed out after 5s, returning minimal info")
                return {
                    'hostname': self.hostname,
                    'ip_address': self.ip_address
                }
            
            if result_container['error']:
                raise result_container['error']
                
            if result_container['result']:
                return result_container['result']
            else:
                logger.warning("No result from device collection, returning minimal info")
                return {
                    'hostname': self.hostname,
                    'ip_address': self.ip_address
                }
                
        except Exception as e:
            logger.error(f"Error collecting identifiers: {e}")
            # Return minimal info to avoid blocking
            return {
                'hostname': self.hostname,
                'ip_address': self.ip_address
            }
    
    def create_device_fingerprint(self):
        """Tạo fingerprint tổng hợp từ tất cả thông tin có sẵn"""
        identifiers = self.collect_identifiers()
        
        # Tạo chuỗi tổng hợp từ tất cả identifiers
        combined = ""
        for key in sorted(identifiers.keys()):
            combined += f"{key}:{identifiers[key]}|"
        
        # Tạo hash SHA-256
        fingerprint = hashlib.sha256(combined.encode('utf-8')).hexdigest()
        
        logger.info(f"Đã tạo device fingerprint: {fingerprint[:16]}...")
        return fingerprint

# Singleton instance
_device_identifier = None

def get_device_identifier():
    """Lấy singleton instance của DeviceIdentifier"""
    global _device_identifier
    if _device_identifier is None:
        _device_identifier = DeviceIdentifier()
    return _device_identifier

def get_primary_device_id():
    """Lấy primary device ID - sử dụng HWID mới"""
    hwid, _ = build_hwid()
    if hwid:
        logger.info(f"Using new HWID as primary device ID: {hwid}")
        return hwid
    else:
        # Fallback to old method
        logger.warning("Failed to generate new HWID, falling back to old method")
        return get_device_identifier().get_primary_device_id()

def get_all_device_identifiers():
    """Lấy tất cả device identifiers"""
    return get_device_identifier().get_all_identifiers()

def create_device_fingerprint():
    """Tạo device fingerprint"""
    return get_device_identifier().create_device_fingerprint()

def get_hardware_id():
    """Alias cho get_primary_device_id để tương thích với code cũ - sử dụng HWID mới"""
    hwid, _ = build_hwid()
    if hwid:
        return hwid
    else:
        # Fallback
        return get_primary_device_id()

def get_system_info():
    """Lấy thông tin hệ thống cơ bản"""
    return {
        'hostname': socket.gethostname(),
        'platform': platform.platform(),
        'machine': platform.machine(),
        'processor': platform.processor()
    }

def get_cpu():
    """Lấy CPU ID với fallback cho các phiên bản Windows"""
    
    # Method 1: PowerShell CIM (Windows 8+)
    try:
        result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                            '(Get-CimInstance Win32_Processor | Select-Object -First 1).ProcessorId'], timeout=15)
        if result.returncode == 0:
            cpu_id = result.stdout.strip()
            if cpu_id and cpu_id not in ['', 'To Be Filled By O.E.M.', 'Default string', 'Not Available']:
                logger.info(f"CPU ID via PowerShell CIM: {cpu_id}")
                return cpu_id
    except Exception as e:
        logger.debug(f"PowerShell CIM CPU failed: {e}")
    
    # Method 2: PowerShell WMI (Windows 7+)
    try:
        result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                            '(Get-WmiObject Win32_Processor | Select-Object -First 1).ProcessorId'], timeout=15)
        if result.returncode == 0:
            cpu_id = result.stdout.strip()
            if cpu_id and cpu_id not in ['', 'To Be Filled By O.E.M.', 'Default string', 'Not Available']:
                logger.info(f"CPU ID via PowerShell WMI: {cpu_id}")
                return cpu_id
    except Exception as e:
        logger.debug(f"PowerShell WMI CPU failed: {e}")
        
    # Method 3: WMIC (Windows 7+, if available)
    try:
        result = _hidden_run(['wmic', 'cpu', 'get', 'ProcessorId', '/value'], timeout=10)
        for line in result.stdout.split('\n'):
            if line.startswith('ProcessorId='):
                cpu_id = line.split('=', 1)[1].strip()
                if cpu_id and cpu_id not in ['', 'To Be Filled By O.E.M.', 'Default string', 'Not Available']:
                    logger.info(f"CPU ID via WMIC: {cpu_id}")
                    return cpu_id
    except Exception as e:
        logger.debug(f"WMIC CPU failed: {e}")
    
    # Method 4: Registry fallback (All Windows)
    try:
        result = _hidden_run(['reg', 'query', 'HKEY_LOCAL_MACHINE\\HARDWARE\\DESCRIPTION\\System\\CentralProcessor\\0', '/v', 'ProcessorNameString'], timeout=10)
        if result.returncode == 0:
            for line in result.stdout.split('\n'):
                if 'ProcessorNameString' in line and 'REG_SZ' in line:
                    cpu_name = line.split('REG_SZ')[-1].strip()
                    if cpu_name:
                        # Generate hash from CPU name as ID
                        cpu_id = hashlib.md5(cpu_name.encode()).hexdigest().upper()[:16]
                        logger.info(f"CPU ID via Registry (hash): {cpu_id}")
                        return cpu_id
    except Exception as e:
        logger.debug(f"Registry CPU failed: {e}")
    
    logger.warning("Could not get CPU ID")
    return ""

def get_mb_sn():
    """Lấy Motherboard Serial Number với fallback cho các phiên bản Windows"""
    
    # Method 1: PowerShell CIM BaseBoard (Windows 8+)
    try:
        result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                            '(Get-CimInstance Win32_BaseBoard | Select-Object -First 1).SerialNumber'], timeout=15)
        if result.returncode == 0:
            serial = result.stdout.strip()
            if serial and serial not in ['', 'To Be Filled By O.E.M.', 'Default string', 'Not Available']:
                logger.info(f"MB Serial via PowerShell CIM BaseBoard: {serial}")
                return serial
    except Exception as e:
        logger.debug(f"PowerShell CIM BaseBoard failed: {e}")
    
    # Method 2: PowerShell CIM BIOS (Windows 8+)
    try:
        result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                            '(Get-CimInstance Win32_BIOS | Select-Object -First 1).SerialNumber'], timeout=15)
        if result.returncode == 0:
            serial = result.stdout.strip()
            if serial and serial not in ['', 'To Be Filled By O.E.M.', 'Default string', 'Not Available']:
                logger.info(f"MB Serial via PowerShell CIM BIOS: {serial}")
                return serial
    except Exception as e:
        logger.debug(f"PowerShell CIM BIOS failed: {e}")
        
    # Method 3: PowerShell WMI BaseBoard (Windows 7+)
    try:
        result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                            '(Get-WmiObject Win32_BaseBoard | Select-Object -First 1).SerialNumber'], timeout=15)
        if result.returncode == 0:
            serial = result.stdout.strip()
            if serial and serial not in ['', 'To Be Filled By O.E.M.', 'Default string', 'Not Available']:
                logger.info(f"MB Serial via PowerShell WMI BaseBoard: {serial}")
                return serial
    except Exception as e:
        logger.debug(f"PowerShell WMI BaseBoard failed: {e}")
    
    # Method 4: PowerShell WMI BIOS (Windows 7+)
    try:
        result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                            '(Get-WmiObject Win32_BIOS | Select-Object -First 1).SerialNumber'], timeout=15)
        if result.returncode == 0:
            serial = result.stdout.strip()
            if serial and serial not in ['', 'To Be Filled By O.E.M.', 'Default string', 'Not Available']:
                logger.info(f"MB Serial via PowerShell WMI BIOS: {serial}")
                return serial
    except Exception as e:
        logger.debug(f"PowerShell WMI BIOS failed: {e}")
        
    # Method 5: WMIC BaseBoard fallback (if available)
    try:
        result = _hidden_run(['wmic', 'baseboard', 'get', 'SerialNumber', '/value'], timeout=10)
        for line in result.stdout.split('\n'):
            if line.startswith('SerialNumber='):
                serial = line.split('=', 1)[1].strip()
                if serial and serial not in ['', 'To Be Filled By O.E.M.', 'Default string', 'Not Available']:
                    logger.info(f"MB Serial via WMIC BaseBoard: {serial}")
                    return serial
    except Exception as e:
        logger.debug(f"WMIC BaseBoard failed: {e}")
    
    # Method 6: WMIC BIOS fallback (if available)
    try:
        result = _hidden_run(['wmic', 'bios', 'get', 'SerialNumber', '/value'], timeout=10)
        for line in result.stdout.split('\n'):
            if line.startswith('SerialNumber='):
                serial = line.split('=', 1)[1].strip()
                if serial and serial not in ['', 'To Be Filled By O.E.M.', 'Default string', 'Not Available']:
                    logger.info(f"MB Serial via WMIC BIOS: {serial}")
                    return serial
    except Exception as e:
        logger.debug(f"WMIC BIOS failed: {e}")
    
    logger.warning("Could not get Motherboard Serial")
    return ""

def get_uuid():
    """Lấy System UUID với fallback cho các phiên bản Windows"""
    
    # Method 1: PowerShell CIM (Windows 8+)
    try:
        result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                            '(Get-CimInstance Win32_ComputerSystemProduct | Select-Object -First 1).UUID'], timeout=15)
        if result.returncode == 0:
            uuid = result.stdout.strip()
            if uuid and uuid not in ['', 'To Be Filled By O.E.M.', 'Default string', 'Not Available']:
                logger.info(f"System UUID via PowerShell CIM CSProduct: {uuid}")
                return uuid
    except Exception as e:
        logger.debug(f"PowerShell CIM CSProduct failed: {e}")
    
    # Method 2: PowerShell WMI (Windows 7+)
    try:
        result = _hidden_run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', 
                            '(Get-WmiObject Win32_ComputerSystemProduct | Select-Object -First 1).UUID'], timeout=15)
        if result.returncode == 0:
            uuid = result.stdout.strip()
            if uuid and uuid not in ['', 'To Be Filled By O.E.M.', 'Default string', 'Not Available']:
                logger.info(f"System UUID via PowerShell WMI CSProduct: {uuid}")
                return uuid
    except Exception as e:
        logger.debug(f"PowerShell WMI CSProduct failed: {e}")
        
    # Method 3: WMIC CSProduct (Windows 7+, if available)
    try:
        result = _hidden_run(['wmic', 'csproduct', 'get', 'UUID', '/value'], timeout=10)
        for line in result.stdout.split('\n'):
            if line.startswith('UUID='):
                uuid = line.split('=', 1)[1].strip()
                if uuid and uuid not in ['', 'To Be Filled By O.E.M.', 'Default string', 'Not Available']:
                    logger.info(f"System UUID via WMIC CSProduct: {uuid}")
                    return uuid
    except Exception as e:
        logger.debug(f"WMIC CSProduct failed: {e}")
    
    # Method 4: Registry fallback (All Windows)
    try:
        result = _hidden_run(['reg', 'query', 'HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Cryptography', '/v', 'MachineGuid'], timeout=10)
        if result.returncode == 0:
            for line in result.stdout.split('\n'):
                if 'MachineGuid' in line and 'REG_SZ' in line:
                    machine_guid = line.split('REG_SZ')[-1].strip()
                    if machine_guid:
                        logger.info(f"Machine GUID via Registry: {machine_guid}")
                        return machine_guid
    except Exception as e:
        logger.debug(f"Registry MachineGuid failed: {e}")
    
    logger.warning("Could not get System UUID")
    return ""

def get_tpm_ek_sha1():
    """Lấy TPM Endorsement Key SHA1 với fallback cho các phiên bản Windows"""
    # Method 1: PowerShell TPM cmdlets (Windows 8+ with TPM)
    try:
        result = _hidden_run(['powershell', '-Command', 'Get-TpmEndorsementKeyInfo | Select-Object -ExpandProperty PublicKeyHash'], timeout=15)
        if result.returncode == 0:
            hash_val = result.stdout.strip()
            if hash_val and hash_val not in ['', 'Not Available']:
                logger.info(f"TPM EK via PowerShell TPM cmdlets: {hash_val[:16]}...")
                return hash_val
    except Exception as e:
        logger.debug(f"PowerShell TPM cmdlets failed: {e}")
    
    # Method 2: TPM.msc WMI (Windows 7+ with TPM)
    try:
        result = _hidden_run(['powershell', '-Command', 'Get-WmiObject -Namespace "Root\\CIMv2\\Security\\MicrosoftTpm" -Class Win32_Tpm | Select-Object -ExpandProperty ManufacturerIdTxt'], timeout=15)
        if result.returncode == 0:
            tpm_info = result.stdout.strip()
            if tpm_info and tpm_info not in ['', 'Not Available']:
                # Generate hash from TPM manufacturer info
                hash_val = hashlib.sha1(tpm_info.encode()).hexdigest().upper()
                logger.info(f"TPM hash via WMI Manufacturer: {hash_val[:16]}...")
                return hash_val
    except Exception as e:
        logger.debug(f"TPM WMI failed: {e}")
    
    # Method 3: Registry TPM info (Windows 7+)
    try:
        result = _hidden_run(['reg', 'query', 'HKEY_LOCAL_MACHINE\\SYSTEM\\CurrentControlSet\\Services\\TPM', '/v', 'WMIInterface'], timeout=10)
        if result.returncode == 0:
            for line in result.stdout.split('\n'):
                if 'WMIInterface' in line and 'REG_DWORD' in line:
                    tpm_val = line.split('REG_DWORD')[-1].strip()
                    if tpm_val:
                        # Generate hash from TPM registry value
                        hash_val = hashlib.sha1(f"TPM_REG_{tpm_val}".encode()).hexdigest().upper()
                        logger.info(f"TPM hash via Registry: {hash_val[:16]}...")
                        return hash_val
    except Exception as e:
        logger.debug(f"TPM Registry failed: {e}")
    
    logger.debug("TPM not available or not supported")
    return ""

def get_windows_version():
    """Phát hiện phiên bản Windows để chọn method phù hợp"""
    try:
        import sys
        version = sys.getwindowsversion()
        major, minor = version.major, version.minor
        
        if major == 6 and minor == 1:
            return "Windows 7"
        elif major == 6 and minor == 2:
            return "Windows 8"
        elif major == 6 and minor == 3:
            return "Windows 8.1"
        elif major == 10 and minor == 0:
            build = version.build
            if build >= 22000:
                return "Windows 11"
            else:
                return "Windows 10"
        else:
            return f"Windows {major}.{minor}"
    except:
        return "Unknown Windows"

def is_powershell_available():
    """Kiểm tra PowerShell có available không"""
    try:
        result = _hidden_run(['powershell', '-Command', 'echo "test"'], timeout=5)
        return result.returncode == 0
    except:
        return False

def is_wmic_available():
    """Kiểm tra WMIC có available không"""
    try:
        result = _hidden_run(['wmic', 'os', 'get', 'Caption', '/value'], timeout=5)
        return result.returncode == 0
    except:
        return False

def normalize_string(s):
    """Chuẩn hóa chuỗi - loại bỏ ký tự đặc biệt, chuyển thành chữ hoa"""
    if not s:
        return ""
    # Chỉ giữ lại chữ số và chữ cái
    normalized = ''.join(c for c in s if c.isalnum())
    return normalized.upper()

def build_canonical_string(cpu_id, mb_sn, uuid, tmp_ek):
    """Tạo canonical string theo format cố định"""
    # Normalize từng component
    cpu_norm = normalize_string(cpu_id)
    mb_norm = normalize_string(mb_sn)
    uuid_norm = normalize_string(uuid)
    ek_norm = normalize_string(tmp_ek)
    
    # Build canonical với delimiter "|"
    canonical = f"{cpu_norm}|{mb_norm}|{uuid_norm}|{ek_norm}"
    
    logger.debug(f"Canonical string: {canonical}")
    return canonical

def generate_sub_hashes(cpu_id, mb_sn, uuid, tmp_ek=""):
    """Tạo các hash phụ để tăng độ tin cậy"""
    sub_hashes = []
    
    components = [cpu_id, mb_sn, uuid, tmp_ek]
    valid_components = [c for c in components if c]
    
    # Tạo hash từ từng combination của components
    for i in range(len(valid_components)):
        for j in range(i+1, len(valid_components) + 1):
            subset = valid_components[i:j]
            if len(subset) >= 2:  # Ít nhất 2 components
                subset_str = "|".join(normalize_string(c) for c in subset)
                hash_val = hashlib.sha256(subset_str.encode()).hexdigest()[:16]
                sub_hashes.append(hash_val)
    
    return sub_hashes[:5]  # Giới hạn 5 hashes

def get_hwid_appdata_path() -> Path:
    """Đường dẫn chính thức để lưu HWID: %APPDATA%/LamPhat/hwid_cache.json"""
    return Path(os.environ.get('APPDATA', '')) / "LamPhat" / "hwid_cache.json"

def get_hwid_load_paths():
    """Các vị trí có thể tồn tại HWID cũ để đọc/migration (AppData ưu tiên)."""
    paths = []
    appdata_path = get_hwid_appdata_path()
    paths.append(appdata_path)
    # Đọc thêm từ D: nếu có (legacy)
    d_path = Path("D:/LamPhat_HWID_Cache.json")
    if d_path.exists():
        paths.append(d_path)
    # Đọc thêm từ thư mục hiện tại nếu có (legacy) – chỉ để migrate
    current_path = Path("hwid_cache.json")
    if current_path.exists():
        paths.append(current_path)
    return paths

def save_hwid_cache(hwid, metadata):
    """Lưu HWID CHỈ vào %APPDATA% và Registry (không lưu cạnh exe)."""
    cache_data = {
        "hwid": hwid,
        "generated_at": datetime.now().isoformat(),
        "metadata": metadata
    }

    saved = False
    appdata_path = get_hwid_appdata_path()

    # Lưu vào AppData
    try:
        appdata_path.parent.mkdir(parents=True, exist_ok=True)
        if appdata_path.exists():
            try:
                os.chmod(appdata_path, stat.S_IWRITE | stat.S_IREAD)
            except:
                pass
        with open(appdata_path, 'w', encoding='utf-8') as f:
            json.dump(cache_data, f, indent=2, ensure_ascii=False)
        try:
            os.chmod(appdata_path, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        except Exception as e:
            logger.warning(f"Could not set read-only for {appdata_path}: {e}")
        logger.info(f"Saved HWID cache to: {appdata_path}")
        saved = True
    except Exception as e:
        logger.warning(f"Failed to save HWID cache to {appdata_path}: {e}")

    # Lưu vào Registry (Windows-specific)
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"SOFTWARE\LamPhat\UnifiedApp") as key:
            winreg.SetValueEx(key, "HWID", 0, winreg.REG_SZ, hwid)
            winreg.SetValueEx(key, "GeneratedAt", 0, winreg.REG_SZ, cache_data["generated_at"])
        logger.info("Saved HWID to Registry")
        saved = True or saved
    except Exception as e:
        logger.warning(f"Failed to save HWID to Registry: {e}")

    return saved

def load_hwid_cache():
    """
    Tải HWID từ cache nếu có
    """
    # Thử load từ file trước
    paths = get_hwid_load_paths()
    
    for path in paths:
        try:
            if path.exists():
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                
                hwid = data.get("hwid")
                if hwid and len(hwid) > 10:  # Basic validation
                    logger.info(f"Loaded HWID from cache: {path}")
                    # Migration: nếu file nằm ở vị trí legacy (D: hoặc current dir), copy sang AppData và xoá file cũ
                    appdata_target = get_hwid_appdata_path()
                    if path != appdata_target:
                        try:
                            appdata_target.parent.mkdir(parents=True, exist_ok=True)
                            with open(appdata_target, 'w', encoding='utf-8') as wf:
                                json.dump(data, wf, indent=2, ensure_ascii=False)
                            try:
                                os.remove(path)
                                logger.info(f"Migrated and removed legacy HWID cache: {path}")
                            except Exception as rm_e:
                                logger.warning(f"Migrated but could not remove legacy file {path}: {rm_e}")
                        except Exception as mig_e:
                            logger.warning(f"Failed to migrate HWID cache to AppData: {mig_e}")
                    return hwid, data.get("metadata", {})
        except Exception as e:
            logger.warning(f"Failed to load HWID cache from {path}: {e}")
    
    # Thử load từ Registry
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"SOFTWARE\LamPhat\UnifiedApp") as key:
            hwid, _ = winreg.QueryValueEx(key, "HWID")
            if hwid and len(hwid) > 10:
                logger.info("Loaded HWID from Registry")
                return hwid, {}
    except Exception as e:
        logger.debug(f"No HWID in Registry: {e}")
    
    return None, None

def build_hwid():
    """
    Tạo HWID theo công thức: CPU_ID + MB_SN + MB_UUID + TPM_EK -> normalize -> HMAC-SHA256 -> Base32
    Có hỗ trợ cache persistent để tránh tạo lại sau khi cài lại Windows
    """
    # Thử load từ cache trước
    cached_hwid, cached_metadata = load_hwid_cache()
    if cached_hwid:
        logger.info(f"Using cached HWID: {cached_hwid}")
        return cached_hwid, cached_metadata
    
    logger.info("No cached HWID found, generating new one...")
    
    try:
        # Thu thập hardware components
        cpu_id = get_cpu()
        mb_sn = get_mb_sn()
        uuid = get_uuid()
        tmp_ek = get_tpm_ek_sha1()
        
        logger.info(f"Hardware components - CPU: {bool(cpu_id)}, MB: {bool(mb_sn)}, UUID: {bool(uuid)}, TPM: {bool(tmp_ek)}")
        
        # Build canonical string
        canonical = build_canonical_string(cpu_id, mb_sn, uuid, tmp_ek)
        
        # HMAC-SHA256
        secret_key = b"unified_app_hwid_key_2024"
        hwid_hash = hmac.new(secret_key, canonical.encode('utf-8'), hashlib.sha256).digest()
        
        # Base32 encode (remove padding)
        hwid_b32 = base64.b32encode(hwid_hash).decode('ascii').rstrip('=')
        
        # Format: 8-4-4-4-12 (32 chars total)
        if len(hwid_b32) >= 32:
            formatted_hwid = f"{hwid_b32[:8]}-{hwid_b32[8:12]}-{hwid_b32[12:16]}-{hwid_b32[16:20]}-{hwid_b32[20:32]}"
        else:
            # Fallback nếu không đủ độ dài
            formatted_hwid = hwid_b32
        
        logger.info(f"Generated HWID: {formatted_hwid}")
        
        # Metadata cho debugging
        metadata = {
            "cpu_id": cpu_id,
            "mb_sn": mb_sn, 
            "uuid": uuid,
            "tmp_ek": tmp_ek,
            "canonical": canonical,
            "hwid": formatted_hwid
        }
        
        # Lưu vào cache để lần sau không phải tạo lại
        if save_hwid_cache(formatted_hwid, metadata):
            logger.info("HWID saved to persistent cache")
        else:
            logger.warning("Failed to save HWID to cache")
        
        return formatted_hwid, metadata
        
    except Exception as e:
        logger.error(f"Error building HWID: {e}")
        return None, None

def test_all_methods():
    """Test tất cả methods trên Windows hiện tại"""
    print("=== Windows Compatibility Test ===")
    
    win_ver = get_windows_version()
    print(f"Windows Version: {win_ver}")
    print(f"PowerShell Available: {is_powershell_available()}")
    print(f"WMIC Available: {is_wmic_available()}")
    print()
    
    print("=== Hardware ID Collection Test ===")
    cpu_id = get_cpu()
    mb_sn = get_mb_sn()
    uuid = get_uuid()
    tmp_ek = get_tmp_ek_sha1()
    
    print(f"CPU ID: {cpu_id if cpu_id else 'Not Available'}")
    print(f"MB Serial: {mb_sn if mb_sn else 'Not Available'}")
    print(f"System UUID: {uuid if uuid else 'Not Available'}")
    print(f"TPM EK: {tmp_ek[:16] + '...' if tmp_ek else 'Not Available'}")
    print()
    
    print("=== HWID Generation Test ===")
    hwid, metadata = build_hwid()
    if hwid:
        print(f"Generated HWID: {hwid}")
        print(f"Components used: {sum(1 for k, v in metadata.items() if k in ['cpu_id', 'mb_sn', 'uuid', 'tmp_ek'] and v)}/4")
    else:
        print("HWID generation failed")
    print()
    
    print("=== Legacy System Test ===")
    identifier = get_device_identifier()
    print(f"Primary ID: {identifier.get_primary_device_id()}")
    print(f"All IDs: {len(identifier.get_all_identifiers())}")

if __name__ == "__main__":
    test_all_methods()
    
    print("\n=== All Identifiers ===")
    all_ids = identifier.get_all_identifiers()
    for key, value in all_ids.items():
        print(f"{key}: {value}")