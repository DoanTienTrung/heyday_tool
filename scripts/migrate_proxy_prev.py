"""Thêm cột accounts.proxy_prev_url + accounts.proxy_changed_at (plan 4.3 — đổi proxy trên dashboard, giữ proxy cũ
để quay lại). Không điền gì cho acc đang có: chưa đổi lần nào thì không có proxy cũ. Chạy lại không làm gì.

    python scripts/migrate_proxy_prev.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text

COLS = {"proxy_prev_url": "text", "proxy_changed_at": "timestamptz"}
EXISTS = ("SELECT 1 FROM information_schema.columns "
          "WHERE table_name='accounts' AND column_name=:c")


def apply(conn) -> list:
    """Trả danh sách cột vừa thêm."""
    added = []
    for col, typ in COLS.items():
        if not conn.execute(text(EXISTS), {"c": col}).first():
            conn.execute(text(f"ALTER TABLE accounts ADD COLUMN {col} {typ}"))
            added.append(col)
    return added


def main():
    from app.db.session import engine
    with engine.begin() as conn:
        added = apply(conn)
    print(f"✅ Thêm cột: {', '.join(added)}" if added else "✅ Các cột proxy_prev_url, proxy_changed_at đã có — không làm gì")


if __name__ == "__main__":
    main()
