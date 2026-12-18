# Kế hoạch chuyển khách từ server cũ (sever-cubase) sang LPS Center

> Viết 01/11/2026. **Bản nháp — chờ anh duyệt.** Chưa ghi gì lên hệ thống nào.
> Nhãn: **[đo]** = đã đo trên dữ liệu/API thật · **[đoán]** = suy ra, chưa kiểm.

## 1. Hiện trạng hai bên

### Server cũ (Flask + Firebase `pls-key`)
Số liệu từ bản sao lưu 08/09/2026 **[đo]**. Lúc làm thật phải sao lưu lại bản mới nhất.

| Nhánh | Số key | Đã kích hoạt | Có Pro | Pro còn hạn tại 01/11 | Pro vĩnh viễn | Pro hết hạn |
|---|---|---|---|---|---|---|
| `active` (Cubase PR 503, Mac 2) | 505 | 469 | 328 | 212 | 10 | 106 |
| `active_s1` (Studio One) | 20 | 18 | 20 | 8 | 3 | 9 |
| `active_reaper` | 5 | 5 | 5 | 5 | 0 | 0 |

Mỗi key gồm: `key` (CBPR-/CBMAC-…), `machine_id` (HWID của **app cũ**), `hardware_info`,
`duration` (gần như luôn "Vĩnh viễn"), `is_pro`, `pro_expires_at`, `status`
(`inactive` = admin **reset máy**, không phải thu hồi — xem mục 6), `customer_name` (chỉ là tên gõ tay).

**Điểm mấu chốt:** khách cũ **không có tài khoản, không có email**. Danh tính duy nhất
của họ là *chuỗi key + máy đã kích hoạt*. Ngoài ra có 3 tài khoản `users` (1 admin,
2 đại lý dùng `points`), cùng 4 đơn `orders`/`payments` MoMo.

### Server mới (LPS Center API, 470 endpoint)
Đọc từ `https://admin.teamlps.io.vn/api/docs-json` **[đo]**:

- Khách là **tài khoản email**. Họ tự đăng ký (`/api/auth/sign-up` → mã 6 số → `/verify`).
  **Không có API nào cho admin tạo tài khoản khách.** `enterprise-onboard` dành cho
  khách doanh nghiệp, không phù hợp với 500 khách lẻ.
- License gắn với `userId`. **Key do server tự sinh** (`POST /api/licenses`), không
  giữ lại được chuỗi CBPR- cũ.
- Máy đăng ký qua Launcher (`/api/launcher/devices/register`: licenseKey + fingerprint
  do Launcher tự tính). HWID cũ **không dùng lại được**. Khách sẽ kích hoạt lại một lần
  trên Launcher, và `maxDevices` giữ đúng quyền "1 máy".
- Các công cụ để cấp quyền:
  - `POST /api/admin/customers/{id}/quick-grant-license`: cấp license cho một khách
    (`durationDays` để trống nghĩa là vĩnh viễn).
  - `POST /api/admin/marketplace/orders/manual`: tạo đơn có `tierId`, `markPaid`,
    `amountVnd: 0`, `paymentMethod`, `note`. Dùng khi cần gắn **gói**.
  - `POST /api/admin/import/licenses`: nhập hàng loạt từ CSV
    (`softwareChildId,userId,maxDevices,durationDays`). **Bắt buộc phải có userId**.
  - `PATCH /api/licenses/{id}`: đặt `expiresAt` chính xác (`null` = vĩnh viễn).
- Tính năng Pro do **cờ Remote Config theo gói** quyết định (`/api/admin/apps/{id}/remote-config`,
  `plan-tiers`). Token phiên không chứa gói.

## 2. Khoảng trống phải lấp

| Cũ | Mới | Hệ quả |
|---|---|---|
| Key không gắn người | License gắn tài khoản email | Không chuyển tự động 1-1 được. Khách phải **tự tạo tài khoản rồi "nhận" key cũ**. |
| Chuỗi key CBPR-… | Key do server sinh | Chỉ dùng key cũ làm **bằng chứng sở hữu** lúc nhận, không mang sang. |
| HWID app cũ | Fingerprint Launcher | Khách kích hoạt lại máy một lần trên Launcher. |
| 1 key = bản vĩnh viễn + Pro có hạn riêng | 1 license có **một** `expiresAt` | Phải tách: license nền vĩnh viễn và Pro có hạn (xem mục 3, quyết định Q2). |
| Đại lý trừ `points` để tạo key | Staff/role + đơn hàng | Không chuyển `points`, chỉ chuyển tài khoản đại lý thành STAFF. |

## 3. Hướng đề xuất: "nhận key cũ" (claim), chạy song song

Quy tắc giữ quyền lợi khách, áp cho mọi key:

| Trạng thái key cũ | Cấp trên LPS |
|---|---|
| `status = inactive` | **Vẫn cấp** — chỉ là admin reset máy (sửa 01/11, mục 6) |
| Bản nền "Vĩnh viễn" | License **vĩnh viễn**, `maxDevices = 1` |
| Bản nền có hạn (`expires_at` < năm 2100, 18 key) | License hết hạn đúng ngày `expires_at` cũ |
| Bản nền đã hết hạn (3 key) | Không cấp — `verify_license` cũ cũng đang từ chối |
| Pro còn hạn | Pro hết hạn **đúng ngày `pro_expires_at` cũ** (đã chốt: không cộng bù). |
| Pro vĩnh viễn | Pro vĩnh viễn |
| Pro đã hết hạn | Chỉ cấp bản nền. Có thể tặng coupon gia hạn qua `/api/admin/renewals/{id}/gift-coupon`. |
| Key chưa kích hoạt (38) | Vẫn cấp, vì khách đã trả tiền. |

**Chống nhận trùng:** khi key được nhận, ghi `migrated_to = {lpsUserId, licenseId, at}`
vào **một nhánh Firebase mới** `migration/<key>`. Không sửa nhánh `active*` nên app cũ
vẫn chạy bình thường. Mỗi key chỉ nhận được một lần.

**Song song:** server cũ vẫn chạy để app cũ không bị gãy. Ngừng **tạo key mới** trên
server cũ, khách mới đi thẳng sang LPS. Đặt hạn chót, ví dụ 3–6 tháng, rồi mới tắt.

### Đã chốt (01/11/2026)

- **Q1 → (a)** Khách nhận key qua hỗ trợ, nhân viên chạy script.
- **Q2 → (b)** Một sản phẩm, hai gói Basic/Pro. **Điều kiện tiên quyết** (task T1b): kiểm trên
  Admin xem khi gói Pro hết hạn thì license có tự về Basic không. Nếu không, khách sẽ mất bản
  vĩnh viễn. Khi đó dừng lại và báo anh trước khi làm T2.
- **Q3 →** Giữ đúng ngày `pro_expires_at` cũ, **không cộng bù**. Thời gian chạy song song chưa chốt.

### Các phương án đã cân nhắc

- **Q1. Khách "nhận key" bằng cách nào?**
  - (a) *Qua hỗ trợ (khuyên dùng để bắt đầu).* Khách tạo tài khoản LPS rồi gửi email và
    key cũ cho hỗ trợ. Nhân viên chạy script `chuyen_doi.py nhan <key> <email>`, script tự
    tra key → tìm khách theo email → cấp license → ghi `migration/`. Không cần sửa backend
    LPS. Khoảng 500 khách nên làm được.
  - (b) *Tự phục vụ.* Thêm endpoint "đổi key cũ" vào backend LPS. Chỉ làm được nếu anh có
    mã nguồn backend LPS.
- **Q2. Pro thể hiện thế nào trên LPS?** Cần anh xem trên Admin (hoặc gửi file
  `export/licenses` CSV) để biết license có lưu gói (tier) không:
  - (a) Hai sản phẩm con: "THP Cubase" (vĩnh viễn) và "THP Cubase Pro" (có hạn). App bật
    Pro khi có license Pro. Đơn giản, không phụ thuộc cơ chế hạ gói.
  - (b) Một sản phẩm, hai gói (Basic/Pro) trong Plan Group. Gọn hơn, nhưng **chưa rõ** khi
    Pro hết hạn thì license có tự về Basic hay bị khoá luôn **[đoán]**. Nếu bị khoá thì
    khách mất bản vĩnh viễn, sai quyền lợi.
