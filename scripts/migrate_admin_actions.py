"""Thêm bảng admin_actions — nhật ký thao tác quản trị (plan R13). Chỉ TẠO BẢNG MỚI, không sửa bảng cũ.
Chạy lại khi bảng đã có thì không làm gì. Máy cài mới: init_db.py đã tạo sẵn bảng này.

    python scripts/migrate_admin_actions.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import inspect


def apply(conn) -> bool:
    """Tạo bảng (kèm index) nếu chưa có. Trả True nếu vừa tạo."""
    from app.db.models import AdminAction
    if inspect(conn).has_table(AdminAction.__tablename__):
        return False
    AdminAction.__table__.create(conn)
    return True


def main():
    from app.db.session import engine
    with engine.begin() as conn:
        created = apply(conn)
    print("✅ Tạo bảng admin_actions" if created else "✅ Bảng admin_actions đã có — không làm gì")


if __name__ == "__main__":
    main()
