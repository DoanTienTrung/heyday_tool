"""
Đo "dấu vân tay" trình duyệt mà tool đưa cho Facebook (plan 1.1, 1.2) — KHÔNG ra mạng, KHÔNG mở Facebook thật.

Mở trình duyệt đúng như worker (app/browser/context.py: kênh, user agent, client hints, cấu hình thiết bị của acc),
nhưng mọi request bị chặn và trả về 1 trang trắng giả ở https://www.facebook.com/. Không nạp cookie, không dùng
proxy của acc, không ghi gì vào DB/file cookie.

    python scripts/check_fingerprint.py                    # 1 cấu hình mẫu
    python scripts/check_fingerprint.py --account-id 3     # cấu hình thiết bị của acc #3 (chỉ đọc)
    python scripts/check_fingerprint.py --all              # bảng cấu hình của mọi acc (không mở trình duyệt)
    python scripts/check_fingerprint.py --headed           # mở có giao diện (như open_acc_browser)
    python scripts/check_fingerprint.py --json             # in số đo dạng JSON

Acc chưa có cấu hình lưu trong DB: in bản sẽ được sinh (sinh tất định theo fb_uid nên y hệt bản acc nhận được
ở lần mở trình duyệt đầu tiên); script này không lưu.

In số đo rồi các dòng kiểm tra:
  FAIL = lỗi phải sửa      WARN = giới hạn đã biết / cần để ý      OK
Thoát mã 1 nếu có FAIL.
"""
import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="WARNING",
           filter=lambda r: "fp-check" not in r["message"])   # acc giả không có cookie: cảnh báo "không lưu cookie" là đúng ý

import app.browser.context as ctx
from app.browser.context import browser_context, ua_major
from app.browser.fingerprint import accept_language, is_profile, make_profile, real_os

FAKE_URL = "https://www.facebook.com/"
FAKE_HTML = "<!doctype html><html><head><title>fp</title></head><body>check_fingerprint</body></html>"
# trang giả xin thêm client hints như trang thật hay làm -> lần tải thứ 2 có header platform-version, full-version-list
ACCEPT_CH = "Sec-CH-UA-Platform-Version, Sec-CH-UA-Full-Version-List, Sec-CH-UA-Arch, Sec-CH-UA-Bitness, Sec-CH-UA-Model"
SAMPLE_UID = "mau-check-fingerprint"

PROBE_JS = """() => ({
  user_agent: navigator.userAgent,
  brands: navigator.userAgentData ? navigator.userAgentData.brands : null,
  ua_platform: navigator.userAgentData ? navigator.userAgentData.platform : null,
  navigator_platform: navigator.platform,
  plugins: navigator.plugins.length,
  webdriver: navigator.webdriver,
  screen: [screen.width, screen.height],
  avail: [screen.availWidth, screen.availHeight],
  inner: [innerWidth, innerHeight],
  outer: [outerWidth, outerHeight],
  dpr: devicePixelRatio,
  languages: navigator.languages,
  timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  cores: navigator.hardwareConcurrency,
  memory: navigator.deviceMemory,
})"""

WORKER_JS = """() => new Promise(resolve => {
  const src = `navigator.userAgentData.getHighEntropyValues(['platformVersion']).then(h =>
      postMessage({user_agent: navigator.userAgent, languages: navigator.languages, platformVersion: h.platformVersion}))`;
  const w = new Worker(URL.createObjectURL(new Blob([src])));
  w.onmessage = e => resolve(e.data);
  setTimeout(() => resolve(null), 3000);
})"""

HIGH_ENTROPY_JS = """() => navigator.userAgentData
  ? navigator.userAgentData.getHighEntropyValues(['fullVersionList', 'platformVersion', 'architecture', 'bitness'])
  : null"""

# 2 tên của cùng 1 múi giờ (Chrome trả tên cũ Asia/Saigon khi đặt Asia/Ho_Chi_Minh)
TZ_ALIASES = {"Asia/Saigon": "Asia/Ho_Chi_Minh"}
# userAgentData.platform -> chuỗi phải có trong user agent
UA_PLATFORM_TOKEN = {"Windows": "Windows NT", "Linux": "Linux", "macOS": "Mac OS X"}



def _brand(b: dict) -> str:
    return f"{b['brand']}/{b['version']}"          # hàm riêng: Python 3.11 không cho '' lồng trong f'...'

def profile_for(account=None) -> tuple[dict, str]:
    """(cấu hình, nguồn): bản đã lưu của acc, hoặc bản sẽ được sinh cho acc (tất định), hoặc bản mẫu."""
    if account is None:
        return make_profile(SAMPLE_UID), "mẫu"
    fp = getattr(account, "fingerprint_json", None) or {}
    if is_profile(fp):
        return dict(fp), "đã lưu trong DB"
    return make_profile(account.fb_uid), "chưa lưu — sẽ sinh y hệt ở lần mở trình duyệt đầu tiên"


