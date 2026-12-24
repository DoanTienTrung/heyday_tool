# Triển khai heyday-tool (cập nhật 24/12/2026)

Tài liệu này hướng dẫn cài tool lên máy chạy 24/7, chạy, cập nhật code, sao lưu/khôi phục và xử lý sự cố thường gặp.
Lệnh Windows viết cho **PowerShell**, đứng ở thư mục gốc của repo (thư mục có `run.bat`).

---

## 0. Đọc trước: chốt máy chạy trước lần chạy thật đầu tiên (plan D.1)

Facebook nhận diện "máy" qua trình duyệt. Tool có 2 cách chạy, và **khó chuyển qua lại sau khi đã chạy thật**:

| | Cách A — Windows (`run.bat`) | Cách B — Docker (`docker compose`) |
|---|---|---|
| Trình duyệt | Google Chrome nếu máy có, không thì Chromium | Chromium trên Linux |
| Facebook thấy | máy Windows | máy Linux |
| Mở tay 1 acc có giao diện (`open_acc_browser.py`, để giải checkpoint, mở thử acc mới) | được | **không** (container không có màn hình) |

Lý do phải chốt sớm:
- Lần đầu mở trình duyệt cho 1 acc, tool ghi lại **kênh trình duyệt** (`chrome`/`chromium`) vào cấu hình thiết bị của acc (plan R3). Đổi kênh sau đó thì tool vẫn chạy, nhưng ghi cảnh báo "Facebook có thể coi là máy mới".
- Hồ sơ trình duyệt (`sessions/profiles/<uid>`) tạo trên Windows rồi mang sang Docker Linux cũng là "máy mới" (plan R4).
- Với cách B, muốn mở tay 1 acc thì phải mở trên một máy có giao diện, mà như vậy là đổi máy. Cần tính trước acc mới sẽ được mở thử ở đâu.

→ Chọn 1 cách, dùng nó **từ lần nhập acc đầu tiên**, không đổi nữa.

---

## 1. Những thứ được gửi riêng (không có trong git)

Repo git **không** chứa và **không bao giờ** được chứa các thứ sau. Chúng được gửi riêng qua kênh an toàn:

| Thứ | Là gì | Ghi chú |
|---|---|---|
| `.env` | cấu hình + mật khẩu DB, token Page, khoá AI | mẫu tên biến ở mục 2 |
| File acc (`uid\|cookie\|proxy`…) | dữ liệu để nhập acc (mục 6) | xoá khỏi máy sau khi nhập xong |
| Bộ sao lưu (mục 8) | dump DB + nén `sessions/` | chỉ cần khi chuyển máy hoặc khôi phục |

`.gitignore` đã chặn `.env*`, `sessions/`, file acc/proxy trong `test/`, `backup_*.sql`, `*.sql.gz`, ảnh debug.
Đừng `git add -f` các file này.

---

## 2. File `.env`

Đặt ở thư mục gốc repo. Tên biến khớp `app/config.py`; biến nào không ghi thì dùng mặc định trong file đó.

**Bắt buộc**

| Biến | Ý nghĩa |
|---|---|
| `DB_USER`, `DB_PASSWORD`, `DB_NAME` | tài khoản Postgres. Container `postgres` dùng 3 biến này để **tạo DB lần đầu** |
| `DATABASE_URL` | dạng `postgresql+psycopg2://<DB_USER>:<DB_PASSWORD>@localhost:5433/<DB_NAME>`. Cách B tự ghi đè thành `@postgres:5432` (xem `docker-compose.yml`), không cần sửa |
| `FB_PAGE_ID`, `FB_PAGE_ACCESS_TOKEN` | Page HeyDay: lấy bài mới + comment bằng API |
| `GEMINI_API_KEY` và/hoặc `GROQ_API_KEY` | AI viết comment |
| `DASHBOARD_PASSWORD` | mật khẩu vào giao diện. **Nên đặt**, nhất là khi cổng 8501 mở ra ngoài |

