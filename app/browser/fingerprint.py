"""
Cấu hình thiết bị riêng, cố định cho từng acc (plan 1.2) — lưu ở accounts.fingerprint_json.

Trước 1.2 cả 15 acc mở cùng 1 "máy": màn hình = cửa sổ = 1366×768, ngôn ngữ chỉ ['vi-VN'], tỉ lệ điểm ảnh 1.
Giờ mỗi acc có 1 bộ riêng:
  - màn hình + tỉ lệ điểm ảnh (device_scale_factor) lấy từ các cỡ màn hình phổ biến của hệ điều hành;
  - cửa sổ (viewport) = màn hình trừ thanh tác vụ và thanh tab/địa chỉ của Chrome (như cửa sổ phóng to);
  - danh sách ngôn ngữ (navigator.languages + header Accept-Language), múi giờ.

Sinh TẤT ĐỊNH từ fb_uid: cùng acc thì luôn ra cùng bộ, kể cả khi chưa kịp lưu DB. Lưu vào DB ở lần mở đầu tiên;
về sau luôn đọc bản đã lưu (đổi danh sách cỡ màn hình trong file này cũng không làm acc cũ "đổi máy").

KHÔNG lưu user agent: user agent luôn sinh từ phiên bản Chrome đang chạy (context.user_agent_for) — Chrome tự
cập nhật thì acc cũng "cập nhật Chrome" như máy thật, không lệch với brands.
Hệ điều hành luôn là hệ điều hành THẬT của máy đang chạy (navigator.platform, WebGL, font... không giả được);
cấu hình lưu ghi lại hệ điều hành lúc sinh — chạy trên máy khác hệ điều hành thì chỉ cảnh báo, không tự đổi.
"""
import hashlib
import json
import platform
import random
from datetime import datetime, timezone

from loguru import logger
from sqlalchemy import text

PROFILE_VERSION = 1
DEFAULT_TIMEZONE = "Asia/Ho_Chi_Minh"

# (rộng, cao, tỉ lệ điểm ảnh) — đơn vị CSS px như screen.width/height mà trang đọc được.
# Vd 1536×864 @1.25 = màn 1920×1080 đặt "125%" (mặc định của nhiều laptop Windows).
SCREENS = {
    "Windows": [(1920, 1080, 1), (1536, 864, 1.25), (1366, 768, 1), (1440, 900, 1),
                (1600, 900, 1), (1280, 720, 1.5), (1680, 1050, 1), (1280, 800, 1.5)],
    "Linux": [(1920, 1080, 1), (1366, 768, 1), (1600, 900, 1), (1440, 900, 1), (1280, 1024, 1)],
    "Darwin": [(1440, 900, 2), (1512, 982, 2), (1728, 1117, 2), (1280, 800, 2), (1470, 956, 2)],
}
TASKBAR_PX = {"Windows": 48, "Linux": 0, "Darwin": 25}     # px thật; đổi ra CSS px = chia tỉ lệ điểm ảnh
CHROME_UI_PX = (87, 115)                                    # thanh tab + địa chỉ; có thêm thanh dấu trang
LANGUAGES = (
    ["vi-VN", "vi", "en-US", "en"],
    ["vi-VN", "vi"],
    ["vi-VN", "vi", "en"],
)


def real_os() -> str:
    """Hệ điều hành của máy đang chạy: Windows | Linux | Darwin."""
    return platform.system() or "Windows"


def _rng(fb_uid: str) -> random.Random:
    seed = int(hashlib.sha256(f"heyday-fp:{fb_uid}".encode()).hexdigest()[:16], 16)
    return random.Random(seed)


