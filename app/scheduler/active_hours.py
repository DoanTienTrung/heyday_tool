"""
Giờ hoạt động của acc (plan 3.3): ngoài ACTIVE_HOURS (giờ VN, mặc định 07:00-23:00) acc không share / comment / vào group.

Chặn cả 2 đầu:
  - Xếp lịch (dispatcher, mọi chỗ dời lịch trong worker): giờ rơi vào đêm -> dời sang đầu giờ hoạt động
    (+ ngẫu nhiên vài chục phút để không dồn đúng 07:00:00).
  - Worker: đêm thì không nhận việc của acc, và dời việc đến hạn trong đêm sang sáng.
Không áp cho comment do Page đăng qua API (không phải acc) và yêu cầu kiểm tra do người bấm trên giao diện.

ACTIVE_HOURS = "HH:MM-HH:MM"; khung qua nửa đêm (vd "22:00-06:00") cũng được; để trống = không giới hạn.
"""
import random
import re
from datetime import datetime, timedelta, timezone

from app.config import get_settings

VN_TZ = timezone(timedelta(hours=7))
MORNING_SPREAD_MINUTES = 30           # việc dời sang sáng rải ngẫu nhiên trong 30 phút đầu
# 1 việc (khởi động 15–45 giây của 3.6 + vào group + share + xác minh) mất vài phút: không BẮT ĐẦU việc mới
# trong JOB_MINUTES phút cuối trước giờ nghỉ, để việc không trôi sang đêm
JOB_MINUTES = 5
_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


def parse(value: str | None) -> tuple[int, int] | None:
    """'07:00-23:00' -> (420, 1380) phút trong ngày. Trống / 'off' -> None (không giới hạn). Sai dạng -> ValueError."""
    if value is None or value.strip().lower() in ("", "off", "none"):
        return None
    m = _RE.match(value)
    if not m:
        raise ValueError(f"ACTIVE_HOURS sai dạng: {value!r} (cần HH:MM-HH:MM, vd 07:00-23:00)")
    h1, m1, h2, m2 = map(int, m.groups())
    start, end = h1 * 60 + m1, h2 * 60 + m2
    if not (0 <= start < 1440 and 0 <= end <= 1440 and m1 < 60 and m2 < 60) or start == end:
        raise ValueError(f"ACTIVE_HOURS sai giờ: {value!r}")
    return start, end


def window() -> tuple[int, int] | None:
    return parse(get_settings().ACTIVE_HOURS)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _minute(dt: datetime) -> int:
    v = dt.astimezone(VN_TZ)
    return v.hour * 60 + v.minute


def is_active(dt: datetime | None = None) -> bool:
    w = window()
    if w is None:
        return True
    start, end = w
    m = _minute(dt or _now())
    return start <= m < end if start < end else (m >= start or m < end)


def can_start(dt: datetime | None = None) -> bool:
    """Bắt đầu 1 việc lúc dt được không: đang trong giờ và JOB_MINUTES phút sau vẫn trong giờ."""
    dt = dt or _now()
    return is_active(dt) and is_active(dt + timedelta(minutes=JOB_MINUTES))


def next_start(dt: datetime | None = None) -> datetime:
    """Đầu giờ hoạt động kế tiếp (tính từ dt). Chỉ có nghĩa khi dt đang ngoài giờ."""
    dt = dt or _now()
    w = window()
    if w is None:
        return dt
    v = dt.astimezone(VN_TZ)
    start = v.replace(hour=w[0] // 60, minute=w[0] % 60, second=0, microsecond=0)
    if start <= v:
        start += timedelta(days=1)
    return start.astimezone(timezone.utc)


def clamp(dt: datetime, spread_minutes: float = MORNING_SPREAD_MINUTES) -> datetime:
    """Bắt đầu được (can_start) -> giữ nguyên; rơi vào đêm hoặc sát giờ nghỉ -> đầu giờ hoạt động kế tiếp
    + ngẫu nhiên 0..spread phút."""
    if can_start(dt):
        return dt
    return next_start(dt) + timedelta(minutes=random.uniform(0, spread_minutes))


def push_to_morning(db, model, *conds, now: datetime | None = None) -> int:
    """Đêm: việc 'pending' của acc đến hạn trước giờ mở cửa -> dời sang sáng (rải ngẫu nhiên). Ban ngày: không làm gì."""
    now = now or _now()
    if is_active(now):
        return 0
    start = next_start(now)
    rows = (db.query(model).filter(model.status == "pending", model.scheduled_at < start, *conds)
            .with_for_update(skip_locked=True).all())
    for r in rows:
        r.scheduled_at = start + timedelta(minutes=random.uniform(0, MORNING_SPREAD_MINUTES))
    db.commit()
    return len(rows)


def describe() -> str:
    w = window()
    if w is None:
        return "không giới hạn"
    f = lambda x: f"{x // 60:02d}:{x % 60:02d}"   # noqa: E731
    return f"{f(w[0])}–{f(w[1])} giờ VN"
