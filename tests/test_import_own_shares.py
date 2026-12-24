"""comment_job tự lấy bài acc mình đã share vào group làm bài để comment (group_post_finder.import_own_shares)."""
from datetime import datetime, timedelta, timezone

import pytest

from app.config import get_settings
from app.db.models import Account, Comment, Group, Post, Share
from app.scheduler import comment_dispatcher as cd
from app.scheduler import jobs
from app.workers import group_membership as gm

GID = "tg_imp_999"


def url(n):
    return f"https://www.facebook.com/groups/{GID}/posts/{n}/"


@pytest.fixture
def world(db, monkeypatch):
    """1 group, acc A (share, active), B (share, checkpoint), C (đã vào group) + 7 share đủ kiểu."""
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(jobs, "SessionLocal", lambda: db)
    monkeypatch.setattr(cd, "pick_comments", lambda db_, post, n, voice="customer": [f"test {voice} {i}" for i in range(n)])
    real = get_settings()

    def set_auto(on):
        monkeypatch.setattr(jobs, "get_settings", lambda: real.model_copy(update={"AUTO_COMMENT": on}))

    now = datetime.now(timezone.utc)
    G = Group(fb_group_id=GID, name="TEST group", url=f"https://www.facebook.com/groups/{GID}", status="active")
    A = Account(fb_uid="t_imp_A", display_name="T sharer", status="active")
    B = Account(fb_uid="t_imp_B", display_name="T dead sharer", status="checkpoint")
    C = Account(fb_uid="t_imp_C", display_name="T member", status="active")
    db.add_all([G, A, B, C]); db.flush()
    gm.record(db, C.id, G.id, "joined")
    # C vào group từ 2 ngày trước (đã nghỉ đủ — mốc nghỉ chung plan 3.2 tính cả lần bấm tham gia)
    db.query(gm.AccountGroup).filter(gm.AccountGroup.account_id == C.id).update(
        {"requested_at": now - timedelta(days=2)})
    C.last_action_at = now - timedelta(days=2)
    cases = {  # tên: (acc, status, link, shared_at, verified_at)
        "s1": (A, "shared", url(111), now - timedelta(hours=1), None),
        "s2": (B, "shared", url(222), now - timedelta(hours=1), None),
        "s3": (A, "pending_approval", url(333), now - timedelta(hours=1), None),
        "s4": (A, "rejected_by_group", url(444), now - timedelta(hours=1), None),
        "s5": (A, "shared", None, now - timedelta(hours=1), None),
        "s6": (A, "shared", url(666), now - timedelta(hours=48), now - timedelta(hours=1)),
        "s7": (A, "shared", url(777), now - timedelta(hours=48), None),
    }
    shares = {}
    for i, (k, (acc, st, u, sa, va)) in enumerate(cases.items()):
        src = Post(source="heyday_page", fb_post_id=f"t_imp_src_{i}", url=f"https://x/t_imp_src_{i}",
                   content=f"Bài gốc {i}", status="done", comment_status="done",
                   published_at=now - timedelta(days=3))
        db.add(src); db.flush()
        s = Share(post_id=src.id, account_id=acc.id, group_id=G.id, status=st, share_url=u, shared_at=sa,
                  verified_at=va)
        db.add(s); db.flush(); shares[k] = s
    db.commit()

    def gpost(n):
        return db.query(Post).filter(Post.source == "group_post", Post.url == url(n)).first()

    return dict(db=db, set_auto=set_auto, A=A, C=C, shares=shares, gpost=gpost)


def test_auto_comment_off_imports_nothing(world):
    db = world["db"]
    before = db.query(Post).filter(Post.source == "group_post").count()
    world["set_auto"](False)
    r = jobs._comment_job_sync()
    assert r["imported"] == 0
    assert db.query(Post).filter(Post.source == "group_post").count() == before


def test_imports_only_good_shares(world):
    world["set_auto"](True)
    jobs._comment_job_sync()
    g = world["gpost"]
    assert g(111) is not None                       # shared, có link, acc active
    assert g(222) is None                           # acc share bị checkpoint
    assert g(333) is None                           # chờ duyệt
    assert g(444) is None                           # bị từ chối
    assert world["db"].query(Post).filter(Post.fb_group_id == GID).count() == 3   # s1, s6, s7 (s5 không link)
    p1 = g(111)
    assert (p1.source, p1.status, p1.content) == ("group_post", "comment_only", "Bài gốc 0")


def test_published_at_uses_later_of_share_and_verify(world):
    world["set_auto"](True)
    jobs._comment_job_sync()
    s = world["shares"]
    assert world["gpost"](111).published_at == s["s1"].shared_at
    assert world["gpost"](666).published_at == s["s6"].verified_at     # duyệt muộn -> tính từ lúc duyệt


def test_dispatch_after_import(world):
    db, g = world["db"], world["gpost"]
    world["set_auto"](True)
    jobs._comment_job_sync()
    c1 = db.query(Comment).filter(Comment.post_id == g(111).id).all()
    c6 = db.query(Comment).filter(Comment.post_id == g(666).id).all()
    assert len(c1) == 1 and len(c6) == 1
    assert g(111).comment_status == g(666).comment_status == "dispatched"
    # 2 bài cùng group, thứ tự xử lý không cố định: acc đã vào group (C) nhận 1 bài, bài kia acc khác
    # (C đang bận); không bài nào giao cho acc đã share (A)
    who = {c1[0].account_id, c6[0].account_id}
    assert world["C"].id in who and world["A"].id not in who and len(who) == 2
    assert g(777).comment_status is None                               # share 48h, chưa duyệt lại -> quá 24h


def test_second_run_no_duplicates(world):
    db = world["db"]
    world["set_auto"](True)
    jobs._comment_job_sync()
    n = db.query(Post).filter(Post.source == "group_post").count()
    r = jobs._comment_job_sync()
    assert r["imported"] == 0
    assert db.query(Post).filter(Post.source == "group_post").count() == n


def test_import_error_does_not_block_dispatch(world, monkeypatch):
    world["set_auto"](True)
    called = []

    def boom(db_):
        raise RuntimeError("giả lập lỗi")

    monkeypatch.setattr(jobs, "import_own_shares", boom)
    monkeypatch.setattr(jobs, "dispatch_new_comment_posts", lambda db_: called.append(1) or 0)
    r = jobs._comment_job_sync()
    assert called == [1] and r["imported"] == 0
