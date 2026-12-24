"""Plan 3.2: 1 mốc nghỉ chung (accounts.last_action_at) cho share, comment và bấm tham gia group
+ trần tổng thao tác/ngày (MAX_ACTIONS_PER_ACC_DAY). Dispatcher không chọn acc chưa nghỉ đủ / đã chạm trần;
worker kiểm lại lúc chạy (chưa nghỉ đủ -> dời lịch, chạm trần -> skipped), không mở trình duyệt.
Không mở trình duyệt thật (browser_context giả)."""
import asyncio
import contextlib
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

import app.browser.context as ctx
import app.workers.comment_worker as cw
import app.workers.group_membership as gm
import app.workers.share_worker as w
from app.browser.context import use_page
from app.config import Settings, get_settings
from app.db.models import Account, AccountGroup, Comment, Group, Post, Share
from app.scheduler import comment_dispatcher as cd
from app.scheduler import dispatcher as d
from app.strategies.browser_comment import BrowserCommentResult
from conftest import load_script

NOW = lambda: datetime.now(timezone.utc)   # noqa: E731


@pytest.fixture
def limits(monkeypatch):
    """Cố định giá trị (không phụ thuộc .env của máy): nghỉ 6h, 4 share, 3 comment, 6 thao tác, 2 join/ngày."""
    s = get_settings()
    for k, v in dict(ACCOUNT_COOLDOWN_HOURS=6, MAX_DAILY_SHARE_PER_ACC=4, MAX_DAILY_COMMENT_PER_ACC=3,
                     MAX_ACTIONS_PER_ACC_DAY=6, MAX_DAILY_JOIN_PER_ACC=2, JOIN_TO_ACTION_HOURS=12).items():
        monkeypatch.setattr(s, k, v)
    return s


@pytest.fixture
def opens(monkeypatch):
    n = {"opened": 0}

    class FakePage:
        def is_closed(self):
            return False

    @contextlib.asynccontextmanager
    async def fake(account, headless=True):
        n["opened"] += 1
        yield FakePage(), None
    monkeypatch.setattr(ctx, "browser_context", fake)
    return n


@pytest.fixture
def world(db, limits):
    G = Group(fb_group_id="t_sr_g", name="TEST sr", url="https://www.facebook.com/groups/t_sr_g",
              status="active", fail_count=0, join_fail_count=0)
    accs = [Account(fb_uid=f"t_sr_{i}", display_name=f"T sr {i}", status="active") for i in range(3)]
    P = Post(source="heyday_page", fb_post_id="t_sr_p", url="https://x/t_sr_p", content="Bài", status="new")
    P2 = Post(source="heyday_page", fb_post_id="t_sr_p2", url="https://x/t_sr_p2", content="Bài 2", status="new")
    db.add_all([G, P, P2, *accs]); db.flush()
    return dict(db=db, G=G, P=P, P2=P2, accs=accs, uids=[a.fb_uid for a in accs])


def share_pick(wd):
    return {a.id for a in d.select_accounts(wd["db"], wd["P"], 50, uids=wd["uids"])}


def comment_pick(wd):
    return {a.id for a in cd.select_comment_accounts(wd["db"], wd["P"], 500)}


def _today(acc, shares=0, comments=0):
    acc.daily_share_count, acc.daily_comment_count, acc.daily_reset_at = shares, comments, NOW()


# ------------------------------------------------------------------ mốc nghỉ chung ở dispatcher

def test_defaults_match_plan():
    f = Settings.model_fields
    assert (f["ACCOUNT_COOLDOWN_HOURS"].default, f["MAX_DAILY_SHARE_PER_ACC"].default,
            f["MAX_DAILY_COMMENT_PER_ACC"].default, f["MAX_ACTIONS_PER_ACC_DAY"].default) == (6, 4, 3, 6)
    assert "COMMENT_ACCOUNT_COOLDOWN_HOURS" not in f          # gộp vào mốc chung


def test_just_commented_not_picked_for_share(world):
    db, (a0, a1, a2) = world["db"], world["accs"]
    c = Comment(post_id=world["P2"].id, account_id=a0.id, strategy="browser", content="x", status="running",
                scheduled_at=NOW())
    db.add(c); db.flush()
    cw._mark_posted(c, "1", "https://x/c/1", True, "", a0)     # đường thật của comment worker
    c.status = "posted"; db.flush()
    assert a0.last_action_at is not None
    picked = share_pick(world)
    assert a0.id not in picked and {a1.id, a2.id} <= picked


