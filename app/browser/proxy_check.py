"""
Kiểm tra proxy qua ipinfo.io + cấu hình thiết bị theo IP thoát (plan 2.1). Dùng chung cho
scripts/check_proxies.py và phần nhập acc mới (app/accounts_import.py, plan 4.1).
Gọi ipinfo.io qua proxy (không đụng Facebook). Không bao giờ in user/mật khẩu proxy.
"""
import time
from datetime import datetime
from urllib.parse import quote, urlsplit

IPINFO_URL = "https://ipinfo.io/json"
TIMEOUT_S = 15
VN_TZ = "Asia/Ho_Chi_Minh"
TZ_ALIASES = {"Asia/Saigon": VN_TZ}
IP_HISTORY_MAX = 10                      # plan 2.3: giữ tối đa 10 lần đổi IP ra ngoài trong fingerprint_json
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


def check_many(accounts: list, fetch=fetch_ipinfo) -> list[dict]:
    """[{account, proxy (nhãn, không mật khẩu), info}] — mỗi acc 1 dòng; proxy dùng chung chỉ gọi ipinfo 1 lần.
    Dùng chung cho check_proxies.py (2.1) và check_accounts.py (R9)."""
    from app.browser.proxy_audit import parse_proxy, proxy_label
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


# ------------------------------------------------------------------ cấu hình thiết bị theo IP
def languages_for(current: list[str], country: str | None) -> list[str]:
    langs = list(current or ["vi-VN", "vi"])
    if not country or country == "VN":
        return langs
    for lang in COUNTRY_LANGS.get(country, ["en-US", "en"]):
        if lang not in langs:
            langs.append(lang)
    return langs


def planned_profile(account, info: dict, now: datetime, track_change: bool = True) -> dict:
    """fingerprint_json mới cho acc theo kết quả ipinfo (proxy sống).

    Plan 2.3: IP ra ngoài khác lần ghi trước -> ghi IP cũ (proxy_ip_prev), giờ phát hiện
    (proxy_ip_changed_at) và danh sách các lần đổi (proxy_ip_history, giữ tối đa IP_HISTORY_MAX)
    để proxy_audit cảnh báo "profile bị đổi IP" (proxy tĩnh bị nhà mạng reset / DNS của proxy domain đổi).
    track_change=False: đổi proxy có chủ đích (4.3) — không tính là cùng proxy bị đổi IP, bỏ cảnh báo cũ.
    """
    from app.browser.fingerprint import is_profile, make_profile
    fp = account.fingerprint_json if is_profile(account.fingerprint_json) else make_profile(account.fb_uid)
    country = info.get("country")
    tz = VN_TZ if country == "VN" else (TZ_ALIASES.get(info.get("timezone"), info.get("timezone")) or fp.get("timezone"))
    langs = languages_for(fp.get("languages") or [fp.get("locale", "vi-VN")], country)
    at, ip, old_ip = now.isoformat(timespec="seconds"), info.get("ip"), fp.get("proxy_ip")
    out = {**fp, "timezone": tz, "languages": langs, "locale": langs[0],
           "proxy_ip": ip, "country": country, "proxy_checked_at": at}
    if not track_change:
        out.pop("proxy_ip_prev", None)
        out.pop("proxy_ip_changed_at", None)
    elif old_ip and ip and old_ip != ip:
        out["proxy_ip_prev"] = old_ip
        out["proxy_ip_changed_at"] = at
        out["proxy_ip_history"] = [*(fp.get("proxy_ip_history") or []), {"from": old_ip, "to": ip, "at": at}][-IP_HISTORY_MAX:]
    return out
