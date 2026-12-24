"""Nhật ký thao tác quản trị (plan R13).

Mỗi lần người quản trị làm gì đó ghi DB — bấm trên dashboard hoặc chạy script có --apply — thì ghi 1 dòng vào bảng
admin_actions: lúc nào, ở đâu (dashboard / tên script), thao tác gì, lên đối tượng nào, chi tiết, tên máy.
Dòng đó cũng được ghi ra log ngày (plan R12).

Giới hạn: dashboard dùng 1 mật khẩu chung nên KHÔNG biết người nào bấm.
Không bao giờ ghi mật khẩu, cookie, token: chi tiết đi qua redact() (cả ở đây lẫn ở model).

    record(db, "dashboard", "share_auto", "bài #12", "3 share · ...")   # thêm vào phiên; NGƯỜI GỌI commit
"""
import socket
from datetime import date, datetime, timezone

from loguru import logger

from app.db.models import AdminAction
from app.redact import redact

TARGET_MAX, DETAIL_MAX = 255, 2000

# mã thao tác -> chữ hiện trên dashboard / CSV
ACTIONS = {
    "login": "Đăng nhập dashboard",
    "login_failed": "Sai mật khẩu dashboard",
    "pull_posts": "Kéo bài mới từ Page",
    "add_post": "Thêm bài bằng link",
    "share_auto": "Share tự động",
    "share_manual": "Share tự chọn",
    "add_group": "Thêm group",
    "verify_shares": "Kiểm tra bài chờ duyệt",
    "verify_comments_api": "Kiểm tra comment (Graph API)",
    "verify_comments_viewer": "Kiểm tra comment bằng acc khác",
    "edit_account": "Sửa acc",
    "import_accounts": "Nhập acc",
    "change_proxy": "Đổi proxy acc",
    "edit_group": "Sửa group",
    "cleanup_state": "Dọn trạng thái cũ",
    "trial_ok": "Mở thử acc đạt",
    "activate_account": "Bật active acc",
    "rename_account": "Đổi tên acc trên Facebook",
    "check_proxies": "Ghi kết quả kiểm proxy",
}
COLUMNS = ["Lúc", "Nguồn", "Thao tác", "Đối tượng", "Chi tiết", "Máy"]


def _cut(text, n: int):
    if text is None:
        return None
    text = redact(str(text))
    return text if len(text) <= n else text[: n - 1] + "…"


def record(db, source: str, action: str, target=None, detail=None, now: datetime | None = None) -> AdminAction:
    """Thêm 1 dòng nhật ký vào phiên `db` (chưa commit — để cùng giao dịch với thay đổi, lỗi thì cùng huỷ)."""
    row = AdminAction(at=now or datetime.now(timezone.utc), source=source[:40], action=action[:60],
                      target=_cut(target, TARGET_MAX), detail=_cut(detail, DETAIL_MAX),
                      host=(socket.gethostname() or "")[:100] or None)
    db.add(row)
    logger.info(f"[thao tác] {source} · {ACTIONS.get(action, action)}"
                + (f" · {row.target}" if row.target else "") + (f" · {row.detail}" if row.detail else ""))
    return row


def query(db, lo: datetime, hi: datetime) -> list[AdminAction]:
    """Thao tác trong [lo, hi), mới nhất lên đầu."""
    return (db.query(AdminAction).filter(AdminAction.at >= lo, AdminAction.at < hi)
            .order_by(AdminAction.at.desc(), AdminAction.id.desc()).all())


def rows(actions: list[AdminAction]) -> list[dict]:
    """Dòng cho bảng dashboard / CSV (giờ Việt Nam)."""
    from app.report import VN
    return [{
        "Lúc": a.at.astimezone(VN).strftime("%d/%m/%Y %H:%M:%S"),
        "Nguồn": a.source, "Thao tác": ACTIONS.get(a.action, a.action),
        "Đối tượng": a.target or "", "Chi tiết": a.detail or "", "Máy": a.host or "",
    } for a in actions]


def acc_ref(acc) -> str:
    return f"acc #{acc.id} {acc.display_name or ''}".strip()


def day_tag(d0: date, d1: date) -> str:
    return d0.strftime("%Y%m%d") + ("" if d1 == d0 else "-" + d1.strftime("%Y%m%d"))
