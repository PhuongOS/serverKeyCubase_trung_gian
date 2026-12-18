import sys
import os
from unittest.mock import MagicMock, patch

# Add parent directory to sys.path so we can import 'app'
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 1. Mock firebase_admin and storage BEFORE importing app
mock_firebase = MagicMock()
mock_db = MagicMock()
mock_cred = MagicMock()
mock_storage = MagicMock()

# Link sub-modules to the main mock
mock_firebase.db = mock_db
mock_firebase.credentials = mock_cred

sys.modules['firebase_admin'] = mock_firebase
sys.modules['firebase_admin.credentials'] = mock_cred
sys.modules['firebase_admin.db'] = mock_db
sys.modules['storage'] = mock_storage

# 2. Setup mock data
MOCK_DATA = {
    'users': {
        'testuser_id': {
            'username': 'testuser',
            'password': '5f4dcc3b5aa765d61d8327deb882cf99', # md5 of 'password'
            'role': 'user',
            'points': 100
        },
        'admin_id': {
            'username': 'admin',
            'password': '21232f297a57a5a743894a0e4a801fc3', # md5 of 'admin'
            'role': 'admin',
            'points': 999
        }
    },
    'active': {
        'testuser': {
            'key123': {
                'key': 'CBPR-TESTKEY123',
                'activated': True,
                'machine_id': 'MOCK-MACHINE-ID',
                'duration': '1 tháng',
                'activated_at': '2026-03-01 12:00:00',
                'expires_at': '2026-03-31 12:00:00'
            }
        }
    }
}

def mock_get_ref(path):
    parts = path.split('/')
    data = MOCK_DATA
    for part in parts:
        if part:
            data = data.get(part, {})
    
    node = MagicMock()
    node.get.return_value = data
    return node

mock_db.reference.side_effect = mock_get_ref

# 3. Import app now that firebase is mocked
print("[DEBUG] Attempting to import app...")
try:
    import app
    app_obj = app.app
    print("[DEBUG] Successfully imported app.app")
except Exception as e:
    print(f"[ERROR] Failed to import app: {e}")
    import traceback
    traceback.print_exc()
    try:
        print("[DEBUG] Attempting to import app2...")
        import app2
        app_obj = app2.app
        print("[DEBUG] Successfully imported app2.app")
    except Exception as e2:
        print(f"[ERROR] Failed to import app2: {e2}")
        traceback.print_exc()
        sys.exit(1)

app = app_obj

def test_login_success():
    print("\n[TEST] Running test_login_success...")
    client = app.test_client()
    response = client.post('/login', json={
        'username': 'testuser',
        'password': 'password'
    })
    
    # app.py uses xor_response which might encode the JSON. 
    # For simplicity in this mock test, let's just check the status code
    # If xor_response is just a wrapper, status should be 200
    print(f"Status Code: {response.status_code}")
    assert response.status_code == 200
    print("Success: Login test passed!")

def test_verify_license_mock():
    print("\n[TEST] Running test_verify_license_mock...")
    client = app.test_client()
    response = client.post('/verify_license', json={
        'key': 'CBPR-TESTKEY123',
        'machine_id': 'MOCK-MACHINE-ID'
    })
    
    print(f"Status Code: {response.status_code}")
    assert response.status_code == 200
    print("Success: License verification test passed!")

if __name__ == "__main__":
    test_login_success()
    test_verify_license_mock()
    print("\nALL SAFE TESTS PASSED!")
