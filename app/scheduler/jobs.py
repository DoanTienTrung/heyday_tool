"""
Scheduler chạy nền 24/7 — Phase 1: check bài mới từ page HeyDay.

Chạy:
    python -m app.scheduler.jobs

Logic:
- Mỗi 5 phút: dispatch_job (share, cần AUTO_DISPATCH) và comment_job (comment, cần AUTO_COMMENT)
- Khởi động → chạy check 1 lần ngay
- Sau đó lặp lại mỗi CHECK_POST_INTERVAL_MINUTES phút
- Mỗi lần: gọi Graph API, so với DB, insert bài mới vào bảng posts
- Bài đã có (theo fb_post_id) → skip
"""
import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
from loguru import logger

load_dotenv()

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.config import get_settings
from app.db.session import SessionLocal
from app.db.models import Post
from app.browser.fb_scrape_api import scrape_page_posts_api
from app.scheduler.dispatcher import dispatch_new_posts, finalize_posts
from app.scheduler.comment_dispatcher import dispatch_new_comment_posts, finalize_comment_posts
from app.scheduler.group_post_finder import import_own_shares


def _parse_fb_time(v) -> datetime | None:
    """Graph API created_time: '2026-12-20T10:00:00+0000'."""
    if not v:
        return None
    try:
        return datetime.strptime(v, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None


async def check_page_heyday_once() -> dict:
    """
    Chạy 1 lần: scrape page HeyDay, insert bài mới vào DB.
    Trả về {"new": N, "existing": M, "error": str|None}
    """
    settings = get_settings()
    token = os.getenv("FB_PAGE_ACCESS_TOKEN", "").strip()
    page_id = os.getenv("FB_PAGE_ID", "").strip()

    if not token or not page_id:
        logger.error("Thiếu FB_PAGE_ACCESS_TOKEN hoặc FB_PAGE_ID trong .env")
        return {"new": 0, "existing": 0, "error": "missing_env"}

    result = await scrape_page_posts_api(token, page_id, max_posts=10)
    if "error" in result:
        logger.error(f"Scrape fail: {result['error']}")
        return {"new": 0, "existing": 0, "error": result["error"]}

    posts = result["posts"]
    logger.info(f"📥 Scrape được {len(posts)} bài từ page")

    new_count = 0
    existing_count = 0

    db = SessionLocal()
    try:
        for p in posts:
            fb_post_id = p.get("fb_post_id")
            if not fb_post_id:
                continue

            published_at = _parse_fb_time(p.get("created_time"))
            existing = db.query(Post).filter(Post.fb_post_id == fb_post_id).first()
            if existing:
                existing_count += 1
                if existing.published_at is None and published_at:
                    existing.published_at = published_at      # điền bổ sung cho bài cũ
                continue

            # Bài mới → insert
            post = Post(
                source="heyday_page",
                fb_post_id=fb_post_id,
                url=p["url"],
                content=p.get("text", "")[:2000],
                media_urls=None,  # phase sau có thể lưu attachments
                status="new",
                detected_at=datetime.now(timezone.utc),
                published_at=published_at,
            )
            db.add(post)
            new_count += 1
            logger.info(f"  🆕 Bài mới: {fb_post_id} | {p['url']}")

        db.commit()
        logger.info(f"✅ Xong: {new_count} bài mới | {existing_count} đã có | {len(posts) - new_count - existing_count} bỏ qua")
    finally:
        db.close()

    return {"new": new_count, "existing": existing_count, "error": None}


async def dispatch_job() -> dict:
    """
    Đóng các bài đã xong. Chỉ tự chia bài mới khi AUTO_DISPATCH=true;
    mặc định False -> bài mới chờ người bấm "Share" trên giao diện.
    """
    db = SessionLocal()
    try:
        dispatched = dispatch_new_posts(db) if get_settings().AUTO_DISPATCH else 0
        finalized = finalize_posts(db)
        if dispatched or finalized:
            logger.info(f"📬 Dispatch: {dispatched} bài mới được chia | {finalized} bài hoàn tất")
        return {"dispatched": dispatched, "finalized": finalized}
    finally:
        db.close()


def _comment_job_sync() -> dict:
    db = SessionLocal()
    try:
        imported = dispatched = 0
        if get_settings().AUTO_COMMENT:
            # bài acc mình đã share vào group -> bài group_post để comment (chỉ đọc DB, không mở Facebook)
            try:
                imported = len(import_own_shares(db))
            except Exception as e:               # lỗi lấy bài không chặn việc xếp comment
                db.rollback()
                logger.error(f"Lấy bài từ share lỗi — {type(e).__name__}: {str(e)[:150]}")
            dispatched = dispatch_new_comment_posts(db)
        finalized = finalize_comment_posts(db)
        if imported or dispatched or finalized:
            logger.info(f"💬 Comment: {imported} bài lấy từ share | {dispatched} bài được xếp comment | "
                        f"{finalized} bài comment xong")
        return {"imported": imported, "dispatched": dispatched, "finalized": finalized}
    finally:
        db.close()


async def comment_job() -> dict:
    """
    Đóng các bài đã comment xong (comment_status dispatched -> done).
    Chỉ tự xếp comment cho bài mới khi AUTO_COMMENT=true (mặc định False).
    Chạy trong thread riêng vì sinh nội dung comment gọi AI (httpx đồng bộ, có thể mất vài giây).
    """
    return await asyncio.to_thread(_comment_job_sync)


async def _run_scheduler():
    settings = get_settings()
    interval_min = settings.CHECK_POST_INTERVAL_MINUTES
    logger.info(f"🚀 Scheduler khởi động — kiểm tra page mỗi {interval_min} phút")

    # Chạy 1 lần ngay khi khởi động
    logger.info("=== Lần chạy đầu tiên ===")
    await check_page_heyday_once()

    scheduler = AsyncIOScheduler(timezone="Asia/Ho_Chi_Minh")
    scheduler.add_job(
        check_page_heyday_once,
        trigger=IntervalTrigger(minutes=interval_min),
        id="check_page_heyday",
        name="Check page HeyDay bài mới",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        dispatch_job,
        trigger=IntervalTrigger(minutes=5),
        id="dispatch_shares",
        name="Chia bài mới cho share worker",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        comment_job,
        trigger=IntervalTrigger(minutes=5),
        id="dispatch_comments",
        name="Xếp comment cho bài mới + đóng bài comment xong",
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()

    logger.info(f"⏰ Scheduler đang chạy — chờ {interval_min} phút đến lần tiếp theo...")
    try:
        while True:
            await asyncio.sleep(3600)  # giữ process sống
    except (KeyboardInterrupt, SystemExit):
        logger.info("🛑 Scheduler dừng")
        scheduler.shutdown()


if __name__ == "__main__":
    from app.logfile import setup_file_log
    setup_file_log("scheduler")                   # plan R12: log theo ngày ra file
    try:
        asyncio.run(_run_scheduler())
    except KeyboardInterrupt:
        logger.info("🛑 Dừng scheduler")