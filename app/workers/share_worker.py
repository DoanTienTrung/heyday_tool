"""
Share worker: nhặt Share 'pending' từ DB → join group (nếu cần) → share → ghi kết quả.

Chạy:
    python -m app.workers.share_worker            # chạy mãi (docker: worker-share)
    python -m app.workers.share_worker --once     # thoát khi hết việc

Queue = bảng shares:
  pending → running → shared | shared_no_link | pending_approval   (OK)
                    → join_pending | join_failed | skipped | <mã lỗi của share_to_group>
                    → account_checkpoint  (FB bắt xác minh acc: acc → 'checkpoint', không tính lỗi cho group)
  Lỗi mạng (net::ERR_*, Page.goto timeout): KHÔNG tính lỗi cho group/acc, tự chạy lại 1 lần sau 10 phút;
  lần 2 vẫn lỗi mạng → network_error.
"""
import argparse
import asyncio
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from loguru import logger
from sqlalchemy import update

from app.config import get_settings
from app.logfile import setup_file_log
from app.redact import redact
from app.db.models import Account, Comment, Group, Post, Share
from app.db.session import SessionLocal
from app.browser.context import SharedBrowser
from app.browser.session_gate import AccountBusy
from app.browser.fb_join import join_group
from app.browser.fb_share import share_to_group
from app.browser.fb_verify import check_share_status, group_post_url, record_verify
from app.scheduler.dispatcher import (actions_left, reset_daily_if_needed, record_share_outcome, rest_until,
                                      OK_STATUSES)
from app.scheduler import active_hours, ramp_up
from app.workers import group_membership

POLL_SECONDS = 10
STALE_MINUTES = 15
VERDICT_TO_STATUS = {
    "posted": "shared",
    "pending_approval": "pending_approval",
    "rejected_by_group": "rejected_by_group",
    "removed_by_group": "removed_by_group",
}
CLAIM_CANDIDATES = 20
# Lỗi do acc (không phải do group) -> acc chuyển 'checkpoint', group KHÔNG bị cộng fail_count
ACCOUNT_BLOCKED_STATUSES = ("account_checkpoint", "not_logged_in")


# Lỗi mạng tạm thời: không phải lỗi của group hay acc
NETWORK_ERR_RE = re.compile(r"net::ERR_|Page\.goto: Timeout", re.I)
NETWORK_RETRY_MARK = "[đã thử lại do lỗi mạng]"
NETWORK_RETRY_MINUTES = 10


def is_network_error(msg: str | None) -> bool:
    return bool(NETWORK_ERR_RE.search(msg or ""))


def _handle_network_error(share, msg: str, where: str, tag: str) -> None:
    """Lần 1: trả về pending, chạy lại sau NETWORK_RETRY_MINUTES. Lần 2: network_error. Không cộng lỗi cho ai."""
    msg = (msg or "").splitlines()[0][:180]
    if NETWORK_RETRY_MARK not in (share.error_message or ""):
        share.status = "pending"
        share.claimed_at = None
        share.scheduled_at = active_hours.clamp(_now() + timedelta(minutes=NETWORK_RETRY_MINUTES))
        share.error_message = f"{NETWORK_RETRY_MARK} {where}: {msg}"
        logger.warning(f"{tag} → lỗi mạng khi {where}, chạy lại lúc "
                       f"{share.scheduled_at.astimezone(timezone(timedelta(hours=7))):%H:%M} ({msg})")
    else:
        share.status = "network_error"
        share.error_message = f"{NETWORK_RETRY_MARK} lần 2 vẫn lỗi mạng khi {where}: {msg}"
        logger.warning(f"{tag} → network_error (lần 2 vẫn lỗi mạng khi {where})")


def _defer(share, ready: datetime, note: str, tag: str) -> None:
    """Trả việc về 'pending', chạy lại lúc `ready` (note mang dấu dời lịch của group_membership).
    Giữ dấu 'đã thử lại do lỗi mạng' (nếu có) để không được thử lại thêm lần nữa."""
    mark = NETWORK_RETRY_MARK + " " if NETWORK_RETRY_MARK in (share.error_message or "") else ""
    share.status = "pending"
    share.claimed_at = None
    share.scheduled_at = active_hours.clamp(ready)    # plan 3.3: không dời vào đêm
    share.error_message = mark + note
    logger.info(f"{tag} → {note}")


def _defer_after_join(share, ready: datetime, tag: str) -> None:
    """Plan 3.4: acc mới vào group -> chạy lại lúc đủ JOIN_TO_ACTION_HOURS."""
    _defer(share, ready, group_membership.wait_note(ready), tag)


