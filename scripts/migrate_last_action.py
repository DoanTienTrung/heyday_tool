"""Thêm cột accounts.last_action_at (plan 3.2 — mốc nghỉ chung cho share, comment và bấm tham gia group).
Chạy lại nhiều lần vẫn an toàn. Lần đầu điền sẵn từ dữ liệu cũ: lần share / comment / bấm tham gia gần nhất
(chỉ điền dòng còn trống, không đè mốc đã có).

    python scripts/migrate_last_action.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text

ADD = "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS last_action_at timestamptz"
# GREATEST bỏ qua NULL; cả 3 đều NULL thì để trống (acc chưa làm gì = rảnh)
BACKFILL = """
UPDATE accounts a SET last_action_at = x.t
FROM (SELECT b.id, GREATEST(b.last_share_at, b.last_comment_at,
             (SELECT max(ag.requested_at) FROM account_groups ag WHERE ag.account_id = b.id)) AS t
      FROM accounts b) x
WHERE x.id = a.id AND a.last_action_at IS NULL AND x.t IS NOT NULL
"""


def apply(conn) -> dict:
    conn.execute(text(ADD))
    filled = conn.execute(text(BACKFILL)).rowcount
    col = conn.execute(text(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_name='accounts' AND column_name='last_action_at'")).fetchall()
    return {"column": col, "filled": filled}


def main():
    from app.db.session import engine
    with engine.begin() as conn:
        res = apply(conn)
    print("✅ Cột:", res["column"], "· số acc được điền mốc:", res["filled"])


if __name__ == "__main__":
    main()
