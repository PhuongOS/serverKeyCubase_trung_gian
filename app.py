from flask import Flask, request
from firebase_admin import credentials, db, initialize_app
import hashlib
from datetime import datetime, timedelta, timezone
from functools import wraps
import jwt
import os
import logging
import random
import string
import semver  # Cần cài đặt: pip install semver
import tempfile
import base64
import json
import storage
from unidecode import unidecode
from googleapiclient.discovery import build

app = Flask(__name__)
app.config['SECRET_KEY'] = os.getenv('JWT_SECRET_KEY', 'plskey@lamphatstudio')

# Khởi tạo Firebase
try:
    cred = credentials.Certificate("key.json")
    initialize_app(cred, {
        'databaseURL': 'https://pls-key-default-rtdb.asia-southeast1.firebasedatabase.app/'
    })
    print("Firebase initialized successfully")
except Exception as e:
    print(f"Firebase initialization error: {e}")

# Decorator để verify JWT token
def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get('Authorization')
        if not token:
            return xor_response({'message': 'Token is missing'}), 401
        try:
            token = token.split(' ')[1]  # Remove 'Bearer ' prefix
            data = jwt.decode(token, app.config['SECRET_KEY'], algorithms=["HS256"])
            current_user = data['username']
        except:
            return xor_response({'message': 'Token is invalid'}), 401
        return f(current_user, *args, **kwargs)
    return decorated

def generate_random_string(length=16):
    """Tạo chuỗi ngẫu nhiên với độ dài cho trước"""
    characters = string.ascii_uppercase + string.digits
    return ''.join(random.choice(characters) for _ in range(length))

def get_vietnam_time():
    """Lấy thời gian hiện tại theo múi giờ Việt Nam (UTC+7)"""
    utc_now = datetime.now(timezone.utc)
    vietnam_tz = timezone(timedelta(hours=7))
    return utc_now.astimezone(vietnam_tz)

def format_vietnam_time(dt=None):
    """Format thời gian theo định dạng chuẩn"""
    if dt is None:
        dt = get_vietnam_time()
    return dt.strftime("%Y-%m-%d %H:%M:%S")

def calculate_expiration_date(duration, from_date=None):
    """Tính ngày hết hạn dựa trên thời hạn"""
    if not from_date:
        from_date = get_vietnam_time()
    elif isinstance(from_date, str):
        # Nếu from_date là string, chuyển đổi thành datetime với múi giờ Việt Nam
        from_date = datetime.strptime(from_date, "%Y-%m-%d %H:%M:%S")
        vietnam_tz = timezone(timedelta(hours=7))
        from_date = from_date.replace(tzinfo=vietnam_tz)
        
    if duration == "7 ngày":
        return from_date + timedelta(days=7)
    elif duration == "1 tháng":
        return from_date + timedelta(days=30)
    elif duration == "3 tháng":
        return from_date + timedelta(days=90)
    elif duration == "6 tháng":
        return from_date + timedelta(days=180)
    elif duration == "1 năm":
        return from_date + timedelta(days=365)
    elif duration == "Vĩnh viễn":
        return from_date + timedelta(days=36500)  # 100 năm
    else:
        return None

@app.route('/login', methods=['POST'])
def login():
    data = request.json
    username = data.get('username')
    password = hashlib.md5(data.get('password').encode()).hexdigest()
    
    print(f"Login attempt - Username: {username}, Hashed password: {password}") 
    
    users_ref = db.reference('users')
    users = users_ref.get()
    
    print(f"Users from DB: {users}")  # Debug log
    
    if users:
        for user_id, user_data in users.items():
            if (user_data.get('username') == username and 
                user_data.get('password') == password):
                token = jwt.encode({
                    'username': username,
                    'role': user_data.get('role'),
                    'user_id': user_id
                }, app.config['SECRET_KEY'], algorithm="HS256")
                
                return xor_response({
                    'token': token,
                    'username': username,
                    'role': user_data.get('role'),
                    'points': user_data.get('points', 0)
                })
    
    return xor_response({'message': 'Invalid credentials'}), 401

@app.route('/check_serial', methods=['GET'])
@token_required
def check_serial():
    serial_main = request.args.get('serial_main')
    if not serial_main:
        return xor_response({'message': 'Missing serial_main parameter'}), 400
        
    keys_ref = db.reference('keys')
    keys = keys_ref.get()
    
    if keys:
        for key_data in keys.values():
            if key_data.get('serial_main') == serial_main:
                return xor_response({
                    'exists': True,
                    'message': 'Serial main already in use'
                })
    
    return xor_response({
        'exists': False,
        'message': 'Serial main available'
    })

@app.route('/generate_key', methods=['POST'])
@token_required
def generate_key(current_user):
    try:
        data = request.json
        software_type = data.get('software_type')
        serial_main = data.get('serial_main')
        duration = data.get('duration')
        
        # Tính points cần trừ - Key luôn là vĩnh viễn, chỉ tính điểm cho Pro
        is_pro = data.get('is_pro', False)
        pro_duration = data.get('pro_duration', 'Không có')
        
        # Points cho key vĩnh viễn cơ bản
        base_points = 24
        
        # Points cho tính năng Pro
        pro_points_map = {
            "7 ngày": 1,
            "1 tháng": 3,
            "3 tháng": 6,
            "6 tháng": 12,
            "1 năm": 24,
            "Vĩnh viễn": 48
        }
        
        pro_points = pro_points_map.get(pro_duration, 0) if is_pro else 0
        points_to_deduct = base_points + pro_points
        
        # Lấy thông tin user
        users_ref = db.reference('users')
        users = users_ref.get()
        
        user_data = None
        user_id = None
        # Tìm user_id và user_data
        for uid, udata in users.items():
            if udata.get('username') == current_user:
                user_data = udata
                user_id = uid
                break
                
        if not user_data:
            return xor_response({'message': 'User not found'}), 404
            
        # Kiểm tra points nếu không phải admin
        new_points = None
        if user_data.get('role') != 'admin':
            current_points = user_data.get('points', 0)
            if current_points < points_to_deduct:
                return xor_response({'message': 'Not enough points'}), 400
            new_points = current_points - points_to_deduct
            
        # Chỉ cho phép tạo key Cubase PR và MacOS (key chung cho Cubase)
        key = None
        print(f"DEBUG: software_type received = '{software_type}'")  # Debug log
        
        if software_type == "Cubase PR":
            key = "CBPR-" + generate_random_string(16)
            print(f"DEBUG: Generated Cubase PR key: {key}")  # Debug log
        elif software_type == "Cubase MacOS":
            key = "CBMAC-" + generate_random_string(16)
            print(f"DEBUG: Generated Cubase MacOS key: {key}")  # Debug log
        else:
            print(f"DEBUG: Unsupported software_type: '{software_type}'")  # Debug log
            return xor_response({'message': f'Chỉ hỗ trợ tạo key Cubase PR hoặc Cubase MacOS. Bạn đã chọn: {software_type}'}), 400
            
        # Double check để đảm bảo key được tạo đúng format
        if key is None:
            print(f"ERROR: Key is None after processing software_type: '{software_type}'")
            return xor_response({'message': 'Lỗi tạo key'}), 500
            
        if not (key.startswith('CBPR-') or key.startswith('CBMAC-')):
            print(f"ERROR: Key has wrong format: '{key}' for software_type: '{software_type}'")
            return xor_response({'message': f'Key tạo ra không đúng format: {key}'}), 500
            
        print(f"DEBUG: Final key before saving: {key}")  # Debug log
            
        # Lưu key vào database
        timestamp = format_vietnam_time().replace(" ", "_").replace(":", "")
        ref = db.reference(f'active/{current_user}/{timestamp}')
        
        # Tính thời hạn Pro nếu có
        pro_expires_at = None
        if is_pro and pro_duration != "Không có":
            now = get_vietnam_time()
            pro_expires_at = calculate_expiration_date(pro_duration, now)
        
        ref.set({
            'key': key,
            'software_type': software_type,
            'serial_main': serial_main,
            'duration': "Vĩnh viễn",  # Key luôn là vĩnh viễn
            'is_pro': is_pro,
            'pro_duration': pro_duration if is_pro else None,
            'pro_expires_at': format_vietnam_time(pro_expires_at) if pro_expires_at else None,
            'customer_name': data.get('customer_name'),
            'machine_info': data.get('machine_info'),
            'created_at': format_vietnam_time(),
            'created_by': current_user,
            'activated': False
        })

        # Cập nhật points nếu không phải admin
        if user_data.get('role') != 'admin' and new_points is not None:
            users_ref.child(user_id).update({'points': new_points})
            
            # Log hoạt động
            log_ref = db.reference(f'activity_logs/{current_user}/{timestamp}')
            log_ref.set({
                'action': 'generate_key',
                'points_deducted': points_to_deduct,
                'points_remaining': new_points,
                'key': key,
                'timestamp': format_vietnam_time()
            })

        return xor_response({
            'key': key,
            'duration': 'Vĩnh viễn',
            'is_pro': is_pro,
            'pro_duration': pro_duration if is_pro else None,
            'pro_expires_at': format_vietnam_time(pro_expires_at) if pro_expires_at else None,
            'points_deducted': points_to_deduct,
            'points_remaining': new_points if user_data.get('role') != 'admin' else 'unlimited'
        })

    except Exception as e:
        logging.error(f"Error generating key: {str(e)}")
        return xor_response({'message': f'Error: {str(e)}'}), 500

