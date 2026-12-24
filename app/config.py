from pydantic import field_validator
from pydantic_settings import BaseSettings
from functools import lru_cache

class Settings(BaseSettings):
    # DB
    DATABASE_URL: str

    # AI
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-flash-latest"      # gemini-1.5-flash đã bị ngừng
    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "openai/gpt-oss-120b"        # llama-3.1-70b-versatile đã bị ngừng

    # Facebook
    FB_PAGE_ID: str = ""
    FB_PAGE_ACCESS_TOKEN: str = ""

    # Proxy
    PROXY_LIST_FILE: str = "/app/sessions/proxies.txt"

    # Business
    N_ACCOUNTS_PER_POST: int = 5
    N_GROUPS_PER_POST: int = 5
    SHARE_DELAY_MINUTES: int = 5
    SHARE_JITTER_MINUTES: int = 3
    # Plan 3.2: 1 mốc nghỉ CHUNG cho mọi thao tác của acc (share, comment, bấm tham gia group) — accounts.last_action_at
    ACCOUNT_COOLDOWN_HOURS: int = 6
    GROUP_COOLDOWN_MINUTES: int = 45
    PAIR_COOLDOWN_DAYS: int = 30
    MAX_DAILY_SHARE_PER_ACC: int = 4
    MAX_DAILY_COMMENT_PER_ACC: int = 3
    MAX_ACTIONS_PER_ACC_DAY: int = 6         # trần TỔNG share + comment + bấm tham gia group / acc / ngày (00:00 giờ VN)
    # Plan T1 tăng dần theo tuổi acc (tính từ lúc nhập vào tool — accounts.created_at, ngày theo giờ VN):
    #   ngày 1..RAMP_READ_ONLY_DAYS: không share / comment / vào group; tới RAMP_FULL_AFTER_DAYS: trần "làm nhẹ" dưới đây;
    #   từ đó: trần đầy đủ ở trên. RAMP_UP=false = mọi acc dùng trần đầy đủ như trước.
    RAMP_UP: bool = True
    RAMP_READ_ONLY_DAYS: int = 5
    RAMP_FULL_AFTER_DAYS: int = 21
    RAMP_LIGHT_MAX_SHARE: int = 1
    RAMP_LIGHT_MAX_COMMENT: int = 1
    RAMP_LIGHT_MAX_JOIN: int = 1
    RAMP_LIGHT_MAX_ACTIONS: int = 2
    # Loại group khỏi pool share:
    GROUP_MAX_FAIL: int = 3                 # groups.fail_count >= ngưỡng (lỗi share + bị từ chối/gỡ)
    GROUP_REJECT_LOOKBACK_DAYS: int = 7     # cửa sổ xét lịch sử bị từ chối/gỡ
    GROUP_MAX_REJECTS: int = 1              # số lần bị từ chối/gỡ trong cửa sổ trên thì bỏ qua group
    # Chế độ tự động: mỗi bài lấy tối đa N group 'candidate' (acc chưa vào, worker tự xin vào trước khi share);
    # các suất còn lại là group 'active'. Không quá 1/2 số group của bài. 0 = chỉ dùng group active như trước.
    MAX_CANDIDATE_GROUPS_PER_POST: int = 2

    # Lấy bài mới từ Page
    CHECK_POST_INTERVAL_MINUTES: int = 30

    # Bài mới có tự động chia share không? False = chờ bấm nút "Share" trên giao diện
    AUTO_DISPATCH: bool = False
    # Khi tự động chia: chỉ chọn group có tên chứa 1 trong các từ khóa (cách nhau dấu phẩy). Để trống = mọi group
    AUTO_GROUP_KEYWORDS: str = ""
    # Mật khẩu vào giao diện (để trống = không cần mật khẩu)
    DASHBOARD_PASSWORD: str = ""

    # ===== Comment (Task 2) =====
    AUTO_COMMENT: bool = False               # bài mới có tự tạo comment không
    N_COMMENTS_PER_POST: int = 2
    # COMMENT_ACCOUNT_COOLDOWN_HOURS: bỏ từ plan 3.2 — comment dùng chung ACCOUNT_COOLDOWN_HOURS (.env cũ còn dòng này vẫn chạy)
    COMMENT_DELAY_MINUTES: int = 5           # khoảng cách giữa 2 comment
    COMMENT_JITTER_MINUTES: int = 3          # + ngẫu nhiên 0..N phút
    COMMENT_POST_MAX_AGE_HOURS: int = 24     # chỉ tự comment bài đăng trong N giờ gần đây (bật AUTO_COMMENT không quét bài cũ)
    # Bài trong group (F2): bài của thành viên khác chỉ 1 comment; chỉ lấy bài có chữ chứa 1 trong các từ khóa
    N_COMMENTS_PER_GROUP_POST: int = 1
    GROUP_POST_KEYWORDS: str = ("vé máy bay,máy bay,vé bay,săn vé,đặt vé,mua vé,giá vé,vé đi,chuyến bay,chặng bay,hãng bay,"
                                "sân bay,hành lý,bay đi,bay về,bay sang,bay từ,quá cảnh,transit,"
                                "vietnam airlines,vietjet,bamboo,qatar,emirates,eva air,cathay,korean air,singapore airlines")
    GROUP_POST_MIN_TEXT: int = 40            # bài ít chữ quá thì AI không viết được câu hợp ngữ cảnh
    GROUP_POST_AD_MIN_SIGNALS: int = 2       # coi là quảng cáo khi có >= N nhóm dấu hiệu (sđt, liên hệ, link, giá, nhận bán)
    GROUP_POST_MAX_PER_AUTHOR: int = 3       # 1 người đăng >= N bài trong 1 lượt đọc -> coi là đăng quảng cáo
    GROUP_POST_REQUIRE_QUESTION: bool = False  # True: chỉ chọn bài hỏi; False: bài hỏi ưu tiên trước, bài thường vẫn chọn
    GROUP_POSTS_PER_GROUP: int = 2           # mỗi lần quét 1 group lưu tối đa N bài
    MAX_DAILY_JOIN_PER_ACC: int = 2          # tìm bài / comment: mỗi acc bấm tham gia tối đa N group mới / ngày
    WARMUP: bool = True                      # mở phiên mới thì lướt bảng tin trước khi làm việc (plan 3.6)
    WARMUP_SECONDS_MIN: float = 15
    WARMUP_SECONDS_MAX: float = 45
    # Plan 3.7 nuôi acc: làm xong việc thì đọc thêm (bảng tin / group đã vào / thông báo) trong CÙNG phiên, chỉ đọc.
    # Mặc định tắt. AUTO_WARMUP_ACCOUNTS: id acc thí điểm, vd "12,15" ("*" = mọi acc; trống = không acc nào).
    AUTO_WARMUP: bool = False
    AUTO_WARMUP_ACCOUNTS: str = ""
    AUTO_WARMUP_SECONDS_MIN: float = 180
    AUTO_WARMUP_SECONDS_MAX: float = 360
    ACTIVE_HOURS: str = "07:00-23:00"        # giờ VN acc được share/comment/vào group (plan 3.3); trống = không giới hạn
    JOIN_TO_ACTION_HOURS: float = 12         # vào group xong chờ N giờ mới share / comment trong group đó (0 = không chờ)
    COMMENT_MIN_LEN: int = 30
    COMMENT_MAX_LEN: int = 250
    # Tag Page: API dùng TAG_PAGE_ID; browser gõ @ + tên rồi chọn gợi ý khớp TAG_PAGE_NAME;
    # kiểm tra tag: link trong comment trỏ tới TAG_PAGE_ID hoặc 1 trong TAG_PAGE_ALIASES là đúng.
    TAG_PAGE_ID: str = "109150128681056"
    TAG_PAGE_NAME: str = "Tổng Đại Lý Vé Máy Bay Heybay"
    TAG_PAGE_ALIASES: str = "1161934023411730,heybayfanpage"

    @property
    def tag_page_identifiers(self) -> list[str]:
        """Mọi mã nhận diện Page (ID Graph API, ID hồ sơ trên web, username) để kiểm tra tag."""
        ids = [self.TAG_PAGE_ID] + [x.strip() for x in self.TAG_PAGE_ALIASES.split(",")]
        return [x for x in dict.fromkeys(ids) if x]

    # Trình duyệt (plan 1.1): "auto" = Google Chrome nếu máy có, không có thì Chromium của Playwright;
    # hoặc ghi hẳn "chrome" / "chromium". Cả 2 kênh mới hết chữ HeadlessChrome trong brands/sec-ch-ua.
    BROWSER_CHANNEL: str = "auto"
    # Plan 1.3: mỗi acc 1 hồ sơ trình duyệt trên đĩa (sessions/profiles/<uid>); false = phiên tạm như trước
    BROWSER_PROFILES: bool = True
    # Plan R5: bộ nhớ đệm của 1 hồ sơ (HTTP, JS, đồ hoạ) vượt mức này thì dọn trước lần mở sau; 0 = không dọn.
    # Chỉ xoá bộ nhớ đệm — cookie, localStorage, lịch sử giữ nguyên (xem app/browser/profile_cache.py)
    PROFILE_CACHE_MAX_MB: int = 300
    # Plan 3.1: 2 lần mở trình duyệt của CÙNG 1 acc cách nhau >= GAP + ngẫu nhiên 0..JITTER giây (tính từ lúc đóng)
    FB_SESSION_GAP_SECONDS: int = 90
    FB_SESSION_GAP_JITTER_SECONDS: int = 60
    FB_SESSION_GATE_MAX_WAIT_SECONDS: int = 1500   # chờ quá lâu thì báo lỗi thay vì treo worker

    LOG_LEVEL: str = "INFO"
    # Plan R12: log ra file theo ngày (giờ VN): <LOG_DIR>/<YYYY-MM-DD>/<thành phần>-<tên máy>.log, giữ LOG_RETENTION_DAYS ngày
    LOG_TO_FILE: bool = True
    LOG_DIR: str = "logs"
    LOG_RETENTION_DAYS: int = 30

    @field_validator("ACTIVE_HOURS")
    @classmethod
    def _check_active_hours(cls, v: str) -> str:
        from app.scheduler.active_hours import parse   # import muộn: active_hours cần get_settings
        parse(v)                                       # sai dạng -> báo lỗi ngay lúc khởi động, không chờ tới lúc chạy
        return v

    class Config:
        env_file = ".env"
        case_sensitive = True
        extra = "ignore"

@lru_cache
def get_settings() -> Settings:
    return Settings()