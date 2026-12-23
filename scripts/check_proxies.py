"""
Kiểm tra proxy của từng acc qua https://ipinfo.io/json (plan 2.1) — đi qua CHÍNH proxy đó, KHÔNG vào Facebook.

    python scripts/check_proxies.py                   # mọi acc có proxy: chỉ in, không ghi gì
    python scripts/check_proxies.py --status active   # chỉ acc đang active
    python scripts/check_proxies.py --account-id 12   # 1 acc
    python scripts/check_proxies.py --apply           # ghi múi giờ + ngôn ngữ + IP/nước vào fingerprint_json

In mỗi acc: proxy (host:port, KHÔNG in user/mật khẩu), sống/chết, IP ra ngoài, nước, thành phố, nhà mạng, múi giờ,
và cấu hình thiết bị sẽ đổi thế nào. Nhiều acc dùng chung 1 proxy thì chỉ gọi ipinfo 1 lần.

--apply (chỉ với proxy sống):
  - timezone = múi giờ của IP (IP Việt Nam -> Asia/Ho_Chi_Minh). Lý do: IP nước ngoài + giờ Việt Nam là mâu thuẫn
    Facebook đọc được ngay (đo 23/12: 4 acc IP Việt Nam đều sống, acc chết đều đi IP nước ngoài).
  - ngôn ngữ: GIỮ tiếng Việt đứng đầu (acc là người Việt, viết tiếng Việt), thêm tiếng của nước có IP nếu chưa có
    — như người Việt ở nước ngoài.
  - lưu thêm proxy_ip, country, proxy_checked_at (bước 2.2 dùng để cảnh báo 2 acc chung IP / IP nước ngoài).
Cuối cùng in cảnh báo (app/browser/proxy_audit.py, cũng hiện ở tab Cài đặt của dashboard).
  Acc chưa có cấu hình thiết bị (plan 1.2) thì sinh luôn rồi chỉnh.
Proxy chết thì không đổi gì, chỉ báo.
"""
import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="WARNING")

from app.browser.proxy_audit import parse_proxy, proxy_label, proxy_warnings   # noqa: E402  (dùng chung với dashboard)

IPINFO_URL = "https://ipinfo.io/json"
TIMEOUT_S = 15
VN_TZ = "Asia/Ho_Chi_Minh"
TZ_ALIASES = {"Asia/Saigon": VN_TZ}
# nước -> ngôn ngữ thêm vào sau tiếng Việt
COUNTRY_LANGS = {
    "US": ["en-US", "en"], "CA": ["en-US", "en"], "GB": ["en-GB", "en"], "AU": ["en-AU", "en"],
    "SG": ["en-US", "en"], "IN": ["en-US", "en"], "IE": ["en-GB", "en"], "NZ": ["en-AU", "en"],
    "DE": ["de"], "FR": ["fr"], "NL": ["nl"], "JP": ["ja"], "KR": ["ko"], "TW": ["zh-TW"], "HK": ["zh-HK"],
    "TH": ["th"], "ES": ["es"], "IT": ["it"], "PL": ["pl"], "RU": ["ru"], "BR": ["pt-BR"],
}


# ------------------------------------------------------------------ proxy
def proxy_key(p: dict) -> tuple:
    return (p.get("server"), p.get("username"), p.get("password"))


def proxy_url_for_httpx(p: dict) -> str:
    server = p["server"] if "://" in p["server"] else "http://" + p["server"]
    u = urlsplit(server)
    auth = ""
    if p.get("username"):
        auth = quote(str(p["username"]), safe="") + ":" + quote(str(p.get("password") or ""), safe="") + "@"
    return f"{u.scheme}://{auth}{u.hostname}:{u.port}" if u.port else f"{u.scheme}://{auth}{u.hostname}"


def mask(text: str, p: dict | None) -> str:
    """Xoá user/mật khẩu proxy khỏi chuỗi lỗi (httpx có thể in nguyên URL proxy)."""
    text = str(text)
    for secret in ((p or {}).get("password"), (p or {}).get("username")):
        if secret:
            text = text.replace(str(secret), "***").replace(quote(str(secret), safe=""), "***")
    return text


def fetch_ipinfo(p: dict, timeout: float = TIMEOUT_S) -> dict:
    """Gọi ipinfo qua proxy. {'ok': True, ip, country, city, region, org, timezone, ms} | {'ok': False, 'error'}."""
    import httpx
    t0 = time.monotonic()
    try:
        with httpx.Client(proxy=proxy_url_for_httpx(p), timeout=timeout, headers={"Accept": "application/json"}) as c:
            r = c.get(IPINFO_URL)
        ms = int((time.monotonic() - t0) * 1000)
        if r.status_code != 200:
            return {"ok": False, "error": f"ipinfo trả HTTP {r.status_code}", "ms": ms}
        d = r.json()
        return {"ok": True, "ms": ms, **{k: d.get(k) for k in ("ip", "country", "region", "city", "org", "timezone")}}
    except Exception as e:
        first = (str(e).splitlines() or [""])[0][:160]
        return {"ok": False, "error": mask(f"{type(e).__name__}: {first}", p),
                "ms": int((time.monotonic() - t0) * 1000)}


# ------------------------------------------------------------------ cấu hình thiết bị theo IP
def languages_for(current: list[str], country: str | None) -> list[str]:
    langs = list(current or ["vi-VN", "vi"])
    if not country or country == "VN":
        return langs
    for lang in COUNTRY_LANGS.get(country, ["en-US", "en"]):
        if lang not in langs:
            langs.append(lang)
    return langs


