"""
Comment worker (Task 2 — E2, E3): nhặt Comment 'pending' → đăng (API hoặc trình duyệt) → kiểm tra tag → ghi kết quả.

Chạy:
    python -m app.workers.comment_worker            # chạy mãi
    python -m app.workers.comment_worker --once     # thoát khi hết việc

Queue = bảng comments:
  pending → running → posted (tag_succeeded True/False)
                    → skipped (acc hết điều kiện lúc tới lượt)
                    → bài group, acc chưa vào: join trước; không vào được -> join_pending | join_limit |
                      join_restricted (acc nghỉ 24h) | join_failed
                    → account_checkpoint (acc → 'checkpoint') | blocked (acc nghỉ 24h)
                    → tag_failed | no_comment_box | post_unavailable | not_confirmed | error | <lỗi API>
  Lỗi mạng / API rate limit: chạy lại 1 lần sau 10 phút; lần 2 vẫn lỗi → network_error / rate_limited.
  Job 'running' quá 15 phút (worker chết giữa chừng) → trả về 'pending'.
"""
import argparse
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from loguru import logger
from sqlalchemy import update

from app.ai.comment_gen import wants_tag
from app.config import get_settings
from app.logfile import setup_file_log
from app.redact import redact
from app.db.models import Account, Comment, Group, Post, Share
from app.browser.context import SharedBrowser
from app.browser.session_gate import AccountBusy
from app.db.session import SessionLocal
from app.scheduler.dispatcher import VN_TZ, actions_left, reset_daily_if_needed, rest_until
from app.strategies import api_comment
from app.strategies import browser_comment
from app.scheduler import active_hours, ramp_up
from app.workers import group_membership as gm
from app.workers.share_worker import is_network_error

POLL_SECONDS = 10
STALE_MINUTES = 15
CLAIM_CANDIDATES = 20
RETRY_MINUTES = 10
RETRY_MARK = "[đã thử lại 1 lần]"
BLOCK_REST_HOURS = 24
ACCOUNT_BLOCKED_STATUSES = ("account_checkpoint", "not_logged_in")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def recover_stale(db) -> int:
    edge = _now() - timedelta(minutes=STALE_MINUTES)
    res = db.execute(update(Comment)
                     .where(Comment.status == "running", Comment.claimed_at < edge)
                     .values(status="pending", claimed_at=None))
    db.commit()
    return res.rowcount or 0


def _acc_busy(db, account_id: int) -> bool:
    """Acc đang chạy 1 comment hoặc 1 share khác (cùng cookie/session) -> chưa nhận."""
    return bool(
        db.query(Comment.id).filter(Comment.account_id == account_id, Comment.status == "running").first()
        or db.query(Share.id).filter(Share.account_id == account_id, Share.status == "running").first()
    )


def claim_job(db, post_id: int | None = None) -> Comment | None:
    q = db.query(Comment).filter(Comment.status == "pending", Comment.scheduled_at <= _now())
    if not active_hours.can_start():         # plan 3.3: đêm / sát giờ nghỉ -> chỉ comment Page qua API
        q = q.filter(Comment.account_id.is_(None))
    if post_id is not None:
        q = q.filter(Comment.post_id == post_id)
    candidates = q.order_by(Comment.scheduled_at).limit(CLAIM_CANDIDATES).with_for_update(skip_locked=True).all()
    for c in candidates:
        if c.account_id is not None:
            db.query(Account).filter(Account.id == c.account_id).with_for_update().one()
            if _acc_busy(db, c.account_id):
                continue
        c.status = "running"
        c.claimed_at = _now()
        db.commit()
        return c
    db.rollback()
    return None


def has_unfinished(db, post_id: int | None) -> bool:
    q = db.query(Comment.id).filter(Comment.status.in_(("pending", "running")))
    if post_id is not None:
        q = q.filter(Comment.post_id == post_id)
    return q.first() is not None


