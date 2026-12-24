from datetime import datetime, timezone

from sqlalchemy import (
    Column, BigInteger, String, Text, Boolean, Integer,
    DateTime, JSON, ForeignKey, UniqueConstraint, Index, inspect
)
from sqlalchemy.orm import declarative_base
from sqlalchemy.sql import func

Base = declarative_base()

class Account(Base):
    __tablename__ = "accounts"
    id = Column(BigInteger, primary_key=True)
    fb_uid = Column(String(64), unique=True, nullable=False)
    display_name = Column(String(255))
    cookies_json = Column(JSON)              # session cookies
    cookies_saved_at = Column(DateTime(timezone=True))   # lúc ghi cookies_json (so với giờ file cookie — plan 0.2)
    fingerprint_json = Column(JSON)          # UA, timezone, screen...
    proxy_url = Column(Text)
    status = Column(String(32), default="active")  # active|checkpoint|banned|rate_limited
    last_used_at = Column(DateTime(timezone=True))
    last_share_at = Column(DateTime(timezone=True))
    last_comment_at = Column(DateTime(timezone=True))
    daily_share_count = Column(Integer, default=0)
    daily_comment_count = Column(Integer, default=0)
    daily_reset_at = Column(DateTime(timezone=True))
    rate_limit_until = Column(DateTime(timezone=True))
    browser_gate_until = Column(DateTime(timezone=True))  # cổng giãn cách mở trình duyệt (plan 3.1)
    last_action_at = Column(DateTime(timezone=True))      # lần share / comment / bấm tham gia gần nhất (plan 3.2)
    trial_ok_at = Column(DateTime(timezone=True))         # mở thử thành công gần nhất (plan 4.2); trống = chưa được bật active
    proxy_prev_url = Column(Text)                         # proxy trước lần đổi gần nhất (plan 4.3), cùng dạng proxy_url
    proxy_changed_at = Column(DateTime(timezone=True))    # lần đổi proxy gần nhất trên dashboard (plan 4.3)
    status_changed_at = Column(DateTime(timezone=True))   # lần đổi status gần nhất (plan T5, tự ghi — xem cuối file)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    password = Column(String(255))
    two_fa_secret = Column(String(255))
    email = Column(String(255))
    password_email = Column(String(255))

