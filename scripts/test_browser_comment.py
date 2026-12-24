"""
D4 — 1 acc comment THẬT lên 1 bài bằng trình duyệt (strategy browser), có tag @Page, ghi kết quả vào bảng comments.

    python scripts/test_browser_comment.py --post-id 45 --account-id 10            # dry-run: mở bài, gõ thử + tag rồi XOÁ, KHÔNG đăng, KHÔNG ghi DB
    python scripts/test_browser_comment.py --post-id 45 --account-id 10 --apply    # đăng thật + ghi DB

Nội dung lấy từ kho AI của bài (comment_cache.pick_comments), bỏ qua câu đã dùng.
Ảnh chụp từng bước: test/debug/comment_*_<fb_uid>.png
"""
import argparse
import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="INFO", format="  log: {message}")

from app.ai.comment_cache import pick_comments
from app.ai.comment_gen import render_for_display
from app.config import get_settings
from app.db.models import Account, Comment, Post, Share
from app.db.session import SessionLocal
from app.strategies.browser_comment import comment_with_browser


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--post-id", type=int, required=True)
    ap.add_argument("--account-id", type=int, required=True)
    ap.add_argument("--apply", action="store_true", help="đăng thật + ghi DB")
    args = ap.parse_args()

    s = get_settings()
    db = SessionLocal()
    if not args.apply:
        db.commit = db.flush          # dry-run: không ghi gì
    try:
        post = db.get(Post, args.post_id)
        acc = db.get(Account, args.account_id)
        if not post or not post.url:
            print(f"❌ Không có bài #{args.post_id} (hoặc bài thiếu URL)")
            return
        if not acc:
            print(f"❌ Không có acc #{args.account_id}")
            return
        if acc.status != "active":
            print(f"❌ Acc #{acc.id} {acc.fb_uid} đang '{acc.status}' — chọn acc active")
            return
        busy = db.query(Share).filter(Share.account_id == acc.id, Share.status == "running").first()
        if busy:
            print(f"❌ Acc #{acc.id} đang chạy share #{busy.id} (run_all) — đợi xong rồi chạy lại")
            return
        done = db.query(Comment).filter(Comment.post_id == post.id, Comment.account_id == acc.id,
                                        Comment.status == "posted").first()
        if done:
            print(f"⚠️  Acc #{acc.id} đã comment bài này rồi (comments#{done.id}) — nên chọn acc khác")
            if args.apply:
                return

        print(f"Bài #{post.id} ({post.source})\n  {post.url}\n  {(post.content or '')[:120]!r}")
        print(f"Acc #{acc.id} {acc.fb_uid} {acc.display_name or ''}")
        text = pick_comments(db, post, 1)[0]
        print(f"Comment (xem trước): {render_for_display(text)}")
        print(f"Tag Page           : {s.TAG_PAGE_NAME}")

        row = None
        if args.apply:
            row = Comment(post_id=post.id, account_id=acc.id, strategy="browser", content=text,
                          tag_page_id=s.TAG_PAGE_ID, status="running",
                          scheduled_at=datetime.now(timezone.utc), claimed_at=datetime.now(timezone.utc))
            db.add(row)
            db.commit()               # lưu kho AI + bản ghi trước khi mở Facebook

        print("\nĐang mở trình duyệt..." + ("" if args.apply else " (DRY-RUN: gõ thử rồi xoá)"))
        res = asyncio.run(comment_with_browser(acc, post.url, text, dry_run=not args.apply))

        print(f"\n{'✅' if res.status in ('posted', 'dry_run') else '❌'} status={res.status} | tag_succeeded={res.tag_succeeded}")
        print(f"   tag_detail={res.tag_detail}")
        if res.error:
            print(f"   error={res.error}")
        if not args.apply:
            print("\n🧪 DRY-RUN — chưa đăng, chưa ghi DB. Xem ảnh test/debug/comment_*_"
                  f"{acc.fb_uid}.png. Ổn thì thêm --apply để đăng thật.")
            return

        now = datetime.now(timezone.utc)
        row.status = res.status
        row.comment_id = res.comment_id
        row.comment_url = res.comment_url
        row.tag_succeeded = res.tag_succeeded
        row.error_message = res.error or (None if res.tag_succeeded else res.tag_detail)
        if res.success:
            row.posted_at = now
            acc.last_comment_at = now
            acc.last_action_at = now
            acc.last_used_at = now
            acc.daily_comment_count = (acc.daily_comment_count or 0) + 1
        elif res.status in ("account_checkpoint", "not_logged_in"):
            acc.status = "checkpoint"
        db.commit()

        print(f"   comment_id={res.comment_id}\n   comment_url={res.comment_url}")
        print(f"   DB: comments#{row.id} strategy={row.strategy} status={row.status} "
              f"tag_succeeded={row.tag_succeeded} | acc daily_comment_count={acc.daily_comment_count}"
              + (f" | acc -> {acc.status}" if acc.status != "active" else ""))
    finally:
        if not args.apply:
            db.rollback()
        db.close()


if __name__ == "__main__":
    main()