def _retry_or_fail(c: Comment, final_status: str, msg: str, tag: str) -> None:
    """Lỗi tạm thời: lần 1 trả về pending sau RETRY_MINUTES; lần 2 -> final_status. Không phạt acc."""
    msg = (msg or "").splitlines()[0][:180] if msg else ""
    if RETRY_MARK not in (c.error_message or ""):
        c.status = "pending"
        c.claimed_at = None
        c.scheduled_at = _now() + timedelta(minutes=RETRY_MINUTES)
        if c.account_id is not None:             # plan 3.3: comment của acc không dời vào đêm
            c.scheduled_at = active_hours.clamp(c.scheduled_at)
        c.error_message = f"{RETRY_MARK} {final_status}: {msg}"
        logger.warning(f"{tag} → {final_status}, chạy lại lúc {c.scheduled_at.astimezone(VN_TZ):%H:%M} ({msg})")
    else:
        c.status = final_status
        c.error_message = f"{RETRY_MARK} lần 2 vẫn {final_status}: {msg}"
        logger.warning(f"{tag} → {final_status} (lần 2)")


def _mark_posted(c: Comment, comment_id, comment_url, tag_ok: bool, detail: str, acc: Account | None) -> None:
    now = _now()
    c.status = "posted"
    c.posted_at = now
    c.comment_id = comment_id
    c.comment_url = comment_url
    if not wants_tag(c.content):                  # comment của Page: cố ý không tag (plan 5.2a)
        c.tag_succeeded, c.error_message = None, None
    else:
        c.tag_succeeded = bool(tag_ok)
        c.error_message = None if tag_ok else (detail or "không xác nhận được tag")[:250]
    if acc is not None:
        acc.last_comment_at = now
        acc.last_action_at = now              # mốc nghỉ chung (plan 3.2)
        acc.last_used_at = now
        acc.daily_comment_count = (acc.daily_comment_count or 0) + 1


async def _run_api(db, c: Comment, post: Post, tag: str) -> None:
    if post.source != "heyday_page":
        c.status = "error"
        c.error_message = "comment API chỉ dùng cho bài của Page"
        return
    res = await asyncio.to_thread(api_comment.post_comment_api, post.fb_post_id, c.content)
    if res.success:
        _mark_posted(c, res.comment_id, res.comment_url, res.tag_succeeded, res.tag_detail, None)
        logger.info(f"{tag} → posted (API) tag={res.tag_succeeded} {res.comment_url or ''}")
    elif res.status in ("network_error", "rate_limited"):
        _retry_or_fail(c, res.status, res.error, tag)
    else:
        c.status = res.status
        c.error_message = (res.error or "")[:250]
        logger.warning(f"{tag} → {res.status} ({res.error})")


