"""Test chạy check_page_heyday_once() 1 lần (không chạy cron)."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
from loguru import logger

logger.remove()
logger.add(sys.stderr, level="INFO")

load_dotenv()

from app.scheduler.jobs import check_page_heyday_once


async def main():
    print("🔍 Chạy check_page_heyday_once() lần đầu...\n")
    result = await check_page_heyday_once()
    print(f"\n📊 Kết quả: {result}")


if __name__ == "__main__":
    asyncio.run(main())