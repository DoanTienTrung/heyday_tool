"""Test scrape page HeyDay qua Graph API."""
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
from loguru import logger

logger.remove()
logger.add(sys.stderr, level="DEBUG")

load_dotenv()

from app.browser.fb_scrape_api import resolve_page_id, scrape_page_posts_api


async def main():
    token = os.getenv("FB_PAGE_ACCESS_TOKEN", "").strip()
    if not token:
        print("❌ Thiếu FB_PAGE_ACCESS_TOKEN trong .env")
        return

    page_id = os.getenv("FB_PAGE_ID", "").strip()

    # Nếu chưa có FB_PAGE_ID → resolve từ token
    if not page_id:
        print("🔍 Resolve page_id từ token...")
        info = await resolve_page_id(token, vanity="heybayfanpage")
        if "error" in info:
            print(f"❌ {info['error']}")
            return
        page_id = info["page_id"]
        print(f"✅ Page: {info.get('name')} (id={page_id})")
        print(f"   → Thêm vào .env: FB_PAGE_ID={page_id}\n")

    print(f"📄 Scrape {page_id} qua Graph API...\n")
    result = await scrape_page_posts_api(token, page_id, max_posts=10)

    if "error" in result:
        print(f"❌ Lỗi: {result['error']}")
        return

    posts = result["posts"]
    print(f"📋 Tìm thấy {len(posts)} bài:\n")
    for i, p in enumerate(posts, 1):
        print(f"[{i}] {p['url']}")
        print(f"    Reel: {p['is_reel']} | Media: {p['has_media']} | Created: {p['created_time']}")
        print(f"    Text: {p['text'][:120]}...")
        print()


if __name__ == "__main__":
    asyncio.run(main())