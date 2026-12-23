"""Plan 2.2: cảnh báo proxy (app/browser/proxy_audit.py) — trùng IP ra ngoài, trùng proxy, IP nước ngoài, chưa kiểm tra."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.browser.proxy_audit import parse_proxy, proxy_label, proxy_warnings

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
    """Proxy xoay VN: cùng máy chủ 42.1.92.100, khác cổng, IP ra ngoài khác nhau -> chỉ vàng."""
    accs = [acc(1, "http://42.1.92.100:17004", ip="123.19.104.24"), acc(8, "http://42.1.92.100:17005", ip="123.19.104.79"),
            acc(14, "http://42.1.92.100:2239", ip="123.19.131.175")]
    w = proxy_warnings(accs, NOW)
    assert texts(w, "red") == []
    assert texts(w, "yellow") == ["Acc #1, #8, #14 cùng máy chủ proxy 42.1.92.100 (khác cổng) — proxy xoay thường "
                                  "ra IP khác nhau, xem cột IP ra ngoài"]


def test_foreign_ip_yellow_but_not_for_abandoned():
    accs = [acc(5, "http://5.5.5.5:1", ip="23.229.19.94", country="US"),
            acc(6, "http://6.6.6.6:1", ip="38.154.185.97", country="US", status="checkpoint")]
    assert texts(proxy_warnings(accs, NOW), "yellow") == [
        "Acc #5 đi IP nước ngoài (US, 23.229.19.94) — nên đổi sang proxy Việt Nam"]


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


def test_parse_and_label():
    assert proxy_label(parse_proxy(json.dumps({"server": "http://1.2.3.4:80", "username": "x", "password": "y"}))) == "1.2.3.4:80"
    assert proxy_label(None) == "-"
