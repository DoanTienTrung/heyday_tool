"""Luồng comment: dispatcher chọn acc + lịch, worker nhận việc và ghi kết quả (đăng thật được giả lập)."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

import app.scheduler.comment_dispatcher as cd
import app.workers.comment_worker as cw
from app.config import get_settings
from app.db.models import Account, Comment, Group, Post, Share
from app.strategies.api_comment import ApiCommentResult
from app.strategies.browser_comment import BrowserCommentResult


def now():
    return datetime.now(timezone.utc)


@pytest.fixture
def w(db, monkeypatch):
    """Ẩn acc thật + comment đang chờ thật; tạo 8 acc active (acc1, acc2 đã comment P1), 1 checkpoint, 1 paused."""
    db.execute(text("UPDATE accounts SET status='test_hidden' WHERE status='active'"))
    db.execute(text("UPDATE comments SET status='test_hidden' WHERE status IN ('pending','running')"))
    real = get_settings()
    monkeypatch.setattr(cd, "get_settings", lambda: real.model_copy(update={"FB_PAGE_ACCESS_TOKEN": "test"}))
    picks = []

    def fake_pick(db_, post, n, voice="customer"):
        picks.append(voice)
        return [f"Câu test số {i} cho bài {post.id}, đủ dài {{TAG}}" for i in range(n)]
    monkeypatch.setattr(cd, "pick_comments", fake_pick)

    accs = [Account(fb_uid=f"t_cf_{i}", display_name=f"acc{i}", status="active") for i in range(1, 9)]
    cp = Account(fb_uid="t_cf_cp", display_name="accCP", status="checkpoint")
    pa = Account(fb_uid="t_cf_pa", display_name="accPA", status="paused")
    posts = [Post(source="heyday_page", fb_post_id=f"t_cf_p{i}", url=f"https://fb.com/t_cf/{i}", content="t",
                  status="done", published_at=now()) for i in range(3)]
    db.add_all(accs + [cp, pa] + posts); db.flush()
    for a in accs[:2]:
        db.add(Comment(post_id=posts[0].id, account_id=a.id, strategy="browser", content="cũ", status="posted",
                       posted_at=now() - timedelta(days=2)))
    db.commit()   # chốt savepoint: claim_job() rollback khi không nhận được việc
    return dict(db=db, accs=accs, cp=cp, pa=pa, posts=posts, picks=picks)


# ------------------------------------------------------------------ dispatcher
def test_page_post_one_api_plus_accounts(w):
    p = w["posts"][0]
    cs = cd.dispatch_comments(w["db"], p, n=4)
    assert [c.strategy for c in cs] == ["api", "browser", "browser", "browser"]
    used = {c.account_id for c in cs if c.account_id}
    excluded = {w["accs"][0].id, w["accs"][1].id, w["cp"].id, w["pa"].id}
    assert not used & excluded                       # đã comment bài này / checkpoint / paused
    gap = timedelta(minutes=get_settings().COMMENT_DELAY_MINUTES)
    ts = [c.scheduled_at for c in cs]
    assert all(b - a >= gap for a, b in zip(ts, ts[1:]))
    assert p.comment_status == "dispatched"
    assert sorted(w["picks"]) == ["customer", "page"]   # giọng Page cho API, giọng khách cho acc


def test_second_post_new_accounts_and_chained(w):
    c1 = cd.dispatch_comments(w["db"], w["posts"][0], n=4)
    c2 = cd.dispatch_comments(w["db"], w["posts"][1], n=4)
    a1 = {c.account_id for c in c1 if c.account_id}
    a2 = {c.account_id for c in c2 if c.account_id}
    assert a2 and not a1 & a2                        # acc đang có comment chờ thì không nhận thêm
    assert min(c.scheduled_at for c in c2) > max(c.scheduled_at for c in c1)


def test_daily_cap_and_cooldown_excluded(w):
    db, p = w["db"], w["posts"][2]
    a_cap, a_cd = w["accs"][2], w["accs"][3]
    a_cap.daily_comment_count, a_cap.daily_reset_at = get_settings().MAX_DAILY_COMMENT_PER_ACC, now()
    a_cd.last_comment_at = a_cd.last_action_at = now() - timedelta(hours=1)   # mốc nghỉ chung (plan 3.2)
    db.flush()
    free = {a.id for a in cd.select_comment_accounts(db, p, 20)}
    assert a_cap.id not in free and a_cd.id not in free


# ------------------------------------------------------------------ worker
def _one(w, acc=None, strategy="browser", **kw):
    db = w["db"]
    c = Comment(post_id=w["posts"][2].id, account_id=acc.id if acc else None, strategy=strategy, content="x {TAG}",
                status="pending", scheduled_at=now() - timedelta(minutes=1), **kw)
    db.add(c); db.commit()
    return c


def _run(w, c, monkeypatch, browser_res=None, api_res=None):
    calls = []

    async def fake_browser(acc, url, text_, **kw):
        calls.append(acc.id)
        return browser_res
    monkeypatch.setattr(cw.browser_comment, "comment_with_browser", fake_browser)
    monkeypatch.setattr(cw.api_comment, "post_comment_api", lambda fid, text_: api_res)
    got = cw.claim_job(w["db"], post_id=c.post_id)
    if got is not None:
        asyncio.run(cw.process_job(w["db"], got, "test"))
    return got, calls


def test_api_comment_posted(w, monkeypatch):
    c = _one(w, strategy="api")
    res = ApiCommentResult(status="posted", comment_id="X_1", comment_url="https://fb/x?comment_id=1",
                           tag_succeeded=True, tag_detail="ok")
    _run(w, c, monkeypatch, api_res=res)
    assert c.status == "posted" and c.tag_succeeded and c.account_id is None


def test_browser_posted_updates_account(w, monkeypatch):
    a = w["accs"][4]
    c = _one(w, a)
    _run(w, c, monkeypatch, BrowserCommentResult("posted", comment_url="https://fb/p?comment_id=2", comment_id="P_2",
                                                 tag_succeeded=True, tag_detail="link tag"))
    assert c.status == "posted" and a.daily_comment_count == 1 and a.last_comment_at


def test_posted_without_tag(w, monkeypatch):
    c = _one(w, w["accs"][4])
    _run(w, c, monkeypatch, BrowserCommentResult("posted", comment_id=None, tag_succeeded=False,
                                                 tag_detail="FB chưa lưu xong"))
    assert c.status == "posted" and c.tag_succeeded is False and "chưa lưu" in c.error_message


def test_checkpoint_marks_account(w, monkeypatch):
    a = w["accs"][4]
    c = _one(w, a)
    _run(w, c, monkeypatch, BrowserCommentResult("account_checkpoint", error="xác nhận bạn là người thật"))
    assert c.status == "account_checkpoint" and a.status == "checkpoint"


def test_blocked_rests_account_24h(w, monkeypatch):
    a = w["accs"][4]
    c = _one(w, a)
    _run(w, c, monkeypatch, BrowserCommentResult("blocked", error="tạm thời bị chặn"))
    assert c.status == "blocked" and a.rate_limit_until > now() + timedelta(hours=23)


def test_tag_failed_does_not_punish_account(w, monkeypatch):
    a = w["accs"][4]
    c = _one(w, a)
    _run(w, c, monkeypatch, BrowserCommentResult("tag_failed", error="không thấy gợi ý", tag_detail="không thấy gợi ý"))
    assert c.status == "tag_failed" and a.status == "active"


def test_network_error_retry_then_fail(w, monkeypatch):
    c = _one(w, w["accs"][4])
    _run(w, c, monkeypatch, BrowserCommentResult("error", error="Page.goto: net::ERR_TUNNEL_CONNECTION_FAILED"))
    assert c.status == "pending" and c.error_message.startswith(cw.RETRY_MARK)
    assert c.scheduled_at > now() + timedelta(minutes=cw.RETRY_MINUTES - 1)
    c.scheduled_at = now() - timedelta(minutes=1); w["db"].flush()
    _run(w, c, monkeypatch, BrowserCommentResult("error", error="net::ERR_TIMED_OUT"))
    assert c.status == "network_error"


def test_busy_account_not_claimed(w, monkeypatch):
    db, a = w["db"], w["accs"][5]
    g = Group(fb_group_id="t_cf_g", name="T", url="https://fb.com/groups/t_cf_g")
    db.add(g); db.flush()
    db.add(Share(post_id=w["posts"][1].id, account_id=a.id, group_id=g.id, status="running")); db.commit()
    c = _one(w, a)
    got, calls = _run(w, c, monkeypatch, BrowserCommentResult("posted", comment_id="Z", tag_succeeded=True))
    assert got is None and c.status == "pending" and not calls


def test_paused_account_skipped_without_browser(w, monkeypatch):
    a = w["accs"][6]
    c = _one(w, a)
    a.status = "paused"; w["db"].flush()
    got, calls = _run(w, c, monkeypatch, BrowserCommentResult("posted", comment_id="Z", tag_succeeded=True))
    assert c.status == "skipped" and not calls


def test_recover_stale_job(w):
    c = _one(w, w["accs"][7])
    c.status, c.claimed_at = "running", now() - timedelta(minutes=cw.STALE_MINUTES + 5)
    w["db"].flush()
    assert cw.recover_stale(w["db"]) >= 1
    w["db"].refresh(c)
    assert c.status == "pending"


def test_finalize_comment_posts(w):
    db = w["db"]
    c1 = cd.dispatch_comments(db, w["posts"][0], n=2)
    cd.dispatch_comments(db, w["posts"][1], n=2)
    for c in c1:
        c.status = "skipped"
    db.flush()
    cd.finalize_comment_posts(db)
    assert w["posts"][0].comment_status == "done"
    assert w["posts"][1].comment_status == "dispatched"
