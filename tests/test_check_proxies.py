"""Plan 2.1: scripts/check_proxies.py — kiểm tra proxy qua ipinfo (giả lập, không ra mạng), chỉnh múi giờ/ngôn ngữ."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from conftest import load_script

cp = load_script("check_proxies")

SECRET_USER, SECRET_PW = "khach@vn", "Mk#9/xx:"
P1 = {"server": "http://10.1.1.1:6000", "username": SECRET_USER, "password": SECRET_PW}
P2 = {"server": "http://10.2.2.2:7000", "username": "u2", "password": "pw2"}
P_DEAD = {"server": "http://10.9.9.9:9000", "username": "u9", "password": "pw9"}

INFO = {
    "10.1.1.1:6000": {"ok": True, "ip": "203.0.113.50", "country": "VN", "city": "Hanoi", "region": "Hanoi",
                      "org": "AS7552 Viettel", "timezone": "Asia/Saigon", "ms": 300},
    "10.2.2.2:7000": {"ok": True, "ip": "198.51.100.50", "country": "US", "city": "Dallas", "region": "Texas",
                      "org": "AS1 Webshare", "timezone": "America/Chicago", "ms": 500},
}


def fake_fetch(calls):
    def f(p):
        calls.append(cp.proxy_label(p))
        return INFO.get(cp.proxy_label(p), {"ok": False, "error": cp.mask(f"ProxyError: {p['password']} chết", p)})
    return f


# ------------------------------------------------------------------ proxy: che thông tin đăng nhập

def test_proxy_url_and_label_and_mask():
    url = cp.proxy_url_for_httpx(P1)
    assert url == "http://khach%40vn:Mk%239%2Fxx%3A@10.1.1.1:6000"       # ký tự đặc biệt được mã hoá
    assert cp.proxy_label(P1) == "10.1.1.1:6000"
    assert cp.proxy_label({"server": "10.1.1.1:6000"}) == "10.1.1.1:6000"
    masked = cp.mask(f"lỗi {url} / {SECRET_PW} / {SECRET_USER}", P1)
    assert SECRET_PW not in masked and SECRET_USER not in masked and "Mk%23" not in masked


@pytest.mark.parametrize("raw,ok", [(None, False), ("", False), (json.dumps(P1), True),
                                    ("http://1.2.3.4:80", True), (json.dumps({"x": 1}), False)])
def test_parse_proxy(raw, ok):
    assert (cp.parse_proxy(raw) is not None) is ok


class FakeClient:
    def __init__(self, behaviour, seen, **kw):
        self.behaviour, self.seen = behaviour, seen
        seen.update(kw)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url):
        self.seen["url"] = url
        if isinstance(self.behaviour, Exception):
            raise self.behaviour
        return SimpleNamespace(status_code=self.behaviour[0], json=lambda: self.behaviour[1])


def _patch_httpx(monkeypatch, behaviour):
    import httpx
    seen = {}
    monkeypatch.setattr(httpx, "Client", lambda **kw: FakeClient(behaviour, seen, **kw))
    return seen


def test_fetch_ok_goes_through_proxy(monkeypatch):
    seen = _patch_httpx(monkeypatch, (200, {"ip": "1.2.3.4", "country": "VN", "timezone": "Asia/Saigon", "x": 1}))
    r = cp.fetch_ipinfo(P1)
    assert r["ok"] and r["ip"] == "1.2.3.4" and "x" not in r
    assert seen["proxy"] == cp.proxy_url_for_httpx(P1) and seen["url"] == "https://ipinfo.io/json"


def test_fetch_error_hides_credentials(monkeypatch):
    _patch_httpx(monkeypatch, RuntimeError(f"407 at {cp.proxy_url_for_httpx(P1)} user={SECRET_USER} pw={SECRET_PW}"))
    r = cp.fetch_ipinfo(P1)
    assert not r["ok"] and SECRET_PW not in r["error"] and SECRET_USER not in r["error"]
    assert "Mk%23" not in r["error"] and "khach%40vn" not in r["error"]


def test_fetch_http_error(monkeypatch):
    _patch_httpx(monkeypatch, (429, {}))
    assert cp.fetch_ipinfo(P1) == {"ok": False, "error": "ipinfo trả HTTP 429", "ms": pytest.approx(0, abs=1000)}


# ------------------------------------------------------------------ cấu hình theo IP

@pytest.mark.parametrize("country,expect", [
    ("VN", ["vi-VN", "vi"]),
    ("US", ["vi-VN", "vi", "en-US", "en"]),
    ("DE", ["vi-VN", "vi", "de"]),
    ("ZZ", ["vi-VN", "vi", "en-US", "en"]),
    (None, ["vi-VN", "vi"]),
])
def test_languages_for(country, expect):
    assert cp.languages_for(["vi-VN", "vi"], country) == expect
    assert cp.languages_for(["vi-VN", "vi", "en-US", "en"], "US") == ["vi-VN", "vi", "en-US", "en"]   # không trùng


def test_planned_profile():
    now = datetime(2026, 12, 23, tzinfo=timezone.utc)
    acc = SimpleNamespace(fb_uid="t_cpx_x", fingerprint_json={})
    vn = cp.planned_profile(acc, INFO["10.1.1.1:6000"], now)
    assert vn["timezone"] == "Asia/Ho_Chi_Minh" and vn["country"] == "VN" and vn["proxy_ip"] == "203.0.113.50"
    assert vn["version"] and vn["screen"]                                  # chưa có cấu hình -> sinh luôn
    vn = {**vn, "languages": ["vi-VN", "vi"], "locale": "vi-VN"}       # cố định (ngôn ngữ sinh ra tuỳ hệ điều hành máy chạy)
    us = cp.planned_profile(SimpleNamespace(fb_uid="t_cpx_x", fingerprint_json=vn), INFO["10.2.2.2:7000"], now)
    assert us["timezone"] == "America/Chicago" and us["languages"][0] == us["locale"] == "vi-VN"
    assert {k: us[k] for k in ("screen", "width", "height")} == {k: vn[k] for k in ("screen", "width", "height")}
    assert cp.describe_change(vn, us) == ("múi giờ Asia/Ho_Chi_Minh → America/Chicago; thêm ngôn ngữ en-US,en; "
                                         "⚠️ IP ra ngoài đã đổi 203.0.113.50 → 198.51.100.50 (2.3: profile bị đổi IP)")
    assert cp.describe_change(vn, vn, generated=True) == "sinh cấu hình thiết bị"        # IP VN: chỉ sinh, không thêm gì
    assert cp.describe_change(vn, vn) == "không đổi cấu hình"


def test_planned_profile_records_ip_change():
    """Plan 2.3: cùng proxy mà IP ra ngoài đổi -> ghi IP cũ + giờ đổi + lịch sử (tối đa IP_HISTORY_MAX)."""
    t0 = datetime(2026, 12, 23, tzinfo=timezone.utc)
    acc = SimpleNamespace(fb_uid="t_cpx_x", fingerprint_json={})
    fp = cp.planned_profile(acc, {**INFO["10.1.1.1:6000"], "ip": "203.0.113.50"}, t0)
    assert "proxy_ip_prev" not in fp and "proxy_ip_changed_at" not in fp        # lần đầu: chưa gọi là đổi
    same = cp.planned_profile(SimpleNamespace(fb_uid="t_cpx_x", fingerprint_json=fp),
                              {**INFO["10.1.1.1:6000"], "ip": "203.0.113.50"}, t0)
    assert "proxy_ip_prev" not in same                                          # IP không đổi
    moved = cp.planned_profile(SimpleNamespace(fb_uid="t_cpx_x", fingerprint_json=fp),
                               {**INFO["10.1.1.1:6000"], "ip": "203.0.113.77"}, t0)
    assert moved["proxy_ip"] == "203.0.113.77" and moved["proxy_ip_prev"] == "203.0.113.50"
    assert moved["proxy_ip_changed_at"] == t0.isoformat(timespec="seconds")
    assert moved["proxy_ip_history"] == [{"from": "203.0.113.50", "to": "203.0.113.77",
                                          "at": t0.isoformat(timespec="seconds")}]
    many = {**fp, "proxy_ip_history": [{"from": f"1.1.1.{i}", "to": f"1.1.1.{i + 1}", "at": t0.isoformat()}
                                       for i in range(cp.IP_HISTORY_MAX + 3)]}
    capped = cp.planned_profile(SimpleNamespace(fb_uid="t_cpx_x", fingerprint_json=many),
                                {**INFO["10.1.1.1:6000"], "ip": "203.0.113.88"}, t0)
    assert len(capped["proxy_ip_history"]) == cp.IP_HISTORY_MAX and capped["proxy_ip_history"][-1]["to"] == "203.0.113.88"
    # đổi proxy có chủ đích (4.3): không tính là bị đổi IP, bỏ cảnh báo cũ
    clean = cp.planned_profile(SimpleNamespace(fb_uid="t_cpx_x", fingerprint_json=moved),
                               INFO["10.2.2.2:7000"], t0, track_change=False)
    assert "proxy_ip_prev" not in clean and "proxy_ip_changed_at" not in clean
    assert clean["proxy_ip_history"] == moved["proxy_ip_history"]


def test_check_accounts_retries_network_error_once():
    acc = [SimpleNamespace(id=1, status="active", proxy_url=json.dumps(P1))]
    answers = [{"ok": False, "error": "ReadTimeout: timed out"}, {"ok": True, "ip": "1.1.1.1", "country": "VN"}]
    assert cp.check_accounts(acc, lambda p: answers.pop(0))[0]["info"]["ok"]
    n = []
    res = cp.check_accounts(acc, lambda p: n.append(1) or {"ok": False, "error": "ipinfo trả HTTP 429"})
    assert not res[0]["info"]["ok"] and len(n) == 1                                 # lỗi HTTP: không thử lại


def test_check_accounts_dedupes_shared_proxy():
    accs = [SimpleNamespace(id=i, status="active", proxy_url=json.dumps(P1)) for i in (1, 2)]
    accs.append(SimpleNamespace(id=3, status="active", proxy_url=None))
    calls = []
    rows = cp.check_accounts(accs, fake_fetch(calls))
    assert calls == ["10.1.1.1:6000"]                                       # 2 acc chung proxy: gọi 1 lần
    assert rows[2]["info"] == {"ok": False, "error": "acc chưa có proxy"}


# ------------------------------------------------------------------ chạy script trên DB tạm

@pytest.fixture
def env(db, conn, monkeypatch):
    from sqlalchemy.orm import Session
    import app.db.session as dbs
    from app.db.models import Account
    db.execute(text("UPDATE accounts SET status = 'test_hidden_' || status"))            # ẩn acc thật
    accs = [Account(fb_uid="t_cpx_1", status="active", proxy_url=json.dumps(P1), fingerprint_json={}),
            Account(fb_uid="t_cpx_2", status="active", proxy_url=json.dumps(P2), fingerprint_json={}),
            Account(fb_uid="t_cpx_3", status="active", proxy_url=json.dumps(P_DEAD), fingerprint_json={})]
    db.add_all(accs)
    db.commit()
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    return db, accs


def _fp(db, uid):
    return db.execute(text("SELECT fingerprint_json FROM accounts WHERE fb_uid=:u"), {"u": uid}).scalar()


def test_main_dry_run_writes_nothing(env, capsys):
    db, accs = env
    calls = []
    assert cp.main(["--status", "active"], fetch=fake_fetch(calls)) == 0
    out = capsys.readouterr().out
    assert "203.0.113.50" in out and "CHẾT" in out and "Chạy thử" in out
    assert "Cảnh báo:" in out and "đi IP nước ngoài (US, 198.51.100.50)" in out     # cảnh báo theo kết quả vừa kiểm tra
    assert SECRET_PW not in out and SECRET_USER not in out and "pw9" not in out
    assert all(_fp(db, a.fb_uid) == {} for a in accs)


def test_main_apply_updates_alive_only(env, capsys):
    db, accs = env
    assert cp.main(["--status", "active", "--apply"], fetch=fake_fetch([])) == 0
    vn, us, dead = (_fp(db, a.fb_uid) for a in accs)
    assert vn["timezone"] == "Asia/Ho_Chi_Minh" and vn["country"] == "VN"
    assert us["timezone"] == "America/Chicago" and us["languages"][:2] == ["vi-VN", "vi"] and "en" in us["languages"]
    assert dead == {}                                                       # proxy chết: không đổi
    assert "Đã ghi fingerprint_json cho 2 acc" in capsys.readouterr().out


def test_main_no_match(env):
    assert cp.main(["--account-id", "999999999"], fetch=fake_fetch([])) == 2
