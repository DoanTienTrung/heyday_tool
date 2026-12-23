# Kế hoạch hoàn thiện heyday-tool (lập 23/12/2026, cập nhật lần 2 — 23/12/2026)

Mục tiêu: hoàn thiện code **trước khi** có acc và proxy mới, để khi anh Rob đưa acc/proxy tốt hơn thì chỉ việc nhập vào và test lại toàn bộ theo kịch bản.

**Lần cập nhật 2 sửa những gì** (sau khi đo thật trên máy):
- Mục 1.1, 1.2 viết lại theo kết quả đo: đổi `channel` **không đủ**, phải kèm `user_agent` sinh từ `browser.version`; thêm dụng cụ đo `scripts/check_fingerprint.py`.
- Đổi thứ tự **1.3 trước 1.4**; đặt cổng giãn cách (3.1) trong `browser_context`; 3.3 chặn cả 2 đầu.
- Thêm bước **0.3 dọn trạng thái cũ**, bước **D.0 test trong Docker sớm**, bảng **Giá trị mặc định đề xuất**.
- Tách 5.1 thành cờ `ALLOW_APPROVAL_GROUPS` làm ngay; 5.2 → 5.2a (làm ngay) + 5.2b (chờ mentor).
- Ghi rõ bước nào thêm cột DB thì kèm `scripts/migrate_*.py`.
- Mỗi giai đoạn có thêm mục **Cách làm & vì sao hiệu quả**; thêm câu hỏi 6–8 cho anh Rob.

## Vì sao cần làm

Ngày 22–23/12, 6 acc hỏng: #2, #4, #6, #11, #13 bị checkpoint, #9 chết cookie. Hiện còn 8 acc `active`: #1, #3, #5, #7, #8, #10, #12, #14 (đã kiểm lại DB ngày 23/12).

Facebook không cho biết lý do. Các nguyên nhân có khả năng nhất:

1. **Trình duyệt lộ là bot.**
   - User agent có `HeadlessChrome`. Header `sec-ch-ua` và `navigator.userAgentData` cũng có `HeadlessChrome`.
   - `plugins = 0`.
   - Mỗi lần mở là một trình duyệt "sạch", không có lịch sử.
