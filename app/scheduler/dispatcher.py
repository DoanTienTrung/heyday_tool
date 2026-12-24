"""
Dispatcher: chọn việc, KHÔNG mở browser.

Với mỗi bài mới (posts.status='new'):
  1. chọn N group phù hợp
  2. chọn N acc phù hợp (mỗi group 1 acc khác nhau)
  3. tạo N dòng Share(status='pending') có scheduled_at giãn đều
  4. đánh dấu bài 'dispatched'
Worker (app/workers/share_worker.py) sẽ nhặt các dòng pending để chạy.
"""
import random
from datetime import datetime, timedelta, timezone

from loguru import logger
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.db.models import Account, Comment, Group, Post, Share
from app.scheduler import active_hours, ramp_up
from app.workers import group_membership as gm

VN_TZ = timezone(timedelta(hours=7))
MAX_JOIN_FAILS = 3
ACTIVE_SHARE_STATUSES = ("pending", "running")   # chưa ở trạng thái cuối
OK_STATUSES = ("shared", "shared_no_link", "pending_approval")   # share đã gửi vào group
REJECT_STATUSES = ("rejected_by_group", "removed_by_group")     # admin group từ chối / gỡ bài


def record_share_outcome(grp: Group, old_status: str | None, new_status: str) -> None:
    """
    Gọi mỗi khi đổi Share.status sang kết quả cuối (worker / verify).
    Bị từ chối/gỡ lần đầu → group.fail_count += 1 (đếm 1 lần cho mỗi share, verify lại không đếm trùng).
    """
    if new_status in REJECT_STATUSES and old_status not in REJECT_STATUSES:
        grp.fail_count = (grp.fail_count or 0) + 1
    if new_status in ("pending_approval",) + REJECT_STATUSES:
        grp.requires_approval = True


