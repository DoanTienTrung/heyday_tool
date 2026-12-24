"""Plan 4.3: đổi proxy cho acc (kiểm tra → lưu, giữ proxy cũ, mở thử lại). Dữ liệu GIẢ, ipinfo giả,
DB trong giao dịch huỷ cuối test. Không mở trình duyệt, không ra mạng, không vào Facebook."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

import app.browser.proxy_check as pck
import app.proxy_change as pc
from app.browser.fingerprint import make_profile
from app.db.models import Account
from conftest import load_script

PW_OLD, PW_NEW = "FakeOldPw_7731", "FakeNewPw_9902"
SECRETS = (PW_OLD, PW_NEW)
NOW = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)


def old_proxy(port=8201):
    return {"server": f"http://203.0.113.21:{port}", "username": "uold", "password": PW_OLD}


def new_text(port=8301, pw=PW_NEW):
    return f"203.0.113.31:{port}:unew:{pw}"


class Net:
    """ipinfo giả: ghi lại proxy đã gọi; down=True -> lỗi; ip/country đặt được."""
    def __init__(self, ip="198.51.100.31", country="VN"):
        self.calls, self.down, self.ip, self.country = [], False, ip, country

    def __call__(self, p, timeout=None):
        self.calls.append(p["server"])
        if self.down:
            return {"ok": False, "error": "timeout"}
        return {"ok": True, "ip": self.ip, "country": self.country,
                "timezone": "Asia/Bangkok" if self.country == "VN" else "Europe/Berlin"}


def make_acc(db, uid="t_px_1", status="active", proxy=None, ip="198.51.100.21"):
    fp = {**make_profile(uid), "proxy_ip": ip, "country": "VN"}
    a = Account(fb_uid=uid, display_name=uid, status=status, proxy_url=json.dumps(proxy or old_proxy()),
                fingerprint_json=fp, trial_ok_at=NOW)
    db.add(a); db.flush()
    return a


def no_secret(*texts):
    blob = "\n".join(str(t) for t in texts)
    return not [s for s in SECRETS if s in blob]


# ------------------------------------------------------------------ kiểm tra
@pytest.mark.parametrize("raw, msg", [
    ("", "thiếu proxy"),
    ("203.0.113.31", "sai dạng"),
    ("203.0.113.31:abc", "không phải số"),
    ("ftp://203.0.113.31:21", "không hỗ trợ"),
])
def test_bad_text_no_network(db, raw, msg):
    a, net = make_acc(db), Net()
    chk = pc.check_new_proxy(db, a, raw, fetch=net)
    assert not chk.ok and msg in chk.errors[0] and net.calls == []


def test_identical_to_current_refused(db):
    a, net = make_acc(db), Net()
    chk = pc.check_new_proxy(db, a, f"203.0.113.21:8201:uold:{PW_OLD}", fetch=net)
    assert not chk.ok and "giống hệt proxy đang dùng" in chk.errors[0] and net.calls == []


def test_same_host_port_new_password_allowed(db):
    """Nhà cung cấp đổi mật khẩu: cùng host:port, khác mật khẩu -> cho đổi."""
    a, net = make_acc(db), Net()
    chk = pc.check_new_proxy(db, a, "203.0.113.21:8201:uold:FakeRotated_1", fetch=net)
    assert chk.ok and net.calls == ["http://203.0.113.21:8201"]


def test_proxy_of_other_account_refused(db):
    a = make_acc(db)
    b = make_acc(db, uid="t_px_2", proxy={"server": "http://203.0.113.31:8301"}, ip="198.51.100.22")
    net = Net()
    chk = pc.check_new_proxy(db, a, new_text(), fetch=net)
    assert not chk.ok and f"acc #{b.id}" in chk.errors[0] and net.calls == []


def test_dead_proxy_retried_once(db):
    a, net = make_acc(db), Net()
    net.down = True
    chk = pc.check_new_proxy(db, a, new_text(), fetch=net)
    assert not chk.ok and len(net.calls) == 2 and "proxy không dùng được" in chk.errors[0]


def test_exit_ip_of_other_account_refused(db):
    a = make_acc(db)
    b = make_acc(db, uid="t_px_2", proxy=old_proxy(8202), ip="198.51.100.77")
    chk = pc.check_new_proxy(db, a, new_text(), fetch=Net(ip="198.51.100.77"))
    assert not chk.ok and chk.errors == [f"IP thoát 198.51.100.77 trùng acc #{b.id}"]


def test_own_current_ip_is_fine(db):
    a = make_acc(db, ip="198.51.100.31")
    assert pc.check_new_proxy(db, a, new_text(), fetch=Net(ip="198.51.100.31")).ok


def test_foreign_ip_warns_but_ok(db):
    chk = pc.check_new_proxy(db, make_acc(db), new_text(), fetch=Net(country="DE"))
    assert chk.ok and "nước ngoài (DE)" in chk.warnings[0]


def test_check_result_has_no_secret(db):
    a, net = make_acc(db), Net()
    net.down = True
    chk = pc.check_new_proxy(db, a, new_text(), fetch=net)
    assert chk.label == "203.0.113.31:8301" and no_secret(chk.label, chk.errors, chk.warnings, chk.info)


# ------------------------------------------------------------------ lưu
def test_apply_keeps_old_and_needs_new_trial(db):
    a = make_acc(db)
    device = {k: a.fingerprint_json[k] for k in ("os", "screen", "width", "height", "device_scale_factor")}
    before = a.proxy_url
    chk = pc.check_new_proxy(db, a, new_text(), fetch=Net(country="DE"))
    assert pc.apply_proxy_change(db, a, chk, now=NOW) == {"paused": True}
    assert a.proxy_prev_url == before and json.loads(a.proxy_url) == {
        "server": "http://203.0.113.31:8301", "username": "unew", "password": PW_NEW}
    assert a.proxy_changed_at == NOW and a.trial_ok_at is None and a.status == "paused"
    fp = a.fingerprint_json
    assert fp["proxy_ip"] == "198.51.100.31" and fp["country"] == "DE" and fp["timezone"] == "Europe/Berlin"
    assert {k: fp[k] for k in device} == device                    # thiết bị giữ nguyên, chỉ đổi theo IP


@pytest.mark.parametrize("status", ["paused", "checkpoint"])
def test_apply_does_not_touch_other_status(db, status):
    a = make_acc(db, status=status)
    chk = pc.check_new_proxy(db, a, new_text(), fetch=Net())
    assert pc.apply_proxy_change(db, a, chk, now=NOW) == {"paused": False}
    assert a.status == status and a.trial_ok_at is None


def test_apply_rechecks_db(db):
    """Giữa lúc kiểm và lúc lưu, acc khác vừa nhận proxy này -> không lưu gì."""
    a = make_acc(db)
    chk = pc.check_new_proxy(db, a, new_text(), fetch=Net())
    make_acc(db, uid="t_px_2", proxy={"server": "http://203.0.113.31:8301"}, ip="198.51.100.22")
    before = (a.proxy_url, a.status, a.trial_ok_at, a.proxy_prev_url)
    with pytest.raises(ValueError, match="đang dùng cho acc"):
        pc.apply_proxy_change(db, a, chk, now=NOW)
    assert (a.proxy_url, a.status, a.trial_ok_at, a.proxy_prev_url) == before


def test_apply_refuses_unchecked(db):
    a = make_acc(db)
    net = Net(); net.down = True
    chk = pc.check_new_proxy(db, a, new_text(), fetch=net)
    with pytest.raises(ValueError, match="chưa kiểm tra đạt"):
        pc.apply_proxy_change(db, a, chk, now=NOW)
    assert a.status == "active" and a.proxy_prev_url is None


def test_revert_to_previous(db):
    a = make_acc(db)
    first = a.proxy_url
    pc.apply_proxy_change(db, a, pc.check_new_proxy(db, a, new_text(), fetch=Net()), now=NOW)
    second = a.proxy_url
    net = Net(ip="198.51.100.21")
    chk = pc.check_new_proxy(db, a, pc.prev_proxy(a), fetch=net)
    assert chk.ok and net.calls == ["http://203.0.113.21:8201"]
    pc.apply_proxy_change(db, a, chk, now=NOW)
    assert a.proxy_url == json.dumps(json.loads(first)) and a.proxy_prev_url == second
    assert a.fingerprint_json["proxy_ip"] == "198.51.100.21"


def test_apply_clears_ip_change_warning(db):
    """Plan 2.3: đổi proxy CÓ CHỦ ĐÍCH -> không tính là \"cùng proxy bị đổi IP ra ngoài\" (bỏ cảnh báo cũ)."""
    a = make_acc(db)
    a.fingerprint_json = {**a.fingerprint_json, "proxy_ip_prev": "198.51.100.20",
                          "proxy_ip_changed_at": NOW.isoformat(timespec="seconds")}
    chk = pc.check_new_proxy(db, a, new_text(), fetch=Net())
    pc.apply_proxy_change(db, a, chk, now=NOW)
    fp = a.fingerprint_json
    assert fp["proxy_ip"] == "198.51.100.31" and "proxy_ip_prev" not in fp and "proxy_ip_changed_at" not in fp