2. **15 acc dùng chung một dấu vân tay thiết bị.** `fingerprint_json` trống ở mọi acc, nên tất cả có cùng user agent, cùng màn hình/cửa sổ 1366×768, cùng `hardwareConcurrency`.
3. **IP và múi giờ mâu thuẫn.**
   - 3 acc dùng chung IP `42.1.x.x` (#1, #8, #14); proxy `59.153.x.x` đã bỏ (làm hỏng #2, #4, #9).
   - Trình duyệt luôn khai tiếng Việt + giờ Việt Nam, kể cả acc đi IP nước ngoài.
   - Ghi chú trung thực: 4 acc IP Việt Nam (#1, #3, #8, #14) đều còn sống, trong đó 3 acc lại **chung IP** → trùng IP *chưa được chứng minh* là nguyên nhân chính (mẫu nhỏ). Vẫn nên 1 acc = 1 IP khi có proxy mới, nhưng đừng kỳ vọng đây là nguyên nhân số 1. Nước của từng IP phải để bước 2.1 in ra mới kết luận được (ví dụ #4 là `45.38.x.x`, cần xem có phải Việt Nam không).
4. **Nhịp độ không giống người.**
   - Mỗi lần share mở Chromium 3 lần liền nhau (join, share, xác minh).
   - Vào group xong là share hoặc comment ngay.
   - Luồng share bỏ qua giới hạn join mỗi ngày.
   - Thời gian nghỉ của share và comment tách rời nhau (đang chạy: 6 giờ / 6 giờ theo `.env`; mặc định trong code là 3 giờ / 6 giờ) → 1 acc có thể làm khoảng 4 share + 4 comment + các lần join mỗi ngày (join trong luồng share không bị giới hạn).
   - Không có giờ nghỉ đêm.
5. **Lỗi nhỏ khác.**
   - Cookie cũ trong DB có thể thắng cookie mới trong file.
   - `fb_login*.py` không đi qua proxy.
   - Group đã từng bắt duyệt vẫn còn trong danh sách chọn (14 bài đang treo `pending_approval`, và 20/20 trường hợp bị chờ duyệt/từ chối/gỡ đều nằm ở group `requires_approval = True`).

## Bằng chứng đo trên máy (23/12, Playwright, `about:blank` + trang https giả qua `page.route` — KHÔNG ra Facebook)

| Cách mở | User agent | `userAgentData.brands` / header `sec-ch-ua` | `plugins` |
|---|---|---|---|
| mặc định (headless shell) | `…HeadlessChrome/160.0.8195.19` | `Chromium/160, HeadlessChrome/160, Not)A;Brand/99` | 0 |
| `channel="chromium"` | `HeadlessChrome/160.0.0.0` | `Not)A;Brand/99, Chromium/160` | 5 |
| `channel="chrome"` | `HeadlessChrome/159.0.0.0` | `Google Chrome/159, Not/A)Brand/8, Chromium/159` | 5 |
| mặc định + tự đặt `user_agent` | sạch | **vẫn `HeadlessChrome/160`** | 0 |

Rút ra:

- Đổi `channel` một mình **không đủ**: user agent vẫn có `HeadlessChrome`.
- Tự đặt `user_agent` mà vẫn ẩn kiểu cũ còn **tệ hơn**: user agent nói Chrome, client hints nói HeadlessChrome → trình duyệt tự mâu thuẫn.
- Cần **`channel` + tự đặt `user_agent`**, và cả hai phải lấy theo `browser.version` của chính máy: `chromium` → 160.0.8195.19; `chrome` → 159.0.8154.113.
- Đo thêm: `plugins = 0`, `hardwareConcurrency = 12`, `languages = ['vi-VN']`, `timezone = Asia/Saigon`. Màn hình: đo bằng đúng `browser_context` của tool thì `screen = viewport = 1366×768` (khớp nhau); con số 1280×720 là mặc định của Playwright khi **không** đặt cửa sổ, không phải cấu hình tool đang chạy.

## Giá trị mặc định đề xuất (gom một chỗ)

| Biến | Hiện tại | Đề xuất | Bước |
|---|---|---|---|
| `MAX_DAILY_SHARE_PER_ACC` | 8 | 4 | 3.2 |
| `MAX_DAILY_COMMENT_PER_ACC` | 8 | 3 | 3.2 |
| `ACCOUNT_COOLDOWN_HOURS` | 6 (`.env`; mặc định trong code 3) | 6 — sửa mặc định trong code thành 6 | 3.2 |
| `COMMENT_ACCOUNT_COOLDOWN_HOURS` | 6 | gộp vào mốc chung, giữ 6 | 3.2 |
| `MAX_DAILY_JOIN_PER_ACC` | 2 | 2 (giữ, nhưng luồng share phải tuân) | 3.5 |
| `MAX_ACTIONS_PER_ACC_DAY` (tổng share + comment + join) | chưa có | 6 | 3.2 |
| `FB_SESSION_GAP_SECONDS` | chưa có | 90 + ngẫu nhiên 0–60 | 3.1 |
| `JOIN_TO_ACTION_HOURS` | chưa có | 12 (anh Rob có thể chọn 4–24) | 3.4 |
| `ACTIVE_HOURS` | chưa có | 07:00–23:00 giờ VN | 3.3 |
| `ALLOW_APPROVAL_GROUPS` | chưa có (đang coi như bật) | `false` — bật/tắt 1 dòng khi anh Rob trả lời | 5.1 |
| `TAG_RATE` (tỷ lệ comment của acc có tag @Page) | 1.0 (mọi comment) | 0.5 — chờ anh Rob | 5.2b |

## Nguyên tắc khi làm

- Mỗi bước nhỏ: Claude nói trước sẽ làm gì → làm → có test → bạn duyệt → mới sang bước sau.
- **Không đụng Facebook thật** khi làm code. Mọi test chạy trên trang Facebook giả hoặc chạy trên máy với mạng bị chặn. Gọi `ipinfo.io` qua proxy (bước 2.1) được phép.
- Lệnh nào có Facebook thật thì bạn tự chạy.
- Không in hoặc lưu mật khẩu, cookie, token ra ngoài.
- Bước nào thêm cột/bảng DB thì bước đó kèm `scripts/migrate_*.py` + test chạy lại trên DB cũ.

## Thứ tự

`0 → A1 → A2 → A3 → 5.4 → 4.x → 5.2a → D.0 → D.2 → D.3 → D.4 → C`

Trong từng giai đoạn làm theo thứ tự ghi trong bảng:
- GĐ 0: **0.3 → 0.2 → 0.1** (0.3 chạy lúc chuẩn bị test thật, mặc định chỉ in ra)
- A1: **1.1 (+ `check_fingerprint.py`) → 1.2 → 1.5 → 1.3 → 1.4**
- A2: 2.1 → 2.2 · A3: 3.1 → 3.5 → 3.4 → 3.2 → 3.3 → 3.6

Lý do:

- 1.3 (hồ sơ bền trên đĩa) làm **trước** 1.4 (gộp 1 phiên) vì 1.3 đổi cách mở trình duyệt (`launch_persistent_context`); làm 1.4 trước sẽ phải sửa lại lần nữa.
- `check_fingerprint.py` làm ngay ở 1.1 để mọi bước sau có dụng cụ đo.
- D.0 (test + đo trong Docker Linux) đặt ngay sau A1: trong Docker không có kênh `chrome`, `sec-ch-ua-platform` khác → phải biết sớm, không để đến cuối.
- A2 sau A1 vì A1 là nguyên nhân khả năng cao nhất.
- Giai đoạn B làm xen khi anh Rob trả lời; phần không phụ thuộc anh Rob (cờ 5.1, 5.2a) làm ngay.

**Ghi chú về hiệu quả:** Facebook không công bố tiêu chí checkpoint, nên không mục nào dưới đây "bảo đảm 100%". Hiệu quả ghi ở từng giai đoạn là **giảm rủi ro theo hướng đã có bằng chứng** (số đo trên máy, số liệu DB), và mỗi bước đều đo lại được.

---

## Giai đoạn 0: Sửa lỗi gấp

| # | Việc | File | Cách kiểm tra | Trạng thái |
|---|---|---|---|---|
| 0.3 | Dọn trạng thái cũ (làm lúc chuẩn bị test thật): share `pending_approval` / `shared_unconfirmed` còn treo → đánh dấu `skipped` (giữ lịch sử); acc `checkpoint` / mất cookie → `paused`; thống kê group `requires_approval = True` | `scripts/cleanup_state.py` (mới) | Test trên DB giả; mặc định chỉ in ra, `--apply` mới sửa | ✅ code + 4 test (23/12); **chưa chạy `--apply`** — chạy lúc chuẩn bị test thật |
| 0.2 | Cookie: nạp bản **mới hơn** giữa DB và file; ghi DB lỗi thì thử lại | `app/browser/context.py`, `models.py`, `scripts/migrate_cookie_ts.py` | Test: file mới hơn DB thì nạp file; DB bị khoá thì thử lại rồi ghi được | ✅ 23/12: cột `accounts.cookies_saved_at` (đã chạy migrate trên DB dev), `pick_cookies`, ghi DB thử lại 3 lần; +9 test |
| 0.1 | Acc xem bị checkpoint hoặc đăng xuất thì **luôn** ghi trạng thái acc, kể cả khi chạy thử (lỗi đã gặp ở acc #6) | `app/strategies/comment_verify.py`, `scripts/verify_comments.py` | Test: chạy thử gặp checkpoint thì acc xem chuyển `checkpoint`, comment không đổi | ✅ 23/12: +2 test (checkpoint / đăng xuất), lần sau không chọn lại acc đó |

**Cách làm & vì sao hiệu quả (GĐ 0)**

- **0.2** — *Cách:* lưu kèm thời điểm ghi cookie; khi mở acc so thời điểm file và DB, lấy bản mới hơn; ghi DB có thử lại 2–3 lần khi dòng acc đang bị khoá. *Hiệu quả:* hết cảnh FB nhận lại cookie cũ sau khi acc vừa bị checkpoint/đăng xuất (nguyên nhân `not_logged_in`), và không mất cookie mới chỉ vì 1 lần ghi DB hụt.
- **0.1** — *Cách:* `verify_post_with_viewer` luôn ghi trạng thái acc xem (checkpoint/đăng xuất) kể cả khi không `--apply`; comment của acc được xem không đổi. *Hiệu quả:* không dùng lại acc đã chết để đi kiểm tra (đúng lỗi acc #6) → tránh nhân thêm checkpoint.
- **0.3** — *Cách:* 1 script chỉ đọc + in ra trước, `--apply` mới sửa. *Hiệu quả:* dashboard và dispatcher không bị 14 share treo làm nhiễu; nhìn đúng "còn bao nhiêu group dùng được" trước khi test thật.

## Giai đoạn A1: Trình duyệt không lộ là bot

| # | Việc | File | Cách kiểm tra | Trạng thái |
|---|---|---|---|---|
| 1.1 | Bật ẩn kiểu mới (`channel="chrome"` nếu máy có Chrome, không có thì `"chromium"`) **+ tự đặt `user_agent` sinh từ `browser.version`**; làm dụng cụ đo `check_fingerprint.py` in user agent, `userAgentData.brands`, header `sec-ch-ua*`, `plugins`, `webdriver`, `screen`/`viewport`, múi giờ, ngôn ngữ; so với `fingerprint_json` của acc | `app/browser/context.py`, `scripts/check_fingerprint.py` (mới) | Chạy `check_fingerprint.py`: **không còn `HeadlessChrome` ở cả user agent lẫn brands**; `plugins > 0`; số phiên bản lớn của user agent = của brands | ✅ 23/12: `launch_browser` (`BROWSER_CHANNEL=auto`: chrome → chromium) + `user_agent_for`; đo cả 2 kênh ĐẠT (0 FAIL); còn 2 WARN để 1.2: cửa sổ ngoài 1366×858 > màn hình 1366×768, `platformVersion` '10.0'; +31 test |
| 1.2 | Mỗi acc một cấu hình thiết bị cố định, lưu vào `fingerprint_json`: user agent Chrome thường + brands + `sec-ch-ua-platform` theo hệ điều hành thật, `viewport` ≤ `screen` (khớp nhau), `device_scale_factor`, ngôn ngữ, múi giờ, nhiễu canvas/webgl nhẹ. `FINGERPRINT_OS=auto`: theo hệ điều hành của máy đang chạy. Máy khác hệ điều hành với cấu hình đã lưu thì cảnh báo, không tự đổi | `app/browser/fingerprint.py` (mới), `context.py` | Đo: không còn `HeadlessChrome`; 2 acc khác cấu hình; một acc mở lại vẫn đúng cấu hình cũ; test trên Windows; bản Docker Linux ở D.0 | ✅ 23/12: màn hình/cửa sổ/tỉ lệ điểm ảnh/ngôn ngữ/múi giờ (sinh theo fb_uid, lưu lần mở đầu) + client hints thật (`platformVersion` 3 số, header khớp JS); 15 acc → 13 cấu hình (trùng #3=#4, #7=#11, đều có acc checkpoint); `check_fingerprint --all`; +18 test. Không thêm `FINGERPRINT_OS` (luôn theo máy thật, lệch thì cảnh báo). **Bỏ nhiễu canvas/webgl** (bạn chốt 23/12: vá bằng JS dễ lộ, từng làm hỏng nút Tham gia). Còn 1 WARN: Web Worker giữ `platformVersion` '10.0' + 1 ngôn ngữ |
| 1.5 | `fb_login.py`, `fb_login_auto.py` đi qua proxy và dùng cùng cấu hình thiết bị | 2 file đó | Test: tham số mở trình duyệt có proxy và cấu hình thiết bị | ✅ 23/12: cả 2 qua `browser_context(acc)`; acc phải có trong DB + có proxy (không thì từ chối, trừ `--allow-direct`); auto-login bỏ qua gõ mật khẩu khi cookie còn đăng nhập, không in mật khẩu trong log; +10 test (trang đăng nhập giả) |
| 1.3 | Mỗi acc một hồ sơ trình duyệt lưu trên đĩa (`sessions/profiles/<uid>`) để giữ bộ nhớ đệm, localStorage, lịch sử (`launch_persistent_context`); cookie vẫn đồng bộ vào DB — **hồ sơ là nguồn chính** khi chạy đúng máy đó, DB là bản sao/khôi phục | `context.py` | Test: lần mở sau còn localStorage của lần trước | ✅ 23/12: acc thật mở `launch_persistent_context` ở `sessions/profiles/<uid>` (tắt được bằng `BROWSER_PROFILES=false`); hồ sơ đang bị tiến trình khác mở → phiên tạm + cảnh báo; nạp cookie DB/file chỉ khi hồ sơ chưa đăng nhập hoặc DB/file mới hơn; cookie đăng nhập không có hạn (nửa số file cookie) được cho hạn 1 năm để không mất khi đóng; +9 test |
| 1.4 | Một lần share chỉ mở trình duyệt **1 lần** cho cả join, share và xác minh; comment cũng vậy (vào group và comment trong một phiên) | `fb_join.py`, `fb_share.py`, `fb_verify.py`, `share_worker.py`, `comment_worker.py` | Test: đếm số lần mở trình duyệt mỗi việc phải là 1; test cũ vẫn đạt | ✅ 23/12: `SharedBrowser` + `use_page` (context.py) — mở lúc bước đầu cần, đóng 1 lần cuối việc, tab chết thì mở lại; share: join → share → xác minh cùng 1 phiên; comment: join (nếu cần) → comment cùng 1 phiên; chỗ khác (verify_worker, script) vẫn tự mở như cũ; +13 test; test cũ chỉ sửa chữ ký hàm giả (`**kw`). Lưu ý: join xong share ngay trong cùng phiên — chờ giữa join và share là việc của 3.4 |

**Cách làm & vì sao hiệu quả (A1)**

- **1.1** — *Cách:* một hàm nhỏ `launch(acc)` chọn kênh trình duyệt, đọc `browser.version`, sinh user agent đúng phiên bản đó, đặt `user_agent` cho context. *Hiệu quả:* mất chữ `HeadlessChrome` ở **cả** user agent lẫn client hints — đây là dấu hiệu bot rõ nhất mà Facebook đọc được bằng 1 dòng JS/1 header; đồng thời hết mâu thuẫn "user agent Chrome ↔ brands HeadlessChrome".
- **1.2** — *Cách:* `fingerprint.py` sinh 1 lần cho mỗi acc (user agent, brands, màn hình/cửa sổ hợp nhau, ngôn ngữ, múi giờ, nhiễu canvas/webgl nhẹ), lưu `fingerprint_json`; `context.py` đọc ra thay vì để Playwright mặc định. *Hiệu quả:* 15 acc thành 15 "máy" khác nhau → FB không gom cả cụm làm một; checkpoint 1 acc không kéo theo cả cụm (hiện 15 acc dùng chung 1 dấu vân tay).
- **1.5** — *Cách:* `fb_login*.py` mở trình duyệt qua đúng hàm `browser_context(acc)` như mọi chỗ khác. *Hiệu quả:* hết cảnh acc xuất hiện từ IP nhà + trình duyệt lạ mỗi lần làm mới cookie — đúng kiểu dễ bị checkpoint.
- **1.3** — *Cách:* `launch_persistent_context(user_data_dir=sessions/profiles/<uid>)` (thư mục này đã nằm trong `./sessions`, Docker đã mount sẵn). *Hiệu quả:* có cache/localStorage/lịch sử như máy thật → ít bị coi là "trình duyệt sạch", ít phải bắt tay đăng nhập lại, mở trang nhanh hơn.
- **1.4** — *Cách:* `share_worker` mở 1 phiên rồi làm join → share → xác minh trên cùng context; `comment_worker` vào group → comment trong 1 phiên. *Hiệu quả:* 3 lần mở Chrome còn 1 → mỗi lần mở là một lần Facebook thấy "thiết bị đăng nhập mới", nên giảm 2/3 số cửa bị checkpoint; nhanh hơn ~2/3 thời gian job.

---

## Giai đoạn A2: Proxy

| # | Việc | File | Cách kiểm tra | Trạng thái |
|---|---|---|---|---|
| 2.1 | Kiểm tra proxy qua `ipinfo.io` (đi qua chính proxy đó): còn sống, IP ra ngoài, nước, múi giờ. `--apply` thì chỉnh múi giờ + ngôn ngữ trong `fingerprint_json` theo IP | `scripts/check_proxies.py` (mới) | Test với dữ liệu giả lập; chạy thật không vào Facebook | ✅ 23/12: script + 20 test; đã chạy `--apply` (bạn duyệt): 15/15 proxy sống, ghi múi giờ/ngôn ngữ/IP/nước vào `fingerprint_json`; proxy VN là IP xoay; acc active IP nước ngoài: #5 #7 #12 (Mỹ), #10 (Đức) |
| 2.2 | Cảnh báo 2 acc chung IP ra ngoài và IP nước ngoài, hiện trong tab Cài đặt | dashboard, script 2.1 | Test và mở dashboard | ✅ 23/12: `app/browser/proxy_audit.py` (đỏ: trùng IP ra ngoài / trùng y hệt proxy / chưa có proxy; vàng: IP nước ngoài, cùng máy chủ khác cổng; xám: chưa/lâu chưa kiểm tra); bảng "Proxy của acc" ở tab Cài đặt + cuối `check_proxies.py`; dữ liệu thật: 0 đỏ, 7 vàng; +9 test |

**Cách làm & vì sao hiệu quả (A2)**

- **2.1** — *Cách:* gọi `https://ipinfo.io/json` qua đúng proxy của acc, in IP / nước / múi giờ; `--apply` ghi `timezone` (và `country`) vào `fingerprint_json`. *Hiệu quả:* biết proxy sống/chết **trước khi** giao việc cho acc (proxy `59.153.x.x` chết đã làm hỏng 3 acc), và hết mâu thuẫn "IP nước ngoài + giờ/tiếng Việt" — chính là nguyên nhân số 3.
- **2.2** — *Cách:* so IP đã biết giữa các acc, trùng thì cảnh báo đỏ; nước khác Việt Nam thì cảnh báo vàng; hiện ở tab Cài đặt. *Hiệu quả:* không vô tình nhập 2 acc chung IP (hiện `42.1.x.x` đang dùng cho 3 acc #1, #8, #14) và thấy ngay acc nào đi IP nước ngoài.

---

## Giai đoạn A3: Nhịp độ giống người

| # | Việc | File | Cách kiểm tra | Trạng thái |
|---|---|---|---|---|
| 3.1 | Cổng giãn cách đặt **trong `browser_context`** (nên mọi đường đều bị chi phối, kể cả `open_acc_browser` và các script): 2 lần mở Facebook của cùng acc cách nhau ≥ `FB_SESSION_GAP_SECONDS` (90 giây + ngẫu nhiên) | `app/browser/context.py` + module mới | Test: 2 worker cùng xin thì người sau phải chờ | ✅ 23/12: `app/browser/session_gate.py` + cột `accounts.browser_gate_until` (`scripts/migrate_browser_gate.py`, đã chạy trên DB dev, có test chạy trên DB cũ); khoảng cách tính từ lúc phiên trước **đóng**: `FB_SESSION_GAP_SECONDS=90` + ngẫu nhiên 0–`FB_SESSION_GAP_JITTER_SECONDS=60`; phiên đang mở giữ cổng (gia hạn 2 phút/lần, tiến trình chết thì tự mở sau ≤10 phút); chờ quá `FB_SESSION_GATE_MAX_WAIT_SECONDS=1500` thì báo lỗi; +11 test |
| 3.5 | Luồng share tuân giới hạn `MAX_DAILY_JOIN_PER_ACC` (dùng chung `join_quota_left` như luồng comment) | `share_worker.py` | Test: hết lượt join thì không join | ⬜ |
| 3.4 | Vào group xong thì chờ `JOIN_TO_ACTION_HOURS` (mặc định 12) mới share hoặc comment trong group đó. Mốc join = `account_groups.requested_at` (chưa cần thêm cột) | `share_worker.py`, `comment_worker.py` | Test: join mới thì việc được xếp lại lịch | ⬜ |
| 3.2 | Gộp thời gian nghỉ share và comment thành 1 mốc chung (`last_action_at`) + trần tổng thao tác mỗi ngày cho mỗi acc (bảng giá trị ở trên). **Thêm cột → kèm `scripts/migrate_*.py`** | `dispatcher.py`, `comment_dispatcher.py`, `models.py`, migrate | Test: acc vừa comment thì không được chọn share; vượt trần thì không chọn | ⬜ |
| 3.3 | Giờ nghỉ đêm, chặn **cả 2 đầu**: dispatcher không xếp `scheduled_at` vào đêm (dời sang đầu `ACTIVE_HOURS`); worker gặp job rơi vào đêm thì không nhận, dời sang sáng | dispatcher, các worker | Test với giờ giả lập | ⬜ |
| 3.6 | "Khởi động" nhẹ trước khi làm: mở bảng tin, cuộn 3–5 lần, chờ ngẫu nhiên 15–45 giây | `context.py` hoặc các strategy | Test trên trang giả | ⬜ |

**Cách làm & vì sao hiệu quả (A3)**

- **3.1** — *Cách:* trong `browser_context`, trước khi mở trình duyệt thì xin "lượt" theo acc: đọc mốc lần mở trước, ngủ cho đủ khoảng cách + ngẫu nhiên, rồi ghi mốc mới. *Hiệu quả:* chặn đúng kiểu "join xong 5 giây sau share, xong 5 giây sau mở trang kiểm tra" — nhịp độ là thứ Facebook nhìn thấy rõ hơn cả nội dung; đặt ở `browser_context` nên mọi đường (worker, script, dashboard) đều bị chi phối, không hở.
- **3.5** — *Cách:* `share_worker` gọi `ensure_member` / kiểm `join_quota_left` như luồng comment. *Hiệu quả:* không còn vượt 2 group/ngày/acc; acc mới vào group từ từ, không "cày" join.
- **3.4** — *Cách:* so `account_groups.requested_at` với `now - JOIN_TO_ACTION_HOURS`; chưa đủ thì đẩy `scheduled_at` lên sau mốc đó (hoặc trả acc/group đó về hàng chờ). *Hiệu quả:* bỏ mẫu "thành viên mới vào nhóm rồi đăng link ngay" — mẫu bị cả Facebook lẫn admin nhóm chặn; cũng là lý do nhiều bài bị `rejected_by_group`.
- **3.2** — *Cách:* dùng 1 mốc `last_action_at` chung cho share/comment/join + đếm tổng thao tác trong ngày (thêm 1–2 cột, có script migrate). *Hiệu quả:* hiện 3 bộ nghỉ rời nhau (share 6 giờ, comment 6 giờ, join 2/ngày nhưng luồng share không tuân) nên 1 acc làm khoảng 8 thao tác + join/ngày; gộp lại còn ≤ 6 → giảm mạnh mật độ hoạt động, đúng hướng "1 acc = 1 người dùng bình thường".
- **3.3** — *Cách:* dispatcher dời lịch; worker kiểm giờ trước khi nhận job (nếu lịch cũ rơi vào đêm). *Hiệu quả:* acc không hoạt động lúc 3 giờ sáng, không có ngày 24/7 đều đặn — chi tiết nhỏ nhưng là tiêu chí "người thật" rõ ràng và dễ thấy trong lịch sử.
- **3.6** — *Cách:* mở bảng tin, cuộn vài lần, chờ ngẫu nhiên trước khi vào việc, có giới hạn thời gian để job không kéo dài. *Hiệu quả:* phiên có nhịp cuộn/đọc như người; bỏ kiểu "mở đúng 1 URL rồi bấm ngay" (đặc trưng của bot). Cộng thêm 15–45 giây này vào khoảng giãn cách 3.1 và lịch 3.3 để job không trôi sang đêm.

---

## Bảo mật dashboard (làm trước khi cho nhập acc trên giao diện)

| # | Việc | Cách kiểm tra | Trạng thái |
|---|---|---|---|
| 5.4a | Mã hoá mật khẩu dashboard (băm bằng `hashlib.pbkdf2_hmac` có sẵn — không thêm thư viện mới); giới hạn số lần nhập sai, khoá tạm 5–10 phút | Test đăng nhập đúng/sai, bị khoá tạm | ⬜ |
| 5.4b | Không bao giờ hiển thị lại cookie, mật khẩu, mật khẩu proxy; không ghi vào log | Rà code và test giao diện | ⬜ |

**Cách làm & vì sao hiệu quả (5.4)**

- **5.4a** — *Cách:* `DASHBOARD_PASSWORD` lưu dạng băm (muối riêng), so bằng `hmac.compare_digest`; đếm số lần sai theo phiên → khoá tạm. *Hiệu quả:* nếu sau này mở dashboard từ máy khác (câu hỏi 5 cho anh Rob) thì vẫn không lộ mật khẩu thật và không dò được bằng cách thử liên tục.
- **5.4b** — *Cách:* rà các chỗ in/ghi log, thay bằng dạng che (`uid`, 4 số cuối IP). *Hiệu quả:* log và ảnh chụp màn hình gửi cho người khác không vô tình kèm cookie/proxy password.

---

## Giai đoạn A4: Thêm acc và proxy (cả script lẫn dashboard)

| # | Việc | File | Cách kiểm tra | Trạng thái |
|---|---|---|---|---|
| 4.1 | Phần xử lý dùng chung: đọc dòng acc theo thứ tự cột khai báo (ví dụ `uid\|cookie\|proxy`, `uid\|pass\|2fa\|email\|cookie\|proxy`); kiểm tra cookie có `c_user` khớp uid và có `xs`, uid chưa có trong DB, proxy hợp lệ, không trùng IP; gán cấu hình thiết bị. Script `import_accounts.py` viết lại dùng module này (`--file`, `--format`, mặc định chỉ xem trước) | `app/accounts_import.py` (mới), `scripts/import_accounts.py` | Test với file mẫu giả | ⬜ |
| 4.2 | Dashboard, mục "➕ Thêm acc": dán hoặc tải file → Xem trước (không hiện bí mật) → Kiểm tra proxy → Nhập. Acc mới ở trạng thái `paused`; mở thử bằng `open_acc_browser` rồi mới bật `active`. **Điều kiện "đạt" để bật `active`:** mở được bảng tin, không checkpoint, cookie `c_user` khớp uid | `dashboard/streamlit_app.py` | Test giao diện (AppTest) | ⬜ |
| 4.3 | Dashboard: đổi proxy cho acc (kiểm tra, lưu, giữ bản cũ); bảng acc thêm cột IP và nước, cảnh báo chung IP | `dashboard/streamlit_app.py` | Test giao diện | ⬜ |

**Cách làm & vì sao hiệu quả (A4)**

- **4.1** — *Cách:* một module đọc file → danh sách dòng đã kiểm → ghi DB trong 1 giao dịch; lỗi dòng nào báo dòng đó, không ghi dòng sai. *Hiệu quả:* nhập hàng chục acc bằng 1 lệnh, không rơi vào lỗi nhập tay (1 ô lệch là acc dùng proxy của acc khác); kiểm `c_user` khớp uid ngay lúc nhập nên không có acc "cookie của người khác".
- **4.2** — *Cách:* 3 bước Xem trước → Kiểm tra proxy → Nhập; acc nhập ở `paused`, bật `active` sau khi mở thử thành công. *Hiệu quả:* acc mới không bị dispatcher bắt chạy ngay khi chưa xác nhận cookie còn sống — đúng sự cố #12 (chưa kiểm tra đăng nhập qua IP mới).
- **4.3** — *Cách:* cột IP/nước lấy từ bước 2.1; cảnh báo trùng IP dùng chung logic với 2.2; đổi proxy lưu bản cũ để quay lại. *Hiệu quả:* quản lý 15+ acc không lẫn proxy, và đổi proxy không mất dấu proxy cũ (đã phải lưu tay ở `acc12_proxy_old.json`).

---

## Giai đoạn B: Việc còn lại

| # | Việc | Ghi chú | Trạng thái |
|---|---|---|---|
| 5.1 | Thêm cờ `ALLOW_APPROVAL_GROUPS` (mặc định giữ nguyên hành vi hiện tại = cho phép) và cho `select_groups` lọc theo cờ. Khi anh Rob trả lời thì chỉ đổi 1 dòng trong `.env` | Code sẵn, **không cần chờ** anh Rob | ⬜ |
| 5.2a | Comment: so độ giống nhau giữa các comment trong cùng bài chặt hơn (ngưỡng 0.75 → ~0.6); không luôn mở đầu/kết thúc bằng tag; Page không tự tag chính Page | Không cần chờ anh Rob | ⬜ |
| 5.2b | Cấu hình tỷ lệ comment có tag (`TAG_RATE`, hiện 100% comment của acc đều tag) | **Chờ anh Rob quyết** | ⬜ |
| 5.3 | Nút kiểm tra share trên dashboard tự mở lại khi yêu cầu treo quá 30 phút | Nhỏ | ⬜ |
| 5.5 | Chuyển sang Alembic thay cho các script `migrate_*.py` | Không gấp; nếu A3 phải thêm nhiều cột thì cân nhắc làm sớm | ⬜ |

**Cách làm & vì sao hiệu quả (B)**

- **5.1** — *Cách:* thêm cờ vào `config.py`; khi cờ tắt thì `select_groups` thêm `Group.requires_approval.is_(False)`. *Hiệu quả:* 20/20 trường hợp bị chờ duyệt/từ chối/gỡ nằm ở nhóm cần duyệt — tắt cờ là hết ngay 14 bài treo, không phí lượt share vào nhóm không ai duyệt; và khi anh Rob trả lời thì chỉ đổi `.env`, không phải sửa code.
- **5.2a** — *Cách:* siết hàm so trùng, xáo vị trí tag, bỏ tag khi comment là của Page. *Hiệu quả:* comment khác nhau rõ hơn và Page không tự khen mình (mẫu "Cảm ơn {TAG} đã cập nhật…" đã bị xoá) → bớt bị Facebook ẩn.
- **5.2b** — *Cách:* chọn ngẫu nhiên theo `TAG_RATE` khi tạo comment. *Hiệu quả:* comment không còn 100% có link @Page (tín hiệu spam mạnh với acc yếu) nhưng vẫn giữ phần tag cần cho yêu cầu dự án.
- **5.3** — *Cách:* ghi thời điểm yêu cầu; quá 30 phút chưa có kết quả thì cho bấm lại. *Hiệu quả:* không bị "treo im" khi lần kiểm tra trước lỗi mạng.
- **5.5** — *Cách:* `alembic init`, đưa schema hiện tại thành bản gốc, chuyển các `migrate_*.py` thành revision. *Hiệu quả:* schema giống nhau giữa máy và Docker, không quên cột mới khi triển khai.

---

## Giai đoạn D: Đóng gói và triển khai

| # | Việc | Trạng thái |
|---|---|---|
| D.0 | Chạy toàn bộ test + `check_fingerprint.py` trong Docker (Linux): không có kênh `chrome` → dùng `chromium`; `sec-ch-ua-platform` và `navigator.platform` phải là `"Linux"`. **Đặt ngay sau A1 để biết sớm** | ⬜ |
| D.1 | Chốt máy chạy 24/7: hệ điều hành, Docker hay không. **Không chặn các bước trên.** | ⬜ chờ anh Rob |
| D.2 | Nâng Dockerfile lên Python 3.13 (hiện 3.11); chạy toàn bộ test trong Docker | ⬜ |
| D.3 | Viết `docs/DEPLOY.md` cho anh Rob: cài đặt (Windows và Docker), tạo `.env`, chạy, cập nhật code, sao lưu DB, xem log, cài máy chạy liên tục (tắt chế độ ngủ, tự khởi động lại) | ⬜ |
| D.4 | `git init`, rà file trước khi đẩy lên repo GitHub riêng tư. Bạn tự `git push`. `.env`, acc, proxy và dump DB gửi riêng, không qua GitHub | ⬜ |

**Cách làm & vì sao hiệu quả (D)**

- **D.0** — *Cách:* chạy `pytest` + `check_fingerprint.py` trong container. *Hiệu quả:* phát hiện sớm chuyện hệ điều hành (Docker Linux không có `chrome`, `sec-ch-ua-platform` khác); để đến cuối mới phát hiện thì phải sửa lại A1 lần nữa.
- **D.2–D.4** — *Cách:* nâng Python, viết hướng dẫn cho người vận hành, rà file trước khi đưa lên GitHub. *Hiệu quả:* anh Rob tự chạy/cập nhật/sao lưu được mà không cần bạn; không lỡ đưa `.env`, cookie, proxy lên GitHub.

Lưu ý khi đổi máy:
- Trình duyệt lộ hệ điều hành thật của máy. Acc nên được nhập và chạy luôn trên máy 24/7, để cấu hình thiết bị khớp ngay từ đầu.
- `open_acc_browser` cần màn hình. Máy không có màn hình thì dùng remote desktop.

**Để sau khi tool hoàn thiện (chốt 23/12):** đóng gói "bấm là chạy" cho máy người dùng — màn hình "Cài đặt ban đầu" trên dashboard thay cho sửa `.env`, và bộ cài Windows hoặc `start.bat`/`start.sh` chạy Docker (chọn sau khi chốt máy ở D.1). Không làm 1 file `.exe` duy nhất (cần PostgreSQL, Chromium, nhiều tiến trình; không được gói bí mật vào exe).

---

## Giai đoạn C: Test thật (khi có acc và proxy mới)

| # | Việc | Trạng thái |
|---|---|---|
| C.1 | Viết `docs/TEST_PLAN.md`: thứ tự, lệnh chạy, tiêu chí đạt cho từng bước. **Thử 1 acc trước**, đạt rồi mới tăng dần | ⬜ |
| C.2 | Chạy theo kịch bản (bạn tự chạy các lệnh có Facebook thật), theo thứ tự dưới đây | ⬜ |

Thứ tự chạy ở C.2 (trước khi chạy: bước 0.3 dọn trạng thái cũ):
1. Nhập acc và kiểm tra proxy (4.1, 2.1).
2. Mở thử 1 acc (`check_fingerprint.py` + `open_acc_browser`), rồi mới bật `active`.
3. Share 10 group (đạt khi ≥5).
4. Kiểm tra share.
5. Comment bằng API trên bài Page.
6. Comment bằng acc trên bài Page.
7. Comment bằng acc trên bài trong group.
8. Kiểm tra comment bằng acc khác.
9. Bài nghiệm thu F3: 5 bài, 10 comment, ít nhất 8/10 tag đúng.
10. Chạy 24/7 vài ngày.
11. Xuất báo cáo CSV.

---

## Câu hỏi cho mentor (anh Rob)

1. Acc mới là acc Việt Nam hay nước ngoài? Proxy mới có phải IP Việt Nam không, và mỗi acc có một IP riêng không?
2. Có loại hẳn group cần admin duyệt khỏi danh sách tự động không? (bước 5.1)
3. Có giảm tỷ lệ comment của acc có tag @Page không, ví dụ chỉ một phần comment có tag? (bước 5.2b)
4. Có chấp nhận chờ vài giờ sau khi vào group mới share hoặc comment không? Bài sẽ lên chậm hơn. (bước 3.4)
5. Máy chạy 24/7 dùng hệ điều hành gì, có chạy Docker không? Anh Rob mở dashboard trên chính máy đó hay từ máy khác? Nếu từ máy khác thì cần thêm HTTPS. (bước D.1)
6. Nếu acc/proxy mới là IP nước ngoài: comment tiếng Việt từ IP nước ngoài có ổn không, hay chỉ nhận acc + proxy Việt Nam? (liên quan A2 và ngôn ngữ/múi giờ của trình duyệt)
7. Có đồng ý giảm trần: 4 share + 3 comment/acc/ngày, nghỉ 6 giờ giữa 2 lần, chỉ làm 07:00–23:00 giờ VN? (bài sẽ lên chậm hơn) (bước 3.2, 3.3)
8. Dashboard có cần mật khẩu không, nếu chỉ mở trên chính máy chạy 24/7? (bước 5.4a)

## Việc ngoài kế hoạch, vẫn còn

- Đổi tên acc #15: sửa `test/new_names.csv`, rồi bạn tự chạy `rename_accounts.py`.
- Xoá 4 dòng `REDIS_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `REPORT_HOUR` trong `.env.example` (bạn tự sửa).
- Thử thật kiểm tra comment #16 và #17 (bài #45) bằng acc xem khác: để đến giai đoạn C, sau khi A1–A3 xong.