def _mark_account_blocked(acc, share, note: str, tag: str) -> None:
    acc.status = "checkpoint"
    acc.last_used_at = _now()
    share.status = "account_checkpoint" if share.status != "not_logged_in" else share.status
    share.error_message = (note or "")[:250]
    logger.warning(f"{tag} → {share.status}: acc chuyển sang 'checkpoint' ({note})")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def recover_stale(db) -> int:
    """Job 'running' quá STALE_MINUTES (worker chết giữa chừng) → trả về 'pending'."""
    edge = _now() - timedelta(minutes=STALE_MINUTES)
    res = db.execute(
        update(Share)
        .where(Share.status == "running", Share.claimed_at < edge)
        .values(status="pending", claimed_at=None)
    )
    db.commit()
    return res.rowcount or 0


def claim_job(db, post_id: int | None = None) -> Share | None:
    """
    Nhận 1 job trong 1 transaction.
    - FOR UPDATE SKIP LOCKED: 2 worker không nhận trùng 1 dòng.
    - Khoá thêm dòng Account rồi kiểm tra lại: 2 worker không dùng chung 1 acc (cùng cookie/session).
    """
    if not active_hours.can_start():         # plan 3.3: đêm (hoặc sát giờ nghỉ — 3.6) -> acc không làm gì
        return None
    q = db.query(Share).filter(Share.status == "pending", Share.scheduled_at <= _now())
    if post_id is not None:
        q = q.filter(Share.post_id == post_id)
    candidates = q.order_by(Share.scheduled_at).limit(CLAIM_CANDIDATES).with_for_update(skip_locked=True).all()

    for sh in candidates:
        # Khoá acc: worker khác đang nhận job cùng acc sẽ chờ ở đây tới khi họ commit
        db.query(Account).filter(Account.id == sh.account_id).with_for_update().one()
        busy = db.query(Share.id).filter(
            Share.account_id == sh.account_id, Share.status == "running"
        ).first() or db.query(Comment.id).filter(      # acc đang comment (comment_worker) cũng là bận
            Comment.account_id == sh.account_id, Comment.status == "running"
        ).first()
        if busy:
            continue
        sh.status = "running"
        sh.claimed_at = _now()
        db.commit()
        return sh
    db.rollback()
    return None


def has_unfinished(db, post_id: int | None) -> bool:
    q = db.query(Share.id).filter(Share.status.in_(("pending", "running")))
    if post_id is not None:
        q = q.filter(Share.post_id == post_id)
    return q.first() is not None


async def process_job(db, share: Share, name: str) -> None:
    s = get_settings()
    acc = db.get(Account, share.account_id)
    grp = db.get(Group, share.group_id)
    post = db.get(Post, share.post_id)
    tag = f"[{name}] share#{share.id} acc={acc.fb_uid} group='{grp.name}'"

    # --- Guard ---
    reset_daily_if_needed(acc)
    lim = ramp_up.limits_for(acc)            # trần theo tuổi acc (plan T1)
    if acc.status != "active":
        share.status = "skipped"
        share.error_message = f"acc không đủ điều kiện (status={acc.status}, daily={acc.daily_share_count})"
        db.commit()
        logger.warning(f"{tag} → skipped")
        return
    if (acc.daily_share_count or 0) >= lim.share:
        share.status = "skipped"
        share.error_message = "acc " + ramp_up.cap_reason(lim, f"đã đủ {lim.share} share hôm nay")
        db.commit()
        logger.warning(f"{tag} → skipped ({share.error_message})")
        return
    if actions_left(db, acc) <= 0:            # plan 3.2: trần tổng share + comment + vào group / ngày
        share.status = "skipped"
        share.error_message = "acc " + ramp_up.cap_reason(
            lim, f"đã đủ {lim.actions} thao tác hôm nay (share + comment + vào group)")
        db.commit()
        logger.warning(f"{tag} → skipped ({share.error_message})")
        return
    rest = rest_until(acc)                    # plan 3.2: chưa nghỉ đủ từ thao tác gần nhất -> dời, không mở trình duyệt
    if rest:
        # mới vào group thì chờ 3.4 thường dài hơn -> dời 1 lần tới mốc muộn hơn (khỏi dời 2 lần)
        wait = (group_membership.action_ready_at(db, acc.id, grp.id)
                if group_membership.is_member(db, acc.id, grp.id) else None)
        if wait and wait > rest:
            _defer_after_join(share, wait, tag)
        else:
            _defer(share, rest, group_membership.rest_note(rest), tag)
        db.commit()
        return
    db.commit()   # nhả transaction trước khi mở browser

    # Plan 1.4: vào group → share → xác minh trong CÙNG 1 phiên trình duyệt (trước đây mở/đóng 3 lần)
    try:
        async with SharedBrowser(acc) as sb:
            await _join_share_verify(db, share, acc, grp, post, tag, sb)
            db.commit()                    # kết quả đã ghi trước khi đọc thêm (3.7) -> job không bị coi là treo
            await sb.read_more()           # plan 3.7 nuôi acc (mặc định tắt) — cùng phiên, chỉ đọc
    except AccountBusy as e:
        # R1/R2: acc đang được mở ở chỗ khác (chờ cổng quá lâu / hồ sơ bị trình duyệt khác giữ) -> dời 30–60 phút
        # (không phải lỗi, không mở trình duyệt khác)
        db.rollback()
        ready = group_membership.gate_retry_at()
        _defer(share, ready, group_membership.gate_note(ready, getattr(e, "why", "")), tag)
        db.commit()