**Hay chỉnh** (mặc định đang là giá trị đã thống nhất trong plan)

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `AUTO_DISPATCH` | `false` | bài mới tự chia share. `false` = bấm nút "Share" trên giao diện |
| `AUTO_COMMENT` | `false` | bài mới tự xếp comment |
| `ACTIVE_HOURS` | `07:00-23:00` | giờ VN acc được làm việc |
| `MAX_DAILY_SHARE_PER_ACC` / `MAX_DAILY_COMMENT_PER_ACC` / `MAX_ACTIONS_PER_ACC_DAY` | 4 / 3 / 6 | trần mỗi acc mỗi ngày |
| `ACCOUNT_COOLDOWN_HOURS` | 6 | nghỉ giữa 2 thao tác của 1 acc |
| `RAMP_UP` | `true` | acc mới tăng dần (plan T1), tính từ ngày nhập acc: ngày 1–`RAMP_READ_ONLY_DAYS` (5) không share/comment/vào group; tới ngày `RAMP_FULL_AFTER_DAYS` (21) tối đa `RAMP_LIGHT_MAX_SHARE`/`_COMMENT`/`_JOIN`/`_ACTIONS` = 1/1/1/2 mỗi ngày; sau đó trần đầy đủ. `false` = mọi acc dùng trần đầy đủ |
| `BROWSER_CHANNEL` | `auto` | `auto` / `chrome` / `chromium` — xem mục 0 |
| `PROFILE_CACHE_MAX_MB` | 300 | bộ nhớ đệm 1 hồ sơ vượt mức này thì dọn trước lần mở sau (không xoá cookie/lịch sử). `0` = không dọn |
| `AUTO_WARMUP`, `AUTO_WARMUP_ACCOUNTS` | `false`, trống | "nuôi acc" (plan 3.7): làm xong việc thì đọc thêm vài phút. Bật thử: `AUTO_WARMUP=true`, `AUTO_WARMUP_ACCOUNTS=12,15` (id acc; `*` = mọi acc) |
| `LOG_LEVEL` | `INFO` | |
| `LOG_TO_FILE`, `LOG_DIR`, `LOG_RETENTION_DAYS` | `true`, `logs`, 30 | ghi log ra file theo ngày (mục 9). `LOG_RETENTION_DAYS=0` = không tự xoá |

Dòng `COMMENT_ACCOUNT_COOLDOWN_HOURS` trong `.env` cũ không còn dùng (đã gộp vào `ACCOUNT_COOLDOWN_HOURS`); để lại cũng không sao.
`PROXY_LIST_FILE` hiện code chưa đọc, không cần đặt.

---

## 3. Cách A — chạy trên Windows

### 3.1 Cài lần đầu
1. Cài **Python 3.13**, **Git**, **Docker Desktop** (chỉ để chạy Postgres). Cài thêm **Google Chrome** nếu muốn dùng kênh `chrome`.
2. Lấy code và tạo môi trường:
   ```powershell
   git clone <repo> heyday-tool
   cd heyday-tool
   py -3.13 -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   .venv\Scripts\python.exe -m playwright install chromium
   ```
3. Đặt `.env` vào thư mục gốc (mục 2).
4. Cho console in được tiếng Việt (đặt 1 lần, mở PowerShell mới sau lệnh này):
   ```powershell
   setx PYTHONIOENCODING utf-8
   ```
   `run.bat`, `cleanup_state.py` và `check_accounts.py` đã tự xử lý. Các script khác thiếu biến này có thể lỗi `UnicodeEncodeError` khi in emoji.
5. Bật Postgres và tạo bảng:
   ```powershell
   docker compose up -d postgres
   .venv\Scripts\python.exe scripts\init_db.py
   ```
   Nếu khôi phục từ bộ sao lưu thì làm mục 8.3 **thay cho** `init_db.py` ở bước này.

### 3.2 Chạy
```powershell
.\run.bat --scheduler
```
- Mở giao diện, share worker, comment worker, verify worker và scheduler (tự kéo bài Page mỗi 30 phút) trong 1 cửa sổ. Giao diện ở http://localhost:8501.
- Không có `--scheduler` thì không tự kéo bài mới.
- Tuỳ chọn khác: `--port 8600`, `--no-comment`, `--no-verify`.
- Phần nào chết thì tự khởi động lại sau 5 giây. **Ctrl+C** để dừng tất cả.

