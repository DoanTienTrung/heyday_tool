"""scripts/change_proxies.py: đổi proxy nhiều acc từ file. Dữ liệu GIẢ (IP tài liệu 203.0.113.x / 198.51.100.x),
ipinfo giả, DB trong giao dịch huỷ cuối test. Không ra mạng, không vào Facebook."""
import json
import subprocess
from datetime import datetime, timezone

import pytest

from app.browser.fingerprint import make_profile
from app.db.models import Account, AdminAction
from conftest import ROOT, load_script

PW = "FakeNewPw_cp_5521"
OLD_PW = "FakeOldPw_cp_1177"


class Net:
    """ipinfo giả: proxy -> IP theo cổng; cổng trong `dead` thì chết; `same_ip` thì mọi proxy ra 1 IP."""
    def __init__(self, dead=(), country="VN", same_ip=None):
        self.dead, self.country, self.same_ip, self.calls = set(dead), country, same_ip, []

    def __call__(self, p, timeout=None):
        self.calls.append(p["server"])
        port = int(p["server"].rsplit(":", 1)[1])
        if port in self.dead:
            return {"ok": False, "error": "timeout"}
        return {"ok": True, "ip": self.same_ip or f"198.51.100.{port - 9000}", "country": self.country,
                "timezone": "Asia/Bangkok"}


def px(port, pw=PW):
    return f"203.0.113.70:{port}:unew{port}:{pw}"


@pytest.fixture
def env(db, monkeypatch, tmp_path):
    import app.db.session as dbs
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(dbs, "SessionLocal", lambda: db)
    accs = []
    for i, status in enumerate(["active", "active", "paused", "checkpoint"], 1):
        old = {"server": f"http://203.0.113.80:{8000 + i}", "username": f"uold{i}", "password": OLD_PW}
        a = Account(fb_uid=f"t_cpx_{i}", display_name=f"Acc {i}", status=status, proxy_url=json.dumps(old),
                    fingerprint_json={**make_profile(f"t_cpx_{i}"), "proxy_ip": f"198.51.100.{200 + i}"},
                    trial_ok_at=datetime.now(timezone.utc) if status == "active" else None)
        db.add(a)
        accs.append(a)
    db.flush()
    f = tmp_path / "proxy_moi.txt"
    return db, accs, f, load_script("change_proxies")


def write(f, lines):
    f.write_text("\n".join(lines), encoding="utf-8")


def no_secret(text):
    return PW not in text and OLD_PW not in text and "unew" not in text and "uold" not in text


# ------------------------------------------------------------------ đọc file
def test_parse_file_skips_comments_and_unfilled():
    mod = load_script("change_proxies")
    lines = mod.parse_file("# ghi chú\n\n1|\n 3 | host:1:u:p \nabc|x:1\n5 host:1\n7|  \n")
    assert [(ln.no, ln.acc_id, ln.raw, ln.errors) for ln in lines] == [
        (4, 3, "host:1:u:p", []),
        (5, None, "x:1", ["id acc phải là số"]),
        (6, None, "", ["thiếu dấu | (cần dạng id acc|proxy)"]),
    ]


def test_template_file_is_gitignored():
    r = subprocess.run(["git", "check-ignore", "-q", "test/proxy_moi.txt"], cwd=ROOT)
    assert r.returncode == 0


# ------------------------------------------------------------------ xem trước
def test_preview_writes_nothing(env, capsys):
    db, (a1, a2, a3, a4), f, mod = env
    write(f, [f"{a1.id}|{px(9011)}", f"{a2.id}|{px(9012)}"])
    before = [a.proxy_url for a in (a1, a2)]
    assert mod.main(["--file", str(f)], fetch=Net()) == 0
    out = capsys.readouterr().out
    assert "xem trước" in out and "2 dòng: 2 đạt, 0 lỗi" in out and "Chỉ xem trước" in out
    assert "203.0.113.70:9011 → IP 198.51.100.11, nước VN" in out
    assert no_secret(out)
    db.expire_all()
    assert [a.proxy_url for a in (a1, a2)] == before and a1.status == "active"
    assert db.query(AdminAction).filter(AdminAction.source == "change_proxies").count() == 0