async def _join_share_verify(db, share: Share, acc: Account, grp: Group, post: Post, tag: str, sb) -> None:
    # --- Giới hạn xin vào group / ngày (plan 3.5) — như luồng comment (group_membership.ensure_member).
    # Dispatcher đã chia suất lúc xếp lịch, nhưng tới giờ chạy suất có thể đã bị dùng (comment worker xin vào group,
    # bài khác xếp trước đó) -> kiểm lại ngay trước khi bấm. Đã là thành viên (theo DB) thì không tốn suất.
    # --- Plan 3.4: đã vào group nhưng chưa đủ JOIN_TO_ACTION_HOURS -> dời lịch, KHÔNG mở trình duyệt.
    member = group_membership.is_member(db, acc.id, grp.id)
    ready = group_membership.action_ready_at(db, acc.id, grp.id) if member else None
    if ready:
        _defer_after_join(share, ready, tag)
        db.commit()
        return

    if not member and group_membership.join_quota_left(db, acc.id) <= 0:
        share.status = "join_limit"
        lim = ramp_up.limits_for(acc)
        share.error_message = ("acc " + ramp_up.cap_reason(lim, f"đã bấm tham gia {lim.join} group hôm nay")
                               + f" — không xin vào '{grp.name}'")
        db.commit()
        logger.warning(f"{tag} → join_limit (hết suất xin vào group hôm nay)")
        return

    # --- Join ---
    logger.info(f"{tag} → join")
    jr = await join_group(acc, grp.url, shared=sb)
    jstatus, jnote = jr.get("status"), jr.get("note", "")
    grp.last_join_attempt_at = _now()
    if not (jstatus == "error" and is_network_error(jnote)):
        group_membership.record(db, acc.id, grp.id, jstatus, jnote)   # bảng account_groups (dùng cho comment)

    if jstatus in ("joined", "already_member"):
        share.join_status = "joined"
        grp.join_status = "joined"
        if grp.status == "candidate":
            grp.status = "active"
        ready = group_membership.action_ready_at(db, acc.id, grp.id)   # vừa bấm tham gia -> chờ rồi mới share
        if ready:
            _defer_after_join(share, ready, tag)
            db.commit()
            return
        db.commit()
    elif jstatus == "checkpoint":
        share.join_status = "failed"
        _mark_account_blocked(acc, share, jnote, tag)
        db.commit()
        return
    elif jstatus == "pending_approval":
        share.join_status = "pending_approval"
        share.status = "join_pending"
        share.error_message = jnote or "đang chờ admin duyệt"
        grp.requires_approval = True
        if grp.join_status != "joined":
            grp.join_status = "pending"
        db.commit()
        logger.info(f"{tag} → join_pending")
        return
    elif jstatus == "restricted":
        # FB tạm hạn chế acc tham gia nhóm: không phải lỗi của group -> nghỉ acc 24h, không cộng join_fail_count
        share.join_status = "failed"
        share.status = "join_restricted"
        share.error_message = (jnote or "")[:250]
        acc.rate_limit_until = _now() + timedelta(hours=24)
        db.commit()
        logger.warning(f"{tag} → join_restricted: acc nghỉ 24h ({jnote})")
        return
    elif jstatus == "error" and is_network_error(jnote):
        _handle_network_error(share, jnote, "xin vào group", tag)   # không cộng join_fail_count
        db.commit()
        return
    else:
        share.join_status = "failed"
        share.status = "join_failed"
        share.error_message = f"{jstatus}: {jnote}"[:250]
        grp.join_fail_count = (grp.join_fail_count or 0) + 1
        db.commit()
        logger.warning(f"{tag} → join_failed ({jstatus}: {jnote})")
        return

    # --- Share ---
    logger.info(f"{tag} → share {post.url}")
    group_dict = {"fb_group_id": grp.fb_group_id, "name": grp.name, "url": grp.url}
    result = await share_to_group(acc, post.url, group_dict, shared=sb)

    # --- Xác minh thật: toast "Đã chia sẻ lên nhóm" vẫn hiện cả khi bài chỉ vào hàng chờ duyệt ---
    verified_status = None
    if result.get("status") in ("shared", "shared_no_link", "shared_unconfirmed"):
        verdict, vnote, post_url = await check_share_status(acc, grp.fb_group_id, f"w{share.id}", shared=sb)
        logger.info(f"{tag} → xác minh: {verdict} ({vnote})")
        record_verify(share, verdict, None, _now())         # verified_at / verify_attempts
        verified_status = VERDICT_TO_STATUS.get(verdict)   # not_found/error -> None: giữ kết quả cũ
        if post_url and not group_post_url(result.get("share_url")):
            result = {**result, "share_url": post_url}     # link lấy lúc share không phải link bài -> dùng link tìm được
        if verdict == "checkpoint":
            result = {**result, "success": False, "status": "account_checkpoint", "error": vnote}
    if verified_status:
        result = {**result, "success": True, "status": verified_status}

    now = _now()
    if result.get("success"):
        share.status = result.get("status") or "shared"
        share.share_url = result.get("share_url")
        share.shared_at = now
        share.error_message = result.get("error")
        acc.last_share_at = now
        acc.last_action_at = now              # mốc nghỉ chung (plan 3.2)
        acc.last_used_at = now
        acc.daily_share_count = (acc.daily_share_count or 0) + 1
        grp.last_share_at = now
        grp.total_shares = (grp.total_shares or 0) + 1
        record_share_outcome(grp, "running", share.status)   # cần duyệt / bị từ chối → đánh dấu group
        logger.info(f"{tag} → {share.status} {share.share_url or ''}")
    elif result.get("status") == "error" and is_network_error(result.get("error")):
        _handle_network_error(share, result.get("error"), "share", tag)   # không cộng grp.fail_count
    elif result.get("status") in ACCOUNT_BLOCKED_STATUSES:
        share.status = result["status"]
        _mark_account_blocked(acc, share, result.get("error"), tag)
    else:
        share.status = result.get("status") or "failed"
        share.error_message = result.get("error")
        grp.fail_count = (grp.fail_count or 0) + 1
        acc.last_used_at = now
        logger.warning(f"{tag} → {share.status} ({share.error_message})")
    db.commit()


