"""Plan T5: báo cáo tuần (app/report.py weekly_rows) + mốc đổi trạng thái acc (accounts.status_changed_at, tự ghi trong
app/db/models.py) + scripts/migrate_status_changed.py. Dữ liệu giả năm 2030 (không trùng dữ liệu thật), DB trong
giao dịch huỷ cuối test, không mạng, không Facebook."""
import csv
import io
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import report
from app.db.models import Account, AccountGroup, Comment, Group, Post, Share
from conftest import load_script

VN = report.VN
TODAY = date(2030, 1, 16)                  # thứ Tư; tuần này = 14/01 – 20/01/2030
W0 = date(2030, 1, 14)                     # thứ Hai tuần này
W1 = W0 - timedelta(weeks=1)               # tuần trước: 07/01 – 13/01
W2 = W0 - timedelta(weeks=2)               # 2 tuần trước: 31/12/2029 – 06/01/2030


def at(d: date, h=12, m=0) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, tzinfo=VN)


# ------------------------------------------------------------------ tuần
def test_week_start_and_range():
    assert report.week_start(TODAY) == W0
    assert report.week_start(W0) == W0                                         # thứ Hai là chính nó
    assert report.week_start(W0 + timedelta(days=6)) == W0                     # Chủ nhật cùng tuần
    lo, hi = report.week_range(TODAY)
    assert lo == datetime(2030, 1, 13, 17, tzinfo=timezone.utc)                # 00:00 thứ Hai giờ VN
    assert hi - lo == timedelta(days=7)


# ------------------------------------------------------------------ mốc đổi trạng thái (models.py)
def test_status_change_is_stamped(db):
    a = Account(fb_uid="t_wk_stamp", status="active")
    db.add(a); db.commit()
    assert a.status_changed_at is None                                         # tạo mới không phải "đổi"
    before = datetime.now(timezone.utc)
    a.status = "checkpoint"                                                    # a đã hết hạn sau commit
    db.commit()
    assert before <= a.status_changed_at <= datetime.now(timezone.utc)


def test_same_status_is_not_stamped(db):
    a = Account(fb_uid="t_wk_same", status="active")
    db.add(a); db.commit()
    a.status = "active"                                                        # gán lại đúng giá trị cũ
    a.display_name = "x"
    db.commit()
    assert a.status_changed_at is None


def test_pending_account_is_not_stamped(db):
    a = Account(fb_uid="t_wk_pend", status="active")
    db.add(a)
    a.status = "paused"                                                        # chưa ghi DB lần nào
    db.flush()
    assert a.status_changed_at is None


def test_real_code_path_stamps(db):
    """Đường thật trong worker: share gặp checkpoint -> acc chuyển 'checkpoint' -> có mốc."""
    from app.workers import share_worker
    a = Account(fb_uid="t_wk_real", status="active")
    db.add(a); db.commit()
    share = Share(status="running")
    share_worker._mark_account_blocked(a, share, "test", "[t]")
    assert a.status == "checkpoint" and a.status_changed_at is not None


