# Hướng dẫn chạy Local & Deploy `sever-cubase v2` lên CapRover

## 1. Chạy thử trên máy tính (Local)

```powershell
cd B:\Phuong_Data\sever-cubase
$env:ADMIN_PASSWORD="MatKhauAdmin123!"
python run_server_v2.py
```

Mở trình duyệt vào `http://127.0.0.1:5000/admin`:
1. Đăng nhập với `admin` và mật khẩu vừa đặt.
2. Vào tab **Import JSON Backup**, kéo thả tệp `pls-key-default-rtdb-export.json` -> bấm **1. Kiểm tra trước (Dry-Run)** -> kiểm tra số liệu (633 key `Cubase PR`, bỏ qua 28 key MacOS/S1/Reaper) -> bấm **2. Xác nhận Import vào DB**.
3. Kiểm tra danh sách ở tab **Khách hàng & Key** (xem cột **Pro còn lại**, tìm kiếm, bấm vào từng dòng để xem ngăn kéo chi tiết).

## 2. Deploy lên CapRover (Thay thế server cũ `api.thpteam.sbs`)

1. **Tạo App mới trên CapRover** (ví dụ `sever-cubase-v2`), tích chọn **Has Persistent Data**.
2. **Gắn Persistent Directory** trong tab *App Configs*:
   - Path in App: `/app/data`
   - Label: `sever-cubase-v2-data`
3. **Đặt biến môi trường** (theo mẫu `.env.v2.example`):
   - `ADMIN_USERNAME=admin`
   - `ADMIN_PASSWORD=<mật khẩu mạnh>`
   - `SECRET_KEY=<chuỗi ngẫu nhiên 64 ký tự>`
   - `DATA_DIR=/app/data`
   - `COOKIE_SECURE=true`
4. **Đóng gói & Deploy** (sử dụng `Dockerfile.v2` và `captain-definition.v2` đổi tên thành `captain-definition` trong gói tar):
   ```powershell
   # Tạo gói deploy sạch chỉ gồm server_v2 + Dockerfile.v2
   ```
   Bật HTTPS (Force HTTPS) trên CapRover.
5. **Import dữ liệu thật & Kiểm tra Staging:**
   - Truy cập `https://<domain-staging>/admin` -> Import `pls-key-default-rtdb-export.json`.
   - Kiểm tra `GET https://<domain-staging>/healthz` trả `{"ok": true, "total_keys": 633, ...}`.
   - Thử gọi `POST /verify_license` với 1 key đang chạy thật.
6. **Cắt chuyển DNS & Tắt server cũ:**
   - Trỏ domain `api.thpteam.sbs` sang app `sever-cubase-v2` trên CapRover.
   - Theo dõi log xác thực 48–72 giờ (tab *Sao lưu & Nhật ký* + log CapRover), đảm bảo 0 lỗi 500.
   - Tắt hẳn server cũ & ngừng phụ thuộc Firebase `pls-key`.
