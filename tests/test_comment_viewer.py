"""Kiểm tra comment bằng acc xem (G2): chọn acc xem, ghi kết quả. Việc mở trình duyệt được giả lập."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.browser.fb_comment_check import CommentCheckResult as R
from app.db.models import Account, AccountGroup, Comment, Group, Post, Share
import app.strategies.comment_verify as cv


def now():
    return datetime.now(timezone.utc)


@pytest.fixture
def w(db):
    """Ẩn acc thật; tạo 5 acc active + 1 checkpoint, 1 bài Page có comment đủ loại, 1 group + bài trong group."""
    db.execute(text("UPDATE accounts SET status='test_hidden' WHERE status='active'"))
    a = [Account(fb_uid=f"t_cv_{i}", display_name=f"acc{i}", status="active") for i in range(1, 6)]
    cp = Account(fb_uid="t_cv_cp", display_name="accCP", status="checkpoint")
    page_post = Post(source="heyday_page", fb_post_id="t_cv_p", url="https://fb.com/t_cv/p", content="t", status="done")
    grp = Group(fb_group_id="t_cv_g", name="Nhóm test", url="https://fb.com/groups/t_cv_g", status="active")
    gpost = Post(source="group_post", fb_post_id="t_cv_gp", fb_group_id="t_cv_g",
                 url="https://www.facebook.com/groups/t_cv_g/posts/1/", content="t", status="comment_only")
    db.add_all(a + [cp, page_post, grp, gpost]); db.flush()
    u = lambda n: f"https://fb.com/t_cv/p?comment_id={n}"
    c = {
        "c1": Comment(post_id=page_post.id, account_id=a[0].id, strategy="browser", content="x {TAG}", status="posted",
                      comment_url=u(1), comment_id="9_1", tag_succeeded=True),
        "c2": Comment(post_id=page_post.id, account_id=a[1].id, strategy="browser", content="x {TAG}", status="hidden",
                      comment_url=u(2), comment_id="9_2", tag_succeeded=True),
        "api": Comment(post_id=page_post.id, account_id=None, strategy="api", content="x {TAG}", status="posted",
                       comment_url=u(3), comment_id="9_3"),
        "pending": Comment(post_id=page_post.id, account_id=a[2].id, strategy="browser", content="x {TAG}", status="pending"),
        "no_url": Comment(post_id=page_post.id, account_id=a[0].id, strategy="browser", content="x {TAG}", status="posted"),
        "c6": Comment(post_id=page_post.id, account_id=a[3].id, strategy="browser", content="x {TAG}", status="not_visible",
                      comment_url=u(6), comment_id="9_6"),
        "g1": Comment(post_id=gpost.id, account_id=a[0].id, strategy="browser", content="x {TAG}", status="posted",
                      comment_url=gpost.url + "?comment_id=7", comment_id="1_7"),
    }
    db.add_all(c.values())
    # group: acc2 và acc5 đã vào; acc5 là acc share bài này vào group
    db.add_all([AccountGroup(account_id=a[1].id, group_id=grp.id, status="joined"),
                AccountGroup(account_id=a[4].id, group_id=grp.id, status="joined"),
                Share(post_id=page_post.id, account_id=a[4].id, group_id=grp.id, share_url=gpost.url,
                      status="shared", join_status="joined")])
    db.commit()
    return dict(db=db, a=a, cp=cp, post=page_post, gpost=gpost, grp=grp, c=c)


# ------------------------------------------------------------------ chọn comment + acc xem
def test_targets_only_account_comments_with_link(w):
    assert [c.id for c in cv.viewer_targets(w["db"], w["post"])] == [w["c"][k].id for k in ("c1", "c2", "c6")]


def test_pick_viewer_page_post(w):
    db, a = w["db"], w["a"]
    authors = {a[0].id, a[1].id, a[3].id}
    a[2].last_used_at = now()                       # acc5 chưa dùng bao giờ -> đứng trước acc3
    db.flush()
    v, _ = cv.pick_viewer(db, w["post"], authors)
    assert v.id == a[4].id
    # acc5 đang bận (có comment running ở bài khác) -> acc3
    db.add(Comment(post_id=w["gpost"].id, account_id=a[4].id, strategy="browser", content="x {TAG}", status="running"))
    db.flush()
    v, _ = cv.pick_viewer(db, w["post"], authors)
    assert v.id == a[2].id
    # acc3 bị giới hạn tần suất -> không còn ai (checkpoint không được chọn)
    a[2].rate_limit_until = now() + timedelta(hours=1)
    db.flush()
    v, note = cv.pick_viewer(db, w["post"], authors)
    assert v is None and "không có acc xem phù hợp" in note


def test_pick_viewer_group_post_needs_member_not_sharer(w):
    db, a = w["db"], w["a"]
    v, _ = cv.pick_viewer(db, w["gpost"], {a[0].id})
    assert v.id == a[1].id                           # acc2 đã vào group; acc5 cũng vào nhưng là acc share bài
    db.query(AccountGroup).filter(AccountGroup.account_id == a[1].id).delete()
    db.flush()
    v, note = cv.pick_viewer(db, w["gpost"], {a[0].id})
    assert v is None and "đã vào group" in note


def test_pick_viewer_group_missing(w):
    w["gpost"].fb_group_id = "t_cv_khong_co"
    v, note = cv.pick_viewer(w["db"], w["gpost"], set())
    assert v is None and "không thấy group" in note


# ------------------------------------------------------------------ ghi kết quả
@pytest.mark.parametrize("start, res, status, tag", [
    ("posted", R("visible", True, "thấy"), "posted", True),
    ("not_visible", R("visible", False, "thấy"), "posted", False),       # trước không thấy, giờ thấy lại
    ("posted", R("not_visible", None, "không thấy"), "not_visible", True),
    ("hidden", R("not_visible", None, "không thấy"), "hidden", True),     # Graph đã biết là bị ẩn: giữ
    ("posted", R("unknown", None, "chưa chắc"), "posted", True),
    ("posted", R("post_unavailable", None, "không xem được bài"), "posted", True),
], ids=["thay_co_tag", "thay_lai", "khong_thay", "hidden_giu_nguyen", "chua_chac", "khong_xem_duoc_bai"])
def test_apply_viewer_result(start, res, status, tag, w):
    c, viewer = w["c"]["c1"], w["a"][2]
    c.status = start
    assert cv.apply_viewer_result(c, res, viewer, now()) == res.verdict
    assert (c.status, c.tag_succeeded, c.verify_attempts) == (status, tag, 1)
    assert f"acc #{viewer.id}" in c.error_message and res.note in c.error_message
    assert (c.verified_at is not None) == (res.verdict in ("visible", "not_visible"))
    assert ("chưa kết luận" in c.error_message) == (res.verdict not in ("visible", "not_visible"))


def test_apply_viewer_blocked_changes_nothing(w):
    c = w["c"]["c1"]
    assert cv.apply_viewer_result(c, R("checkpoint", None, "bị chặn"), w["a"][2], now()) == "checkpoint"
    assert (c.status, c.verify_attempts or 0, c.error_message) == ("posted", 0, None)


# ------------------------------------------------------------------ cả bài
def test_verify_post_with_viewer(w):
    db, c = w["db"], w["c"]
    seen = {}

    async def fake_check(viewer, items):
        seen["viewer"], seen["items"] = viewer.id, items
        return [R("visible", False, "thấy"), R("not_visible", None, "không thấy"), R("visible", True, "thấy")]
    out = asyncio.run(cv.verify_post_with_viewer(db, w["post"], check=fake_check))
    assert seen["items"] == [(c[k].comment_url, c[k].comment_id) for k in ("c1", "c2", "c6")]
    assert seen["viewer"] not in {c[k].account_id for k in ("c1", "c2", "c6")}
    assert out["counts"] == {"visible": 2, "not_visible": 1} and out["viewer"] == seen["viewer"]
    db.expire_all()
    assert [(c[k].status, c[k].tag_succeeded) for k in ("c1", "c2", "c6")] == \
        [("posted", False), ("hidden", True), ("posted", True)]
    v = db.get(Account, seen["viewer"])
    assert v.status == "active" and v.last_used_at is not None


def test_verify_post_viewer_checkpoint(w):
    db, c = w["db"], w["c"]

    async def fake_check(viewer, items):
        return [R("checkpoint", None, "FB chặn")] + [R("unknown", None, "chưa kiểm tra")] * (len(items) - 1)
    out = asyncio.run(cv.verify_post_with_viewer(db, w["post"], check=fake_check))
    db.expire_all()
    assert db.get(Account, out["viewer"]).status == "checkpoint" and "checkpoint" in out["note"]
    assert [c[k].status for k in ("c1", "c2", "c6")] == ["posted", "hidden", "not_visible"]


def test_verify_post_nothing_to_check(w):
    db = w["db"]

    async def never(viewer, items):
        raise AssertionError("không được mở trình duyệt")
    for k in ("c1", "c2", "c6"):
        w["c"][k].status = "deleted"
    db.flush()
    out = asyncio.run(cv.verify_post_with_viewer(db, w["post"], check=never))
    assert out["viewer"] is None and "không có comment" in out["note"]


# ------------------------------------------------------------------ G3: yêu cầu từ giao diện + verify_worker
from datetime import datetime as _dt                       # noqa: E402

from app.db.models import Setting                          # noqa: E402
import app.workers.verify_requests as vr                   # noqa: E402


def test_comment_request_separate_from_share_request(w):
    db, pid = w["db"], w["post"].id
    vr.request_comment_verify(db, pid)
    assert vr.get_comment_request(db, pid)["status"] == "requested"
    assert vr.get_request(db, pid) is None                 # yêu cầu kiểm tra share của bài không bị đụng


@pytest.mark.parametrize("req, busy", [
    (None, False),
    ({"status": "done"}, False),
    ({"status": "requested", "requested_at": "2026-12-23T10:00:00+00:00"}, True),
    ({"status": "running", "requested_at": "2026-12-23T09:00:00+00:00", "started_at": "2026-12-23T10:00:00+00:00"}, True),
    ({"status": "running", "started_at": "2026-12-23T09:00:00+00:00"}, False),     # treo quá 30 phút
    ({"status": "requested"}, True),
], ids=["chua_gui", "xong", "vua_gui", "dang_chay", "treo_qua_30_phut", "thieu_gio"])
def test_request_busy(req, busy):
    assert vr.request_busy(req, now=_dt.fromisoformat("2026-12-23T10:10:00+00:00")) is busy


@pytest.fixture
def worker(w, conn, monkeypatch):
    """verify_worker chạy trên transaction tạm; giấu yêu cầu thật để worker chỉ thấy yêu cầu của test."""
    from sqlalchemy.orm import Session
    import app.workers.verify_worker as vw
    db = w["db"]
    db.execute(text("UPDATE settings SET key = 'test_hidden:' || key WHERE key LIKE 'verify\\_%'"))
    db.commit()
    monkeypatch.setattr(vw, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    return vw


def test_worker_handles_comment_request(worker, w, monkeypatch):
    import app.browser.fb_comment_check as fcc
    db, c = w["db"], w["c"]
    calls = []

    async def fake_check(viewer, items):
        calls.append((viewer.id, items))
        return [R("visible", True, "thấy"), R("not_visible", None, "không thấy"), R("visible", False, "thấy")]
    monkeypatch.setattr(fcc, "check_comments", fake_check)
    vr.request_comment_verify(db, w["post"].id)
    asyncio.run(worker.worker_loop(stop_when_idle=True))
    assert len(calls) == 1 and len(calls[0][1]) == 3
    db.expire_all()
    req = vr.get_comment_request(db, w["post"].id)
    assert req["status"] == "done" and req["counts"] == {"visible": 2, "not_visible": 1}
    assert req["viewer"] == calls[0][0] and f"#{calls[0][0]}" in req["note"]
    assert [c[k].status for k in ("c1", "c2", "c6")] == ["posted", "hidden", "posted"]


def test_worker_comment_request_error(worker, w, monkeypatch):
    import app.browser.fb_comment_check as fcc

    async def boom(viewer, items):
        raise RuntimeError("trình duyệt hỏng")
    monkeypatch.setattr(fcc, "check_comments", boom)
    vr.request_comment_verify(w["db"], w["post"].id)
    asyncio.run(worker.worker_loop(stop_when_idle=True))
    w["db"].expire_all()
    req = vr.get_comment_request(w["db"], w["post"].id)
    assert req["status"] == "error" and "trình duyệt hỏng" in req["error"]


def test_worker_no_viewer_still_done(worker, w, monkeypatch):
    """Bài group không có acc xem phù hợp → xong, ghi lý do, không mở trình duyệt."""
    import app.browser.fb_comment_check as fcc

    async def never(viewer, items):
        raise AssertionError("không được mở trình duyệt")
    monkeypatch.setattr(fcc, "check_comments", never)
    db = w["db"]
    db.query(AccountGroup).delete()
    db.commit()
    vr.request_comment_verify(db, w["gpost"].id)
    asyncio.run(worker.worker_loop(stop_when_idle=True))
    db.expire_all()
    req = vr.get_comment_request(db, w["gpost"].id)
    assert req["status"] == "done" and req["viewer"] is None and "không có acc xem phù hợp" in req["note"]


# ------------------------------------------------------------------ bước 4: scripts/verify_comments.py
@pytest.fixture
def script(w, conn, monkeypatch):
    from sqlalchemy.orm import Session
    import app.db.session as dbs
    from conftest import load_script
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    return load_script("verify_comments")


async def _fake_ok(viewer, items):
    return [R("visible", True, "thấy"), R("not_visible", None, "không thấy"), R("visible", False, "thấy")]


def _state(w):
    w["db"].expire_all()
    return [(w["c"][k].status, w["c"][k].tag_succeeded) for k in ("c1", "c2", "c6")]


def test_script_dry_run_changes_nothing(script, w, capsys):
    before = _state(w)
    assert asyncio.run(script.main(["--post-id", str(w["post"].id)], check=_fake_ok)) == 0
    out = capsys.readouterr().out
    assert "dry-run" in out and "NGƯỜI KHÁC KHÔNG THẤY" in out and "posted → posted" not in out
    assert "not_visible → posted" in out and "KHÔNG có tag @Page" in out
    assert _state(w) == before
    assert all(a.last_used_at is None for a in w["a"])


def test_script_apply_writes(script, w, capsys):
    assert asyncio.run(script.main(["--post-id", str(w["post"].id), "--apply"], check=_fake_ok)) == 0
    assert _state(w) == [("posted", True), ("hidden", True), ("posted", False)]


def test_script_viewer_override(script, w, capsys):
    a = w["a"]
    seen = []

    async def fake(viewer, items):
        seen.append(viewer.id)
        return await _fake_ok(viewer, items)
    pid = str(w["post"].id)
    assert asyncio.run(script.main(["--post-id", pid, "--viewer-id", str(a[4].id)], check=fake)) == 0
    assert seen == [a[4].id]
    # acc #1 là người đăng comment c1 -> không được làm acc xem
    assert asyncio.run(script.main(["--post-id", pid, "--viewer-id", str(a[0].id)], check=fake)) == 1
    assert f"acc #{a[0].id} không dùng làm acc xem được" in capsys.readouterr().out
    assert seen == [a[4].id]


@pytest.mark.parametrize("verdict", ["checkpoint", "logged_out"])
def test_script_dry_run_still_marks_blocked_viewer(verdict, script, w, capsys):
    """Plan 0.1 (lỗi acc #6): chạy thử mà acc xem bị chặn / đăng xuất -> acc xem VẪN chuyển 'checkpoint';
    comment và các acc khác không đổi, last_used_at không ghi."""
    seen = []

    async def cp(viewer, items):
        seen.append(viewer.id)
        return [R(verdict, None, "FB chặn")] + [R("unknown", None, "chưa kiểm tra")] * (len(items) - 1)
    before = _state(w)
    assert asyncio.run(script.main(["--post-id", str(w["post"].id)], check=cp)) == 0
    out = capsys.readouterr().out
    assert f"Acc xem #{seen[0]} đã chuyển 'checkpoint' trong DB" in out
    assert _state(w) == before
    w["db"].expire_all()
    assert {a.id: a.status for a in w["a"]} == {a.id: ("checkpoint" if a.id == seen[0] else "active") for a in w["a"]}
    assert db_last_used(w, seen[0]) is None
    # lần sau không chọn lại acc đó làm acc xem
    asyncio.run(script.main(["--post-id", str(w["post"].id)], check=cp))
    assert seen[1] != seen[0]


def db_last_used(w, acc_id):
    return w["db"].get(Account, acc_id).last_used_at


def test_script_missing_post(script, capsys):
    assert asyncio.run(script.main(["--post-id", "999999999"], check=_fake_ok)) == 1
    assert "Không có bài" in capsys.readouterr().out
