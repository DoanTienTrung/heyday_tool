"""Thêm cột accounts.trial_ok_at (plan 4.2 — lần mở thử thành công gần nhất: vào được bảng tin, không checkpoint,
cookie khớp uid). Acc mới nhập ở 'paused' và chỉ được bật 'active' trên dashboard khi đã có mốc này.

Chỉ lần THÊM CỘT mới điền mốc cho các acc đang có (đã dùng thật từ trước -> giữ nguyên cách dùng cũ).
Chạy lại khi cột đã có thì không làm gì (không điền mốc cho acc mới nhập — chúng phải mở thử thật).

    python scripts/migrate_trial_ok.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text

EXISTS = ("SELECT 1 FROM information_schema.columns "
          "WHERE table_name='accounts' AND column_name='trial_ok_at'")
ADD = "ALTER TABLE accounts ADD COLUMN trial_ok_at timestamptz"
BACKFILL = "UPDATE accounts SET trial_ok_at = COALESCE(last_used_at, created_at, now())"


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
        print(f"✅ Thêm cột trial_ok_at, điền mốc cho {res['filled']} acc đang có")
    else:
        print("✅ Cột trial_ok_at đã có — không làm gì")


if __name__ == "__main__":
    main()
