# Bàn giao ngữ cảnh — heyday-tool (cập nhật 23/12/2026)

## 1. Dự án là gì
Tool lấy bài mới từ Facebook Page HeyDay rồi dùng nhiều acc Facebook **share vào các group**. **Task 2** (đang làm) thêm **comment có tag @Page** theo 2 cách:
- **Bài trên Page:** 1 comment bằng Graph API (đăng dưới tên Page), các comment còn lại do acc đăng qua trình duyệt.
- **Bài trong group:** tất cả comment do acc đăng qua trình duyệt.

**Công nghệ**
- Python 3.13 (`.venv`, Windows, Git Bash / PowerShell). Image Docker cũng 3.13 (`python:3.13-slim`, plan D.2).
- PostgreSQL trong docker (container `heyday-tool-postgres-1`, cổng 5433), truy cập qua SQLAlchemy.
- Playwright Chromium, dashboard Streamlit, APScheduler, loguru, pydantic-settings.

**Cách chạy**
- `run.bat`, hoặc `python scripts/run_all.py [--scheduler] [--no-comment] [--no-verify]`. Lệnh này chạy dashboard (cổng 8501), share worker, comment worker và verify worker. Thêm `--scheduler` để chạy thêm phần lấy bài từ Page.
- Dashboard có 5 tab: Bài viết · Kết quả share · Bình luận · 📥 Báo cáo (tải CSV) · Cài đặt.
- Cấu hình nằm trong `.env`, đọc qua `app/config.py` → `get_settings()`.
- Chưa dùng Alembic. Đổi bảng bằng các script `scripts/migrate_*.py` (lệnh `ALTER ... IF NOT EXISTS`). Máy mới phải chạy đủ các script này (mới nhất: `migrate_admin_actions.py` — R13, `migrate_status_changed.py` — T5, rồi `migrate_proxy_prev.py` và `migrate_trial_ok.py`, 24/12 — trước đó `migrate_last_action.py`, `migrate_browser_gate.py`, `migrate_cookie_ts.py`).

