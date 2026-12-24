"""Plan 4.1: nhập acc mới từ file (app/accounts_import.py + scripts/import_accounts.py).
Dữ liệu GIẢ hoàn toàn; proxy dùng dải IP tài liệu (203.0.113.x / 198.51.100.x) nên không trùng acc thật.
Không ra mạng: kiểm proxy dùng hàm fetch giả."""
import json

import pytest

import app.accounts_import as ai
from app.browser.fingerprint import is_profile
from app.db.models import Account
from conftest import load_script

U1, U2, U3 = "100090000000001", "100090000000002", "100090000000003"
XS = "FAKExs%3A11%3AqwertyQWERTY"
PW = "FakeAccPw!2026"
PROXY_PW = "FakeProxyPw_77x"
TOTP = "JBSWY3DPEHPK3PXPFAKE"
SECRETS = (XS, PW, PROXY_PW, TOTP, "FakeMailPw#9")


def cookie(uid, xs=XS):
    return f"c_user={uid}; xs={xs}; datr=FAKEdatr12345; sb=FAKEsb12345"


def leaked(text):
    return [s for s in SECRETS if s in str(text)]


# ------------------------------------------------------------------ định dạng / đọc dòng

def test_parse_format():
    assert ai.parse_format(None) == ["uid", "cookie", "proxy"]
    assert ai.parse_format("UID|pass|2fa|email|cookie|proxy") == ["uid", "pass", "2fa", "email", "cookie", "proxy"]
    assert ai.parse_format("uid|-|cookie|proxy")[1] == "-"
    for bad in ("uid|cookie|proxy|sdt", "cookie|proxy", "uid|proxy", "uid|cookie|cookie|proxy"):
        with pytest.raises(ai.FormatError):
            ai.parse_format(bad)


@pytest.mark.parametrize("raw,server,user", [
    ("203.0.113.5:8000:user1:" + PROXY_PW, "http://203.0.113.5:8000", "user1"),
    ("203.0.113.5:8000", "http://203.0.113.5:8000", None),
    (f"http://user1:{PROXY_PW}@203.0.113.5:8000", "http://203.0.113.5:8000", "user1"),
    (f"socks5://user1:{PROXY_PW}@203.0.113.5:1080", "socks5://203.0.113.5:1080", "user1"),
])
def test_parse_proxy_forms(raw, server, user):
    p = ai.parse_proxy_text(raw)
    assert p["server"] == server and p.get("username") == user
    if user:
        assert p["password"] == PROXY_PW


@pytest.mark.parametrize("raw", ["", "203.0.113.5", "203.0.113.5:80:u", "203.0.113.5:abc", "203.0.113.5:70000",
                                 "ftp://u:p@203.0.113.5:21"])
def test_parse_proxy_bad(raw):
    with pytest.raises(ValueError):
        ai.parse_proxy_text(raw)


def test_parse_cookies_header_and_json():
    h = ai.parse_cookies(cookie(U1))
    j = ai.parse_cookies(json.dumps([{"name": "c_user", "value": U1, "domain": ".facebook.com"},
                                     {"name": "xs", "value": XS}]))
    assert {c["name"] for c in h} == {"c_user", "xs", "datr", "sb"} and all(c["domain"] == ".facebook.com" for c in h)
    assert [c["name"] for c in j] == ["c_user", "xs"] and j[1]["path"] == "/"
    with pytest.raises(ValueError):
        ai.parse_cookies("[{bad json")


def test_good_lines_three_formats():
    text = "\n".join([
        "# acc mới đợt 1",
        f"{U1}|{cookie(U1)}|203.0.113.1:8001:u1:{PROXY_PW}",
        "",
        f"{U2}|{cookie(U2)}|http://u2:{PROXY_PW}@203.0.113.2:8002",
    ])
    rows = ai.parse_text(text)
    assert [r.line_no for r in rows] == [2, 4] and all(r.ok for r in rows)
    rows = ai.parse_text(f"{U3}|{PW}|{TOTP}|a@b.vn|{cookie(U3)}|203.0.113.3:8003:u3:{PROXY_PW}",
                         "uid|pass|2fa|email|cookie|proxy")
    r = rows[0]
    assert r.ok and r.password == PW and r.two_fa == TOTP and r.email == "a@b.vn" and len(r.cookies) == 4