- **Q3. Thời gian chạy song song** và có cộng bù ngày Pro hay không.

## 4. Roadmap (sau khi duyệt)

- [x] **T0. Sao lưu mới nhất** Firebase `pls-key` (đọc toàn bộ, lưu vào `backups/`, không commit).
      *Nghiệm thu 01/11:* `python chuyen_doi.py sao-luu` tạo `backups/pls-key_backup_20261101_134141.json`
      với 593 key (Cubase 568, S1 20, Reaper 5), nhiều hơn bản 08/09 63 key. Chỉ đọc, không ghi Firebase.
- [ ] **T1. Dựng danh mục trên Admin LPS** *(anh làm, hoặc tôi làm khi được phép từng lần)*:
      sản phẩm con Cubase PR / Cubase Mac / Studio One / Reaper (+ Pro theo Q2), cờ Remote Config.
- [x] **T1 (chỉ Cubase PR, 01/11 — anh chốt làm Cubase PR trước, S1/Reaper để sau).** Đã có sẵn trên
      Admin **[đo, đọc API khi anh đăng nhập]**: sản phẩm con `lps-livevocal`
      (`bfa41d88-1cc1-4b7e-aedf-1a6b841c62c9`), listing `e8a90f5a-…` gắn plan group `83ebb3eb-…` gồm
      "Gói cơ bản" (`4353cf3f-a06b-43b0-b456-e96efec58d6d`, level 1) và "Gói nâng cao"
      (`25798913-814b-4ee8-b3c9-5ec31c4917ce`, level 2). Remote Config `tierOverrides`: nâng cao bật đủ
      11 cờ `lv_*`, cơ bản tắt hết. Hai gói đang là **30 ngày / 20.000đ** (giá thử).
- [x] **T1b — kết quả: gói Pro hết hạn thì license bị KHOÁ HẲN, không về Basic** *(đọc cấu trúc API thật,
      chưa chạy thử đến lúc hết hạn)*. Mỗi license chỉ có **một** `tierId` và **một** `expiresAt`, trạng
      thái chỉ gồm ACTIVE/PAUSED/SUSPENDED/REVOKED/EXPIRED. Không có trường "gói lùi về". Admin cũng
      **không có API nào đổi `tierId`** của license đang có: `PATCH /api/licenses/{id}` chỉ nhận
      maxDevices/maxSessions/expiresAt, và gói chỉ đổi được khi khách tự đặt đơn UPGRADE (đi lên).
      → Theo đúng điều kiện đã ghi, **dừng lại trước T2-ghi** để anh chọn lại cách thể hiện Pro.
- [ ] ~~**T1b. Kiểm cơ chế hết hạn gói Pro**~~ (đã trả lời ở trên) *(anh làm trên Admin, hoặc gửi tôi file CSV
      `export/licenses`)*: cấp thử một license gói Pro hết hạn sau 1 ngày cho một tài khoản test,
      rồi xem nó về Basic hay bị khoá. **Nếu bị khoá thì dừng lại, xem lại Q2.**
- [x] **T2. Script `chuyen_doi.py`** (chỉ đọc Firebase, ghi LPS và nhánh `migration/`):
      - [x] `bao-cao <backup>`: ghi bảng ánh xạ ra `backups/*_anh-xa.csv` để anh soát, **không ghi gì**;
      - [x] `nhan <backup> <key> <email>`: **chạy khô**. Tìm key, chặn key đã nhận, tính quyền, in việc sẽ làm;
      - [x] test: `tests/test_chuyen_doi.py`, 10/10 xanh;
      - [x] **phần ghi thật, chỉ Cubase PR** (01/11, sau T1b, anh chọn "thu hồi + cấp lại"):
        - `nhan <key> <email> --that`: nhân viên tự gõ tài khoản admin LPS. Script tìm khách đúng email
          (khách phải tự đăng ký trước), ghi `migration/<key>` = DANG_CAP, tạo **đơn thủ công CASH 0đ**
          gắn gói, đặt `expiresAt` = hạn bản nền (vĩnh viễn → null), rồi ghi XONG + license_id.
          Có Pro thì cấp "Gói nâng cao". Pro có hạn thì lưu `pro_den`.
        - `ha-cap [--that]`: chạy **hằng ngày**. Tìm key có `pro_den` đã qua, cấp license "Gói cơ bản"
          mới **trước**, rồi mới thu hồi license nâng cao. Ghi DA_HA_CAP.
        - Chống cấp trùng: key đã có `migration/<key>` (kể cả đang dở) thì bị từ chối. Lỗi giữa chừng
          để lại DANG_CAP / DANG_HA_CAP thì phải kiểm tay trên Admin.
        - Cách tạo license bằng đơn thủ công 0đ là **[đo]**: đơn CASH 0đ ngày 22/10 trên listing
          LiveVocal đã sinh license đúng gói nâng cao, và chi tiết đơn có `licenseId`. Lệnh PATCH
          `expiresAt` và lệnh revoke thì **chưa chạy thật** — sẽ kiểm ở T3.
        - Test: 15/15 xanh (thêm FakeLps: cấp Pro, không có tài khoản thì không ghi gì, ha-cap cấp trước
          thu sau, chạy lại không làm lại). Đã chạy khô trên một key thật: Pro tới 01/08/2027 → cấp nâng
          cao vĩnh viễn, hạ về Cơ bản lúc 2027-08-01 20:41.
      *Lệch kế hoạch:* mới làm **Cubase PR** (anh chốt). Key Cubase MacOS, Studio One và Reaper bị từ
      chối với thông báo "chua chuyen sang LPS".
      *Nghiệm thu bao-cao 01/11 (giờ VN 13:42), 593 key:*

      | Sản phẩm | Cấp BASIC | Cấp PRO | Không cấp (nền hết hạn) | Cần duyệt |
      |---|---|---|---|---|
      | Cubase PR | 289 | 274 | 3 | 0 |
      | Cubase MacOS | 1 | 1 | 0 | 0 |
      | Studio One Pro | 9 | 11 | 0 | 0 |
      | Reaper Pro | 0 | 5 | 0 | 0 |

      Có 291 quyền Pro cần giữ: 11 vĩnh viễn, còn lại hết hạn từ 11/2026 đến 11/2027
      (22 key hết hạn ngay trong tháng 11/2026).
