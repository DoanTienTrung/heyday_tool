"""
Báo cáo share + comment theo ngày (Task 2 — H2) và theo tuần (plan T5), xuất CSV để mở bằng Excel / Google Sheets. CHỈ ĐỌC DB.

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
from app.db.models import Account, AccountGroup, Comment, Group, Post, Share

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


# ---------------------------------------------------------------- plan T5: báo cáo tuần
# Để biết các thay đổi chống checkpoint (3.7 nuôi acc, T1, T2...) có lợi thật không: so từng tuần.
SHARE_OK = ("shared", "shared_no_link", "pending_approval")    # share đã vào group (giống dispatcher.OK_STATUSES)
COMMENT_OK = ("posted",)                                      # comment còn hiện; bị ẩn / mất sau kiểm tra = không đạt
NOT_RUN = ("pending", "running", "skipped", "join_limit")     # chưa chạy / không làm gì trên Facebook -> không tính
BLOCKED_ACC = ("checkpoint", "banned")
LOGGED_OUT = "not_logged_in"
WEEK_COLUMNS = ["Tuần", "Acc hoạt động", "Acc bị checkpoint / khoá", "Tỉ lệ checkpoint",
                "Lỗi đăng xuất (not_logged_in)", "Share đã chạy", "Share đạt", "Tỉ lệ share đạt",
                "Comment acc đã chạy", "Comment acc đạt", "Tỉ lệ comment acc đạt"]


def week_start(d: date) -> date:
    """Thứ Hai của tuần chứa ngày d."""
    return d - timedelta(days=d.weekday())


def week_range(d: date) -> tuple[datetime, datetime]:
    """[00:00 thứ Hai, 00:00 thứ Hai tuần sau) theo giờ VN của tuần chứa d, trả về giờ UTC."""
    mon = week_start(d)
    return day_range(mon, mon + timedelta(days=6))


def _pct(n: int, total: int) -> str:
    return f"{round(100 * n / total)}%" if total else "—"


def weekly_rows(db, weeks: int = 8, today: date | None = None) -> list[dict]:
    """1 dòng / tuần (giờ VN), tuần mới nhất trước; tuần hiện tại ghi "(tuần này)" vì chưa hết. CHỈ ĐỌC DB.
    - Acc hoạt động: acc có mở Facebook trong tuần (worker nhận share/comment, bấm tham gia group) hoặc bị
      checkpoint trong tuần.
    - Acc bị checkpoint / khoá: acc ĐANG checkpoint/banned có mốc đổi trạng thái (status_changed_at) trong tuần.
      Acc đã được gỡ checkpoint thì không còn tính. Mốc trước khi có cột là ước tính (scripts/migrate_status_changed.py).
    - Share / comment tính theo cùng mốc thời gian với báo cáo ngày; comment chỉ tính của acc (không tính Page API)."""
    today = today or datetime.now(VN).date()
    first = week_start(today) - timedelta(weeks=weeks - 1)
    lo, hi = day_range(first, week_start(today) + timedelta(days=6))
    st = [{"active": set(), "blocked": set(), "out": 0, "s_run": 0, "s_ok": 0, "c_run": 0, "c_ok": 0}
          for _ in range(weeks)]

    def bucket(dt):
        i = (dt.astimezone(VN).date() - first).days // 7
        return st[i] if 0 <= i < weeks else None

    for col, acc_col in ((Share.claimed_at, Share.account_id), (Comment.claimed_at, Comment.account_id),
                         (AccountGroup.requested_at, AccountGroup.account_id)):
        for acc_id, when in db.query(acc_col, col).filter(acc_col.isnot(None), col >= lo, col < hi):
            if (b := bucket(when)) is not None:
                b["active"].add(acc_id)
    blocked = (db.query(Account.id, Account.status_changed_at)
               .filter(Account.status.in_(BLOCKED_ACC), Account.status_changed_at >= lo, Account.status_changed_at < hi))
    for acc_id, when in blocked:
        if (b := bucket(when)) is not None:
            b["blocked"].add(acc_id)
            b["active"].add(acc_id)

    t = _share_time()
    for status, when in db.query(Share.status, t).filter(t >= lo, t < hi):
        b = bucket(when)
        if b is None or status in NOT_RUN:
            continue
        b["s_run"] += 1
        b["s_ok"] += status in SHARE_OK
        b["out"] += status == LOGGED_OUT
    t = _comment_time()
    for status, when in db.query(Comment.status, t).filter(Comment.account_id.isnot(None), t >= lo, t < hi):
        b = bucket(when)
        if b is None or status in NOT_RUN:
            continue
        b["c_run"] += 1
        b["c_ok"] += status in COMMENT_OK
        b["out"] += status == LOGGED_OUT

    rows = []
    for i in reversed(range(weeks)):
        b, mon = st[i], first + timedelta(weeks=i)
        label = f"{mon:%d/%m} – {mon + timedelta(days=6):%d/%m/%Y}" + (" (tuần này)" if i == weeks - 1 else "")
        n_act = len(b["active"])
        rows.append({
            "Tuần": label,
            "Acc hoạt động": n_act,
            "Acc bị checkpoint / khoá": len(b["blocked"]),
            "Tỉ lệ checkpoint": _pct(len(b["blocked"]), n_act),
            "Lỗi đăng xuất (not_logged_in)": b["out"],
            "Share đã chạy": b["s_run"],
            "Share đạt": b["s_ok"],
            "Tỉ lệ share đạt": _pct(b["s_ok"], b["s_run"]),
            "Comment acc đã chạy": b["c_run"],
            "Comment acc đạt": b["c_ok"],
            "Tỉ lệ comment acc đạt": _pct(b["c_ok"], b["c_run"]),
        })
    return rows
