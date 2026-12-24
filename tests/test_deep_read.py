"""Plan 3.7 nuôi acc: làm xong việc thì đọc thêm 3–6 phút trong CÙNG phiên (bảng tin / group đã vào / thông báo).
Chỉ đọc (mở URL facebook.com + cuộn + dừng), mặc định tắt, chỉ acc thí điểm, tôn trọng ACTIVE_HOURS, có trần thời gian.
Không ra Facebook: trang giả (đối tượng giả, hoặc Chromium thật với mọi request bị chặn và trả trang giả)."""
import asyncio
import contextlib
import random
from datetime import datetime, timedelta, timezone

import pytest

import app.browser.context as ctx
import app.browser.warmup as wu
import app.workers.comment_worker as cw
import app.workers.share_worker as w
from app.browser.context import SharedBrowser, use_page
from app.config import get_settings
from app.db.models import Account, AccountGroup, Comment, Group, Post, Share

G1, G2 = "https://www.facebook.com/groups/g1", "https://www.facebook.com/groups/g2"


@pytest.fixture
def on(monkeypatch):
    """Bật 3.7 cho acc id 7 (thí điểm), 3.6 tắt để chỉ thấy phần đọc thêm."""
    monkeypatch.setattr(wu, "ENABLED", True)
    s = get_settings()
    for k, v in dict(WARMUP=False, AUTO_WARMUP=True, AUTO_WARMUP_ACCOUNTS="7",
                     AUTO_WARMUP_SECONDS_MIN=180, AUTO_WARMUP_SECONDS_MAX=360).items():
        monkeypatch.setattr(s, k, v)
    return s


@pytest.fixture
def fake_clock(monkeypatch):
    slept = []

    async def sleep(sec):
        slept.append(sec)
    monkeypatch.setattr(wu, "_sleep", sleep)
    return slept


class Mouse:
    def __init__(self, log):
        self.log = log

    async def wheel(self, dx, dy):
        self.log.append(("wheel", dy))


class Page:
    """Trang giả: chỉ có goto + mouse.wheel. Gọi bất cứ thứ gì khác (click, fill, keyboard...) đều bị ghi lại."""
    def __init__(self, fail=(), hang=False):
        self.log, self.fail, self.hang, self.forbidden = [], set(fail), hang, []
        self.mouse = Mouse(self.log)

    def is_closed(self):
        return False

    async def goto(self, url, **kw):
        self.log.append(("goto", url))
        if self.hang:
            await asyncio.Event().wait()
        if url in self.fail:
            raise RuntimeError("Page.goto: net::ERR_TIMED_OUT\nCall log: ...")

    def __getattr__(self, name):
        self.forbidden.append(name)
        raise AttributeError(name)


def gotos(page):
    return [u for k, u in page.log if k == "goto"]


# ------------------------------------------------------------------ kế hoạch đọc
def test_read_plan_ranges(on):
    kinds = set()
    for seed in range(300):
        total, stages = wu.read_plan([G1, G2, "https://evil.example/x"], random.Random(seed))
        assert 180 <= total <= 360 and 2 <= len(stages) <= 3
        assert abs(sum(sum(st["pauses"]) for st in stages) - total) < 1e-6
        assert all(wu.is_facebook_url(st["url"]) for st in stages)
        assert len({st["url"] for st in stages}) == len(stages)                   # không mở lại cùng trang
        kinds |= {st["kind"] for st in stages}
    assert kinds == {"feed", "notifications", "group"}


def test_read_plan_without_groups(on):
    for seed in range(50):
        _, stages = wu.read_plan([], random.Random(seed))
        assert {st["kind"] for st in stages} == {"feed", "notifications"}


def test_read_plan_varies(on):
    totals = {round(wu.read_plan([G1], random.Random(s))[0]) for s in range(30)}
    assert len(totals) > 20


@pytest.mark.parametrize("url, ok", [
    ("https://www.facebook.com/groups/1", True), ("https://facebook.com/", True), ("https://m.facebook.com/x", True),
    ("http://www.facebook.com/", False), ("https://facebook.com.evil.com/", False),
    ("https://evil.com/www.facebook.com", False), ("https://notfacebook.com/", False), ("", False),
])
def test_is_facebook_url(url, ok):
    assert wu.is_facebook_url(url) is ok


# ------------------------------------------------------------------ deep_read trên trang giả
def test_deep_read_only_reads(on, fake_clock):
    page = Page()
    r = asyncio.run(wu.deep_read(page, [G1, G2], rng=random.Random(3)))
    assert r["ok"] and r["skipped"] is None and r["pages"] == len(r["stages"]) >= 2
    assert set(gotos(page)) <= {wu.FEED_URL, wu.NOTIFICATIONS_URL, G1, G2}
    assert page.forbidden == []                                   # không click / gõ / gì khác ngoài goto + cuộn
    assert abs(sum(fake_clock) - r["planned_seconds"]) < 0.1     # đọc đủ thời gian dự kiến