@app.route('/keys', methods=['GET'])
@token_required
def get_keys(current_user):
    """Lấy danh sách keys - user thường chỉ thấy keys của mình, admin có thể thấy tất cả"""
    try:
        # Kiểm tra xem user có quyền admin không
        user_is_admin = is_admin(current_user)
        
        # Lấy tham số để biết admin có muốn xem all keys không
        show_all = request.args.get('all', 'false').lower() == 'true'
        
        if user_is_admin and show_all:
            # Admin xem tất cả keys của mọi user
            all_users_ref = db.reference('active')
            all_users_keys = all_users_ref.get() or {}
            
            # Flatten tất cả keys và thêm thông tin owner
            all_keys = {}
            for username, user_keys in all_users_keys.items():
                if isinstance(user_keys, dict):
                    for key_id, key_data in user_keys.items():
                        if isinstance(key_data, dict):
                            key_data['owner_username'] = username
                            all_keys[key_id] = key_data
            
            return xor_response(all_keys)
        else:
            # User thường hoặc admin không muốn xem all keys
            ref = db.reference(f'active/{current_user}')
            keys = ref.get()
            return xor_response(keys if keys else {})
    
    except Exception as e:
        logging.error(f"Error getting keys: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500


# ================================
# STUDIO ONE KEY LISTING (SOPR-)
# ================================
@app.route('/keys_s1', methods=['GET'])
@token_required
def get_keys_s1(current_user):
    """Lấy danh sách key SOPR- (Studio One). User thường thấy key của mình, admin có thể thấy tất cả (all=true)."""
    try:
        user_is_admin = is_admin(current_user)
        show_all = request.args.get('all', 'false').lower() == 'true'

        current_time = get_vietnam_time()

        def build_key_status(key_data):
            try:
                is_activated = key_data.get('activated')
                status_field = key_data.get('status', '').lower()
                exp_str = key_data.get('expires_at')
                exp_date = None
                if exp_str:
                    try:
                        exp_date = datetime.strptime(exp_str, "%Y-%m-%d %H:%M:%S")
                        exp_date = exp_date.replace(tzinfo=timezone(timedelta(hours=7)))
                    except:
                        pass
                if exp_date:
                    if current_time <= exp_date:
                        return 'active'
                    else:
                        return 'expired'
                else:
                    if is_activated or status_field == 'activated':
                        return 'active'
                    return 'inactive'
            except:
                return 'inactive'

        # Admin xem tất cả
        if user_is_admin and show_all:
            all_users_ref = db.reference('active_s1')
            all_users_keys = all_users_ref.get() or {}

            all_keys = {}
            for username, user_keys in all_users_keys.items():
                if isinstance(user_keys, dict):
                    for key_id, key_data in user_keys.items():
                        if isinstance(key_data, dict):
                            key_data['owner_username'] = username
                            key_data['status'] = build_key_status(key_data)
                            all_keys[key_id] = key_data

            return xor_response(all_keys)

        # User thường hoặc admin không bật all: chỉ lấy key của mình
        ref = db.reference(f'active_s1/{current_user}')
        keys = ref.get() or {}

        # Bổ sung status cho từng key
        for k_id, k_data in list(keys.items()):
            if isinstance(k_data, dict):
                k_data['status'] = build_key_status(k_data)

        return xor_response(keys if keys else {})

    except Exception as e:
        logging.error(f"Error getting S1 keys: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500


@app.route('/keys_s1/<key_id>', methods=['PUT'])
@token_required
def update_key_s1(current_user, key_id):
    """Cập nhật thông tin key SOPR- (Studio One Pro)"""
    try:
        data = request.json
        if not data:
            return xor_response({'message': 'No data provided'}), 400
        
        logging.info(f"Update S1 key request - key_id: {key_id}, user: {current_user}")
        logging.info(f"Update data received: {data}")
        
        user_is_admin = is_admin(current_user)
        
        # Tìm key trong database active_s1
        target_username = None
        key_data = None
        
        if user_is_admin:
            all_users_ref = db.reference('active_s1')
            all_users = all_users_ref.get() or {}
            
            for username, user_keys in all_users.items():
                if isinstance(user_keys, dict) and key_id in user_keys:
                    target_username = username
                    key_data = user_keys[key_id]
                    break
        else:
            target_username = current_user
            active_ref = db.reference(f'active_s1/{current_user}')
            key_data = active_ref.child(key_id).get()
        
        if not key_data or not target_username:
            return xor_response({'message': 'Key not found'}), 404
        
        # Chuẩn bị dữ liệu cập nhật
        update_data = {}
        
        if 'customer_name' in data:
            update_data['customer_name'] = data['customer_name']
        
        if 'software_type' in data:
            update_data['software_type'] = data['software_type']
        
        if 'duration' in data:
            update_data['duration'] = data['duration']
        
        # Cập nhật tính năng Pro
        if 'is_pro' in data:
            is_pro = data['is_pro']
            update_data['is_pro'] = is_pro
            
            if 'pro_duration' in data:
                pro_duration = data['pro_duration']
                update_data['pro_duration'] = pro_duration if is_pro else None
                
                if 'pro_expires_at' in data and data['pro_expires_at']:
                    try:
                        custom_expires_at = data['pro_expires_at']
                        logging.info(f"Received custom pro_expires_at from client: {custom_expires_at}")
                        # Validate format
                        datetime.strptime(custom_expires_at, '%Y-%m-%d %H:%M:%S')
                        # Dùng giá trị từ client (đã tính cộng dồn)
                        update_data['pro_expires_at'] = custom_expires_at
                        logging.info(f"Using client-calculated pro_expires_at: {custom_expires_at}")
                    except ValueError as ve:
                        logging.error(f"Invalid custom pro_expires_at format: {data['pro_expires_at']}, error: {ve}")
                        # Nếu format sai, fallback về tính lại
                        if is_pro and pro_duration and pro_duration != 'Không có' and pro_duration != 'Tùy chỉnh':
                            try:
                                now = get_vietnam_time()
                                pro_expires_at = calculate_expiration_date(pro_duration, now)
                                if pro_expires_at:
                                    update_data['pro_expires_at'] = format_vietnam_time(pro_expires_at)
                                    logging.info(f"Fallback: Calculated pro_expires_at: {update_data['pro_expires_at']}")
                            except Exception as e:
                                logging.error(f"Error calculating pro expiration: {str(e)}")
                                update_data['pro_expires_at'] = None
                        else:
                            update_data['pro_expires_at'] = None
                elif is_pro and pro_duration and pro_duration != 'Không có' and pro_duration != 'Tùy chỉnh':
                    try:
                        now = get_vietnam_time()
                        pro_expires_at = calculate_expiration_date(pro_duration, now)
                        if pro_expires_at:
                            update_data['pro_expires_at'] = format_vietnam_time(pro_expires_at)
                            logging.info(f"Calculated pro_expires_at: {update_data['pro_expires_at']}")
                    except Exception as e:
                        logging.error(f"Error calculating pro expiration: {str(e)}")
                        update_data['pro_expires_at'] = None
                else:
                    update_data['pro_expires_at'] = None
            else:
                update_data['pro_duration'] = None
                update_data['pro_expires_at'] = None
        
        # Cập nhật trạng thái kích hoạt
        if 'status' in data:
            status = data['status']
            if status in ['activated', 'inactive']:
                update_data['status'] = status
                update_data['activated'] = (status == 'activated')
                update_data['is_activated'] = (status == 'activated')
                
                if status == 'inactive' and key_data.get('activated'):
                    update_data['deactivated_at'] = format_vietnam_time()
                    update_data['deactivated_by'] = current_user
        
        # Cập nhật ngày hết hạn
        if 'expiry_date' in data:
            expiry_date = data['expiry_date']
            if expiry_date:
                try:
                    datetime.strptime(expiry_date, '%Y-%m-%d')
                    update_data['expiry_date'] = expiry_date
                    update_data['expires_at'] = f"{expiry_date} 23:59:59"
                except ValueError:
                    return xor_response({'message': 'Invalid date format. Use YYYY-MM-DD'}), 400
            else:
                update_data['expiry_date'] = None
                update_data['expires_at'] = None
        
        if 'edit_note' in data and data['edit_note']:
            update_data['edit_note'] = data['edit_note']
        
        update_data['last_modified'] = format_vietnam_time()
        update_data['modified_by'] = current_user
        
        logging.info(f"Final update data: {update_data}")
        logging.info(f"Updating S1 key {key_id} for user {target_username}")
        
        # Cập nhật vào database active_s1
        target_ref = db.reference(f'active_s1/{target_username}')
        target_ref.child(key_id).update(update_data)
        
        updated_key_data = target_ref.child(key_id).get()
        
        logging.info(f"Updated S1 key data: {updated_key_data}")
        
        return xor_response({
            'message': 'Key updated successfully',
            'key_id': key_id,
            'updated_data': updated_key_data
        })
        
    except Exception as e:
        logging.error(f"Error updating S1 key: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500


@app.route('/search_keys', methods=['GET'])
@token_required
def search_keys(current_user):
    customer_name = request.args.get('customer_name')
    ref = db.reference(f'active/{current_user}')
    keys = ref.get()
    if keys:
        filtered_keys = {k: v for k, v in keys.items() 
                        if v.get('customer_name') == customer_name}
        return xor_response(filtered_keys)
    return xor_response({})

@app.route('/activate_license', methods=['POST'])
def activate_license():
    try:
        data = request.json
        key = data.get('key')
        machine_id = data.get('machine_id')
        hardware_info = data.get('hardware_info')
        
        if not key or not machine_id:
            return xor_response({
                'success': False,
                'message': 'Thiếu thông tin key hoặc machine_id'
            }), 400
            
        # Chỉ cho phép kích hoạt key Cubase PR và MacOS (key chung cho Cubase)
        if key.startswith('CBPR-'):
            software_type = "Cubase PR"
        elif key.startswith('CBMAC-'):
            software_type = "Cubase MacOS"
        else:
            return xor_response({
                'success': False,
                'message': 'Key không hợp lệ (chỉ hỗ trợ CBPR- và CBMAC-)'
            }), 400
        
        # Kiểm tra độ dài key (chỉ kiểm tra có ký tự sau prefix, không giới hạn độ dài cụ thể)
        prefix_parts = key.split('-', 1)
        if len(prefix_parts) < 2 or len(prefix_parts[1]) == 0:
            return xor_response({
                'success': False,
                'message': 'Key không hợp lệ'
            }), 400

        # Kiểm tra key trong database
        keys_ref = db.reference('active')
        all_keys = keys_ref.get() or {}
        
        key_found = False
        key_data = None
        key_path = None
        user_path = None
        
        # Tìm key trong tất cả user
        for user_id, user_keys in all_keys.items():
            for k_id, k_data in user_keys.items():
                if k_data.get('key') == key:
                    key_found = True
                    key_data = k_data
                    key_path = k_id
                    user_path = user_id
                    break
            if key_found:
                break
                
        if not key_found:
            return xor_response({
                'success': False,
                'message': 'Key không hợp lệ'
            }), 400
            
        # Kiểm tra xem key đã hết hạn chưa (nếu đã được kích hoạt trước đó)
        if key_data.get('activated'):
            # Ưu tiên kiểm tra expires_at trước
            if 'expires_at' in key_data:
                expires_at = datetime.strptime(key_data['expires_at'], "%Y-%m-%d %H:%M:%S")
                vietnam_tz = timezone(timedelta(hours=7))
                expires_at = expires_at.replace(tzinfo=vietnam_tz)
                now = get_vietnam_time()
                
                if now > expires_at:
                    return xor_response({
                        'success': False,
                        'message': 'Key đã hết hạn, không thể kích hoạt lại'
                    }), 400
            # Nếu không có expires_at, tính từ activated_at và duration
            elif 'activated_at' in key_data and 'duration' in key_data:
                activated_at = datetime.strptime(key_data['activated_at'], "%Y-%m-%d %H:%M:%S")
                vietnam_tz = timezone(timedelta(hours=7))
                activated_at = activated_at.replace(tzinfo=vietnam_tz)
                
                expires_at = calculate_expiration_date(key_data['duration'], activated_at)
                now = get_vietnam_time()
                
                if expires_at and now > expires_at:
                    return xor_response({
                        'success': False,
                        'message': 'Key đã hết hạn, không thể kích hoạt lại'
                    }), 400
            
        # Kiểm tra xem key đã được kích hoạt chưa và xử lý các trường hợp
        if key_data.get('activated'):
            # Nếu đã kích hoạt trên máy khác
            if key_data.get('machine_id') != machine_id:
                return xor_response({
                    'success': False,
                    'message': 'Key đã được sử dụng trên máy khác'
                }), 400
            
            # Nếu kích hoạt trên cùng máy, kiểm tra xem có hết hạn không
            # Nếu hết hạn thì không cho kích hoạt lại
            if 'expires_at' in key_data:
                expires_at = datetime.strptime(key_data['expires_at'], "%Y-%m-%d %H:%M:%S")
                vietnam_tz = timezone(timedelta(hours=7))
                expires_at = expires_at.replace(tzinfo=vietnam_tz)
                now = get_vietnam_time()
                
                if now > expires_at:
                    return xor_response({
                        'success': False,
                        'message': 'Key đã hết hạn, không thể kích hoạt lại'
                    }), 400
                    
            # Nếu chưa hết hạn và cùng máy, cho phép kích hoạt lại (return thông tin hiện tại)
            return xor_response({
                'success': True,
                'message': 'Key đã được kích hoạt trước đó',
                'data': key_data
            })
        
        # Cập nhật thông tin kích hoạt
        now = get_vietnam_time()
        activation_data = {
            'hardware_info': hardware_info,
            'machine_id': machine_id,
            'activated': True,
            'activated_at': format_vietnam_time(now),
            'software_type': software_type
        }
        
        # Thêm dữ liệu Pro nếu key cũ thiếu
        if 'is_pro' not in key_data:
            activation_data.update({
                'is_pro': False,
                'pro_duration': None,
                'pro_expires_at': None
            })

        # Tính toán và thêm trường expires_at
        if 'duration' in key_data:
            expires_at = calculate_expiration_date(key_data['duration'], now)
            if expires_at:
                activation_data['expires_at'] = format_vietnam_time(expires_at)
                # Log để debug
                print(f"Key: {key}, Duration: {key_data['duration']}")
                print(f"Activated at: {format_vietnam_time(now)}, Expires at: {format_vietnam_time(expires_at)}")
        # Merge với data hiện tại
        key_data.update(activation_data)
        
        # Lưu vào database
        keys_ref.child(f"{user_path}/{key_path}").update(activation_data)
        
        return xor_response({
            'success': True,
            'message': 'Kích hoạt thành công',
            'data': key_data
        })
        
    except Exception as e:
        logging.error(f"Error activating license: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/verify_license', methods=['POST'])
def verify_license():
    try:
        data = request.json
        key = data.get('key')
        machine_id = data.get('machine_id')
        
        if not all([key, machine_id]):
            return xor_response({
                'valid': False,
                'message': 'Thiếu thông tin cần thiết'
            }), 400
        
        # Kiểm tra trong database
        keys_ref = db.reference('active')
        all_keys = keys_ref.get() or {}
        
        for user_id, user_keys in all_keys.items():
            for key_id, key_data in user_keys.items():
                if key_data.get('key') == key:
                    # Kiểm tra machine ID
                    if key_data.get('machine_id') != machine_id:
                        return xor_response({
                            'valid': False,
                            'message': 'License không hợp lệ cho máy tính này'
                        })
                    
                    # Thêm log để debug
                    print(f"Kiểm tra key: {key}")
                    print(f"Dữ liệu key: {key_data}")
                    
                    # Kiểm tra thời hạn sử dụng
                    current_time = datetime.now()
                    print(f"Thời gian hiện tại: {current_time}")
                    
                    # Chuẩn bị dữ liệu trả về - Xử lý backward compatibility
                    is_pro = key_data.get('is_pro', False)
                    pro_duration = key_data.get('pro_duration')
                    pro_expires_at = key_data.get('pro_expires_at')
                    
                    # Nếu key cũ thiếu dữ liệu Pro, tự động cập nhật
                    if 'is_pro' not in key_data:
                        keys_ref.child(f"{user_id}/{key_id}").update({
                            'is_pro': False,
                            'pro_duration': None,
                            'pro_expires_at': None
                        })
                        is_pro = False
                        pro_duration = None
                        pro_expires_at = None
                    
                    response_data = {
                        'valid': True,
                        'message': 'License hợp lệ',
                        'update_license': False,
                        'activated_at': key_data.get('activated_at'),
                        'duration': key_data.get('duration'),
                        'is_pro': is_pro,
                        'pro_duration': pro_duration,
                        'pro_expires_at': pro_expires_at
                    }
                    
                    # Thêm expires_at nếu có
                    if 'expires_at' in key_data:
                        expires_at = datetime.strptime(key_data['expires_at'], "%Y-%m-%d %H:%M:%S")
                        vietnam_tz = timezone(timedelta(hours=7))
                        expires_at = expires_at.replace(tzinfo=vietnam_tz)
                        now = get_vietnam_time()
                        
                        # Thêm log để debug
                        print(f"Kiểm tra key: {key}")
                        print(f"Thời gian hiện tại: {format_vietnam_time(now)}")
                        print(f"Thời gian hết hạn: {format_vietnam_time(expires_at)}")
                        print(f"Đã hết hạn: {now > expires_at}")
                        
                        if now > expires_at:
                            print("License đã hết hạn (từ expires_at)")
                            return xor_response({
                                'valid': False,
                                'message': 'License đã hết hạn',
                                'expires_at': key_data['expires_at']
                            })
                    # Nếu không có expires_at, tính dựa trên activated_at và duration
                    elif 'duration' in key_data and 'activated_at' in key_data:
                        activated_at = datetime.strptime(
                            key_data['activated_at'], 
                            "%Y-%m-%d %H:%M:%S"
                        )
                        vietnam_tz = timezone(timedelta(hours=7))
                        activated_at = activated_at.replace(tzinfo=vietnam_tz)
                        
                        # Sử dụng hàm calculate_expiration_date để đảm bảo nhất quán
                        expires_at = calculate_expiration_date(key_data['duration'], activated_at)
                        now = get_vietnam_time()
                        
                        # Log để debug
                        print(f"Thời gian kích hoạt: {format_vietnam_time(activated_at)}")
                        print(f"Thời hạn: {key_data['duration']}")
                        print(f"Thời gian hết hạn (tính toán): {format_vietnam_time(expires_at) if expires_at else 'None'}")
                        print(f"Đã hết hạn: {now > expires_at if expires_at else False}")
                        
                        if expires_at:
                            expires_at_str = format_vietnam_time(expires_at)
                            response_data['expires_at'] = expires_at_str
                            
                            if now > expires_at:
                                print("License đã hết hạn (từ tính toán)")
                                return xor_response({
                                    'valid': False,
                                    'message': 'License đã hết hạn',
                                    'activated_at': key_data.get('activated_at'),
                                    'duration': key_data.get('duration'),
                                    'expires_at': expires_at_str
                                })
                            
                            # Cập nhật trường expires_at vào database để lần sau không cần tính lại
                            print(f"Cập nhật expires_at: {expires_at_str}")
                            keys_ref.child(f"{user_id}/{key_id}").update({
                                'expires_at': expires_at_str
                            })
                    
                    # Nếu mọi kiểm tra đều thành công, license hợp lệ
                    print("License hợp lệ")
                    
                    # Kiểm tra trạng thái Pro
                    is_pro = key_data.get('is_pro', False)
                    if is_pro:
                        pro_expires_at = key_data.get('pro_expires_at')
                        if pro_expires_at:
                            try:
                                pro_expires = datetime.strptime(pro_expires_at, "%Y-%m-%d %H:%M:%S")
                                vietnam_tz = timezone(timedelta(hours=7))
                                pro_expires = pro_expires.replace(tzinfo=vietnam_tz)
                                now = get_vietnam_time()
                                
                                if now > pro_expires:
                                    # Pro đã hết hạn, cập nhật trạng thái
                                    keys_ref.child(f"{user_id}/{key_id}").update({
                                        'is_pro': False,
                                        'pro_expired': True,
                                        'pro_expired_at': format_vietnam_time(now)
                                    })
                                    response_data.update({
                                        'is_pro': False,
                                        'pro_expired': True
                                    })
                            except ValueError:
                                pass
                    
                    return xor_response(response_data)
        
        # Nếu không tìm thấy key trong database
        print(f"Không tìm thấy key: {key}")
        return xor_response({
            'valid': False,
            'message': 'Không tìm thấy license'
        })
        
    except Exception as e:
        logging.error(f"Error verifying license: {str(e)}")
        print(f"Lỗi khi xác thực license: {str(e)}")
        return xor_response({
            'valid': False,
            'message': f'Lỗi: {str(e)}'
        }), 500

@app.route('/get_user_activity', methods=['GET'])
@token_required
def get_user_activity(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 403
        
    username = request.args.get('username')
    from_date = request.args.get('from_date')
    to_date = request.args.get('to_date')
    
    activity_ref = db.reference(f'activity_logs/{username}' if username else 'activity_logs')
    activities = activity_ref.get()
    
    # Filter by date if specified
    if activities and (from_date or to_date):
        filtered = {}
        for key, activity in activities.items():
            activity_date = datetime.strptime(activity['timestamp'], "%Y-%m-%d %H:%M:%S")
            if from_date and activity_date < datetime.strptime(from_date, "%Y-%m-%d"):
                continue
            if to_date and activity_date > datetime.strptime(to_date, "%Y-%m-%d"):
                continue
            filtered[key] = activity
        activities = filtered
        
    return xor_response(activities)

@app.route('/user_stats', methods=['GET'])
@token_required
def get_user_stats(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 403
        
    users_ref = db.reference('users')
    users = users_ref.get()
    
    stats = {}
    for username, user_data in users.items():
        if user_data.get('role') != 'admin':
            # Get key generation stats
            activity_ref = db.reference(f'activity_logs/{username}')
            activities = activity_ref.get() or {}
            
            # Calculate stats
            total_keys = len([a for a in activities.values() if a['action'] == 'generate_key'])
            points_used = user_data.get('initial_points', 0) - user_data.get('points', 0)
            
            stats[username] = {
                'total_keys_generated': total_keys,
                'points_remaining': user_data.get('points', 0),
                'points_used': points_used,
                'last_activity': max([a['timestamp'] for a in activities.values()]) if activities else None
            }
            
    return xor_response(stats)

@app.route('/keys/<key_id>', methods=['PUT'])
@token_required
def update_key(current_user, key_id):
    """Cập nhật thông tin key - hỗ trợ chỉnh sửa trạng thái và ngày hết hạn"""
    try:
        data = request.json
        if not data:
            return xor_response({'message': 'No data provided'}), 400
        
        logging.info(f"Update key request - key_id: {key_id}, user: {current_user}")
        logging.info(f"Update data received: {data}")
        
        # Kiểm tra xem user có quyền admin không
        user_is_admin = is_admin(current_user)
        
        # Tìm key trong database
        target_username = None
        key_data = None
        
        if user_is_admin:
            # Admin có thể sửa key của bất kỳ user nào
            all_users_ref = db.reference('active')
            all_users = all_users_ref.get() or {}
            
            for username, user_keys in all_users.items():
                if key_id in user_keys:
                    target_username = username
                    key_data = user_keys[key_id]
                    break
        else:
            # User thường chỉ có thể sửa key của chính mình
            target_username = current_user
            active_ref = db.reference(f'active/{current_user}')
            key_data = active_ref.child(key_id).get()
        
        if not key_data or not target_username:
            return xor_response({'message': 'Key not found'}), 404
        
        # Chuẩn bị dữ liệu cập nhật
        update_data = {}
        
        # Cập nhật thông tin cơ bản
        if 'customer_name' in data:
            update_data['customer_name'] = data['customer_name']
        
        if 'software_type' in data:
            update_data['software_type'] = data['software_type']
        
        if 'duration' in data:
            update_data['duration'] = data['duration']
        
        # Cập nhật tính năng Pro
        if 'is_pro' in data:
            is_pro = data['is_pro']
            update_data['is_pro'] = is_pro
            
            # Nếu có pro_duration
            if 'pro_duration' in data:
                pro_duration = data['pro_duration']
                update_data['pro_duration'] = pro_duration if is_pro else None
                
                # Kiểm tra xem có pro_expires_at tùy chỉnh không
                if 'pro_expires_at' in data and data['pro_expires_at']:
                    # Sử dụng pro_expires_at tùy chỉnh từ client
                    try:
                        custom_expires_at = data['pro_expires_at']
                        logging.info(f"Received custom pro_expires_at: {custom_expires_at}")
                        
                        # Validate format
                        datetime.strptime(custom_expires_at, '%Y-%m-%d %H:%M:%S')
                        update_data['pro_expires_at'] = custom_expires_at
                        logging.info(f"Using custom pro_expires_at: {custom_expires_at}")
                    except ValueError as ve:
                        logging.error(f"Invalid custom pro_expires_at format: {data['pro_expires_at']}, error: {ve}")
                        update_data['pro_expires_at'] = None
                elif is_pro and pro_duration and pro_duration != 'Không có' and pro_duration != 'Tùy chỉnh':
                    # Tính toán pro_expires_at từ pro_duration có sẵn
                    try:
                        now = get_vietnam_time()
                        pro_expires_at = calculate_expiration_date(pro_duration, now)
                        if pro_expires_at:
                            update_data['pro_expires_at'] = format_vietnam_time(pro_expires_at)
                            logging.info(f"Calculated pro_expires_at: {update_data['pro_expires_at']}")
                    except Exception as e:
                        logging.error(f"Error calculating pro expiration: {str(e)}")
                        update_data['pro_expires_at'] = None
                else:
                    logging.info(f"Setting pro_expires_at to None - is_pro: {is_pro}, pro_duration: {pro_duration}")
                    update_data['pro_expires_at'] = None
            else:
                update_data['pro_duration'] = None
                update_data['pro_expires_at'] = None
        
        # Cập nhật trạng thái kích hoạt
        if 'status' in data:
            status = data['status']
            if status in ['activated', 'inactive']:
                update_data['status'] = status
                update_data['activated'] = (status == 'activated')
                update_data['is_activated'] = (status == 'activated')
                
                # Nếu chuyển về inactive, ghi log
                if status == 'inactive' and key_data.get('activated'):
                    update_data['deactivated_at'] = format_vietnam_time()
                    update_data['deactivated_by'] = current_user
        
        # Cập nhật ngày hết hạn
        if 'expiry_date' in data:
            expiry_date = data['expiry_date']
            if expiry_date:
                try:
                    # Validate format ngày
                    datetime.strptime(expiry_date, '%Y-%m-%d')
                    update_data['expiry_date'] = expiry_date
                    update_data['expires_at'] = f"{expiry_date} 23:59:59"  # Đặt thời gian cuối ngày
                except ValueError:
                    return xor_response({'message': 'Invalid date format. Use YYYY-MM-DD'}), 400
            else:
                # Xóa ngày hết hạn
                update_data['expiry_date'] = None
                update_data['expires_at'] = None
        
        # Thêm ghi chú chỉnh sửa
        if 'edit_note' in data and data['edit_note']:
            update_data['edit_note'] = data['edit_note']
        
        # Thêm thông tin audit
        update_data['last_modified'] = format_vietnam_time()
        update_data['modified_by'] = current_user
        
        logging.info(f"Final update data: {update_data}")
        logging.info(f"Updating key {key_id} for user {target_username}")
        
        # Cập nhật vào database - sử dụng target_username thay vì current_user
        target_ref = db.reference(f'active/{target_username}')
        target_ref.child(key_id).update(update_data)
        
        # Lấy dữ liệu đã cập nhật để trả về
        updated_key_data = target_ref.child(key_id).get()
        
        logging.info(f"Updated key data: {updated_key_data}")
        
        return xor_response({
            'message': 'Key updated successfully',
            'key_id': key_id,
            'updated_data': updated_key_data
        })
        
    except Exception as e:
        logging.error(f"Error updating key: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/keys/<key_id>', methods=['PATCH'])
@token_required 
def patch_key(current_user, key_id):
    """Alternative endpoint for partial key updates"""
    return update_key(current_user, key_id)

@app.route('/keys/<key_id>', methods=['DELETE'])
@token_required
def delete_key(current_user, key_id):
    try:
        # Kiểm tra xem user có quyền admin không
        user_is_admin = is_admin(current_user)
        
        # Tìm key trong database
        target_username = None
        key_data = None
        
        if user_is_admin:
            # Admin có thể xóa key của bất kỳ user nào
            all_users_ref = db.reference('active')
            all_users = all_users_ref.get() or {}
            
            for username, user_keys in all_users.items():
                if key_id in user_keys:
                    target_username = username
                    key_data = user_keys[key_id]
                    break
        else:
            # User thường chỉ có thể xóa key của chính mình
            target_username = current_user
            active_ref = db.reference(f'active/{current_user}')
            key_data = active_ref.child(key_id).get()
        
        if key_data and target_username:
            # Xóa key
            target_ref = db.reference(f'active/{target_username}')
            target_ref.child(key_id).delete()
            
            logging.info(f"Key {key_id} deleted from user {target_username} by {current_user}")
            return xor_response({'message': 'Key đã được xóa thành công'}), 200
        else:
            return xor_response({'message': 'Key không tồn tại'}), 404

    except Exception as e:
        logging.error(f"Error deleting key: {str(e)}")
        return xor_response({'message': f'Lỗi server: {str(e)}'}), 500


@app.route('/keys_s1/<key_id>', methods=['DELETE'])
@token_required
def delete_key_s1(current_user, key_id):
    """Xóa key SOPR- (Studio One Pro)"""
    try:
        user_is_admin = is_admin(current_user)
        
        # Tìm key trong database active_s1
        target_username = None
        key_data = None
        
        if user_is_admin:
            # Admin có thể xóa key của bất kỳ user nào
            all_users_ref = db.reference('active_s1')
            all_users = all_users_ref.get() or {}
            
            for username, user_keys in all_users.items():
                if isinstance(user_keys, dict) and key_id in user_keys:
                    target_username = username
                    key_data = user_keys[key_id]
                    break
        else:
            # User thường chỉ có thể xóa key của chính mình
            target_username = current_user
            active_ref = db.reference(f'active_s1/{current_user}')
            key_data = active_ref.child(key_id).get()
        
        if key_data and target_username:
            # Xóa key
            target_ref = db.reference(f'active_s1/{target_username}')
            target_ref.child(key_id).delete()
            
            logging.info(f"S1 Key {key_id} deleted from user {target_username} by {current_user}")
            return xor_response({'message': 'Key đã được xóa thành công'}), 200
        else:
            return xor_response({'message': 'Key không tồn tại'}), 404

    except Exception as e:
        logging.error(f"Error deleting S1 key: {str(e)}")
        return xor_response({'message': f'Lỗi server: {str(e)}'}), 500


@app.route('/user/points', methods=['GET'])
@token_required
def get_user_points(current_user):
    try:
        users_ref = db.reference('users')
        users = users_ref.get()
        
        user_data = None
        for user in users.values():
            if user.get('username') == current_user:
                user_data = user
                break
                
        if not user_data:
            return xor_response({'message': 'User not found'}), 404
            
        return xor_response({
            'username': current_user,
            'points': user_data.get('points', 0),
            'role': user_data.get('role'),
            'initial_points': user_data.get('initial_points', 0)
        })
        
    except Exception as e:
        logging.error(f"Error getting user points: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/admin/employees', methods=['GET'])
@token_required
def get_employees(current_user):
    # Kiểm tra quyền admin
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401

    users_ref = db.reference('users')
    users = users_ref.get()
    
    stats = {}
    for username, user_data in users.items():
        if user_data.get('role') != 'admin':
            # Get key generation stats
            activity_ref = db.reference(f'activity_logs/{username}')
            activities = activity_ref.get() or {}
            
            # Calculate stats
            total_keys = len([a for a in activities.values() if a['action'] == 'generate_key'])
            points_used = user_data.get('initial_points', 0) - user_data.get('points', 0)
            
            stats[username] = {
                'full_name': user_data.get('full_name'),
                'points': user_data.get('points', 0),
                'total_keys_generated': total_keys,
                'points_used': points_used,
                'created_at': user_data.get('created_at')
            }
            
    return xor_response(stats)

def add_user(username, password, full_name, points):
    """Helper function to add a new user"""
    try:
        users_ref = db.reference('users')
        
        # Kiểm tra username đã tồn tại chưa
        users = users_ref.get() or {}
        for user in users.values():
            if user.get('username') == username:
                return False
                
        # Hash password
        hashed_password = hashlib.md5(password.encode()).hexdigest()
        
        # Tạo user mới
        new_user = {
            'username': username,
            'password': hashed_password,
            'full_name': full_name,
            'points': points,
            'initial_points': points,
            'role': 'user',
            'created_at': datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }
        
        # Thêm vào database với username làm key
        users_ref.child(username).set(new_user)
        return True
        
    except Exception as e:
        logging.error(f"Error adding user: {str(e)}")
        return False

@app.route('/admin/employees', methods=['POST'])
@token_required
def add_employee(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401

    try:
        data = request.json
        required_fields = ['username', 'password', 'full_name', 'points']
        
        # Validate required fields
        for field in required_fields:
            if field not in data:
                return xor_response({'message': f'Missing {field}'}), 400
                
        # Validate points
        try:
            points = int(data['points'])
            if points < 0:
                return xor_response({'message': 'Points must be non-negative'}), 400
        except ValueError:
            return xor_response({'message': 'Points must be a number'}), 400
            
        # Add user
        if add_user(
            username=data['username'],
            password=data['password'],
            full_name=data['full_name'],
            points=points
        ):
            return xor_response({'message': 'Success'})
            
        return xor_response({'message': 'Username already exists'}), 400
        
    except Exception as e:
        logging.error(f"Error in add_employee: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

def delete_user(username):
    """Helper function to delete a user and all related data"""
    try:
        # Lấy reference đến các node cần xóa
        users_ref = db.reference('users')
        active_ref = db.reference('active')
        activity_logs_ref = db.reference('activity_logs')
        
        # Tìm user_id từ username
        users = users_ref.get() or {}
        user_id = None
        for uid, user_data in users.items():
            if user_data.get('username') == username:
                user_id = uid
                break
                
        if not user_id:
            return False
            
        # Xóa user từ bảng users
        users_ref.child(user_id).delete()
        
        # Xóa tất cả keys của user
        active_ref.child(username).delete()
        
        # Xóa activity logs của user
        activity_logs_ref.child(username).delete()
        
        return True
        
    except Exception as e:
        logging.error(f"Error deleting user {username}: {str(e)}")
        return False

@app.route('/admin/employees/<username>', methods=['DELETE'])
@token_required
def delete_employee(current_user, username):
    # Kiểm tra quyền admin
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    # Không cho phép xóa chính mình
    if current_user == username:
        return xor_response({'message': 'Cannot delete yourself'}), 400
        
    # Kiểm tra xem user cần xóa có tồn tại không
    users_ref = db.reference('users')
    users = users_ref.get() or {}
    user_exists = False
    for user_data in users.values():
        if user_data.get('username') == username:
            user_exists = True
            # Không cho phép xóa admin khác
            if user_data.get('role') == 'admin':
                return xor_response({'message': 'Cannot delete admin users'}), 400
            break
            
    if not user_exists:
        return xor_response({'message': 'User not found'}), 404
        
    # Thực hiện xóa user
    if delete_user(username):
        return xor_response({
            'message': 'Success',
            'deleted_user': username
        })
    
    return xor_response({'message': 'Failed to delete user'}), 500

@app.route('/admin/employees/<username>/keys', methods=['GET'])
@token_required
def get_employee_keys(current_user, username):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401

    ref = db.reference(f'active/{username}')
    keys = ref.get()
    return xor_response(keys if keys else {})

@app.route('/admin/employees/<username>/keys_s1', methods=['GET'])
@token_required
def get_employee_keys_s1(current_user, username):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401

    ref = db.reference(f'active_s1/{username}')
    keys = ref.get()
    return xor_response(keys if keys else {})

@app.route('/admin/employees/<username>/keys_reaper', methods=['GET'])
@token_required
def get_employee_keys_reaper(current_user, username):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401

    ref = db.reference(f'active_reaper/{username}')
    keys = ref.get()
    return xor_response(keys if keys else {})

@app.route('/admin/keys/<key_id>', methods=['DELETE'])
@token_required
def admin_delete_key(current_user, key_id):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401

    try:
        # Tìm và xóa key trong tất cả nhánh: active (Cubase), active_s1 (Studio One), active_reaper (Reaper)
        branches = ['active', 'active_s1', 'active_reaper']
        
        for branch in branches:
            try:
                users_ref = db.reference(branch)
                users = users_ref.get() or {}
                
                for username, user_keys in users.items():
                    if isinstance(user_keys, dict) and key_id in user_keys:
                        db.reference(f'{branch}/{username}/{key_id}').delete()
                        logging.info(f"Admin deleted key {key_id} from branch '{branch}' user '{username}'")
                        return xor_response({'message': 'Success'})
            except Exception as branch_err:
                logging.warning(f"Error searching branch '{branch}': {branch_err}")
                continue
        
        return xor_response({'message': 'Key not found'}), 404

    except Exception as e:
        return xor_response({'message': str(e)}), 500

@app.route('/admin/keys/<key_id>/set_expiration', methods=['POST'])
@token_required
def set_key_expiration(current_user, key_id):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        data = request.json
        expiration_date = data.get('expiration_date')  # Format: YYYY-MM-DD HH:MM:SS
        
        if not expiration_date:
            return xor_response({'message': 'Missing expiration_date parameter'}), 400
            
        # Validate date format
        try:
            expires_at = datetime.strptime(expiration_date, "%Y-%m-%d %H:%M:%S")
            # Đảm bảo múi giờ Việt Nam
            vietnam_tz = timezone(timedelta(hours=7))
            expires_at = expires_at.replace(tzinfo=vietnam_tz)
            expiration_date = format_vietnam_time(expires_at)
        except ValueError:
            return xor_response({'message': 'Invalid date format. Use YYYY-MM-DD HH:MM:SS'}), 400
            
        # Tìm key trong tất cả các user
        keys_ref = db.reference('active')
        all_keys = keys_ref.get() or {}
        
        key_found = False
        for username, user_keys in all_keys.items():
            if key_id in user_keys:
                # Cập nhật thời hạn hết hạn
                keys_ref.child(f"{username}/{key_id}").update({
                    'expires_at': expiration_date
                })
                key_found = True
                break
                
        if not key_found:
            return xor_response({'message': 'Key not found'}), 404
            
        return xor_response({
            'message': 'Expiration date updated successfully',
            'key_id': key_id,
            'expires_at': expiration_date
        })
        
    except Exception as e:
        logging.error(f"Error setting key expiration: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

def is_admin(username):
    users_ref = db.reference('users')
    users = users_ref.get()
    
    if users:
        for user in users.values():
            if user.get('username') == username and user.get('role') == 'admin':
                return True
    return False


@app.route('/admin/upload_update', methods=['POST'])
@token_required
def upload_update(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        # Lấy JSON data từ request
        data = request.get_json()
        if not data:
            return xor_response({'message': 'No data provided'}), 400
            
        version = data.get('version')
        changelog = data.get('changelog', '')
        download_url = data.get('download_url')
        file_id = data.get('file_id')
        file_size = data.get('file_size')
        
        if not version:
            return xor_response({'message': 'Version is required'}), 400
            
        if not download_url or not file_id:
            return xor_response({'message': 'Download URL and File ID are required'}), 400
            
        # Thay thế dấu . bằng _ trong version khi dùng làm path
        safe_version = version.replace('.', '_')
            
        # Lưu thông tin update vào Realtime Database
        updates_ref = db.reference('updates')
        update_data = {
            'version': version,
            'download_url': download_url,
            'file_id': file_id,
            'file_size': file_size,
            'changelog': changelog,
            'release_date': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            'published_by': current_user
        }
        
        # Cập nhật latest và history với key an toàn
        updates_ref.child('latest').set(update_data)
        updates_ref.child('history').child(safe_version).set(update_data)
        
        # Xóa các URL cũ trong latest
        old_versions = updates_ref.child('history').get()
        if old_versions:
            for old_ver_key, old_data in old_versions.items():
                # Chuyển đổi key về format version để so sánh
                old_ver = old_ver_key.replace('_', '.')
                if semver.compare(version, old_ver) > 0:
                    # Xóa file cũ từ Google Drive
                    try:
                        drive_service = build('drive', 'v3', credentials=credentials)
                        drive_service.files().delete(fileId=old_data.get('file_id')).execute()
                    except Exception as e:
                        logging.error(f"Error deleting old file: {str(e)}")
        
        return xor_response({
            'message': 'Update uploaded successfully',
            'data': update_data
        })
        
    except Exception as e:
        logging.error(f"Error uploading update: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/check_update', methods=['GET'])
def check_update():
    try:
        current_version = request.args.get('current_version', '1.0.0')
        logging.info(f"[UPDATE CHECK] Request for version: {current_version}")
        
        updates_ref = db.reference('updates/latest')
        latest_update = updates_ref.get()
        
        if not latest_update:
            return xor_response({
                'update_available': False,
                'message': 'No updates found'
            })
            
        latest_version = latest_update.get('version', '')
        logging.info(f"[UPDATE CHECK] Latest version: {latest_version}")
        
        try:
            if semver.compare(latest_version, current_version) > 0:
                # Sử dụng URL đã lưu trong database thay vì tạo signed URL mới
                return xor_response({
                    'update_available': True,
                    'version': latest_version,
                    'download_url': latest_update.get('download_url'),
                    'file_hash': latest_update.get('file_hash'),
                    'file_size': latest_update.get('file_size'),
                    'changelog': latest_update.get('changelog', ''),
                    'message': 'Update available'
                })
                
            return xor_response({
                'update_available': False,
                'message': 'You have the latest version'
            })
            
        except Exception as e:
            logging.error(f"[UPDATE CHECK] Error: {str(e)}")
            return xor_response({
                'update_available': False,
                'message': f'Error checking update: {str(e)}'
            })
            
    except Exception as e:
        logging.error(f"[UPDATE CHECK] Server error: {str(e)}")
        return xor_response({
            'update_available': False,
            'message': f'Server error: {str(e)}'
        })

@app.route('/admin/updates', methods=['GET'])
@token_required
def get_update_history(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        updates_ref = db.reference('updates/history')
        updates = updates_ref.get()
        
        return xor_response(updates if updates else {})
        
    except Exception as e:
        logging.error(f"Error getting update history: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/admin/updates_v2', methods=['GET'])
@token_required
def get_update_history_v2(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        updates_ref = db.reference('updates_v2/history')
        updates = updates_ref.get()
        
        return xor_response(updates if updates else {})
        
    except Exception as e:
        logging.error(f"Error getting v2 update history: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/admin/check_storage', methods=['GET'])
@token_required
def check_storage(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        updates_ref = db.reference('updates/latest')
        latest_update = updates_ref.get()
        
        if not latest_update:
            return xor_response({'message': 'No update data in database'})
            
        version = latest_update.get('version')
        if not version:
            return xor_response({'message': 'No version info'})
            
        safe_version = version.replace('.', '_')
        storage_path = f'updates/v{safe_version}/update.zip'
        
        blob = storage.bucket.blob(storage_path)
        exists = blob.exists()
        
        return xor_response({
            'version': version,
            'storage_path': storage_path,
            'file_exists': exists,
            'metadata': blob.metadata if exists else None
        })
        
    except Exception as e:
        return xor_response({'message': f'Error: {str(e)}'}), 500

@app.route('/admin/upload_update_v2', methods=['POST'])
@token_required
def upload_update_v2(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        data = request.get_json()
        if not data:
            return xor_response({'message': 'No data provided'}), 400
            
        version = data.get('version')
        changelog = data.get('changelog', '')
        download_url = data.get('download_url')
        file_id = data.get('file_id')
        file_size = data.get('file_size')
        
        if not version:
            return xor_response({'message': 'Version is required'}), 400
            
        if not download_url or not file_id:
            return xor_response({'message': 'Download URL and File ID are required'}), 400
            
        # Thay thế dấu . bằng _ trong version khi dùng làm path
        safe_version = version.replace('.', '_')
            
        # Lưu thông tin update vào Realtime Database
        updates_ref = db.reference('updates_v2')
        update_data = {
            'version': version,
            'download_url': download_url,
            'file_id': file_id,
            'file_size': file_size,
            'changelog': changelog,
            'release_date': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            'published_by': current_user
        }
        
        # Cập nhật latest và history với key an toàn
        updates_ref.child('latest').set(update_data)
        updates_ref.child('history').child(safe_version).set(update_data)
        
        # Xóa các URL cũ trong latest
        old_versions = updates_ref.child('history').get()
        if old_versions:
            for old_ver_key, old_data in old_versions.items():
                # Chuyển đổi key về format version để so sánh
                old_ver = old_ver_key.replace('_', '.')
                if semver.compare(version, old_ver) > 0:
                    # Xóa file cũ từ Google Drive
                    try:
                        drive_service = build('drive', 'v3', credentials=credentials)
                        drive_service.files().delete(fileId=old_data.get('file_id')).execute()
                    except Exception as e:
                        logging.error(f"Error deleting old file: {str(e)}")
        
        return xor_response({
            'message': 'Update uploaded successfully',
            'data': update_data
        })
        
    except Exception as e:
        logging.error(f"Error uploading update: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/check_update_v2', methods=['GET'])
def check_update_v2():
    try:
        current_version = request.args.get('current_version', '1.0.0')
        logging.info(f"[UPDATE CHECK V2] Request for version: {current_version}")
        
        updates_ref = db.reference('updates_v2/latest')
        latest_update = updates_ref.get()
        
        if not latest_update:
            return xor_response({
                'update_available': False,
                'message': 'No updates found'
            })
            
        latest_version = latest_update.get('version', '')
        logging.info(f"[UPDATE CHECK V2] Latest version: {latest_version}")
        
        if semver.compare(latest_version, current_version) > 0:
            return xor_response({
                'update_available': True,
                'version': latest_version,
                'download_url': latest_update.get('download_url'),
                'file_hash': latest_update.get('file_hash'),
                'file_size': latest_update.get('file_size'),
                'changelog': latest_update.get('changelog', ''),
                'message': 'Update available'
            })
        else:
            return xor_response({
                'update_available': False,
                'message': 'You have the latest version'
            })
            
    except Exception as e:
        logging.error(f"[UPDATE CHECK V2] Error: {str(e)}")
        return xor_response({
            'update_available': False,
            'message': f'Error checking update: {str(e)}'
        })

@app.route('/admin/updates_pc', methods=['GET'])
@token_required
def get_update_history_pc(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        updates_ref = db.reference('updates_pc/history')
        updates = updates_ref.get()
        
        return xor_response(updates if updates else {})
        
    except Exception as e:
        logging.error(f"Error getting PC update history: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/admin/check_storage_pc', methods=['GET'])
@token_required
def check_storage_pc(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        updates_ref = db.reference('updates_pc/latest')
        latest_update = updates_ref.get()
        
        if not latest_update:
            return xor_response({'message': 'No update data in database'})
            
        version = latest_update.get('version')
        if not version:
            return xor_response({'message': 'No version info'})
            
        safe_version = version.replace('.', '_')
        storage_path = f'updates_pc/v{safe_version}/update.zip'
        
        blob = storage.bucket.blob(storage_path)
        exists = blob.exists()
        
        return xor_response({
            'version': version,
            'file_exists': exists,
            'storage_path': storage_path
        })
        
    except Exception as e:
        logging.error(f"Error checking PC storage: {str(e)}")
        return xor_response({'message': f'Error: {str(e)}'}), 500

@app.route('/admin/upload_update_pc', methods=['POST'])
@token_required
def upload_update_pc(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        data = request.get_json()
        if not data:
            return xor_response({'message': 'No data provided'}), 400
            
        version = data.get('version')
        changelog = data.get('changelog', '')
        download_url = data.get('download_url')
        file_id = data.get('file_id')
        file_size = data.get('file_size')
        
        if not version:
            return xor_response({'message': 'Version is required'}), 400
            
        if not download_url or not file_id:
            return xor_response({'message': 'Download URL and File ID are required'}), 400
            
        # Thay thế dấu . bằng _ trong version khi dùng làm path
        safe_version = version.replace('.', '_')
            
        # Lưu thông tin update vào Realtime Database
        updates_ref = db.reference('updates_pc')
        update_data = {
            'version': version,
            'download_url': download_url,
            'file_id': file_id,
            'file_size': file_size,
            'changelog': changelog,
            'release_date': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            'published_by': current_user
        }
        
        # Cập nhật latest và history với key an toàn
        updates_ref.child('latest').set(update_data)
        updates_ref.child('history').child(safe_version).set(update_data)
        
        # Xóa các URL cũ trong latest
        old_versions = updates_ref.child('history').get()
        if old_versions:
            for old_ver_key, old_data in old_versions.items():
                # Chuyển đổi key về format version để so sánh
                old_ver = old_ver_key.replace('_', '.')
                if semver.compare(version, old_ver) > 0:
                    # Phiên bản mới lớn hơn, giữ phiên bản mới nhất
                    pass
        
        return xor_response({
            'message': f'Update version {version} uploaded successfully for Cubase PC'
        })
        
    except Exception as e:
        logging.error(f"Error uploading PC update: {str(e)}")
        return xor_response({'message': f'Error: {str(e)}'}), 500

@app.route('/check_update_pc', methods=['GET'])
def check_update_pc():
    try:
        current_version = request.args.get('current_version', '1.0.0')
        logging.info(f"[PC UPDATE CHECK] Request for version: {current_version}")
        
        updates_ref = db.reference('updates_pc/latest')
        latest_update = updates_ref.get()
        
        if not latest_update:
            return xor_response({
                'update_available': False,
                'message': 'No updates found'
            })
            
        latest_version = latest_update.get('version', '')
        logging.info(f"[PC UPDATE CHECK] Latest version: {latest_version}")
        
        if semver.compare(latest_version, current_version) > 0:
            return xor_response({
                'update_available': True,
                'version': latest_version,
                'changelog': latest_update.get('changelog', 'No changelog provided'),
                'download_url': latest_update.get('download_url', ''),
                'file_id': latest_update.get('file_id', ''),
                'file_size': latest_update.get('file_size', 0),
            })
        else:
            return xor_response({
                'update_available': False,
                'message': 'You have the latest version.'
            })
            
    except Exception as e:
        logging.error(f"[PC UPDATE CHECK] Error: {str(e)}")
        return xor_response({
            'update_available': False,
            'message': f'Server error: {str(e)}'
        })

@app.route('/admin/updates_mac', methods=['GET'])
@token_required
def get_update_history_mac(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        updates_ref = db.reference('updates_mac/history')
        updates = updates_ref.get()
        
        return xor_response(updates if updates else {})
        
    except Exception as e:
        logging.error(f"Error getting Mac update history: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/admin/check_storage_mac', methods=['GET'])
@token_required
def check_storage_mac(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        updates_ref = db.reference('updates_mac/latest')
        latest_update = updates_ref.get()
        
        if not latest_update:
            return xor_response({'message': 'No update data in database'})
            
        version = latest_update.get('version')
        if not version:
            return xor_response({'message': 'No version info'})
            
        safe_version = version.replace('.', '_')
        storage_path = f'updates_mac/v{safe_version}/update.zip'
        
        blob = storage.bucket.blob(storage_path)
        exists = blob.exists()
        
        return xor_response({
            'version': version,
            'file_exists': exists,
            'storage_path': storage_path
        })
        
    except Exception as e:
        logging.error(f"Error checking Mac storage: {str(e)}")
        return xor_response({'message': f'Error: {str(e)}'}), 500

@app.route('/admin/upload_update_mac', methods=['POST'])
@token_required
def upload_update_mac(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        data = request.get_json()
        if not data:
            return xor_response({'message': 'No data provided'}), 400
            
        version = data.get('version')
        changelog = data.get('changelog', '')
        download_url = data.get('download_url')
        file_id = data.get('file_id')
        file_size = data.get('file_size')
        
        if not version:
            return xor_response({'message': 'Version is required'}), 400
            
        if not download_url or not file_id:
            return xor_response({'message': 'Download URL and File ID are required'}), 400
            
        # Thay thế dấu . bằng _ trong version khi dùng làm path
        safe_version = version.replace('.', '_')
            
        # Lưu thông tin update vào Realtime Database
        updates_ref = db.reference('updates_mac')
        update_data = {
            'version': version,
            'download_url': download_url,
            'file_id': file_id,
            'file_size': file_size,
            'changelog': changelog,
            'release_date': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            'published_by': current_user
        }
        
        # Cập nhật latest và history với key an toàn
        updates_ref.child('latest').set(update_data)
        updates_ref.child('history').child(safe_version).set(update_data)
        
        # Xóa các URL cũ trong latest
        old_versions = updates_ref.child('history').get()
        if old_versions:
            for old_ver_key, old_data in old_versions.items():
                # Chuyển đổi key về format version để so sánh
                old_ver = old_ver_key.replace('_', '.')
                if semver.compare(version, old_ver) > 0:
                    # Phiên bản mới lớn hơn, giữ phiên bản mới nhất
                    pass
        
        return xor_response({
            'message': f'Update version {version} uploaded successfully for Cubase Mac'
        })
        
    except Exception as e:
        logging.error(f"Error uploading Mac update: {str(e)}")
        return xor_response({'message': f'Error: {str(e)}'}), 500

@app.route('/check_update_mac', methods=['GET'])
def check_update_mac():
    try:
        current_version = request.args.get('current_version', '1.0.0')
        logging.info(f"[MAC UPDATE CHECK] Request for version: {current_version}")
        
        updates_ref = db.reference('updates_mac/latest')
        latest_update = updates_ref.get()
        
        if not latest_update:
            return xor_response({
                'update_available': False,
                'message': 'No updates found'
            })
            
        latest_version = latest_update.get('version', '')
        logging.info(f"[MAC UPDATE CHECK] Latest version: {latest_version}")
        
        if semver.compare(latest_version, current_version) > 0:
            return xor_response({
                'update_available': True,
                'version': latest_version,
                'changelog': latest_update.get('changelog', 'No changelog provided'),
                'download_url': latest_update.get('download_url', ''),
                'file_id': latest_update.get('file_id', ''),
                'file_size': latest_update.get('file_size', 0),
            })
        else:
            return xor_response({
                'update_available': False,
                'message': 'You have the latest version.'
            })
            
    except Exception as e:
        logging.error(f"[MAC UPDATE CHECK] Error: {str(e)}")
        return xor_response({
            'update_available': False,
            'message': f'Server error: {str(e)}'
        })

# =============================================================================
# STUDIO ONE LICENSE ENDPOINTS - Key riêng SOPR-
# =============================================================================

@app.route('/generate_key_s1', methods=['POST'])
@token_required
def generate_key_s1(current_user):
    """Tạo key riêng cho Tool-StudioOne, chỉ prefix SOPR-"""
    try:
        data = request.json
        software_type = data.get('software_type')

        if software_type != "Studio One Pro":
            return xor_response({
                'message': f'Chỉ hỗ trợ tạo key Studio One Pro (SOPR-). Bạn đã chọn: {software_type}'
            }), 400

        serial_main = data.get('serial_main')
        duration = data.get('duration', 'Vĩnh viễn')

        # Tính points cho S1 (có thể điều chỉnh theo nhu cầu)
        is_pro = data.get('is_pro', False)
        pro_duration = data.get('pro_duration', 'Không có')

        base_points = 24
        pro_points_map = {
            "7 ngày": 1,
            "1 tháng": 3,
            "3 tháng": 6,
            "6 tháng": 12,
            "1 năm": 24,
            "Vĩnh viễn": 48
        }
        pro_points = pro_points_map.get(pro_duration, 0) if is_pro else 0
        points_to_deduct = base_points + pro_points

        # Lấy thông tin user
        users_ref = db.reference('users')
        users = users_ref.get()

        user_data = None
        user_id = None
        for uid, udata in users.items():
            if udata.get('username') == current_user:
                user_data = udata
                user_id = uid
                break

        if not user_data:
            return xor_response({'message': 'User not found'}), 404

        new_points = None
        if user_data.get('role') != 'admin':
            current_points = user_data.get('points', 0)
            if current_points < points_to_deduct:
                return xor_response({'message': 'Not enough points'}), 400
            new_points = current_points - points_to_deduct

        # Tạo key SOPR-
        key = "SOPR-" + generate_random_string(16)

        timestamp = format_vietnam_time().replace(" ", "_").replace(":", "")
        # Lưu riêng vào nhánh active_s1 để không lẫn với Cubase
        ref = db.reference(f'active_s1/{current_user}/{timestamp}')

        pro_expires_at = None
        if is_pro and pro_duration != "Không có":
            now = get_vietnam_time()
            pro_expires_at = calculate_expiration_date(pro_duration, now)

        ref.set({
            'key': key,
            'software_type': software_type,
            'serial_main': serial_main,
            'duration': duration,
            'is_pro': is_pro,
            'pro_duration': pro_duration if is_pro else None,
            'pro_expires_at': format_vietnam_time(pro_expires_at) if pro_expires_at else None,
            'customer_name': data.get('customer_name'),
            'machine_info': data.get('machine_info'),
            'created_at': format_vietnam_time(),
            'created_by': current_user,
            'activated': False
        })

        if user_data.get('role') != 'admin' and new_points is not None:
            users_ref.child(user_id).update({'points': new_points})

            log_ref = db.reference(f'activity_logs/{current_user}/{timestamp}')
            log_ref.set({
                'action': 'generate_key_s1',
                'points_deducted': points_to_deduct,
                'points_remaining': new_points,
                'key': key,
                'timestamp': format_vietnam_time()
            })

        return xor_response({
            'key': key,
            'duration': duration,
            'is_pro': is_pro,
            'pro_duration': pro_duration if is_pro else None,
            'pro_expires_at': format_vietnam_time(pro_expires_at) if pro_expires_at else None,
            'points_deducted': points_to_deduct,
            'points_remaining': new_points if user_data.get('role') != 'admin' else 'unlimited'
        })

    except Exception as e:
        logging.error(f"Error generating S1 key: {str(e)}")
        return xor_response({'message': f'Error: {str(e)}'}), 500


@app.route('/activate_license_s1', methods=['POST'])
def activate_license_s1():
    """Kích hoạt license riêng cho Tool-StudioOne, chỉ chấp nhận key SOPR-"""
    try:
        data = request.json
        key = data.get('key')
        machine_id = data.get('machine_id')
        hardware_info = data.get('hardware_info')

        if not key or not machine_id:
            return xor_response({
                'success': False,
                'message': 'Thiếu thông tin key hoặc machine_id'
            }), 400

        # Chỉ chấp nhận key bắt đầu bằng SOPR-
        if key.startswith('SOPR-'):
            software_type = "Studio One Pro"
        else:
            return xor_response({
                'success': False,
                'message': 'Key không hợp lệ (chỉ hỗ trợ SOPR-)'
            }), 400

        # Kiểm tra độ dài key (phần sau prefix phải có ký tự)
        prefix_parts = key.split('-', 1)
        if len(prefix_parts) < 2 or len(prefix_parts[1]) == 0:
            return xor_response({
                'success': False,
                'message': 'Key không hợp lệ'
            }), 400

        # Tìm key trong nhánh active_s1
        keys_ref = db.reference('active_s1')
        all_keys = keys_ref.get() or {}

        key_found = False
        key_data = None
        key_path = None
        user_path = None

        for user_id, user_keys in all_keys.items():
            for k_id, k_data in user_keys.items():
                if k_data.get('key') == key:
                    key_found = True
                    key_data = k_data
                    key_path = k_id
                    user_path = user_id
                    break
            if key_found:
                break

        if not key_found:
            return xor_response({
                'success': False,
                'message': 'Key không hợp lệ'
            }), 400

        # Kiểm tra hết hạn nếu đã kích hoạt trước đó
        if key_data.get('activated'):
            if 'expires_at' in key_data:
                expires_at = datetime.strptime(key_data['expires_at'], "%Y-%m-%d %H:%M:%S")
                vietnam_tz = timezone(timedelta(hours=7))
                expires_at = expires_at.replace(tzinfo=vietnam_tz)
                now = get_vietnam_time()

                if now > expires_at:
                    return xor_response({
                        'success': False,
                        'message': 'Key đã hết hạn, không thể kích hoạt lại'
                    }), 400

            # Nếu đã kích hoạt trên máy khác
            if key_data.get('machine_id') != machine_id:
                return xor_response({
                    'success': False,
                    'message': 'Key đã được sử dụng trên máy khác'
                }), 400

            # Nếu cùng máy và chưa hết hạn -> trả lại thông tin hiện tại
            return xor_response({
                'success': True,
                'message': 'Key đã được kích hoạt trước đó',
                'data': key_data
            })

        # Cập nhật thông tin kích hoạt
        now = get_vietnam_time()
        activation_data = {
            'hardware_info': hardware_info,
            'machine_id': machine_id,
            'activated': True,
            'activated_at': format_vietnam_time(now),
            'software_type': software_type
        }

        if 'duration' in key_data:
            expires_at = calculate_expiration_date(key_data['duration'], now)
            if expires_at:
                activation_data['expires_at'] = format_vietnam_time(expires_at)

        key_data.update(activation_data)
        keys_ref.child(f"{user_path}/{key_path}").update(activation_data)

        return xor_response({
            'success': True,
            'message': 'Kích hoạt thành công',
            'data': key_data
        })

    except Exception as e:
        logging.error(f"Error activating S1 license: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500


@app.route('/verify_license_s1', methods=['POST'])
def verify_license_s1():
    """Xác thực license cho Tool-StudioOne, chỉ chấp nhận key SOPR-"""
    try:
        data = request.json
        key = data.get('key')
        machine_id = data.get('machine_id')

        if not all([key, machine_id]):
            return xor_response({
                'valid': False,
                'message': 'Thiếu thông tin cần thiết'
            }), 400

        if not key.startswith('SOPR-'):
            return xor_response({
                'valid': False,
                'message': 'Key không hợp lệ (chỉ hỗ trợ SOPR-)'
            }), 400

        keys_ref = db.reference('active_s1')
        all_keys = keys_ref.get() or {}

        for user_id, user_keys in all_keys.items():
            for key_id, key_data in user_keys.items():
                if key_data.get('key') == key:
                    if key_data.get('machine_id') != machine_id:
                        return xor_response({
                            'valid': False,
                            'message': 'License không hợp lệ cho máy tính này'
                        })

                    # Kiểm tra hết hạn
                    if 'expires_at' in key_data:
                        expires_at = datetime.strptime(key_data['expires_at'], "%Y-%m-%d %H:%M:%S")
                        vietnam_tz = timezone(timedelta(hours=7))
                        expires_at = expires_at.replace(tzinfo=vietnam_tz)
                        now = get_vietnam_time()

                        if now > expires_at:
                            return xor_response({
                                'valid': False,
                                'message': 'License đã hết hạn',
                                'expires_at': key_data['expires_at']
                            })

                    response_data = {
                        'valid': True,
                        'message': 'License hợp lệ',
                        'update_license': False,
                        'activated_at': key_data.get('activated_at'),
                        'duration': key_data.get('duration'),
                        'is_pro': key_data.get('is_pro', False),
                        'pro_duration': key_data.get('pro_duration'),
                        'pro_expires_at': key_data.get('pro_expires_at')
                    }

                    return xor_response(response_data)

        return xor_response({
            'valid': False,
            'message': 'Không tìm thấy license'
        })

    except Exception as e:
        logging.error(f"Error verifying S1 license: {str(e)}")
        return xor_response({
            'valid': False,
            'message': f'Lỗi: {str(e)}'
        }), 500

# =============================================================================
# STUDIO ONE UPDATE ENDPOINTS - Tool-StudioOne
# =============================================================================

@app.route('/admin/updates_s1', methods=['GET'])
@token_required
def get_update_history_s1(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        updates_ref = db.reference('updates_s1/history')
        updates = updates_ref.get()
        
        return xor_response(updates if updates else {})
        
    except Exception as e:
        logging.error(f"Error getting S1 update history: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/admin/check_storage_s1', methods=['GET'])
@token_required
def check_storage_s1(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        updates_ref = db.reference('updates_s1/latest')
        latest_update = updates_ref.get()
        
        if not latest_update:
            return xor_response({'message': 'No update data in database'})
            
        version = latest_update.get('version')
        if not version:
            return xor_response({'message': 'No version info'})
            
        safe_version = version.replace('.', '_')
        storage_path = f'updates_s1/v{safe_version}/update.7z'
        
        blob = storage.bucket.blob(storage_path)
        exists = blob.exists()
        
        return xor_response({
            'version': version,
            'file_exists': exists,
            'storage_path': storage_path
        })
        
    except Exception as e:
        logging.error(f"Error checking S1 storage: {str(e)}")
        return xor_response({'message': f'Error: {str(e)}'}), 500

@app.route('/admin/upload_update_s1', methods=['POST'])
@token_required
def upload_update_s1(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        data = request.get_json()
        if not data:
            return xor_response({'message': 'No data provided'}), 400
            
        version = data.get('version')
        changelog = data.get('changelog', '')
        download_url = data.get('download_url')
        file_id = data.get('file_id')
        file_size = data.get('file_size')
        
        if not version:
            return xor_response({'message': 'Version is required'}), 400
            
        if not download_url or not file_id:
            return xor_response({'message': 'Download URL and File ID are required'}), 400
            
        # Thay thế dấu . bằng _ trong version khi dùng làm path
        safe_version = version.replace('.', '_')
            
        # Lưu thông tin update vào Realtime Database
        updates_ref = db.reference('updates_s1')
        update_data = {
            'version': version,
            'download_url': download_url,
            'file_id': file_id,
            'file_size': file_size,
            'changelog': changelog,
            'release_date': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            'published_by': current_user
        }
        
        # Cập nhật latest và history với key an toàn
        updates_ref.child('latest').set(update_data)
        updates_ref.child('history').child(safe_version).set(update_data)
        
        # Xóa các URL cũ trong latest
        old_versions = updates_ref.child('history').get()
        if old_versions:
            for old_ver_key, old_data in old_versions.items():
                # Chuyển đổi key về format version để so sánh
                old_ver = old_ver_key.replace('_', '.')
                if semver.compare(version, old_ver) > 0:
                    # Phiên bản mới lớn hơn, giữ phiên bản mới nhất
                    pass
        
        return xor_response({
            'message': f'Update version {version} uploaded successfully for Tool-StudioOne'
        })
        
    except Exception as e:
        logging.error(f"Error uploading S1 update: {str(e)}")
        return xor_response({'message': f'Error: {str(e)}'}), 500

@app.route('/check_update_s1', methods=['GET'])
def check_update_s1():
    try:
        current_version = request.args.get('current_version', '1.0.0')
        logging.info(f"[S1 UPDATE CHECK] Request for version: {current_version}")
        
        updates_ref = db.reference('updates_s1/latest')
        latest_update = updates_ref.get()
        
        if not latest_update:
            return xor_response({
                'update_available': False,
                'message': 'No updates found'
            })
            
        latest_version = latest_update.get('version', '')
        logging.info(f"[S1 UPDATE CHECK] Latest version: {latest_version}")
        
        if semver.compare(latest_version, current_version) > 0:
            return xor_response({
                'update_available': True,
                'version': latest_version,
                'changelog': latest_update.get('changelog', 'No changelog provided'),
                'download_url': latest_update.get('download_url', ''),
                'file_id': latest_update.get('file_id', ''),
                'file_size': latest_update.get('file_size', 0),
            })
        else:
            return xor_response({
                'update_available': False,
                'message': 'You have the latest version.'
            })
            
    except Exception as e:
        logging.error(f"[S1 UPDATE CHECK] Error: {str(e)}")
        return xor_response({
            'update_available': False,
            'message': f'Server error: {str(e)}'
        })

# =============================================================================
# REAPER LICENSE ENDPOINTS - Key riêng RPPR-
# =============================================================================

@app.route('/keys_reaper', methods=['GET'])
@token_required
def get_keys_reaper(current_user):
    """Lấy danh sách key RPPR- (Reaper). User thường thấy key của mình, admin có thể thấy tất cả (all=true)."""
    try:
        user_is_admin = is_admin(current_user)
        show_all = request.args.get('all', 'false').lower() == 'true'

        current_time = get_vietnam_time()

        def build_key_status(key_data):
            try:
                is_activated = key_data.get('activated')
                status_field = key_data.get('status', '').lower()
                exp_str = key_data.get('expires_at')
                exp_date = None
                if exp_str:
                    try:
                        exp_date = datetime.strptime(exp_str, "%Y-%m-%d %H:%M:%S")
                        exp_date = exp_date.replace(tzinfo=timezone(timedelta(hours=7)))
                    except:
                        pass
                if exp_date:
                    if current_time <= exp_date:
                        return 'active'
                    else:
                        return 'expired'
                else:
                    if is_activated or status_field == 'activated':
                        return 'active'
                    return 'inactive'
            except:
                return 'inactive'

        # Admin xem tất cả
        if user_is_admin and show_all:
            all_users_ref = db.reference('active_reaper')
            all_users_keys = all_users_ref.get() or {}

            all_keys = {}
            for username, user_keys in all_users_keys.items():
                if isinstance(user_keys, dict):
                    for key_id, key_data in user_keys.items():
                        if isinstance(key_data, dict):
                            key_data['owner_username'] = username
                            key_data['status'] = build_key_status(key_data)
                            all_keys[key_id] = key_data

            return xor_response(all_keys)

        # User thường hoặc admin không bật all: chỉ lấy key của mình
        ref = db.reference(f'active_reaper/{current_user}')
        keys = ref.get() or {}

        for k_id, k_data in list(keys.items()):
            if isinstance(k_data, dict):
                k_data['status'] = build_key_status(k_data)

        return xor_response(keys if keys else {})

    except Exception as e:
        logging.error(f"Error getting Reaper keys: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500


@app.route('/keys_reaper/<key_id>', methods=['PUT'])
@token_required
def update_key_reaper(current_user, key_id):
    """Cập nhật thông tin key RPPR- (Reaper Pro)"""
    try:
        data = request.json
        if not data:
            return xor_response({'message': 'No data provided'}), 400

        logging.info(f"Update Reaper key request - key_id: {key_id}, user: {current_user}")
        logging.info(f"Update data received: {data}")

        user_is_admin = is_admin(current_user)

        # Tìm key trong database active_reaper
        target_username = None
        key_data = None

        if user_is_admin:
            all_users_ref = db.reference('active_reaper')
            all_users = all_users_ref.get() or {}

            for username, user_keys in all_users.items():
                if isinstance(user_keys, dict) and key_id in user_keys:
                    target_username = username
                    key_data = user_keys[key_id]
                    break
        else:
            target_username = current_user
            active_ref = db.reference(f'active_reaper/{current_user}')
            key_data = active_ref.child(key_id).get()

        if not key_data or not target_username:
            return xor_response({'message': 'Key not found'}), 404

        # Chuẩn bị dữ liệu cập nhật
        update_data = {}

        if 'customer_name' in data:
            update_data['customer_name'] = data['customer_name']

        if 'software_type' in data:
            update_data['software_type'] = data['software_type']

        if 'duration' in data:
            update_data['duration'] = data['duration']

        # Cập nhật tính năng Pro
        if 'is_pro' in data:
            is_pro = data['is_pro']
            update_data['is_pro'] = is_pro

            if 'pro_duration' in data:
                pro_duration = data['pro_duration']
                update_data['pro_duration'] = pro_duration if is_pro else None

                if 'pro_expires_at' in data and data['pro_expires_at']:
                    try:
                        custom_expires_at = data['pro_expires_at']
                        datetime.strptime(custom_expires_at, '%Y-%m-%d %H:%M:%S')
                        update_data['pro_expires_at'] = custom_expires_at
                    except ValueError:
                        if is_pro and pro_duration and pro_duration != 'Không có':
                            try:
                                pro_expires_at = calculate_expiration_date(pro_duration, get_vietnam_time())
                                if pro_expires_at:
                                    update_data['pro_expires_at'] = format_vietnam_time(pro_expires_at)
                            except Exception as calc_err:
                                logging.error(f"Error calculating Reaper pro expiration: {str(calc_err)}")
                                update_data['pro_expires_at'] = None
                        else:
                            update_data['pro_expires_at'] = None
                elif is_pro and pro_duration and pro_duration != 'Không có':
                    try:
                        pro_expires_at = calculate_expiration_date(pro_duration, get_vietnam_time())
                        if pro_expires_at:
                            update_data['pro_expires_at'] = format_vietnam_time(pro_expires_at)
                    except Exception as calc_err:
                        logging.error(f"Error calculating Reaper pro expiration: {str(calc_err)}")
                        update_data['pro_expires_at'] = None
                else:
                    update_data['pro_expires_at'] = None
            else:
                update_data['pro_duration'] = None
                update_data['pro_expires_at'] = None

        # Cập nhật trạng thái kích hoạt
        if 'status' in data:
            status = data['status']
            if status in ['activated', 'inactive']:
                update_data['status'] = status
                update_data['activated'] = (status == 'activated')
                update_data['is_activated'] = (status == 'activated')

                if status == 'inactive' and key_data.get('activated'):
                    update_data['deactivated_at'] = format_vietnam_time()
                    update_data['deactivated_by'] = current_user

        # Cập nhật ngày hết hạn
        if 'expiry_date' in data:
            expiry_date = data['expiry_date']
            if expiry_date:
                try:
                    datetime.strptime(expiry_date, '%Y-%m-%d')
                    update_data['expiry_date'] = expiry_date
                    update_data['expires_at'] = f"{expiry_date} 23:59:59"
                except ValueError:
                    return xor_response({'message': 'Invalid date format. Use YYYY-MM-DD'}), 400
            else:
                update_data['expiry_date'] = None
                update_data['expires_at'] = None

        if 'edit_note' in data and data['edit_note']:
            update_data['edit_note'] = data['edit_note']

        update_data['last_modified'] = format_vietnam_time()
        update_data['modified_by'] = current_user

        # Cập nhật vào database active_reaper
        target_ref = db.reference(f'active_reaper/{target_username}')
        target_ref.child(key_id).update(update_data)

        updated_key_data = target_ref.child(key_id).get()

        return xor_response({
            'message': 'Key updated successfully',
            'key_id': key_id,
            'updated_data': updated_key_data
        })

    except Exception as e:
        logging.error(f"Error updating Reaper key: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500


@app.route('/generate_key_reaper', methods=['POST'])
@token_required
def generate_key_reaper(current_user):
    """Tạo key riêng cho Reaper, chỉ prefix RPPR-"""
    try:
        data = request.json
        software_type = data.get('software_type')

        if software_type != "Reaper Pro":
            return xor_response({
                'message': f'Chỉ hỗ trợ tạo key Reaper Pro (RPPR-). Bạn đã chọn: {software_type}'
            }), 400

        serial_main = data.get('serial_main')
        duration = data.get('duration', 'Vĩnh viễn')

        is_pro = data.get('is_pro', False)
        pro_duration = data.get('pro_duration', 'Không có')

        base_points = 24
        pro_points_map = {
            "7 ngày": 1,
            "1 tháng": 3,
            "3 tháng": 6,
            "6 tháng": 12,
            "1 năm": 24,
            "Vĩnh viễn": 48
        }
        pro_points = pro_points_map.get(pro_duration, 0) if is_pro else 0
        points_to_deduct = base_points + pro_points

        # Lấy thông tin user
        users_ref = db.reference('users')
        users = users_ref.get()

        user_data = None
        user_id = None
        for uid, udata in users.items():
            if udata.get('username') == current_user:
                user_data = udata
                user_id = uid
                break

        if not user_data:
            return xor_response({'message': 'User not found'}), 404

        new_points = None
        if user_data.get('role') != 'admin':
            current_points = user_data.get('points', 0)
            if current_points < points_to_deduct:
                return xor_response({'message': 'Not enough points'}), 400
            new_points = current_points - points_to_deduct

        # Tạo key RPPR-
        key = "RPPR-" + generate_random_string(16)

        timestamp = format_vietnam_time().replace(" ", "_").replace(":", "")
        # Lưu riêng vào nhánh active_reaper để không lẫn với Cubase và Studio One
        ref = db.reference(f'active_reaper/{current_user}/{timestamp}')

        pro_expires_at = None
        if is_pro and pro_duration != "Không có":
            now = get_vietnam_time()
            pro_expires_at = calculate_expiration_date(pro_duration, now)

        ref.set({
            'key': key,
            'software_type': software_type,
            'serial_main': serial_main,
            'duration': duration,
            'is_pro': is_pro,
            'pro_duration': pro_duration if is_pro else None,
            'pro_expires_at': format_vietnam_time(pro_expires_at) if pro_expires_at else None,
            'customer_name': data.get('customer_name'),
            'machine_info': data.get('machine_info'),
            'created_at': format_vietnam_time(),
            'created_by': current_user,
            'activated': False
        })

        if user_data.get('role') != 'admin' and new_points is not None:
            users_ref.child(user_id).update({'points': new_points})

            log_ref = db.reference(f'activity_logs/{current_user}/{timestamp}')
            log_ref.set({
                'action': 'generate_key_reaper',
                'points_deducted': points_to_deduct,
                'points_remaining': new_points,
                'key': key,
                'timestamp': format_vietnam_time()
            })

        return xor_response({
            'key': key,
            'duration': duration,
            'is_pro': is_pro,
            'pro_duration': pro_duration if is_pro else None,
            'pro_expires_at': format_vietnam_time(pro_expires_at) if pro_expires_at else None,
            'points_deducted': points_to_deduct,
            'points_remaining': new_points if user_data.get('role') != 'admin' else 'unlimited'
        })

    except Exception as e:
        logging.error(f"Error generating Reaper key: {str(e)}")
        return xor_response({'message': f'Error: {str(e)}'}), 500


@app.route('/activate_license_reaper', methods=['POST'])
def activate_license_reaper():
    """Kích hoạt license riêng cho Reaper, chỉ chấp nhận key RPPR-"""
    try:
        data = request.json
        key = data.get('key')
        machine_id = data.get('machine_id')
        hardware_info = data.get('hardware_info')

        if not key or not machine_id:
            return xor_response({
                'success': False,
                'message': 'Thiếu thông tin key hoặc machine_id'
            }), 400

        # Chỉ chấp nhận key bắt đầu bằng RPPR-
        if key.startswith('RPPR-'):
            software_type = "Reaper Pro"
        else:
            return xor_response({
                'success': False,
                'message': 'Key không hợp lệ (chỉ hỗ trợ RPPR-)'
            }), 400

        # Kiểm tra độ dài key (phần sau prefix phải có ký tự)
        prefix_parts = key.split('-', 1)
        if len(prefix_parts) < 2 or len(prefix_parts[1]) == 0:
            return xor_response({
                'success': False,
                'message': 'Key không hợp lệ'
            }), 400

        # Tìm key trong nhánh active_reaper
        keys_ref = db.reference('active_reaper')
        all_keys = keys_ref.get() or {}

        key_found = False
        key_data = None
        key_path = None
        user_path = None

        for user_id, user_keys in all_keys.items():
            for k_id, k_data in user_keys.items():
                if k_data.get('key') == key:
                    key_found = True
                    key_data = k_data
                    key_path = k_id
                    user_path = user_id
                    break
            if key_found:
                break

        if not key_found:
            return xor_response({
                'success': False,
                'message': 'Key không hợp lệ'
            }), 400

        # Kiểm tra hết hạn nếu đã kích hoạt trước đó
        if key_data.get('activated'):
            if 'expires_at' in key_data:
                expires_at = datetime.strptime(key_data['expires_at'], "%Y-%m-%d %H:%M:%S")
                vietnam_tz = timezone(timedelta(hours=7))
                expires_at = expires_at.replace(tzinfo=vietnam_tz)
                now = get_vietnam_time()

                if now > expires_at:
                    return xor_response({
                        'success': False,
                        'message': 'Key đã hết hạn, không thể kích hoạt lại'
                    }), 400

            # Nếu đã kích hoạt trên máy khác
            if key_data.get('machine_id') != machine_id:
                return xor_response({
                    'success': False,
                    'message': 'Key đã được sử dụng trên máy khác'
                }), 400

            # Nếu cùng máy và chưa hết hạn -> trả lại thông tin hiện tại
            return xor_response({
                'success': True,
                'message': 'Key đã được kích hoạt trước đó',
                'data': key_data
            })

        # Cập nhật thông tin kích hoạt
        now = get_vietnam_time()
        activation_data = {
            'hardware_info': hardware_info,
            'machine_id': machine_id,
            'activated': True,
            'activated_at': format_vietnam_time(now),
            'software_type': software_type
        }

        if 'duration' in key_data:
            expires_at = calculate_expiration_date(key_data['duration'], now)
            if expires_at:
                activation_data['expires_at'] = format_vietnam_time(expires_at)

        key_data.update(activation_data)
        keys_ref.child(f"{user_path}/{key_path}").update(activation_data)

        return xor_response({
            'success': True,
            'message': 'Kích hoạt thành công',
            'data': key_data
        })

    except Exception as e:
        logging.error(f"Error activating Reaper license: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500


@app.route('/verify_license_reaper', methods=['POST'])
def verify_license_reaper():
    """Xác thực license cho Reaper, chỉ chấp nhận key RPPR-"""
    try:
        data = request.json
        key = data.get('key')
        machine_id = data.get('machine_id')

        if not all([key, machine_id]):
            return xor_response({
                'valid': False,
                'message': 'Thiếu thông tin cần thiết'
            }), 400

        if not key.startswith('RPPR-'):
            return xor_response({
                'valid': False,
                'message': 'Key không hợp lệ (chỉ hỗ trợ RPPR-)'
            }), 400

        keys_ref = db.reference('active_reaper')
        all_keys = keys_ref.get() or {}

        for user_id, user_keys in all_keys.items():
            for key_id, key_data in user_keys.items():
                if key_data.get('key') == key:
                    if key_data.get('machine_id') != machine_id:
                        return xor_response({
                            'valid': False,
                            'message': 'License không hợp lệ cho máy tính này'
                        })

                    # Kiểm tra hết hạn
                    if 'expires_at' in key_data:
                        expires_at = datetime.strptime(key_data['expires_at'], "%Y-%m-%d %H:%M:%S")
                        vietnam_tz = timezone(timedelta(hours=7))
                        expires_at = expires_at.replace(tzinfo=vietnam_tz)
                        now = get_vietnam_time()

                        if now > expires_at:
                            return xor_response({
                                'valid': False,
                                'message': 'License đã hết hạn',
                                'expires_at': key_data['expires_at']
                            })

                    response_data = {
                        'valid': True,
                        'message': 'License hợp lệ',
                        'update_license': False,
                        'activated_at': key_data.get('activated_at'),
                        'duration': key_data.get('duration'),
                        'is_pro': key_data.get('is_pro', False),
                        'pro_duration': key_data.get('pro_duration'),
                        'pro_expires_at': key_data.get('pro_expires_at')
                    }

                    return xor_response(response_data)

        return xor_response({
            'valid': False,
            'message': 'Không tìm thấy license'
        })

    except Exception as e:
        logging.error(f"Error verifying Reaper license: {str(e)}")
        return xor_response({
            'valid': False,
            'message': f'Lỗi: {str(e)}'
        }), 500


# =============================================================================
# REAPER UPDATE ENDPOINTS - Tool-Reaper
# =============================================================================

@app.route('/admin/updates_reaper', methods=['GET'])
@token_required
def get_update_history_reaper(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401

    try:
        updates_ref = db.reference('updates_reaper/history')
        updates = updates_ref.get()

        return xor_response(updates if updates else {})

    except Exception as e:
        logging.error(f"Error getting Reaper update history: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500


@app.route('/admin/check_storage_reaper', methods=['GET'])
@token_required
def check_storage_reaper(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401

    try:
        updates_ref = db.reference('updates_reaper/latest')
        latest_update = updates_ref.get()

        if not latest_update:
            return xor_response({'message': 'No update data in database'})

        version = latest_update.get('version')
        if not version:
            return xor_response({'message': 'No version info'})

        safe_version = version.replace('.', '_')
        storage_path = f'updates_reaper/v{safe_version}/update.zip'

        blob = storage.bucket.blob(storage_path)
        exists = blob.exists()

        return xor_response({
            'version': version,
            'file_exists': exists,
            'storage_path': storage_path
        })

    except Exception as e:
        logging.error(f"Error checking Reaper storage: {str(e)}")
        return xor_response({'message': f'Error: {str(e)}'}), 500


@app.route('/admin/upload_update_reaper', methods=['POST'])
@token_required
def upload_update_reaper(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401

    try:
        data = request.get_json()
        if not data:
            return xor_response({'message': 'No data provided'}), 400

        version = data.get('version')
        changelog = data.get('changelog', '')
        download_url = data.get('download_url')
        file_id = data.get('file_id')
        file_size = data.get('file_size')

        if not version:
            return xor_response({'message': 'Version is required'}), 400

        if not download_url or not file_id:
            return xor_response({'message': 'Download URL and File ID are required'}), 400

        # Thay thế dấu . bằng _ trong version khi dùng làm path
        safe_version = version.replace('.', '_')

        # Lưu thông tin update vào Realtime Database (nhánh updates_reaper)
        updates_ref = db.reference('updates_reaper')
        update_data = {
            'version': version,
            'download_url': download_url,
            'file_id': file_id,
            'file_size': file_size,
            'changelog': changelog,
            'release_date': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            'published_by': current_user
        }

        # Cập nhật latest và history với key an toàn
        updates_ref.child('latest').set(update_data)
        updates_ref.child('history').child(safe_version).set(update_data)

        return xor_response({
            'message': f'Update version {version} uploaded successfully for Reaper'
        })

    except Exception as e:
        logging.error(f"Error uploading Reaper update: {str(e)}")
        return xor_response({'message': f'Error: {str(e)}'}), 500


@app.route('/check_update_reaper', methods=['GET'])
def check_update_reaper():
    try:
        current_version = request.args.get('current_version', '1.0.0')
        logging.info(f"[REAPER UPDATE CHECK] Request for version: {current_version}")

        updates_ref = db.reference('updates_reaper/latest')
        latest_update = updates_ref.get()

        if not latest_update:
            return xor_response({
                'update_available': False,
                'message': 'No updates found'
            })

        latest_version = latest_update.get('version', '')
        logging.info(f"[REAPER UPDATE CHECK] Latest version: {latest_version}")

        if semver.compare(latest_version, current_version) > 0:
            return xor_response({
                'update_available': True,
                'version': latest_version,
                'changelog': latest_update.get('changelog', 'No changelog provided'),
                'download_url': latest_update.get('download_url', ''),
                'file_id': latest_update.get('file_id', ''),
                'file_size': latest_update.get('file_size', 0),
            })
        else:
            return xor_response({
                'update_available': False,
                'message': 'You have the latest version.'
            })

    except Exception as e:
        logging.error(f"[REAPER UPDATE CHECK] Error: {str(e)}")
        return xor_response({
            'update_available': False,
            'message': f'Server error: {str(e)}'
        })


def xor_encrypt(data, key='plskey@lamphatstudio'):
    data_bytes = data.encode('utf-8')
    key_bytes = key.encode('utf-8')
    encrypted = bytes([b ^ key_bytes[i % len(key_bytes)] for i, b in enumerate(data_bytes)])
    return base64.b64encode(encrypted).decode('utf-8')

def xor_decrypt(encoded, key='plskey@lamphatstudio'):
    encrypted = base64.b64decode(encoded)
    key_bytes = key.encode('utf-8')
    decrypted = bytes([b ^ key_bytes[i % len(key_bytes)] for i, b in enumerate(encrypted)])
    return decrypted.decode('utf-8')

# response_text là chuỗi trả về từ server
def safe_xor_decode(response_text):
    # Nếu là JSON, trả về luôn
    if response_text.strip().startswith('{') or response_text.strip().startswith('['):
        return response_text
    # Nếu là base64, giải mã XOR
    try:
        return xor_decrypt(response_text)
    except Exception:
        return response_text

def xor_response(data):
    # Chuyển mọi trường 'message' trong dict (kể cả lồng nhau) sang không dấu
    def remove_vietnamese_accents_recursive(data):
        if isinstance(data, dict):
            for k, v in data.items():
                if k == 'message' and isinstance(v, str):
                    data[k] = unidecode(v)
                else:
                    data[k] = remove_vietnamese_accents_recursive(v)
            return data
        elif isinstance(data, list):
            return [remove_vietnamese_accents_recursive(item) for item in data]
        else:
            return data
    data = remove_vietnamese_accents_recursive(data)
    json_str = json.dumps(data, ensure_ascii=False)
    encoded = xor_encrypt(json_str, key='plskey@lamphatstudio')
    from flask import make_response
    resp = make_response(encoded)
    resp.headers['Content-Type'] = 'text/plain'
    return resp

# =============================================================================
# PRO LICENSE MANAGEMENT - Quản lý tính năng Pro
# =============================================================================

@app.route('/verify_pro_license', methods=['POST'])
def verify_pro_license():
    """Kiểm tra tính năng Pro của key"""
    try:
        data = request.json
        key = data.get('key')
        machine_id = data.get('machine_id')
        
        if not all([key, machine_id]):
            return xor_response({
                'valid': False,
                'message': 'Thiếu thông tin cần thiết'
            }), 400
        
        # Kiểm tra key trong database
        keys_ref = db.reference('active')
        all_keys = keys_ref.get() or {}
        
        for user_id, user_keys in all_keys.items():
            for key_id, key_data in user_keys.items():
                if key_data.get('key') == key:
                    # Kiểm tra machine ID
                    if key_data.get('machine_id') != machine_id:
                        return xor_response({
                            'valid': False,
                            'has_pro': False,
                            'message': 'License không hợp lệ cho máy tính này'
                        })
                    
                    # Kiểm tra trạng thái Pro
                    is_pro = key_data.get('is_pro', False)
                    pro_duration = key_data.get('pro_duration')
                    pro_expires_at = key_data.get('pro_expires_at')
                    
                    response_data = {
                        'valid': True,
                        'has_pro': is_pro,
                        'pro_duration': pro_duration,
                        'pro_expires_at': pro_expires_at,
                        'message': 'License hợp lệ'
                    }
                    
                    # Kiểm tra thời hạn Pro nếu có
                    if is_pro and pro_expires_at:
                        try:
                            expires_at = datetime.strptime(pro_expires_at, "%Y-%m-%d %H:%M:%S")
                            vietnam_tz = timezone(timedelta(hours=7))
                            expires_at = expires_at.replace(tzinfo=vietnam_tz)
                            now = get_vietnam_time()
                            
                            if now > expires_at:
                                # Pro đã hết hạn, cập nhật trạng thái
                                keys_ref.child(f"{user_id}/{key_id}").update({
                                    'is_pro': False,
                                    'pro_expired': True,
                                    'pro_expired_at': format_vietnam_time(now)
                                })
                                response_data.update({
                                    'has_pro': False,
                                    'pro_expired': True,
                                    'message': 'Tính năng Pro đã hết hạn'
                                })
                        except ValueError:
                            pass
                    
                    return xor_response(response_data)
        
        return xor_response({
            'valid': False,
            'has_pro': False,
            'message': 'Không tìm thấy license'
        })
        
    except Exception as e:
        logging.error(f"Error verifying pro license: {str(e)}")
        return xor_response({
            'valid': False,
            'has_pro': False,
            'message': f'Lỗi: {str(e)}'
        }), 500

@app.route('/admin/upgrade_to_pro', methods=['POST'])
@token_required
def upgrade_to_pro(current_user):
    """Admin upgrade key thành Pro"""
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        data = request.json
        key = data.get('key')
        pro_duration = data.get('pro_duration', 'Vĩnh viễn')
        
        if not key:
            return xor_response({'message': 'Missing key parameter'}), 400
            
        # Tìm key trong database
        keys_ref = db.reference('active')
        all_keys = keys_ref.get() or {}
        
        key_found = False
        for user_id, user_keys in all_keys.items():
            for key_id, key_data in user_keys.items():
                if key_data.get('key') == key:
                    # Tính thời hạn Pro
                    now = get_vietnam_time()
                    pro_expires_at = None
                    if pro_duration != "Vĩnh viễn":
                        pro_expires_at = calculate_expiration_date(pro_duration, now)
                    
                    # Cập nhật trạng thái Pro
                    update_data = {
                        'is_pro': True,
                        'pro_duration': pro_duration,
                        'pro_expires_at': format_vietnam_time(pro_expires_at) if pro_expires_at else None,
                        'pro_upgraded_at': format_vietnam_time(now),
                        'pro_upgraded_by': current_user
                    }
                    
                    keys_ref.child(f"{user_id}/{key_id}").update(update_data)
                    key_found = True
                    break
            if key_found:
                break
                
        if not key_found:
            return xor_response({'message': 'Key not found'}), 404
            
        return xor_response({
            'message': 'Key upgraded to Pro successfully',
            'key': key,
            'pro_duration': pro_duration,
            'pro_expires_at': format_vietnam_time(pro_expires_at) if pro_expires_at else None
        })
        
    except Exception as e:
        logging.error(f"Error upgrading to pro: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/admin/revoke_pro', methods=['POST'])
@token_required
def revoke_pro(current_user):
    """Admin thu hồi tính năng Pro"""
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        data = request.json
        key = data.get('key')
        
        if not key:
            return xor_response({'message': 'Missing key parameter'}), 400
            
        # Tìm key trong database
        keys_ref = db.reference('active')
        all_keys = keys_ref.get() or {}
        
        key_found = False
        for user_id, user_keys in all_keys.items():
            for key_id, key_data in user_keys.items():
                if key_data.get('key') == key:
                    # Thu hồi Pro
                    update_data = {
                        'is_pro': False,
                        'pro_duration': None,
                        'pro_expires_at': None,
                        'pro_revoked_at': format_vietnam_time(),
                        'pro_revoked_by': current_user
                    }
                    
                    keys_ref.child(f"{user_id}/{key_id}").update(update_data)
                    key_found = True
                    break
            if key_found:
                break
                
        if not key_found:
            return xor_response({'message': 'Key not found'}), 404
            
        return xor_response({
            'message': 'Pro access revoked successfully',
            'key': key
        })
        
    except Exception as e:
        logging.error(f"Error revoking pro: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/admin/update_old_keys', methods=['POST'])
@token_required
def update_old_keys(current_user):
    """Admin cập nhật các key cũ thiếu dữ liệu Pro"""
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        keys_ref = db.reference('active')
        all_keys = keys_ref.get() or {}
        
        updated_count = 0
        
        for user_id, user_keys in all_keys.items():
            for key_id, key_data in user_keys.items():
                # Kiểm tra nếu key thiếu dữ liệu Pro
                if 'is_pro' not in key_data:
                    # Cập nhật với giá trị mặc định
                    update_data = {
                        'is_pro': False,
                        'pro_duration': None,
                        'pro_expires_at': None,
                        'updated_legacy': True,
                        'updated_legacy_at': format_vietnam_time(),
                        'updated_legacy_by': current_user
                    }
                    
                    keys_ref.child(f"{user_id}/{key_id}").update(update_data)
                    updated_count += 1
        
        return xor_response({
            'message': f'Updated {updated_count} legacy keys successfully',
            'updated_count': updated_count
        })
        
    except Exception as e:
        logging.error(f"Error updating legacy keys: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

# =============================================================================
# SUMMARY - Tóm tắt hệ thống phân quyền Pro
# =============================================================================
# 1. Key vĩnh viễn: Tất cả key đều có thời hạn vĩnh viễn (100 năm)
# 2. Tính năng Pro: Có thể được gán thêm với các thời hạn:
#    - 3 ngày: 1 point
#    - 1 tháng: 3 points  
#    - 3 tháng: 6 points
#    - 6 tháng: 12 points
#    - 1 năm: 24 points
#    - Vĩnh viễn: 48 points
# 3. Cách tính điểm: Base (24 points) + Pro points
# 4. Endpoints:
#    - /generate_key: Tạo key với tùy chọn Pro
#    - /verify_pro_license: Kiểm tra trạng thái Pro
#    - /admin/upgrade_to_pro: Admin upgrade key thành Pro
#    - /verify_license: Kiểm tra license (bao gồm thông tin Pro)
# =============================================================================

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 8000))
    app.run(host="0.0.0.0", port=8000, debug=True)