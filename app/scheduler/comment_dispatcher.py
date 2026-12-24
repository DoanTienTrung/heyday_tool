"""
Comment dispatcher (Task 2 — E1, E3): chọn việc, KHÔNG mở browser.

Với mỗi bài cần comment (posts.comment_status IS NULL, bài còn mới):
  - Bài Page (heyday_page): 1 comment do Page đăng qua API + (N-1) comment do acc đăng bằng trình duyệt.
  - Bài group (group_post): N comment do acc đăng bằng trình duyệt; ưu tiên acc đã vào group,
    thiếu thì lấy acc chưa vào nhưng còn lượt join hôm nay (worker join trước khi comment).
  - Nội dung lấy từ kho AI của bài (comment_cache.pick_comments: 1 lần gọi AI cho cả bài).
  - Tạo Comment(status='pending') có scheduled_at giãn cách, nối tiếp hàng đợi comment.
  - posts.comment_status = 'dispatched'; finalize_comment_posts() chuyển 'done' khi mọi comment xong.

Chọn acc: active, hết rate limit, nghỉ đủ ACCOUNT_COOLDOWN_HOURS từ thao tác gần nhất (last_action_at: share,
comment hay bấm tham gia — mốc nghỉ chung, plan 3.2), chưa chạm MAX_DAILY_COMMENT_PER_ACC và MAX_ACTIONS_PER_ACC_DAY,
chưa comment bài này, không có comment pending/running khác và không có share sắp chạy (acc đang bận)
-> 2 bài liên tiếp không trùng acc.
"""
import random
from datetime import datetime, timedelta, timezone

from loguru import logger
from sqlalchemy import func, or_

from app.ai.comment_cache import pick_comments
from app.config import get_settings
from app.db.models import Account, Comment, Group, Post, Share
from app.scheduler.dispatcher import VN_TZ, actions_left, busy_with_share, reset_daily_if_needed
from app.scheduler import active_hours, ramp_up
from app.workers import group_membership as gm

ACTIVE_COMMENT_STATUSES = ("pending", "running")
PAGE_SOURCE = "heyday_page"
GROUP_SOURCE = "group_post"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _post_group(db, post: Post) -> Group | None:
    return db.query(Group).filter(Group.fb_group_id == post.fb_group_id).first()


def select_comment_accounts(db, post: Post, n: int) -> list[Account]:
    s = get_settings()
    if n <= 0:
        return []
    now = _now()
    cooldown_edge = now - timedelta(hours=s.ACCOUNT_COOLDOWN_HOURS)     # mốc nghỉ chung (plan 3.2)
    used = db.query(Comment.account_id).filter(Comment.post_id == post.id, Comment.account_id.isnot(None))
    busy = db.query(Comment.account_id).filter(Comment.status.in_(ACTIVE_COMMENT_STATUSES),
                                               Comment.account_id.isnot(None))
    q = db.query(Account).filter(
        Account.status == "active",
        ~Account.id.in_(used),
        ~Account.id.in_(busy),
        ~Account.id.in_(busy_with_share(db)),     # sắp share -> không xếp comment sát ngay
        or_(Account.rate_limit_until.is_(None), Account.rate_limit_until < now),
        or_(Account.last_action_at.is_(None), Account.last_action_at < cooldown_edge),
    )
    members: set[int] = set()
    if post.source == GROUP_SOURCE:
        grp = _post_group(db, post)
        if grp is None:
            logger.warning(f"Post {post.id}: không thấy group fb_group_id={post.fb_group_id} trong bảng groups")
            return []
        # bài do acc mình share vào group: acc share không tự comment bài của chính nó
        sharer = db.query(Share.account_id).filter(Share.share_url == post.url)
        q = q.filter(~Account.id.in_(sharer), ~Account.id.in_(gm.cannot_join_ids(db, grp.id)))
        members = {i for (i,) in gm.member_ids(db, grp.id).all()}
    ok = []
    for a in q.all():
        reset_daily_if_needed(a, now)
        if (a.daily_comment_count or 0) >= ramp_up.limits_for(a, now).comment or actions_left(db, a, now) <= 0:
            continue
        # bài group: acc chưa vào group chỉ được chọn khi còn lượt join hôm nay (worker sẽ join trước khi comment)
        if post.source == GROUP_SOURCE and a.id not in members and gm.join_quota_left(db, a.id) <= 0:
            continue
        ok.append(a)
    # bài group: acc đã vào group đứng trước; rồi acc lâu chưa làm gì đứng trước
    ok.sort(key=lambda a: (a.id not in members if post.source == GROUP_SOURCE else False,
                           a.last_action_at is not None, a.last_action_at or now, a.id))
    return ok[:n]


def _needs_api(db, post: Post) -> bool:
    """Bài Page chỉ cần 1 comment API: chưa có comment API nào đang chờ / đã đăng."""
    if post.source != PAGE_SOURCE or not get_settings().FB_PAGE_ACCESS_TOKEN:
        return False
    return db.query(Comment.id).filter(
        Comment.post_id == post.id, Comment.strategy == "api",
        Comment.status.in_(ACTIVE_COMMENT_STATUSES + ("posted",)),
    ).first() is None


