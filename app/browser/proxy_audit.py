"""
Cảnh báo proxy của các acc (plan 2.2) — hàm thuần, dùng chung cho dashboard (tab Cài đặt) và scripts/check_proxies.py.

Dữ liệu lấy từ fingerprint_json mà `check_proxies.py --apply` ghi: proxy_ip (IP ra ngoài), country, proxy_checked_at,
và (plan 2.3) proxy_ip_prev / proxy_ip_changed_at / proxy_ip_history khi cùng proxy bị đổi IP ra ngoài.

Mức cảnh báo:
  red    — 2+ acc cùng IP ra ngoài, hoặc cùng y hệt 1 proxy (Facebook gom các acc đó thành 1 người)
         — acc chưa có proxy (chạy bằng IP của máy)
  yellow — IP ngoài Việt Nam (acc người Việt mà vào từ Mỹ/Đức...)
         — nhiều acc cùng máy chủ proxy (khác cổng): proxy xoay thường ra IP khác nhau, nhưng nên để ý
         — cùng proxy bị đổi IP ra ngoài trong IP_CHANGE_WARN_DAYS ngày (proxy tĩnh bị nhà mạng reset /
           DNS của proxy domain trỏ sang IP mới) — Facebook thấy acc "đổi mạng"
  grey   — chưa kiểm tra proxy / kiểm tra đã lâu
Acc checkpoint đã bỏ: không cảnh báo riêng cho nó, nhưng vẫn tính khi so trùng IP (Facebook vẫn nối được).
"""
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

STALE_DAYS = 7
IP_CHANGE_WARN_DAYS = 7                      # plan 2.3: cảnh báo đổi IP trong bao nhiêu ngày kể từ lúc phát hiện
VN = timezone(timedelta(hours=7))            # giờ hiện trong cảnh báo: giờ Việt Nam như phần còn lại của tool
SKIP_OWN_WARNINGS = ("checkpoint",)          # acc đã bỏ: không cảnh báo riêng
LEVEL_ORDER = {"red": 0, "yellow": 1, "grey": 2}


def parse_proxy(raw: str | None) -> dict | None:
    """accounts.proxy_url (JSON {server, username, password} hoặc URL trần) -> dict."""
    if not raw:
        return None
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) and d.get("server") else None
    except (json.JSONDecodeError, TypeError):
        return {"server": raw}


def _split(p: dict):
    server = p["server"] if "://" in p["server"] else "http://" + p["server"]
    return urlsplit(server)


def proxy_label(p: dict | None) -> str:
    """host:port — không bao giờ có user/mật khẩu."""
    if not p:
        return "-"
    u = _split(p)
    return f"{u.hostname}:{u.port}" if u.port else str(u.hostname)


def proxy_host(p: dict | None) -> str | None:
    return _split(p).hostname if p else None


def _ts(raw) -> datetime | None:
    try:
        t = datetime.fromisoformat(raw)
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _checked_at(fp: dict) -> datetime | None:
    return _ts(fp.get("proxy_checked_at"))


def _changes_in_window(fp: dict, now: datetime) -> int:
    """Số lần đổi IP trong IP_CHANGE_WARN_DAYS ngày gần đây (theo proxy_ip_history)."""
    lo = now - timedelta(days=IP_CHANGE_WARN_DAYS)
    n = 0
    for h in fp.get("proxy_ip_history") or []:
        t = _ts(h.get("at")) if isinstance(h, dict) else None
        if t and lo <= t <= now:
            n += 1
    return n


def ip_change_note(fp: dict, now: datetime) -> str | None:
    """Plan 2.3: 'đổi IP ra ngoài cũ → mới lúc ...' nếu cùng proxy bị đổi IP trong IP_CHANGE_WARN_DAYS ngày.
    None = không đổi / đã lâu / chưa từng kiểm tra."""
    fp = fp or {}
    t = _ts(fp.get("proxy_ip_changed_at"))
    if t is None or now - t > timedelta(days=IP_CHANGE_WARN_DAYS):
        return None
    old, new = fp.get("proxy_ip_prev") or "?", fp.get("proxy_ip") or "?"
    n = _changes_in_window(fp, now)
    return (f"đổi IP ra ngoài {old} → {new} lúc {t.astimezone(VN):%H:%M %d/%m}"
            + (f" ({n} lần trong {IP_CHANGE_WARN_DAYS} ngày — hỏi lại nơi bán proxy)" if n > 1 else ""))