# ------------------------------------------------------------------ lưu
def test_apply_changes_good_lines_only(env, capsys):
    db, (a1, a2, a3, a4), f, mod = env
    write(f, ["# acc|proxy", f"{a1.id}|{px(9011)}", f"{a2.id}|{px(9012)}",      # 9012 chết
              f"{a3.id}|{px(9013)}", f"{a4.id}|"])                               # a4 chưa điền: bỏ qua
    assert mod.main(["--file", str(f), "--apply"], fetch=Net(dead={9012})) == 1
    out = capsys.readouterr().out
    assert no_secret(out)
    assert "3 dòng: 2 đạt, 1 lỗi" in out and "proxy không dùng được: timeout" in out
    assert f"python scripts/open_acc_browser.py --account-id {a1.id}" in out
    db.expire_all()
    assert json.loads(a1.proxy_url) == {"server": "http://203.0.113.70:9011", "username": "unew9011", "password": PW}
    assert a1.status == "paused" and a1.trial_ok_at is None and json.loads(a1.proxy_prev_url)["password"] == OLD_PW
    assert a1.fingerprint_json["proxy_ip"] == "198.51.100.11"
    assert json.loads(a2.proxy_url)["server"] == "http://203.0.113.80:8002" and a2.status == "active"   # không đổi
    assert a3.status == "paused" and json.loads(a3.proxy_url)["server"] == "http://203.0.113.70:9013"
    logged = db.query(AdminAction).filter(AdminAction.source == "change_proxies").order_by(AdminAction.id).all()
    assert [x.target for x in logged] == [f"acc #{a1.id} Acc 1", f"acc #{a3.id} Acc 3"]
    assert all(no_secret(x.detail) for x in logged)


def test_all_good_apply_returns_0(env, capsys):
    db, (a1, *_), f, mod = env
    write(f, [f"{a1.id}|{px(9011)}"])
    assert mod.main(["--file", str(f), "--apply"], fetch=Net()) == 0
    assert "Đã đổi proxy 1 acc" in capsys.readouterr().out


# ------------------------------------------------------------------ lỗi trong file
def test_duplicates_inside_file(env, capsys):
    db, (a1, a2, a3, a4), f, mod = env
    write(f, [f"{a1.id}|{px(9011)}", f"{a1.id}|{px(9012)}",              # acc lặp
              f"{a2.id}|{px(9011, 'KhacPw_x')}",                           # cùng host:port với dòng 1
              f"{a3.id}|{px(9013)}"])
    net = Net(same_ip="198.51.100.99")                                     # dòng 1 và dòng 4 cùng IP ra ngoài
    assert mod.main(["--file", str(f), "--apply"], fetch=net) == 1
    out = capsys.readouterr().out
    assert f"acc #{a1.id} đã có ở dòng 1" in out
    assert "proxy 203.0.113.70:9011 đã có ở dòng 1" in out
    assert "IP ra ngoài 198.51.100.99 trùng dòng 1" in out
    assert "KhacPw_x" not in out and no_secret(out)
    assert net.calls == ["http://203.0.113.70:9011", "http://203.0.113.70:9013"]   # dòng lỗi sẵn: không gọi mạng
    db.expire_all()
    assert json.loads(a1.proxy_url)["server"] == "http://203.0.113.70:9011"
    assert json.loads(a3.proxy_url)["server"] == "http://203.0.113.80:8003"          # bị chặn vì trùng IP


def test_conflict_with_other_account_in_db(env, capsys):
    db, (a1, a2, *_), f, mod = env
    write(f, [f"{a1.id}|203.0.113.80:8002:x:{PW}"])                     # host:port đang là proxy của a2
    assert mod.main(["--file", str(f)], fetch=Net()) == 1
    assert f"đang dùng cho acc #{a2.id}" in capsys.readouterr().out


def test_unknown_account_bad_proxy_and_warnings(env, capsys):
    db, (a1, a2, a3, a4), f, mod = env
    write(f, ["999999999|" + px(9011), f"{a2.id}|khong-phai-proxy", f"{a4.id}|{px(9014)}"])
    assert mod.main(["--file", str(f)], fetch=Net(country="US")) == 1
    out = capsys.readouterr().out
    assert "không có acc #999999999" in out and "proxy sai dạng" in out
    assert "acc đang checkpoint" in out and "IP nước ngoài (US)" in out


def test_missing_or_empty_file(env, capsys):
    db, accs, f, mod = env
    assert mod.main(["--file", str(f)]) == 2
    write(f, ["# chỉ có ghi chú", f"{accs[0].id}|"])
    assert mod.main(["--file", str(f)]) == 2
    assert "chưa có dòng nào điền proxy" in capsys.readouterr().out


def test_password_in_network_error_is_masked(env, capsys):
    """Lỗi mạng có thể nhắc lại mật khẩu proxy -> vẫn bị che khi in (check_new_proxy đăng ký proxy để che)."""
    db, (a1, *_), f, mod = env
    write(f, [f"{a1.id}|{px(9011)}"])
    leak = lambda p, timeout=None: {"ok": False, "error": f"407 sai mật khẩu {p['password']}"}   # noqa: E731
    assert mod.main(["--file", str(f)], fetch=leak) == 1
    out = capsys.readouterr().out
    assert "407 sai mật khẩu ***" in out and no_secret(out)
