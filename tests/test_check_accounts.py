"""Plan R9: scripts/check_accounts.py + app/account_health.py — bảng PASS/WARN/FAIL từng acc.
Chỉ đọc (không ghi DB / đĩa), không vào Facebook, không ra mạng (ipinfo giả), không in cookie / mật khẩu proxy."""
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import app.account_health as ah
import app.browser.context as ctx
from app.browser.fingerprint import make_profile, real_os
from app.db.models import Account
from conftest import load_script

NOW = datetime(2026, 12, 24, 5, 0, tzinfo=timezone.utc)
UID = "100090000000901"
XS = "XS_BI_MAT_123"
PW = "MatKhauProxy9"
PROXY = f"http://user1:{PW}@1.2.3.4:8000"
VN = {"ok": True, "ip": "113.1.1.1", "country": "VN", "city": "Hanoi", "org": "Viettel", "timezone": "Asia/Bangkok",
      "ms": 120}


def ck(uid=UID, xs=XS, exp=None):
    out = [{"name": "c_user", "value": uid, "domain": ".facebook.com", "path": "/"},
           {"name": "xs", "value": xs, "domain": ".facebook.com", "path": "/"}]
    if exp is not None:
        out[1]["expires"] = exp
    return out


def acc(**kw):
    base = dict(id=1, fb_uid=UID, status="active", trial_ok_at=NOW, rate_limit_until=None, cookies_json=None,
                cookies_saved_at=None, proxy_url=PROXY, fingerprint_json=None)
    return SimpleNamespace(**{**base, **kw})


def fp(**kw):
    return {**make_profile(UID), "proxy_ip": "113.1.1.1", "country": "VN",
            "proxy_checked_at": NOW.isoformat(), **kw}


# ------------------------------------------------------------------ trạng thái
@pytest.mark.parametrize("kw, level", [
    ({}, "PASS"),
    ({"trial_ok_at": None}, "WARN"),
    ({"status": "paused"}, "WARN"),
    ({"status": "checkpoint"}, "FAIL"),
    ({"status": "banned"}, "FAIL"),
    ({"status": "rate_limited", "rate_limit_until": NOW + timedelta(hours=2)}, "WARN"),
])
def test_status(kw, level):
    assert ah.check_status(acc(**kw), NOW)[0] == level


# ------------------------------------------------------------------ cookie
def test_cookie_none(isolated_cookies):
    assert ah.check_cookies(acc(), NOW)[0] == "FAIL"


def test_cookie_db_logged_in(isolated_cookies):
    lv, msg = ah.check_cookies(acc(cookies_json=ck(), cookies_saved_at=NOW - timedelta(days=2)), NOW)
    assert lv == "PASS" and "DB" in msg and "2 ngày" in msg and XS not in msg


def test_cookie_newest_logged_out_but_older_ok(isolated_cookies):
    """File mới hơn nhưng đã bị đăng xuất, DB cũ hơn còn đăng nhập -> WARN (lần mở sau dùng bản DB)."""
    ctx.cookie_path(UID).write_text(json.dumps([{"name": "datr", "value": "x"}]), encoding="utf-8")
    lv, msg = ah.check_cookies(acc(cookies_json=ck(), cookies_saved_at=NOW - timedelta(days=3)), NOW)
    assert lv == "WARN" and "file" in msg and "c_user" in msg and "DB" in msg


def test_cookie_wrong_user_expired_and_broken(isolated_cookies):
    assert ah.check_cookies(acc(cookies_json=ck(uid="999")), NOW)[0] == "FAIL"
    lv, msg = ah.check_cookies(acc(cookies_json=ck(exp=NOW.timestamp() - 60)), NOW)
    assert lv == "FAIL" and "hết hạn" in msg
    assert ah.check_cookies(acc(cookies_json=ck(exp=-1)), NOW)[0] == "PASS"          # cookie phiên: không hạn
    assert ah.check_cookies(acc(cookies_json=ck(exp=NOW.timestamp() + 86400)), NOW)[0] == "PASS"   # còn hạn
    ctx.cookie_path(UID).write_text("{hỏng", encoding="utf-8")
    lv, msg = ah.check_cookies(acc(), NOW)
    assert lv == "FAIL" and "hỏng" in msg


# ------------------------------------------------------------------ hồ sơ trên đĩa
def test_profile_dir(isolated_cookies, monkeypatch):
    assert ah.check_profile_dir(acc())[0] == "WARN"                                  # chưa có hồ sơ
    d = ctx.profile_dir(UID)
    d.mkdir(parents=True)
    (d / "Last Version").write_text("160.0.1.2")
    (d / ctx.STAMP_NAME).write_text(NOW.isoformat())
    lv, msg = ah.check_profile_dir(acc())
    assert lv == "PASS" and "160.0.1.2" in msg and "12:00 24/12" in msg               # giờ Việt Nam
    monkeypatch.setattr(ctx, "profile_lock_holder", lambda d: "tiến trình 42 đang mở")
    assert ah.check_profile_dir(acc()) == ("WARN", "hồ sơ đang bận: tiến trình 42 đang mở")


