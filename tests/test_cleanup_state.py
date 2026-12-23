"""scripts/cleanup_state.py (plan 0.3): dọn share treo + acc hỏng. Dữ liệu giả, transaction tạm."""
from datetime import datetime, timedelta, timezone

import pytest

from app.db.models import Account, Group, Post, Share


def now():
    return datetime.now(timezone.utc)


GOOD = [{"name": "c_user", "value": "t_cl_ok"}, {"name": "xs", "value": "x"}]


@pytest.fixture
def w(db, conn, monkeypatch):
    from sqlalchemy.orm import Session
    import app.db.session as dbs
    from conftest import load_script
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    acc = {
        "ok": Account(fb_uid="t_cl_ok", status="active", cookies_json=GOOD),
        "cp": Account(fb_uid="t_cl_cp", status="checkpoint", cookies_json=GOOD),
        "no_cookie": Account(fb_uid="t_cl_nc", status="active", cookies_json=None),
        "wrong_uid": Account(fb_uid="t_cl_wu", status="active",
                             cookies_json=[{"name": "c_user", "value": "khac"}, {"name": "xs", "value": "x"}]),
        "paused": Account(fb_uid="t_cl_pa", status="paused", cookies_json=None),
    }
    g_app = Group(fb_group_id="t_cl_g1", name="Nhóm cần duyệt", status="active", requires_approval=True)
    g_free = Group(fb_group_id="t_cl_g2", name="Nhóm thường", status="active", requires_approval=False)
    post = Post(source="heyday_page", fb_post_id="t_cl_p", url="https://fb.com/t_cl", status="done")
    db.add_all(list(acc.values()) + [g_app, g_free, post]); db.flush()
    old, new = now() - timedelta(days=3), now() - timedelta(hours=5)
    sh = {
        "old_pending": Share(post_id=post.id, account_id=acc["ok"].id, group_id=g_app.id, status="pending_approval",
                             shared_at=old, error_message="ghi chú cũ"),
        "old_unconf": Share(post_id=post.id, account_id=acc["cp"].id, group_id=g_free.id,
                            status="shared_unconfirmed", shared_at=old),
        "new_pending": Share(post_id=post.id, account_id=acc["no_cookie"].id, group_id=g_app.id,
                             status="pending_approval", shared_at=new),
        "old_shared": Share(post_id=post.id, account_id=acc["wrong_uid"].id, group_id=g_free.id, status="shared",
                            shared_at=old),
        "old_rejected": Share(post_id=post.id, account_id=acc["paused"].id, group_id=g_app.id,
                              status="rejected_by_group", shared_at=old),
    }
    db.add_all(sh.values())
    db.commit()
    return dict(db=db, acc=acc, sh=sh, g_app=g_app, g_free=g_free, script=load_script("cleanup_state"))


def _status(w):
    w["db"].expire_all()
    return ({k: s.status for k, s in w["sh"].items()}, {k: a.status for k, a in w["acc"].items()})


def test_find_changes(w):
    ch = w["script"].find_changes(w["db"], now(), 2)
    ids = {s.id for s in ch["shares"]}
    assert {w["sh"]["old_pending"].id, w["sh"]["old_unconf"].id} <= ids
    assert not ids & {w["sh"][k].id for k in ("new_pending", "old_shared", "old_rejected")}
    accs = {a.id: why for a, why in ch["accounts"]}
    assert {w["acc"][k].id for k in ("cp", "no_cookie", "wrong_uid")} <= set(accs)
    assert w["acc"]["ok"].id not in accs and w["acc"]["paused"].id not in accs
    assert "không phải acc" in accs[w["acc"]["wrong_uid"].id]
    groups = {g.id: n for g, n in ch["approval_groups"]}
    assert groups[w["g_app"].id] == 3 and w["g_free"].id not in groups   # chờ duyệt ×2 + bị từ chối ×1


def test_dry_run_changes_nothing(w, capsys):
    before = _status(w)
    assert w["script"].main([]) == 0
    out = capsys.readouterr().out
    assert "xem trước" in out and f"share #{w['sh']['old_pending'].id}" in out and "Nhóm cần duyệt" in out
    assert _status(w) == before


def test_apply(w, capsys):
    assert w["script"].main(["--apply"]) == 0
    shares, accs = _status(w)
    assert shares == {"old_pending": "skipped", "old_unconf": "skipped", "new_pending": "pending_approval",
                      "old_shared": "shared", "old_rejected": "rejected_by_group"}
    assert accs == {"ok": "active", "cp": "paused", "no_cookie": "paused", "wrong_uid": "paused", "paused": "paused"}
    msg = w["sh"]["old_pending"].error_message
    assert "trước đó 'pending_approval'" in msg and "ghi chú cũ" in msg   # giữ lịch sử


def test_days_option(w):
    assert w["script"].main(["--days", "0", "--apply"]) == 0
    shares, _ = _status(w)
    assert shares["new_pending"] == "skipped"
