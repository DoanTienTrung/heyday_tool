"""Bộ kiểm tra share lưu link bài (fb_verify) + verify_worker / share_worker ghi lại kết quả."""
import asyncio
import contextlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.browser import fb_verify as fv

P = "https://www.facebook.com/groups/hsvmbgr/posts/987654321/"
NOW = datetime.now(timezone.utc)


# ------------------------------------------------------------------ chuẩn hoá link
@pytest.mark.parametrize("href, expected", [
    ("https://www.facebook.com/groups/hsvmbgr/posts/987654321/?__cft__[0]=AZx", P),
    ("/groups/hsvmbgr/permalink/987654321/", P),
    (P + "?comment_id=111", P),
    ("https://www.facebook.com/groups/hsvmbgr/", None),
    ("https://www.facebook.com/heybayfanpage/posts/123", None),
    (None, None),
], ids=["posts_query", "permalink", "link_comment", "link_group", "link_page", "none"])
def test_group_post_url(href, expected):
    assert fv.group_post_url(href) == expected


# ------------------------------------------------------------------ record_verify
def share(**kw):
    return SimpleNamespace(**{"verify_attempts": None, "verified_at": None, "share_url": None, **kw})


def test_record_verify_posted_replaces_group_link():
    s = share(share_url="https://www.facebook.com/groups/hsvmbgr")
    fv.record_verify(s, "posted", P, NOW)
    assert (s.verified_at, s.share_url, s.verify_attempts) == (NOW, P, 1)


def test_record_verify_keeps_existing_post_link():
    s = share(verify_attempts=2, share_url="https://www.facebook.com/groups/g/posts/5/")
    fv.record_verify(s, "posted", P, NOW)
    assert s.share_url.endswith("/posts/5/") and s.verify_attempts == 3


def test_record_verify_not_found_no_verified_at():
    s = share()
    fv.record_verify(s, "not_found", None, NOW)
    assert s.verified_at is None and s.verify_attempts == 1


def test_record_verify_pending_sets_verified_at():
    s = share()
    fv.record_verify(s, "pending_approval", None, NOW)
    assert s.verified_at == NOW and s.share_url is None


# ------------------------------------------------------------------ trang Facebook giả (Chromium cục bộ)
PENDING_HTML = "<html><body><h1>Nội dung của bạn</h1><div>Đang chờ</div></body></html>"
OTHER = """<div aria-posinset="1"><a href="https://www.facebook.com/groups/hsvmbgr/posts/111111/">2 giờ</a>
  <span>Bài người khác về du lịch</span></div>"""


def own(ts_href, lazy):
    js = ("onmouseover=\"this.href='https://www.facebook.com/groups/hsvmbgr/posts/987654321/?__cft__=x'\""
          if lazy else "")
    return (f'<div aria-posinset="2"><a href="{ts_href}" {js}>1 ngày</a><div>Săn vé rẻ cùng</div>'
            f'<a href="https://www.facebook.com/heybayfanpage">Tổng Đại Lý Vé Máy Bay Heybay</a></div>')


def member_page(body):
    return f"<html><body><div role='feed'>{body}</div></body></html>"


async def _run_check(html, monkeypatch, tmp_path):
    from playwright.async_api import async_playwright
    monkeypatch.setattr(fv, "DEBUG_DIR", tmp_path)
    async with async_playwright() as pw:
        br = await pw.chromium.launch(headless=True)
        page = await br.new_page()

        async def route(r):
            u = r.request.url
            body = PENDING_HTML if "my_pending_content" in u else (html if "/user/" in u else "<html><body>g</body></html>")
            await r.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)
        await page.route("**/*", route)                       # mọi request trả trang giả, không ra mạng

        @contextlib.asynccontextmanager
        async def fake_ctx(account, headless=True):
            yield page, None
        import app.browser.context as ctxm
        monkeypatch.setattr(ctxm, "browser_context", fake_ctx)   # use_page (plan 1.4) mở qua context.browser_context
        try:
            return await fv.check_share_status(SimpleNamespace(fb_uid="1000"), "hsvmbgr", "t_postlink")
        finally:
            await br.close()


@pytest.mark.browser
@pytest.mark.parametrize("name, html, verdict, link", [
    ("link có sẵn", member_page(OTHER + own(P + "?__cft__=x", False)), "posted", P),
    ("link hiện khi rê chuột", member_page(OTHER + own("#", True)), "posted", P),
    ("không có link bài", member_page(OTHER + own("#", False)), "posted", None),
    ("không có bài mình", member_page(OTHER), "not_found", None),
], ids=["link_co_san", "link_khi_re_chuot", "khong_co_link", "khong_co_bai"])
def test_check_share_status_on_fake_page(name, html, verdict, link, monkeypatch, tmp_path):
    v, note, url = asyncio.run(_run_check(html, monkeypatch, tmp_path))
    assert (v, url) == (verdict, link)
    if verdict == "posted" and link is None:
        assert "chưa lấy được link" in note