---

## 4. Cách B — chạy bằng Docker

### 4.1 Cài lần đầu
1. Cài **Docker** (Windows/Mac: Docker Desktop; Linux: Docker Engine + plugin compose) và **Git**.
2. `git clone <repo> heyday-tool`, `cd heyday-tool`, đặt `.env` (mục 2). Tạo thư mục rỗng `sessions` và `test` nếu chưa có.
3. Nếu khôi phục từ bộ sao lưu: làm mục 8.3 **trước** bước 4.
4. Build và chạy:
   ```bash
   docker compose up -d --build
   docker compose ps
   ```

### 4.2 Các service
| Service | Làm gì |
|---|---|
| `postgres` | DB. Dữ liệu ở volume `pg_data` (xoá volume = mất DB). Mở cổng 5433 trên máy |
| `app` | chạy `init_db.py` rồi mở giao diện ở cổng 8501 |
| `scheduler` | kéo bài Page, chia việc |
| `worker-share` | 2 bản (`replicas: 2`) |
| `worker-comment`, `worker-verify` | |

- Mọi service có `restart: always`, nên Docker tự bật lại khi service chết hoặc máy khởi động lại.
- `sessions/` (cookie, hồ sơ trình duyệt) và `test/` (ảnh debug) gắn từ thư mục repo trên máy vào container.
- Image đã có sẵn Chromium; `.dockerignore` không cho `.env`, `sessions/`, `test/` vào image.

### 4.3 Chạy 1 script trong Docker
```bash
docker compose run --rm app python scripts/check_accounts.py --offline
```

**Bảo mật:** compose mở cổng 8501 và 5433 trên mọi địa chỉ của máy. Máy có IP công khai thì chặn 2 cổng này bằng tường lửa, hoặc chỉ cho IP nội bộ. Luôn đặt `DASHBOARD_PASSWORD`.

---

## 5. Kiểm tra trước lần chạy thật đầu tiên

Lệnh dưới viết cho cách A. Với cách B, thay `.venv\Scripts\python.exe` bằng `docker compose run --rm app python`.

1. Tắt worker. Rồi dọn trạng thái cũ (lần đầu chỉ xem, không sửa):
   ```powershell
   .venv\Scripts\python.exe scripts\cleanup_state.py
   .venv\Scripts\python.exe scripts\cleanup_state.py --apply
   ```
2. Kiểm tra acc (bảng PASS/WARN/FAIL: cookie, hồ sơ, thiết bị, proxy, múi giờ, trùng IP):
   ```powershell
   .venv\Scripts\python.exe scripts\check_accounts.py --offline        # không ra mạng
   .venv\Scripts\python.exe scripts\check_accounts.py --status active  # gọi ipinfo.io qua proxy từng acc
   ```
   Mã thoát: 0 = không acc nào FAIL (có thể có WARN), 1 = có acc FAIL, 2 = không có acc nào khớp điều kiện lọc. Acc FAIL thì tạm dừng (`paused`) trên giao diện trước khi chạy.
3. Kiểm tra trình duyệt (không vào Facebook):
   ```powershell
   .venv\Scripts\python.exe scripts\check_fingerprint.py
   ```

---

## 6. Thêm acc mới

1. Nhập từ file. Lệnh không có `--apply` chỉ in bản xem trước; acc mới vào ở trạng thái `paused`.
   ```powershell
   .venv\Scripts\python.exe scripts\import_accounts.py --file acc_moi.txt --check-proxy
   .venv\Scripts\python.exe scripts\import_accounts.py --file acc_moi.txt --check-proxy --apply
   ```
2. Mở thử từng acc **có giao diện** (chỉ làm được ở máy có màn hình, xem mục 0):
   ```powershell
   .venv\Scripts\python.exe scripts\open_acc_browser.py --account-id <id>
   ```
   Vào được bảng tin thì tool ghi mốc "mở thử đạt"; chỉ acc có mốc này mới bật `active` được trên giao diện.