# ------------------------------------------------------------------ báo cáo tuần
@pytest.fixture
def data(db):
    A1 = Account(fb_uid="t_wk_1", status="active")
    A2 = Account(fb_uid="t_wk_2", status="active")
    A3 = Account(fb_uid="t_wk_3", status="active")
    A4 = Account(fb_uid="t_wk_4", status="active")
    G = Group(fb_group_id="t_wk_g", name="TEST wk", url="https://www.facebook.com/groups/t_wk_g")
    posts = [Post(source="heyday_page", fb_post_id=f"t_wk_p{i}", url=f"https://x/t_wk_{i}", status="done")
             for i in range(12)]
    db.add_all([A1, A2, A3, A4, G, *posts]); db.flush()
    # A2 bị checkpoint tuần này, A3 bị checkpoint 2 tuần trước, A4 bị checkpoint tuần trước nhưng đã được gỡ
    A2.status, A3.status, A4.status = "checkpoint", "banned", "active"
    db.flush()
    A2.status_changed_at, A3.status_changed_at, A4.status_changed_at = at(W0, 9), at(W2, 9), at(W1, 9)
    p = iter(posts)

    def S(acc, status, **kw):
        return Share(post_id=next(p).id, account_id=acc.id, group_id=G.id, status=status, **kw)
    db.add_all([
        # tuần này: 3 share đã chạy (2 đạt), 3 share không tính (chưa chạy / bỏ qua / hết suất)
        S(A1, "shared", shared_at=at(W0, 8), claimed_at=at(W0, 8)),
        S(A1, "pending_approval", shared_at=at(W0 + timedelta(days=6), 23, 59), claimed_at=at(W0, 23)),
        S(A2, "not_logged_in", claimed_at=at(W0, 9)),
        S(A1, "pending", scheduled_at=at(W0, 20)),
        S(A1, "skipped", claimed_at=at(W0, 10)),
        S(A1, "join_limit", claimed_at=at(W0, 11)),
        # tuần trước: 1 share lỗi, đúng ranh giới Chủ nhật 23:59
        S(A1, "join_failed", claimed_at=at(W1 + timedelta(days=6), 23, 59)),
        # 00:00 thứ Hai tuần sau -> ngoài khoảng báo cáo, không tính
        S(A1, "shared", shared_at=at(W0 + timedelta(weeks=1), 0, 0)),
    ])
    db.add_all([
        Comment(post_id=posts[0].id, account_id=A1.id, strategy="browser", content="c1", status="posted",
                posted_at=at(W0, 10), claimed_at=at(W0, 10)),
        Comment(post_id=posts[1].id, account_id=A1.id, strategy="browser", content="c2", status="hidden",
                posted_at=at(W0, 11), claimed_at=at(W0, 11)),
        Comment(post_id=posts[2].id, account_id=A2.id, strategy="browser", content="c3", status="not_logged_in",
                claimed_at=at(W0, 9)),
        Comment(post_id=posts[3].id, account_id=None, strategy="api", content="page", status="posted",
                posted_at=at(W0, 12)),                                         # comment của Page: không tính
    ])
    # tuần trước: A4 chỉ bấm tham gia group -> vẫn là acc hoạt động
    db.add(AccountGroup(account_id=A4.id, group_id=G.id, status="pending", requested_at=at(W1, 15)))
    db.commit()
    return {"A1": A1, "A2": A2, "A3": A3, "A4": A4}


def rows_by_week(db, weeks=3):
    return report.weekly_rows(db, weeks, TODAY)


def test_weekly_rows(db, data):
    rows = rows_by_week(db)
    assert [r["Tuần"] for r in rows] == ["14/01 – 20/01/2030 (tuần này)", "07/01 – 13/01/2030",
                                         "31/12 – 06/01/2030"]                 # mới nhất trước
    this, last, older = rows
    assert this["Acc hoạt động"] == 2                                          # A1, A2
    assert this["Acc bị checkpoint / khoá"] == 1 and this["Tỉ lệ checkpoint"] == "50%"
    assert this["Lỗi đăng xuất (not_logged_in)"] == 2                          # 1 share + 1 comment
    assert (this["Share đã chạy"], this["Share đạt"], this["Tỉ lệ share đạt"]) == (3, 2, "67%")
    assert (this["Comment acc đã chạy"], this["Comment acc đạt"], this["Tỉ lệ comment acc đạt"]) == (3, 1, "33%")

    assert last["Acc hoạt động"] == 2                                          # A1 (share Chủ nhật 23:59) + A4 (join)
    assert last["Acc bị checkpoint / khoá"] == 0                               # A4 đã được gỡ checkpoint
    assert (last["Share đã chạy"], last["Share đạt"], last["Tỉ lệ share đạt"]) == (1, 0, "0%")
    assert last["Comment acc đã chạy"] == 0 and last["Tỉ lệ comment acc đạt"] == "—"

    assert older["Acc bị checkpoint / khoá"] == 1                              # A3 banned 2 tuần trước
    assert older["Acc hoạt động"] == 1 and older["Tỉ lệ checkpoint"] == "100%"   # bị khoá trong tuần = có hoạt động


def test_week_boundary_uses_vn_time(db):
    """03:00 sáng thứ Hai giờ VN = 20:00 Chủ nhật giờ UTC: phải vào tuần MỚI (tính theo giờ VN)."""
    a = Account(fb_uid="t_wk_vn", status="active")
    g = Group(fb_group_id="t_wk_vn_g", url="https://www.facebook.com/groups/t_wk_vn_g")
    p = Post(source="heyday_page", fb_post_id="t_wk_vn_p", url="https://x/t_wk_vn", status="done")
    db.add_all([a, g, p]); db.flush()
    db.add(Share(post_id=p.id, account_id=a.id, group_id=g.id, status="shared",
                 shared_at=at(W0, 3), claimed_at=at(W0, 3))); db.commit()
    this, last = report.weekly_rows(db, 2, TODAY)
    assert (this["Share đã chạy"], this["Acc hoạt động"]) == (1, 1)
    assert (last["Share đã chạy"], last["Acc hoạt động"]) == (0, 0)


