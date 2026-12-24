"""Plan 3.4: vào group xong chờ JOIN_TO_ACTION_HOURS mới share / comment trong group đó.
Mốc = account_groups.requested_at (lúc acc bấm tham gia). Chưa đủ giờ -> việc trả về 'pending', dời lịch;
không mở trình duyệt nếu biết trước là phải chờ. Không mở trình duyệt thật (browser_context giả, đếm số lần mở)."""
import asyncio
import contextlib
from datetime import datetime, timedelta, timezone

import pytest

import app.browser.context as ctx
import app.workers.comment_worker as cw
import app.workers.group_membership as gm
import app.workers.share_worker as w
from app.browser.context import use_page
from app.config import get_settings
from app.db.models import Account, AccountGroup, Comment, Group, Post, Share
from app.strategies.browser_comment import BrowserCommentResult

NOW = lambda: datetime.now(timezone.utc)   # noqa: E731


class FakePage:
    def is_closed(self):
        return False

    async def goto(self, url, **kw):
        raise AssertionError("không được ra mạng trong test")


@pytest.fixture
def opens(monkeypatch):
    n = {"opened": 0}

    @contextlib.asynccontextmanager
    async def fake(account, headless=True):
        n["opened"] += 1
        yield FakePage(), None
    monkeypatch.setattr(ctx, "browser_context", fake)
    return n


@pytest.fixture
def hours(monkeypatch):
    monkeypatch.setattr(get_settings(), "JOIN_TO_ACTION_HOURS", 12)
    return 12


def _joined(db, acc_id, grp_id, ago_hours):
    """Acc đã bấm tham gia group cách đây ago_hours giờ."""
    gm.record(db, acc_id, grp_id, "joined")
    t = NOW() - timedelta(hours=ago_hours)
    db.query(AccountGroup).filter(AccountGroup.account_id == acc_id, AccountGroup.group_id == grp_id).update(
        {"requested_at": t})
    db.get(Account, acc_id).last_action_at = t        # bấm tham gia là thao tác gần nhất (plan 3.2)
    db.flush()


# ------------------------------------------------------------------ action_ready_at

@pytest.fixture
def pair(db):
    G = Group(fb_group_id="t_jw_g0", name="TEST jw0", url="https://www.facebook.com/groups/t_jw_g0",
              status="active", fail_count=0, join_fail_count=0)
    A = Account(fb_uid="t_jw_A0", status="active")
    db.add_all([G, A]); db.flush()
    return db, A, G


def test_ready_none_without_join_record(pair, hours):
    db, A, G = pair
    assert gm.action_ready_at(db, A.id, G.id) is None             # vào từ trước (không có mốc) -> không chờ


def test_ready_after_recent_join(pair, hours):
    db, A, G = pair
    _joined(db, A.id, G.id, ago_hours=1)
    ready = gm.action_ready_at(db, A.id, G.id)
    assert ready is not None and abs((ready - NOW()) - timedelta(hours=11)) < timedelta(minutes=1)


def test_ready_none_after_enough_hours(pair, hours):
    db, A, G = pair
    _joined(db, A.id, G.id, ago_hours=12.1)
    assert gm.action_ready_at(db, A.id, G.id) is None


def test_ready_none_when_disabled(pair, monkeypatch):
    db, A, G = pair
    _joined(db, A.id, G.id, ago_hours=0)
    monkeypatch.setattr(get_settings(), "JOIN_TO_ACTION_HOURS", 0)
    assert gm.action_ready_at(db, A.id, G.id) is None


def test_default_is_12_hours():
    from app.config import Settings
    assert Settings.model_fields["JOIN_TO_ACTION_HOURS"].default == 12


# ------------------------------------------------------------------ share worker

@pytest.fixture
def share_env(db):
    G = Group(fb_group_id="t_jw_g", name="TEST jw", url="https://www.facebook.com/groups/t_jw_g",
              status="candidate", fail_count=0, join_fail_count=0)
    A = Account(fb_uid="t_jw_A", status="active")
    P = Post(source="heyday_page", fb_post_id="t_jw_p", url="https://x/t_jw_p", content="Bài", status="dispatched")
    db.add_all([G, A, P]); db.commit()
    sh = Share(post_id=P.id, account_id=A.id, group_id=G.id, status="running",
               scheduled_at=NOW(), claimed_at=NOW())
    db.add(sh); db.flush()
    return db, sh, A, G, P