3. Xoá file acc khỏi máy.

**Đổi proxy nhiều acc một lúc** (cùng quy tắc với nút 🔁 Đổi proxy trên giao diện):
1. Điền `test/proxy_moi.txt`, mỗi dòng `id acc|host:port:user:pass`. Mật khẩu có dấu `:` thì dùng dạng `http://user:pass@host:port`. File này không lên git.
2. Xem trước rồi lưu:
   ```powershell
   .venv\Scripts\python.exe scripts\change_proxies.py           # kiểm tra qua ipinfo.io, không lưu
   .venv\Scripts\python.exe scripts\change_proxies.py --apply   # lưu các dòng đạt
   ```
3. Acc đổi proxy chuyển `paused`, phải mở thử lại (bước 2 ở trên) ở máy chạy thật. Xong thì xoá file proxy.

---

## 7. Cập nhật code

Trước khi cập nhật, sao lưu (mục 8.1).

**Cách A**
```powershell
# Ctrl+C cửa sổ run.bat
git pull
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m playwright install chromium   # cần khi bản playwright trong requirements.txt đổi
.venv\Scripts\python.exe scripts\init_db.py               # tạo bảng mới, nếu có
# chạy các script migrate (xem dưới)
.\run.bat --scheduler
```

**Cách B**
```bash
git pull
docker compose build
docker compose stop scheduler worker-share worker-comment worker-verify
docker compose run --rm app python scripts/init_db.py
# chạy các script migrate (xem dưới), mỗi lệnh dạng: docker compose run --rm app python scripts/<tên>.py
docker compose up -d
```

**Script migrate.** Repo chưa dùng Alembic. Lệnh `init_db.py` chỉ tạo bảng còn thiếu, không thêm cột vào bảng đã có. Cột mới được thêm bằng `scripts/migrate_*.py`. Mọi script migrate chạy lại nhiều lần vẫn an toàn. Chạy theo đúng thứ tự:
```
migrate_share_cols.py
migrate_comment_cols.py
migrate_account_groups.py
migrate_browser_gate.py
migrate_cookie_ts.py
migrate_last_action.py
migrate_trial_ok.py
migrate_proxy_prev.py
migrate_status_changed.py
migrate_admin_actions.py
```
- Với DB mới tạo bằng `init_db.py` thì các script này không làm gì.
- `migrate_admin_actions.py` chỉ tạo bảng mới (nhật ký thao tác, mục 9.3), nên `init_db.py` ở bước trên đã tạo rồi; chạy thêm cũng không sao.
- Bản cập nhật sau có thêm `migrate_*.py` mới thì thêm vào cuối danh sách. Ghi chú commit sẽ nói rõ.

---

## 8. Sao lưu và khôi phục (plan R8)

**DB và `sessions/` là MỘT BỘ.** Cookie mới được ghi vào cả DB lẫn file trong `sessions/`. Còn hồ sơ trình duyệt (localStorage, lịch sử) thì chỉ có trong `sessions/profiles/`.
- Mất `sessions/` thì acc mở lại như máy mới.
- Ghép DB của ngày này với `sessions/` của ngày khác thì cookie lệch nhau.

Vì vậy luôn sao lưu cả hai **cùng lúc, khi worker đã tắt**.

Bộ sao lưu chứa cookie, mật khẩu acc, token. Hãy lưu **ngoài thư mục repo**, ví dụ `D:\heyday-backups\`. Không gửi qua git, chat công khai hay email không mã hoá.

### 8.1 Sao lưu (PowerShell)

Các lệnh dưới đã chạy thử 24/12 trên DB dev: dump rồi khôi phục vào DB tạm thì số dòng của mọi bảng khớp.

```powershell
$d = Get-Date -Format yyyyMMdd_HHmm
$out = "D:\heyday-backups\$d"
mkdir $out

# 1) Tắt worker (cách A: Ctrl+C run.bat; cách B:)
docker compose stop scheduler worker-share worker-comment worker-verify

