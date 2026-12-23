"""Thêm cột mới cho DB có sẵn (chạy lại nhiều lần vẫn an toàn):
  shares.scheduled_at, shares.claimed_at, posts.published_at
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text
from app.db.session import engine


def main():
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE shares "
            "ADD COLUMN IF NOT EXISTS scheduled_at timestamptz, "
            "ADD COLUMN IF NOT EXISTS claimed_at timestamptz"
        ))
        conn.execute(text("ALTER TABLE posts ADD COLUMN IF NOT EXISTS published_at timestamptz"))
        rows = conn.execute(text(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name='shares' AND column_name IN ('scheduled_at','claimed_at')"
        )).fetchall()
        rows += conn.execute(text(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name='posts' AND column_name='published_at'"
        )).fetchall()
    print("✅ Cột mới:", rows)


if __name__ == "__main__":
    main()