def probe_account(account=None):
    """Acc giả mang cấu hình thiết bị của acc thật: không cookie, không proxy, không phải dòng DB.
    fb_uid giả -> browser_context không tìm thấy file cookie, không lưu được cookie, không ghi cấu hình vào DB."""
    prof, _ = profile_for(account)
    return SimpleNamespace(fb_uid="fp-check", cookies_json=None, cookies_saved_at=None,
                           fingerprint_json=prof, proxy_url=None)


async def measure(account=None, headless: bool = True) -> dict:
    acc = probe_account(account)
    headers: dict = {}

    async def fake(route):
        req = route.request
        if req.resource_type == "document":
            headers.clear()
            headers.update(req.headers)
        await route.fulfill(status=200, content_type="text/html", body=FAKE_HTML, headers={"Accept-CH": ACCEPT_CH})

    async with browser_context(acc, headless=headless) as (page, context):
        await context.route("**/*", fake)
        await page.goto(FAKE_URL)
        await page.goto(FAKE_URL + "?2")             # lần 2: trình duyệt đã nhận Accept-CH
        data = await page.evaluate(PROBE_JS)
        data["high_entropy"] = await page.evaluate(HIGH_ENTROPY_JS)
        data["worker"] = await page.evaluate(WORKER_JS)
        data["browser_version"] = context.browser.version if context.browser else None
    data["channel"] = ctx._working_channel                # kênh vừa mở (R3)
    data["headers"] = {k: v for k, v in headers.items()
                       if k in ("user-agent", "accept-language") or k.startswith("sec-ch-ua")}
    data["fingerprint_json"] = acc.fingerprint_json
    return data


def _brand_major(brands) -> str | None:
    for b in brands or []:
        if b.get("brand") in ("Google Chrome", "Chromium"):
            return str(b.get("version"))
    return None


