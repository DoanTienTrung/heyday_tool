"""
Acc ↔ group: ai đã vào group nào, và tự join khi cần (Task 2 — tìm bài / comment bài group).

Nguồn "đã vào": bảng account_groups (status='joined') + shares.join_status='joined' (dữ liệu cũ của share worker).
Giới hạn: mỗi acc tối đa MAX_DAILY_JOIN_PER_ACC lần BẤM tham gia / ngày (mốc 00:00 giờ VN) —
tính cả các lần share worker bấm join (được ghi vào account_groups.requested_at).
"""
import random
from datetime import datetime, timedelta, timezone

from loguru import logger
from sqlalchemy import func, or_

from app.browser.fb_join import join_group
from app.config import get_settings
from app.db.models import Account, AccountGroup, Group, Share
from app.scheduler import ramp_up

VN_TZ = timezone(timedelta(hours=7))
RESTRICT_REST_HOURS = 24
# Dấu trong error_message của việc bị dời vì mới vào group (plan 3.4) — dispatcher bỏ qua khi tính đuôi hàng đợi
WAIT_MARK = "[chờ sau khi vào group]"
REST_MARK = "[chờ acc nghỉ]"          # dời vì acc chưa nghỉ đủ ACCOUNT_COOLDOWN_HOURS (plan 3.2)
GATE_MARK = "[chờ phiên trước đóng]"  # R2: acc đang mở ở chỗ khác, chờ cổng giãn cách quá lâu
DEFER_MARKS = (WAIT_MARK, REST_MARK, GATE_MARK)
GATE_RETRY_MINUTES = (30, 60)         # R2: dời bao lâu (ngẫu nhiên) khi chờ cổng quá lâu
# join_group status -> trạng thái lưu trong account_groups
_RECORD = {"joined": "joined", "already_member": "joined", "pending_approval": "pending",
           "restricted": "restricted", "needs_question": "failed", "blocked": "failed", "error": "failed"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def member_ids(db, group_id: int):
    """Subquery account_id đã vào group."""
    a = db.query(AccountGroup.account_id).filter(AccountGroup.group_id == group_id, AccountGroup.status == "joined")
    b = db.query(Share.account_id).filter(Share.group_id == group_id, Share.join_status == "joined")
    return a.union(b)


def is_member(db, account_id: int, group_id: int) -> bool:
    return db.query(AccountGroup.id).filter(
        AccountGroup.account_id == account_id, AccountGroup.group_id == group_id, AccountGroup.status == "joined"
    ).first() is not None or db.query(Share.id).filter(
        Share.account_id == account_id, Share.group_id == group_id, Share.join_status == "joined"
    ).first() is not None


def cannot_join_ids(db, group_id: int):
    """Acc đã thử join group này mà đang chờ duyệt / bị từ chối -> đừng chọn lại."""
    return db.query(AccountGroup.account_id).filter(AccountGroup.group_id == group_id,
                                                    AccountGroup.status.in_(("pending", "failed")))


def joins_today(db, account_id: int, now: datetime | None = None) -> int:
    now = now or _now()
    midnight = now.astimezone(VN_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    return db.query(func.count(AccountGroup.id)).filter(
        AccountGroup.account_id == account_id, AccountGroup.requested_at >= midnight).scalar() or 0


def join_limit(db, account_id: int) -> int:
    """Số lần acc được bấm tham gia group / ngày: MAX_DAILY_JOIN_PER_ACC, acc mới thì theo tuổi (plan T1)."""
    acc = db.get(Account, account_id)
    return ramp_up.limits_for(acc).join if acc is not None else get_settings().MAX_DAILY_JOIN_PER_ACC


def join_quota_left(db, account_id: int) -> int:
    return max(0, join_limit(db, account_id) - joins_today(db, account_id))


def joined_at(db, account_id: int, group_id: int) -> datetime | None:
    """Lúc acc bấm tham gia group (account_groups.requested_at). None = không rõ (đã vào từ trước khi có bảng này)."""
    return db.query(AccountGroup.requested_at).filter(
        AccountGroup.account_id == account_id, AccountGroup.group_id == group_id).scalar()


def action_ready_at(db, account_id: int, group_id: int, now: datetime | None = None) -> datetime | None:
    """Plan 3.4: vào group chưa đủ JOIN_TO_ACTION_HOURS thì trả về lúc được share/comment; đủ rồi (hoặc tắt) -> None."""
    hours = get_settings().JOIN_TO_ACTION_HOURS
    t = joined_at(db, account_id, group_id) if hours > 0 else None
    if t is None:
        return None
    ready = t + timedelta(hours=hours)
    return ready if ready > (now or _now()) else None


def wait_note(ready: datetime) -> str:
    return (f"{WAIT_MARK} chờ {get_settings().JOIN_TO_ACTION_HOURS:g}h sau khi vào group — "
            f"làm lúc {ready.astimezone(VN_TZ):%H:%M %d/%m}")


def rest_note(ready: datetime) -> str:
    return (f"{REST_MARK} acc nghỉ {get_settings().ACCOUNT_COOLDOWN_HOURS:g}h giữa 2 thao tác — "
            f"làm lúc {ready.astimezone(VN_TZ):%H:%M %d/%m}")


def gate_retry_at(now: datetime | None = None) -> datetime:
    """R1/R2: lúc thử lại việc bị AccountBusy (acc đang được mở ở chỗ khác)."""
    return (now or _now()) + timedelta(minutes=random.uniform(*GATE_RETRY_MINUTES))


def gate_note(ready: datetime, why: str = "") -> str:
    """Ghi chú việc bị dời vì acc đang bận (R1, R2). why: lý do cụ thể (vd hồ sơ bị máy khác khoá) để dễ soát."""
    why = f" ({why})" if why else ""
    return (f"{GATE_MARK} acc đang được mở ở chỗ khác (worker khác hoặc mở tay){why} — "
            f"làm lại lúc {ready.astimezone(VN_TZ):%H:%M %d/%m}")


def not_waiting(col):
    """Điều kiện SQL: việc KHÔNG phải loại bị dời lịch (chờ sau khi vào group / chờ acc nghỉ).
    Dùng khi tính đuôi hàng đợi và khi xét acc 'đang bận' — việc bị dời chưa chạy sớm."""
    has_mark = or_(*[col.contains(m, autoescape=True) for m in DEFER_MARKS])
    return or_(col.is_(None), ~has_mark)


def record(db, account_id: int, group_id: int, join_status: str, note: str = "") -> None:
    """Ghi kết quả join_group vào account_groups (gọi được từ share worker lẫn comment)."""
    status = _RECORD.get(join_status)
    if status is None:            # checkpoint: lỗi của acc, không ghi gì cho group
        return
    row = db.query(AccountGroup).filter(AccountGroup.account_id == account_id,
                                        AccountGroup.group_id == group_id).first()
    if row is None:
        row = AccountGroup(account_id=account_id, group_id=group_id, status=status)
        db.add(row)
    row.status = status
    row.note = (note or "")[:250]
    if join_status in ("joined", "pending_approval"):   # acc vừa BẤM tham gia -> tính vào giới hạn ngày
        row.requested_at = _now()
        acc = db.get(Account, account_id)
        if acc is not None:
            acc.last_action_at = row.requested_at           # bấm tham gia cũng là 1 thao tác (mốc nghỉ chung, plan 3.2)
    db.flush()


async def ensure_member(db, acc: Account, grp: Group, shared=None) -> dict:
    """
    Bảo đảm acc đã vào group. Trả {"ok": bool, "status": ..., "note": ...}
      ok=True : member (đã vào sẵn theo DB) | joined (vừa vào / FB báo đã là thành viên)
      ok=False: join_pending | join_limit | join_restricted | account_checkpoint | join_failed | network_error
    Commit trước khi mở browser; kết quả ghi vào session (người gọi commit).
    """
    if is_member(db, acc.id, grp.id):
        return {"ok": True, "status": "member", "note": "đã vào group (theo DB)"}
    left = join_quota_left(db, acc.id)
    if left <= 0:
        lim = ramp_up.limits_for(acc)
        return {"ok": False, "status": "join_limit",
                "note": "acc " + ramp_up.cap_reason(lim, f"đã bấm tham gia {lim.join} group hôm nay")}
    db.commit()

    logger.info(f"acc#{acc.id} chưa vào group #{grp.id} '{grp.name}' → join (còn {left} lượt hôm nay)")
    jr = await join_group(acc, grp.url, shared=shared)
    js, note = jr.get("status"), jr.get("note", "")
    grp.last_join_attempt_at = _now()

    if js == "checkpoint":
        acc.status = "checkpoint"
        return {"ok": False, "status": "account_checkpoint", "note": note}
    if js == "error" and _is_network(note):
        return {"ok": False, "status": "network_error", "note": note}
    record(db, acc.id, grp.id, js, note)
    if js in ("joined", "already_member"):
        grp.join_status = "joined"
        if grp.status == "candidate":
            grp.status = "active"
        return {"ok": True, "status": "joined", "note": note or js}
    if js == "pending_approval":
        grp.requires_approval = True
        if grp.join_status != "joined":
            grp.join_status = "pending"
        return {"ok": False, "status": "join_pending", "note": note or "chờ admin duyệt"}
    if js == "restricted":
        acc.rate_limit_until = _now() + timedelta(hours=RESTRICT_REST_HOURS)
        return {"ok": False, "status": "join_restricted", "note": note}
    grp.join_fail_count = (grp.join_fail_count or 0) + 1
    return {"ok": False, "status": "join_failed", "note": f"{js}: {note}"[:250]}


def _is_network(msg: str) -> bool:
    from app.workers.share_worker import is_network_error   # import muộn: tránh vòng import
    return is_network_error(msg)
