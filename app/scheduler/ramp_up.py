"""
Tăng dần theo tuổi acc (plan T1): acc mới nhập không làm ngay với trần đầy đủ.

Tuổi tính từ lúc acc được nhập vào tool (accounts.created_at), theo NGÀY giờ VN; ngày nhập = ngày 1.
  - "chỉ đọc"  ngày 1 .. RAMP_READ_ONLY_DAYS                 : 0 share, 0 comment, 0 lần bấm tham gia group
  - "làm nhẹ"  tới hết ngày RAMP_FULL_AFTER_DAYS             : trần RAMP_LIGHT_MAX_* (không vượt trần đầy đủ)
  - "đủ"       từ ngày RAMP_FULL_AFTER_DAYS + 1              : MAX_DAILY_SHARE_PER_ACC, MAX_DAILY_COMMENT_PER_ACC,
                                                               MAX_DAILY_JOIN_PER_ACC, MAX_ACTIONS_PER_ACC_DAY
Không dùng trial_ok_at: mốc đó đổi mỗi lần mở thử lại, acc sẽ bị "trẻ lại".
Mọi chỗ đặt trần (dispatcher, comment dispatcher, share/comment worker, giới hạn vào group) gọi limits_for() để
cùng 1 luật — giống cách 3.2 dùng chung actions_left.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from app.config import get_settings

VN_TZ = timezone(timedelta(hours=7))
READ_ONLY, LIGHT, FULL = "read_only", "light", "full"


@dataclass(frozen=True)
class Limits:
    stage: str                 # read_only | light | full
    day: int | None            # acc đang ở ngày thứ mấy (1 = ngày nhập); None = không rõ ngày nhập
    share: int
    comment: int
    join: int
    actions: int
    next_stage_on: date | None   # ngày (giờ VN) chuyển sang giai đoạn sau; None = đã đủ


def _today_vn(now: datetime | None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(VN_TZ).date()


def limits_for(acc, now: datetime | None = None) -> Limits:
    s = get_settings()
    full = Limits(FULL, None, s.MAX_DAILY_SHARE_PER_ACC, s.MAX_DAILY_COMMENT_PER_ACC, s.MAX_DAILY_JOIN_PER_ACC,
                  s.MAX_ACTIONS_PER_ACC_DAY, None)
    created = getattr(acc, "created_at", None)
    if not s.RAMP_UP or created is None:
        return full
    first = created.astimezone(VN_TZ).date()
    day = (_today_vn(now) - first).days + 1
    if day <= s.RAMP_READ_ONLY_DAYS:
        return Limits(READ_ONLY, day, 0, 0, 0, 0, first + timedelta(days=s.RAMP_READ_ONLY_DAYS))
    if day <= s.RAMP_FULL_AFTER_DAYS:
        return Limits(LIGHT, day,
                      min(s.RAMP_LIGHT_MAX_SHARE, full.share), min(s.RAMP_LIGHT_MAX_COMMENT, full.comment),
                      min(s.RAMP_LIGHT_MAX_JOIN, full.join), min(s.RAMP_LIGHT_MAX_ACTIONS, full.actions),
                      first + timedelta(days=s.RAMP_FULL_AFTER_DAYS))
    return Limits(FULL, day, full.share, full.comment, full.join, full.actions, None)


def stage_text(lim: Limits) -> str:
    """Mô tả ngắn cho dashboard / ghi chú việc bị bỏ qua."""
    if lim.stage == READ_ONLY:
        return f"acc mới, ngày {lim.day} — chỉ đọc, từ {lim.next_stage_on:%d/%m} mới làm nhẹ"
    if lim.stage == LIGHT:
        return f"acc mới, ngày {lim.day} — làm nhẹ, từ {lim.next_stage_on:%d/%m} làm đủ"
    return "đủ"


def cap_reason(lim: Limits, base: str) -> str:
    """Lý do acc không được làm thêm. base = câu khi hết lượt (vd "đã đủ 1 share hôm nay", tính theo trần của lim).
    Giai đoạn chỉ đọc: nói rõ là acc mới (khỏi hiểu nhầm "đã đủ 0 share")."""
    if lim.stage == READ_ONLY:
        return stage_text(lim)
    return base if lim.stage == FULL else f"{base} ({stage_text(lim)})"
