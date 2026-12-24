"""Plan 2.2: cảnh báo proxy (app/browser/proxy_audit.py) — trùng IP ra ngoài, trùng proxy, IP nước ngoài, chưa kiểm tra."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.browser.proxy_audit import ip_change_note, parse_proxy, proxy_label, proxy_warnings

NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
CHECKED = (NOW - timedelta(hours=1)).isoformat()


def acc(i, server=None, user="u", ip=None, country="VN", status="active", checked=CHECKED):
    proxy = json.dumps({"server": server, "username": f"{user}{i}", "password": "BI_MAT"}) if server else None
    fp = {"proxy_ip": ip, "country": country, "proxy_checked_at": checked} if checked else {}
    return SimpleNamespace(id=i, status=status, proxy_url=proxy, fingerprint_json=fp)


def texts(warns, level=None):
    return [w["text"] for w in warns if level is None or w["level"] == level]


def test_all_good_no_warning():
    accs = [acc(1, "http://1.1.1.1:1", ip="9.9.9.1"), acc(2, "http://2.2.2.2:2", ip="9.9.9.2")]
    assert proxy_warnings(accs, NOW) == []


def test_same_exit_ip_is_red_even_with_checkpoint_acc():
    accs = [acc(1, "http://1.1.1.1:1", ip="9.9.9.9"), acc(2, "http://2.2.2.2:2", ip="9.9.9.9", status="checkpoint")]
    red = texts(proxy_warnings(accs, NOW), "red")
    assert red == ["Acc #1, #2 cùng IP ra ngoài 9.9.9.9 — Facebook dễ gom thành 1 người"]


def test_identical_proxy_is_red_and_not_double_reported_as_host():
    a1 = acc(1, "http://1.1.1.1:1", ip="9.9.9.1")
    a2 = acc(2, "http://1.1.1.1:1", ip="9.9.9.2")
    a2.proxy_url = a1.proxy_url                                   # y hệt cả user
    w = proxy_warnings([a1, a2], NOW)
    assert any("dùng chung y hệt 1 proxy 1.1.1.1:1" in t for t in texts(w, "red"))
    assert texts(w, "yellow") == []


def test_same_host_other_port_is_yellow():
    """Proxy xoay VN: cùng máy chủ 203.0.113.50, khác cổng, IP ra ngoài khác nhau -> chỉ vàng."""
    accs = [acc(1, "http://203.0.113.50:17004", ip="192.0.2.24"), acc(8, "http://203.0.113.50:17005", ip="192.0.2.79"),
            acc(14, "http://203.0.113.50:2239", ip="192.0.2.175")]
    w = proxy_warnings(accs, NOW)
    assert texts(w, "red") == []
    assert texts(w, "yellow") == ["Acc #1, #8, #14 cùng máy chủ proxy 203.0.113.50 (khác cổng) — proxy xoay thường "
                                  "ra IP khác nhau, xem cột IP ra ngoài"]


def test_foreign_ip_yellow_but_not_for_abandoned():
    accs = [acc(5, "http://5.5.5.5:1", ip="198.51.100.50", country="US"),
            acc(6, "http://6.6.6.6:1", ip="198.51.100.60", country="US", status="checkpoint")]
    assert texts(proxy_warnings(accs, NOW), "yellow") == [
        "Acc #5 đi IP nước ngoài (US, 198.51.100.50) — nên đổi sang proxy Việt Nam"]


def test_missing_proxy_unchecked_and_stale():
    accs = [acc(1), acc(2, "http://2.2.2.2:2", checked=None),
            acc(3, "http://3.3.3.3:3", ip="9.9.9.3", checked=(NOW - timedelta(days=10)).isoformat())]
    w = proxy_warnings(accs, NOW)
    assert texts(w, "red") == ["Acc #1 chưa có proxy — sẽ chạy bằng IP của máy"]
    assert texts(w, "grey") == ["Acc #2 chưa kiểm tra proxy", "Acc #3 kiểm tra proxy đã 10 ngày — nên kiểm tra lại"]
    assert [x["level"] for x in w] == ["red", "grey", "grey"]                           # đỏ trước


def test_fresh_results_override_stored():
    a1, a2 = acc(1, "http://1.1.1.1:1", ip="9.9.9.1"), acc(2, "http://2.2.2.2:2", ip="9.9.9.2")
    fresh = {2: {"proxy_ip": "9.9.9.1", "country": "VN", "proxy_checked_at": CHECKED}}
    assert any("cùng IP ra ngoài 9.9.9.1" in t for t in texts(proxy_warnings([a1, a2], NOW, fps=fresh), "red"))


def test_no_secret_in_any_text():
    accs = [acc(1, "http://1.1.1.1:1", ip="9.9.9.9"), acc(2, "http://1.1.1.1:1", ip="9.9.9.9", country="US")]
    accs[1].proxy_url = accs[0].proxy_url
    assert all("BI_MAT" not in t and "u1" not in t for t in texts(proxy_warnings(accs, NOW)))


# ------------------------------------------------------------------ plan 2.3: cùng proxy bị đổi IP ra ngoài
def acc_changed(i, ip="9.9.9.9", ago=timedelta(minutes=30), history=None):
    a = acc(i, "http://1.1.1.1:1", ip=ip)
    when = (NOW - ago).isoformat(timespec="seconds")
    a.fingerprint_json |= {"proxy_ip_prev": "8.8.8.8", "proxy_ip_changed_at": when,
                           "proxy_ip_history": history or [{"from": "8.8.8.8", "to": ip, "at": when}]}
    return a


def test_ip_change_yellow_within_7_days():
    w = proxy_warnings([acc_changed(3)], NOW)
    assert texts(w, "yellow") == ["Acc #3 đổi IP ra ngoài 8.8.8.8 → 9.9.9.9 lúc 18:30 23/12 — "      # 11:30 UTC = 18:30 giờ VN
                                  "cùng proxy mà IP ra ngoài đổi, Facebook thấy acc đổi mạng"]


def test_ip_change_note_off_after_7_days_and_counts_repeats():
    old = acc_changed(3, ago=timedelta(days=8))
    assert ip_change_note(old.fingerprint_json, NOW) is None                     # quá 7 ngày: tự tắt
    assert texts(proxy_warnings([old], NOW), "yellow") == []
    at = (NOW - timedelta(minutes=30)).isoformat(timespec="seconds")
    hist = [{"from": "1.1.1.1", "to": "8.8.8.8", "at": (NOW - timedelta(days=2)).isoformat(timespec="seconds")},
            {"from": "8.8.8.8", "to": "9.9.9.9", "at": at}]
    assert ip_change_note(acc_changed(3, history=hist).fingerprint_json, NOW) == (
        "đổi IP ra ngoài 8.8.8.8 → 9.9.9.9 lúc 18:30 23/12 (2 lần trong 7 ngày — hỏi lại nơi bán proxy)")
    assert ip_change_note({}, NOW) is None and ip_change_note({"proxy_ip_changed_at": "hỏng"}, NOW) is None


def test_ip_change_note_uses_vn_time():
    """20:00 UTC 22/12 = 03:00 sáng 23/12 giờ VN: ngày cũng phải theo giờ VN."""
    fp = {"proxy_ip": "9.9.9.9", "proxy_ip_prev": "8.8.8.8", "proxy_ip_changed_at": "2026-12-22T20:00:00+00:00"}
    assert ip_change_note(fp, NOW) == "đổi IP ra ngoài 8.8.8.8 → 9.9.9.9 lúc 03:00 23/12"


def test_parse_and_label():
    assert proxy_label(parse_proxy(json.dumps({"server": "http://1.2.3.4:80", "username": "x", "password": "y"}))) == "1.2.3.4:80"
    assert proxy_label(None) == "-"