def planned_profile(account, info: dict, now: datetime) -> dict:
    """fingerprint_json mới cho acc theo kết quả ipinfo (proxy sống)."""
    from app.browser.fingerprint import is_profile, make_profile
    fp = account.fingerprint_json if is_profile(account.fingerprint_json) else make_profile(account.fb_uid)
    country = info.get("country")
    tz = VN_TZ if country == "VN" else (TZ_ALIASES.get(info.get("timezone"), info.get("timezone")) or fp.get("timezone"))
    langs = languages_for(fp.get("languages") or [fp.get("locale", "vi-VN")], country)
    return {**fp, "timezone": tz, "languages": langs, "locale": langs[0],
            "proxy_ip": info.get("ip"), "country": country, "proxy_checked_at": now.isoformat(timespec="seconds")}


def describe_change(old: dict | None, new: dict, generated: bool = False) -> str:
    """old = cấu hình hiện có (hoặc bản vừa sinh nếu acc chưa có — generated=True)."""
    parts = ["sinh cấu hình thiết bị"] if generated else []
    old = old or {}
    if old.get("timezone", VN_TZ) != new["timezone"]:
        parts.append(f"múi giờ {old.get('timezone', VN_TZ)} → {new['timezone']}")
    if (old.get("languages") or []) != new["languages"] and old.get("languages"):
        added = [x for x in new["languages"] if x not in old["languages"]]
        parts.append(f"thêm ngôn ngữ {','.join(added)}" if added else f"ngôn ngữ → {','.join(new['languages'])}")
    return "; ".join(parts) or "không đổi cấu hình"


# ------------------------------------------------------------------ chạy
def check_accounts(accounts: list, fetch=fetch_ipinfo) -> list[dict]:
    """Mỗi acc 1 dòng kết quả; proxy dùng chung chỉ gọi 1 lần."""
    cache: dict = {}
    rows = []
    for a in accounts:
        p = parse_proxy(a.proxy_url)
        if not p:
            rows.append({"account": a, "proxy": "-", "info": {"ok": False, "error": "acc chưa có proxy"}})
            continue
        key = proxy_key(p)
        if key not in cache:
            cache[key] = fetch(p)
            if not cache[key].get("ok") and "HTTP" not in str(cache[key].get("error")):
                cache[key] = fetch(p)            # lỗi mạng (hết giờ chờ, rớt kết nối): thử lại 1 lần cho chắc
        rows.append({"account": a, "proxy": proxy_label(p), "info": cache[key]})
    return rows


def report_line(row: dict, change: str | None) -> str:
    a, info = row["account"], row["info"]
    head = f"#{a.id:<3} {a.status:<10} {row['proxy']:<22}"
    if not info.get("ok"):
        return f"{head} ❌ CHẾT  {info.get('error')}"
    flag = "🇻🇳" if info.get("country") == "VN" else "🌐"
    loc = ", ".join(x for x in (info.get("city"), info.get("country")) if x)
    return (f"{head} ✅ {info.get('ip'):<15} {flag} {loc:<22} {info.get('timezone') or '-':<20} "
            f"{(info.get('org') or '')[:28]:<28} {info.get('ms')}ms" + (f"\n      → {change}" if change else ""))


def main(argv=None, fetch=None) -> int:
    from app.db.models import Account
    from app.db.session import SessionLocal

    ap = argparse.ArgumentParser(description="Kiểm tra proxy của acc qua ipinfo.io (không vào Facebook)")
    ap.add_argument("--account-id", type=int)
    ap.add_argument("--status", help="chỉ acc có trạng thái này (vd active)")
    ap.add_argument("--apply", action="store_true", help="ghi múi giờ/ngôn ngữ/IP vào fingerprint_json")
    args = ap.parse_args(argv)

    db = SessionLocal()
    try:
        q = db.query(Account).order_by(Account.id)
        if args.account_id is not None:
            q = q.filter(Account.id == args.account_id)
        if args.status:
            q = q.filter(Account.status == args.status)
        accounts = q.all()
        if not accounts:
            print("Không có acc nào khớp.")
            return 2

        rows = check_accounts(accounts, fetch or fetch_ipinfo)
        now = datetime.now(timezone.utc)
        n_dead = n_changed = 0
        for row in rows:
            a, info = row["account"], row["info"]
            change = None
            if info.get("ok"):
                new = planned_profile(a, info, now)
                from app.browser.fingerprint import is_profile, make_profile
                generated = not is_profile(a.fingerprint_json)
                change = describe_change(make_profile(a.fb_uid) if generated else a.fingerprint_json, new, generated)
                if args.apply:
                    a.fingerprint_json = new
                    n_changed += 1
            else:
                n_dead += 1
            print(report_line(row, change))

        alive = len(rows) - n_dead
        print(f"\n{len(rows)} acc: {alive} proxy sống, {n_dead} chết / chưa có proxy")

        # cảnh báo (plan 2.2) theo kết quả vừa kiểm tra; so trên MỌI acc để bắt trùng IP với acc ngoài danh sách
        fresh = {r["account"].id: planned_profile(r["account"], r["info"], now) for r in rows if r["info"].get("ok")}
        warns = proxy_warnings(db.query(Account).order_by(Account.id).all(), now, fps=fresh)
        icons = {"red": "🔴", "yellow": "🟡", "grey": "⚪"}
        print("\nCảnh báo:" if warns else "\nKhông có cảnh báo proxy.")
        for w in warns:
            print(f"  {icons[w['level']]} {w['text']}")
        if args.apply:
            db.commit()
            print(f"Đã ghi fingerprint_json cho {n_changed} acc (proxy sống).")
        else:
            db.rollback()
            print("Chạy thử: chưa ghi gì. Thêm --apply để ghi múi giờ/ngôn ngữ/IP vào fingerprint_json.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
