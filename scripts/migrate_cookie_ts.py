"""Thêm cột accounts.cookies_saved_at (plan 0.2 — chọn cookie mới hơn giữa DB và file).
Chạy lại nhiều lần vẫn an toàn. Dữ liệu cũ để trống: pick_cookies coi DB chưa có mốc là cũ hơn file.

    python scripts/migrate_cookie_ts.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text
from app.db.session import engine


def main():
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS cookies_saved_at timestamptz"))
        rows = conn.execute(text(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name='accounts' AND column_name='cookies_saved_at'"
        )).fetchall()
    print("✅ Cột:", rows)


if __name__ == "__main__":
    main()
