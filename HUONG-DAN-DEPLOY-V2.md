# Hướng dẫn chạy Local & Deploy `sever-cubase v2` lên CapRover (qua GitHub)

## 1. Chạy thử trên máy tính (Local)

```powershell
cd B:\Phuong_Data\sever-cubase
$env:ADMIN_PASSWORD="MatKhauAdmin123!"
python run_server_v2.py
```

Mở trình duyệt vào `http://127.0.0.1:5000/admin`:
1. Đăng nhập với `admin` và mật khẩu vừa đặt.
2. Vào tab **Import JSON Backup**, kéo thả tệp `pls-key-default-rtdb-export.json` → bấm **1. Kiểm tra trước (Dry-Run)** → bấm **2. Xác nhận Import vào DB**.
3. Quản lý key, cấp key mới (`+ Cấp Key mới`), gia hạn Pro, chỉ định tài khoản bổ sung Email (`OFF` / `SELECTED` / `ALL`) và xuất báo cáo Excel 5 sheet (`Tong_hop_theo_thang`, `Chi_tiet_giao_dich`, `Chi_tiet_tung_key`, `Tong_hop_theo_khach`, `Gia_Hạn`).

---

## 2. Deploy lên CapRover qua GitHub (`PhuongOS/serverKeyCubase_trung_gian`)

Tệp `captain-definition` tại gốc repo đã trỏ sẵn về `./Dockerfile.v2` (`python:3.12-slim`, `gunicorn --workers 1 --threads 8`, cổng `5000`, đã tích hợp `ProxyFix` cho Nginx HTTPS).

### Bước 1 — Tạo App & Cấu hình HTTP/HTTPS
1. Vào **Apps → Create A New App**:
   - Đặt tên app (ví dụ `server-key-cubase`).
   - **Bắt buộc tick `Has Persistent Data`**.
2. Vào tab **HTTP Settings**:
   - Đặt **`Container HTTP Port`** = **`5000`**.
   - Bấm **Enable HTTPS** và tick **Force HTTPS by redirecting all HTTP traffic to HTTPS**.
   - *(Khi gắn domain thật như `api.thpteam.sbs`)*: trỏ DNS A về IP VPS CapRover → nhập vào **Connect New Domain** → **Enable HTTPS**.

### Bước 2 — Gắn Persistent Volume & Biến Môi trường (Tab **App Configs**)
1. **Instance Count**: giữ **`1`** *(bắt buộc cho SQLite WAL)*.
2. **Persistent Directories** → bấm **Add**:
   - **Path in App**: `/app/data`
   - **Label**: `sever-cubase-v2-data`
3. **Environmental Variables**:
   - `PORT=5000`
   - `DATA_DIR=/app/data`
   - `ADMIN_USERNAME=admin`
   - `ADMIN_PASSWORD=<mật khẩu mạnh>`
   - `SECRET_KEY=<chuỗi ngẫu nhiên 64 ký tự hex>`
   - `COOKIE_SECURE=true`
   - `LPS_ADMIN_URL=https://admin.teamlps.io.vn`
   - `LPS_API_URL=https://api.teamlps.io.vn`
   - `ENABLE_SCHEDULER=true`
   - `BACKUP_HOUR_VN=3`
   - `BACKUP_RETENTION_DAYS=30`
   - `BACKUP_INCLUDE_PASSWORDS=false`
   - *(Tùy chọn)* `LPS_STAFF_EMAIL` và `LPS_STAFF_PASSWORD` (nếu muốn server tự kiểm tra live tài khoản LPS khi xác thực).
4. Bấm **Save & Update**.

### Bước 3 — Kết nối GitHub & Deploy (Tab **Deployment**)
1. Chọn **Method 3: Deploy from Github/Bitbucket/Gitlab**:
   - **Repository**: `https://github.com/PhuongOS/serverKeyCubase_trung_gian.git`
   - **Branch**: `main`
   - **Username / Password (Token)**: để trống nếu repo Public; nếu Private thì điền `PhuongOS` và Personal Access Token (PAT) hoặc dùng SSH key.
2. Bấm **Save & Update** → bấm **Force Build**.
3. *(Tùy chọn)* Copy Webhook URL của CapRover dán vào GitHub → *Settings → Webhooks* để tự động redeploy mỗi lần push lên `main`.

### Bước 4 — Kiểm tra & Nạp Dữ Liệu
1. Mở `https://<domain>/healthz` → xác nhận trả `{"db": "ok", "ok": true, ...}`.
2. Đăng nhập `https://<domain>/admin` → vào **Import JSON Backup** nạp tệp `pls-key-default-rtdb-export.json` (hoặc bản Backup JSON xuất từ máy local).
3. Kiểm tra bền vững Persistent Volume: bấm **Save & Update** (khởi động lại container) trên CapRover → mở lại `/healthz` xác nhận `total_keys` không bị mất.