def test_one_stage_error_continues(on, fake_clock):
    for seed in range(40):                                        # tìm kế hoạch có bảng tin ở chặng đầu
        _, stages = wu.read_plan([G1], random.Random(seed))
        if stages[0]["kind"] == "feed":
            break
    page = Page(fail={wu.FEED_URL})
    r = asyncio.run(wu.deep_read(page, [G1], rng=random.Random(seed)))
    assert r["ok"] and r["stages"][0]["error"].startswith("RuntimeError") and "Call log" not in r["stages"][0]["error"]
    assert r["pages"] == len(stages) - 1


def test_all_stages_fail_is_not_ok_and_never_raises(on, fake_clock):
    page = Page(fail={wu.FEED_URL, wu.NOTIFICATIONS_URL, G1})
    r = asyncio.run(wu.deep_read(page, [G1]))
    assert not r["ok"] and r["pages"] == 0 and r["error"]


def test_hard_time_limit(on, monkeypatch):
    monkeypatch.setattr(on, "AUTO_WARMUP_SECONDS_MIN", 0.05)
    monkeypatch.setattr(on, "AUTO_WARMUP_SECONDS_MAX", 0.1)
    monkeypatch.setattr(wu, "GOTO_TIMEOUT_S", 0.1)
    r = asyncio.run(wu.deep_read(Page(hang=True), [G1]))         # mạng treo
    assert not r["ok"] and r["error"].startswith("quá") and r["seconds"] < 2


def test_respects_active_hours(on, fake_clock, monkeypatch):
    """Bắt đầu thì được (còn > JOB_MINUTES) nhưng đọc 3–6 phút xong sẽ lấn sang giờ nghỉ -> không bắt đầu."""
    from app.scheduler import active_hours
    now = datetime.now(timezone.utc)
    end = (now + timedelta(minutes=7)).astimezone(active_hours.VN_TZ)       # giờ nghỉ bắt đầu 7 phút nữa
    monkeypatch.setattr(on, "ACTIVE_HOURS", f"{end - timedelta(hours=10):%H:%M}-{end:%H:%M}")
    assert active_hours.can_start(now)                                      # 1 việc thường thì vẫn bắt đầu được
    page = Page()
    r = asyncio.run(wu.deep_read(page, [G1], now=now))
    assert r["skipped"] and not r["ok"] and gotos(page) == []
    monkeypatch.setattr(on, "ACTIVE_HOURS", "")
    assert asyncio.run(wu.deep_read(Page(), [G1], now=now))["ok"]


# ------------------------------------------------------------------ bật cho ai
def test_enabled_for(on, monkeypatch):
    a7, a8 = Account(id=7, fb_uid="x7"), Account(id=8, fb_uid="x8")
    assert wu.deep_read_enabled_for(a7) and not wu.deep_read_enabled_for(a8)
    monkeypatch.setattr(on, "AUTO_WARMUP_ACCOUNTS", " 8 , 9")
    assert wu.deep_read_enabled_for(a8) and not wu.deep_read_enabled_for(a7)
    monkeypatch.setattr(on, "AUTO_WARMUP_ACCOUNTS", "*")
    assert wu.deep_read_enabled_for(a7) and wu.deep_read_enabled_for(a8)
    monkeypatch.setattr(on, "AUTO_WARMUP_ACCOUNTS", "")
    assert not wu.deep_read_enabled_for(a7)                     # trống = không acc nào
    monkeypatch.setattr(on, "AUTO_WARMUP_ACCOUNTS", "7")
    monkeypatch.setattr(on, "AUTO_WARMUP", False)
    assert not wu.deep_read_enabled_for(a7)


def test_default_settings_off():
    from app.config import Settings
    f = Settings.model_fields
    assert f["AUTO_WARMUP"].default is False and f["AUTO_WARMUP_ACCOUNTS"].default == ""
    assert (f["AUTO_WARMUP_SECONDS_MIN"].default, f["AUTO_WARMUP_SECONDS_MAX"].default) == (180, 360)


