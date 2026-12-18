# Cập nhật từ xa THP Pro — hướng dẫn merge + deploy

> Viết 08/09/2026. Đi kèm `update_remote.py` + `tests/test_update_remote.py`.
> Toàn bộ phần mới là **cộng thêm**: một Flask Blueprint. Không sửa dòng nào của
> bản server thật, không đụng một byte nào của database người dùng.

## 0. Vì sao làm kiểu này (đọc trước khi deploy)

Đo được: server đang chạy tại `api.thpteam.sbs` **khác** mọi bản trên đĩa — nó có
`mandatory`, `file_name`, và cả nhánh MoMo `orders`/`payments` mà `app.py`,
`app2.py`, `server.py` **đều không có**. **Deploy đè một bản trên đĩa lên là mất
thanh toán MoMo + trường `mandatory` đang sống.**

Nên phần mới nằm gọn trong `update_remote.py` để anh merge vào **đúng bản đang
chạy**, dù nó ở đâu (host production / git remote riêng). Ba dòng, không hơn.

**Đã sao lưu DB** trước khi làm gì: `backups/pls-key_backup_*.json` (đã cho vào
`.gitignore`, không commit vì chứa key thật).

## 1. Ghép vào server thật — 3 dòng

Tìm chỗ đã có sẵn `app`, `db`, `xor_response`, `token_required`, `is_admin`
(chúng nằm cùng file trong bản hiện tại), thêm ở gần cuối, sau khi `app` đã tạo:

```python
from update_remote import create_update_remote_blueprint
app.register_blueprint(create_update_remote_blueprint(
    db, xor_response, token_required, is_admin))       # san_pham="pc" mặc định
```

Muốn phục vụ cả Studio One / Reaper thì đăng ký thêm, mỗi dòng một sản phẩm:

```python
app.register_blueprint(create_update_remote_blueprint(db, xor_response, token_required, is_admin, san_pham="s1"))
app.register_blueprint(create_update_remote_blueprint(db, xor_response, token_required, is_admin, san_pham="reaper"))
```

Chép `update_remote.py` vào **cùng thư mục** với file server thật. Xong. Các
endpoint cũ (`/check_update_pc`, `/verify_license`, MoMo…) **không đổi gì**.

## 2. Nhánh Firebase — chạm gì, không chạm gì

| Nhánh | Thao tác | Ghi chú |
|---|---|---|
| `updates_pc/channels/<kênh>` | đọc/ghi (mới) | manifest mỗi kênh: stable, beta… |
| `updates_pc/channels_history/<kênh>/<ver>` | ghi (mới) | lịch sử từng bản |
| `updates_pc/rollout/<kênh>` | đọc/ghi (mới) | `{percent}` phát dần |
| `devices/pc/<machine_id>` | đọc/ghi (mới) | máy nào đang ở bản nào |
| `updates_pc/latest`, `updates_pc/history` | **KHÔNG chạm** | client CŨ vẫn đọc qua `/check_update_pc` |
| `users`, `active`, `active_s1`, `active_reaper`, `orders`, `payments` | **KHÔNG chạm** | — |

Bộ test `test_update_remote.py` **khẳng định** điều này: sau khi phát hành, nó so
`latest`/`users`/`active` từng byte trước–sau, và duyệt nhật ký ghi để chắc không
lệnh nào chạm nhánh cũ. 17/17 xanh.

## 3. 🔴 Vá bảo mật — làm CÙNG lúc deploy

Trước khi mở thêm đường phát hành, bịt lỗ token admin (ai đọc chuỗi trong `.exe`
tự ký được token admin, đẩy được gói tới mọi máy). Trên **hạ tầng production**:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"   # sinh chuỗi
# đặt vào env của server (CapRover/Docker/systemd):
JWT_SECRET_KEY="<chuỗi vừa sinh>"
```

Và trong bản server thật, đảm bảo **không** còn default `plskey@lamphatstudio`:

```python
# TỪ:
app.config['SECRET_KEY'] = os.getenv('JWT_SECRET_KEY', 'plskey@lamphatstudio')
# THÀNH: không có default cũ; thiếu biến -> sinh ngẫu nhiên cho lần chạy đó
import secrets
app.config['SECRET_KEY'] = os.getenv('JWT_SECRET_KEY') or secrets.token_urlsafe(48)
```

Hệ quả duy nhất: **admin phải đăng nhập lại** (token cũ hết hiệu lực). Khách
**không ảnh hưởng** — luồng verify/activate license không dùng JWT này.
⚠️ **Không** đổi khoá XOR `plskey@lamphatstudio` — client hardcode nó, đổi là hỏng hết khách.

## 4. Phát hành một bản (đường một-nút)

```bash
# B1) Server tự tải tệp về & băm — anh không phải tự tính sha256
curl -s -X POST https://api.thpteam.sbs/admin/update/pc/compute_sha256 \
  -H "Authorization: Bearer <TOKEN_ADMIN>" -H "Content-Type: application/json" \
  -d '{"download_url":"https://drive.google.com/uc?id=<DRIVE_ID>"}'
