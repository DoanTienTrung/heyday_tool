"""Plan 1.4: mỗi việc chỉ mở trình duyệt 1 lần.
share = vào group → share → xác minh; comment = vào group (nếu cần) → comment, trong cùng 1 phiên (SharedBrowser).
Không mở trình duyệt thật: browser_context được thay bằng bản giả có đếm số lần mở."""
import asyncio
import contextlib
from datetime import datetime, timezone

import pytest

import app.browser.context as ctx
import app.workers.comment_worker as cw
import app.workers.group_membership as gm
import app.workers.share_worker as w
from app.browser.context import SharedBrowser, use_page
from app.db.models import Account, Comment, Group, Post, Share
from app.strategies.browser_comment import BrowserCommentResult


class FakePage:
    def __init__(self, n):
        self.n, self.closed, self.urls = n, False, []

    def is_closed(self):
        return self.closed

    async def goto(self, url, **kw):            # bước thật nào lỡ chạy thì dừng ngay, không ra mạng
        self.urls.append(url)
        raise RuntimeError("trang giả: không mở mạng")


@pytest.fixture
def opens(monkeypatch):
    """Thay browser_context: đếm số lần mở; mỗi lần mở là 1 FakePage mới."""
    log = {"opened": 0, "closed": 0, "pages": []}

    @contextlib.asynccontextmanager
    async def fake(account, headless=True):
        log["opened"] += 1
        page = FakePage(log["opened"])
        log["pages"].append(page)
        try:
            yield page, None
        finally:
            log["closed"] += 1
    monkeypatch.setattr(ctx, "browser_context", fake)
    return log


# ------------------------------------------------------------------ SharedBrowser

def test_shared_browser_lazy_and_single(opens):
    async def go():
        async with SharedBrowser(object()) as sb:
            pass                                         # không bước nào cần -> không mở
        async with SharedBrowser(object()) as sb:
            p1, _ = await sb.get()
            async with use_page(None, sb) as (p2, _):
                pass
            async with use_page(None, sb) as (p3, _):
                pass
        return p1, p2, p3
    p1, p2, p3 = asyncio.run(go())
    assert p1 is p2 is p3 and opens["opened"] == 1 and opens["closed"] == 1


def test_shared_browser_reopens_dead_tab(opens):
    async def go():
        async with SharedBrowser(type("A", (), {"fb_uid": "x"})()) as sb:
            p1, _ = await sb.get()
            p1.closed = True                              # trình duyệt sập giữa chừng
            p2, _ = await sb.get()
            return p1, p2, sb.opens
    p1, p2, n = asyncio.run(go())
    assert p1 is not p2 and n == 2 and opens["closed"] == 2


def test_shared_browser_closes_on_error(opens):
    async def go():
        async with SharedBrowser(object()) as sb:
            await sb.get()
            raise ValueError("lỗi giữa việc")
    with pytest.raises(ValueError):
        asyncio.run(go())
    assert opens["opened"] == opens["closed"] == 1


def test_use_page_without_shared_opens_each_time(opens):
    async def go():
        for _ in range(2):
            async with use_page(object()) as _pc:
                pass
    asyncio.run(go())
    assert opens["opened"] == 2                             # chỗ khác (verify_worker, script) vẫn như cũ


# ------------------------------------------------------------------ hàm thật dùng phiên chung, không tự mở

@pytest.mark.parametrize("call", ["join", "share", "verify", "comment"])
def test_real_steps_use_shared_page(call, opens, monkeypatch, tmp_path):
    import app.browser.fb_join as fj
    import app.browser.fb_share as fs
    import app.browser.fb_verify as fv
    import app.strategies.browser_comment as bc
    for mod in (fj, fs, fv, bc):
        if hasattr(mod, "DEBUG_DIR"):
            monkeypatch.setattr(mod, "DEBUG_DIR", tmp_path)
    acc = type("A", (), {"fb_uid": "t_one_1"})()
    steps = {
        "join": lambda sb: fj.join_group(acc, "https://www.facebook.com/groups/g1", shared=sb),
        "share": lambda sb: fs.share_to_group(acc, "https://www.facebook.com/p/1",
                                              {"fb_group_id": "g1", "name": "G"}, shared=sb),
        "verify": lambda sb: fv.check_share_status(acc, "g1", "t", shared=sb),
        "comment": lambda sb: bc.comment_with_browser(acc, "https://www.facebook.com/p/1", "x", shared=sb),
    }

    async def go():
        async with SharedBrowser(acc) as sb:
            page, _ = await sb.get()
            await steps[call](sb)                       # bước chạy trên FakePage -> trả lỗi, không văng
            return page
    page = asyncio.run(go())
    assert opens["opened"] == 1 and page.urls             # dùng đúng tab của phiên chung


# ------------------------------------------------------------------ share worker: 1 việc = 1 lần mở

