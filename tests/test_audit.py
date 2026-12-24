"""Plan R13: nhật ký thao tác quản trị (bảng admin_actions, app/audit.py, chỗ ghi trên dashboard + script).
Dữ liệu GIẢ, DB trong giao dịch huỷ cuối test. Không ra mạng, không mở trình duyệt, không vào Facebook."""
import csv
import io
import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

import app.accounts_import as ai
import app.proxy_change as pc
from app import audit, report
from app.db.models import Account, AdminAction
from conftest import ROOT, load_script

NOW = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
PW = "FakeProxyPw_R13x"


def actions(db, action=None, since_id=0):
    q = db.query(AdminAction).filter(AdminAction.id > since_id)
    if action:
        q = q.filter(AdminAction.action == action)
    return q.order_by(AdminAction.id).all()


def last_id(db) -> int:
    return db.query(AdminAction.id).order_by(AdminAction.id.desc()).limit(1).scalar() or 0


@pytest.fixture
def session_factory(conn, monkeypatch):
    import app.db.session as dbs
    factory = lambda: Session(bind=conn, join_transaction_mode="create_savepoint")   # noqa: E731
    monkeypatch.setattr(dbs, "SessionLocal", factory)
    return factory


# ------------------------------------------------------------------ app/audit.py
def test_record_fields_and_caller_commits(db):
    start = last_id(db)
    row = audit.record(db, "dashboard", "share_auto", "bài #7", "3 share", now=NOW)
    assert row in db.new                                     # chưa commit: người gọi commit cùng thay đổi chính
    db.flush()
    got = actions(db, since_id=start)
    assert len(got) == 1
    a = got[0]
    assert (a.at, a.source, a.action, a.target, a.detail) == (NOW, "dashboard", "share_auto", "bài #7", "3 share")
    assert a.host                                            # tên máy


def test_record_masks_secrets_and_cuts_long_text(db):
    from app.redact import register_secret
    register_secret("FakeSecret_R13_abc")
    row = audit.record(db, "x", "edit_account", "acc FakeSecret_R13_abc",
                       "proxy http://u:pw123@203.0.113.9:80 token=EAAB123 xs=abc; " + "y" * 5000)
    db.flush()
    assert "FakeSecret_R13_abc" not in row.target and "***" in row.target
    assert "pw123" not in row.detail and "EAAB123" not in row.detail and "xs=abc" not in row.detail
    assert len(row.detail) == audit.DETAIL_MAX and row.detail.endswith("…")


def test_record_writes_daily_log_line(db):
    from loguru import logger
    lines = []
    hid = logger.add(lambda m: lines.append(m.record["message"]), level="INFO")
    try:
        audit.record(db, "cleanup_state", "cleanup_state", None, "2 share → skipped")
    finally:
        logger.remove(hid)
    assert lines == ["[thao tác] cleanup_state · Dọn trạng thái cũ · 2 share → skipped"]


def test_query_range_order_and_rows_in_vn_time(db):
    start = last_id(db)
    t = lambda h, m=0: datetime(2031, 3, 4, h, m, tzinfo=timezone.utc)     # noqa: E731
    audit.record(db, "dashboard", "login", now=t(16, 59))       # 23:59 ngày 4/3 giờ VN
    audit.record(db, "dashboard", "add_post", "bài #1", now=t(17, 0))   # 00:00 ngày 5/3 giờ VN
    audit.record(db, "dashboard", "add_group", now=t(18, 0))
    audit.record(db, "dashboard", "mã_lạ", now=t(19, 0))
    db.flush()
    lo, hi = report.day_range(date(2031, 3, 5))
    got = audit.query(db, lo, hi)
    assert [a.action for a in got] == ["mã_lạ", "add_group", "add_post"]        # mới nhất lên đầu, bỏ 23:59 hôm trước
    rows = audit.rows(got)
    assert rows[-1] == {"Lúc": "05/03/2031 00:00:00", "Nguồn": "dashboard", "Thao tác": "Thêm bài bằng link",
                        "Đối tượng": "bài #1", "Chi tiết": "", "Máy": got[-1].host}
    assert rows[0]["Thao tác"] == "mã_lạ"                                       # mã chưa có tên: hiện nguyên mã
    assert list(rows[0]) == audit.COLUMNS
    assert actions(db, since_id=start)                                           # đã ghi thật