def reset_daily_if_needed(acc: Account, now: datetime | None = None) -> None:
    """Reset bộ đếm share/comment theo ngày (mốc 00:00 giờ VN)."""
    now = now or datetime.now(timezone.utc)
    midnight_vn = now.astimezone(VN_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    if acc.daily_reset_at is None or acc.daily_reset_at < midnight_vn:
        acc.daily_share_count = 0
        acc.daily_comment_count = 0
        acc.daily_reset_at = now


# ---------------------------------------------------------------- mốc nghỉ chung + trần thao tác / ngày (plan 3.2)
def _midnight_vn(now: datetime) -> datetime:
    return now.astimezone(VN_TZ).replace(hour=0, minute=0, second=0, microsecond=0)


def actions_today(db, acc: Account, now: datetime | None = None) -> int:
    """Tổng thao tác hôm nay (mốc 00:00 giờ VN): share + comment đã làm + số lần bấm tham gia group. Không ghi DB."""
    now = now or datetime.now(timezone.utc)
    fresh = acc.daily_reset_at is not None and acc.daily_reset_at >= _midnight_vn(now)
    done = (acc.daily_share_count or 0) + (acc.daily_comment_count or 0) if fresh else 0
    return done + gm.joins_today(db, acc.id, now)


def actions_left(db, acc: Account, now: datetime | None = None) -> int:
    return max(0, ramp_up.limits_for(acc, now).actions - actions_today(db, acc, now))   # trần theo tuổi acc (T1)


def rest_until(acc: Account, now: datetime | None = None) -> datetime | None:
    """Acc chưa nghỉ đủ ACCOUNT_COOLDOWN_HOURS từ thao tác gần nhất -> lúc được làm tiếp; rảnh -> None."""
    if acc.last_action_at is None:
        return None
    t = acc.last_action_at + timedelta(hours=get_settings().ACCOUNT_COOLDOWN_HOURS)
    return t if t > (now or datetime.now(timezone.utc)) else None


def busy_with_comment(db):
    """Subquery acc đang có comment sắp chạy / đang chạy (không tính comment bị dời lịch xa)."""
    return db.query(Comment.account_id).filter(
        Comment.status.in_(("pending", "running")), Comment.account_id.isnot(None),
        gm.not_waiting(Comment.error_message))


def busy_with_share(db):
    """Subquery acc đang có share sắp chạy / đang chạy (không tính share bị dời lịch xa)."""
    return db.query(Share.account_id).filter(
        Share.status.in_(ACTIVE_SHARE_STATUSES), gm.not_waiting(Share.error_message))


def select_groups(db, post: Post, n: int, group_like: list[str] | None = None,
                  max_candidates: int | None = None) -> list[Group]:
    """
    Tối đa `max_candidates` group `candidate` (mặc định MAX_CANDIDATE_GROUPS_PER_POST; worker tự xin vào trước khi
    share) và không quá một nửa số group của bài (n=1 -> 0, n=2 -> 1), các suất còn lại là group `active`. Không đủ group active thì không lấy thêm candidate bù vào.
    Bỏ: group vừa share (cooldown) hoặc đang có share pending/running, join fail nhiều, fail_count >= GROUP_MAX_FAIL,
        bị từ chối/gỡ >= GROUP_MAX_REJECTS lần trong GROUP_REJECT_LOOKBACK_DAYS ngày, đã có Share của bài này.
    """
    s = get_settings()
    now = datetime.now(timezone.utc)
    cooldown_edge = now - timedelta(minutes=s.GROUP_COOLDOWN_MINUTES)
    reject_edge = now - timedelta(days=s.GROUP_REJECT_LOOKBACK_DAYS)

    already = db.query(Share.group_id).filter(Share.post_id == post.id)
    busy_groups = db.query(Share.group_id).filter(Share.status.in_(ACTIVE_SHARE_STATUSES))
    rejected_recently = (
        db.query(Share.group_id)
        .filter(Share.status.in_(REJECT_STATUSES),
                func.coalesce(Share.shared_at, Share.scheduled_at) >= reject_edge)
        .group_by(Share.group_id)
        .having(func.count(Share.id) >= s.GROUP_MAX_REJECTS)
    )
    if max_candidates is None:
        max_candidates = s.MAX_CANDIDATE_GROUPS_PER_POST
    statuses = ("active", "candidate") if max_candidates > 0 else ("active",)
    q = db.query(Group).filter(
        Group.status.in_(statuses),
        Group.join_fail_count < MAX_JOIN_FAILS,
        func.coalesce(Group.fail_count, 0) < s.GROUP_MAX_FAIL,
        or_(Group.last_share_at.is_(None), Group.last_share_at < cooldown_edge),
        ~Group.id.in_(already),
        ~Group.id.in_(busy_groups),          # đang có share pending/running → tránh share dồn vào 1 group
        ~Group.id.in_(rejected_recently),
    )
    keywords = [k.strip() for k in (group_like or []) if k and k.strip()]
    if keywords:   # tên group chứa BẤT KỲ từ khóa nào (không phân biệt hoa/thường)
        q = q.filter(or_(*[Group.name.ilike(f"%{k}%") for k in keywords]))
    rank = lambda g: (1 if g.requires_approval else 0, g.join_fail_count or 0, g.id)
    groups = q.all()
    cands = sorted((g for g in groups if g.status == "candidate"), key=rank)[:min(max_candidates, n // 2)]
    actives = sorted((g for g in groups if g.status == "active"), key=rank)[:n - len(cands)]
    return actives + cands


def select_accounts(db, post: Post, n: int, uids: list[str] | None = None) -> list[Account]:
    """Acc active, nghỉ đủ ACCOUNT_COOLDOWN_HOURS từ thao tác gần nhất (share/comment/join — plan 3.2), không có share
    hay comment đang xếp hàng, chưa chạm trần share/ngày và trần tổng thao tác/ngày, chưa share bài này;
    acc lâu chưa làm gì đứng trước."""
    s = get_settings()
    now = datetime.now(timezone.utc)
    cooldown_edge = now - timedelta(hours=s.ACCOUNT_COOLDOWN_HOURS)

    used = db.query(Share.account_id).filter(Share.post_id == post.id)
    busy_accounts = db.query(Share.account_id).filter(Share.status.in_(ACTIVE_SHARE_STATUSES))
    q = db.query(Account).filter(
        Account.status == "active",
        ~Account.id.in_(used),
        ~Account.id.in_(busy_accounts),      # đang có share pending/running → cooldown tính cả share đang xếp hàng
        ~Account.id.in_(busy_with_comment(db)),   # sắp comment -> không xếp share sát ngay (mốc nghỉ chung)
        or_(Account.rate_limit_until.is_(None), Account.rate_limit_until < now),
        or_(Account.last_action_at.is_(None), Account.last_action_at < cooldown_edge),
    )
    if uids:
        q = q.filter(Account.fb_uid.in_(uids))
    accs = q.all()
    ok = []
    for a in accs:
        reset_daily_if_needed(a, now)
        if (a.daily_share_count or 0) < ramp_up.limits_for(a, now).share and actions_left(db, a, now) > 0:
            ok.append(a)
    ok.sort(key=lambda a: (a.last_action_at is not None, a.last_action_at or now, a.id))
    return ok[:n]


def dispatch_post(db, post: Post, n_groups: int,
                  delay_min: float | None = None,
                  jitter_min: float | None = None,
                  group_like: list[str] | None = None,
                  uids: list[str] | None = None) -> list[Share]:
    """
    Tạo tối đa n_groups Share pending cho 1 bài. Trả về danh sách Share vừa tạo.
    group_like: chỉ lấy group có tên chứa 1 trong các từ khóa; uids: chỉ dùng các acc này.
    """
    s = get_settings()
    delay = s.SHARE_DELAY_MINUTES if delay_min is None else delay_min
    jitter = s.SHARE_JITTER_MINUTES if jitter_min is None else jitter_min

    groups = select_groups(db, post, n_groups, group_like)
    accs = select_accounts(db, post, len(groups) + 50, uids)    # lấy dư để ghép acc hợp với group candidate
    pairs = pair_accounts(db, groups, accs)
    if len(pairs) < len(groups):
        logger.warning(f"Post {post.id}: chỉ ghép được {len(pairs)}/{len(groups)} group "
                       f"(có {len(accs)} acc rảnh) → dùng {len(pairs)} cặp")
    if not pairs:
        logger.warning(f"Post {post.id}: không chọn được cặp (acc, group) nào — giữ nguyên status")
        return []
    return _create_shares(db, post, pairs, delay, jitter)


def pair_accounts(db, groups: list[Group], accs: list[Account]) -> list[tuple[Group, Account]]:
    """
    Mỗi group 1 acc khác nhau, acc lâu chưa dùng trước.
    Group candidate (acc phải xin vào): ưu tiên acc đã là thành viên; không thì acc còn suất xin vào hôm nay
    (MAX_DAILY_JOIN_PER_ACC) và chưa từng bị chờ duyệt / từ chối ở group đó. Không có acc hợp -> bỏ group.
    Group candidate được ghép trước để không bị group active lấy mất acc phù hợp.
    """
    from app.workers import group_membership as gm     # import muộn: tránh vòng import worker <-> dispatcher
    pool = list(accs)
    quota: dict[int, int] = {}
    pairs: dict[int, tuple[Group, Account]] = {}
    for g in (g for g in groups if g.status == "candidate"):
        members = {r[0] for r in gm.member_ids(db, g.id).all()}
        blocked = {r[0] for r in gm.cannot_join_ids(db, g.id).all()}
        pick = next((a for a in pool if a.id in members), None)
        if pick is None:
            for a in pool:
                if a.id in blocked:
                    continue
                if quota.setdefault(a.id, gm.join_quota_left(db, a.id)) > 0:
                    pick = a
                    quota[a.id] -= 1
                    break
        if pick is None:
            logger.info(f"  ⏭️ group candidate '{g.name}': không có acc còn suất xin vào hôm nay — bỏ qua")
            continue
        pool.remove(pick)
        pairs[g.id] = (g, pick)
    for g in (g for g in groups if g.status != "candidate"):
        if not pool:
            break
        pairs[g.id] = (g, pool.pop(0))
    return [pairs[g.id] for g in groups if g.id in pairs]     # giữ thứ tự: active trước, candidate sau


def dispatch_pairs(db, post: Post, pairs: list[tuple[Group, Account]],
                   delay_min: float | None = None, jitter_min: float | None = None) -> list[Share]:
    """Share có chọn lọc: người dùng tự chọn từng cặp (group, acc). Vẫn xếp lịch nối tiếp hàng đợi."""
    s = get_settings()
    delay = s.SHARE_DELAY_MINUTES if delay_min is None else delay_min
    jitter = s.SHARE_JITTER_MINUTES if jitter_min is None else jitter_min
    if not pairs:
        return []
    return _create_shares(db, post, pairs, delay, jitter)


def _create_shares(db, post: Post, pairs, delay: float, jitter: float) -> list[Share]:
    # Nối tiếp hàng đợi: bắt đầu sau share pending muộn nhất (không đè lịch của lần dispatch trước)
    now = datetime.now(timezone.utc)
    # Bỏ qua share bị dời lịch (chờ sau khi vào group — 3.4, chờ acc nghỉ — 3.2) — không thì bài mới bị đẩy lùi theo
    last = db.query(func.max(Share.scheduled_at)).filter(
        Share.status == "pending", gm.not_waiting(Share.error_message)).scalar()
    base = max(now, last) if last else now

    def step() -> timedelta:
        return timedelta(minutes=delay + random.uniform(0, jitter))

    created: list[Share] = []
    t = base + step()
    for grp, acc in pairs:
        t = active_hours.clamp(t)    # plan 3.3: rơi vào đêm -> đầu giờ hoạt động; các share sau nối tiếp từ đó
        try:
            with db.begin_nested():   # savepoint: trùng cặp chỉ bỏ qua cặp đó
                share = Share(
                    post_id=post.id, account_id=acc.id, group_id=grp.id,
                    status="pending", scheduled_at=t,
                )
                db.add(share)
                db.flush()
        except IntegrityError:
            logger.info(f"Bỏ qua cặp trùng post={post.id} acc={acc.id} group={grp.id}")
            continue
        created.append(share)
        logger.info(f"  📌 Share#{share.id} acc={acc.fb_uid} → group='{grp.name}' lúc {t.astimezone(VN_TZ):%H:%M:%S}")
        t += step()

    if created:
        post.status = "dispatched"
    db.commit()
    logger.info(f"✅ Post {post.id}: tạo {len(created)} share pending")
    return created


# ---------------------------------------------------------------- lý do không dùng được (cho giao diện)
def _vn_time(dt: datetime) -> str:
    local = dt.astimezone(VN_TZ)
    today = datetime.now(VN_TZ).date()
    return local.strftime("%H:%M") if local.date() == today else local.strftime("%H:%M %d/%m")


def group_block_reason(db, post: Post, grp: Group, now: datetime | None = None) -> str | None:
    """None = chọn được cho bài này. Cùng luật với select_groups, nhưng cho phép group 'candidate' (worker tự join)."""
    s = get_settings()
    now = now or datetime.now(timezone.utc)
    if grp.status == "disabled":
        return "đã tắt (disabled)"
    if (grp.join_fail_count or 0) >= MAX_JOIN_FAILS:
        return "không vào được nhóm nhiều lần"
    if db.query(Share.id).filter(Share.post_id == post.id, Share.group_id == grp.id).first():
        return "đã share bài này"
    if db.query(Share.id).filter(Share.group_id == grp.id, Share.status.in_(ACTIVE_SHARE_STATUSES)).first():
        return "đang có share chờ chạy"
    reject_edge = now - timedelta(days=s.GROUP_REJECT_LOOKBACK_DAYS)
    n_rej = (db.query(func.count(Share.id))
             .filter(Share.group_id == grp.id, Share.status.in_(REJECT_STATUSES),
                     func.coalesce(Share.shared_at, Share.scheduled_at) >= reject_edge).scalar())
    if n_rej >= s.GROUP_MAX_REJECTS:
        return f"từng từ chối / gỡ bài ({n_rej} lần trong {s.GROUP_REJECT_LOOKBACK_DAYS} ngày)"
    if (grp.fail_count or 0) >= s.GROUP_MAX_FAIL:
        return f"lỗi nhiều ({grp.fail_count} lần)"
    if grp.last_share_at:
        free_at = grp.last_share_at + timedelta(minutes=s.GROUP_COOLDOWN_MINUTES)
        if free_at > now:
            return f"đang nghỉ đến {_vn_time(free_at)}"
    return None


def account_block_reason(db, post: Post, acc: Account, now: datetime | None = None) -> str | None:
    """None = chọn được cho bài này. Cùng luật với select_accounts. Không ghi DB."""
    s = get_settings()
    now = now or datetime.now(timezone.utc)
    if acc.status != "active":
        return f"đang {acc.status}"
    if db.query(Share.id).filter(Share.post_id == post.id, Share.account_id == acc.id).first():
        return "đã share bài này"
    if db.query(Share.id).filter(Share.account_id == acc.id, Share.status.in_(ACTIVE_SHARE_STATUSES)).first():
        return "đang có share chờ chạy"
    if db.query(Comment.id).filter(Comment.account_id == acc.id, Comment.status.in_(("pending", "running")),
                                   gm.not_waiting(Comment.error_message)).first():
        return "đang có comment chờ chạy"
    if acc.rate_limit_until and acc.rate_limit_until > now:
        return f"bị Facebook giới hạn đến {_vn_time(acc.rate_limit_until)}"
    free_at = rest_until(acc, now)
    if free_at:
        return f"đang nghỉ đến {_vn_time(free_at)}"
    daily = 0 if (acc.daily_reset_at is None or acc.daily_reset_at < _midnight_vn(now)) else (acc.daily_share_count or 0)
    lim = ramp_up.limits_for(acc, now)
    if daily >= lim.share:
        return ramp_up.cap_reason(lim, f"đã đủ {lim.share} share hôm nay")
    if actions_left(db, acc, now) <= 0:
        return ramp_up.cap_reason(lim, f"đã đủ {lim.actions} thao tác hôm nay (share + comment + vào group)")
    return None


def dispatch_new_posts(db) -> int:
    """Quét posts.status='new' và dispatch từng bài. Trả về số bài đã dispatch."""
    s = get_settings()
    keywords = [k.strip() for k in s.AUTO_GROUP_KEYWORDS.split(",") if k.strip()] or None
    # Bài của Page (heyday_page) + bài thêm tay trên dashboard (manual) đều được tự chia.
    # Chỉ loại bài tìm trong group (group_post): loại này để comment, không share.
    posts = (db.query(Post).filter(Post.status == "new", Post.source != "group_post")
             .order_by(Post.detected_at).all())
    done = 0
    for p in posts:
        if dispatch_post(db, p, s.N_GROUPS_PER_POST, group_like=keywords):
            done += 1
    return done


def finalize_posts(db) -> int:
    """Bài 'dispatched' mà mọi Share đã ở trạng thái cuối → 'done'."""
    posts = db.query(Post).filter(Post.status == "dispatched").all()
    n = 0
    for p in posts:
        busy = (
            db.query(Share.id)
            .filter(Share.post_id == p.id, Share.status.in_(ACTIVE_SHARE_STATUSES))
            .first()
        )
        if not busy:
            p.status = "done"
            n += 1
    db.commit()
    return n
