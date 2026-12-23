"""Task 2 — tạo bảng account_groups (acc nào đã vào group nào) + lấy dữ liệu cũ từ shares.join_status='joined'.
Chạy lại nhiều lần vẫn an toàn."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text
from app.db.models import AccountGroup
from app.db.session import engine


def main():
    AccountGroup.__table__.create(bind=engine, checkfirst=True)
    with engine.begin() as conn:
        n = conn.execute(text("""
            INSERT INTO account_groups (account_id, group_id, status, note)
            SELECT DISTINCT account_id, group_id, 'joined', 'lấy từ shares (join khi share)'
            FROM shares WHERE join_status = 'joined' AND account_id IS NOT NULL AND group_id IS NOT NULL
            ON CONFLICT (account_id, group_id) DO NOTHING
        """)).rowcount
        total = conn.execute(text("SELECT status, count(*) FROM account_groups GROUP BY 1")).all()
    print(f"✅ Bảng account_groups sẵn sàng | thêm {n} dòng từ shares | hiện có: {dict(total)}")


if __name__ == "__main__":
    main()
