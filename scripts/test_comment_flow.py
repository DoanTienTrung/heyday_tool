"""
Phase F — chạy THẬT cả luồng comment cho 1 bài: dispatcher xếp N comment → comment_worker đăng → in kết quả.

    python scripts/test_comment_flow.py --post-id 44 --n 1            # xem trước: sẽ xếp những comment nào (KHÔNG ghi DB, không đăng)
    python scripts/test_comment_flow.py --post-id 44 --n 1 --apply    # xếp thật + worker đăng thật

Bài Page: comment đầu do Page đăng qua API, còn lại do acc đăng bằng trình duyệt (n=1 → chỉ 1 comment API).
--delay: phút giữa 2 comment khi test (mặc định 0.2 phút cho comment đầu; comment acc nên để >= 1).
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="INFO", format="  log: {message}")

from app.ai.comment_gen import render_for_display
from app.db.models import Account, Comment, Post
from app.db.session import SessionLocal
from app.scheduler import comment_dispatcher as cd
from app.workers.comment_worker import worker_loop


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--post-id", type=int, required=True)
    ap.add_argument("--n", type=int, default=1)
    ap.add_argument("--delay", type=float, default=0.2, help="phút giữa 2 comment")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    db = SessionLocal()
    if not args.apply:
        db.commit = db.flush          # xem trước: không ghi gì
    try:
        post = db.get(Post, args.post_id)
        if not post:
            print(f"❌ Không có bài #{args.post_id}")
            return
        busy = db.query(Comment.id).filter(Comment.post_id == post.id,
                                           Comment.status.in_(("pending", "running"))).count()
        if busy:
            print(f"❌ Bài #{post.id} đang có {busy} comment chờ chạy — chạy worker cho xong trước")
            return
        print(f"Bài #{post.id} ({post.source}) comment_status={post.comment_status}\n  {post.url}")
        created = cd.dispatch_comments(db, post, n=args.n, delay_min=args.delay, jitter_min=0)
        if not created:
            print("❌ Không xếp được comment nào (hết acc phù hợp?)")
            return
        print(f"\nXếp {len(created)} comment:")
        for c in created:
            acc = db.get(Account, c.account_id) if c.account_id else None
            who = "Page (API)" if acc is None else f"acc#{acc.id} {acc.display_name or acc.fb_uid} (trình duyệt)"
            print(f"  #{c.id} {who}: {render_for_display(c.content)}")
        if not args.apply:
            print("\n🧪 XEM TRƯỚC — chưa ghi DB, chưa đăng. Thêm --apply để chạy thật.")
            return
        ids = [c.id for c in created]
    finally:
        if not args.apply:
            db.rollback()
        db.close()

    print("\nWorker đang chạy (thoát khi xong các comment của bài)...")
    asyncio.run(worker_loop("test-flow", stop_when_idle=True, post_id=args.post_id))

    db = SessionLocal()
    try:
        print("\nKết quả:")
        ok = 0
        for c in db.query(Comment).filter(Comment.id.in_(ids)).order_by(Comment.id):
            good = c.status == "posted" and c.tag_succeeded
            ok += good
            print(f"  {'✅' if good else '❌'} comments#{c.id} {c.strategy} acc={c.account_id} status={c.status} "
                  f"tag_succeeded={c.tag_succeeded}\n     {c.comment_url or ''} {c.error_message or ''}")
        cd.finalize_comment_posts(db)
        print(f"\n{ok}/{len(ids)} comment đăng được + có tag | bài comment_status={db.get(Post, args.post_id).comment_status}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