def _share_steps(monkeypatch, join_status="joined"):
    used = []

    async def fj(acc, url, shared=None):
        async with use_page(acc, shared):
            used.append("join")
        return {"status": join_status, "note": ""}

    async def fs(acc, url, group, shared=None):
        async with use_page(acc, shared):
            used.append("share")
        return {"success": True, "status": "shared", "share_url": None}

    async def fv(acc, gid, tag, shared=None):
        async with use_page(acc, shared):
            used.append("verify")
        return "posted", "giả", "https://www.facebook.com/groups/t_jw_g/posts/9/"
    monkeypatch.setattr(w, "join_group", fj)
    monkeypatch.setattr(w, "share_to_group", fs)
    monkeypatch.setattr(w, "check_share_status", fv)
    return used


def test_share_recent_member_deferred_without_browser(share_env, opens, hours, monkeypatch):
    db, sh, A, G, P = share_env
    _joined(db, A.id, G.id, ago_hours=2)
    used = _share_steps(monkeypatch)
    asyncio.run(w.process_job(db, sh, "t"))
    assert used == [] and opens["opened"] == 0                     # biết trước phải chờ -> không mở trình duyệt
    assert sh.status == "pending" and sh.claimed_at is None
    assert abs((sh.scheduled_at - NOW()) - timedelta(hours=10)) < timedelta(minutes=1)
    assert "chờ 12h" in sh.error_message
    assert w.claim_job(db, post_id=P.id) is None                   # chưa tới giờ -> worker không nhận lại


def test_share_fresh_join_then_deferred(share_env, opens, hours, monkeypatch):
    db, sh, A, G, P = share_env
    used = _share_steps(monkeypatch, join_status="joined")
    asyncio.run(w.process_job(db, sh, "t"))
    assert used == ["join"] and opens["opened"] == 1               # vào group xong dừng, không share ngay
    assert sh.status == "pending" and sh.join_status == "joined"
    assert abs((sh.scheduled_at - NOW()) - timedelta(hours=12)) < timedelta(minutes=1)
    assert gm.is_member(db, A.id, G.id) and gm.joins_today(db, A.id) == 1


def test_share_after_wait_shares(share_env, opens, hours, monkeypatch):
    db, sh, A, G, P = share_env
    _joined(db, A.id, G.id, ago_hours=13)
    used = _share_steps(monkeypatch, join_status="already_member")
    asyncio.run(w.process_job(db, sh, "t"))
    assert used == ["join", "share", "verify"] and sh.status == "shared"


def test_share_old_member_without_record_shares(share_env, opens, hours, monkeypatch):
    db, sh, A, G, P = share_env
    P_old = Post(source="heyday_page", fb_post_id="t_jw_p_old", url="https://x/t_jw_p_old", content="Bài cũ",
                 status="done")
    db.add(P_old); db.flush()
    db.add(Share(post_id=P_old.id, account_id=A.id, group_id=G.id, status="shared", join_status="joined",
                 scheduled_at=NOW() - timedelta(days=3)))           # vào group từ lần share cũ, không có mốc join
    db.flush()
    assert gm.is_member(db, A.id, G.id) and gm.joined_at(db, A.id, G.id) is None
    used = _share_steps(monkeypatch, join_status="already_member")
    asyncio.run(w.process_job(db, sh, "t"))
    assert used == ["join", "share", "verify"] and sh.status == "shared"


def test_share_defer_keeps_network_retry_mark(share_env, opens, hours, monkeypatch):
    db, sh, A, G, P = share_env
    sh.error_message = f"{w.NETWORK_RETRY_MARK} join: net::ERR_TIMED_OUT"
    _joined(db, A.id, G.id, ago_hours=1)
    asyncio.run(w.process_job(db, sh, "t"))
    assert sh.status == "pending" and sh.error_message.startswith(w.NETWORK_RETRY_MARK)


# ------------------------------------------------------------------ comment worker (bài trong group)

@pytest.fixture
def cmt_env(db):
    G = Group(fb_group_id="t_jw_cg", name="TEST jw c", url="https://www.facebook.com/groups/t_jw_cg",
              status="active", fail_count=0, join_fail_count=0)
    A = Account(fb_uid="t_jw_cA", status="active")
    P = Post(source="group_post", fb_post_id="t_jw_cp", fb_group_id="t_jw_cg", url="https://x/t_jw_cp",
             content="Bài", status="done")
    db.add_all([G, A, P]); db.commit()
    c = Comment(post_id=P.id, account_id=A.id, strategy="browser", content="hay {TAG}", status="running",
                scheduled_at=NOW(), claimed_at=NOW())
    db.add(c); db.commit()
    return db, c, P, A, G


def _comment_steps(monkeypatch):
    used = []

    async def fj(acc, url, shared=None):
        async with use_page(acc, shared):
            used.append("join")
        return {"status": "joined", "note": ""}

    async def fc(acc, url, text_, shared=None):
        async with use_page(acc, shared):
            used.append("comment")
        return BrowserCommentResult(status="posted", comment_id="1", comment_url="https://x/c/1",
                                    tag_succeeded=True, tag_detail="")
    monkeypatch.setattr(gm, "join_group", fj)
    monkeypatch.setattr(cw.browser_comment, "comment_with_browser", fc)
    return used