class Group(Base):
    __tablename__ = "groups"
    id = Column(BigInteger, primary_key=True)
    fb_group_id = Column(String(64), unique=True, nullable=False)
    name = Column(String(255))
    url = Column(Text)
    status = Column(String(32), default="active")
    requires_approval = Column(Boolean, default=False)
    last_share_at = Column(DateTime(timezone=True))
    total_shares = Column(Integer, default=0)
    fail_count = Column(Integer, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Chỉ 3 cột này — KHÔNG có join_required
    join_status = Column(String(32), default="not_joined")
    last_join_attempt_at = Column(DateTime(timezone=True))
    join_fail_count = Column(Integer, default=0)
    
class Post(Base):
    __tablename__ = "posts"
    id = Column(BigInteger, primary_key=True)
    source = Column(String(32), nullable=False)     # heyday_page | group_post
    fb_post_id = Column(String(64), unique=True, nullable=False)
    fb_group_id = Column(String(64))
    url = Column(Text, nullable=False)
    content = Column(Text)
    content_hash = Column(String(64))
    media_urls = Column(JSON)
    author_name = Column(String(255))
    detected_at = Column(DateTime(timezone=True), server_default=func.now())
    published_at = Column(DateTime(timezone=True))   # giờ đăng trên Page (created_time của Graph API)
    status = Column(String(32), default="new")
    ai_comment = Column(Text)
    ai_context_summary = Column(Text)
    comment_status = Column(String(32))               # NULL | dispatched | done (Task 2)

class Share(Base):
    __tablename__ = "shares"
    id = Column(BigInteger, primary_key=True)
    post_id = Column(BigInteger, ForeignKey("posts.id"))
    account_id = Column(BigInteger, ForeignKey("accounts.id"))
    group_id = Column(BigInteger, ForeignKey("groups.id"))
    share_url = Column(Text)
    status = Column(String(32), default="pending")
    shared_at = Column(DateTime(timezone=True))
    verify_attempts = Column(Integer, default=0)
    verified_at = Column(DateTime(timezone=True))
    error_message = Column(Text)
    scheduled_at = Column(DateTime(timezone=True))   # không chạy trước giờ này
    claimed_at = Column(DateTime(timezone=True))     # giờ worker nhận job

    # 2 cột này thuộc Share
    join_required = Column(Boolean, default=True)
    join_status = Column(String(32), default="not_attempted")

    __table_args__ = (
        UniqueConstraint("post_id", "account_id", "group_id", name="uq_share_pair"),
        Index("idx_share_status", "status", "shared_at"),
    )

class Comment(Base):
    __tablename__ = "comments"
    id = Column(BigInteger, primary_key=True)
    post_id = Column(BigInteger, ForeignKey("posts.id"))
    account_id = Column(BigInteger, ForeignKey("accounts.id"))
    strategy = Column(String(16))              # api | browser
    content = Column(Text, nullable=False)
    tag_page_id = Column(String(64))
    tag_succeeded = Column(Boolean, default=False)
    comment_url = Column(Text)
    comment_id = Column(String(64))
    status = Column(String(32), default="pending")
    posted_at = Column(DateTime(timezone=True))
    verify_attempts = Column(Integer, default=0)
    verified_at = Column(DateTime(timezone=True))
    error_message = Column(Text)
    scheduled_at = Column(DateTime(timezone=True))   # không chạy trước giờ này
    claimed_at = Column(DateTime(timezone=True))     # giờ worker nhận job
    __table_args__ = (
        Index("idx_comment_status", "status", "posted_at"),
        Index("idx_comment_queue", "status", "scheduled_at"),
    )

class AccountGroup(Base):
    """Acc nào đã vào group nào (Task 2 — tự join khi tìm bài / comment; share worker cũng ghi vào đây)."""
    __tablename__ = "account_groups"
    id = Column(BigInteger, primary_key=True)
    account_id = Column(BigInteger, ForeignKey("accounts.id"), nullable=False)
    group_id = Column(BigInteger, ForeignKey("groups.id"), nullable=False)
    status = Column(String(32), nullable=False)        # joined | pending | failed | restricted
    requested_at = Column(DateTime(timezone=True))     # lần acc BẤM tham gia (đếm giới hạn join/ngày)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    note = Column(Text)
    __table_args__ = (UniqueConstraint("account_id", "group_id", name="uq_account_group"),)

class Setting(Base):
    __tablename__ = "settings"
    key = Column(String(64), primary_key=True)
    value = Column(JSON, nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class AdminAction(Base):
    """Nhật ký thao tác quản trị (plan R13): ai bấm gì trên dashboard / chạy script ghi DB. Dashboard dùng 1 mật khẩu
    chung nên chỉ biết LÀM GÌ, LÚC NÀO, Ở MÁY NÀO — không biết người nào. Ghi qua app/audit.py."""
    __tablename__ = "admin_actions"
    id = Column(BigInteger, primary_key=True)
    at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    source = Column(String(40), nullable=False)        # dashboard | tên script (import_accounts, cleanup_state...)
    action = Column(String(60), nullable=False)        # mã thao tác, xem audit.ACTIONS
    target = Column(String(255))                       # vd "acc #3", "bài #12"
    detail = Column(Text)
    host = Column(String(100))                         # tên máy (Docker: mã container)
    __table_args__ = (Index("idx_admin_action_at", "at"),)


# ---------------------------------------------------------------- plan 5.4b: che bí mật trong cột lưu lỗi / ghi chú
# Gán giá trị (share.error_message = str(e), req.value = {...}) -> tự che cookie / mật khẩu / token trước khi lưu,
# nên dashboard đọc ra cũng an toàn. Lệnh UPDATE hàng loạt (query.update / update().values) KHÔNG qua đây —
# chỗ đó tự gọi redact().
from sqlalchemy import event as _event          # noqa: E402

from app.redact import redact as _redact, redact_obj as _redact_obj   # noqa: E402

for _col in (Share.error_message, Comment.error_message, AccountGroup.note, AdminAction.target, AdminAction.detail):
    _event.listen(_col, "set", lambda target, value, old, initiator: _redact(value), retval=True)
_event.listen(Setting.value, "set", lambda target, value, old, initiator: _redact_obj(value), retval=True)


# ---------------------------------------------------------------- plan T5: mốc đổi trạng thái acc
@_event.listens_for(Account.status, "set", active_history=True)
def _stamp_status_change(target, value, oldvalue, initiator):
    """Mỗi lần status của 1 acc ĐÃ CÓ trong DB đổi sang giá trị khác -> ghi status_changed_at (báo cáo tuần đếm acc
    bị checkpoint). Đặt ở đây để mọi chỗ đổi status (worker, verify, dashboard, script — khoảng 10 chỗ) đều được ghi,
    không phải sửa từng chỗ. Acc mới tạo không tính là "đổi". active_history: status đã hết hạn sau commit vẫn đọc
    lại giá trị cũ để so, không ghi nhầm khi gán lại đúng giá trị cũ."""
    state = inspect(target)
    if state.transient or state.pending or value == oldvalue:
        return
    target.status_changed_at = datetime.now(timezone.utc)
