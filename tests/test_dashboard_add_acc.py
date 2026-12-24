"""Plan 4.2: dashboard "➕ Thêm acc" (Xem trước → Kiểm tra proxy → Nhập) + chỉ bật active khi đã mở thử đạt.
Dữ liệu GIẢ; ipinfo giả; DB trong giao dịch huỷ cuối test. Không mở trình duyệt, không ra mạng."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

import app.accounts_import as ai
import app.browser.proxy_check as pc
from app.db.models import Account
from conftest import load_script

U1, U2 = "100090000000011", "100090000000012"
XS = "FAKExs%3A11%3AzxcvbnZXCVBN"
PROXY_PW = "FakeProxyPw_42q"
SECRETS = (XS, PROXY_PW)


def line(uid, port, cuid=None):
    return f"{uid}|c_user={cuid or uid}; xs={XS}; datr=FAKEdatr999|203.0.113.{port % 250}:{port}:u{port}:{PROXY_PW}"


# ------------------------------------------------------------------ chỉ bật active khi đã mở thử đạt

def test_status_edit_refuses_active_without_trial(db):
    new = Account(fb_uid=U1, display_name="mới", status="paused")
    old = Account(fb_uid=U2, display_name="cũ", status="paused", trial_ok_at=datetime.now(timezone.utc))
    db.add_all([new, old]); db.flush()
    changed, refused = ai.apply_status_edits(db, [
        {"id": new.id, "Tên": "mới đổi tên", "Trạng thái": "active"},
        {"id": old.id, "Tên": "cũ", "Trạng thái": "active"},
    ])
    assert new.status == "paused" and new.display_name == "mới đổi tên"      # tên vẫn lưu, trạng thái giữ
    assert old.status == "active" and changed == 2
    assert len(refused) == 1 and f"--account-id {new.id}" in refused[0]


def test_status_edit_other_changes_still_allowed(db):
    a = Account(fb_uid=U1, display_name="x", status="active")               # đang active: tắt / bật lại không chặn
    db.add(a); db.flush()
    assert ai.apply_status_edits(db, [{"id": a.id, "Tên": "x", "Trạng thái": "paused"}]) == (1, [])
    assert a.status == "paused"


def test_open_acc_browser_marks_trial_only_when_ok():
    mod = load_script("open_acc_browser")
    acc = SimpleNamespace(trial_ok_at=None)
    for state in ("checkpoint", "logged_out", "closed"):
        assert not mod.mark_trial(acc, state) and acc.trial_ok_at is None
    assert mod.mark_trial(acc, "ok") and acc.trial_ok_at is not None


def test_migration_on_old_db(conn):
    mig = load_script("migrate_trial_ok")
    s = Session(bind=conn, join_transaction_mode="create_savepoint")
    a = Account(fb_uid="t_tr_old", status="active", last_used_at=datetime(2026, 12, 1, tzinfo=timezone.utc))
    s.add(a); s.flush()
    conn.execute(text("ALTER TABLE accounts DROP COLUMN trial_ok_at"))            # giả DB cũ (huỷ cuối test)
    res = mig.apply(conn)
    assert res["added"] and res["filled"] >= 1
    got = conn.execute(text("SELECT trial_ok_at FROM accounts WHERE id=:i"), {"i": a.id}).scalar()
    assert got == datetime(2026, 12, 1, tzinfo=timezone.utc)                     # acc cũ: giữ cách dùng như trước
    conn.execute(text("INSERT INTO accounts (fb_uid, status) VALUES ('t_tr_new', 'paused')"))
    assert mig.apply(conn) == {"added": False, "filled": 0}                       # chạy lại: acc mới KHÔNG được điền
    assert conn.execute(text("SELECT trial_ok_at FROM accounts WHERE fb_uid='t_tr_new'")).scalar() is None


# ------------------------------------------------------------------ giao diện (AppTest)

@pytest.fixture
def dash(conn, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from conftest import ROOT
    import app.db.session as dbs
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    calls, net = [], {"down": False}

    def fake_ipinfo(p, timeout=None):
        calls.append(p["server"])
        if net["down"]:
            return {"ok": False, "error": "timeout"}
        return {"ok": True, "ip": f"198.51.100.{len(calls)}", "country": "VN", "timezone": "Asia/Bangkok"}
    monkeypatch.setattr(pc, "fetch_ipinfo", fake_ipinfo)
    monkeypatch.chdir(ROOT)
    monkeypatch.syspath_prepend(str(ROOT / "dashboard"))

    # Chỉ chạy mục "Thêm acc" (trang đầy đủ có ở test_dashboard.py). Thân hàm page() phải là ASCII:
    # AppTest ghi nó ra file tạm bằng mã hoá mặc định của Windows (cp1252).
    def page():
        import add_accounts
        add_accounts.render()
    at = AppTest.from_function(page, default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    return SimpleNamespace(at=at, calls=calls, net=net, db=Session(bind=conn, join_transaction_mode="create_savepoint"))


def _all_text(at) -> str:
    parts = []
    for kind in ("markdown", "code", "error", "warning", "info", "success", "dataframe", "text_area", "text_input"):
        for el in getattr(at, kind, []):
            v = getattr(el, "value", None)
            if kind == "text_area":
                continue                                    # ô người dán vào (bí mật do chính họ gõ) — không tính
            parts.append(v.to_string() if hasattr(v, "to_string") else str(v))
    return "\n".join(parts)


def _btn(at, key):
    return at.button(key=key)


@pytest.mark.slow
def test_add_accounts_three_steps(dash):
    at = dash.at
    assert _btn(at, "imp_preview").disabled and _btn(at, "imp_check").disabled and _btn(at, "imp_apply").disabled
    at.text_area(key="imp_text").input("\n".join([line(U1, 8101), line(U2, 8102, cuid="100090000000999")])).run()
    _btn(at, "imp_preview").click().run()
    assert not at.exception
    df = at.dataframe[-1].value
    assert list(df["uid"]) == [U1, U2] and df["kết quả"].iloc[0] == "OK" and "không phải acc" in df["kết quả"].iloc[1]
    assert _btn(at, "imp_apply").disabled                                  # chưa kiểm proxy -> chưa cho nhập
    assert not [s for s in SECRETS if s in _all_text(at)]                  # xem trước không hiện bí mật
    assert dash.calls == []                                                # xem trước không ra mạng

    _btn(at, "imp_check").click().run()
    assert dash.calls == ["http://203.0.113.101:8101", "http://203.0.113.102:8102"]
    assert not _btn(at, "imp_apply").disabled and "Nhập 1 acc" in _btn(at, "imp_apply").label

    _btn(at, "imp_apply").click().run()
    assert not at.exception
    a = dash.db.query(Account).filter(Account.fb_uid == U1).one()
    assert a.status == "paused" and a.trial_ok_at is None and a.fingerprint_json["proxy_ip"] == "198.51.100.1"
    assert dash.db.query(Account).filter(Account.fb_uid == U2).first() is None          # dòng lỗi không nhập
    assert f"open_acc_browser.py --account-id {a.id}" in _all_text(at)
    assert not [s for s in SECRETS if s in _all_text(at)]


@pytest.mark.slow
def test_editing_text_after_preview_resets(dash):
    at = dash.at
    at.text_area(key="imp_text").input(line(U1, 8101)).run()
    _btn(at, "imp_preview").click().run()
    _btn(at, "imp_check").click().run()
    assert not _btn(at, "imp_apply").disabled
    at.text_area(key="imp_text").input(line(U1, 8101) + "\n" + line(U2, 8102)).run()     # sửa sau khi kiểm
    assert _btn(at, "imp_apply").disabled and _btn(at, "imp_check").disabled           # phải xem trước lại


@pytest.mark.slow
def test_bad_format_message(dash):
    at = dash.at
    at.text_input(key="imp_fmt").input("uid|sdt|proxy").run()
    at.text_area(key="imp_text").input(line(U1, 8101)).run()
    _btn(at, "imp_preview").click().run()
    assert any("Thứ tự cột sai" in e.value for e in at.error)


@pytest.mark.slow
def test_check_again_after_proxy_fixed(dash):
    """Proxy chết lúc kiểm -> sửa xong bấm Kiểm tra lại: lỗi cũ không còn dính (đọc lại dòng, không cộng dồn)."""
    at = dash.at
    at.text_area(key="imp_text").input(line(U1, 8101)).run()
    _btn(at, "imp_preview").click().run()
    dash.net["down"] = True
    _btn(at, "imp_check").click().run()
    assert len(dash.calls) == 2 and _btn(at, "imp_apply").disabled                 # thử lại 1 lần rồi báo lỗi
    assert "proxy không dùng được" in at.dataframe[-1].value["kết quả"].iloc[0]
    dash.net["down"] = False
    _btn(at, "imp_check").click().run()
    assert not _btn(at, "imp_apply").disabled and at.dataframe[-1].value["kết quả"].iloc[0] == "OK"