def test_just_shared_not_picked_for_comment(world):
    db, (a0, a1, a2) = world["db"], world["accs"]
    a0.last_share_at = a0.last_action_at = NOW() - timedelta(hours=1)
    db.flush()
    picked = comment_pick(world)
    assert a0.id not in picked and {a1.id, a2.id} <= picked


def test_join_click_counts_as_action(world):
    db, a0, G = world["db"], world["accs"][0], world["G"]
    gm.record(db, a0.id, G.id, "joined")
    assert a0.last_action_at is not None and NOW() - a0.last_action_at < timedelta(minutes=1)
    assert a0.id not in share_pick(world) and a0.id not in comment_pick(world)
    a1 = world["accs"][1]
    gm.record(db, a1.id, G.id, "already_member")            # FB báo đã là thành viên: không bấm gì -> không tính
    assert a1.last_action_at is None


def test_rested_long_enough_is_picked(world):
    db, a0 = world["db"], world["accs"][0]
    a0.last_comment_at = a0.last_action_at = NOW() - timedelta(hours=6, minutes=5)
    db.flush()
    assert a0.id in share_pick(world) and a0.id in comment_pick(world)


# ------------------------------------------------------------------ trần tổng thao tác / ngày

def test_total_cap_excludes_from_both(world):
    db, a0, a1 = world["db"], world["accs"][0], world["accs"][1]
    _today(a0, shares=2, comments=2)                           # 2 share + 2 comment + 2 join = 6 = trần
    _today(a1, shares=2, comments=2)                           # 5 thao tác: còn 1
    G2 = Group(fb_group_id="t_sr_g2", name="TEST sr2", url="https://www.facebook.com/groups/t_sr_g2", status="active")
    db.add(G2); db.flush()
    for g in (world["G"], G2):
        gm.record(db, a0.id, g.id, "joined")
    gm.record(db, a1.id, world["G"].id, "joined")
    for a in (a0, a1):
        a.last_action_at = NOW() - timedelta(hours=7)          # đã nghỉ đủ: chỉ xét trần
    db.flush()
    assert d.actions_today(db, a0) == 6 and d.actions_left(db, a0) == 0
    assert d.actions_today(db, a1) == 5
    assert a0.id not in share_pick(world) and a0.id not in comment_pick(world)
    assert a1.id in share_pick(world) and a1.id in comment_pick(world)
    assert "6 thao tác" in d.account_block_reason(db, world["P"], a0)


def test_cap_resets_at_vn_midnight(world):
    db, a0 = world["db"], world["accs"][0]
    a0.daily_share_count, a0.daily_comment_count = 3, 3
    a0.daily_reset_at = NOW() - timedelta(days=1, hours=1)     # bộ đếm của hôm qua
    db.flush()
    assert d.actions_today(db, a0) == 0 and a0.id in share_pick(world)


# ------------------------------------------------------------------ acc đang có việc loại kia sắp chạy

def test_pending_comment_blocks_share_but_deferred_one_does_not(world):
    db, a0, a1 = world["db"], world["accs"][0], world["accs"][1]
    db.add_all([
        Comment(post_id=world["P2"].id, account_id=a0.id, strategy="browser", content="x", status="pending",
                scheduled_at=NOW() + timedelta(minutes=5)),
        Comment(post_id=world["P2"].id, account_id=a1.id, strategy="browser", content="y", status="pending",
                scheduled_at=NOW() + timedelta(hours=10), error_message=gm.wait_note(NOW() + timedelta(hours=10))),
    ]); db.flush()
    picked = share_pick(world)
    assert a0.id not in picked and a1.id in picked             # comment bị dời xa không giữ acc
    assert d.account_block_reason(db, world["P"], a0) == "đang có comment chờ chạy"


def test_pending_share_blocks_comment(world):
    db, a0 = world["db"], world["accs"][0]
    db.add(Share(post_id=world["P2"].id, account_id=a0.id, group_id=world["G"].id, status="pending",
                 scheduled_at=NOW() + timedelta(minutes=5)))
    db.flush()
    assert a0.id not in comment_pick(world)


