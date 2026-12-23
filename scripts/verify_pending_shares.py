"""
Kiểm tra lại các Share (mặc định 'shared_unconfirmed'): bài đang chờ duyệt / đã đăng / bị từ chối / bị gỡ?
CHỈ ĐỌC trên Facebook. Logic nằm ở app/browser/fb_verify.py (dùng chung với verify_worker).

Mặc định chỉ in kết quả (dry-run). Thêm --apply để cập nhật status trong DB.

Usage:
    python scripts/verify_pending_shares.py --post-id 31
    python scripts/verify_pending_shares.py --post-id 31 --status pending_approval --apply
"""
import argparse
import asyncio
from datetime import datetime, timezone
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="WARNING")

from app.db.session import SessionLocal
from app.db.models import Account, Group, Share
from app.browser.fb_verify import check_share_status, record_verify, FINAL_VERDICTS
from app.scheduler.dispatcher import record_share_outcome

DELAY_SECONDS = 8


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--post-id", type=int, required=True)
    ap.add_argument("--status", default="shared_unconfirmed")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    db = SessionLocal()
    try:
        shares = (db.query(Share)
                  .filter(Share.post_id == args.post_id, Share.status == args.status)
                  .order_by(Share.id).all())
        print(f"🔎 {len(shares)} share '{args.status}' của post {args.post_id}"
              f" ({'APPLY' if args.apply else 'dry-run'})\n")
        counts = {}
        for i, sh in enumerate(shares, 1):
            acc, grp = db.get(Account, sh.account_id), db.get(Group, sh.group_id)
            print(f"[{i}/{len(shares)}] share#{sh.id} acc={acc.fb_uid} group='{grp.name[:40]}' ...", end=" ", flush=True)
            verdict, note, post_url = await check_share_status(acc, grp.fb_group_id, str(sh.id))
            counts[verdict] = counts.get(verdict, 0) + 1
            print(f"{verdict} — {note}" + (f" | {post_url}" if post_url else ""))
            if args.apply:
                record_verify(sh, verdict, post_url, datetime.now(timezone.utc))
                db.commit()
            if args.apply and verdict in FINAL_VERDICTS:
                old, sh.status = sh.status, ("shared" if verdict == "posted" else verdict)
                record_share_outcome(grp, old, sh.status)   # từ chối/gỡ → group.fail_count += 1
                sh.share_url = sh.share_url or f"https://www.facebook.com/groups/{grp.fb_group_id}"
                sh.error_message = f"verify: {note}"
                db.commit()
            elif args.apply and verdict == "checkpoint":
                acc.status = "checkpoint"
                db.commit()
                print(f"   ⛔ acc {acc.fb_uid} → checkpoint")
            if i < len(shares):
                await asyncio.sleep(DELAY_SECONDS)
        print("\n📊", counts)
    finally:
        db.close()


if __name__ == "__main__":
    asyncio.run(main())