# ------------------------------------------------------------------ cấu hình thiết bị
def test_device():
    assert ah.check_device(acc())[0] == "WARN"                                       # chưa có cấu hình
    lv, msg = ah.check_device(acc(fingerprint_json=fp()))
    assert lv == "PASS" and "chưa gắn kênh" in msg
    assert ah.check_device(acc(fingerprint_json=fp(channel="chrome")), "auto")[0] == "PASS"
    assert ah.check_device(acc(fingerprint_json=fp(channel="chrome")), "chromium")[0] == "WARN"
    other = "Linux" if real_os() != "Linux" else "Windows"
    lv, msg = ah.check_device(acc(fingerprint_json=fp(os=other)))
    assert lv == "WARN" and "máy mới" in msg


# ------------------------------------------------------------------ proxy + múi giờ
def test_proxy_online():
    assert ah.check_proxy(acc(proxy_url=None), VN)[0] == "FAIL"
    lv, msg = ah.check_proxy(acc(), {"ok": False, "error": "ProxyError: *** chết"})
    assert lv == "FAIL" and "chết" in msg
    lv, msg = ah.check_proxy(acc(), VN)
    assert lv == "PASS" and "113.1.1.1" in msg and "1.2.3.4:8000" in msg and PW not in msg and "user1" not in msg
    assert ah.check_proxy(acc(), {**VN, "country": "SG"})[0] == "WARN"


def test_proxy_offline_uses_last_check():
    assert ah.check_proxy(acc(fingerprint_json=make_profile(UID)), None)[0] == "WARN"   # chưa kiểm lần nào
    lv, msg = ah.check_proxy(acc(fingerprint_json=fp()), None)
    assert lv == "PASS" and "12:00 24/12" in msg                                       # giờ Việt Nam
    assert ah.check_proxy(acc(fingerprint_json=fp(country="US")), None)[0] == "WARN"


def test_timezone():
    good = fp(timezone="Asia/Ho_Chi_Minh", languages=["vi-VN", "vi"], locale="vi-VN")
    assert ah.check_timezone(acc(fingerprint_json=good), VN, NOW)[0] == "PASS"
    lv, msg = ah.check_timezone(acc(fingerprint_json={**good, "timezone": "Asia/Tokyo"}), VN, NOW)
    assert lv == "WARN" and "Asia/Tokyo" in msg and "--apply" in msg
    lv, msg = ah.check_timezone(acc(fingerprint_json=good), {**VN, "ip": "113.9.9.9"}, NOW)
    assert lv == "WARN" and "đã đổi" in msg
    assert ah.check_timezone(acc(fingerprint_json=good), None, NOW)[0] == "PASS"          # offline, đã kiểm trước
    assert ah.check_timezone(acc(fingerprint_json=make_profile(UID)), None, NOW)[0] == "WARN"


def test_ip_change():
    """Plan 2.3: cùng proxy mà IP ra ngoài đổi (ghi từ check_proxies.py --apply) -> WARN trong 7 ngày."""
    assert ah.check_ip_change(acc(fingerprint_json=fp()), NOW) == ("PASS", "IP ra ngoài không đổi")
    changed = fp(proxy_ip="113.9.9.9", proxy_ip_prev="113.1.1.1",
                 proxy_ip_changed_at=(NOW - timedelta(hours=2)).isoformat(timespec="seconds"))
    lv, msg = ah.check_ip_change(acc(fingerprint_json=changed), NOW)
    assert lv == "WARN" and "113.1.1.1 → 113.9.9.9" in msg
    long_ago = fp(proxy_ip_prev="113.1.1.1",
                  proxy_ip_changed_at=(NOW - timedelta(days=9)).isoformat(timespec="seconds"))
    assert ah.check_ip_change(acc(fingerprint_json=long_ago), NOW)[0] == "PASS"


def test_shared_ip():
    a1 = acc(id=1, proxy_url="http://u:p@1.1.1.1:1", fingerprint_json=fp())
    a2 = acc(id=2, proxy_url="http://u:p@2.2.2.2:2", fingerprint_json=fp())
    a3 = acc(id=3, proxy_url="http://u:p@3.3.3.3:3", fingerprint_json=fp())
    a4 = acc(id=4, proxy_url=None, fingerprint_json=fp(proxy_ip=None))           # cảnh báo riêng 1 acc
    infos = {1: VN, 2: VN, 3: {**VN, "ip": "113.3.3.3"}}
    out = ah.shared_ip_checks([a1, a2, a3, a4], infos, NOW)
    assert out[1][0] == out[2][0] == "FAIL" and "113.1.1.1" in out[1][1] and 3 not in out
    assert 4 not in out                                       # "chưa có proxy" nằm ở cột Proxy, không ở Trùng IP