def evaluate(m: dict) -> list[tuple[str, str, str]]:
    """Số đo -> [(OK|WARN|FAIL, tên, chi tiết)]. Hàm thuần, không mở trình duyệt."""
    out = []

    def add(level, name, detail=""):
        out.append((level, name, detail))

    ua = m.get("user_agent") or ""
    brands = m.get("brands") or []
    he = m.get("high_entropy") or {}
    hdr = m.get("headers") or {}
    brand_text = json.dumps(brands) + json.dumps(he.get("fullVersionList") or []) + hdr.get("sec-ch-ua", "")

    leaks = [where for where, s in (("user agent", ua), ("brands/sec-ch-ua", brand_text),
                                    ("header user-agent", hdr.get("user-agent", ""))) if "HeadlessChrome" in s]
    add("FAIL" if leaks else "OK", "Không còn HeadlessChrome", "còn ở: " + ", ".join(leaks) if leaks else "")

    plugins = m.get("plugins") or 0
    add("OK" if plugins > 0 else "FAIL", "plugins > 0", f"plugins = {plugins}")

    um, bm = ua_major(ua), _brand_major(brands)
    add("OK" if um and um == bm else "FAIL", "Phiên bản user agent = brands", f"user agent {um}, brands {bm}")

    add("FAIL" if m.get("webdriver") else "OK", "webdriver không bật", f"webdriver = {m.get('webdriver')}")

    plat = m.get("ua_platform")
    token = UA_PLATFORM_TOKEN.get(plat or "")
    hdr_plat = (hdr.get("sec-ch-ua-platform") or "").strip('"')
    ok_os = bool(token) and token in ua and (not hdr_plat or hdr_plat == plat)
    add("OK" if ok_os else "FAIL", "Hệ điều hành khớp nhau",
        f"user agent '{token or '?'}' · brands '{plat}' · header '{hdr_plat or '-'}'")

    # --- so với cấu hình thiết bị của acc
    fp = m.get("fingerprint_json") or {}
    vw, vh = m.get("inner") or [0, 0]
    want = (fp.get("width", 1366), fp.get("height", 768))
    add("OK" if (vw, vh) == want else "FAIL", "Cửa sổ = cấu hình", f"đo {vw}×{vh}, cần {want[0]}×{want[1]}")
    sw, sh = m.get("screen") or [0, 0]
    if isinstance(fp.get("screen"), dict):
        ws = (fp["screen"].get("width"), fp["screen"].get("height"))
        add("OK" if (sw, sh) == ws else "FAIL", "Màn hình = cấu hình", f"đo {sw}×{sh}, cần {ws[0]}×{ws[1]}")
    dpr, want_dpr = m.get("dpr") or 0, fp.get("device_scale_factor", 1)
    add("OK" if abs(dpr - want_dpr) < 0.01 else "FAIL", "Tỉ lệ điểm ảnh = cấu hình", f"đo {dpr}, cần {want_dpr}")
    tz = m.get("timezone")
    want_tz = fp.get("timezone", "Asia/Ho_Chi_Minh")
    add("OK" if TZ_ALIASES.get(tz, tz) == TZ_ALIASES.get(want_tz, want_tz) else "FAIL", "Múi giờ = cấu hình",
        f"đo {tz}, cần {want_tz}")
    langs = list(m.get("languages") or [])
    want_langs = fp.get("languages") or [fp.get("locale", "vi-VN")]
    add("OK" if langs == want_langs else "FAIL", "Ngôn ngữ = cấu hình", f"đo {langs}, cần {want_langs}")
    if "accept-language" in hdr:
        want_al = accept_language(want_langs)
        add("OK" if hdr["accept-language"] == want_al else "FAIL", "Header Accept-Language = cấu hình",
            f"đo '{hdr['accept-language']}', cần '{want_al}'")
    if fp.get("user_agent"):
        add("OK" if fp["user_agent"] == ua else "WARN", "User agent = fingerprint_json",
            "" if fp["user_agent"] == ua else "đã thay bằng user agent sinh từ phiên bản thật (lệch phiên bản)")
    if fp.get("os") and fp["os"] != real_os():
        add("WARN", "Hệ điều hành của cấu hình = máy này",
            f"cấu hình sinh trên {fp['os']}, máy này {real_os()} — Facebook có thể coi là máy mới")
    if fp.get("channel") and m.get("channel"):                 # R3: kênh gắn với acc = kênh mở được trên máy này
        add("OK" if fp["channel"] == m["channel"] else "WARN", "Kênh trình duyệt = cấu hình",
            f"cấu hình '{fp['channel']}', mở được '{m['channel']}'"
            + ("" if fp["channel"] == m["channel"] else " — Chrome/Chromium khác brands, Facebook có thể coi là máy mới"))

    # --- màn hình / cửa sổ hợp nhau (Windows: cửa sổ phóng to thò ra ngoài màn hình 8px mỗi bên -> cho phép +16)
    ow, oh = m.get("outer") or [0, 0]
    ok_win = vw <= sw and vh <= sh and ow <= sw + 16 and oh <= sh + 16
    add("OK" if ok_win else "FAIL", "Cửa sổ ≤ màn hình", f"trong {vw}×{vh}, ngoài {ow}×{oh}, màn hình {sw}×{sh}")

    # --- client hints đầy đủ
    pv = he.get("platformVersion")
    if pv is not None:
        # Windows/Mac: Chrome thật báo 3 số (vd '19.0.0'); Playwright tự đặt thì ra '10.0' -> lộ.
        # Linux (đo trong Docker 24/12, plan D.0): Chromium tự báo chuỗi rỗng -> rỗng là đúng.
        x_y_z = bool(re.fullmatch(r"\d+\.\d+\.\d+", pv))
        if m.get("ua_platform") == "Linux":
            ok_pv, why = x_y_z or pv == "", " (Chromium trên Linux báo rỗng)"
        else:
            ok_pv, why = x_y_z, " (Chrome thật báo 3 số)"
        add("OK" if ok_pv else "FAIL", "platformVersion đúng kiểu Chrome thật", f"'{pv}'" + ("" if ok_pv else why))
        hpv = (hdr.get("sec-ch-ua-platform-version") or "").strip('"')
        if hpv:
            add("OK" if hpv == pv else "FAIL", "Header platform-version = JS", f"header '{hpv}', JS '{pv}'")

    # --- Web Worker (giới hạn đã biết: Playwright tự đặt client hints cho worker, không sửa được qua API)
    wk = m.get("worker")
    if wk:
        ok_ua = wk.get("user_agent") == ua
        add("OK" if ok_ua else "FAIL", "Worker: user agent = trang", "" if ok_ua else f"worker '{wk.get('user_agent')}'")
        diff = []
        if list(wk.get("languages") or []) != langs:
            diff.append(f"ngôn ngữ {wk.get('languages')}")
        if pv is not None and wk.get("platformVersion") != pv:
            diff.append(f"platformVersion '{wk.get('platformVersion')}'")
        add("WARN" if diff else "OK", "Worker: ngôn ngữ, platformVersion = trang",
            ("worker: " + ", ".join(diff) + " (giới hạn đã biết)") if diff else "")
    return out


