"""
Test discovery group public từ 1 acc + 1 keyword.
    python scripts/test_discovery.py "du học Canada" [account_id]   # không ghi id = acc active đầu tiên
Insert group tìm được vào DB với status='candidate'.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger
logger.remove()
logger.add(sys.stderr, level="DEBUG")

from app.db.session import SessionLocal
from app.db.models import Account, Group
from app.browser.fb_discover_groups import discover_groups


async def main():
    keyword = sys.argv[1] if len(sys.argv) > 1 else "du học Canada"

    db = SessionLocal()
    try:
        acc = db.get(Account, int(sys.argv[2])) if len(sys.argv) > 2 else None
        if not acc:
            acc = db.query(Account).filter(Account.status == "active").order_by(Account.id).first()
        if not acc:
            print("❌ Không có acc active")
            return

        print(f"👤 Acc: {acc.fb_uid} ({acc.display_name})")
        print(f"🔍 Keyword: {keyword}\n")

        result = await discover_groups(acc, keyword, max_groups=20)
        if "error" in result:
            print(f"❌ Lỗi: {result['error']}")
            return

        groups = result["groups"]
        print(f"📋 Tìm được {len(groups)} group:\n")

        inserted = 0
        skipped = 0

        for i, g in enumerate(groups, 1):
            vis = "CÔNG KHAI" if g["is_public"] else ("RIÊNG TƯ" if g["is_private"] else "?")
            print(f"[{i}] {g['name']}")
            print(f"    URL: {g['url']}")
            print(f"    {vis} | ID: {'numeric' if g['is_numeric_id'] else 'vanity'}")
            if g['members_text']:
                print(f"    {g['members_text']}")

            existing = db.query(Group).filter(Group.fb_group_id == g["fb_group_id"]).first()
            if existing:
                print(f"    ⏭️  Đã có trong DB (status={existing.status})")
                skipped += 1
            else:
                group = Group(
                    fb_group_id=g["fb_group_id"],
                    name=g["name"],
                    url=g["url"],
                    status="candidate",
                    requires_approval=False,
                )
                db.add(group)
                inserted += 1
                print(f"    ✨ Insert (status=candidate)")
            print()

        db.commit()
        print("=" * 60)
        print(f"📊 Kết quả: {inserted} insert | {skipped} đã có | tổng DB: {db.query(Group).count()}")
        print("=" * 60)
    finally:
        db.close()


if __name__ == "__main__":
    asyncio.run(main())