# ------------------------------------------------------------------ gom lại
def test_report_dedupes_proxy_and_offline_never_calls(isolated_cookies):
    calls = []

    def fetch(p):
        calls.append(p["server"])
        return VN
    accs = [acc(id=1, fb_uid="a1"), acc(id=2, fb_uid="a2")]                       # chung 1 proxy
    rows = ah.account_report(accs, fetch=fetch, now=NOW)
    assert len(calls) == 1 and [r["account"].id for r in rows] == [1, 2]
    assert rows[0]["checks"]["Trùng IP"][0] == "FAIL" and rows[0]["level"] == "FAIL"
    assert set(rows[0]["checks"]) == set(ah.CHECKS)
    ah.account_report(accs, online=False, fetch=lambda p: pytest.fail("offline không được gọi mạng"), now=NOW)


def test_report_is_read_only(isolated_cookies):
    a = acc(cookies_json=ck(), cookies_saved_at=NOW, fingerprint_json=fp())
    f = ctx.cookie_path(UID)
    f.write_text(json.dumps(ck()), encoding="utf-8")
    old = os.stat(f).st_mtime_ns
    before = json.dumps(vars(a), default=str, sort_keys=True)
    ah.account_report([a], fetch=lambda p: VN, now=NOW)
    assert json.dumps(vars(a), default=str, sort_keys=True) == before
    assert os.stat(f).st_mtime_ns == old and not ctx.profile_dir(UID).exists()      # không tạo hồ sơ


# ------------------------------------------------------------------ script
@pytest.fixture
def ca():
    return load_script("check_accounts")


@pytest.fixture
def db_accs(db, isolated_cookies):
    a = Account(fb_uid="t_ca_1", status="active", trial_ok_at=NOW, proxy_url=PROXY, cookies_json=ck("t_ca_1"),
                cookies_saved_at=NOW, fingerprint_json=fp())
    b = Account(fb_uid="t_ca_2", status="checkpoint", proxy_url=None)
    db.add_all([a, b]); db.commit()
    return a, b


def _snapshot(db, ids):
    from sqlalchemy import text
    return db.execute(text("SELECT id, status, fingerprint_json::text, cookies_json::text, cookies_saved_at "
                           "FROM accounts WHERE id = ANY(:i) ORDER BY id"), {"i": list(ids)}).all()


def test_main_prints_table_without_secrets(ca, db, db_accs, capsys):
    a, b = db_accs
    before = _snapshot(db, [a.id, b.id])
    code = ca.main(["--account-id", str(a.id)], fetch=lambda p: VN)
    out = capsys.readouterr().out
    assert f"#{a.id}" in out and "ipinfo" in out and "Không vào Facebook" in out
    assert PW not in out and "user1" not in out and XS not in out                     # không lộ bí mật
    assert code in (0, 1) and _snapshot(db, [a.id, b.id]) == before                   # không ghi gì


def test_main_shared_ip_with_account_outside_filter(ca, db, db_accs, capsys):
    """Kiểm 1 acc vẫn phải thấy trùng IP với acc khác ngoài danh sách đang kiểm."""
    a, _ = db_accs
    c = Account(fb_uid="t_ca_3", status="active", proxy_url="http://u:p@9.9.9.9:9", fingerprint_json=fp())
    db.add(c); db.commit()
    ca.main(["--account-id", str(a.id)], fetch=lambda p: VN)
    out = capsys.readouterr().out
    assert f"FAIL Trùng IP: Acc #{a.id}, #{c.id} cùng IP ra ngoài 113.1.1.1" in out


def test_main_fail_exit_code_and_filters(ca, db, db_accs, capsys):
    a, b = db_accs
    assert ca.main(["--account-id", str(b.id), "--offline"]) == 1                     # checkpoint + không proxy
    out = capsys.readouterr().out
    assert "FAIL" in out and "--offline" in out
    assert ca.main(["--account-id", "999999999", "--offline"]) == 2


def test_main_browser_column_uses_check(ca, db, db_accs, capsys, monkeypatch):
    a, _ = db_accs
    seen = []
    monkeypatch.setattr(ca, "browser_check", lambda acc_: seen.append(acc_.id) or ("WARN", "giả"))
    ca.main(["--account-id", str(a.id), "--offline", "--browser"])
    out = capsys.readouterr().out
    assert seen == [a.id] and "Trình duyệ" in out and "WARN Trình duyệt: giả" in out


@pytest.mark.browser
def test_browser_check_real(ca, db_accs):
    """Chrome thật, trang giả, acc giả mang cấu hình của acc (không cookie, không proxy)."""
    lv, msg = ca.browser_check(db_accs[0])
    assert lv in ("PASS", "WARN") and "kênh" in msg