# 2) Dump DB: ghi trong container rồi chép ra (không dùng dấu > của PowerShell vì nó đổi mã hoá, làm hỏng file)
docker compose exec -T postgres sh -c 'pg_dump -U $POSTGRES_USER -d $POSTGRES_DB -Fc -f /tmp/heyday.dump'
docker compose cp postgres:/tmp/heyday.dump "$out\heyday.dump"
docker compose exec -T postgres rm /tmp/heyday.dump

# 3) Nén sessions/ (tar có sẵn trên Windows 10/11)
tar -czf "$out\sessions.tgz" sessions

# 4) Bật lại (cách B:)
docker compose start scheduler worker-share worker-comment worker-verify
```
- Nên sao lưu mỗi ngày.
- Giữ ít nhất vài bộ gần nhất, và 1 bản ở máy hoặc ổ khác.

### 8.2 Kiểm tra bản sao lưu
- `heyday.dump` lớn hơn 0 byte.
- `tar -tzf "$out\sessions.tgz" | Select-Object -First 5` liệt kê được file.

### 8.3 Khôi phục (máy mới hoặc sau sự cố)
1. Cài như mục 3.1 (cách A) hoặc 4.1 (cách B), đặt `.env` cũ. **Chưa** chạy `init_db.py`, chưa `run.bat`, chưa `docker compose up -d`.
2. Bật **chỉ** Postgres. DB rỗng sẽ được tạo từ `DB_NAME`:
   ```powershell
   docker compose up -d postgres
   ```
3. Nạp dump:
   ```powershell
   docker compose cp "D:\heyday-backups\<bộ>\heyday.dump" postgres:/tmp/heyday.dump
   docker compose exec -T postgres sh -c 'pg_restore -U $POSTGRES_USER -d $POSTGRES_DB --no-owner /tmp/heyday.dump'
   docker compose exec -T postgres rm /tmp/heyday.dump
   ```
   Nếu DB đã có bảng (lỡ chạy `init_db` trước) thì `pg_restore` báo lỗi trùng.
   - Máy mới: xoá volume rồi làm lại từ bước 2: `docker compose down -v` (**xoá hết DB trong volume**).
   - Máy đang có dữ liệu: dừng lại, hỏi trước khi xoá gì.
4. Giải nén `sessions/` vào thư mục gốc repo:
   ```powershell
   tar -xzf "D:\heyday-backups\<bộ>\sessions.tgz"
   ```
5. Xoá khoá hồ sơ còn sót (mục 11), chạy `init_db.py` + các script migrate (mục 7), rồi làm mục 5 trước khi chạy.

**Đổi máy:**
- Máy mới nên cùng cách chạy với máy cũ (Windows → Windows, Docker → Docker). Nếu không, mọi acc thành "máy mới" (mục 0).
- Nếu IP ra ngoài của proxy vẫn như cũ thì không cần đổi gì khác.

---

## 9. Xem log

### 9.1 File log theo ngày (plan R12)
Mỗi tiến trình tự ghi log ra file, chia theo ngày giờ Việt Nam:
```
logs/
  2026-12-24/
    share-<tên máy>.log
    comment-<tên máy>.log
    verify-<tên máy>.log
    scheduler-<tên máy>.log
    dashboard-<tên máy>.log
  2026-12-25/
    ...