def make_profile(fb_uid: str, os_name: str | None = None) -> dict:
    """Bộ cấu hình cho 1 acc — tất định theo (fb_uid, hệ điều hành)."""
    os_name = os_name or real_os()
    rnd = _rng(fb_uid)
    w, h, dpr = rnd.choice(SCREENS.get(os_name, SCREENS["Windows"]))
    ui = rnd.choice(CHROME_UI_PX)
    langs = list(rnd.choice(LANGUAGES))
    taskbar = round(TASKBAR_PX.get(os_name, 0) / dpr)
    return {
        "version": PROFILE_VERSION,
        "os": os_name,
        "screen": {"width": w, "height": h},
        "width": w,                          # cửa sổ (viewport) — giữ tên khoá cũ width/height
        "height": h - taskbar - ui,
        "device_scale_factor": dpr,
        "locale": langs[0],
        "languages": langs,
        "timezone": DEFAULT_TIMEZONE,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def is_profile(fp) -> bool:
    return isinstance(fp, dict) and bool(fp.get("version")) and isinstance(fp.get("screen"), dict)


def accept_language(langs: list[str]) -> str:
    """['vi-VN','vi','en'] -> 'vi-VN,vi;q=0.9,en;q=0.8' (đúng kiểu Chrome tự ghi)."""
    parts = []
    for i, lang in enumerate(langs):
        parts.append(lang if i == 0 else f"{lang};q={max(0.1, 1 - 0.1 * i):.1f}")
    return ",".join(parts)


def _is_orm(obj) -> bool:
    return hasattr(obj, "_sa_instance_state")


def save_profile_db(fb_uid: str, prof: dict) -> dict | None:
    """Ghi cấu hình vào DB nếu acc CHƯA có (2 tiến trình cùng sinh thì bản ghi trước thắng).
    Trả về bản đang nằm trong DB (của mình hoặc của tiến trình kia); lỗi / không có acc -> None."""
    from app.db.session import SessionLocal
    db = SessionLocal()
    try:
        db.execute(text("SET LOCAL lock_timeout = '3s'"))
        row = db.execute(text(
            "UPDATE accounts SET fingerprint_json = CAST(:fp AS json) "
            "WHERE fb_uid = :u AND NOT COALESCE(jsonb_exists(fingerprint_json::jsonb, 'screen'), false) "
            "RETURNING fingerprint_json"), {"fp": json.dumps(prof), "u": str(fb_uid)}).first()
        if row is None:
            row = db.execute(text("SELECT fingerprint_json FROM accounts WHERE fb_uid = :u"), {"u": str(fb_uid)}).first()
        db.commit()
        stored = row[0] if row else None
        return stored if is_profile(stored) else None
    except Exception as e:
        db.rollback()
        logger.warning(f"Lưu cấu hình thiết bị acc {fb_uid} lỗi: {type(e).__name__}: {str(e)[:120]} — dùng bản tạm")
        return None
    finally:
        db.close()


def save_channel_db(fb_uid: str, channel: str) -> str | None:
    """R3: ghi kênh vào fingerprint_json nếu acc CHƯA có (2 tiến trình cùng ghi thì bản trước thắng).
    Trả kênh đang nằm trong DB; lỗi / acc chưa có cấu hình trong DB -> None."""
    from app.db.session import SessionLocal
    db = SessionLocal()
    try:
        db.execute(text("SET LOCAL lock_timeout = '3s'"))
        row = db.execute(text(
            "UPDATE accounts SET fingerprint_json = (fingerprint_json::jsonb || jsonb_build_object('channel', "
            "CAST(:ch AS text)))::json WHERE fb_uid = :u AND fingerprint_json IS NOT NULL "
            "AND jsonb_typeof(fingerprint_json::jsonb) = 'object' "
            "AND NOT jsonb_exists(fingerprint_json::jsonb, 'channel') RETURNING fingerprint_json->>'channel'"),
            {"ch": channel, "u": str(fb_uid)}).first()
        if row is None:
            row = db.execute(text("SELECT fingerprint_json->>'channel' FROM accounts WHERE fb_uid = :u"),
                             {"u": str(fb_uid)}).first()
        db.commit()
        return row[0] if row else None
    except Exception as e:
        db.rollback()
        logger.warning(f"Lưu kênh trình duyệt acc {fb_uid} lỗi: {type(e).__name__}: {str(e)[:120]}")
        return None
    finally:
        db.close()


def remember_channel(account, fp: dict, channel: str | None) -> dict:
    """R3: kênh trình duyệt (chrome/chromium) là 1 phần của 'thiết bị' — Chrome và Chromium khác brands, Facebook
    thấy. Lần mở đầu: gắn kênh vào fingerprint_json (chỉ acc thật trong DB). Đã gắn mà lần này phải mở kênh khác
    (máy không có kênh đó / BROWSER_CHANNEL ép): giữ kênh cũ trong cấu hình, cảnh báo. Trả cấu hình đang dùng."""
    had = (fp or {}).get("channel")
    if not channel or had == channel:
        return fp
    if had:
        logger.warning(f"Acc {account.fb_uid}: cấu hình thiết bị gắn kênh '{had}', lần này mở bằng '{channel}' "
                       f"(máy không có '{had}' hoặc BROWSER_CHANNEL ép) — Facebook có thể coi là máy mới")
        return fp
    if not _is_orm(account):
        return fp                                   # acc giả (vd check_fingerprint): không ghi gì
    stored = save_channel_db(account.fb_uid, channel) or channel
    new = {**fp, "channel": stored}
    if stored != channel:                           # tiến trình khác vừa gắn kênh khác trước
        logger.warning(f"Acc {account.fb_uid}: kênh đã gắn '{stored}', lần này mở bằng '{channel}'")
    try:
        from sqlalchemy.orm.attributes import set_committed_value
        set_committed_value(account, "fingerprint_json", new)
    except Exception:
        pass
    return new


def ensure_profile(account) -> dict:
    """Cấu hình thiết bị của acc: bản đã lưu; chưa có thì sinh rồi lưu (chỉ với acc thật trong DB)."""
    fp = getattr(account, "fingerprint_json", None) or {}
    if is_profile(fp):
        if fp.get("os") != real_os():
            logger.warning(f"Acc {account.fb_uid}: cấu hình thiết bị sinh trên {fp.get('os')}, máy này là "
                           f"{real_os()} — vẫn dùng cấu hình cũ, user agent theo máy thật (Facebook có thể coi là máy mới)")
        return fp
    prof = make_profile(account.fb_uid)
    if _is_orm(account):
        stored = save_profile_db(account.fb_uid, prof)
        prof = stored or prof
        try:
            from sqlalchemy.orm.attributes import set_committed_value
            set_committed_value(account, "fingerprint_json", prof)
        except Exception:
            pass
    return prof