# ------------------------------------------------------------------ migrate
def test_migrate_admin_actions_on_old_db(conn):
    mod = load_script("migrate_admin_actions")
    conn.execute(text("DROP TABLE admin_actions"))               # giống DB cũ (giao dịch, cuối test huỷ)
    assert not inspect(conn).has_table("admin_actions")
    assert mod.apply(conn) is True
    assert inspect(conn).has_table("admin_actions")
    assert "idx_admin_action_at" in {i["name"] for i in inspect(conn).get_indexes("admin_actions")}
    assert mod.apply(conn) is False                              # chạy lại: không làm gì
    s = Session(bind=conn, join_transaction_mode="create_savepoint")
    audit.record(s, "t", "login")
    s.commit()                                                   # bảng mới dùng được


# ------------------------------------------------------------------ chỗ ghi dùng chung (dashboard + script)
def test_import_rows_logs_in_same_transaction(db):
    start = last_id(db)
    rows = ai.parse_text(f"100090000000301|c_user=100090000000301; xs=FAKExs|203.0.113.41:8001:u:{PW}")
    ai.validate(db, rows)
    created = ai.import_rows(db, rows, now=NOW, source="import_accounts")
    got = actions(db, "import_accounts", start)
    assert len(got) == 1
    assert got[0].source == "import_accounts" and got[0].target == "1 acc"
    assert got[0].detail == f"trạng thái paused: acc #{created[0].id} acc_000301"
    assert PW not in got[0].detail and "FAKExs" not in got[0].detail


def test_import_rows_failure_logs_nothing(db, monkeypatch):
    start = last_id(db)
    rows = ai.parse_text(f"100090000000302|c_user=100090000000302; xs=FAKExs|203.0.113.42:8001:u:{PW}")
    ai.validate(db, rows)
    monkeypatch.setattr(db, "commit", lambda: (_ for _ in ()).throw(RuntimeError("DB lỗi")))
    with pytest.raises(RuntimeError):
        ai.import_rows(db, rows)
    assert actions(db, since_id=start) == []                     # rollback cả acc lẫn nhật ký


def test_import_rows_nothing_valid_logs_nothing(db):
    start = last_id(db)
    rows = ai.parse_text("khong_phai_uid|x|y")
    assert ai.import_rows(db, rows) == []
    assert actions(db, since_id=start) == []


def test_status_edits_log_each_changed_acc(db):
    start = last_id(db)
    a = Account(fb_uid="t_au_1", display_name="Cũ", status="paused", trial_ok_at=NOW)
    b = Account(fb_uid="t_au_2", display_name="Giữ", status="paused")            # chưa mở thử: không bật active được
    c = Account(fb_uid="t_au_3", display_name="Không đổi", status="paused")
    db.add_all([a, b, c]); db.flush()
    changed, refused = ai.apply_status_edits(db, [
        {"id": a.id, "Tên": "Mới", "Trạng thái": "active"},
        {"id": b.id, "Tên": "Giữ", "Trạng thái": "active"},
        {"id": c.id, "Tên": "Không đổi", "Trạng thái": "paused"},
    ])
    assert changed == 1 and len(refused) == 1
    got = actions(db, "edit_account", start)
    assert [(x.source, x.target, x.detail) for x in got] == [
        ("dashboard", f"acc #{a.id}", "tên 'Cũ' → 'Mới'; trạng thái paused → active")]


def test_status_edit_only_name(db):
    start = last_id(db)
    a = Account(fb_uid="t_au_4", display_name="A", status="paused")
    db.add(a); db.flush()
    ai.apply_status_edits(db, [{"id": a.id, "Tên": "B", "Trạng thái": "paused"}])
    assert [x.detail for x in actions(db, "edit_account", start)] == ["tên 'A' → 'B'"]


class Net:
    def __call__(self, p, timeout=None):
        return {"ok": True, "ip": "198.51.100.77", "country": "VN", "timezone": "Asia/Bangkok"}


