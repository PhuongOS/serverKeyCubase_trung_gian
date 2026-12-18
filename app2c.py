import build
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
#from storage.cloud_storage import DriveStorage as CloudStorage
import tempfile
from datetime import timedelta
import base64
import json
import storage
from unidecode import unidecode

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
        
    if duration == "1 phút":
        return from_date + timedelta(minutes=1)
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
    
    print(f"Login attempt - Username: {username}, Hashed password: {password}")  # Debug log
    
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
        
        # Tính points cần trừ
        points_map = {
            "1 phút": 0,  # Free for testing
            "1 tháng": 1,
            "3 tháng": 3,
            "6 tháng": 6,
            "1 năm": 12,
            "Vĩnh viễn": 24
        }
        points_to_deduct = points_map.get(duration, 0)
        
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
            
        # Tạo key khác nhau cho từng loại phần mềm
        if software_type == "Cubase v2":
            random_string = generate_random_string(16)
            key = f"CB2-{random_string}"
        else:
            random_string = generate_random_string(16)
            key = f"CB-{random_string}"
            
        # Lưu key vào database
        timestamp = format_vietnam_time().replace(" ", "_").replace(":", "")
        ref = db.reference(f'active/{current_user}/{timestamp}')
        ref.set({
            'key': key,
            'software_type': software_type,
            'serial_main': serial_main,
            'duration': duration,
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
            'points_deducted': points_to_deduct,
            'points_remaining': new_points if user_data.get('role') != 'admin' else 'unlimited'
        })

    except Exception as e:
        logging.error(f"Error generating key: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/keys', methods=['GET'])
@token_required
def get_keys(current_user):
    ref = db.reference(f'active/{current_user}')
    keys = ref.get()
    return xor_response(keys if keys else {})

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
            
        # Kiểm tra prefix của key
        if key.startswith('CB-'):
            software_type = "Cubase"
        elif key.startswith('CB2-'):
            software_type = "Cubase v2"
        else:
            return xor_response({
                'success': False,
                'message': 'Key không hợp lệ'
            }), 400
        
        # Kiểm tra độ dài key (chỉ kiểm tra có ký tự sau prefix, không giới hạn độ dài cụ thể)
        if len(key.split('-', 1)[-1]) == 0:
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
        if key_data.get('activated') and 'activated_at' in key_data and 'duration' in key_data:
            activated_at = datetime.strptime(key_data['activated_at'], "%Y-%m-%d %H:%M:%S")
            duration_map = {
                "1 phút": 1,  # 1 phút
                "1 tháng": 30*24*60,  # 30 ngày tính bằng phút
                "3 tháng": 90*24*60,
                "6 tháng": 180*24*60,
                "1 năm": 365*24*60,
                "Vĩnh viễn": 36500*24*60  # 100 năm tính bằng phút
            }
            
            minutes = duration_map.get(key_data['duration'], 0)
            time_diff = datetime.now() - activated_at
            minutes_passed = time_diff.days * 24 * 60 + time_diff.seconds // 60
            
            if minutes_passed > minutes:
                return xor_response({
                    'success': False,
                    'message': 'Key đã hết hạn, không thể kích hoạt'
                }), 400
            
        # Kiểm tra xem key đã được kích hoạt chưa
        if key_data.get('activated'):
            if key_data.get('machine_id') != machine_id:
                return xor_response({
                    'success': False,
                    'message': 'Key đã được sử dụng trên máy khác'
                }), 400
        
        # Cập nhật thông tin kích hoạt
        now = get_vietnam_time()
        activation_data = {
            'hardware_info': hardware_info,
            'machine_id': machine_id,
            'activated': True,
            'activated_at': format_vietnam_time(now)
        }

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
                    
                    # Chuẩn bị dữ liệu trả về
                    response_data = {
                        'valid': True,
                        'message': 'License hợp lệ',
                        'update_license': False,
                        'activated_at': key_data.get('activated_at'),
                        'duration': key_data.get('duration')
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
                        
                        # Tính thời gian hết hạn dựa trên thời gian kích hoạt và thời hạn
                        expires_at = None
                        duration = key_data['duration']
                        
                        if duration == "1 phút":
                            expires_at = activated_at + timedelta(minutes=1)
                        elif duration == "1 tháng":
                            expires_at = activated_at + timedelta(days=30)
                        elif duration == "3 tháng":
                            expires_at = activated_at + timedelta(days=90)
                        elif duration == "6 tháng":
                            expires_at = activated_at + timedelta(days=180)
                        elif duration == "1 năm":
                            expires_at = activated_at + timedelta(days=365)
                        elif duration == "Vĩnh viễn":
                            expires_at = activated_at + timedelta(days=36500)  # 100 năm
                        
                        # Log để debug
                        print(f"Thời gian kích hoạt: {activated_at}")
                        print(f"Thời hạn: {duration}")
                        print(f"Thời gian hết hạn (tính toán): {expires_at}")
                        print(f"Đã hết hạn: {current_time > expires_at}")
                        
                        if expires_at:
                            expires_at_str = expires_at.strftime("%Y-%m-%d %H:%M:%S")
                            response_data['expires_at'] = expires_at_str
                            
                            if current_time > expires_at:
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

@app.route('/keys/<key_id>', methods=['DELETE'])
@token_required
def delete_key(current_user, key_id):
    try:
        # Lấy reference đến node active của current user
        active_ref = db.reference(f'active/{current_user}')
        
        # Kiểm tra xem key có tồn tại không
        key_data = active_ref.child(key_id).get()
        
        if key_data:
            # Xóa key
            active_ref.child(key_id).delete()
            return xor_response({'message': 'Key đã được xóa thành công'}), 200
        else:
            return xor_response({'message': 'Key không tồn tại'}), 404

    except Exception as e:
        logging.error(f"Error deleting key: {str(e)}")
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

@app.route('/admin/keys/<key_id>', methods=['DELETE'])
@token_required
def admin_delete_key(current_user, key_id):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401

    try:
        # Tìm và xóa key trong tất cả các user
        users_ref = db.reference('active')
        users = users_ref.get()
        
        for username, user_keys in users.items():
            if key_id in user_keys:
                db.reference(f'active/{username}/{key_id}').delete()
                return xor_response({'message': 'Success'})
        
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
            logging.error(f"[UPDATE CHECK V2] Error: {str(e)}")
            return xor_response({
                'update_available': False,
                'message': f'Error checking update: {str(e)}'
            })
            
    except Exception as e:
        logging.error(f"[UPDATE CHECK V2] Server error: {str(e)}")
        return xor_response({
            'update_available': False,
            'message': f'Server error: {str(e)}'
        })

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
        logging.error(f"Error getting update history: {str(e)}")
        return xor_response({'message': f'Server error: {str(e)}'}), 500

@app.route('/admin/check_storage_v2', methods=['GET'])
@token_required
def check_storage_v2(current_user):
    if not is_admin(current_user):
        return xor_response({'message': 'Unauthorized'}), 401
        
    try:
        updates_ref = db.reference('updates_v2/latest')
        latest_update = updates_ref.get()
        
        if not latest_update:
            return xor_response({'message': 'No update data in database'})
            
        version = latest_update.get('version')
        if not version:
            return xor_response({'message': 'No version info'})
            
        safe_version = version.replace('.', '_')
        storage_path = f'updates_v2/v{safe_version}/update.zip'
        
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

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 8000))
    app.run(host="0.0.0.0", port=8000, debug=True)