#   -> {"sha256":"…64 hex…","file_size":230457086}

# B2) Phát hành lên kênh stable
curl -s -X POST https://api.thpteam.sbs/admin/update/pc/publish \
  -H "Authorization: Bearer <TOKEN_ADMIN>" -H "Content-Type: application/json" \
  -d '{
        "version":"1.8.3", "channel":"stable",
        "download_url":"https://drive.google.com/uc?id=<DRIVE_ID>",
        "file_id":"Cubase_PR_1_8_3.7z", "file_name":"Cubase_PR_1_8_3.7z",
        "file_size":230457086, "sha256":"<64 hex từ B1>",
        "changelog":"…", "mandatory":false,
        "min_supported_version":"1.8.0"
      }'
```

- `download_url` tự được chuẩn hoá về `drive.usercontent.google.com` (client mới
  chỉ nhận host này — mục B trong VIEC-CAN-ANH-DUYET.md).
- Thiếu `sha256` → **bị từ chối** (trừ khi cố ý `allow_no_hash:true`).
- `mandatory:true` → client phải cập nhật, không cho "để sau".
- `min_supported_version` → máy cũ hơn mốc này bị **ép** cập nhật (`force`).

## 5. Phát dần & beta & quay lui

| Muốn | Gọi |
|---|---|
| Chỉ 25% máy nhận (phát dần) | `POST /admin/update/pc/rollout {"channel":"stable","percent":25}` rồi tăng dần lên 100 |
| Kênh beta cho vài máy | publish với `"channel":"beta"`; client cài đặt `channel=beta` mới nhận |
| **Quay lui** về bản cũ khi bản mới hỏng | publish bản cũ với `"allow_downgrade":true` (mặc định client chặn hạ cấp) |
| Xem ai còn ở bản nào | `GET /admin/update/pc/devices` → `phan_bo_phien_ban` |

## 6. 🔧 Việc phía CLIENT — cần build lại `updater.exe` (mục E của spec)

Server xong chưa đủ. `updater.exe` đang giao (04/08) **chưa có** `kiem_ban_tai`.
Lần build lại từ mã hiện tại, sửa các điểm sau trong
`midi_controller/updater_new.py` (tôi làm ở bước tiếp theo nếu anh duyệt):

| # | Sửa | Vì sao |
|---|---|---|
| 1 | Đổi URL `check_for_updates()` từ `/check_update_pc` → `/update/pc/manifest`, thêm `machine_id` + `channel` vào query | Dùng manifest mới có sha256/mandatory/force |
| 2 | Đọc `mandatory`/`force` từ manifest; nếu bật thì **không** cho nút "Để sau" | Bắt buộc cập nhật |
| 3 | Khi manifest có `allow_downgrade:true` thì bỏ qua chặn của `is_newer_version` | Cho phép quay lui |
| 4 | Gọi `POST /update/pc/report_version` lúc mở app; `POST /update/pc/report_result` sau khi cài xong/hỏng | Server biết máy nào ở bản nào |
| 5 | Đặt `BAT_BUOC_MA_BAM_MOI_DUONG = True` trong `kiem_ban_tai.py` sau khi server trả sha256 mọi đường | Bật hàng rào toàn vẹn thật |

⚠️ Cũng là lúc **mục B nổ**: bản build mới có `kiem_ban_tai` sẽ **chặn mọi** URL
`drive.google.com`. Nhờ mục 4 (server tự chuẩn hoá URL) nên chỉ cần đảm bảo mọi
bản phát hành đi qua `/admin/update/pc/publish` là hết lỗi này.

Và **nợ mục F**: chưa test nào chạy `perform_swap`/`revert`/`recover` — phần duy
nhất có thể làm hỏng máy khách. Cần dựng test trên thư mục tạm trước khi phát bản
bắt buộc đầu tiên.

## 7. Deploy — thứ tự an toàn

1. ✅ Sao lưu DB (đã xong: `backups/`).
2. Chép `update_remote.py` + `tests/test_update_remote.py` vào bản server thật.
3. `python -m pytest tests/test_update_remote.py -q` → 15 xanh.
4. Thêm 3 dòng đăng ký blueprint (mục 1) + vá JWT (mục 3).
5. Đặt `JWT_SECRET_KEY` trên env production.
6. Deploy. Kiểm khói: `GET /admin/update/pc/channels` (401 nếu chưa token = auth vẫn sống), `GET /check_update_pc` (vẫn 200 = client cũ không gãy).
7. Publish thử một bản lên `channel:"beta"`, `rollout percent:0`, xác nhận không mái nào nhận nhầm.

## 8. Quay lui nếu hỏng

Blueprint chỉ thêm route + nhánh mới. Gỡ = bỏ 3 dòng đăng ký rồi deploy lại; các
nhánh `channels`/`rollout`/`devices` nằm im, không ảnh hưởng đường cũ. Cần xoá
hẳn dữ liệu mới thì xoá đúng ba nhánh đó — `latest`/`users`/`active` chưa từng bị
chạm nên không có gì để khôi phục.
