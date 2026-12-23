"""Job comment của scheduler (jobs.comment_job): xếp comment khi AUTO_COMMENT bật, đóng bài đã xong, đăng ký 5 phút/lần."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import app.scheduler.comment_dispatcher as cd
import app.scheduler.jobs as jobs
from app.config import get_settings
from app.db.models import Comment, Post

NOW = datetime.now(timezone.utc)


@pytest.fixture
def w(db, monkeypatch):
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(jobs, "SessionLocal", lambda: db)
    monkeypatch.setattr(jobs, "import_own_shares", lambda db_: [])      # phần lấy bài từ share test riêng
    calls = []

    def fake_pick(db_, post, n, voice="customer"):
        calls.append((post.id, voice, n))
        return [f"[{voice}] câu test số {i} cho bài {post.id} rất ổn" for i in range(n)]
    monkeypatch.setattr(cd, "pick_comments", fake_pick)
    real = get_settings()
    # bài Page có 1 comment API chỉ khi có token -> cố định để test không phụ thuộc .env
    monkeypatch.setattr(cd, "get_settings", lambda: real.model_copy(update={"FB_PAGE_ACCESS_TOKEN": "test"}))

    def set_auto(on):
        monkeypatch.setattr(jobs, "get_settings", lambda: real.model_copy(update={"AUTO_COMMENT": on}))

    for p in db.query(Post).filter(Post.comment_status.is_(None)).all():   # bài thật không chen vào test
        p.comment_status = "test_hidden"
    mk = lambda k, **kw: Post(source="heyday_page", fb_post_id=f"TEST_{k}_job", url=f"https://fb.com/test/{k}",
                              content="test", **kw)
    pA = mk("A", published_at=NOW - timedelta(hours=1))
    pB = mk("B", published_at=NOW - timedelta(hours=2))
    pOld = mk("OLD", published_at=NOW - timedelta(hours=50))
    pDone = mk("DONE", comment_status="dispatched")
    db.add_all([pA, pB, pOld, pDone]); db.flush()
    db.add(Comment(post_id=pDone.id, strategy="api", content="x", status="posted"))
    db.commit()   # chốt savepoint: db.rollback() trong code (bài lỗi) không xoá dữ liệu test
    return dict(db=db, calls=calls, set_auto=set_auto, A=pA, B=pB, OLD=pOld, DONE=pDone)


def run():
    return asyncio.run(jobs.comment_job())


def test_auto_off_only_finalizes(w):
    w["set_auto"](False)
    r = run()
    assert r["dispatched"] == 0 and not w["calls"]
    assert w["DONE"].comment_status == "done"
    assert w["A"].comment_status is None


def test_one_post_failing_does_not_block_others(w, monkeypatch):
    db = w["db"]
    w["set_auto"](True)
    real = cd.dispatch_comments

    def flaky(db_, post, *a, **k):
        if post.id == w["A"].id:
            raise RuntimeError("AI sập giả lập")
        return real(db_, post, *a, **k)
    monkeypatch.setattr(cd, "dispatch_comments", flaky)
    r = run()
    assert r["dispatched"] == 1
    assert w["A"].comment_status is None                 # lỗi -> lần sau thử lại
    assert w["B"].comment_status == "dispatched"
    assert w["OLD"].comment_status is None               # quá 24h
    assert db.query(Comment).filter(Comment.post_id == w["B"].id, Comment.strategy == "api").count() == 1

    monkeypatch.setattr(cd, "dispatch_comments", real)
    n_b = db.query(Comment).filter(Comment.post_id == w["B"].id).count()
    r = run()
    assert r["dispatched"] == 1 and w["A"].comment_status == "dispatched"
    assert db.query(Comment).filter(Comment.post_id == w["B"].id).count() == n_b      # không xếp trùng


def test_finalize_when_no_pending_left(w):
    db = w["db"]
    w["set_auto"](True)
    run()
    run()
    assert w["B"].comment_status == "dispatched"         # còn comment pending
    for c in db.query(Comment).filter(Comment.post_id == w["B"].id):
        c.status = "posted"
    db.flush()
    run()
    assert w["B"].comment_status == "done"


def test_scheduler_registers_comment_job(monkeypatch):
    captured = {}

    class FakeSched:
        def __init__(self, **k):
            self.jobs = []
            captured["s"] = self

        def add_job(self, func, **k):
            self.jobs.append((func, k))

        def start(self):
            raise SystemExit

    async def noop():
        return {}
    monkeypatch.setattr(jobs, "AsyncIOScheduler", FakeSched)
    monkeypatch.setattr(jobs, "check_page_heyday_once", noop)
    with pytest.raises(SystemExit):
        asyncio.run(jobs._run_scheduler())
    ids = {k["id"]: (f, k) for f, k in captured["s"].jobs}
    assert "dispatch_comments" in ids and ids["dispatch_comments"][0] is jobs.comment_job
    assert "0:05:00" in str(ids["dispatch_comments"][1]["trigger"])
    assert ids["dispatch_comments"][1]["max_instances"] == 1
