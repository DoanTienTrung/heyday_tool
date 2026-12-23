"""
Test Đợt 2: dispatcher + worker tự động share.

1 bài (dòng đầu test/post_urls.txt) → dispatcher chọn N group + N acc → M worker chạy song song
→ in bảng kết quả. PASS nếu số share OK >= --min-ok (mặc định 5 trên 10 group).
OK = shared | shared_no_link | pending_approval.

Usage:
    python scripts/test_dispatch_share.py                     # 10 group, 2 worker, delay 0.5 phút
    python scripts/test_dispatch_share.py --dispatch-only     # chỉ tạo Share pending, không chạy worker
    python scripts/test_dispatch_share.py --groups 1 --workers 1
"""
import argparse
import asyncio
import csv
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="INFO")

from app.db.session import SessionLocal
from app.db.models import Account, Group, Post, Share
from app.scheduler.dispatcher import dispatch_post
from app.workers.share_worker import worker_loop, OK_STATUSES

INPUT_FILE = Path("test/post_urls.txt")
OUTPUT_FILE = Path("test/dispatch_share_results.csv")


def get_or_create_post(db, post_url: str) -> Post:
    existing = db.query(Post).filter(Post.url == post_url).first()
    if existing:
        return existing
    fb_post_id = hashlib.md5(post_url.encode()).hexdigest()[:16]
    post = Post(source="heyday_page", fb_post_id=fb_post_id, url=post_url, status="new")
    db.add(post)
    db.commit()
    return post


def report(post_id: int, min_ok: int) -> bool:
    db = SessionLocal()
    try:
        rows = (
            db.query(Share, Account.fb_uid, Group.name)
            .join(Account, Account.id == Share.account_id)
            .join(Group, Group.id == Share.group_id)
            .filter(Share.post_id == post_id)
            .order_by(Share.id)
            .all()
        )
        out = []
        print("\n" + "=" * 78)
        for sh, uid, gname in rows:
            out.append({
                "share_id": sh.id, "uid": uid, "group": gname, "status": sh.status,
                "join_status": sh.join_status, "share_url": sh.share_url, "error": sh.error_message,
            })
            mark = "✅" if sh.status in OK_STATUSES else "❌"
            print(f"{mark} #{sh.id:<4} {uid}  {gname[:32]:32}  {sh.status:18} {sh.share_url or (sh.error_message or '')[:60]}")

        OUTPUT_FILE.parent.mkdir(exist_ok=True, parents=True)
        with OUTPUT_FILE.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["share_id", "uid", "group", "status", "join_status", "share_url", "error"])
            w.writeheader()
            w.writerows(out)

        ok = sum(1 for sh, _, _ in rows if sh.status in OK_STATUSES)
        stats = {}
        for sh, _, _ in rows:
            stats[sh.status] = stats.get(sh.status, 0) + 1
        print("-" * 78)
        for k, v in sorted(stats.items()):
            print(f"  {k:22s}: {v}")
        print(f"\n📊 OK = {ok}/{len(rows)}  (cần >= {min_ok})")
        print(f"💾 {OUTPUT_FILE}")
        passed = ok >= min_ok
        print("🎉 PASS" if passed else "💥 FAIL")
        return passed
    finally:
        db.close()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--groups", type=int, default=10)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--delay", type=float, default=0.5, help="phút giữa 2 share (test: 0.5)")
    parser.add_argument("--min-ok", type=int, default=5)
    parser.add_argument("--dispatch-only", action="store_true")
    args = parser.parse_args()

    urls = [l.strip() for l in INPUT_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    if not urls:
        print(f"❌ {INPUT_FILE} rỗng")
        return

    db = SessionLocal()
    try:
        post = get_or_create_post(db, urls[0])
        print(f"📝 Post #{post.id}: {post.url}")
        created = dispatch_post(db, post, n_groups=args.groups, delay_min=args.delay, jitter_min=0)
        print(f"📌 Dispatcher tạo {len(created)} share pending")
        post_id = post.id
    finally:
        db.close()

    if args.dispatch_only or not created:
        return

    await asyncio.gather(*[
        worker_loop(f"w{i + 1}", stop_when_idle=True, post_id=post_id)
        for i in range(args.workers)
    ])
    passed = report(post_id, args.min_ok)
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    asyncio.run(main())