```
- Mỗi dòng: `2026-12-24 21:05:13 | WARNING | app.scheduler.dispatcher:88 | nội dung`. Giờ là giờ VN. Dòng do chính file được chạy (`python -m ...`) ghi ra sẽ hiện `__main__` thay cho tên module.
- Qua 0 giờ thì tự sang thư mục ngày mới. Chạy lại tiến trình thì ghi nối tiếp, không xoá log cũ trong ngày.
- Thư mục ngày cũ hơn `LOG_RETENTION_DAYS` (30) ngày bị tự xoá khi tiến trình bật lên hoặc sang ngày mới. Chỉ xoá thư mục có tên dạng `YYYY-MM-DD`; file khác bạn để trong `logs/` không bị đụng.
- Mật khẩu, cookie, token được che giống log trên màn hình.
- Cách A: thư mục `logs/` nằm trong thư mục gốc repo, `<tên máy>` là tên máy Windows.
- Cách B: các service gắn `./logs` nên file cũng nằm ở `logs/` trên máy chủ, tạo lại container không mất. Ở đây `<tên máy>` là mã container (12 ký tự), nên tạo lại container thì sang file mới, và 2 bản `worker-share` ghi 2 file riêng, không chen dòng vào nhau. Xem tất cả: `logs\2026-12-24\share-*.log`.
- `logs/` đã nằm trong `.gitignore` và `.dockerignore`.

Tìm lỗi nhanh trong 1 ngày (PowerShell):
```powershell
Select-String -Path logs\2026-12-24\*.log -Pattern "ERROR|WARNING"
```

Log có thể chứa tên acc, tên group, link bài. Muốn gửi ai xem thì gửi riêng, không đăng công khai.

### 9.2 Xem log đang chạy
**Cách A:** log vẫn hiện trong cửa sổ `run.bat`. Mỗi dòng có tiền tố `[ui] [share] [comment] [verify] [sched]`.

**Cách B:**
```bash
docker compose logs -f --tail 200 worker-share
docker compose logs --since 2h scheduler
```
Docker giữ log màn hình không giới hạn dung lượng. Chạy lâu ngày thì nên đặt giới hạn trong Docker Desktop/daemon, hoặc thêm `logging: {options: {max-size: "20m", max-file: "5"}}` cho từng service. File ở mục 9.1 không bị ảnh hưởng.

### 9.3 Nhật ký thao tác quản trị (plan R13)
Mỗi thao tác của người quản trị có ghi DB thì được lưu 1 dòng vào bảng `admin_actions` (lúc nào, ở đâu, thao tác gì, lên đối tượng nào, chi tiết, tên máy). Dòng này cũng được ghi vào log ngày (mục 9.1), bắt đầu bằng `[thao tác]`.
- **Trên dashboard:** đăng nhập đúng / sai mật khẩu, kéo bài, thêm bài bằng link, share tự động / tự chọn, thêm group, 3 nút kiểm tra (bài chờ duyệt, comment qua Graph API, comment bằng acc khác), lưu acc, nhập acc, đổi proxy, lưu group.
- **Script:** `import_accounts.py --apply`, `change_proxies.py --apply`, `cleanup_state.py --apply`, `check_proxies.py --apply`, `open_acc_browser.py` (mở thử đạt, bật active), `rename_accounts.py` (đổi tên thành công).
- **Xem:** dashboard → tab **📥 Báo cáo** → mục **Nhật ký thao tác quản trị**. Chọn ngày (giờ VN), xem bảng, tải CSV.
- **Giới hạn:** dashboard dùng chung 1 mật khẩu nên chỉ biết *làm gì, lúc nào, ở máy nào*, **không biết người nào** bấm.
- Không lưu mật khẩu đã gõ, cookie, token, user/mật khẩu proxy (proxy chỉ ghi `host:port`).
- Nhật ký nằm trong DB nên được sao lưu cùng DB (mục 8) và không tự xoá.

**Nơi khác:**
- Ảnh chụp màn hình khi thao tác Facebook lỗi nằm ở `test/debug/`. Có thể chứa tên/ảnh acc, đừng gửi ra ngoài.
- Log không in mật khẩu, cookie, token. Nếu thấy in ra thì báo để sửa.

---

## 10. Máy chạy liên tục

Các mục dưới **chưa thử trên máy 24/7 thật**. Làm xong thì khởi động lại máy 1 lần để kiểm tra tool tự lên.

**Chung**
- Tắt ngủ/ngủ đông khi cắm điện (PowerShell quyền admin):
  ```powershell
  powercfg /change standby-timeout-ac 0
  powercfg /change hibernate-timeout-ac 0
  ```
- BIOS: bật "Restore on AC power loss" (hoặc tương tự) để có điện lại thì máy tự bật.
- Windows Update: đặt "Active hours" trùng giờ chạy, hoặc tạm dừng cập nhật. Cập nhật xong tự khởi động lại thì tool phải tự lên lại (xem dưới).
- Mạng ổn định. Proxy là của từng acc; đường mạng của máy chỉ cần ra được Internet.

**Cách A — tự chạy `run.bat` khi máy lên**
- Task Scheduler → Create Task:
  - Trigger: "At log on" của tài khoản Windows dùng để chạy.
  - Action: Program `cmd.exe`, Arguments `/c run.bat --scheduler >> heyday.log 2>&1`, "Start in" = thư mục repo.
  - Settings: bỏ "Stop the task if it runs longer than…".
- Bật tự đăng nhập Windows cho tài khoản này để sau khi mất điện tool tự lên mà không cần ai gõ mật khẩu.
- Docker Desktop: bật "Start Docker Desktop when you sign in" (Postgres chạy trong đó).

**Cách B**
- Windows/Mac: Docker Desktop bật "Start when you sign in".
- Linux: `sudo systemctl enable docker`.
- `restart: always` lo phần còn lại.

---

## 11. Sự cố thường gặp

| Hiện tượng | Nguyên nhân | Cách xử lý |
|---|---|---|
| Việc của 1 acc bị dời mãi. Ghi chú: "acc đang được mở ở chỗ khác … (hồ sơ đang bị khoá bởi máy khác (<tên máy>))" | Cách B: container bị tạo lại (đổi hostname) khi Chromium chưa đóng gọn → file khoá `SingletonLock` cũ còn trong `sessions/profiles/<uid>/` | Tắt **hết** worker, rồi:<br>`docker compose run --rm --no-deps app sh -c "rm -f /app/sessions/profiles/*/Singleton*"`<br>rồi bật lại |
| Ghi chú: "… (trình duyệt khác trên máy này đang mở hồ sơ)" (cách A) | Chrome của acc đó còn mở: `open_acc_browser.py` đang chạy, hoặc Chrome bị treo | Đóng script đó. Nếu không có gì đang mở: tắt `run.bat`, mở Task Manager, kết thúc các tiến trình `chrome.exe` còn sót |
| Ghi chú: "acc đang được mở ở chỗ khác (worker khác hoặc mở tay) — làm lại lúc …" (không có lý do trong ngoặc) | 1 acc chỉ mở 1 phiên một lúc; chờ lượt quá lâu thì việc được dời | Bình thường, tự làm lại vào giờ ghi trong ghi chú |
| Cảnh báo "Facebook có thể coi là máy mới" | kênh trình duyệt khác lần đầu (mục 0) | Đặt `BROWSER_CHANNEL` đúng kênh cũ, hoặc chấp nhận |
| `UnicodeEncodeError` khi chạy script | console Windows không phải UTF-8 | `setx PYTHONIOENCODING utf-8` (mục 3.1) |
| Ổ đĩa đầy dần | hồ sơ trình duyệt, log Docker | `PROFILE_CACHE_MAX_MB` (mặc định 300 MB/acc); giới hạn log (mục 9); xoá bớt `test/debug/` |
| `pip install -r requirements.txt` lỗi mã hoá | file có dấu tiếng Việt | file hiện chỉ dùng ký tự ASCII. Ai sửa file thì giữ ghi chú không dấu |
| Acc chuyển `checkpoint` | Facebook bắt xác minh | tool tự dừng dùng acc đó. Không tự động giải |

---

## 12. Tóm tắt bảo mật
- `.env`, file acc, `sessions/`, bộ sao lưu: chỉ ở máy chạy và nơi sao lưu riêng. Không qua git.
- Đặt `DASHBOARD_PASSWORD`. Chặn cổng 8501/5433 nếu máy có IP công khai.
- Đổi `DB_PASSWORD` chỉ có tác dụng khi tạo DB lần đầu. Đổi sau đó thì phải đổi cả trong Postgres (`ALTER USER`).
- Ai rời dự án: đổi token Page, khoá AI, mật khẩu DB và mật khẩu giao diện.