def test_each_bad_line_reported_on_its_own():
    text = "\n".join([
        f"{U1}|{cookie(U1)}|203.0.113.1:8001:u1:{PROXY_PW}",                 # 1 OK
        f"{U2}|{cookie('100090000000999')}|203.0.113.2:8002:u2:{PROXY_PW}",  # 2 cookie của người khác
        f"{U3}|c_user={U3}; datr=x|203.0.113.3:8003:u3:{PROXY_PW}",          # 3 thiếu xs
        f"abc|{cookie('abc')}|203.0.113.4:8004:u4:{PROXY_PW}",               # 4 uid không phải số
        f"{U1}|{cookie(U1)}|203.0.113.5:8005:u5:{PROXY_PW}",                 # 5 uid trùng dòng 1
        f"100090000000006|{cookie('100090000000006')}|203.0.113.1:8001:u1:{PROXY_PW}",  # 6 proxy trùng dòng 1
        f"100090000000007|{cookie('100090000000007')}|",                     # 7 thiếu proxy
        f"100090000000008|{cookie('100090000000008')}",                      # 8 thiếu cột
    ])
    rows = ai.parse_text(text)
    errs = {r.line_no: " ".join(r.errors) for r in rows}
    assert errs[1] == ""
    assert "không phải acc" in errs[2]
    assert "thiếu xs" in errs[3]
    assert "dãy số" in errs[4]
    assert "uid trùng dòng 1" in errs[5]
    assert "proxy trùng dòng 1" in errs[6]
    assert "thiếu proxy" in errs[7]
    assert "có 2 cột" in errs[8]


def test_no_cookie_column_only_warns():
    rows = ai.parse_text(f"{U1}|{PW}|203.0.113.1:8001:u1:{PROXY_PW}", "uid|pass|proxy")
    assert rows[0].ok and "fb_login" in rows[0].warnings[0]


def test_preview_has_no_secrets():
    rows = ai.parse_text(f"{U3}|{PW}|{TOTP}|a@b.vn|FakeMailPw#9|{cookie(U3)}|203.0.113.3:8003:u3:{PROXY_PW}",
                         "uid|pass|2fa|email|email_pass|cookie|proxy")
    prev = ai.preview_rows(rows)
    assert prev[0]["proxy"] == "203.0.113.3:8003" and prev[0]["mật khẩu"] == "có" and prev[0]["2FA"] == "có"
    assert "a@b.vn" not in str(prev) and not leaked(prev)


# ------------------------------------------------------------------ đối chiếu DB

@pytest.fixture
def existing(db):
    a = Account(fb_uid="100090000000777", status="active",
                proxy_url=json.dumps({"server": "http://203.0.113.9:8009", "username": "x", "password": "y"}),
                fingerprint_json={"proxy_ip": "198.51.100.9"})
    db.add(a); db.flush()
    return a


def test_validate_against_db(db, existing):
    rows = ai.parse_text("\n".join([
        f"{existing.fb_uid}|{cookie(existing.fb_uid)}|203.0.113.1:8001:u1:{PROXY_PW}",
        f"{U2}|{cookie(U2)}|203.0.113.9:8009:other:{PROXY_PW}",
        f"{U3}|{cookie(U3)}|203.0.113.3:8003:u3:{PROXY_PW}",
    ]))
    ai.validate(db, rows)
    assert f"acc #{existing.id}" in rows[0].errors[0] and "uid đã có" in rows[0].errors[0]
    assert f"proxy đang dùng cho acc #{existing.id}" in rows[1].errors[0]
    assert rows[2].ok


def test_check_proxies_with_fake_ipinfo(db, existing):
    rows = ai.parse_text("\n".join([
        f"{U1}|{cookie(U1)}|203.0.113.1:8001:u1:{PROXY_PW}",                 # sống, VN
        f"{U2}|{cookie(U2)}|203.0.113.2:8002:u2:{PROXY_PW}",                 # trùng IP thoát acc cũ
        f"{U3}|{cookie(U3)}|203.0.113.3:8003:u3:{PROXY_PW}",                 # IP Mỹ
        f"100090000000004|{cookie('100090000000004')}|203.0.113.4:8004:u4:{PROXY_PW}",  # chết
        f"100090000000005|{cookie('100090000000005')}|203.0.113.5:8005:u5:{PROXY_PW}",  # trùng IP dòng 1
    ]))
    answers = {"203.0.113.1": {"ok": True, "ip": "198.51.100.1", "country": "VN", "timezone": "Asia/Bangkok"},
               "203.0.113.2": {"ok": True, "ip": "198.51.100.9", "country": "VN"},
               "203.0.113.3": {"ok": True, "ip": "198.51.100.3", "country": "US", "timezone": "America/New_York"},
               "203.0.113.4": {"ok": False, "error": "ConnectTimeout: timed out"},
               "203.0.113.5": {"ok": True, "ip": "198.51.100.1", "country": "VN"}}
    calls = []

    def fetch(p):
        calls.append(p["server"])
        return answers[p["server"].split("//")[1].split(":")[0]]
    ai.check_proxies(db, rows, fetch=fetch)
    assert rows[0].ok and rows[0].ip["ip"] == "198.51.100.1"
    assert f"trùng acc #{existing.id}" in rows[1].errors[0]
    assert rows[2].ok and "nước ngoài (US)" in rows[2].warnings[0]
    assert "không dùng được" in rows[3].errors[0] and calls.count("http://203.0.113.4:8004") == 2   # thử lại 1 lần
    assert "trùng dòng 1" in rows[4].errors[0]