@pytest.fixture
def share_env(db):
    G = Group(fb_group_id="t_one_g", name="TEST one", url="https://www.facebook.com/groups/t_one_g",
              status="candidate", fail_count=0, join_fail_count=0)
    A = Account(fb_uid="t_one_A", status="active")
    P = Post(source="heyday_page", fb_post_id="t_one_p", url="https://x/t_one_p", content="Bài", status="dispatched")
    db.add_all([G, A, P])
    db.commit()
    sh = Share(post_id=P.id, account_id=A.id, group_id=G.id, status="running", scheduled_at=datetime.now(timezone.utc))
    db.add(sh)
    db.flush()
    return db, sh


def _fake_steps(monkeypatch, join_status="joined"):
    """Bước giả nhưng mở trình duyệt đúng cách hàm thật làm (use_page + shared); ghi lại tab đã dùng."""
    used = []

    async def fj(acc, url, shared=None):
        async with use_page(acc, shared) as (page, _):
            used.append(("join", page))
        return {"status": join_status, "note": ""}

    async def fs(acc, url, group, shared=None):
        async with use_page(acc, shared) as (page, _):
            used.append(("share", page))
        return {"success": True, "status": "shared", "share_url": None}

    async def fv(acc, gid, tag, shared=None):
        async with use_page(acc, shared) as (page, _):
            used.append(("verify", page))
        return "posted", "giả", "https://www.facebook.com/groups/t_one_g/posts/9/"
    monkeypatch.setattr(w, "join_group", fj)
    monkeypatch.setattr(w, "share_to_group", fs)
    monkeypatch.setattr(w, "check_share_status", fv)
    return used


def test_share_job_opens_browser_once(share_env, opens, monkeypatch):
    db, sh = share_env
    used = _fake_steps(monkeypatch)
    asyncio.run(w.process_job(db, sh, "t"))
    assert [s for s, _ in used] == ["join", "share", "verify"]
    assert len({id(p) for _, p in used}) == 1                       # cùng 1 tab
    assert opens["opened"] == opens["closed"] == 1
    assert sh.status == "shared" and sh.share_url.endswith("/posts/9/")


def test_share_job_stops_after_join_pending(share_env, opens, monkeypatch):
    db, sh = share_env
    used = _fake_steps(monkeypatch, join_status="pending_approval")
    asyncio.run(w.process_job(db, sh, "t"))
    assert [s for s, _ in used] == ["join"] and opens["opened"] == 1 and sh.status == "join_pending"


def test_share_job_skipped_opens_nothing(share_env, opens, monkeypatch):
    db, sh = share_env
    db.get(Account, sh.account_id).status = "paused"
    used = _fake_steps(monkeypatch)
    asyncio.run(w.process_job(db, sh, "t"))
    assert used == [] and opens["opened"] == 0 and sh.status == "skipped"


# ------------------------------------------------------------------ comment worker

@pytest.fixture
def cmt_env(db):
    G = Group(fb_group_id="t_one_cg", name="TEST one c", url="https://www.facebook.com/groups/t_one_cg",
              status="active", fail_count=0, join_fail_count=0)
    A = Account(fb_uid="t_one_cA", status="active")
    P = Post(source="group_post", fb_post_id="t_one_cp", fb_group_id="t_one_cg", url="https://x/t_one_cp",
             content="Bài", status="done")
    db.add_all([G, A, P])
    db.commit()
    c = Comment(post_id=P.id, account_id=A.id, strategy="browser", content="hay {TAG}", status="running",
                scheduled_at=datetime.now(timezone.utc))
    db.add(c)
    db.commit()
    return db, c, P, A, G


def _fake_comment_steps(monkeypatch):
    used = []

    async def fj(acc, url, shared=None):
        async with use_page(acc, shared) as (page, _):
            used.append(("join", page))
        return {"status": "joined", "note": ""}

    async def fc(acc, url, text_, shared=None):
        async with use_page(acc, shared) as (page, _):
            used.append(("comment", page))
        return BrowserCommentResult(status="posted", comment_id="1", comment_url="https://x/c/1",
                                    tag_succeeded=True, tag_detail="")
    monkeypatch.setattr(gm, "join_group", fj)
    monkeypatch.setattr(cw.browser_comment, "comment_with_browser", fc)
    return used


def test_comment_join_and_post_one_session(cmt_env, opens, monkeypatch):
    db, c, P, A, G = cmt_env
    used = _fake_comment_steps(monkeypatch)
    asyncio.run(cw._run_browser(db, c, P, "t"))
    assert [s for s, _ in used] == ["join", "comment"] and len({id(p) for _, p in used}) == 1
    assert opens["opened"] == opens["closed"] == 1 and c.status == "posted"


def test_comment_member_already_opens_once(cmt_env, opens, monkeypatch):
    db, c, P, A, G = cmt_env
    gm.record(db, A.id, G.id, "already_member", "")
    db.commit()
    used = _fake_comment_steps(monkeypatch)
    asyncio.run(cw._run_browser(db, c, P, "t"))
    assert [s for s, _ in used] == ["comment"] and opens["opened"] == 1
