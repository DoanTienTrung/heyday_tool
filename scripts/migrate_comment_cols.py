"""Task 2 (Comment) — thêm cột cho DB có sẵn (chạy lại nhiều lần vẫn an toàn):
  comments.scheduled_at  — không chạy trước giờ này (dispatcher giãn lịch)
  comments.claimed_at    — giờ worker nhận job (dọn job treo 15 phút, giống share)
  posts.comment_status   — trạng thái comment của bài: NULL | dispatched | done
Các cột khác của comments (strategy, tag_page_id, tag_succeeded, comment_url, comment_id, status,
posted_at, verify_attempts, verified_at, error_message) và accounts.daily_comment_count / last_comment_at
đã có sẵn từ init_db.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text
from app.db.session import engine

EXPECTED = {
    "comments": ["id", "post_id", "account_id", "strategy", "content", "tag_page_id", "tag_succeeded",
                 "comment_url", "comment_id", "status", "posted_at", "verify_attempts", "verified_at",
                 "error_message", "scheduled_at", "claimed_at"],
    "posts": ["comment_status", "ai_comment"],
    "accounts": ["daily_comment_count", "last_comment_at"],
}


def main():
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE comments "
            "ADD COLUMN IF NOT EXISTS scheduled_at timestamptz, "
            "ADD COLUMN IF NOT EXISTS claimed_at timestamptz"
        ))
        conn.execute(text("ALTER TABLE posts ADD COLUMN IF NOT EXISTS comment_status varchar(32)"))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS idx_comment_queue ON comments (status, scheduled_at)"
        ))

        missing = []
        for table, cols in EXPECTED.items():
            have = {r[0] for r in conn.execute(text(
                "SELECT column_name FROM information_schema.columns WHERE table_name = :t"), {"t": table})}
            missing += [f"{table}.{c}" for c in cols if c not in have]
    if missing:
        print("❌ Còn thiếu cột:", missing)
        sys.exit(1)
    print("✅ Đủ cột: comments (16 cột), posts.comment_status, posts.ai_comment, "
          "accounts.daily_comment_count, accounts.last_comment_at")


if __name__ == "__main__":
    main()