## 2. Quy tắc làm việc với mình (bắt buộc)
- Trả lời bằng **tiếng Việt**.
- **Nói mình sẽ làm gì trước khi làm.** Đi **từng bước nhỏ**: mình duyệt xong bước này mới sang bước sau, không làm hàng loạt.
- Khi xin duyệt, đặt câu hỏi ở **đoạn cuối, tách riêng**, ghi rõ việc gì và làm trên cái gì.
- **Không đọc `.env` / `.env.example`**, không `git push`. Kiểm tra cấu hình chỉ qua `get_settings()`, không in giá trị bí mật. File `.env*` cần sửa thì để mình tự sửa.
- **Không tự làm thao tác Facebook thật**: share, join, đổi tên, comment, kể cả đăng nhập để kiểm tra. Lệnh nào đụng tới Facebook thì đưa mình tự chạy.
- **Bảo mật:** không in mật khẩu, cookie, token hay mật khẩu proxy; phải che đi. Log, cột lỗi trong DB và dashboard đã tự che qua `app/redact.py` (plan 5.4b); `print()` thì không — in lỗi/đối tượng ra màn hình thì bọc `redact(...)`. Các file nhạy cảm:
  - `test/proxies_ok.txt`, `test/01-TAI-KHOAN-UID-COOKIE-PROXY.txt`, `test/proxy_backup_acc4.json`
  - `sessions/proxies.txt`
  - `sessions/profiles/` (hồ sơ trình duyệt từng acc, chứa cookie đăng nhập — từ plan 1.3)
  - `C:\DoANNganh\heyday-tool-old-scripts.zip`
  - Mọi file trong `C:\DoANNganh\heyday-backups\`: các bản dump DB `*.sql` (có thông tin đăng nhập) và `acc12_proxy_old.json`
- Chỉ dừng tiến trình do chính bạn khởi động.
- **Báo trung thực**: `pending_approval` (chờ admin group duyệt) **không phải** đã share công khai; test lỗi thì nói lỗi.
- Bài viết cho người khác đọc thì mở đầu bằng dòng "Viết cho: …", đặt ngoài nội dung bài.

## 3. Tình trạng hiện tại
- **Thao tác Facebook thật tạm dừng từ 23/12.** Muốn làm lại thì hỏi mình trước, và lệnh nào đụng Facebook thì vẫn do mình tự chạy.
  - Lý do: 3 acc dùng proxy `59.153.x.x` bị mất phiên (#9 chết cookie, #4 bị đăng xuất, #2 dính checkpoint khi mở group).
  - **Đã chốt (23/12): bỏ hẳn proxy `59.153.x.x`.**
    - Acc #12 đã được chuyển sang proxy Webshare dự phòng (địa chỉ trong `test/proxies_ok.txt`, không ghi ở đây). Proxy này đã kiểm tra sống qua api.ipify.org. Bộ đăng nhập lấy từ `test/proxies_ok.txt`; bộ trong `sessions/proxies.txt` cho proxy này không dùng được.
    - Proxy cũ của #12 được lưu ở `C:\DoANNganh\heyday-backups\acc12_proxy_old.json`.
    - **Chưa kiểm tra #12 đăng nhập qua IP mới.** Mình sẽ tự chạy `python scripts/open_acc_browser.py --account-id 12` trước khi giao việc cho #12.
  - Acc #2 và #9 vẫn còn gắn `59.153.x.x` trong DB. Worker bỏ qua 2 acc này vì đang `checkpoint` / `paused`. Nếu dùng lại #9 thì phải đổi proxy trước. Không gắn `59.153.x.x` cho acc nào khác.
  - `accounts.proxy_url` lưu dạng JSON `{server, username, password}`. Khi che thông tin bí mật phải đọc JSON ra rồi che; dùng regex cho URL sẽ không che được.
- **Acc bị checkpoint thì bỏ luôn.** Không gỡ, không đề xuất gỡ, không hỏi mentor.
- **Acc:**
  - Dùng được 9 acc: #1, #3, #5, #6, #7, #8, #10, #12, #14.
  - Checkpoint: #2, #4, #11, #13.
  - Tạm dừng: #9 (cookie chết), #15 (chờ đổi tên).
- **Group:** 20 nhóm `active/joined`, 54 nhóm `candidate/not_joined`. Có bảng thành viên `AccountGroup` (acc × group).
- **`AUTO_COMMENT` đang tắt** (mục 1.3 trong danh sách kiểm tra). Comment worker chỉ chạy những comment đã có sẵn trong hàng đợi.
- **Dữ liệu thật đáng nhớ:**
  - Share #112 (bài #45) đang lưu **link group** chứ không phải link bài, nên chưa nhập được làm nguồn comment. Muốn sửa phải kiểm tra lại bằng Facebook (xem mục 6).
  - Token Page không đọc được comment do acc đăng. Bài #45 có 7 comment nhưng Graph chỉ trả về 5 comment của Page. Vì vậy cần mục G2/G3 (kiểm tra comment bằng một acc khác).

## 4. Đã làm xong (tóm tắt)
- **Luồng share:**
  - `app/scheduler/dispatcher.py` chọn group và acc. Dispatcher bỏ qua bài `source="group_post"`, và số group `candidate` mỗi bài bị giới hạn.
  - `app/workers/share_worker.py` join group rồi share. Lỗi mạng thì thử lại 1 lần, acc bị chặn thì chuyển sang `checkpoint`.
  - `app/workers/verify_worker.py` kiểm tra bài share.
- **Kiểm tra share** (`app/browser/fb_verify.py`):
  - `check_share_status` trả về `(verdict, note, post_url)`. Hàm này tìm bài của chính mình trên trang thành viên, rê chuột lên link thời gian để lấy link bài thật.
  - `record_verify` ghi `verified_at` và thay `share_url` bằng link bài.
- **Comment:**
  - `app/scheduler/comment_dispatcher.py`: 1 comment API cho bài Page, các comment còn lại do acc đăng.
  - `app/workers/comment_worker.py`; `app/strategies/{api_comment, browser_comment, comment_verify}.py`.
  - Comment job trong `app/scheduler/jobs.py` chạy 5 phút/lần, gồm 3 bước:
    1. `import_own_shares`: lấy các bài mình đã share thành công từ acc còn active, làm nguồn comment.
    2. `dispatch_new_comment_posts`: chỉ chạy khi `AUTO_COMMENT` bật.
    3. `finalize_comment_posts`.
- **Báo cáo CSV** share và comment theo ngày (giờ VN) trong `app/report.py` và tab Báo cáo. File CSV có BOM để Excel đọc đúng, và chống chèn công thức.
- **Dọn dẹp:**
  - Bỏ Redis/Telegram/`REPORT_HOUR` khỏi `config.py` và `docker-compose.yml`.
  - Chuyển các file backup `.sql` ra `C:\DoANNganh\heyday-backups\`.
- **Script hỗ trợ:**
  - `scripts/rename_accounts.py` (có `--uids`).
  - `scripts/open_acc_browser.py`: mở Chrome bằng cookie và proxy của acc, không tự bấm gì. Lỡ tắt Chrome bằng dấu X hoặc bấm Ctrl+C thì script báo gọn và không đổi trạng thái acc.
  - `scripts/verify_pending_shares.py`.
  - Nuôi acc (3.7) đã có code nhưng **tắt**: muốn thí điểm thì đặt trong `.env` `AUTO_WARMUP=true` và `AUTO_WARMUP_ACCOUNTS=12,15` (id acc), rồi theo dõi ≥ 7 ngày như mục "Nuôi acc" trong plan. Log mỗi phiên có dòng "nuôi acc: N trang [...]".
  - `scripts/check_accounts.py` (R9): bảng PASS/WARN/FAIL sức khoẻ từng acc (trạng thái, cookie, hồ sơ, thiết bị, proxy, múi giờ, **IP đã đổi** — 2.3, trùng IP). Chỉ đọc, không vào Facebook; mặc định gọi ipinfo.io qua proxy, `--offline` thì không gọi mạng, `--browser` đo thêm dấu vân tay trên trang giả. Chạy trước mỗi lần test thật.
- **Cảnh báo cùng proxy bị đổi IP (2.3):** `check_proxies.py --apply` ghi `proxy_ip_prev` / `proxy_ip_changed_at` / `proxy_ip_history` (tối đa 10 lần) vào `fingerprint_json`; dashboard (tab Cài đặt) lẫn `check_accounts.py` cảnh báo vàng trong 7 ngày. Đổi proxy có chủ đích (4.3) không tính là bị đổi IP. **Còn để làm (giao diện, plan 2.3/2.4):** ô "IP ra ngoài" trong bảng proxy chưa hiện nhãn `đổi IP` + IP cũ, và tab Cài đặt chưa có nút "Kiểm tra proxy" (vẫn phải chạy `scripts/check_proxies.py --apply`).
- **Test:** 679 pytest trong `tests/`, chạy trên DB dev bên trong transaction rồi huỷ hết, không để lại dữ liệu.

## 5. Chạy test
Cài đặt, chạy, cập nhật, sao lưu/khôi phục trên máy 24/7: xem **`docs/DEPLOY.md`** (D.3).
Kịch bản test thật với acc/proxy mới (1 acc → 10 acc, tiêu chí đạt, khi nào dừng): **`docs/TEST_PLAN.md`** (C.1; như `docs/plan.md`, chỉ giữ trên máy, không lên repo).
```
pytest                               # 679 test, khoảng 3–6 phút
pytest -m "not browser and not slow" # 632 test, khoảng 15–30 giây
# Trong Docker Linux (plan D.0; không gắn sessions/, test/):
docker compose -f docker-compose.yml -f docker-compose.test.yml --profile test build tests
docker compose -f docker-compose.yml -f docker-compose.test.yml --profile test run --rm tests
```
- Tắt `run_all` trước khi chạy test, vì một số test khoá bảng `accounts`/`groups` vài giây.
- Dữ liệu tạo trong fixture phải `db.commit()` vào savepoint. Nếu không, các lệnh `db.rollback()` trong code sẽ xoá mất dữ liệu đó.
- Trang Facebook giả dùng `page.route(...)`. Fixture `isolated_cookies` đổi `SESSIONS_DIR` và `SessionLocal` sang chỗ tạm.

## 6. Việc còn lại
**Kế hoạch chi tiết (từ 23/12): xem `docs/plan.md`.** Acc #6 đã bị checkpoint (23/12, proxy Webshare), còn 8 acc active: #1, #3, #5, #7, #8, #10, #12, #14. Tạm dừng thử Facebook thật cho tới khi xong A1–A3 và có acc/proxy mới.

**Mai**
- Đổi tên acc #15 (gợi ý "Nguyễn Thu Trang"). Phải sửa `test/new_names.csv` trước, sau đó **mình** tự chạy `rename_accounts.py --uids ...`.

**Mình tự làm**
- Xoá 4 dòng `REDIS_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `REPORT_HOUR` trong `.env.example` (và trong `.env` nếu muốn).