def test_block_reason_shows_rest(world):
    db, a0 = world["db"], world["accs"][0]
    a0.last_action_at = NOW() - timedelta(hours=1)
    db.flush()
    assert d.account_block_reason(db, world["P"], a0).startswith("đang nghỉ đến")


# ------------------------------------------------------------------ worker kiểm lại lúc chạy

def _share_steps(monkeypatch):
    used = []

    async def fj(acc, url, shared=None):
        async with use_page(acc, shared):
            used.append("join")
        return {"status": "already_member", "note": ""}

    async def fs(acc, url, group, shared=None):
        async with use_page(acc, shared):
            used.append("share")
        return {"success": True, "status": "shared", "share_url": None}

    async def fv(acc, gid, tag, shared=None):
        return "posted", "giả", "https://www.facebook.com/groups/t_sr_g/posts/9/"
    monkeypatch.setattr(w, "join_group", fj)
    monkeypatch.setattr(w, "share_to_group", fs)
    monkeypatch.setattr(w, "check_share_status", fv)
    return used


def _share_job(wd, acc):
    db = wd["db"]
    sh = Share(post_id=wd["P"].id, account_id=acc.id, group_id=wd["G"].id, status="running",
               scheduled_at=NOW(), claimed_at=NOW())
    db.add(sh); db.flush()
    return sh


def test_share_worker_defers_when_not_rested(world, opens, monkeypatch):
    db, a0 = world["db"], world["accs"][0]
    a0.last_action_at = NOW() - timedelta(hours=2)
    sh = _share_job(world, a0)
    used = _share_steps(monkeypatch)
    asyncio.run(w.process_job(db, sh, "t"))
    assert used == [] and opens["opened"] == 0
    assert sh.status == "pending" and sh.error_message.startswith(gm.REST_MARK)
    assert abs((sh.scheduled_at - NOW()) - timedelta(hours=4)) < timedelta(minutes=1)


def test_share_worker_skips_at_total_cap(world, opens, monkeypatch):
    db, a0 = world["db"], world["accs"][0]
    _today(a0, shares=3, comments=3)
    sh = _share_job(world, a0)
    used = _share_steps(monkeypatch)
    asyncio.run(w.process_job(db, sh, "t"))
    assert used == [] and opens["opened"] == 0 and sh.status == "skipped" and "6 thao tác" in sh.error_message


def test_share_success_stamps_last_action(world, opens, monkeypatch):
    db, a0 = world["db"], world["accs"][0]
    sh = _share_job(world, a0)
    _share_steps(monkeypatch)
    asyncio.run(w.process_job(db, sh, "t"))
    assert sh.status == "shared" and a0.last_action_at is not None
    assert NOW() - a0.last_action_at < timedelta(minutes=1) and a0.last_action_at == a0.last_share_at


def test_share_just_joined_defers_once_to_join_wait(world, opens, monkeypatch):
    """Mới vào group 1h: nghỉ chung còn 5h, chờ sau vào group còn 11h -> dời 1 lần tới mốc 11h."""
    db, a0, G = world["db"], world["accs"][0], world["G"]
    gm.record(db, a0.id, G.id, "joined")
    t = NOW() - timedelta(hours=1)
    db.query(AccountGroup).filter(AccountGroup.account_id == a0.id).update({"requested_at": t})
    a0.last_action_at = t
    sh = _share_job(world, a0)
    asyncio.run(w.process_job(db, sh, "t"))
    assert sh.status == "pending" and sh.error_message.startswith(gm.WAIT_MARK)
    assert abs((sh.scheduled_at - NOW()) - timedelta(hours=11)) < timedelta(minutes=1)


def _comment_job(wd, acc):
    db = wd["db"]
    c = Comment(post_id=wd["P"].id, account_id=acc.id, strategy="browser", content="hay {TAG}", status="running",
                scheduled_at=NOW(), claimed_at=NOW())
    db.add(c); db.flush()
    return c


def _comment_steps(monkeypatch):
    used = []

    async def fc(acc, url, text_, shared=None):
        async with use_page(acc, shared):
            used.append("comment")
        return BrowserCommentResult(status="posted", comment_id="1", comment_url="https://x/c/1",
                                    tag_succeeded=True, tag_detail="")
    monkeypatch.setattr(cw.browser_comment, "comment_with_browser", fc)
    return used


