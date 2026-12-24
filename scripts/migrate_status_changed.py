"""Thêm cột accounts.status_changed_at (plan T5 — lần đổi trạng thái acc gần nhất, để báo cáo tuần đếm acc bị
checkpoint). Từ khi có cột, mốc được ghi tự động mỗi lần status đổi (app/db/models.py, cuối file).

Chỉ lần THÊM CỘT mới điền mốc ƯỚC TÍNH cho acc đang 'checkpoint' / 'banned': lần cuối acc bị báo chặn / đăng xuất
trong shares/comments hoặc lần dùng gần nhất (lấy mốc muộn nhất). Không có mốc nào thì để trống. Acc khác để trống.
Chạy lại khi cột đã có thì không làm gì.

    python scripts/migrate_status_changed.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text

EXISTS = ("SELECT 1 FROM information_schema.columns "
          "WHERE table_name='accounts' AND column_name='status_changed_at'")
ADD = "ALTER TABLE accounts ADD COLUMN status_changed_at timestamptz"
BLOCKED = "('account_checkpoint', 'not_logged_in')"
BACKFILL = f"""
UPDATE accounts a SET status_changed_at = x.t
FROM (SELECT b.id, GREATEST(b.last_used_at, b.last_action_at,
             (SELECT max(s.claimed_at) FROM shares s WHERE s.account_id = b.id AND s.status IN {BLOCKED}),
             (SELECT max(c.claimed_at) FROM comments c WHERE c.account_id = b.id AND c.status IN {BLOCKED})) AS t
      FROM accounts b WHERE b.status IN ('checkpoint', 'banned')) x
WHERE a.id = x.id AND x.t IS NOT NULL
"""


def apply(conn) -> dict:
    if conn.execute(text(EXISTS)).first():
        return {"added": False, "filled": 0}
    conn.execute(text(ADD))
    return {"added": True, "filled": conn.execute(text(BACKFILL)).rowcount}


def main():
    from app.db.session import engine
    with engine.begin() as conn:
        res = apply(conn)
    if res["added"]:
        print(f"✅ Thêm cột status_changed_at, điền mốc ước tính cho {res['filled']} acc checkpoint/banned")
    else:
        print("✅ Cột status_changed_at đã có — không làm gì")


if __name__ == "__main__":
    main()