def report(m: dict, checks: list) -> str:
    he = m.get("high_entropy") or {}
    lines = [
        f"Trình duyệt      : {m.get('browser_version')}",
        f"User agent       : {m.get('user_agent')}",
        f"brands           : {', '.join(_brand(b) for b in m.get('brands') or [])}",
        f"fullVersionList  : {', '.join(_brand(b) for b in he.get('fullVersionList') or [])}",
        f"platform         : {m.get('ua_platform')} (navigator.platform {m.get('navigator_platform')}), "
        f"platformVersion {he.get('platformVersion')}, {he.get('architecture')}/{he.get('bitness')}",
    ]
    for k, v in sorted((m.get("headers") or {}).items()):
        lines.append(f"header {k:<10}: {v}")
    lines += [
        f"plugins          : {m.get('plugins')}    webdriver: {m.get('webdriver')}",
        f"màn hình         : {m.get('screen')} (avail {m.get('avail')}), cửa sổ trong {m.get('inner')}, "
        f"ngoài {m.get('outer')}, dpr {m.get('dpr')}",
        f"múi giờ / ngôn ngữ: {m.get('timezone')} / {m.get('languages')}",
        f"CPU / RAM        : {m.get('cores')} lõi / {m.get('memory')} GB",
        f"Web Worker       : {m.get('worker')}",
        f"cấu hình thiết bị: {m.get('fingerprint_json')}",
        "",
    ]
    for level, name, detail in checks:
        icon = {"OK": "✅", "WARN": "⚠️ ", "FAIL": "❌"}[level]
        lines.append(f"{icon} {level:<4} {name}" + (f" — {detail}" if detail else ""))
    n_fail = sum(1 for c in checks if c[0] == "FAIL")
    n_warn = sum(1 for c in checks if c[0] == "WARN")
    lines.append("")
    lines.append(f"Kết luận: {'ĐẠT' if not n_fail else 'KHÔNG ĐẠT'} — {n_fail} FAIL, {n_warn} WARN")
    return "\n".join(lines)


def load_account(account_id: int):
    from app.db.models import Account
    from app.db.session import SessionLocal
    db = SessionLocal()
    try:
        acc = db.get(Account, account_id)
        if not acc:
            return None
        return SimpleNamespace(id=acc.id, fb_uid=acc.fb_uid, status=acc.status,
                               fingerprint_json=dict(acc.fingerprint_json or {}))
    finally:
        db.close()


def profile_summary(prof: dict) -> str:
    sc = prof.get("screen") or {}
    return (f"màn hình {sc.get('width')}×{sc.get('height')} @{prof.get('device_scale_factor')} · "
            f"cửa sổ {prof.get('width')}×{prof.get('height')} · {','.join(prof.get('languages') or [])} · "
            f"{prof.get('timezone')} · {prof.get('os')}")


def list_all() -> int:
    """Bảng cấu hình của mọi acc — không mở trình duyệt, không ghi gì."""
    from app.db.models import Account
    from app.db.session import SessionLocal
    db = SessionLocal()
    try:
        accs = db.query(Account).order_by(Account.id).all()
        seen = {}
        for a in accs:
            prof, src = profile_for(a)
            key = profile_summary(prof)
            seen.setdefault(key, []).append(a.id)
            print(f"#{a.id:<3} {a.status:<10} {key}  [{'đã lưu' if src.startswith('đã') else 'chưa lưu'}]")
        print(f"\n{len(accs)} acc, {len(seen)} cấu hình khác nhau")
        for key, ids in seen.items():
            if len(ids) > 1:
                print(f"  trùng nhau: acc {', '.join('#' + str(i) for i in ids)}")
        return 0
    finally:
        db.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Đo dấu vân tay trình duyệt (không ra mạng)")
    ap.add_argument("--account-id", type=int, help="cấu hình thiết bị của acc này (chỉ đọc)")
    ap.add_argument("--all", action="store_true", help="bảng cấu hình của mọi acc (không mở trình duyệt)")
    ap.add_argument("--headed", action="store_true", help="mở có giao diện")
    ap.add_argument("--json", action="store_true", help="in số đo dạng JSON")
    args = ap.parse_args(argv)

    if args.all:
        return list_all()
    account = None
    if args.account_id is not None:
        account = load_account(args.account_id)
        if account is None:
            print(f"Không có acc #{args.account_id}")
            return 2
    _, src = profile_for(account)
    who = f"Acc #{account.id}" if account else "Cấu hình mẫu"
    print(f"{who} — cấu hình {src}; không cookie, không proxy, không ra mạng\n")

    m = asyncio.run(measure(account, headless=not args.headed))
    checks = evaluate(m)
    if args.json:
        print(json.dumps({"measure": m, "checks": checks}, ensure_ascii=False, indent=2))
    else:
        print(report(m, checks))
    return 1 if any(c[0] == "FAIL" for c in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
