# Deploy dịch vụ chuyển đổi lên CapRover

Dịch vụ này nhận email khách từ app 2.0.28 và ghi vào `lps_migration/<KEY>` trên **DB chuyển đổi riêng**
(`n8nagent-470308-default-rtdb`, dự án N8nAgent).
**Dịch vụ không cầm khoá `pls-key`**: lộ máy CapRover cũng không đọc/ghi được dữ liệu khách cũ. Server cũ `api.thpteam.sbs` không bị đụng.

## Bước 0 — Chép bảng máy (làm ở máy anh, trước khi deploy)
Dịch vụ đối chiếu key + mã máy với `may/<KEY>` (mã máy **đã băm**) trên DB chuyển đổi. Bảng này chép từ `pls-key/active`
(chỉ đọc bên `pls-key`), cần cả `key.json` lẫn `key-chuyen-doi.json` trong thư mục `sever-cubase`:
```
python chuyen_doi.py xuat-may           # chạy khô: in số key
python chuyen_doi.py xuat-may --that    # ghi may/ lên DB chuyển đổi
```
**Chạy lại `xuat-may --that` mỗi khi admin reset máy cho khách** — chưa chạy lại thì khách đó bị 403 "Key khong thuoc may nay".

## Bước 1 — Tạo app
CapRover → **Apps** → tạo app mới, ví dụ tên `lps-chuyen-doi`. Không cần ổ đĩa bền: dịch vụ không lưu tệp.

## Bước 2 — Biến môi trường
Tab **App Configs** → **Environmental Variables**, thêm **một** biến:

| Biến | Giá trị |
|---|---|
| `FIREBASE_KEY_JSON` | Nội dung tệp `key-chuyen-doi.json`, gộp về một dòng |

Gộp về một dòng (chạy trong thư mục `sever-cubase`), rồi dán kết quả vào ô giá trị:
```
python -c "import json;print(json.dumps(json.load(open('key-chuyen-doi.json'))))"
```
⚠️ **Không dùng `key.json`** (khoá `pls-key`): dịch vụ thấy `project_id` là `pls-key` thì từ chối khởi động.
⚠️ `key-chuyen-doi.json` đọc **và ghi** được toàn bộ dự án N8nAgent. Chỉ dán vào CapRover. Không gửi qua chat hay mail, không commit.

## Bước 3 — Tên miền + HTTPS
Tab **HTTP Settings**:
1. Gắn tên miền anh chọn (ví dụ `thp-chuyen-doi.lps.io.vn`).
2. **Enable HTTPS**.
3. Bật **Force HTTPS**.

App 2.0.28 sẽ ghim đúng địa chỉ này.

## Bước 4 — Deploy
Trong thư mục `dich_vu_chuyen_doi`, đóng gói đúng 5 tệp:
```
tar -cf dich_vu_chuyen_doi.tar captain-definition Dockerfile requirements.txt app.py chuyen_doi_bp.py
```
CapRover → app → tab **Deployment** → **Upload tar file** → chọn `dich_vu_chuyen_doi.tar`.

Container **không lên** nếu thiếu, sai, hoặc là khoá `pls-key`. Điều này cố ý. Log khi đó có `Thieu FIREBASE_KEY_JSON`,
`khoa pls-key` hoặc `ValueError`.

## Bước 5 — Kiểm khói
Ba lệnh dưới **chỉ đọc**, không ghi gì. Thay `<ten-mien>` bằng tên miền ở bước 3.
```
curl https://<ten-mien>/healthz
```
→ `{"ok":true}`
```
curl -X POST https://<ten-mien>/chuyen_doi/trang_thai -H "Content-Type: application/json" -d "{\"key\":\"CBPR-GJ3MWPVBSYTH2TKG\",\"machine_id\":\"MAY-KHAC\"}"
```
→ HTTP 403 `Key khong thuoc may nay` (404 `Key khong dung` nghĩa là chưa làm bước 0).

Lệnh thứ ba là `trang_thai` với key GJ3M và đúng mã máy của nó (lấy trong bản sao lưu). Kết quả mong đợi là 200.

**Không** gọi `/chuyen_doi/dang_ky` bằng key khách thật để thử: lệnh này **ghi** email vào DB chuyển đổi.

## Ghi chú vận hành
- Mỗi IP được tối đa 30 yêu cầu / 60 giây; quá thì trả 429.
- Chỉ chạy **1 worker**, vì giới hạn tần suất nằm trong tiến trình.
- `chuyen_doi.py sao-luu` sao lưu cả `pls-key` lẫn DB chuyển đổi vào `backups/`.