async def worker_loop(name: str | None = None, stop_when_idle: bool = False,
                      post_id: int | None = None) -> None:
    name = name or f"worker-{os.getpid()}"
    logger.info(f"🚀 {name} khởi động (stop_when_idle={stop_when_idle}, post_id={post_id})")
    while True:
        db = SessionLocal()
        try:
            n = recover_stale(db)
            if n:
                logger.warning(f"[{name}] trả {n} job treo về pending")
            n = active_hours.push_to_morning(db, Share)      # plan 3.3: đêm -> việc đến hạn dời sang sáng
            if n:
                logger.info(f"[{name}] ngoài giờ hoạt động ({active_hours.describe()}) — dời {n} share sang "
                            f"{active_hours.next_start().astimezone(active_hours.VN_TZ):%H:%M %d/%m}")

            share = claim_job(db, post_id)
            if share is None:
                if stop_when_idle and not has_unfinished(db, post_id):
                    logger.info(f"🛑 {name}: hết việc, thoát")
                    return
                if stop_when_idle and not active_hours.is_active():   # --once lúc đêm: đừng treo tới sáng
                    logger.info(f"🛑 {name}: ngoài giờ hoạt động ({active_hours.describe()}), việc còn lại chạy "
                                f"từ {active_hours.next_start().astimezone(active_hours.VN_TZ):%H:%M %d/%m} — thoát")
                    return
                db.close()
                await asyncio.sleep(POLL_SECONDS)
                continue

            try:
                await process_job(db, share, name)
            except Exception as e:
                logger.exception(f"[{name}] share#{share.id} lỗi")
                db.rollback()
                db.execute(update(Share).where(Share.id == share.id).values(
                    status="error", error_message=redact(str(e))[:250]))
                db.commit()
        finally:
            db.close()


def main():
    setup_file_log("share")                       # plan R12: log theo ngày ra file
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="thoát khi hết việc")
    parser.add_argument("--name", default=None)
    parser.add_argument("--post-id", type=int, default=None)
    args = parser.parse_args()
    try:
        asyncio.run(worker_loop(args.name, stop_when_idle=args.once, post_id=args.post_id))
    except KeyboardInterrupt:
        logger.info("🛑 Worker dừng")


if __name__ == "__main__":
    main()