def test_read_targets_only_joined_groups(db, isolated_cookies):
    A = Account(fb_uid="t_dr_A", status="active")
    gs = [Group(fb_group_id=f"t_dr_g{i}", name=f"TEST dr {i}", url=u, status="active", fail_count=0, join_fail_count=0)
          for i, u in enumerate([G1, G2, "https://evil.example/groups/3", "https://www.facebook.com/groups/g4"])]
    db.add_all([A, *gs]); db.flush()
    for g, st in zip(gs, ["joined", "joined", "joined", "pending"]):
        db.add(AccountGroup(account_id=A.id, group_id=g.id, status=st))
    db.commit()
    assert sorted(wu.read_targets(A)) == [G1, G2]               # đã vào + link facebook.com


def test_read_targets_db_error_is_empty(monkeypatch):
    import app.db.session as dbs
    monkeypatch.setattr(dbs, "SessionLocal", lambda: (_ for _ in ()).throw(RuntimeError("DB chết")))
    assert wu.read_targets(Account(id=1, fb_uid="x")) == []


# ------------------------------------------------------------------ SharedBrowser.read_more
@pytest.fixture
def opens(monkeypatch):
    log = {"opened": 0, "pages": []}

    @contextlib.asynccontextmanager
    async def fake(account, headless=True):
        log["opened"] += 1
        page = Page()
        log["pages"].append(page)
        yield page, None
    monkeypatch.setattr(ctx, "browser_context", fake)
    return log


@pytest.fixture
def reads(monkeypatch):
    log = []

    async def fake(page, groups, **kw):
        log.append((page, groups))
        return {"ok": True}
    monkeypatch.setattr(wu, "deep_read", fake)
    monkeypatch.setattr(wu, "read_targets", lambda acc: [G1])
    return log


def _run_shared(acc, open_first=True):
    async def go():
        async with SharedBrowser(acc) as sb:
            if open_first:
                await sb.get()
            return await sb.read_more(), sb
    return asyncio.run(go())


def test_read_more_in_same_session(on, opens, reads):
    r, sb = _run_shared(Account(id=7, fb_uid="x7", status="active"))
    assert r == {"ok": True} and sb.reads == [r]
    assert opens["opened"] == 1 and reads == [(opens["pages"][0], [G1])]       # không mở thêm phiên


def test_read_more_never_opens_browser(on, opens, reads):
    r, _ = _run_shared(Account(id=7, fb_uid="x7", status="active"), open_first=False)
    assert r is None and opens["opened"] == 0 and reads == []


@pytest.mark.parametrize("acc", [
    Account(id=8, fb_uid="x8", status="active"),                                         # không phải acc thí điểm
    Account(id=7, fb_uid="x7", status="checkpoint"),                                     # vừa bị checkpoint
    Account(id=7, fb_uid="x7", status="active",
            rate_limit_until=datetime.now(timezone.utc) + timedelta(hours=2)),           # vừa bị chặn
])
def test_read_more_skipped(on, opens, reads, acc):
    assert _run_shared(acc)[0] is None and reads == []


@pytest.mark.parametrize("how", ["setting", "flag", "argument"])
def test_read_more_off(on, opens, reads, monkeypatch, how):
    if how == "setting":
        monkeypatch.setattr(on, "AUTO_WARMUP", False)
    if how == "flag":
        monkeypatch.setattr(wu, "ENABLED", False)

    async def go():
        async with SharedBrowser(Account(id=7, fb_uid="x7", status="active"), warmup=(how != "argument")) as sb:
            await sb.get()
            return await sb.read_more()
    assert asyncio.run(go()) is None and reads == []


# ------------------------------------------------------------------ worker: làm xong, ghi DB, rồi mới đọc
@pytest.fixture
def share_env(db, on):
    G = Group(fb_group_id="t_dr_sg", name="TEST dr", url="https://www.facebook.com/groups/t_dr_sg",
              status="active", fail_count=0, join_fail_count=0)
    A = Account(fb_uid="t_dr_sA", status="active")
    P = Post(source="heyday_page", fb_post_id="t_dr_p", url="https://x/t_dr_p", content="Bài", status="dispatched")
    db.add_all([G, A, P]); db.commit()
    sh = Share(post_id=P.id, account_id=A.id, group_id=G.id, status="running", scheduled_at=datetime.now(timezone.utc))
    db.add(sh); db.commit()
    on.AUTO_WARMUP_ACCOUNTS = str(A.id)
    return db, sh, A


def _fake_share_flow(monkeypatch, order):
    async def fj(acc, url, shared=None):
        async with use_page(acc, shared):
            order.append("join")
        return {"status": "already_member", "note": ""}

    async def fs(acc, url, group, shared=None):
        async with use_page(acc, shared):
            order.append("share")
        return {"success": True, "status": "shared", "share_url": None}

    async def fv(acc, gid, tag, shared=None):
        async with use_page(acc, shared):
            order.append("verify")
        return "posted", "giả", "https://www.facebook.com/groups/t_dr_sg/posts/9/"
    monkeypatch.setattr(w, "join_group", fj)
    monkeypatch.setattr(w, "share_to_group", fs)
    monkeypatch.setattr(w, "check_share_status", fv)


