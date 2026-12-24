"""
Báo cáo share + comment theo ngày (Task 2 — H2), xuất CSV để mở bằng Excel / Google Sheets. CHỈ ĐỌC DB.

Mốc thời gian của 1 dòng (giờ Việt Nam):
  - share:   lúc share (shared_at) → lúc worker nhận việc (claimed_at, cho share lỗi) → lịch chạy (scheduled_at)
  - comment: lúc đăng (posted_at)  → claimed_at → scheduled_at
Không xuất cookie / proxy / mật khẩu: chỉ tên acc và 6 số cuối UID.
"""
import csv
import io
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func

from app.ai.comment_gen import render_for_display, wants_tag
from app.db.models import Account, Comment, Group, Post, Share

VN = timezone(timedelta(hours=7))
PAGE_SOURCE = "heyday_page"
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def day_range(start: date, end: date | None = None) -> tuple[datetime, datetime]:
    """[00:00 ngày start, 00:00 ngày sau end) theo giờ VN, trả về giờ UTC."""
    end = end or start
    lo = datetime.combine(start, time.min, tzinfo=VN)
    hi = datetime.combine(end + timedelta(days=1), time.min, tzinfo=VN)
    return lo.astimezone(timezone.utc), hi.astimezone(timezone.utc)


def _share_time():
    return func.coalesce(Share.shared_at, Share.claimed_at, Share.scheduled_at)


def _comment_time():
    return func.coalesce(Comment.posted_at, Comment.claimed_at, Comment.scheduled_at)


def query_shares(db, lo: datetime, hi: datetime) -> list[Share]:
    t = _share_time()
    return db.query(Share).filter(t >= lo, t < hi).order_by(t, Share.id).all()


def query_comments(db, lo: datetime, hi: datetime) -> list[Comment]:
    t = _comment_time()
    return db.query(Comment).filter(t >= lo, t < hi).order_by(t, Comment.id).all()


def _vn(dt) -> str:
    return dt.astimezone(VN).strftime("%d/%m/%Y %H:%M") if dt else ""


def _acc(a: Account | None, acc_id) -> str:
    if a is None:
        return f"acc #{acc_id}" if acc_id else ""
    return f"#{a.id} {a.display_name or ''} ({(a.fb_uid or '')[-6:]})".replace("  ", " ")


def _label(labels: dict[str, str], status: str | None) -> str:
    """Nhãn dễ hiểu; status không có nhãn = lỗi kỹ thuật (giống dashboard). Không truyền nhãn thì giữ mã."""
    st = status or ""
    return labels.get(st) or (f"Lỗi ({st})" if labels and st else st)


def _by_id(db, model, ids) -> dict:
    ids = {i for i in ids if i}
    return {o.id: o for o in db.query(model).filter(model.id.in_(ids))} if ids else {}


def share_rows(db, shares: list[Share], labels: dict[str, str] | None = None) -> list[dict]:
    labels = labels or {}
    accs = _by_id(db, Account, (s.account_id for s in shares))
    grps = _by_id(db, Group, (s.group_id for s in shares))
    posts = _by_id(db, Post, (s.post_id for s in shares))
    rows = []
    for s in shares:
        g, p = grps.get(s.group_id), posts.get(s.post_id)
        rows.append({
            "Mã share": s.id,
            "Thời gian (giờ VN)": _vn(s.shared_at or s.claimed_at or s.scheduled_at),
            "Bài #": s.post_id,
            "Link bài gốc": p.url if p else "",
            "Group": g.name if g else "",
            "Link group": g.url if g else "",
            "Acc": _acc(accs.get(s.account_id), s.account_id),
            "Trạng thái": _label(labels, s.status),
            "Mã trạng thái": s.status or "",
            "Link bài share": s.share_url or "",
            "Kiểm tra lúc": _vn(s.verified_at),
            "Ghi chú / lỗi": s.error_message or "",
        })
    return rows


TAG_TEXT = {"ok": "Có", "failed": "Không", "not_needed": "Không cần (comment của Page)"}


def tag_state(c: Comment) -> str | None:
    """Comment đã đăng (posted/hidden): ok | failed | not_needed (comment của Page cố ý không tag — plan 5.2a).
    Chưa đăng: None. Dùng chung cho báo cáo và dashboard."""
    if c.status not in ("posted", "hidden"):
        return None
    if not wants_tag(c.content):
        return "not_needed"
    return "ok" if c.tag_succeeded else "failed"


def comment_rows(db, comments: list[Comment], labels: dict[str, str] | None = None) -> list[dict]:
    labels = labels or {}
    accs = _by_id(db, Account, (c.account_id for c in comments))
    posts = _by_id(db, Post, (c.post_id for c in comments))
    rows = []
    for c in comments:
        p = posts.get(c.post_id)
        rows.append({
            "Mã comment": c.id,
            "Thời gian (giờ VN)": _vn(c.posted_at or c.claimed_at or c.scheduled_at),
            "Bài #": c.post_id,
            "Loại bài": ("Page" if p.source == PAGE_SOURCE else "Group") if p else "",
            "Link bài": p.url if p else "",
            "Người đăng": "Page (API)" if c.account_id is None else _acc(accs.get(c.account_id), c.account_id),
            "Nội dung": render_for_display(c.content or ""),
            "Tag @Page": TAG_TEXT.get(tag_state(c), ""),
            "Trạng thái": _label(labels, c.status),
            "Mã trạng thái": c.status or "",
            "Link comment": c.comment_url or "",
            "Ghi chú / lỗi": c.error_message or "",
        })
    return rows


def _safe(v):
    """Ô bắt đầu bằng = + - @ bị Excel hiểu là công thức (vd. comment mở đầu '@Tên Page') -> thêm dấu '."""
    if isinstance(v, str) and v.startswith(_FORMULA_START):
        return "'" + v
    return v


def to_csv(rows: list[dict], columns: list[str] | None = None) -> bytes:
    """CSV UTF-8 có BOM để Excel hiện đúng tiếng Việt. Không có dòng nào thì chỉ có dòng tiêu đề."""
    cols = columns or (list(rows[0]) if rows else [])
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(cols)
    for r in rows:
        w.writerow([_safe(r.get(c, "")) for c in cols])
    return buf.getvalue().encode("utf-8-sig")


# Thứ tự cột (dùng khi không có dòng nào, để file vẫn có tiêu đề)
SHARE_COLUMNS = ["Mã share", "Thời gian (giờ VN)", "Bài #", "Link bài gốc", "Group", "Link group", "Acc",
                 "Trạng thái", "Mã trạng thái", "Link bài share", "Kiểm tra lúc", "Ghi chú / lỗi"]
COMMENT_COLUMNS = ["Mã comment", "Thời gian (giờ VN)", "Bài #", "Loại bài", "Link bài", "Người đăng", "Nội dung",
                   "Tag @Page", "Trạng thái", "Mã trạng thái", "Link comment", "Ghi chú / lỗi"]
