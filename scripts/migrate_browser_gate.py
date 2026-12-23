"""Thêm cột accounts.browser_gate_until (plan 3.1 — cổng giãn cách giữa 2 lần mở trình duyệt của cùng 1 acc).
Chạy lại nhiều lần vẫn an toàn. Dữ liệu cũ để trống = acc mở được ngay.

    python scripts/migrate_browser_gate.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text

SQL = "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS browser_gate_until timestamptz"


def apply(conn) -> list:
    conn.execute(text(SQL))
    return conn.execute(text(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_name='accounts' AND column_name='browser_gate_until'")).fetchall()


def main():
    from app.db.session import engine
    with engine.begin() as conn:
        rows = apply(conn)
    print("✅ Cột:", rows)


if __name__ == "__main__":
    main()