def dispatch_comments(db, post: Post, n: int | None = None,
                      delay_min: float | None = None, jitter_min: float | None = None) -> list[Comment]:
    """Tạo tối đa n Comment pending cho 1 bài. Trả về danh sách vừa tạo (đã commit)."""
    s = get_settings()
    if n is None:
        n = s.N_COMMENTS_PER_GROUP_POST if post.source == GROUP_SOURCE else s.N_COMMENTS_PER_POST
    delay = s.COMMENT_DELAY_MINUTES if delay_min is None else delay_min
    jitter = s.COMMENT_JITTER_MINUTES if jitter_min is None else jitter_min
    if post.source not in (PAGE_SOURCE, GROUP_SOURCE):
        logger.warning(f"Post {post.id}: source '{post.source}' không hỗ trợ comment")
        return []

    use_api = n > 0 and _needs_api(db, post)
    accs = select_comment_accounts(db, post, n - (1 if use_api else 0))
    jobs: list[tuple[str, Account | None]] = ([("api", None)] if use_api else []) + [("browser", a) for a in accs]
    if len(jobs) < n:
        logger.warning(f"Post {post.id}: cần {n} comment, chỉ xếp được {len(jobs)} "
                       f"(api={int(use_api)}, acc={len(accs)})")
    if not jobs:
        return []

    # comment API đứng tên Page -> giọng Page; acc -> giọng người dùng
    n_browser = sum(1 for st, _ in jobs if st == "browser")
    page_texts = pick_comments(db, post, 1, voice="page") if use_api else []
    cust_texts = pick_comments(db, post, n_browser) if n_browser else []
    if use_api and not page_texts:
        jobs = [j for j in jobs if j[0] != "api"]
    browser_jobs = [j for j in jobs if j[0] == "browser"][:len(cust_texts)]
    if n_browser > len(cust_texts):
        logger.warning(f"Post {post.id}: chỉ có {len(cust_texts)} nội dung cho {n_browser} comment acc")
    jobs = ([("api", None)] if page_texts else []) + browser_jobs
    texts = page_texts[:1] + cust_texts[:len(browser_jobs)]
    if not jobs:
        logger.warning(f"Post {post.id}: không có nội dung comment nào — giữ nguyên trạng thái")
        return []

    # Nối tiếp hàng đợi comment: không đè lịch của bài trước
    now = _now()
    # Bỏ qua comment bị dời lịch (chờ sau khi vào group — 3.4, chờ acc nghỉ — 3.2)
    last = db.query(func.max(Comment.scheduled_at)).filter(
        Comment.status == "pending", gm.not_waiting(Comment.error_message)).scalar()
    t = max(now, last) if last else now

    def step() -> timedelta:
        return timedelta(minutes=delay + random.uniform(0, jitter))

    created: list[Comment] = []
    for (strategy, acc), text in zip(jobs, texts):
        t += step()
        if acc is not None:          # plan 3.3: comment của acc không rơi vào đêm (comment Page qua API thì không cần)
            t = active_hours.clamp(t)
        c = Comment(post_id=post.id, account_id=acc.id if acc else None, strategy=strategy, content=text,
                    tag_page_id=s.TAG_PAGE_ID, status="pending", scheduled_at=t)
        db.add(c)
        db.flush()
        created.append(c)
        who = "Page (API)" if acc is None else f"acc#{acc.id} {acc.fb_uid}"
        logger.info(f"  💬 Comment#{c.id} {who} lúc {t.astimezone(VN_TZ):%H:%M:%S}")
    post.comment_status = "dispatched"
    db.commit()
    logger.info(f"✅ Post {post.id}: tạo {len(created)} comment pending")
    return created


def dispatch_new_comment_posts(db) -> int:
    """Quét bài chưa xếp comment (comment_status NULL) đăng trong COMMENT_POST_MAX_AGE_HOURS giờ."""
    s = get_settings()
    edge = _now() - timedelta(hours=s.COMMENT_POST_MAX_AGE_HOURS)
    posts = (db.query(Post)
             .filter(Post.comment_status.is_(None),
                     Post.source.in_((PAGE_SOURCE, GROUP_SOURCE)),
                     func.coalesce(Post.published_at, Post.detected_at) >= edge)
             .order_by(Post.detected_at).all())
    done = 0
    for p in posts:
        try:
            if dispatch_comments(db, p):
                done += 1
        except Exception as e:                       # 1 bài lỗi (AI, DB...) không chặn các bài sau
            db.rollback()
            logger.error(f"Post {p.id}: xếp comment lỗi — {type(e).__name__}: {str(e)[:150]}")
    return done


def finalize_comment_posts(db) -> int:
    """Bài comment_status='dispatched' mà không còn comment pending/running → 'done'."""
    n = 0
    for p in db.query(Post).filter(Post.comment_status == "dispatched").all():
        busy = db.query(Comment.id).filter(Comment.post_id == p.id,
                                           Comment.status.in_(ACTIVE_COMMENT_STATUSES)).first()
        if not busy:
            p.comment_status = "done"
            n += 1
    db.commit()
    return n