def _ids(accs) -> str:
    return ", ".join(f"#{a.id}" for a in accs)


def proxy_warnings(accounts, now: datetime | None = None, fps: dict | None = None) -> list[dict]:
    """[{level, ids, text}] sắp đỏ → vàng → xám. fps: {account_id: fingerprint_json} thay cho bản trong acc
    (script dùng để cảnh báo theo kết quả vừa kiểm tra, trước khi ghi)."""
    now = now or datetime.now(timezone.utc)
    fp_of = lambda a: (fps or {}).get(a.id) or (a.fingerprint_json or {})
    out = []
    by_ip, by_proxy, by_host = defaultdict(list), defaultdict(list), defaultdict(list)
    for a in accounts:
        fp, p = fp_of(a), parse_proxy(a.proxy_url)
        if fp.get("proxy_ip"):
            by_ip[fp["proxy_ip"]].append(a)
        if p:
            by_proxy[(p.get("server"), p.get("username"))].append(a)
            by_host[proxy_host(p)].append(a)

    for ip, accs in by_ip.items():
        if len(accs) > 1:
            out.append({"level": "red", "ids": [a.id for a in accs],
                        "text": f"Acc {_ids(accs)} cùng IP ra ngoài {ip} — Facebook dễ gom thành 1 người"})
    for (server, _), accs in by_proxy.items():
        if len(accs) > 1:
            out.append({"level": "red", "ids": [a.id for a in accs],
                        "text": f"Acc {_ids(accs)} dùng chung y hệt 1 proxy {proxy_label({'server': server})}"})
    same_proxy = {frozenset(a.id for a in accs) for accs in by_proxy.values() if len(accs) > 1}
    for host, accs in by_host.items():
        if len(accs) > 1 and frozenset(a.id for a in accs) not in same_proxy:
            out.append({"level": "yellow", "ids": [a.id for a in accs],
                        "text": f"Acc {_ids(accs)} cùng máy chủ proxy {host} (khác cổng) — proxy xoay thường ra IP "
                                f"khác nhau, xem cột IP ra ngoài"})

    for a in accounts:
        if a.status in SKIP_OWN_WARNINGS:
            continue
        fp, p = fp_of(a), parse_proxy(a.proxy_url)
        if not p:
            out.append({"level": "red", "ids": [a.id], "text": f"Acc #{a.id} chưa có proxy — sẽ chạy bằng IP của máy"})
            continue
        t = _checked_at(fp)
        if t is None:
            out.append({"level": "grey", "ids": [a.id], "text": f"Acc #{a.id} chưa kiểm tra proxy"})
            continue
        if fp.get("country") and fp["country"] != "VN":
            out.append({"level": "yellow", "ids": [a.id],
                        "text": f"Acc #{a.id} đi IP nước ngoài ({fp['country']}, {fp.get('proxy_ip')}) — "
                                f"nên đổi sang proxy Việt Nam"})
        note = ip_change_note(fp, now)
        if note:
            out.append({"level": "yellow", "ids": [a.id],
                        "text": f"Acc #{a.id} {note} — cùng proxy mà IP ra ngoài đổi, Facebook thấy acc đổi mạng"})
        if now - t > timedelta(days=STALE_DAYS):
            out.append({"level": "grey", "ids": [a.id],
                        "text": f"Acc #{a.id} kiểm tra proxy đã {(now - t).days} ngày — nên kiểm tra lại"})
    return sorted(out, key=lambda w: (LEVEL_ORDER[w["level"]], min(w["ids"])))
