"""
Kiểm tra lại comment đã đăng bằng Graph API (token Page) — CHỈ ĐỌC, không mở trình duyệt.

Đọc GET /{comment_id}?fields=is_hidden,message_tags:
  - không còn (lỗi 100/33 "does not exist")  -> deleted
  - is_hidden = true                         -> hidden  (người khác không thấy; gặp thật ở comment acc #4, 22/12)
  - còn hiện                                 -> posted  (nếu trước đó là hidden thì trả lại posted)
  và cập nhật tag_succeeded theo message_tags.

Chỉ áp dụng cho comment trên bài của Page. Comment trên bài trong group: Graph API không đọc được -> 'unsupported'.

"Không tồn tại" chỉ tin được với comment do CHÍNH Page đăng (strategy=api). Comment do acc đăng (browser):
đã gặp thật 23/12 — bài #45 có total_count=7 nhưng /comments chỉ trả 5 comment của Page, còn GET 2 comment
của acc báo "does not exist" (hôm trước vẫn đọc được) -> token không đọc được comment của người dùng,
KHÔNG có nghĩa là bị xoá. Trường hợp này trả 'unknown', không đổi trạng thái.

Kiểm tra bằng ACC XEM (Task 2 — G2), dùng cho comment do acc đăng (bài Page lẫn bài group):
  pick_viewer()             chọn 1 acc khác: active, không phải người đăng các comment, không đang chạy
                            share/comment; bài group: phải là thành viên group, không phải acc đã share bài đó
  apply_viewer_result()     ghi kết quả fb_comment_check vào Comment (chưa commit)
  verify_post_with_viewer() ghép 2 hàm trên cho 1 bài (worker và script dùng chung)
Ghi:  visible -> 'posted' + tag_succeeded · not_visible -> 'not_visible' (người khác không thấy: bị ẩn HOẶC đã xoá;
      riêng comment đang 'hidden' — Graph đã biết chắc còn nhưng bị ẩn — thì giữ 'hidden')
      post_unavailable / unknown -> chỉ ghi chú, không đổi trạng thái
      checkpoint / logged_out của acc xem -> acc xem chuyển 'checkpoint', comment không đổi.
Giới hạn: comment bị ẩn vẫn hiện với BẠN BÈ của người đăng — acc xem là bạn bè thì sẽ báo nhầm 'visible'.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_

from app.ai.comment_gen import wants_tag
from app.db.models import Account, Comment, Group, Post, Share
from app.strategies.api_comment import GraphError, _graph, tag_match
from app.workers import group_membership as gm

VN_TZ = timezone(timedelta(hours=7))
VERIFIABLE = ("posted", "hidden")          # chỉ kiểm tra comment đã lên Facebook
VIEWER_VERIFIABLE = ("posted", "hidden", "not_visible")   # acc xem kiểm tra được cả comment trước đó không thấy
GROUP_SOURCE = "group_post"


def check_comment(comment_id: str) -> tuple[str, bool | None, str]:
    """(verdict, tag_ok, note). verdict: visible | hidden | deleted | error."""
    try:
        data = _graph("GET", comment_id, fields="id,is_hidden,message_tags")
    except GraphError as e:
        if e.code == 100 and (e.subcode == 33 or "does not exist" in (e.message or "").lower()):
            return "deleted", None, "comment không còn trên Facebook"
        return "error", None, f"Graph API lỗi {e.code}/{e.subcode}: {(e.message or '')[:120]}"
    except Exception as e:                  # mạng
        return "error", None, f"{type(e).__name__}: {str(e)[:120]}"
    tag_ok, tag_note = tag_match(data.get("message_tags") or [])
    if data.get("is_hidden"):
        return "hidden", tag_ok, f"bị ẩn — người khác không thấy; {tag_note}"
    return "visible", tag_ok, f"đang hiện; {tag_note}"


def verify_comment(db, c: Comment) -> tuple[str, str]:
    """Kiểm tra 1 comment, ghi kết quả vào DB (chưa commit). Trả (verdict, note)."""
    post = db.get(Post, c.post_id)
    if c.status not in VERIFIABLE:
        return "skipped", f"trạng thái '{c.status}' không cần kiểm tra"
    if post is None or post.source != "heyday_page":
        return "unsupported", "comment trong group — Graph API không đọc được, cần kiểm tra bằng trình duyệt"
    if not c.comment_id:
        return "unsupported", "chưa có comment_id (FB chưa lưu xong lúc đăng) — mở link bài để xem tay"
    verdict, tag_ok, note = check_comment(c.comment_id)
    now = datetime.now(timezone.utc)
    c.verify_attempts = (c.verify_attempts or 0) + 1
    if verdict == "deleted" and c.strategy != "api":
        return "unknown", ("Graph API không đọc được comment của acc (có thể chỉ do quyền đọc comment người dùng) "
                           "— mở link để xem tay")
    if verdict == "error":
        return verdict, note                # lỗi tạm: không đổi gì
    c.verified_at = now
    if verdict == "deleted":
        c.status = "deleted"
    elif verdict == "hidden":
        c.status = "hidden"
    else:
        c.status = "posted"
    if tag_ok is not None and wants_tag(c.content):      # comment của Page không tag: giữ None
        c.tag_succeeded = tag_ok
    c.error_message = f"kiểm tra {now.astimezone(VN_TZ):%d/%m %H:%M}: {note}"[:500]
    return verdict, note


# ------------------------------------------------------------------ kiểm tra bằng acc xem (G2)
def viewer_targets(db, post: Post) -> list[Comment]:
    """Comment do acc đăng trên bài này mà acc xem kiểm tra được (đã lên Facebook, có link)."""
    return (db.query(Comment)
            .filter(Comment.post_id == post.id, Comment.strategy != "api",
                    Comment.status.in_(VIEWER_VERIFIABLE), Comment.comment_url.isnot(None))
            .order_by(Comment.id).all())


def pick_viewer(db, post: Post, exclude_ids: set[int], only_id: int | None = None) -> tuple[Account | None, str]:
    """(acc xem, ghi chú). Không có acc phù hợp -> (None, lý do). only_id: chỉ xét đúng acc này (script chọn tay),
    vẫn phải qua đủ điều kiện như khi tự chọn."""
    now = datetime.now(timezone.utc)
    busy_c = db.query(Comment.account_id).filter(Comment.status == "running", Comment.account_id.isnot(None))
    busy_s = db.query(Share.account_id).filter(Share.status == "running", Share.account_id.isnot(None))
    q = db.query(Account).filter(
        Account.status == "active",
        ~Account.id.in_(busy_c), ~Account.id.in_(busy_s),
        or_(Account.rate_limit_until.is_(None), Account.rate_limit_until < now),
    )
    if exclude_ids:
        q = q.filter(~Account.id.in_(exclude_ids))
    if only_id is not None:
        q = q.filter(Account.id == only_id)
    where = "bài Page"
    if post.source == GROUP_SOURCE:
        grp = db.query(Group).filter(Group.fb_group_id == post.fb_group_id).first() if post.fb_group_id else None
        if grp is None:
            return None, f"không thấy group của bài (fb_group_id={post.fb_group_id}) trong bảng groups"
        sharer = db.query(Share.account_id).filter(Share.share_url == post.url, Share.account_id.isnot(None))
        q = q.filter(Account.id.in_(gm.member_ids(db, grp.id)), ~Account.id.in_(sharer))
        where = f"group '{grp.name or grp.fb_group_id}'"
    acc = q.order_by(Account.last_used_at.asc().nullsfirst(), Account.id).first()
    if acc is None:
        who = f"acc #{only_id} không dùng làm acc xem được" if only_id is not None else "không có acc xem phù hợp"
        return None, (f"{who} cho {where} (cần acc active, không bận, không phải người đăng"
                      + (", đã vào group, không phải acc share bài" if post.source == GROUP_SOURCE else "") + ")")
    return acc, f"acc xem #{acc.id}"


def apply_viewer_result(c: Comment, res, viewer: Account, now: datetime) -> str:
    """Ghi kết quả 1 comment (res = fb_comment_check.CommentCheckResult). Trả verdict. Chưa commit."""
    stamp = f"kiểm tra bằng acc #{viewer.id} lúc {now.astimezone(VN_TZ):%d/%m %H:%M}"
    if res.verdict in ("checkpoint", "logged_out"):
        return res.verdict                       # lỗi của acc xem, không nói gì về comment
    c.verify_attempts = (c.verify_attempts or 0) + 1
    if res.verdict == "visible":
        c.status, c.verified_at = "posted", now
        if res.tag_ok is not None and wants_tag(c.content):
            c.tag_succeeded = res.tag_ok
    elif res.verdict == "not_visible":
        c.verified_at = now
        if c.status != "hidden":                 # 'hidden' (Graph biết chắc còn nhưng bị ẩn) cụ thể hơn
            c.status = "not_visible"
    else:                                         # post_unavailable / unknown: chưa đủ chắc, giữ trạng thái
        stamp += " (chưa kết luận, giữ trạng thái)"
    c.error_message = f"{stamp}: {res.note}"[:500]
    return res.verdict


async def verify_post_with_viewer(db, post: Post, check=None, viewer_id: int | None = None,
                                  apply: bool = True) -> dict:
    """Kiểm tra mọi comment của acc trên 1 bài bằng 1 acc xem, ghi DB, commit.
    Trả {"viewer": id|None, "note": str, "counts": {verdict: n}, "details": [...]}.
    check = hàm kiểm tra (test thay bằng hàm giả) · viewer_id = chọn tay acc xem ·
    apply=False: chỉ tính ra kết quả SẼ ghi rồi huỷ (rollback) — TRỪ trạng thái acc xem: acc xem bị checkpoint /
    đăng xuất thì vẫn ghi 'checkpoint' (plan 0.1)."""
    if check is None:
        from app.browser.fb_comment_check import check_comments   # import muộn: kéo theo Playwright
        check = check_comments
    targets = viewer_targets(db, post)
    if not targets:
        return {"viewer": None, "note": "không có comment của acc cần kiểm tra trên bài này", "counts": {},
                "details": []}
    viewer, note = pick_viewer(db, post, {c.account_id for c in targets if c.account_id}, only_id=viewer_id)
    if viewer is None:
        return {"viewer": None, "note": note, "counts": {}, "details": []}
    results = await check(viewer, [(c.comment_url, c.comment_id) for c in targets])
    now = datetime.now(timezone.utc)
    counts: dict[str, int] = {}
    details = []
    for c, res in zip(targets, results):
        before = c.status
        v = apply_viewer_result(c, res, viewer, now)
        counts[v] = counts.get(v, 0) + 1
        details.append({"comment": c.id, "account": c.account_id, "verdict": v, "tag_ok": res.tag_ok,
                        "before": before, "after": c.status, "note": res.note})
    viewer.last_used_at = now
    blocked = next((r for r in results if r.verdict in ("checkpoint", "logged_out")), None)
    if blocked:
        note += f" → chuyển 'checkpoint' ({blocked.note})"
    viewer_id = viewer.id
    if apply:
        if blocked:
            viewer.status = "checkpoint"
        db.commit()
    else:
        db.rollback()                 # chạy thử: huỷ mọi thay đổi về comment / last_used_at ...
        if blocked:                   # ... nhưng acc xem hỏng là sự thật về acc, không phải phỏng đoán:
            v = db.get(Account, viewer_id)   # luôn ghi để không ai dùng lại acc đã chết (lỗi acc #6, 23/12)
            v.status = "checkpoint"
            db.commit()
    return {"viewer": viewer_id, "note": note, "counts": counts, "details": details,
            "viewer_blocked": bool(blocked)}