- [x] **T3. Thử với key nội bộ** — **xong 01/11 14:47**. Máy chỉ gắn license chuyển đổi
      `30132a80` (LPS-NDUD…, nâng cao, vĩnh viễn). Log app: `[LPS] license 30132a80…: co bat = [đủ 11 cờ lv_*]`,
      `[KHOA-PRO] … chuc nang Pro duoc mo`. **Pro mở đúng bằng license chuyển đổi [đo]**.
      Lưu ý: license chuyển đổi Gói cơ bản `fd48d0cb` (LPS-HBSM…, key test BF0S) và license thử cũ `df837f3c`
      (LPS-4CAR…) bị **thu hồi cả license** (REVOKED) lúc 14:40:23 và 14:45:47, trong lúc thao tác thu hồi
      máy. Nhật ký thiết bị không ghi sự kiện thu hồi. License NDUD bị gỡ máy nhưng license vẫn ACTIVE.
      → Anh xác nhận: chính anh thu hồi trên Admin. Không phải lỗi.
      *Lệch kế hoạch:* anh bảo tôi tự chạy. Tôi không gõ được mật khẩu admin, nên các lệnh gọi API LPS
      chạy qua phiên Admin anh đã đăng nhập trong trình duyệt. Thứ tự giống hệt `nhan --that`; phần
      Firebase vẫn do script ghi.
      *Nghiệm thu [đo]:* tài khoản thử `idoltoptop2023@gmail.com` (Nguyễn Hoài Phương):
      | Key cũ | Quyền cũ | Đơn | License LPS | Kết quả trên Admin |
      |---|---|---|---|---|
      | CBPR-BF0S… ("test") | nền vĩnh viễn, không Pro | `30370dca…` PAID | `fd48d0cb-9364-4b78-8ab3-4bcaabe52b1f` | Gói cơ bản, ACTIVE, `expiresAt` null, 1 máy ✔ |
      | CBPR-GJ3M… ("Phuong_Test_key_CBP") | nền vĩnh viễn, Pro tới 18/10/2027 | `55d279e8…` PAID | `30132a80-d5a7-4e87-bb52-e895d2efc6a5` | Gói nâng cao, ACTIVE, `expiresAt` null, 1 máy ✔ |
      - `PATCH expiresAt: null` chạy thật được: license vĩnh viễn, gói giữ nguyên ✔
      - Phản hồi tạo đơn thủ công có sẵn `licenseId`, không cần gọi lại chi tiết đơn ✔
      - Nhận lại key đã nhận thì bị chặn ✔
      - `ha-cap` chạy khô, giả lập ngày 19/10/2027: chọn đúng key GJ3M để hạ về Cơ bản vĩnh viễn ✔
      - **Lỗi bắt được và đã sửa:** Firebase xoá trường `null`, nên key vĩnh viễn không còn `nen_den`
        và `ha-cap` dừng với KeyError. Lỗi này sẽ hỏng với mọi khách Pro có nền vĩnh viễn. Đã sửa và
        thêm test (15/15).
      - [ ] **Còn lại (anh làm):** đăng nhập Launcher bằng tài khoản thử, mở LiveVocal, kiểm tính năng
        Pro. Tài khoản này đang có **4** license LiveVocal (2 cũ + 2 vừa cấp). Cần xem Launcher chọn
        license nào cho máy.
      - [ ] Lệnh **thu hồi** license (`revoke`) chưa chạy thật: chưa có key nào đến hạn hạ cấp.
      - **01/11 14:33 — mở app thì "Pro chưa mở". Nguyên nhân [đo, log Launcher + Admin]:** khi app hỏi cờ,
        Launcher gọi `POST /launcher/apps/…/remote-config` và nhận **403 `LICENSE_NOT_ACTIVE`**. App không
        có cờ nên tắt hết, đúng luật, và log ghi `goi Thuong`. Lần mở lúc 10:11 cùng ngày vẫn thành công.
        Mỗi lần "Kích hoạt cho máy này" tạo một **bản ghi thiết bị riêng gắn với một license**. Anh kích
        hoạt #1 (07:32:44, thiết bị `0b828d08`) rồi #2 (07:32:49, thiết bị `8cc75175`). Launcher mở app
        lúc **07:32:48, chen giữa hai lần kích hoạt**, nên mã license và thiết bị gửi lên bị lệch nhau.
        Đây là **trạng thái do cách thử** (một máy gắn 3 license cùng app), **không phải lỗi chuyển đổi**:
        server đã cấp đúng gói và hạn.
        → Bài học cho khách thật: **mỗi máy chỉ nên gắn một license LiveVocal**. Khi `ha-cap` hạ cấp, lệnh
        revoke gỡ license nâng cao rồi khách kích hoạt license cơ bản, nên vẫn chỉ còn một license trên
        máy. Hướng dẫn cho khách phải ghi rõ bước này. Khách thử tạo tài khoản → nhận key → mở app qua Launcher
      → kiểm tra bản nền, Pro và ngày hết hạn đúng.
- [x] **T4 — Cubase PR: đã có sẵn.** LiveVocal (THP Pro 3.0.3) đã chạy dưới Launcher bằng `lps_core.dll`
      2.3.0, cờ `lv_*` hoạt động và không tự cập nhật khi chạy dưới Launcher [đo, log 01/11].
      S1 và Reaper làm sau.
- [ ] ~~**T4. Tích hợp app (Cubase/S1/Reaper) với Launcher**~~ (S1/Reaper:) theo skill `tich-hop-lps`.
      Chạy song song: có Launcher thì đi LPS, không có thì dùng đường key cũ.
- [ ] **T5. Ngừng tạo key mới ở server cũ.** Gửi thông báo cho khách kèm hướng dẫn nhận key.
- [~] **T5b. Lịch chạy `ha-cap --that` mỗi ngày.**
      - [x] Script nhận `LPS_EMAIL` / `LPS_MAT_KHAU` từ biến môi trường. Không có thì vẫn hỏi như cũ.
      - [ ] **Cần anh:** tạo tài khoản STAFF riêng có quyền license + đơn hàng, đặt hai biến môi trường trên
        máy chạy lịch. Sau đó tôi đăng ký lịch Task Scheduler (mỗi ngày, cạnh `key.json`), **hỏi anh trước**.
        Phải xong **trước khi khách Pro đầu tiên nhận key**: 22 key có Pro hết hạn trong 11/2026.
- [~] **T5 — nội dung:** bản nháp hướng dẫn khách ở `HUONG-DAN-KHACH-CHUYEN-DOI.md`. Cần anh điền link
      tải, kênh hỗ trợ, hạn chót, rồi duyệt. Gửi khách và ngừng tạo key mới ở server cũ là việc anh làm.
- [ ] **T6. Theo dõi:** số key đã nhận / tổng, các key bị từ chối. Đến hạn chót thì tắt server cũ.

## 4c. HIỆU CHỈNH 01/11 sau khi đọc repo app 2.0.27 — ⏳ chờ anh chốt (thay cho 4b ở các điểm dưới)

**Nguồn đã đọc (không đoán):**
- `B:\Downloads\ToolCubasev2_ban_2.0.27`: worktree `387b525` của kho `B:\Downloads\ToolCubasev2`. Đây là bản khách đang
  dùng, phát hành bắt buộc trên beta và stable lúc 01/11 10:00 (commit `ca99fd5` trên `master`).
- `ROADMAP-TICH-HOP-LPS-SDK.md` (bản trên nhánh `tich-hop-lps`, worktree `B:\Downloads\ToolCubasev2_lps`):
  kế hoạch anh duyệt 21–22/10, từ Q1 đến Q14 và từ G0 đến G6.
- `midi_controller/components/loi/may_chu_cap_nhat.py`, `license_checker.py`, `launcher.py:1401-1430`,
  `components/giao_dien/cua_so_key.py`.

**Bức tranh đúng:**
| Thứ | Thực tế |
|---|---|
| Sản phẩm | **THP Pro ngừng bán.** Cùng mã nguồn đó trở thành **LPS LiveVocal** (cửa sổ key trong 2.0.27 đã ghi "LPS LiveVocal", exe vẫn là `THP Pro.exe`) |
| Khách cũ đang chạy | **2.0.27** (nhánh `master`), xác thực bằng key qua `api.thpteam.sbs` (`license_checker.py:640`) |
| Kênh cập nhật của khách cũ | **`https://thp-ver-manager.lps.io.vn`** (`may_chu_cap_nhat.py`, repo `B:\Phuong_Data\THPPro-version-manager`). **Không phải** `api.thpteam.sbs`. Anh từng chốt *"tuyệt đối không dùng domain api.thpteam.sbs"* cho việc cập nhật |
| LiveVocal 3.x | Nhánh `tich-hop-lps`, **3.0.3** đã lên Admin LPS. Chạy song song (Q2): mở từ Launcher thì đi LPS, mở exe trực tiếp thì đi đường key cũ. **Chưa public** (G6 do anh chốt) |
| Server `api.thpteam.sbs` | Bản đang chạy **không có trên đĩa**. Roadmap app ghi rõ là **không sửa máy chủ cũ**. `app.py` ở repo này (3.464 dòng) và `server/server.py` trong repo app (2.868 dòng) là hai bản khác nhau |

**Bốn chỗ 4b sai hoặc lệch quyết định đã duyệt:**
1. **B1 deploy lên `api.thpteam.sbs` là sai chỗ.** Ghép blueprint vào một server mà không ai có đúng mã đang chạy có thể
   làm hỏng `verify_license` của **mọi** khách. → **Sửa:** đưa endpoint sang **dịch vụ chuyển đổi riêng** đúng như G4 đã
   duyệt: Flask + CapRover, theo khuôn `THPPro-version-manager`, tạo dự án mới. Tái dùng nguyên `chuyen_doi_bp.py`.
   Dịch vụ này đọc Firebase `pls-key` (chỉ đọc nhánh `active`) bằng `key.json` đặt trên server. **Server cũ không bị đụng.**