def test_proxy_change_logged_without_credentials(db):
    from app.browser.fingerprint import make_profile
    start = last_id(db)
    old = {"server": "http://203.0.113.51:8201", "username": "uold", "password": "FakeOldPw_R13"}
    a = Account(fb_uid="t_au_px", display_name="Px", status="active", proxy_url=json.dumps(old),
                fingerprint_json={**make_profile("t_au_px"), "proxy_ip": "198.51.100.51"}, trial_ok_at=NOW)
    db.add(a); db.flush()
    chk = pc.check_new_proxy(db, a, f"203.0.113.52:8301:unew:{PW}", fetch=Net())
    pc.apply_proxy_change(db, a, chk, now=NOW)
    got = actions(db, "change_proxy", start)
    assert len(got) == 1
    assert got[0].target == f"acc #{a.id} Px" and got[0].at == NOW
    assert got[0].detail == ("proxy 203.0.113.51:8201 → 203.0.113.52:8301 (IP 198.51.100.77, nước VN); "
                             "active → paused")
    blob = got[0].detail + got[0].target
    assert PW not in blob and "FakeOldPw_R13" not in blob and "unew" not in blob and "uold" not in blob


# ------------------------------------------------------------------ script
def test_cleanup_state_apply_logs(db, session_factory):
    mod = load_script("cleanup_state")
    start = last_id(db)
    a = Account(fb_uid="t_au_cp", status="checkpoint")
    db.add(a); db.commit()
    db.execute(text("UPDATE accounts SET status = 'test_hidden_' || status WHERE fb_uid <> 't_au_cp'"))
    db.execute(text("UPDATE shares SET status = 'test_hidden_' || status"))      # ẩn share thật (giao dịch tạm)
    db.commit()
    assert mod.main([]) == 0
    assert actions(db, since_id=start) == []                     # xem trước: không ghi
    assert mod.main(["--apply"]) == 0
    got = actions(db, "cleanup_state", start)
    assert len(got) == 1 and got[0].source == "cleanup_state"
    assert f"1 acc → paused (#{a.id})" in got[0].detail and got[0].detail.startswith("0 share → skipped (-)")


def test_check_proxies_apply_logs_dry_run_does_not(db, session_factory):
    cp = load_script("check_proxies")
    start = last_id(db)
    db.execute(text("UPDATE accounts SET status = 'test_hidden_' || status"))
    db.add(Account(fb_uid="t_au_cpx", status="active", fingerprint_json={},
                   proxy_url=json.dumps({"server": "http://203.0.113.61:80", "username": "u", "password": PW})))
    db.commit()
    fetch = lambda p, timeout=None: {"ok": True, "ip": "198.51.100.61", "country": "VN"}   # noqa: E731
    assert cp.main(["--status", "active"], fetch=fetch) == 0
    assert actions(db, since_id=start) == []
    assert cp.main(["--status", "active", "--apply"], fetch=fetch) == 0
    got = actions(db, "check_proxies", start)
    assert [(x.source, x.target, x.detail) for x in got] == [
        ("check_proxies", "1 acc", "ghi 1 acc (proxy sống), 0 chết / chưa có proxy")]


def test_scripts_that_touch_facebook_log_their_writes():
    """open_acc_browser / rename_accounts mở Facebook thật nên không chạy trong test: kiểm chỗ ghi nhật ký
    nằm ngay trước commit tương ứng."""
    src = (ROOT / "scripts" / "open_acc_browser.py").read_text(encoding="utf-8")
    assert 'audit.record(db, SOURCE, "trial_ok"' in src and 'audit.record(db, SOURCE, "activate_account"' in src
    assert src.index('"activate_account"') < src.index('acc.status = "active"')
    src = (ROOT / "scripts" / "rename_accounts.py").read_text(encoding="utf-8")
    assert '"rename_accounts", "rename_account"' in src
    assert src.index('"rename_account"') < src.index("acc.display_name = names[uid]")
    src = (ROOT / "scripts" / "import_accounts.py").read_text(encoding="utf-8")
    assert 'source="import_accounts"' in src


# ------------------------------------------------------------------ dashboard
@pytest.fixture
def dash(conn, session_factory, monkeypatch):
    monkeypatch.chdir(ROOT)
    monkeypatch.syspath_prepend(str(ROOT / "dashboard"))
    import streamlit_app
    monkeypatch.setattr(streamlit_app, "SessionLocal", session_factory)
    return streamlit_app


def test_dashboard_login_logged_without_password(db, dash, monkeypatch):
    from streamlit.testing.v1 import AppTest
    monkeypatch.setattr(dash.settings, "DASHBOARD_PASSWORD", "FakeDashPw_R13")
    start = last_id(db)

    def page():
        import streamlit_app
        streamlit_app.check_password()
    at_ = AppTest.from_function(page, default_timeout=60).run()
    at_.text_input[0].input("sai_mat_khau_R13").run()
    assert not at_.exception, [e.value for e in at_.exception]
    at_.text_input[0].input("FakeDashPw_R13").run()
    assert not at_.exception, [e.value for e in at_.exception]
    got = actions(db, since_id=start)
    assert [(x.source, x.action) for x in got] == [("dashboard", "login_failed"), ("dashboard", "login")]
    blob = " ".join(f"{x.target} {x.detail}" for x in got)
    assert "sai_mat_khau_R13" not in blob and "FakeDashPw_R13" not in blob