def test_share_job_reads_after_result_is_committed(share_env, opens, monkeypatch):
    db, sh, A = share_env
    order = []
    _fake_share_flow(monkeypatch, order)
    monkeypatch.setattr(wu, "read_targets", lambda acc: [G1])

    async def fake_read(page, groups, **kw):
        order.append("read")
        assert sh.status == "shared" and page is opens["pages"][0]
        return {"ok": True}
    monkeypatch.setattr(wu, "deep_read", fake_read)
    real_commit = db.commit
    monkeypatch.setattr(db, "commit", lambda: order.append("commit") or real_commit())
    asyncio.run(w.process_job(db, sh, "t"))
    work = [x for x in order if x != "commit"]
    assert work == ["join", "share", "verify", "read"] and opens["opened"] == 1
    assert order[order.index("read") - 1] == "commit"                          # ghi DB xong mới đọc


def test_share_job_default_settings_no_read(share_env, opens, monkeypatch):
    db, sh, A = share_env
    monkeypatch.setattr(get_settings(), "AUTO_WARMUP", False)           # mặc định: giống hệt 3.6
    order = []
    _fake_share_flow(monkeypatch, order)
    monkeypatch.setattr(wu, "deep_read", lambda *a, **k: pytest.fail("tắt cờ thì không đọc thêm"))
    asyncio.run(w.process_job(db, sh, "t"))
    assert order == ["join", "share", "verify"] and sh.status == "shared"


def test_comment_job_reads_after_result_is_committed(db, on, opens, monkeypatch):
    A = Account(fb_uid="t_dr_cA", status="active")
    P = Post(source="heyday_page", fb_post_id="t_dr_cp", url="https://x/t_dr_cp", content="Bài", status="done")
    db.add_all([A, P]); db.commit()
    c = Comment(post_id=P.id, account_id=A.id, strategy="browser", content="hay {TAG} nha", status="running",
                scheduled_at=datetime.now(timezone.utc), claimed_at=datetime.now(timezone.utc))
    db.add(c); db.commit()
    on.AUTO_WARMUP_ACCOUNTS = str(A.id)
    order = []

    async def fake_job(db_, c_, post, acc, tag, now, sb):
        await sb.get()
        order.append("comment")
        c_.status = "posted"

    async def fake_read(page, groups, **kw):
        order.append("read")
        assert c.status == "posted"
        return {"ok": True}
    real_commit = db.commit
    monkeypatch.setattr(db, "commit", lambda: order.append("commit") or real_commit())
    monkeypatch.setattr(cw, "_join_and_comment", fake_job)
    monkeypatch.setattr(wu, "read_targets", lambda acc: [])
    monkeypatch.setattr(wu, "deep_read", fake_read)
    asyncio.run(cw.process_job(db, c, "t"))
    assert [x for x in order if x != "commit"] == ["comment", "read"] and opens["opened"] == 1
    assert order[order.index("read") - 1] == "commit"                          # ghi DB xong mới đọc


# ------------------------------------------------------------------ Chromium thật trên trang giả
FEED = ("<html><body style='margin:0'>"
        + "".join(f"<div style='height:420px;border-bottom:1px solid #ccc'>Bài giả {i}</div>" for i in range(40))
        + "<a id=like href='https://evil.example/'>Thích</a></body></html>")


@pytest.mark.browser
def test_real_browser_reads_fake_pages(on, monkeypatch):
    from playwright.async_api import async_playwright
    monkeypatch.setattr(on, "AUTO_WARMUP_SECONDS_MIN", 0.6)
    monkeypatch.setattr(on, "AUTO_WARMUP_SECONDS_MAX", 1.0)
    monkeypatch.setattr(wu, "SCROLL_BACK_P", 0)                 # để đo được trang có cuộn xuống thật
    seen = []

    async def fake(route):
        seen.append(route.request.url)
        await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=FEED)

    async def go():
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                page = await browser.new_page(viewport={"width": 1280, "height": 720})
                await page.route("**/*", fake)                   # chặn mọi request, không ra mạng
                r = await wu.deep_read(page, [G1, G2])
                await page.wait_for_timeout(300)
                return r, await page.evaluate("() => window.scrollY")
            finally:
                await browser.close()
    r, y = asyncio.run(go())
    assert r["ok"] and 2 <= r["pages"] <= 3 and y > 0
    assert seen and all(wu.is_facebook_url(u) for u in seen)          # không mở link ngoài (kể cả link có trên trang)