# ------------------------------------------------------------------ verify_worker -> import bài để comment
def test_verify_worker_saves_link_then_import(db, monkeypatch):
    from app.db.models import Account, Group, Post, Setting, Share
    from app.scheduler import group_post_finder as gpf
    from app.workers import verify_worker as vw

    G = Group(fb_group_id="tg_pl_999", name="TEST", url="https://www.facebook.com/groups/tg_pl_999", status="active")
    A = Account(fb_uid="t_pl_A", status="active")
    src = Post(source="heyday_page", fb_post_id="t_pl_src", url="https://x/t_pl_src", content="Bài gốc",
               status="done", comment_status="done")
    db.add_all([G, A, src]); db.flush()
    sh = Share(post_id=src.id, account_id=A.id, group_id=G.id, status="pending_approval",
               share_url="https://www.facebook.com/groups/tg_pl_999", shared_at=NOW - timedelta(hours=40))
    db.add(sh); db.commit()
    assert not any("tg_pl_999" in (p.url or "") for p in gpf.import_own_shares(db, dry_run=True))

    post_url = "https://www.facebook.com/groups/tg_pl_999/posts/5550001/"

    async def fake_check(acc, gid, tag):
        return "posted", "giả", post_url
    monkeypatch.setattr(vw, "check_share_status", fake_check)
    req = Setting(key=f"{vw.KEY_PREFIX}{src.id}", value={"status": "running"})
    db.add(req); db.flush()
    asyncio.run(vw._process(db, req))
    db.refresh(sh)
    assert (sh.status, sh.share_url, sh.verify_attempts) == ("shared", post_url, 1)
    assert sh.verified_at is not None

    got = [p for p in gpf.import_own_shares(db) if p.url == post_url]
    assert len(got) == 1 and got[0].published_at == sh.verified_at


# ------------------------------------------------------------------ share_worker: link bài sau khi share
@pytest.fixture
def sw_env(db):
    from app.db.models import Account, Group, Post
    G = Group(fb_group_id="tg_sw_999", name="TEST sw", url="https://www.facebook.com/groups/tg_sw_999", status="active")
    A = Account(fb_uid="t_sw_A", status="active")
    P_ = Post(source="heyday_page", fb_post_id="t_sw_p", url="https://x/t_sw_p", content="Bài", status="dispatched")
    db.add_all([G, A, P_]); db.flush()
    return G, A, P_


PL = "https://www.facebook.com/groups/abc/posts/42424242/"


@pytest.mark.parametrize("share_res, verdict, post_url, exp_url, exp_status", [
    ({"success": True, "status": "shared_no_link", "share_url": None}, "posted", PL, PL, "shared"),
    ({"success": True, "status": "shared", "share_url": "https://www.facebook.com/groups/abc"}, "posted", PL, PL, "shared"),
    ({"success": True, "status": "shared", "share_url": "https://www.facebook.com/groups/abc/posts/1/"}, "posted", PL,
     "https://www.facebook.com/groups/abc/posts/1/", "shared"),
    ({"success": True, "status": "shared", "share_url": None}, "pending_approval", None, None, "pending_approval"),
    ({"success": True, "status": "shared", "share_url": None}, "not_found", None, None, "shared"),
], ids=["khong_link_thay_bai", "link_group_thay_bai", "da_co_link_bai", "cho_duyet", "not_found"])
def test_share_worker_post_link(db, sw_env, monkeypatch, share_res, verdict, post_url, exp_url, exp_status):
    from app.db.models import Share
    import app.workers.share_worker as w
    G, A, P_ = sw_env
    sh = Share(post_id=P_.id, account_id=A.id, group_id=G.id, status="running", scheduled_at=NOW)
    db.add(sh); db.flush()

    async def fj(a, u, **kw): return {"status": "already_member", "note": ""}
    async def fs(a, u, g, **kw): return share_res
    async def fvc(*a, **kw): return (verdict, "giả", post_url)
    monkeypatch.setattr(w, "join_group", fj)
    monkeypatch.setattr(w, "share_to_group", fs)
    monkeypatch.setattr(w, "check_share_status", fvc)
    asyncio.run(w.process_job(db, sh, "t"))
    assert (sh.status, sh.share_url) == (exp_status, exp_url)
    assert (sh.verified_at is not None) == (verdict != "not_found")