def test_dashboard_log_action_survives_missing_table(conn, dash, monkeypatch):
    conn.execute(text("DROP TABLE admin_actions"))               # quên chạy migrate
    warned = []
    monkeypatch.setattr(dash.st, "warning", lambda m: warned.append(m))
    dash.log_action("pull_posts", None, "1 bài mới")              # không văng lỗi
    assert warned and "migrate_admin_actions" in warned[0]


def test_dashboard_share_detail(db, dash):
    from app.db.models import Group, Post, Share
    a = Account(fb_uid="t_au_sd", display_name="Acc SD", status="active")
    g = Group(fb_group_id="t_au_g", name="Nhóm SD", status="active")
    p = Post(source="manual", fb_post_id="t_au_p", url="https://fb.com/t_au_p", status="new")
    db.add_all([a, g, p]); db.flush()
    sh = Share(post_id=p.id, account_id=a.id, group_id=g.id, status="pending")
    db.add(sh); db.flush()
    assert dash.share_detail(db, [sh], "chủ đề: du học") == f"1 share · chủ đề: du học: #{a.id} Acc SD → Nhóm SD"
    assert dash.share_detail(db, []) == "0 share"


def test_dashboard_audit_section(db, dash):
    from streamlit.testing.v1 import AppTest
    audit.record(db, "dashboard", "edit_group", "group #5 Nhóm A", "trạng thái active → disabled",
                 now=datetime(2031, 5, 6, 3, 0, tzinfo=timezone.utc))
    audit.record(db, "cleanup_state", "cleanup_state", None, "0 share",
                 now=datetime(2031, 5, 6, 4, 0, tzinfo=timezone.utc))
    db.commit()

    def page():
        import datetime
        import streamlit_app
        streamlit_app.audit_section(datetime.date(2031, 5, 6))
    at_ = AppTest.from_function(page, default_timeout=60).run()
    assert not at_.exception, [e.value for e in at_.exception]
    df = at_.dataframe[0].value
    assert list(df.columns) == audit.COLUMNS and len(df) == 2
    assert list(df["Thao tác"]) == ["Dọn trạng thái cũ", "Sửa group"]
    assert df.iloc[1]["Lúc"] == "06/05/2031 10:00:00"
    btn = at_.get("download_button")[0]
    assert "2 dòng" in btn.proto.label


def test_dashboard_audit_section_empty_day(dash):
    from streamlit.testing.v1 import AppTest

    def page():
        import datetime
        import streamlit_app
        streamlit_app.audit_section(datetime.date(2031, 5, 7))
    at_ = AppTest.from_function(page, default_timeout=60).run()
    assert not at_.exception, [e.value for e in at_.exception]
    assert any("Không có thao tác" in m.value for m in at_.markdown)


def test_audit_csv():
    rows = [{"Lúc": "06/05/2031 10:00:00", "Nguồn": "dashboard", "Thao tác": "Sửa group",
             "Đối tượng": "=cmd", "Chi tiết": "x", "Máy": "m"}]
    data = report.to_csv(rows, audit.COLUMNS).decode("utf-8-sig")
    got = list(csv.reader(io.StringIO(data)))
    assert got[0] == audit.COLUMNS and got[1][3] != "=cmd"           # chống công thức Excel


def test_every_dashboard_write_is_logged():
    """Mỗi chỗ ghi DB do người bấm trên dashboard đều có dòng nhật ký (plan R13)."""
    src = (ROOT / "dashboard" / "streamlit_app.py").read_text(encoding="utf-8")
    for code in ("login", "login_failed", "pull_posts", "add_post", "share_auto", "share_manual", "add_group",
                 "verify_shares", "verify_comments_api", "verify_comments_viewer", "edit_group"):
        assert f'"{code}"' in src, code
        assert code in audit.ACTIONS
    for code in ("edit_account", "import_accounts", "change_proxy", "cleanup_state", "trial_ok",
                 "activate_account", "rename_account", "check_proxies"):
        assert code in audit.ACTIONS