def test_migration_on_old_db(conn):
    mig = load_script("migrate_proxy_prev")
    conn.execute(text("ALTER TABLE accounts DROP COLUMN proxy_prev_url, DROP COLUMN proxy_changed_at"))  # huỷ cuối test
    assert mig.apply(conn) == ["proxy_prev_url", "proxy_changed_at"]
    assert mig.apply(conn) == []
    n = conn.execute(text("SELECT count(*) FROM accounts WHERE proxy_prev_url IS NOT NULL "
                          "OR proxy_changed_at IS NOT NULL")).scalar()
    assert n == 0                                                     # không điền gì cho acc đang có


# ------------------------------------------------------------------ giao diện (AppTest)
@pytest.fixture
def ui(conn, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from conftest import ROOT
    import app.db.session as dbs
    s = Session(bind=conn, join_transaction_mode="create_savepoint")
    acc = make_acc(s, uid="t_px_ui"); s.commit()
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    net = Net()
    monkeypatch.setattr(pck, "fetch_ipinfo", net)
    monkeypatch.chdir(ROOT)
    monkeypatch.syspath_prepend(str(ROOT / "dashboard"))

    # Thân page() phải là ASCII: AppTest ghi nó ra file tạm bằng mã hoá mặc định của Windows.
    def page():
        import change_proxy
        change_proxy.render()
    at = AppTest.from_function(page, default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    at.selectbox(key="px_acc").set_value(acc.id).run()
    return SimpleNamespace(at=at, net=net, acc_id=acc.id, db=s)


def _text(at):
    parts = []
    for kind in ("markdown", "caption", "code", "error", "warning", "info", "success"):
        parts += [str(el.value) for el in getattr(at, kind, [])]
    return "\n".join(parts)


@pytest.mark.slow
def test_ui_check_then_save(ui):
    at = ui.at
    assert at.button(key="px_check").disabled and at.button(key="px_save").disabled
    assert not at.radio                                              # chưa đổi lần nào -> không có "proxy cũ"
    at.text_input(key="px_new").input(new_text()).run()
    assert at.button(key="px_save").disabled and ui.net.calls == []  # chưa kiểm
    at.button(key="px_check").click().run()
    assert ui.net.calls == ["http://203.0.113.31:8301"] and not at.button(key="px_save").disabled
    assert "198.51.100.31" in _text(at)
    at.button(key="px_save").click().run()
    assert not at.exception, [e.value for e in at.exception]
    a = ui.db.get(Account, ui.acc_id); ui.db.refresh(a)
    assert a.status == "paused" and a.trial_ok_at is None and json.loads(a.proxy_url)["password"] == PW_NEW
    out = _text(at)
    assert f"open_acc_browser.py --account-id {ui.acc_id}" in out and "paused" in out and no_secret(out)
    assert at.radio(key="px_src").options == ["Proxy mới", "Quay lại proxy cũ"]      # giờ đã có proxy cũ


@pytest.mark.slow
def test_ui_editing_after_check_resets(ui):
    at = ui.at
    at.text_input(key="px_new").input(new_text()).run()
    at.button(key="px_check").click().run()
    assert not at.button(key="px_save").disabled
    at.text_input(key="px_new").input(new_text(8302)).run()
    assert at.button(key="px_save").disabled


@pytest.mark.slow
def test_ui_dead_proxy_cannot_save(ui):
    at = ui.at
    ui.net.down = True
    at.text_input(key="px_new").input(new_text()).run()
    at.button(key="px_check").click().run()
    assert at.button(key="px_save").disabled and any("proxy không dùng được" in e.value for e in at.error)
    a = ui.db.get(Account, ui.acc_id); ui.db.refresh(a)
    assert a.status == "active" and a.proxy_prev_url is None