async def _run_browser(db, c: Comment, post: Post, tag: str) -> None:
    s = get_settings()
    acc = db.get(Account, c.account_id)
    reset_daily_if_needed(acc)
    now = _now()
    reason = None
    if acc.status != "active":
        reason = f"acc đang {acc.status}"
    elif acc.rate_limit_until and acc.rate_limit_until > now:
        reason = f"acc bị giới hạn đến {acc.rate_limit_until.astimezone(VN_TZ):%H:%M %d/%m}"
    elif (acc.daily_comment_count or 0) >= (lim := ramp_up.limits_for(acc, now)).comment:   # trần theo tuổi acc (T1)
        reason = "acc " + ramp_up.cap_reason(lim, f"đã đủ {lim.comment} comment hôm nay")
    elif actions_left(db, acc, now) <= 0:     # plan 3.2: trần tổng share + comment + vào group / ngày
        reason = "acc " + ramp_up.cap_reason(lim, f"đã đủ {lim.actions} thao tác hôm nay (share + comment + vào group)")
    if reason:
        c.status = "skipped"
        c.error_message = reason
        db.commit()
        logger.warning(f"{tag} → skipped ({reason})")
        return
    rest = rest_until(acc, now)               # plan 3.2: chưa nghỉ đủ từ thao tác gần nhất -> dời, không mở trình duyệt
    if rest:
        # bài group mà acc mới vào group: chờ 3.4 thường dài hơn -> dời 1 lần tới mốc muộn hơn
        grp = (db.query(Group).filter(Group.fb_group_id == post.fb_group_id).first()
               if post.source == "group_post" else None)
        wait = gm.action_ready_at(db, acc.id, grp.id) if grp and gm.is_member(db, acc.id, grp.id) else None
        if wait and wait > rest:
            _defer_after_join(c, wait, tag)
        else:
            _defer(c, rest, gm.rest_note(rest), tag)
        db.commit()
        return
    db.commit()   # nhả transaction trước khi mở browser

    # Plan 1.4: vào group (nếu cần) + comment trong CÙNG 1 phiên trình duyệt; đã là thành viên thì chỉ mở 1 lần để comment
    try:
        async with SharedBrowser(acc) as sb:
            await _join_and_comment(db, c, post, acc, tag, now, sb)
            db.commit()                    # kết quả đã ghi trước khi đọc thêm (3.7) -> job không bị coi là treo
            await sb.read_more()           # plan 3.7 nuôi acc (mặc định tắt) — cùng phiên, chỉ đọc
    except AccountBusy as e:
        # R1/R2: acc đang được mở ở chỗ khác (chờ cổng quá lâu / hồ sơ bị trình duyệt khác giữ) -> dời 30–60 phút
        db.rollback()
        ready = gm.gate_retry_at()
        _defer(c, ready, gm.gate_note(ready, getattr(e, "why", "")), tag)
        db.commit()


def _defer(c: Comment, ready: datetime, note: str, tag: str) -> None:
    """Trả comment về 'pending', chạy lại lúc `ready` (note mang dấu dời lịch). Giữ dấu 'đã thử lại' nếu có."""
    mark = RETRY_MARK + " " if RETRY_MARK in (c.error_message or "") else ""
    c.status = "pending"
    c.claimed_at = None
    c.scheduled_at = active_hours.clamp(ready)        # plan 3.3: không dời vào đêm
    c.error_message = mark + note
    logger.info(f"{tag} → {note}")


def _defer_after_join(c: Comment, ready: datetime, tag: str) -> None:
    """Plan 3.4: acc mới vào group -> chạy lại lúc đủ JOIN_TO_ACTION_HOURS."""
    _defer(c, ready, gm.wait_note(ready), tag)


async def _join_and_comment(db, c: Comment, post: Post, acc: Account, tag: str, now, sb) -> None:
    # Bài group: acc phải là thành viên -> chưa vào thì join trước (giống share worker)
    if post.source == "group_post":
        grp = db.query(Group).filter(Group.fb_group_id == post.fb_group_id).first()
        if grp is None:
            c.status = "error"
            c.error_message = f"không thấy group fb_group_id={post.fb_group_id}"
            return
        # Plan 3.4: đã vào group nhưng chưa đủ JOIN_TO_ACTION_HOURS -> dời lịch, không mở trình duyệt
        ready = gm.action_ready_at(db, acc.id, grp.id) if gm.is_member(db, acc.id, grp.id) else None
        if ready:
            _defer_after_join(c, ready, tag)
            return
        jr = await gm.ensure_member(db, acc, grp, shared=sb)
        if jr["status"] == "network_error":
            _retry_or_fail(c, "network_error", jr["note"], tag)
            return
        if not jr["ok"]:
            c.status = jr["status"]
            c.error_message = (jr["note"] or "")[:250]
            if jr["status"] == "account_checkpoint":
                acc.last_used_at = now
            logger.warning(f"{tag} → {c.status} ({c.error_message})")
            return
        if jr["status"] == "joined":
            logger.info(f"{tag} → đã vào group '{grp.name}'")
            ready = gm.action_ready_at(db, acc.id, grp.id)    # vừa bấm tham gia -> chờ rồi mới comment
            if ready:
                _defer_after_join(c, ready, tag)
                return
        db.commit()

    res = await browser_comment.comment_with_browser(acc, post.url, c.content, shared=sb)
    if res.success:
        _mark_posted(c, res.comment_id, res.comment_url, res.tag_succeeded, res.tag_detail, acc)
        logger.info(f"{tag} → posted tag={res.tag_succeeded} {res.comment_url or ''}")
    elif res.status in ACCOUNT_BLOCKED_STATUSES:
        c.status = res.status
        c.error_message = (res.error or "")[:250]
        acc.status = "checkpoint"
        acc.last_used_at = now
        logger.warning(f"{tag} → {res.status}: acc chuyển 'checkpoint' ({res.error})")
    elif res.status == "blocked":
        c.status = "blocked"
        c.error_message = (res.error or "")[:250]
        acc.rate_limit_until = now + timedelta(hours=BLOCK_REST_HOURS)
        acc.last_used_at = now
        logger.warning(f"{tag} → blocked: acc nghỉ {BLOCK_REST_HOURS}h ({res.error})")
    elif res.status == "error" and is_network_error(res.error):
        _retry_or_fail(c, "network_error", res.error, tag)
    else:
        c.status = res.status
        c.error_message = (res.error or res.tag_detail or "")[:250]
        acc.last_used_at = now
        logger.warning(f"{tag} → {res.status} ({c.error_message})")


