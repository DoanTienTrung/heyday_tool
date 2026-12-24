"""Plan R9: sức khoẻ từng acc trước khi chạy thật — gom 2.1 (proxy), 1.2 (cấu hình thiết bị), 1.3 (hồ sơ trên đĩa),
0.2 (cookie còn đăng nhập), R3 (kênh) vào 1 bảng PASS/WARN/FAIL.

CHỈ ĐỌC: không ghi DB, không ghi đĩa, không vào Facebook. Cookie đọc thẳng bản DB + bản file (không qua
pick_cookies vì hàm đó có thể chép file vào DB). Proxy: gọi ipinfo.io qua chính proxy (như check_proxies.py),
hoặc bỏ qua (offline) và dùng kết quả lần kiểm trước lưu trong fingerprint_json.
Không bao giờ trả về / in giá trị cookie hay mật khẩu proxy."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.browser import context as ctx
from app.browser.fingerprint import is_profile, real_os
from app.browser.proxy_audit import ip_change_note, parse_proxy, proxy_label, proxy_warnings
from app.browser.proxy_check import VN_TZ, check_many, fetch_ipinfo, planned_profile

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
RANK = {PASS: 0, WARN: 1, FAIL: 2}
CHECKS = ("Trạng thái", "Cookie", "Hồ sơ", "Thiết bị", "Proxy", "Múi giờ", "IP đã đổi", "Trùng IP")
LOGIN_COOKIES = ("c_user", "xs")
DEAD_STATUSES = ("checkpoint", "banned")


def _vn() -> ZoneInfo:
    return ZoneInfo(VN_TZ)


def _when(iso: str | None) -> str:
    """'2026-12-23T09:55:52+00:00' -> '16:55 23/12' (giờ Việt Nam)."""
    try:
        return f"{datetime.fromisoformat(iso).astimezone(_vn()):%H:%M %d/%m}"
    except (TypeError, ValueError):
        return str(iso)


def worst(levels) -> str:
    return max(levels, key=RANK.get, default=PASS)


def _ago(t: datetime | None, now: datetime) -> str:
    if t is None:
        return "không rõ lúc lưu"
    d = (now - t).total_seconds()
    return f"{int(d // 86400)} ngày trước" if d >= 86400 else f"{max(0, int(d // 3600))} giờ trước"


# ------------------------------------------------------------------ từng mục
def check_status(a, now: datetime) -> tuple[str, str]:
    st = a.status or "?"
    if st in DEAD_STATUSES:
        return FAIL, f"trạng thái {st} — không dùng"
    if st == "rate_limited" and a.rate_limit_until and a.rate_limit_until > now:
        return WARN, f"bị giới hạn tới {a.rate_limit_until.astimezone(_vn()):%H:%M %d/%m}"
    if st != "active":
        return WARN, f"trạng thái {st} — worker không dùng"
    if not getattr(a, "trial_ok_at", None):
        return WARN, "active nhưng chưa có lần mở thử thành công (4.2)"
    return PASS, "active"


def _cookie_expired(cookies: list, now: datetime) -> list[str]:
    out = []
    for c in cookies:
        if isinstance(c, dict) and c.get("name") in LOGIN_COOKIES:
            exp = c.get("expires", c.get("expirationDate"))
            if isinstance(exp, (int, float)) and exp > 0 and exp < now.timestamp():
                out.append(c["name"])
    return out


def check_cookies(a, now: datetime) -> tuple[str, str]:
    """Bản DB và bản file: bản MỚI NHẤT còn đăng nhập đúng acc -> PASS; chỉ bản cũ hơn còn -> WARN; không bản nào -> FAIL."""
    cands = []
    if a.cookies_json:
        cands.append(("DB", a.cookies_json, a.cookies_saved_at))
    p = ctx.cookie_path(a.fb_uid)
    if p.exists():
        try:
            cands.append(("file", json.loads(p.read_text(encoding="utf-8")), ctx._file_time(p)))
        except Exception:
            cands.append(("file", None, ctx._file_time(p)))
    if not cands:
        return FAIL, "không có cookie (DB lẫn file)"
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    cands.sort(key=lambda x: x[2] or oldest, reverse=True)
    notes = []
    for i, (src, cookies, t) in enumerate(cands):
        why = ctx.cookies_logged_in(a.fb_uid, cookies) if isinstance(cookies, list) else "file hỏng (không đọc được)"
        if why is None:
            expired = _cookie_expired(cookies, now)
            if expired:
                why = f"cookie {', '.join(expired)} đã hết hạn"
        if why is None:
            msg = f"bản {src} còn đăng nhập ({_ago(t, now)})"
            return (PASS, msg) if i == 0 else (WARN, f"{'; '.join(notes)}; chỉ {msg}")
        notes.append(f"bản {src} ({_ago(t, now)}): {why}")
    return FAIL, "; ".join(notes)


def check_profile_dir(a) -> tuple[str, str]:
    d = ctx.profile_dir(a.fb_uid)
    if not d.is_dir():
        return WARN, "chưa có hồ sơ trình duyệt trên đĩa — lần mở đầu sẽ như máy mới"
    holder = ctx.profile_lock_holder(d)
    if holder:
        return WARN, f"hồ sơ đang bận: {holder}"
    stamp = ctx._read_stamp(d)
    ver = ""
    try:
        ver = (d / "Last Version").read_text(encoding="utf-8").strip()
    except OSError:
        pass
    msg = "có hồ sơ" + (f", Chrome {ver}" if ver else "")
    if stamp:
        msg += f", cookie chép ra lần cuối {stamp.astimezone(_vn()):%H:%M %d/%m}"
    return PASS, msg


def check_device(a, channel_setting: str | None = None) -> tuple[str, str]:
    fp = a.fingerprint_json or {}
    if not is_profile(fp):
        return WARN, "chưa có cấu hình thiết bị — sinh ở lần mở đầu"
    notes, level = [], PASS
    if fp.get("os") != real_os():
        level, notes = WARN, [f"sinh trên {fp.get('os')}, máy này {real_os()} — Facebook có thể coi là máy mới"]
    ch = fp.get("channel")
    forced = (channel_setting or "auto").strip().lower()
    if not ch:
        notes.append("chưa gắn kênh — gắn ở lần mở đầu (R3)")
    elif forced in ("chrome", "chromium") and forced != ch:
        level = WARN
        notes.append(f"gắn kênh '{ch}' nhưng BROWSER_CHANNEL ép '{forced}'")
    else:
        notes.append(f"kênh {ch}")
    sc = fp.get("screen") or {}
    notes.append(f"màn hình {sc.get('width')}x{sc.get('height')}, {fp.get('timezone')}")
    return level, "; ".join(notes)


def check_proxy(a, info: dict | None) -> tuple[str, str]:
    """info: kết quả ipinfo vừa gọi; None = offline -> dùng lần kiểm trước trong fingerprint_json."""
    p = parse_proxy(a.proxy_url)
    if not p:
        return FAIL, "chưa có proxy — sẽ chạy bằng IP của máy"
    label = proxy_label(p)
    fp = a.fingerprint_json or {}
    if info is None:
        if not fp.get("proxy_checked_at"):
            return WARN, f"{label}: chưa kiểm tra lần nào (chạy không --offline)"
        return PASS if fp.get("country") == "VN" else WARN, (
            f"{label}: lần kiểm trước {_when(fp.get('proxy_checked_at'))} — IP {fp.get('proxy_ip')} ({fp.get('country')})")
    if not info.get("ok"):
        return FAIL, f"{label}: proxy chết — {info.get('error')}"
    where = ", ".join(x for x in (info.get("city"), info.get("country")) if x)
    msg = f"{label}: sống, IP {info.get('ip')} ({where}), {info.get('ms')}ms"
    if info.get("country") != "VN":
        return WARN, msg + " — IP nước ngoài, nên đổi sang proxy Việt Nam"
    return PASS, msg


def check_timezone(a, info: dict | None, now: datetime) -> tuple[str, str]:
    """Múi giờ / ngôn ngữ trong cấu hình khớp IP hiện tại (2.1 --apply); IP ra ngoài còn như lần ghi trước."""
    fp = a.fingerprint_json or {}
    if not is_profile(fp):
        return WARN, "chưa có cấu hình thiết bị"
    if info is None or not info.get("ok"):
        return (PASS, f"{fp.get('timezone')} (không kiểm lại IP)") if fp.get("proxy_checked_at") else \
            (WARN, "chưa đối chiếu với IP lần nào")
    want = planned_profile(a, info, now)
    notes = []
    if fp.get("timezone") != want["timezone"]:
        notes.append(f"múi giờ cấu hình {fp.get('timezone')}, IP ở {want['timezone']}")
    if fp.get("languages") != want["languages"]:
        notes.append(f"ngôn ngữ nên là {','.join(want['languages'])}")
    if fp.get("proxy_ip") and fp["proxy_ip"] != info.get("ip"):
        notes.append(f"IP ra ngoài đã đổi ({fp['proxy_ip']} -> {info.get('ip')}; proxy xoay?)")
    if notes:
        return WARN, "; ".join(notes) + " — chạy check_proxies.py --apply"
    return PASS, f"{fp.get('timezone')} khớp IP"


def check_ip_change(a, now: datetime) -> tuple[str, str]:
    """Plan 2.3: cùng proxy mà IP ra ngoài đã đổi (ghi từ check_proxies.py --apply) trong mấy ngày qua."""
    note = ip_change_note(a.fingerprint_json or {}, now)
    return (WARN, note + " — xem lại proxy / hỏi nơi bán") if note else (PASS, "IP ra ngoài không đổi")


def shared_ip_checks(accounts, infos: dict, now: datetime) -> dict:
    """{account_id: (level, chi tiết)} — acc dùng chung IP ra ngoài / chung proxy với acc khác (2.2)."""
    fresh = {a.id: planned_profile(a, infos[a.id], now) for a in accounts if (infos.get(a.id) or {}).get("ok")}
    out = {}
    for w in proxy_warnings(accounts, now, fps=fresh):
        if len(w["ids"]) < 2:
            continue                              # cảnh báo riêng từng acc đã nằm ở cột Proxy / Múi giờ
        lv = FAIL if w["level"] == "red" else WARN
        for i in w["ids"]:
            old = out.get(i)
            out[i] = (worst([lv, old[0]]), f"{old[1]}; {w['text']}") if old else (lv, w["text"])
    return out


# ------------------------------------------------------------------ gom lại
def account_report(accounts, *, online: bool = True, fetch=fetch_ipinfo, now: datetime | None = None,
                   channel_setting: str | None = None, all_accounts=None) -> list[dict]:
    """[{account, checks: {tên mục: (level, chi tiết)}, level}] theo thứ tự accounts.
    all_accounts: mọi acc (để bắt trùng IP với acc ngoài danh sách đang kiểm)."""
    now = now or datetime.now(timezone.utc)
    infos = {r["account"].id: r["info"] for r in check_many(accounts, fetch)} if online else {}
    pool = list(all_accounts) if all_accounts is not None else list(accounts)
    shared = shared_ip_checks(pool, infos, now)
    rows = []
    for a in accounts:
        info = infos.get(a.id) if online else None
        checks = {
            "Trạng thái": check_status(a, now),
            "Cookie": check_cookies(a, now),
            "Hồ sơ": check_profile_dir(a),
            "Thiết bị": check_device(a, channel_setting),
            "Proxy": check_proxy(a, info),
            "Múi giờ": check_timezone(a, info, now),
            "IP đã đổi": check_ip_change(a, now),
            "Trùng IP": shared.get(a.id, (PASS, "không trùng acc nào")),
        }
        rows.append({"account": a, "checks": checks, "level": worst(lv for lv, _ in checks.values())})
    return rows