**Có Facebook thật (mình tự chạy, làm khi mình nói được làm lại)**
- Kiểm tra acc #12 còn đăng nhập được qua proxy mới: `python scripts/open_acc_browser.py --account-id 12`.
- Bài test nghiệm thu F3: 5 bài, 10 comment, ít nhất 8/10 comment tag đúng @Page.
- Thử thật kiểm tra comment bằng acc khác: `python scripts/verify_comments.py --post-id 45` (chỉ in), đúng thì thêm `--apply`.
- Kiểm tra lại share #112: `python scripts/verify_pending_shares.py --post-id 45 --status shared --apply`. Mình tự chạy lệnh này.
- 4.1 / 4.3: thử bộ lọc bài trong group, comment thật vào bài trong group.
- Bật `AUTO_COMMENT`, chạy 24/7 (Đợt 7).

**Không cần Facebook, chưa làm**
- Chuyển sang Alembic.
- Mã hoá mật khẩu dashboard (hiện `DASHBOARD_PASSWORD` lưu nguyên văn, chưa mã hoá).
- G2/G3: kiểm tra comment bằng acc khác (acc xem), chia 4 bước. **Bước 1 xong**: `app/browser/fb_comment_check.py` (`check_comments`), có test trên trang giả. **Bước 2 xong**: `app/strategies/comment_verify.py` (`pick_viewer`, `apply_viewer_result`, `verify_post_with_viewer`), trạng thái mới `not_visible` ("Người khác không thấy") trên dashboard + CSV. **Bước 3 xong**: yêu cầu `verify_cmt:<bài>` (`app/workers/verify_requests.py`), `verify_worker` xử lý, tab Bình luận có nút "🔎 Kiểm tra bằng acc khác" (yêu cầu treo quá 30 phút thì gửi lại được). **Bước 4 xong**: `scripts/verify_comments.py --post-id <bài> [--viewer-id N] [--show] [--apply]` (mặc định chỉ in, `--apply` mới ghi DB). Còn: mình tự chạy thử thật `python scripts/verify_comments.py --post-id 45` (comment #16 acc #10, #17 acc #4; acc xem tự chọn: #6), xem kết quả rồi mới `--apply`.
- 4.2: nới bộ lọc hoặc thêm nguồn bài. Đã làm một phần (thêm nguồn "bài mình đã share").