def test_weekly_rows_empty_weeks(db):
    rows = report.weekly_rows(db, 2, date(2031, 6, 4))
    assert len(rows) == 2
    for r in rows:
        assert r["Acc hoạt động"] == 0 and r["Tỉ lệ checkpoint"] == "—" and r["Tỉ lệ share đạt"] == "—"


def test_weekly_rows_only_reads(db, data):
    rows_by_week(db)
    assert not db.dirty and not db.new and not db.deleted


def test_weekly_csv(db, data):
    out = report.to_csv(rows_by_week(db), report.WEEK_COLUMNS).decode("utf-8-sig")
    table = list(csv.reader(io.StringIO(out)))
    assert table[0] == report.WEEK_COLUMNS
    assert len(table) == 4
    assert all(list(r) == report.WEEK_COLUMNS for r in rows_by_week(db))       # cột khớp đúng thứ tự
    assert not any("/" in c for r in table[1:] for c in r[1:])                 # không có ô dạng 3/4 (Excel đọc thành ngày)


# ------------------------------------------------------------------ migrate
def test_migrate_status_changed(conn):
    mig = load_script("migrate_status_changed")
    t_used, t_blocked = at(W0, 8), at(W0, 10)
    conn.execute(text("ALTER TABLE accounts DROP COLUMN status_changed_at"))   # DB cũ (huỷ cuối test)
    ids = {}
    for uid, st, used in (("t_wk_m1", "checkpoint", t_used), ("t_wk_m2", "active", t_used),
                          ("t_wk_m3", "banned", None), ("t_wk_m4", "checkpoint", t_used)):
        ids[uid] = conn.execute(text("INSERT INTO accounts (fb_uid, status, last_used_at) VALUES (:u, :s, :t) "
                                     "RETURNING id"), {"u": uid, "s": st, "t": used}).scalar()
    g = conn.execute(text("INSERT INTO groups (fb_group_id) VALUES ('t_wk_mg') RETURNING id")).scalar()
    p = conn.execute(text("INSERT INTO posts (source, fb_post_id, url) VALUES ('heyday_page', 't_wk_mp', 'x') "
                          "RETURNING id")).scalar()
    conn.execute(text("INSERT INTO shares (post_id, account_id, group_id, status, claimed_at) "
                      "VALUES (:p, :a, :g, 'account_checkpoint', :t)"), {"p": p, "a": ids["t_wk_m1"], "g": g, "t": t_blocked})

    res = mig.apply(conn)
    assert res["added"] is True and res["filled"] >= 1
    got = dict(conn.execute(text("SELECT fb_uid, status_changed_at FROM accounts WHERE fb_uid LIKE 't_wk_m%'")).all())
    assert got["t_wk_m1"] == t_blocked                                         # mốc muộn nhất: lần bị chặn
    assert got["t_wk_m2"] is None                                              # acc active: không điền
    assert got["t_wk_m3"] is None                                              # không có mốc nào: để trống
    assert got["t_wk_m4"] == t_used                                            # chỉ có lần dùng gần nhất
    assert mig.apply(conn) == {"added": False, "filled": 0}                    # chạy lại: không làm gì


# ------------------------------------------------------------------ dashboard
def test_dashboard_weekly_section(conn, data, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from conftest import ROOT
    import app.db.session as dbs
    factory = lambda: Session(bind=conn, join_transaction_mode="create_savepoint")   # noqa: E731
    monkeypatch.setattr(dbs, "SessionLocal", factory)
    monkeypatch.chdir(ROOT)
    monkeypatch.syspath_prepend(str(ROOT / "dashboard"))
    # streamlit_app có thể đã được nạp ở test trước (cùng tiến trình) và còn giữ SessionLocal cũ -> đặt lại trên module
    import streamlit_app
    monkeypatch.setattr(streamlit_app, "SessionLocal", factory)

    def page():
        # Than ham phai la ASCII (AppTest ghi ra file tam bang ma hoa mac dinh cua Windows).
        import datetime
        import streamlit_app
        streamlit_app.weekly_report_section(datetime.date(2030, 1, 16))
    at_ = AppTest.from_function(page, default_timeout=60).run()
    assert not at_.exception, [e.value for e in at_.exception]
    assert any("Báo cáo tuần" in m.value for m in at_.markdown)
    df = at_.dataframe[0].value
    assert list(df.columns) == report.WEEK_COLUMNS
    assert len(df) == 8 and df.iloc[0]["Tuần"].endswith("(tuần này)")
    assert df.iloc[0]["Share đạt"] == 2 and df.iloc[0]["Acc bị checkpoint / khoá"] == 1
