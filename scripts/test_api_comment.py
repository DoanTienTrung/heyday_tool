"""
C3 — Comment THẬT lên 1 bài của Page bằng token Page (strategy API), ghi kết quả vào bảng comments.

    python scripts/test_api_comment.py --post-id 45            # dry-run: chỉ in nội dung sẽ gửi, KHÔNG ghi DB
    python scripts/test_api_comment.py --post-id 45 --apply    # đăng thật + ghi DB

Nội dung lấy từ kho AI của bài (B3: comment_cache.pick_comments). Comment đứng tên PAGE.
Xoá comment test (nếu cần):  python scripts/test_api_comment.py --delete <comment_id>
"""
import argparse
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
from app.db.models import Comment, Post
from app.db.session import SessionLocal
from app.strategies import api_comment as ac


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--post-id", type=int)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--delete", help="xoá 1 comment theo comment_id (Graph API)")
    args = ap.parse_args()

    if args.delete:
        print(ac._graph("DELETE", args.delete))
        return
    if not args.post_id:
        ap.error("cần --post-id")

    s = get_settings()
    db = SessionLocal()
    if not args.apply:
        db.commit = db.flush          # dry-run: không ghi gì
    try:
        post = db.get(Post, args.post_id)
        if not post or post.source != "heyday_page":
            print(f"❌ Bài #{args.post_id} không có hoặc không phải bài của Page (API chỉ comment được bài Page)")
            return
        print(f"Bài #{post.id} {post.fb_post_id}\n  {post.url}\n  {(post.content or '')[:120]!r}")
        text = pick_comments(db, post, 1, voice="page")[0]   # comment đứng tên Page -> giọng Page
        print(f"Comment (xem trước): {render_for_display(text)}")
        print(f"Gửi lên API         : {ac.build_message(text)}")
        if not args.apply:
            print("\n🧪 DRY-RUN — chưa đăng, chưa ghi DB. Thêm --apply để đăng thật.")
            return

        row = Comment(post_id=post.id, account_id=None, strategy="api", content=text,
                      tag_page_id=s.TAG_PAGE_ID, status="running",
                      scheduled_at=datetime.now(timezone.utc), claimed_at=datetime.now(timezone.utc))
        db.add(row)
        db.commit()                   # lưu kho AI + bản ghi trước khi gọi Facebook

        res = ac.post_comment_api(post.fb_post_id, text)
        row.status = res.status
        row.comment_id = res.comment_id
        row.comment_url = res.comment_url
        row.tag_succeeded = res.tag_succeeded
        row.error_message = res.error or (None if res.tag_succeeded else res.tag_detail)
        if res.success:
            row.posted_at = datetime.now(timezone.utc)
        db.commit()

        print(f"\n{'✅' if res.success else '❌'} status={res.status} | tag_succeeded={res.tag_succeeded} ({res.tag_detail})")
        print(f"   comment_id={res.comment_id}\n   comment_url={res.comment_url}")
        if res.error:
            print(f"   error={res.error}")
        print(f"   DB: comments#{row.id} strategy={row.strategy} status={row.status} tag_succeeded={row.tag_succeeded}")
    finally:
        if not args.apply:
            db.rollback()
        db.close()


if __name__ == "__main__":
    main()
