"""Plan 3.6: mở phiên mới thì lướt bảng tin (cuộn 3–5 lần, 15–45 giây) trước khi làm việc.
Không ra Facebook: trang giả (đối tượng giả, hoặc Chromium thật với mọi request bị chặn và trả trang giả)."""
import asyncio
import contextlib
import random
from datetime import datetime, timezone

import pytest

import app.browser.context as ctx
import app.browser.warmup as wu
import app.workers.share_worker as w
from app.browser.context import SharedBrowser, use_page
from app.config import get_settings
from app.db.models import Account, Group, Post, Share


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(wu, "ENABLED", True)
    s = get_settings()
    for k, v in dict(WARMUP=True, WARMUP_SECONDS_MIN=15, WARMUP_SECONDS_MAX=45).items():
        monkeypatch.setattr(s, k, v)
    return s


@pytest.fixture
def fake_clock(monkeypatch):
    """Không chờ thật: ghi lại từng lần dừng."""
    slept = []

    async def sleep(sec):
        slept.append(sec)
    monkeypatch.setattr(wu, "_sleep", sleep)
    return slept


class FakeMouse:
    def __init__(self, log):
        self.log = log

    async def wheel(self, dx, dy):
        self.log.append(("wheel", dy))


class FakePage:
    def __init__(self, goto_error=None, hang=False):
        self.log, self.goto_error, self.hang = [], goto_error, hang
        self.mouse = FakeMouse(self.log)

    def is_closed(self):
        return False

    async def goto(self, url, **kw):
        self.log.append(("goto", url))
        if self.hang:
            await asyncio.Event().wait()
        if self.goto_error:
            raise self.goto_error


# ------------------------------------------------------------------ kế hoạch lướt

def test_plan_ranges(enabled):
    for seed in range(200):
        n, pauses = wu.plan(random.Random(seed))
        assert 3 <= n <= 5 and len(pauses) == n
        assert 15 <= sum(pauses) <= 45 + 1e-9 and min(pauses) > 0


def test_plan_follows_settings(enabled, monkeypatch):
    monkeypatch.setattr(enabled, "WARMUP_SECONDS_MIN", 2)
    monkeypatch.setattr(enabled, "WARMUP_SECONDS_MAX", 3)
    for seed in range(50):
        assert 2 <= sum(wu.plan(random.Random(seed))[1]) <= 3 + 1e-9


def test_plan_varies(enabled):
    totals = {round(sum(wu.plan(random.Random(s))[1]), 1) for s in range(30)}
    counts = {wu.plan(random.Random(s))[0] for s in range(30)}
    assert len(totals) > 20 and counts == {3, 4, 5}                 # không lặp 1 nhịp cố định


# ------------------------------------------------------------------ warm_up trên đối tượng giả

def test_warm_up_scrolls_feed(enabled, fake_clock):
    page = FakePage()
    r = asyncio.run(wu.warm_up(page, rng=random.Random(7)))
    assert r["ok"] and r["opened"] and r["scrolls"] == r["planned"] and r["error"] is None
    assert page.log[0] == ("goto", "https://www.facebook.com/")
    wheels = [dy for kind, dy in page.log if kind == "wheel"]
    assert len(wheels) == r["planned"] and all(wu.SCROLL_PX[0] <= dy <= wu.SCROLL_PX[1] for dy in wheels)
    assert len(fake_clock) == r["planned"] and 15 <= sum(fake_clock) <= 45 + 1e-9


def test_warm_up_error_does_not_raise(enabled, fake_clock):
    r = asyncio.run(wu.warm_up(FakePage(goto_error=RuntimeError("Page.goto: net::ERR_TIMED_OUT\nCall log: ..."))))
    assert not r["ok"] and r["scrolls"] == 0 and "ERR_TIMED_OUT" in r["error"] and "Call log" not in r["error"]


def test_warm_up_has_time_limit(enabled, monkeypatch):
    monkeypatch.setattr(enabled, "WARMUP_SECONDS_MIN", 0.05)
    monkeypatch.setattr(enabled, "WARMUP_SECONDS_MAX", 0.1)
    monkeypatch.setattr(wu, "GOTO_TIMEOUT_S", 0.2)
    r = asyncio.run(wu.warm_up(FakePage(hang=True)))                  # mạng treo
    assert not r["ok"] and r["error"].startswith("quá") and r["seconds"] < 2


# ------------------------------------------------------------------ gắn vào SharedBrowser

@pytest.fixture
def opens(monkeypatch):
    log = {"opened": 0, "pages": []}

    @contextlib.asynccontextmanager
    async def fake(account, headless=True):
        log["opened"] += 1
        page = FakePage()
        log["pages"].append(page)
        yield page, None
    monkeypatch.setattr(ctx, "browser_context", fake)
    return log


@pytest.fixture
def warm_log(monkeypatch):
    log = []

    async def fake_warm(page, **kw):
        log.append(page)
        return {"ok": True}
    monkeypatch.setattr(wu, "warm_up", fake_warm)
    return log