async def process_job(db, c: Comment, name: str) -> None:
    post = db.get(Post, c.post_id)
    who = "Page/API" if c.account_id is None else f"acc#{c.account_id}"
    tag = f"[{name}] comment#{c.id} post#{post.id} {who}"
    logger.info(f"{tag} → đăng ({c.strategy})")
    if c.strategy == "api":
        await _run_api(db, c, post, tag)
    else:
        await _run_browser(db, c, post, tag)
    db.commit()


async def worker_loop(name: str | None = None, stop_when_idle: bool = False, post_id: int | None = None) -> None:
    name = name or f"cworker-{os.getpid()}"
    logger.info(f"🚀 {name} khởi động (stop_when_idle={stop_when_idle}, post_id={post_id})")
    while True:
        db = SessionLocal()
        try:
            n = recover_stale(db)
            if n:
                logger.warning(f"[{name}] trả {n} comment treo về pending")
            n = active_hours.push_to_morning(db, Comment, Comment.account_id.isnot(None))   # plan 3.3
            if n:
                logger.info(f"[{name}] ngoài giờ hoạt động ({active_hours.describe()}) — dời {n} comment của acc "
                            f"sang {active_hours.next_start().astimezone(active_hours.VN_TZ):%H:%M %d/%m}")
            c = claim_job(db, post_id)
            if c is None:
                if stop_when_idle and not has_unfinished(db, post_id):
                    logger.info(f"🛑 {name}: hết việc, thoát")
                    return
                if stop_when_idle and not active_hours.is_active():   # --once lúc đêm: đừng treo tới sáng
                    logger.info(f"🛑 {name}: ngoài giờ hoạt động ({active_hours.describe()}), comment của acc chạy "
                                f"từ {active_hours.next_start().astimezone(active_hours.VN_TZ):%H:%M %d/%m} — thoát")
                    return
                db.close()
                await asyncio.sleep(POLL_SECONDS)
                continue
            try:
                await process_job(db, c, name)
            except Exception as e:
                logger.exception(f"[{name}] comment#{c.id} lỗi")
                db.rollback()
                db.execute(update(Comment).where(Comment.id == c.id).values(status="error",
                                                                             error_message=redact(str(e))[:250]))
                db.commit()
        finally:
            db.close()


def main():
    setup_file_log("comment")                     # plan R12: log theo ngày ra file
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="thoát khi hết việc")
    ap.add_argument("--name", default=None)
    ap.add_argument("--post-id", type=int, default=None)
    args = ap.parse_args()
    try:
        asyncio.run(worker_loop(args.name, stop_when_idle=args.once, post_id=args.post_id))
    except KeyboardInterrupt:
        logger.info("🛑 Comment worker dừng")


if __name__ == "__main__":
    main()
