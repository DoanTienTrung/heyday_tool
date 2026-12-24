"""
Verify worker: xử lý yêu cầu kiểm tra lại từ giao diện (bảng settings, xem app/workers/verify_requests.py).

  key='verify_req:<post_id>'  kiểm tra từng Share còn chờ duyệt của bài (acc đã share mở lại group)
  key='verify_cmt:<post_id>'  kiểm tra comment của acc trên bài bằng 1 acc khác (acc xem, Task 2 — G2/G3)
Worker nhặt dòng 'requested' -> 'running' -> kiểm tra -> 'done' (kèm số liệu) hoặc 'error'.

Chạy:
    python -m app.workers.verify_worker            # chạy mãi (docker: worker-verify)
    python -m app.workers.verify_worker --once     # thoát khi hết yêu cầu
"""
import argparse
import asyncio
from datetime import datetime, timezone
import sys
from pathlib import Path

from sqlalchemy import or_

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from loguru import logger

from app.db.models import Account, Group, Post, Setting, Share
from app.redact import redact
from app.db.session import SessionLocal
from app.browser.fb_verify import check_share_status, record_verify, FINAL_VERDICTS
from app.browser.session_gate import AccountBusy
from app.scheduler.dispatcher import record_share_outcome
from app.strategies.comment_verify import verify_post_with_viewer
from app.workers.verify_requests import CMT_PREFIX, KEY_PREFIX, now_iso as _now_iso

CHECK_STATUSES = ("pending_approval", "shared_unconfirmed", "shared_no_link")
POLL_SECONDS = 15
DELAY_BETWEEN_SECONDS = 8


def _claim(db) -> Setting | None:
    rows = (db.query(Setting).filter(or_(Setting.key.like(f"{KEY_PREFIX}%"), Setting.key.like(f"{CMT_PREFIX}%")))
            .order_by(Setting.key).with_for_update(skip_locked=True).all())
    for r in rows:
        if (r.value or {}).get("status") == "requested":
            r.value = {**r.value, "status": "running", "started_at": _now_iso()}
            db.commit()
            return r
    db.rollback()
    return None


async def _process(db, req: Setting) -> None:
    post_id = int(req.key[len(KEY_PREFIX):])
    shares = (db.query(Share)
              .filter(Share.post_id == post_id, Share.status.in_(CHECK_STATUSES))
              .order_by(Share.id).all())
    logger.info(f"🔎 verify post {post_id}: {len(shares)} share cần kiểm tra")
    counts: dict[str, int] = {}
    for i, sh in enumerate(shares):
        acc, grp = db.get(Account, sh.account_id), db.get(Group, sh.group_id)
        verdict, note, post_url = await check_share_status(acc, grp.fb_group_id, str(sh.id))
        counts[verdict] = counts.get(verdict, 0) + 1
        record_verify(sh, verdict, post_url, datetime.now(timezone.utc))
        db.commit()
        if verdict in FINAL_VERDICTS:
            old, sh.status = sh.status, ("shared" if verdict == "posted" else verdict)
            sh.error_message = f"verify: {note}"
            record_share_outcome(grp, old, sh.status)   # từ chối/gỡ → group.fail_count += 1
            db.commit()
        elif verdict == "checkpoint":                    # FB chặn acc: không kết luận gì về bài, khoá acc
            acc.status = "checkpoint"
            db.commit()
            logger.warning(f"  acc {acc.fb_uid} → checkpoint ({note})")
        logger.info(f"  share#{sh.id} → {verdict}")
        if i < len(shares) - 1:
            await asyncio.sleep(DELAY_BETWEEN_SECONDS)
    req.value = {**req.value, "status": "done", "finished_at": _now_iso(), "counts": counts}
    db.commit()


async def _process_comments(db, req: Setting, check=None) -> None:
    """verify_cmt:<post_id> — 1 acc xem mở link từng comment của acc trên bài. check: test thay bằng hàm giả."""
    post = db.get(Post, int(req.key[len(CMT_PREFIX):]))
    if post is None:
        out = {"viewer": None, "note": "không còn bài này", "counts": {}}
    else:
        logger.info(f"🔎 verify comment post {post.id}: kiểm tra bằng acc xem")
        out = await verify_post_with_viewer(db, post, check=check)
        logger.info(f"  post {post.id}: {out['note']} | {out['counts']}")
    req.value = {**req.value, "status": "done", "finished_at": _now_iso(), "counts": out["counts"],
                 "viewer": out["viewer"], "note": out["note"]}
    db.commit()


GATE_BUSY_MSG = ("Acc đang được mở ở chỗ khác (worker đang share/comment hoặc đang mở tay) — "
                 "đợi phiên đó xong rồi bấm kiểm tra lại")


async def worker_loop(stop_when_idle: bool = False) -> None:
    logger.info("🚀 verify_worker khởi động")
    while True:
        db = SessionLocal()
        try:
            req = _claim(db)
            if req is None:
                if stop_when_idle:
                    return
                db.close()
                await asyncio.sleep(POLL_SECONDS)
                continue
            try:
                await (_process_comments(db, req) if req.key.startswith(CMT_PREFIX) else _process(db, req))
            except AccountBusy as e:
                # R1/R2: kiểm tra do người bấm -> báo dễ hiểu để bấm lại (không dời lịch: người đang chờ kết quả)
                logger.warning(f"verify: {e}")
                db.rollback()
                req.value = {**(req.value or {}), "status": "error", "error": GATE_BUSY_MSG}
                db.commit()
            except Exception as e:
                logger.exception("verify lỗi")
                db.rollback()
                req.value = {**(req.value or {}), "status": "error", "error": redact(str(e))[:200]}
                db.commit()
        finally:
            db.close()


def main():
    from app.logfile import setup_file_log
    setup_file_log("verify")                      # plan R12: log theo ngày ra file
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    try:
        asyncio.run(worker_loop(args.once))
    except KeyboardInterrupt:
        logger.info("🛑 verify_worker dừng")


if __name__ == "__main__":
    main()
