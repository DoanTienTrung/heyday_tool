"""Tạo các bảng trong DB từ SQLAlchemy models."""
import sys
from pathlib import Path

# Đảm bảo import được module app/ khi chạy từ bất kỳ thư mục nào
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings
from app.db.session import engine, safe_url
from app.db.models import Base


def main():
    settings = get_settings()
    print(f"🔌 Kết nối: {safe_url(settings.DATABASE_URL)}")      # không in mật khẩu DB
    print("📐 Đang tạo bảng...")
    Base.metadata.create_all(bind=engine)
    print("✅ Tạo bảng xong")


if __name__ == "__main__":
    main()