def test_comment_recent_member_deferred_without_browser(cmt_env, opens, hours, monkeypatch):
    db, c, P, A, G = cmt_env
    _joined(db, A.id, G.id, ago_hours=3)
    used = _comment_steps(monkeypatch)
    asyncio.run(cw.process_job(db, c, "t"))
    assert used == [] and opens["opened"] == 0
    assert c.status == "pending" and c.claimed_at is None
    assert abs((c.scheduled_at - NOW()) - timedelta(hours=9)) < timedelta(minutes=1)
    assert cw.claim_job(db, post_id=P.id) is None


def test_comment_fresh_join_then_deferred(cmt_env, opens, hours, monkeypatch):
    db, c, P, A, G = cmt_env
    used = _comment_steps(monkeypatch)
    asyncio.run(cw.process_job(db, c, "t"))
    assert used == ["join"] and opens["opened"] == 1 and c.status == "pending"
    assert abs((c.scheduled_at - NOW()) - timedelta(hours=12)) < timedelta(minutes=1)


def test_comment_after_wait_posts(cmt_env, opens, hours, monkeypatch):
    db, c, P, A, G = cmt_env
    _joined(db, A.id, G.id, ago_hours=12.5)
    used = _comment_steps(monkeypatch)
    asyncio.run(cw.process_job(db, c, "t"))
    assert used == ["comment"] and c.status == "posted"


def test_page_post_comment_never_waits(cmt_env, opens, hours, monkeypatch):
    """Bài của Page (không phải bài group) không cần vào group -> không chờ gì."""
    db, c, P, A, G = cmt_env
    P.source, P.fb_group_id = "heyday_page", None
    _joined(db, A.id, G.id, ago_hours=7)             # đã nghỉ đủ 6h, nhưng chưa đủ 12h kể từ lúc vào group
    used = _comment_steps(monkeypatch)
    asyncio.run(cw.process_job(db, c, "t"))
    assert used == ["comment"] and c.status == "posted"


# ------------------------------------------------------------------ dispatcher: việc bị dời không đẩy lùi bài mới

def test_share_queue_tail_ignores_deferred(share_env, opens, hours, monkeypatch):
    """Share bị dời 12h vẫn là 'pending' — bài mới xếp sau đó phải tính từ bây giờ, không phải từ 12h sau."""
    from app.scheduler import dispatcher
    db, sh, A, G, P = share_env
    _joined(db, A.id, G.id, ago_hours=0)
    asyncio.run(w.process_job(db, sh, "t"))
    assert sh.status == "pending" and sh.scheduled_at > NOW() + timedelta(hours=11)
    assert sh.error_message.startswith(gm.WAIT_MARK)

    G2 = Group(fb_group_id="t_jw_g2", name="TEST jw2", url="https://www.facebook.com/groups/t_jw_g2",
               status="active", fail_count=0, join_fail_count=0)
    A2 = Account(fb_uid="t_jw_A2", status="active")
    P2 = Post(source="heyday_page", fb_post_id="t_jw_p2", url="https://x/t_jw_p2", content="Bài 2", status="new")
    db.add_all([G2, A2, P2]); db.flush()
    created = dispatcher._create_shares(db, P2, [(G2, A2)], delay=1, jitter=0)
    assert len(created) == 1 and created[0].scheduled_at < NOW() + timedelta(minutes=5)


def test_queue_tail_still_follows_normal_pending(db):
    """Việc pending bình thường (không mang dấu chờ) vẫn được tính làm đuôi hàng đợi như cũ."""
    G = Group(fb_group_id="t_jw_tq", name="TEST tq", url="https://www.facebook.com/groups/t_jw_tq",
              status="active", fail_count=0, join_fail_count=0)
    A = Account(fb_uid="t_jw_tqA", status="active")
    P = Post(source="heyday_page", fb_post_id="t_jw_tqp", url="https://x/t_jw_tqp", content="Bài", status="dispatched")
    db.add_all([G, A, P]); db.flush()
    late, waiting = NOW() + timedelta(hours=1), NOW() + timedelta(hours=12)
    c1 = Comment(post_id=P.id, account_id=A.id, strategy="browser", content="a", status="pending", scheduled_at=late)
    c2 = Comment(post_id=P.id, account_id=A.id, strategy="browser", content="b", status="pending",
                 scheduled_at=waiting, error_message=gm.wait_note(waiting))
    db.add_all([c1, c2]); db.flush()
    from sqlalchemy import func
    tail = db.query(func.max(Comment.scheduled_at)).filter(
        Comment.status == "pending", Comment.post_id == P.id, gm.not_waiting(Comment.error_message)).scalar()
    assert tail == late
