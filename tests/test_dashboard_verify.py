"""Plan 5.3: nút "Kiểm tra bài này" (share chờ duyệt) khoá khi yêu cầu đang chờ/chạy, nhưng treo quá 30 phút (worker
bị tắt giữa chừng) thì mở lại — như nút kiểm tra comment. Dữ liệu giả, DB trong giao dịch huỷ cuối test, không mạng."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

from app.db.models import Account, Group, Post, Setting, Share
from app.workers import verify_requests as vr


def iso(minutes_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")


@pytest.fixture
def post(db):
    A = Account(fb_uid="t_dv_A", status="active")
    G = Group(fb_group_id="t_dv_g", name="TEST dv", url="https://www.facebook.com/groups/t_dv_g", status="active")
    P = Post(source="heyday_page", fb_post_id="t_dv_p", url="https://x/t_dv_p", content="Bài dv", status="done")
    db.add_all([A, G, P]); db.flush()
    db.add(Share(post_id=P.id, account_id=A.id, group_id=G.id, status="pending_approval"))
    db.commit()
    return P


def set_req(db, post_id, value):
    db.merge(Setting(key=f"{vr.KEY_PREFIX}{post_id}", value=value))
    db.commit()


@pytest.fixture
def run(conn, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from conftest import ROOT
    import app.db.session as dbs
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    monkeypatch.chdir(ROOT)
    monkeypatch.syspath_prepend(str(ROOT / "dashboard"))

    def go():
        # Chỉ chạy khối kiểm tra share (trang đầy đủ có ở test_dashboard.py). Thân hàm page() phải là ASCII.
        def page():
            import streamlit_app
            from app.db import session as dbs_
            streamlit_app.share_verify_box(dbs_.SessionLocal())
        at = AppTest.from_function(page, default_timeout=60).run()
        assert not at.exception, [e.value for e in at.exception]
        return at
    return go


def btn(at):
    return next(b for b in at.button if "Kiểm tra bài này" in b.label)


def hint(at):
    return " ".join(m.value for m in at.markdown if "Lần gần nhất" in m.value)


@pytest.mark.parametrize("value, disabled, stale", [
    ({"status": "running", "requested_at": iso(41), "started_at": iso(40)}, False, True),     # treo -> mở lại
    ({"status": "requested", "requested_at": iso(45)}, False, True),                          # chưa ai nhận, treo
    ({"status": "running", "requested_at": iso(6), "started_at": iso(5)}, True, False),       # đang chạy thật
    ({"status": "requested", "requested_at": iso(1)}, True, False),
    ({"status": "done", "requested_at": iso(90), "counts": {"posted": 1}}, False, False),
])
def test_button_state(db, post, run, value, disabled, stale):
    set_req(db, post.id, value)
    at = run()
    assert btn(at).disabled is disabled
    assert ("treo quá 30 phút" in hint(at)) is stale


def test_stale_request_can_be_sent_again(db, post, run):
    set_req(db, post.id, {"status": "running", "requested_at": iso(41), "started_at": iso(40)})
    at = run()
    btn(at).click().run()
    db.expire_all()
    req = vr.get_request(db, post.id)
    assert req["status"] == "requested" and datetime.fromisoformat(req["requested_at"]) > datetime.now(
        timezone.utc) - timedelta(minutes=1)


def test_stale_note_helper():
    import importlib
    import sys
    from conftest import ROOT
    sys.path.insert(0, str(ROOT / "dashboard"))
    try:
        app = importlib.import_module("streamlit_app")
    finally:
        sys.path.remove(str(ROOT / "dashboard"))
    assert app.stale_note(None) == "" and app.stale_note({"status": "done", "requested_at": iso(99)}) == ""
    assert "treo" in app.stale_note({"status": "requested", "requested_at": iso(31)})
    assert app.stale_note({"status": "running", "started_at": iso(2)}) == ""


# ------------------------------------------------------------------ nút kiểm tra comment (đã đúng từ trước) + dòng "treo"
@pytest.mark.parametrize("minutes, stale", [(40, True), (3, False)])
def test_comment_verify_stale_note(db, conn, monkeypatch, minutes, stale):
    from streamlit.testing.v1 import AppTest
    from conftest import ROOT
    import app.db.session as dbs
    from app.db.models import Comment
    A = Account(fb_uid="t_dv_cA", status="active")
    P = Post(source="heyday_page", fb_post_id="t_dv_cp", url="https://x/t_dv_cp", content="Bài cmt", status="done")
    db.add_all([A, P]); db.flush()
    db.add(Comment(post_id=P.id, account_id=A.id, strategy="browser", content="hay", status="posted",
                   comment_url="https://www.facebook.com/x?comment_id=1"))
    db.merge(Setting(key=f"{vr.CMT_PREFIX}{P.id}",
                     value={"status": "running", "requested_at": iso(minutes + 1), "started_at": iso(minutes)}))
    db.commit()
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    monkeypatch.chdir(ROOT)
    monkeypatch.syspath_prepend(str(ROOT / "dashboard"))

    def page():
        import streamlit_app
        from app.db import session as dbs_
        streamlit_app.viewer_verify_section(dbs_.SessionLocal(), ("posted",))
    at = AppTest.from_function(page, default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    b = next(x for x in at.button if x.key == "viewer_verify_btn")
    assert b.disabled is not stale and ("treo quá 30 phút" in hint(at)) is stale