# ------------------------------------------------------------------ ghi DB

def test_import_writes_only_good_rows(db, existing):
    rows = ai.parse_text("\n".join([
        f"{U1}|{PW}|{TOTP}|{cookie(U1)}|203.0.113.1:8001:u1:{PROXY_PW}",
        f"{U2}|{PW}|{TOTP}|{cookie('100090000000999')}|203.0.113.2:8002:u2:{PROXY_PW}",   # lỗi cookie
    ]), "uid|pass|2fa|cookie|proxy")
    rows[0].ip = {"ok": True, "ip": "198.51.100.1", "country": "VN", "timezone": "Asia/Bangkok"}
    ai.validate(db, rows)
    created = ai.import_rows(db, rows)
    assert [a.fb_uid for a in created] == [U1]
    a = db.query(Account).filter(Account.fb_uid == U1).one()
    assert a.status == "paused" and a.display_name == "acc_000001"
    assert json.loads(a.proxy_url) == {"server": "http://203.0.113.1:8001", "username": "u1", "password": PROXY_PW}
    assert {c["name"] for c in a.cookies_json} >= {"c_user", "xs"} and a.cookies_saved_at is not None
    assert a.password == PW and a.two_fa_secret == TOTP
    fp = a.fingerprint_json
    assert is_profile(fp) and fp["timezone"] == "Asia/Ho_Chi_Minh" and fp["proxy_ip"] == "198.51.100.1"
    assert db.query(Account).filter(Account.fb_uid == U2).first() is None


def test_import_twice_is_refused(db):
    line = f"{U1}|{cookie(U1)}|203.0.113.1:8001:u1:{PROXY_PW}"
    ai.import_rows(db, ai.validate(db, ai.parse_text(line)))
    again = ai.parse_text(line)
    assert ai.import_rows(db, again) == [] and "uid đã có" in again[0].errors[0]
    assert db.query(Account).filter(Account.fb_uid == U1).count() == 1


# ------------------------------------------------------------------ script

@pytest.fixture
def script(db, monkeypatch, tmp_path):
    import app.db.session as dbs
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(dbs, "SessionLocal", lambda: db)
    mod = load_script("import_accounts")
    f = tmp_path / "acc.txt"
    f.write_text("\n".join([
        f"{U1}|{PW}|{cookie(U1)}|203.0.113.1:8001:u1:{PROXY_PW}",
        f"{U2}|{PW}|{cookie('100090000000999')}|203.0.113.2:8002:u2:{PROXY_PW}",
    ]), encoding="utf-8")
    return mod, f


def test_script_preview_writes_nothing(db, script, capsys):
    mod, f = script
    assert mod.main(["--file", str(f), "--format", "uid|pass|cookie|proxy"]) == 0
    out = capsys.readouterr().out
    assert "2 dòng: 1 hợp lệ, 1 lỗi" in out and "Chỉ xem trước" in out and "203.0.113.1:8001" in out
    assert not leaked(out)
    assert db.query(Account).filter(Account.fb_uid.in_((U1, U2))).count() == 0


def test_script_apply_with_fake_proxy_check(db, script, capsys):
    mod, f = script
    fetch = lambda p: {"ok": True, "ip": "198.51.100.1", "country": "VN"}   # noqa: E731
    assert mod.main(["--file", str(f), "--format", "uid|pass|cookie|proxy", "--check-proxy", "--apply"],
                    fetch=fetch) == 0
    out = capsys.readouterr().out
    assert "Đã nhập 1 acc (trạng thái paused)" in out and not leaked(out)
    a = db.query(Account).filter(Account.fb_uid == U1).one()
    assert a.status == "paused" and a.fingerprint_json["proxy_ip"] == "198.51.100.1"


def test_script_bad_format(script, capsys):
    mod, f = script
    assert mod.main(["--file", str(f), "--format", "uid|sdt|proxy"]) == 2
    assert "--format sai" in capsys.readouterr().out


def test_format_without_proxy_column_is_refused():
    rows = ai.parse_text(f"{U1}|{cookie(U1)}", "uid|cookie")
    assert not rows[0].ok and "thiếu proxy" in rows[0].errors[0]