def test_comment_worker_defers_when_not_rested(world, opens, monkeypatch):
    db, a0 = world["db"], world["accs"][0]
    a0.last_share_at = a0.last_action_at = NOW() - timedelta(hours=3)
    c = _comment_job(world, a0)
    used = _comment_steps(monkeypatch)
    asyncio.run(cw.process_job(db, c, "t"))
    assert used == [] and opens["opened"] == 0
    assert c.status == "pending" and c.error_message.startswith(gm.REST_MARK)
    assert abs((c.scheduled_at - NOW()) - timedelta(hours=3)) < timedelta(minutes=1)
    assert cw.claim_job(db, post_id=world["P"].id) is None


def test_comment_worker_skips_at_total_cap(world, opens, monkeypatch):
    db, a0 = world["db"], world["accs"][0]
    _today(a0, shares=4, comments=2)
    c = _comment_job(world, a0)
    used = _comment_steps(monkeypatch)
    asyncio.run(cw.process_job(db, c, "t"))
    assert used == [] and c.status == "skipped" and "6 thao tác" in c.error_message


def test_comment_posted_stamps_last_action(world, opens, monkeypatch):
    db, a0 = world["db"], world["accs"][0]
    c = _comment_job(world, a0)
    _comment_steps(monkeypatch)
    asyncio.run(cw.process_job(db, c, "t"))
    assert c.status == "posted" and a0.last_action_at == a0.last_comment_at is not None


def test_rest_deferred_job_does_not_push_queue_tail(world):
    """Việc bị dời vì acc nghỉ cũng không làm bài mới bị đẩy lùi."""
    db, a0, a1 = world["db"], world["accs"][0], world["accs"][1]
    later = NOW() + timedelta(hours=5)
    db.add(Share(post_id=world["P2"].id, account_id=a0.id, group_id=world["G"].id, status="pending",
                 scheduled_at=later, error_message=gm.rest_note(later)))
    db.flush()
    created = d._create_shares(db, world["P"], [(world["G"], a1)], delay=1, jitter=0)
    assert created and created[0].scheduled_at < NOW() + timedelta(minutes=5)


# ------------------------------------------------------------------ migrate trên DB cũ (chưa có cột)

def test_migration_adds_and_backfills_on_old_db(conn):
    mig = load_script("migrate_last_action")
    s = Session(bind=conn, join_transaction_mode="create_savepoint")
    t1, t2, t3 = (NOW() - timedelta(hours=h) for h in (30, 20, 10))
    a_share = Account(fb_uid="t_srm_1", status="active", last_share_at=t1, last_comment_at=t2)
    a_join = Account(fb_uid="t_srm_2", status="active", last_share_at=t1)
    a_none = Account(fb_uid="t_srm_3", status="active")
    G = Group(fb_group_id="t_srm_g", name="TEST srm", url="https://www.facebook.com/groups/t_srm_g", status="active")
    s.add_all([a_share, a_join, a_none, G]); s.flush()
    s.add(AccountGroup(account_id=a_join.id, group_id=G.id, status="joined", requested_at=t3)); s.flush()
    ids = (a_share.id, a_join.id, a_none.id)
    conn.execute(text("ALTER TABLE accounts DROP COLUMN last_action_at"))     # giả DB cũ (huỷ cuối test)

    res = mig.apply(conn)
    assert res["column"] == [("last_action_at", "timestamp with time zone")] and res["filled"] >= 2
    got = dict(conn.execute(text("SELECT id, last_action_at FROM accounts WHERE id = ANY(:ids)"),
                            {"ids": list(ids)}).fetchall())
    assert got[a_share.id] == t2                    # mốc muộn nhất giữa share và comment
    assert got[a_join.id] == t3                     # lần bấm tham gia muộn hơn lần share
    assert got[a_none.id] is None                   # chưa làm gì -> để trống (rảnh)

    conn.execute(text("UPDATE accounts SET last_action_at = :t WHERE id = :i"), {"t": NOW(), "i": a_share.id})
    again = mig.apply(conn)                         # chạy lại: không đè mốc đã có, không điền thêm gì
    assert again["filled"] == 0
    assert conn.execute(text("SELECT last_action_at FROM accounts WHERE id = :i"),
                        {"i": a_share.id}).scalar() > t2