2. **Ghi email vào bản ghi `active/…` trái Q13** (*"Dữ liệu cũ: chỉ đọc các nhánh key; ghi dấu đã chuyển vào nhánh mới
   `lps_migration/`"*). → **Sửa:** email ghi vào **`lps_migration/<KEY>`** (`email`, `email_luc`). Đây vẫn là "ghi thêm
   trường vào database" như anh yêu cầu 01/11, nhưng không đụng bản ghi key nào.
   `chuyen_doi.py` hiện ghi `migration/<key>`, cũng phải đổi thành `lps_migration/<key>`. Hai bản ghi thật đã ghi ở
   `migration/` (BF0S, GJ3M) cần chép sang. Việc này là **ghi Firebase, phải hỏi anh**.
3. **B2 phát "qua kênh cập nhật cũ"** → nói đúng là: **2.0.28 dựng từ `master` (2.0.27), phát qua `thp-ver-manager`**
   (beta trước, rồi stable, bắt buộc), giống quy trình 2.0.27. Đây chính là **G5** ("phát qua updater cũ lần cuối").
   Khi gộp `master` vào `tich-hop-lps` (3.0.4), hộp đăng ký phải **tắt dưới Launcher**.
4. **B5 "app 2.0.29 bản chuyển"** không có trong kế hoạch đã duyệt. Bước cuối đúng là **G6**: anh chốt public LiveVocal trên
   Launcher, khách cài Launcher và đăng nhập bằng email đã đăng ký. 2.0.28 đã hỏi `trang_thai` mỗi lần mở, nên có thể tự
   báo "đã chuyển, mở LPS Center" khi `da_chuyen = true`. **Có thể không cần 2.0.29.** Chờ anh chốt.

**Chỗ không đổi:** quy tắc quyền (`quyen()` khớp `verify_license` / `verify_pro_license`), hộp đăng ký bắt buộc, tạo tài
khoản LPS ngay trong app (sign-up → mã 6 số → verify, trùng email thì login), mật khẩu chỉ đi thẳng tới LPS, cấp theo lô
(B4) chỉ cho email đã xác minh trên LPS. Gói Thường của khách cũ: phiên này cấp "Gói cơ bản" (đã chạy thật ở T3); Q14 ghi
"license không gói". Cả hai đều cho 11 cờ `lv_*` = `false`, nên app chạy như nhau.

**Roadmap sau hiệu chỉnh:**
| Bước | Việc | Ai |
|---|---|---|
| **C0** | Sao lưu Firebase ngay trước mọi lần ghi thật | tôi |
| **C1** ✅ (deploy 01/11) | Dịch vụ chuyển đổi mới (dự án riêng, CapRover): `POST /chuyen_doi/dang_ky`, `/trang_thai`. ~~Chỉ đọc `active`, chỉ ghi `lps_migration/<KEY>`~~ → **C1c: không cầm khoá pls-key, chỉ nối DB chuyển đổi riêng**. Phản hồi JSON thường qua HTTPS (app mới tự gọi, không cần XOR). Có test, có chạy thử local bằng bản sao lưu như đã làm | tôi viết, **anh deploy CapRover** |
| **C1b** ✅ | `chuyen_doi.py`: đổi `migration/` thành `lps_migration/` ✅; chép hồ sơ GJ3M sang **DB chuyển đổi** (bỏ BF0S) ✅ 01/11 17:23 | tôi |
| **C1c** ✅ | Tách DB (anh hỏi "sao không tạo database khác", chọn cách 3): `lps_migration/` + `may/` ở DB riêng; `xuat-may --that` chép bảng máy đã băm | tôi; anh tạo khoá |
| **C2** ✅ (code + test 01/11, chưa build) | App **2.0.28** từ `master`: sau khi `verify_license()` qua (`launcher.py:1401`) thì hỏi `trang_thai`; chưa đăng ký thì hiện hộp đăng ký bắt buộc, cùng bộ thiết kế với `CuaSoKey`. Cổng test đầy đủ trong `.venv` | tôi viết, **anh duyệt thiết kế + build** |
| **C3** | Phát 2.0.28 lên `thp-ver-manager`: beta trước, rồi stable, bắt buộc | **anh chốt** (khó hoàn tác) |
| **C4** | `bao-cao` đếm X/590 từ `lps_migration`; `nhan-loat` cấp theo lô cho email đã xác minh trên LPS | tôi viết, anh chạy |
| **C5** | G6: public LiveVocal trên Launcher, báo khách, đến ngày chốt thì ngừng `api.thpteam.sbs` và `thp-ver-manager` | **anh chốt** |

### C1 — dịch vụ chuyển đổi: ✅ code + nghiệm thu local (01/11, anh duyệt 4c); ⏳ chờ anh deploy CapRover
- **Lệch roadmap app (G4 ghi ví dụ `B:\Phuong_Data\LPS-migration`):** dịch vụ đặt ở `dich_vu_chuyen_doi/` ngay trong repo
  này. Lý do: blueprint, script `chuyen_doi.py`, `doi_soat.py` và bộ test dùng chung code. Thư mục đó tự đủ để deploy
  (5 tệp: `app.py`, `chuyen_doi_bp.py`, `requirements.txt`, `Dockerfile`, `captain-definition`).
  `chuyen_doi_bp.py` đã chuyển vào đó; `run_local.py` và test import theo đường mới.
- `app.py`:
  - `create_app()` đọc `FIREBASE_KEY_JSON`; thiếu hoặc sai thì **không khởi động**.
  - Có `/healthz`; phản hồi JSON thường, không XOR.
  - Giới hạn 30 yêu cầu / 60 giây mỗi IP.
  - Nhớ nhánh `active` 5 phút; lệch mã máy thì đọc lại Firebase trước khi từ chối.
  - 1 worker gunicorn. Ghim Flask 3.1.3, gunicorn 23.0.0, firebase-admin 6.2.0.
- **Nghiệm thu:**
  - `pytest` toàn repo **48/48** xanh, trong đó 4 test mới của dịch vụ.
  - Môi trường sạch cài **đúng bản ghim**: 12/12 test dịch vụ + blueprint xanh.
  - **Chạy với Firebase THẬT, chỉ đọc** (`trang_thai` GJ3M):
    - đúng máy → 200 `da_dang_ky false, da_chuyen false`;
    - khác máy → 403;
    - lần gọi thứ 3 dùng bản nhớ, còn 0,09 giây (lần đầu 1,27 giây);
    - `FIREBASE_KEY_JSON` hỏng → `ValueError`, không khởi động.
  - `da_chuyen false` là đúng: hồ sơ GJ3M còn ở nhánh cũ `migration/`, chưa chép sang (C1b).
- **Docker (01/11 16:49, anh bật Docker Desktop):**
  - `docker build` đạt. Theo cảnh báo của Docker, đã thêm `exec` vào `CMD` để gunicorn chạy là PID 1.
  - Chạy **không** có khoá → `RuntimeError: Thieu FIREBASE_KEY_JSON`, container dừng ✔.
  - Chạy với khoá thật, gọi qua HTTP cổng 8099, **chỉ đọc**:
    - `/healthz` 200;
    - `trang_thai` GJ3M đúng máy → 200 (0,80 giây), lần 2 0,09 giây;
    - khác máy → 403; key sai → 404 ✔.
  - `docker stop` mất 0,9 giây, tức gunicorn nhận SIGTERM và tắt gọn ✔.
- **Anh làm:** deploy theo `dich_vu_chuyen_doi/HUONG-DAN-DEPLOY.md` và chọn tên miền. Báo tôi tên miền để chạy kiểm khói
  (chỉ đọc) và ghim vào app 2.0.28.
- ⚠️ Phần "nhớ nhánh `active` 5 phút" ở trên **đã bỏ** ở C1c (dịch vụ không còn đọc `pls-key`).

### C1c — tách DB chuyển đổi: ✅ code + nghiệm thu (01/11); ⏳ chờ anh cho ghi thật
- **Vì sao:** thiết kế C1 bắt đặt `key.json` (đọc **và ghi** toàn bộ `pls-key`) lên CapRover. Lộ máy đó = có thể xoá
  sạch 566 khách. Anh chọn cách 3: dịch vụ **không cầm khoá pls-key nào**.
- **DB mới:** tài khoản Google hiện tại hết hạn mức tạo dự án → anh chọn thêm RTDB vào dự án **N8nAgent**
  (`n8nagent-470308-default-rtdb`, Singapore, chế độ khoá kín). Khoá `key-chuyen-doi.json` (đã thêm `.gitignore`).
  Hệ quả: khoá này có quyền trên mọi thứ khác trong N8nAgent.
- **Code:**
  - `chuyen_doi_bp.py`: đối chiếu `may/<KEY>` = sha256(mã máy) thay vì đọc `active`; key phải khớp `[A-Z0-9-]{1,64}`
    (key đi vào đường dẫn Firebase); so bằng `hmac.compare_digest`. Bỏ bộ nhớ tạm/`ttl`.
  - `app.py`: DB mặc định là DB chuyển đổi; `project_id == pls-key` → **không khởi động**.
  - `chuyen_doi.py`: `bang_may()`, lệnh `xuat-may [--that]`; `lps_migration` đọc/ghi qua `_ref()` ở DB chuyển đổi,
    `active` vẫn đọc `pls-key`; `sao-luu` lưu thêm `chuyen-doi_backup_*.json`.
- **Đánh đổi:** admin reset máy cho khách → phải chạy lại `xuat-may --that`, chưa chạy thì khách đó bị 403.
- **Nghiệm thu:**
  - `pytest` **52/52** xanh (mới: bảng máy đã băm, key chứa `/` bị 404, khoá pls-key bị từ chối, đổi máy sau khi xuất lại).
  - Dữ liệu thật: 568 key `active` đều đúng định dạng, không trùng, đều có mã máy. `xuat-may` chạy khô đọc được 568 key;
    khoá mới đọc DB chuyển đổi được (đang trống).
  - Docker: `/healthz` 200; `trang_thai` GJ3M → 404 (bảng máy chưa ghi, đúng); key `lps_migration/X` → 404;
    container cầm `key.json` → `RuntimeError ... khoa pls-key`, dừng ✔.
- **Ghi thật (01/11 17:22–17:23, anh "Cho ghi"):**
  - C0: `sao-luu` → `backups/pls-key_backup_20261101_172232.json` (593 key) + `chuyen-doi_backup_20261101_172232.json` (trống).
  - `xuat-may --that`: 568 dòng `may/`; đọc lại **khớp** bảng tính từ bản sao lưu; không dòng nào là mã máy gốc (đều 64 ký tự băm).
  - C1b: chép nguyên văn 8 trường `pls-key/migration/CBPR-GJ3MWPVBSYTH2TKG` → `lps_migration/` của DB chuyển đổi
    (kiểm chưa tồn tại trước khi ghi); đọc lại khớp. `pls-key/migration/` còn nguyên. BF0S **không** chép (license đã thu hồi).
  - DB chuyển đổi giờ chỉ có 2 nhánh: `lps_migration`, `may`. **pls-key không bị ghi gì.**
  - Dịch vụ trong Docker với DB thật: GJ3M đúng máy → 200 `da_dang_ky true, da_chuyen true`; khác máy → 403;
    đổi email → 409, email giữ nguyên. `dong-bo` chạy khô: 0 việc (GJ3M không bị cấp lại).

### C1 deploy CapRover: ✅ 01/11 ~17:40 — `https://lsp-chuyen-doi.lps.io.vn` (anh đặt tên miền `lsp-…`, không phải `lps-…`)
- Lần đầu container không lên: `Thieu FIREBASE_KEY_JSON` (biến chưa vào). Anh dán biến + Save & Restart thì lên.
- **Kiểm khói chỉ đọc qua HTTPS thật:** `/healthz` 200 `{"ok":true}`; `trang_thai` GJ3M đúng máy → 200
  `da_dang_ky true, da_chuyen true` (0,74 giây, lần 2 0,24 giây); khác máy → 403; key không có → 404; key `lps_migration/X` → 404.
  Không gọi `dang_ky`.
- ⚠️ `http://` trả 200, không chuyển sang `https://` → **Force HTTPS chưa bật**. App 2.0.28 ghim `https://` nên không lộ
  email, nhưng nên bật cho đúng hướng dẫn.
- Chưa kiểm: CapRover có đặt `X-Real-IP` hay không (giới hạn 30 yêu cầu/60 giây dựa vào nó).

### C1d — khớp cả `hardware_id`: ✅ code + ghi `may/` (01/11 17:46); ✅ deploy CapRover 01/11 ~20:45
- **Deploy:** lần upload trước CapRover vẫn chạy bản cũ (máy này → 403). Đóng lại
  `dich_vu_chuyen_doi_moi_20261101_2042.tar`, anh upload → bản mới chạy.
- **Kiểm khói chỉ đọc qua HTTPS thật (01/11 sau deploy):** `/healthz` 200; GJ3M máy này (mid+hw) → 200 `da_dang_ky
  true, da_chuyen true` (0,74 giây, lần 2 0,22 giây); chỉ gửi machine_id → 200; máy khác → 403; key không có → 404;
  key có `/` → 404; thiếu mã máy → 400. Không gọi `dang_ky`.
- App 2.0.28 (`cua_so_dang_ky.hoi_khi_mo_app` + license thật máy này) → `True`, **không mở hộp** (key đã đăng ký), 2,15
  giây kể cả tính mã máy.
- ⚠️ Vẫn: `http://` trả 200, **Force HTTPS chưa bật**.
- **Phát hiện khi đọc app 2.0.27 cho C2:** server cũ (`verify_device_identity`) nhận máy bằng `hardware_id` TRƯỚC, khớp
  thì **không** sửa `machine_id`. 105 key có `hardware_id` → `machine_id` trong DB có thể đã cũ → dịch vụ chỉ so
  `machine_id` sẽ trả 403 oan.
- **Sửa:** `may/<KEY>` = `{m, h}` (băm sau khi chuẩn hoá y `normalize_id`: bỏ khoảng trắng, chữ hoa, bỏ `-`); dịch vụ nhận
  khi khớp `h` HOẶC `m`; app gửi cả `machine_id` lẫn `hardware_id`.
- **Nghiệm thu:** `pytest` 53/53; `sao-luu` → `*_20261101_174558.json`; `xuat-may --that` 568 dòng (463 chỉ `m`, 105 có
  `h`), đọc lại khớp; Docker bản mới + mã máy THẬT của máy này (hàm `generate_machine_id`/`get_stable_hardware_id` của
  2.0.27): GJ3M → 200 `da_chuyen true`; máy khác → 403.
- Đã kiểm luôn câu C2 "machine_id app tính ra có khớp Firebase": trên máy này **khớp** (GJ3M, MTEN).

### C2 — app 2.0.28: ✅ code + test (01/11); C1d đã deploy; ⏳ anh build 2.0.28
- **Nơi:** worktree `B:\Downloads\ToolCubasev2_ban_2.0.28`, nhánh `ban-2.0.28` (từ `master` 2.0.27). **Chưa commit.**
- **Tệp:** `components/dich_vu/chuyen_doi_lps.py` (gọi dịch vụ + LPS; tầng `dich_vu` vì gọi mạng),
  `components/giao_dien/cua_so_dang_ky.py` (hộp Tk + `hoi_khi_mo_app`: đọc key/mã máy, hỏi `trang_thai`, mở hộp),
  `components/giao_dien/thiet_ke/ve/hinh_dang_ky.py` (vẽ 4 màn theo bản phác anh duyệt: đăng ký → mã 6 số → đã có tài
  khoản → xong), `launcher.py` (`hoi_chuyen_doi_lps(license_manager)` nạp trễ hộp + nuốt mọi lỗi,
  `_vao_app_hoac_thoat`, chèn sau 2 chỗ license qua; nhánh dev không đụng), `version.json` 2.0.28,
  `tests/test_chuyen_doi_lps.py`.
- **Nới 2 mốc chất lượng của repo app (ghi lý do ngay cạnh mốc):**
  - `test_style_app.TRAN` thêm `cua_so_dang_ky.py (0, 0, 2)` — ô nhập `tk.Entry` thật như `cua_so_key`; `TONG_KHAC`
    16→18, số dòng TRAN 14→15. **Anh chốt 01/11** ("Cho miễn trừ").
  - `MOC_IMPORT_TRONG_HAM` 94→95: một import trễ ở launcher (hộp kéo Tk + PIL + `license_checker`/wmi, chỉ cần sau bản
    quyền). Tiền lệ 19/10.
- **Luồng:** license qua → `trang_thai` (hết giờ 8 giây). Chỉ khi dịch vụ trả 200 "chưa đăng ký" mới mở hộp. Khách nhập
  họ tên + email + mật khẩu → app gọi thẳng `api.teamlps.io.vn` sign-up → mã 6 số → verify. Email đã có tài khoản (409)
  → màn đăng nhập (kể cả đăng nhập 2 lớp). Xong LPS → app gửi `key + machine_id + hardware_id + email` tới dịch vụ.
  Mật khẩu **chỉ** tới LPS, không lưu, xoá khỏi ô khi xong/huỷ.
- **Lệch so với 4b/4c (anh chốt 01/11):**
  - Bỏ bước gõ lại key: app đọc key trong `license.dat`.
  - "Bắt buộc ngay" chỉ khi dịch vụ trả lời rõ. Mất mạng, dịch vụ lỗi, 403/404 → **vào app bình thường**, lần mở sau hỏi
    lại. Lý do: lỗi phía mình không được khoá khách đã trả tiền.
  - Captcha (`AUTH_CAPTCHA_REQUIRED`) không tự giải: báo khách đăng ký trong app LPS Center rồi quay lại "Đăng nhập".
- **Nghiệm thu:**
  - `tests/test_chuyen_doi_lps.py` **25/25**, không còn test bỏ qua (hộp mở bằng `Toplevel` trên Tk chung của conftest —
    `tk.Tk()` thứ hai làm hỏng Tcl và test lặng lẽ skip).
  - **Toàn bộ test app: 10889 đạt, 2 hỏng, 23 bỏ qua** (môi trường không có tệp thiết kế/bản build). Cả 2 cái hỏng đều
    không do 2.0.28:
    - `test_nap_controller_ui_trong_ngan_sach` 413 ms > 400 ms: master 2.0.27 trên máy này cũng hỏng (414 ms).
      (Lần đo đầu ở worktree ra 840 ms vì `PYTHONDONTWRITEBYTECODE=1` nên chưa có `__pycache__`; `compileall` một lần
      thì về mức của master.)
    - `test_phat_lai::test_phat_BO_dung_vung_da_cat`: chạy riêng đạt 3/3, chỉ hỏng khi cả bộ test chạy dưới tải.
  - Lần chạy đầu bắt được 5 lỗi thật của code mới, đều đã sửa: đọc JSON bằng `utf-8` (đổi `utf-8-sig`); import
    `license_checker` trong launcher đứng trước bước chuyển dữ liệu; thêm `except: pass`; +4 import trong thân hàm; ô nhập Tk.
  - Ảnh vẽ 4 màn khớp bản phác đã duyệt.
  - **Dịch vụ thật, chỉ đọc (01/11):** `/healthz` 200; `trang_thai` máy này → **403** vì CapRover còn chạy bản C1 trong khi
    `may/` đã sang định dạng C1d → app trả `bo_qua`, vào app bình thường. Đúng nguyên tắc không khoá khách, đồng thời xác
    nhận **phải deploy tarball C1d trước khi phát 2.0.28** (chưa deploy thì không khách nào thấy hộp).
  - Không gọi sign-up / `dang_ky` thật.
- GitNexus chưa lập chỉ mục worktree này → `detect_changes` thay bằng `git status/diff`: chỉ 2 tệp sửa + 4 tệp mới như trên.

### Trang giám sát (03/11, anh yêu cầu): ✅ `giam_sat.py`
- `python giam_sat.py` → `http://127.0.0.1:8877`. **Chỉ đọc**, chỉ nghe `127.0.0.1` vì trang có email khách. Không có nút
  ghi nào; cấp/sửa vẫn bằng `chuyen_doi.py`. Cổng 8765 trên máy anh bị một tiến trình Python khác chiếm nên dùng 8877.
- Mỗi lần tải trang đọc trực tiếp `pls-key/active` + `lps_migration/` + `may/`, và gọi `/healthz` của dịch vụ.
- Hiện: số key; đủ điều kiện (Cubase PR); chưa đăng ký / chờ cấp / đã cấp / dừng giữa chừng; số key `may/` lệch.
  Có bảng từng key (tìm theo key, tên, email; lọc theo trạng thái; việc cần làm xếp lên đầu).
- Cảnh báo:
  - `may/` lệch server cũ → chạy `xuat-may --that`;
  - có email quá 1 ngày chưa cấp → `dong-bo --that`;
  - `trang_thai` DANG_* (dừng giữa chừng);
  - key trong `lps_migration` không còn ở `active`.
- Kèm sửa `bao-cao`: cột "đã nhận" đọc `lps_migration` từ `chuyen-doi_backup_*` cùng lượt (trước trống vì đọc pls-key).
  Chạy với backup 02/11: GJ3M có dấu "x".
- **Nghiệm thu:**
  - `pytest` **57/57** (mới: `test_giam_sat.py` 4 test, có test bảo đảm không gọi hàm ghi Firebase nào).
  - Dữ liệu thật 03/11 16:03: 569 key active, 564 đủ điều kiện, 1 đã cấp (GJ3M), 0 chờ cấp; dịch vụ chạy.
- **Phát hiện ngay:** `may/` lệch 3 key so với 01/11: 1 key mới (1QBC), 2 key đổi máy (MN3N, B7ET). Ba khách này chưa
  đăng ký được cho tới khi chạy `xuat-may --that` → càng cần lịch chạy định kỳ.
- **Ghi thật 03/11 16:33 (anh "Cho chạy xuat-may"):**
  - C0: `sao-luu` → `backups/*_20261103_163326.json` (595 key).
  - `xuat-may --that`: 570 dòng. Đọc lại **khớp** bảng tính từ bản sao lưu.
  - So với trước: thêm 1QBC, SNJ9 (SNJ9 mới có sau 16:03); đổi máy B7ET, MN3N; không bớt dòng nào.
  - Không dòng nào là mã máy gốc; `lps_migration` không đổi.
  - Trang giám sát sau khi ghi: `may/ lệch` **0**, không còn cảnh báo.

### Lịch `xuat-may` hằng ngày (03/11, anh "Lên lịch mỗi ngày"): ✅
- Task Scheduler **"Xuat may chuyen doi LPS"**: 07:00 mỗi ngày. Máy tắt lúc 07:00 thì chạy khi bật lại (StartWhenAvailable).
  Giới hạn 15 phút, không chạy chồng. Chạy dưới tài khoản anh, chỉ khi anh đã đăng nhập Windows.
- Gọi `xuat_may_hang_ngay.cmd`: `sao-luu` (C0) rồi `xuat-may --that`. Sao lưu hỏng thì **không** ghi. Log ở
  `backups/xuat-may.log`. Mỗi lần sao lưu ~0,8 MB (một năm ~280 MB trên B:).
- **Chốt an toàn mới trong `_xuat_may`:** đọc được ít hơn 90% số dòng `may/` đang có → dừng, không ghi đè (tránh một lần
  đọc pls-key hỏng xoá bảng máy của mọi khách). Có test; `pytest` **58/58**.
- **Chạy thử bằng Task Scheduler 03/11 16:35:** mã kết quả 0; log có sao lưu `*_20261103_163553.json` + 570 dòng "Da ghi".

### Thêm lượt 15 phút (07/11, kế hoạch app 2.0.32 mục P0.2): ✅
- **Vì sao:** thử thật 07/11 11:31 — máy kỹ thuật vừa đổi key, dịch vụ trả **403** (bảng `may/` chưa có máy mới) → app 2.0.31
  không hiện hộp đăng ký. Mọi khách vừa kích hoạt / đổi máy sau 07:00 đều gặp tới sáng hôm sau.
- Task **"Xuat may chuyen doi LPS 15 phut"** gọi `xuat_may_15_phut.cmd`: chỉ `xuat-may --that`, **không** sao lưu (C0 vẫn do lịch
  07:00). Chốt 90% ở trên vẫn chặn ghi đè khi đọc hỏng. Chỉ chạy khi anh đăng nhập Windows. Log chung `backups/xuat-may.log`.
- Chạy tay 07/11 15:29 bằng `xuat_may_hang_ngay.cmd` (có sao lưu `*_20261107_152933.json`): 578 key.

### Thử đầu cuối local 01/11 16:31–16:33 (trước khi anh duyệt 4c; chỉ code local, chưa commit, không ghi thật)
- **Code đã đổi theo 4c:** `chuyen_doi_bp.py` chỉ ghi `lps_migration/<KEY>/{email, email_luc}`. `chuyen_doi.py` dùng
  `lps_migration` và thêm lệnh `dong-bo`, đọc email từ DB. Chỉ cấp khi email **đã xác minh** trên LPS (`emailVerifiedAt`).
  Thêm `doi_soat.py`: tính lại **độc lập** từ trường gốc, không gọi `quyen()`. Test: **44/44 xanh**.
- **Bộ chạy thử:** `run_local.py` thêm `LpsGia`, một LPS giả ghi lại nguyên văn từng request. Bước đồng bộ chạy **đúng**
  `chuyen_doi.dong_bo` và class `Lps` thật, chỉ thay đường mạng. Trang thử: `http://127.0.0.1:5055/chuyen-doi`.
- **Kết quả với 4 khách mẫu là key thật trong bản sao lưu:**
  | Key | Gốc Firebase | LPS nhận | Khớp |
  |---|---|---|---|
  | GJ3M | thường vĩnh viễn, Pro → 2027-10-18 17:35:09 | gói nâng cao, `expiresAt null`, `pro_den 2027-10-18T17:35:09+07:00` | ✓ |
  | VYHA | thường vĩnh viễn, `is_pro false` | gói cơ bản, `expiresAt null` | ✓ |
  | EKTY | thường → 2027-04-06 23:59:59, Pro → 2027-06-04 (sau hạn thường) | gói nâng cao, `expiresAt 2027-04-06T23:59:59+07:00` | ✓ |
  | B7ZW | Pro → 2027-08-01; email **chưa xác minh** | lượt 1 **không cấp** ("chưa có tài khoản LPS"); khách xác minh xong, lượt 3 mới cấp | ✓ |
  - Chạy đồng bộ lần 2 thì không cấp trùng: chỉ thử lại B7ZW, DB không đổi gì. Ba lượt tổng cộng tạo đúng 4 license.
  - Nhật ký request cho thấy mật khẩu chỉ đi `app → LPS` (`/api/auth/sign-up`). Server trung gian chỉ nhận
    `{key, machine_id, email}`. DB chỉ có thêm `lps_migration/…`, nhánh `active` không đổi.
- **Đối chiếu toàn bộ:** khớp **566/566** key Cubase PR. Sẽ cấp: 290 gói cơ bản, 273 gói nâng cao. 3 key không cấp vì bản
  thường đã hết hạn (Q0EN, O555, RE56). Bộ đối chiếu **bắt được lỗi thật**: cố tình cho lệch Pro 1 giờ thì báo 260 key lệch,
  làm mất Pro vĩnh viễn thì báo 7 key lệch.
- **Đối chiếu trên LPS THẬT (01/11 16:34, chỉ đọc).** Anh đăng nhập Admin, tôi gọi `GET /api/licenses?search=30132a80`.
  Phiên đầu trả 401; `POST /api/admin/auth/refresh` (204) xong thì gọi được (200). Firebase đọc bằng `key.json`:
  | Nguồn | Gói | Hết hạn | Ngày hạ về Thường |
  |---|---|---|---|
  | Firebase gốc `active/admin/2026-07-03_090947` | `is_pro true` | `expires_at 2126-09-24` (vĩnh viễn) | `pro_expires_at 2027-10-18 17:35:09` |
  | Mong đợi (`doi_soat.mong_doi`) | PRO | vĩnh viễn | `2027-10-18T17:35:09+07:00` |
  | **LPS thật**, license `30132a80-d5a7-…` (`LPS-NDUD-NBG3-PV56`) | `tierId 25798913…` = gói nâng cao | `expiresAt null` | — |
  | Hồ sơ Firebase `migration/CBPR-GJ3M…` | PRO | — | `pro_den 2027-10-18T17:35:09+07:00` |

  ✓ Khớp cả 3 trường. License `ACTIVE`, máy `DESKTOP-K8NP48I` `APPROVED`, lần cuối thấy 09:32Z hôm nay. `userId` trên LPS
  trùng `user_id` trong hồ sơ. Hồ sơ này vẫn nằm ở nhánh cũ `migration/`, `lps_migration` trên Firebase thật còn trống.
  Chép sang nhánh mới là một lần ghi, phải hỏi anh.

## 4b. Hướng mới (01/11, anh chốt): thu email + tạo tài khoản LPS NGAY TRONG APP CŨ — ⚠️ đã hiệu chỉnh ở 4c

**Lệch kế hoạch:** thay Google Form / nhắn từng khách (T5) bằng một bản cập nhật app cũ. Vì sao: 469 key
đang kích hoạt đều mở app hằng ngày, nên không sót ai. Key và mã máy do **chính máy đã kích hoạt** gửi lên,
nên không mạo nhận được. Khách không phải tự gõ key vào form nên không sai chính tả.
Hạ cấp Pro (`ha-cap`) **để sau** theo yêu cầu của anh. Script vẫn ghi `pro_den` để làm sau được.

| Bước | Việc | Ai | Kết quả |
|---|---|---|---|
| **B0** | Sao lưu lại Firebase ngay trước khi deploy | tôi | điểm khôi phục mới nhất |
| **B1** | **Server cũ:** thêm module riêng `chuyen_doi_bp.py` (Flask Blueprint, giống cách làm `update_remote.py`), gồm `POST /chuyen_doi/dang_ky` và `POST /chuyen_doi/trang_thai`. Server kiểm: key có thật, đã kích hoạt, **mã máy khớp**, key khách gõ lại khớp key của máy. Rồi **ghi thêm trường** vào bản ghi key: `email_chuyen_doi`, `email_dang_ky_luc`. Dùng `update` nên không sửa trường cũ nào. Có test với DB giả. | tôi viết, **anh deploy** (2 dòng đăng ký Blueprint vào bản server đang chạy) | DB có email theo từng key |
| **B2** | **App 2.0.28:** chỉ ở chế độ key cũ (không chạy dưới Launcher). Sau khi license hợp lệ mà máy chưa đăng ký thì hiện hộp **"Chuyển sang LPS Center"**: nhập **email 2 lần** và **gõ lại key cũ**, rồi gửi tới B1. Thành công thì app nhớ lại, không hỏi nữa. Phát qua kênh cập nhật cũ, **bắt buộc**. | tôi viết + test, **anh duyệt build/phát hành** | khách đăng ký dần |
| **B3** | `bao-cao` thêm cột "đã có email", cho biết **đã thu X/590** và danh sách chưa đăng ký | tôi | theo dõi tiến độ |
| **B4** | **Chuyển hàng loạt:** `nhan-loat` đọc email **từ DB**, không cần CSV. Cấp license LPS cho mọi key đã có email **và** đã có tài khoản LPS cùng email. Chạy mỗi ngày đến hết. | tôi viết, anh/nhân viên chạy | license trên LPS |
| **B5** | **App 2.0.29 (bản chuyển):** báo "Đã chuyển — mở LPS Center, đăng nhập bằng email X". Tới hạn chót thì tắt đường key cũ. | tôi viết, anh duyệt | khách dùng LPS |

### B1 — nghiệm thu (01/11) ✅ code xong, ⏳ chờ anh deploy
- `chuyen_doi_bp.py` (Flask Blueprint, cộng thêm):
  - `POST /chuyen_doi/dang_ky {key, machine_id, email}`. Key là chuỗi khách **gõ lại**. Server chỉ nhận
    khi key có thật **và** `machine_id` khớp máy đã kích hoạt. Email được chuẩn hoá về chữ thường và kiểm
    định dạng. Ghi đúng 2 trường `email_chuyen_doi`, `email_dang_ky_luc` bằng `update`. Key đã có
    `migration/<key>` (đã cấp LPS) thì **không cho đổi email** (409). Chưa chuyển thì đổi được, để khách
    sửa khi gõ sai.
  - `POST /chuyen_doi/trang_thai {key, machine_id}` → `{da_dang_ky, email, da_chuyen}`, để app biết
    không cần hỏi lại.
  - Phản hồi qua `xor_response` giống các endpoint cũ. Hiện chỉ mở cho nhánh `active` (Cubase). S1 và
    Reaper chưa mở.
- `tests/test_chuyen_doi_bp.py`: **8/8 xanh**. Toàn bộ 38 test của repo (cả `update_remote`) xanh. Test
  khẳng định: chỉ đúng **1 lệnh update vào đúng bản ghi key**, mọi nhánh khác còn nguyên. Sai máy (403),
  sai key (404), email sai (400), thiếu mã máy (400) đều **không ghi gì**.
- **Chạy thử local (01/11, trước khi deploy) ✅.** `run_local.py` có thêm module mới và biến
  `SEED_BACKUP`, nên nạp được **bản sao lưu thật vào bộ nhớ**. Không chạm Firebase.
  Gọi như app cũ, giải mã bằng **chính** `license_checker.xor_decrypt` của app, với key test GJ3M và mã máy
  thật của nó:
  trang_thai trước (chưa đăng ký) ✔ · đúng key mà khác máy → 403 ✔ · key gõ sai → 404 ✔ · email sai → 400 ✔ ·
  key gõ chữ thường + email có khoảng trắng → 200, email chuẩn hoá ✔ · trang_thai sau (đã đăng ký) ✔.
  So DB trước/sau: **chỉ** `active/admin/<key GJ3M>/email_chuyen_doi` và `email_dang_ky_luc` thay đổi ✔.
  Trang thử bằng mắt: `http://127.0.0.1:5055/chuyen-doi` (`test_chuyen_doi.html`, chỉ local). Đã bấm thêm:
  đổi email khi chưa chuyển → ghi đè 2 trường ✔ · giả lập đã cấp license → đổi email bị 409, email cũ giữ nguyên ✔.
- **Anh deploy** lên bản server đang chạy (`api.thpteam.sbs`):
  1. Chép `chuyen_doi_bp.py` vào cùng thư mục với file server thật.
  2. Thêm 2 dòng cạnh chỗ đã đăng ký `update_remote`:
     ```python
     from chuyen_doi_bp import create_chuyen_doi_blueprint
     app.register_blueprint(create_chuyen_doi_blueprint(db, xor_response))
     ```
  3. **Cùng lúc vá khoá JWT**, theo `HUONG-DAN-UPDATE-TU-XA.md` mục 3: đặt `JWT_SECRET_KEY` mới và bỏ
     default `plskey@lamphatstudio`. **Không** đổi khoá XOR, vì app cũ đang giải mã bằng khoá đó.
  4. Báo tôi. Tôi sẽ thử `trang_thai` bằng key test GJ3M **chỉ đọc**, rồi đọc Firebase xem có ghi gì lạ không.
- Còn dở từ trước: hàm `nhan_loat` trong `chuyen_doi.py` (viết giữa chừng, chưa nối dòng lệnh). Sẽ sửa ở
  **B4**, đọc email từ DB thay cho CSV.

**Đã chốt (01/11):**
1. Hộp ở B2 **bắt buộc ngay**: chưa xong thì không dùng được app.
2. **Anh tự deploy** server cũ. Tôi viết module, kèm hướng dẫn ghép 2 dòng.
3. LPS **không có import hàng loạt**, nhưng có **API để khách tự đăng ký** (`/api/auth/sign-up` → mã 6 số →
   `/sign-up/verify`, đọc từ Swagger). → **B2 tạo luôn tài khoản LPS trong app cũ**:

**B2 chi tiết, hộp "Chuyển sang LPS Center" (bắt buộc):**
1. Khách **gõ lại key cũ**. App so với key đã lưu trên máy.
2. Khách nhập **họ tên, email, mật khẩu LPS** (ít nhất 8 ký tự). App gọi `POST /api/auth/sign-up`, LPS gửi
   **mã 6 số** vào email, khách nhập mã, app gọi `/sign-up/verify`. Tài khoản được tạo và **email đã xác minh**.
   Nếu email đã có tài khoản (409), app chuyển sang "Đã có tài khoản": nhập mật khẩu, gọi `/api/auth/login`
   để chứng minh đúng chủ.
3. LPS báo xong thì app gửi `key + mã máy + email` tới server cũ (B1). Server ghi `email_chuyen_doi` vào
   bản ghi key.
4. B4 chỉ cấp license cho email **có trên LPS và đã xác minh** (`emailVerifiedAt` trong danh sách khách).
   App có nói dối ở bước 3 cũng không lọt được.
- Nếu LPS đòi captcha (`AUTH_CAPTCHA_REQUIRED`, chỉ xảy ra khi vượt ngưỡng), app hướng dẫn khách đăng ký
  trong LPS Center rồi quay lại chọn "Đã có tài khoản". **Không** tự giải captcha.
- Mật khẩu LPS chỉ đi thẳng từ app tới LPS. App và server cũ **không lưu** mật khẩu.
- Cần kiểm trước khi phát hành: LPS chịu được khoảng 500 email mã xác nhận trong vài ngày (giới hạn SMTP).

## 5. Rủi ro đã biết

- **Bí mật lộ:** `key.json`, `.env`, thư mục `backups/` có khoá thật. Khoá JWT mặc định
  `plskey@lamphatstudio` cho phép tự ký token admin server cũ. Phải vá **trước** khi thông báo
  chuyển đổi, vì lúc đó sẽ có người dò server cũ.
- **Mạo nhận key:** ai có chuỗi key của người khác cũng nhận được. Giảm bằng cách đối chiếu thêm
  `customer_name`, hoặc yêu cầu khách mở app cũ trên đúng máy đã kích hoạt để app gửi kèm `machine_id`.
- **Bản server đang chạy khác bản trên đĩa** (có MoMo `orders`/`payments`). Script chỉ **đọc**
  Firebase nên không bị ảnh hưởng, nhưng cần xem lại 4 đơn MoMo có key chưa nằm trong `active*` không.
- Mọi lệnh **ghi** lên LPS thật đều hỏi anh **từng lần**.
- ~~Chưa rõ: nút "Thu hồi" trên Launcher có thu hồi cả license không.~~ **Đã rõ 01/11:** anh tự thu hồi
  LPS-HBSM và LPS-4CAR trên Admin. Nút "Thu hồi" trên Launcher chỉ gỡ máy, license vẫn ACTIVE
  (đo trên LPS-NDUD). Key test BF0S vẫn ghi `XONG` trong `migration/`, dù license `fd48d0cb` của nó đã bị
  thu hồi. Đây là cố ý, không cần sửa.

## 6. Nhật ký sửa kế hoạch

- **01/11 — Hiệu chỉnh 4b → 4c sau khi anh yêu cầu đọc repo 2.0.27.** Lệch so với kế hoạch đã duyệt ở repo app
  (`ROADMAP-TICH-HOP-LPS-SDK.md`):
  - B1 định deploy lên `api.thpteam.sbs`, trong khi đã chốt là không sửa máy chủ cũ;
  - B1 ghi vào `active/…`, trái Q13;
  - `migration/` thay vì `lps_migration/`;
  - B5 tự đặt ra bản 2.0.29.

  B1 **chưa deploy**, nên chưa có gì hỏng. Firebase thật mới có 2 bản ghi thử ở `migration/`.

- **01/11 — C1c: `lps_migration/` rời khỏi pls-key sang DB chuyển đổi riêng (N8nAgent).** Lệch Q13 (roadmap app ghi
  "chỉ ghi `lps_migration/`" trong pls-key). Vì sao: để dịch vụ trên CapRover không phải cầm khoá ghi được pls-key.
  Hệ quả: `pls-key` không bị ghi gì trong cả quá trình chuyển đổi.

- **01/11 — `status = inactive` không phải thu hồi.** Bản nháp đầu coi 180+ key `inactive` là đã bị
  vô hiệu và không cấp. Đọc lại `update_key` (app.py ~dòng 1021) thì thấy `inactive` chỉ đặt
  `activated=False`, nghĩa là admin reset máy để khách kích hoạt lại máy khác. `verify_license` không
  xét `status`. Nếu giữ quy tắc cũ, ~185 khách đang dùng hợp lệ sẽ **mất quyền**. Đã đổi thành: quyền
  = đúng thứ `verify_license` / `verify_pro_license` đang trả. Key đã bị xoá khỏi Firebase thì tự
  nhiên không còn.
- **01/11 — Pro chỉ tính khi `is_pro = true`.** Có ~119 key mang `is_pro=false` nhưng `pro_expires_at`
  còn ở tương lai (Pro đã bị gỡ). Server cũ trả `has_pro = is_pro`, nên những key này không được Pro.