ACC = Account(fb_uid="t_wu_A", status="active")


def test_shared_browser_warms_up_once_per_session(enabled, opens, warm_log):
    async def go():
        async with SharedBrowser(ACC) as sb:
            p1, _ = await sb.get()
            p2, _ = await sb.get()
            return p1, p2, sb.warmups
    p1, p2, warmups = asyncio.run(go())
    assert p1 is p2 and warm_log == [p1] and len(warmups) == 1


def test_reopened_session_warms_up_again(enabled, opens, warm_log, monkeypatch):
    async def go():
        async with SharedBrowser(ACC) as sb:
            p1, _ = await sb.get()
            monkeypatch.setattr(p1, "is_closed", lambda: True)            # tab chết -> phiên mới
            p2, _ = await sb.get()
            return p1, p2
    p1, p2 = asyncio.run(go())
    assert warm_log == [p1, p2]


@pytest.mark.parametrize("how", ["setting", "argument", "flag"])
def test_warm_up_can_be_turned_off(enabled, opens, warm_log, monkeypatch, how):
    if how == "setting":
        monkeypatch.setattr(enabled, "WARMUP", False)
    if how == "flag":
        monkeypatch.setattr(wu, "ENABLED", False)

    async def go():
        async with SharedBrowser(ACC, warmup=(how != "argument")) as sb:
            await sb.get()
    asyncio.run(go())
    assert opens["opened"] == 1 and warm_log == []


def test_use_page_without_session_does_not_warm_up(enabled, opens, warm_log):
    async def go():
        async with use_page(ACC) as (page, _):                           # kiểm tra do người bấm, script tay
            return page
    asyncio.run(go())
    assert opens["opened"] == 1 and warm_log == []


# ------------------------------------------------------------------ share worker: lướt trước, rồi mới vào việc

@pytest.fixture
def share_env(db):
    G = Group(fb_group_id="t_wu_g", name="TEST wu", url="https://www.facebook.com/groups/t_wu_g",
              status="active", fail_count=0, join_fail_count=0)
    A = Account(fb_uid="t_wu_A1", status="active")
    P = Post(source="heyday_page", fb_post_id="t_wu_p", url="https://x/t_wu_p", content="Bài", status="dispatched")
    db.add_all([G, A, P]); db.commit()
    sh = Share(post_id=P.id, account_id=A.id, group_id=G.id, status="running", scheduled_at=datetime.now(timezone.utc))
    db.add(sh); db.flush()
    return db, sh, A


def test_share_job_warms_up_before_work(share_env, enabled, opens, monkeypatch):
    db, sh, A = share_env
    order = []

    async def fake_warm(page, **kw):
        order.append("warmup")
        return {"ok": True}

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
        return "posted", "giả", "https://www.facebook.com/groups/t_wu_g/posts/9/"
    monkeypatch.setattr(wu, "warm_up", fake_warm)
    monkeypatch.setattr(w, "join_group", fj)
    monkeypatch.setattr(w, "share_to_group", fs)
    monkeypatch.setattr(w, "check_share_status", fv)
    asyncio.run(w.process_job(db, sh, "t"))
    assert order == ["warmup", "join", "share", "verify"] and sh.status == "shared"


def test_skipped_job_does_not_warm_up(share_env, enabled, opens, warm_log):
    db, sh, A = share_env
    A.status = "paused"
    asyncio.run(w.process_job(db, sh, "t"))
    assert sh.status == "skipped" and warm_log == [] and opens["opened"] == 0


# ------------------------------------------------------------------ Chromium thật trên bảng tin giả

FEED = ("<html><body style='margin:0'>"
        + "".join(f"<div style='height:420px;border-bottom:1px solid #ccc'>Bài giả {i}</div>" for i in range(40))
        + "</body></html>")


@pytest.mark.browser
def test_real_browser_scrolls_fake_feed(enabled, monkeypatch):
    from playwright.async_api import async_playwright
    monkeypatch.setattr(enabled, "WARMUP_SECONDS_MIN", 0.3)
    monkeypatch.setattr(enabled, "WARMUP_SECONDS_MAX", 0.6)
    seen = []

    async def fake(route):
        seen.append(route.request.url)
        await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=FEED)

    async def go():
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                page = await browser.new_page(viewport={"width": 1280, "height": 720})
                await page.route("**/*", fake)                      # chặn mọi request, không ra mạng
                r = await wu.warm_up(page)
                await page.wait_for_timeout(300)                    # chờ cuộn mượt xong
                return r, await page.evaluate("() => window.scrollY")
            finally:
                await browser.close()
    r, y = asyncio.run(go())
    assert r["ok"] and 3 <= r["scrolls"] <= 5 and r["seconds"] < 5
    assert y > 0                                                     # trang thật sự được cuộn
    assert seen and seen[0] == "https://www.facebook.com/"
