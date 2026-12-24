"""
Mở 1 browser context gắn với 1 account (cookies + fingerprint + proxy).
Tự động lưu lại cookies mới sau khi dùng xong — vào CẢ file sessions/cookies_<uid>.json LẪN accounts.cookies_json.

Nạp cookie (pick_cookies): lấy bản MỚI HƠN giữa DB (accounts.cookies_json, mốc accounts.cookies_saved_at)
và file (mốc = giờ sửa file), ưu tiên bản còn đăng nhập. Lý do (plan 0.2): mỗi lần lưu đều ghi file trước rồi
mới ghi DB; ghi DB có thể hụt (dòng acc đang bị khoá) -> file mới hơn DB. Trước 23/12 DB luôn thắng nên tool
nạp lại cookie cũ (đo 23/12: 3 acc có xs trong file khác DB). DB chưa có mốc (dữ liệu cũ) = coi là cũ hơn file.
Chọn được file mới hơn thì thử chép luôn vào DB.
Chỉ lưu khi cookie còn đăng nhập đúng acc (c_user == uid, có xs): phiên bị đăng xuất / checkpoint
không được ghi đè lên cookie tốt đang có.

Mở trình duyệt (plan 1.1, đo 23/12): chế độ ẩn mặc định của Playwright lộ chữ "HeadlessChrome" ở user agent,
header sec-ch-ua và navigator.userAgentData.brands, plugins = 0. Đặt user_agent thôi KHÔNG đủ (brands vẫn
HeadlessChrome). Phải mở bằng kênh "chrome" (Chrome cài trên máy) hoặc "chromium" (ẩn kiểu mới) -> brands sạch,
plugins = 5; rồi đặt user agent Chrome thường sinh từ đúng browser.version -> hết chữ HeadlessChrome ở user agent,
và số phiên bản lớn của user agent khớp brands. Đo bằng scripts/check_fingerprint.py.
"""
import asyncio
import json
import os
import platform
import re
import socket
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from contextlib import asynccontextmanager
from playwright.async_api import async_playwright
from loguru import logger
from sqlalchemy import text
from sqlalchemy.orm.attributes import set_committed_value

from app.browser import session_gate, warmup
from app.redact import register_cookies, register_proxy
from app.browser.fingerprint import accept_language, ensure_profile, remember_channel

SESSIONS_DIR = Path("sessions")
SESSIONS_DIR.mkdir(exist_ok=True, parents=True)


def cookie_path(fb_uid: str) -> Path:
    return SESSIONS_DIR / f"cookies_{fb_uid}.json"


def load_cookies(fb_uid: str) -> list | None:
    p = cookie_path(fb_uid)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning(f"load_cookies failed for {fb_uid}: {e}")
        return None


def cookies_logged_in(fb_uid: str, cookies: list | None) -> str | None:
    """None = cookie còn đăng nhập đúng acc; ngược lại trả lý do không dùng được."""
    if not cookies:
        return "không có cookie"
    by_name = {c.get("name"): c.get("value") for c in cookies if isinstance(c, dict)}
    if not by_name.get("c_user"):
        return "thiếu c_user (đã bị đăng xuất?)"
    if str(by_name["c_user"]) != str(fb_uid):
        return f"c_user={by_name['c_user']} không phải acc {fb_uid}"
    if not by_name.get("xs"):
        return "thiếu xs (phiên đăng nhập hỏng)"
    return None


DB_LOCK_TIMEOUT = "3s"
DB_SAVE_ATTEMPTS = 3
DB_RETRY_WAIT_S = 1.0


def save_cookies_db(fb_uid: str, cookies: list, attempts: int = DB_SAVE_ATTEMPTS,
                    saved_at: datetime | None = None) -> bool:
    """Ghi cookies + mốc cookies_saved_at vào DB bằng phiên DB riêng.
    Dòng acc đang bị khoá (lock_timeout 3s) thì thử lại tối đa `attempts` lần; vẫn hụt thì bỏ qua — file đã lưu
    và mới hơn, lần nạp sau pick_cookies sẽ chọn file. Không treo lâu (~11 giây là tối đa)."""
    from app.db.session import SessionLocal     # import muộn: module này còn được dùng ở nơi không có DB
    saved_at = saved_at or datetime.now(timezone.utc)
    for i in range(1, attempts + 1):
        db = SessionLocal()
        try:
            db.execute(text(f"SET LOCAL lock_timeout = '{DB_LOCK_TIMEOUT}'"))
            n = db.execute(text("UPDATE accounts SET cookies_json = CAST(:c AS json), cookies_saved_at = :t "
                                "WHERE fb_uid = :u"),
                           {"c": json.dumps(cookies, ensure_ascii=False), "t": saved_at, "u": str(fb_uid)}).rowcount
            db.commit()
            if not n:
                logger.warning(f"save_cookies_db: không có acc {fb_uid} trong DB — chỉ lưu file")
            return bool(n)
        except Exception as e:
            db.rollback()
            msg = f"{type(e).__name__}: {str(e)[:120]}"
            if i < attempts:
                logger.info(f"save_cookies_db {fb_uid} lần {i}/{attempts} hụt ({msg}) — thử lại")
                time.sleep(DB_RETRY_WAIT_S)
            else:
                logger.warning(f"save_cookies_db {fb_uid} hụt {attempts} lần, chỉ lưu file "
                               f"(lần mở sau sẽ nạp file vì mới hơn): {msg}")
        finally:
            db.close()
    return False


def write_atomic(p: Path, text: str) -> None:
    """R6: ghi file nguyên tử — ghi file tạm cùng thư mục rồi os.replace đè lên. Mất điện / lỗi giữa chừng thì
    file cũ còn nguyên; 2 tiến trình cùng ghi thì file là bản của 1 trong 2, không bao giờ nửa nọ nửa kia."""
    tmp = p.with_name(f".{p.name}.{uuid.uuid4().hex[:8]}.tmp")      # bắt đầu bằng '.', đuôi .tmp: không lẫn cookie
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)                                  # lỗi giữa chừng: không để rác


def save_cookies(fb_uid: str, cookies: list, to_db: bool = True) -> bool:
    """Lưu cookie vào file + DB. Cookie không còn đăng nhập đúng acc thì KHÔNG ghi gì, trả False."""
    register_cookies(cookies)                     # cookie mới FB vừa xoay vòng cũng phải che
    if reason := cookies_logged_in(fb_uid, cookies):
        logger.warning(f"Không lưu cookie acc {fb_uid}: {reason} — giữ cookie cũ")
        return False
    p = cookie_path(fb_uid)
    write_atomic(p, json.dumps(cookies, ensure_ascii=False))
    if to_db:
        # cùng 1 mốc với file: DB và file ghi cùng lúc thì bằng nhau, pick_cookies ưu tiên DB
        save_cookies_db(fb_uid, cookies, saved_at=_file_time(p))
    return True


def _file_time(p: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
    except OSError:
        return None


_OLDEST = datetime.min.replace(tzinfo=timezone.utc)


def pick_cookies(account) -> tuple[list | None, str]:
    """(cookie dùng để mở trình duyệt, nguồn 'db' | 'file' | 'none'). Lấy bản mới hơn, ưu tiên bản còn đăng nhập;
    bằng nhau thì lấy DB. File mới hơn DB thì thử chép vào DB (1 lần, không chờ lâu)."""
    uid = account.fb_uid
    db_c = getattr(account, "cookies_json", None)
    db_t = getattr(account, "cookies_saved_at", None)
    f_c = load_cookies(uid)
    f_t = _file_time(cookie_path(uid)) if f_c else None
    cands = [(c, t or _OLDEST, prio, src) for c, t, prio, src in ((db_c, db_t, 1, "db"), (f_c, f_t, 0, "file")) if c]
    if not cands:
        return None, "none"
    good = [x for x in cands if cookies_logged_in(uid, x[0]) is None]
    cookies, t, _, src = max(good or cands, key=lambda x: (x[1], x[2]))
    if src == "file" and db_c is not None and cookies != db_c:
        logger.info(f"Cookie acc {uid}: file mới hơn DB — dùng file, chép vào DB")
        if cookies_logged_in(uid, cookies) is None and save_cookies_db(uid, cookies, attempts=1, saved_at=t):
            try:
                set_committed_value(account, "cookies_json", cookies)
                set_committed_value(account, "cookies_saved_at", t)
            except Exception:
                pass
    return cookies, src


def _parse_proxy(proxy_url: str | None) -> dict | None:
    """
    proxy_url trong DB là JSON string: {"server": "http://host:port", "username": "...", "password": "..."}
    Trả về dict Playwright chấp nhận.
    """
    if not proxy_url:
        return None
    try:
        return json.loads(proxy_url)
    except (json.JSONDecodeError, TypeError):
        # fallback: coi như URL đơn giản
        return {"server": proxy_url}


LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-sandbox",
    "--disable-dev-shm-usage",
]

# phần hệ điều hành trong user agent Chrome bản rút gọn (Chrome luôn báo đúng các chuỗi cố định này)
UA_OS = {
    "Windows": "Windows NT 10.0; Win64; x64",
    "Linux": "X11; Linux x86_64",
    "Darwin": "Macintosh; Intel Mac OS X 10_15_7",
}

_working_channel: str | None = None      # kênh đã mở được trong tiến trình này (khỏi thử lại "chrome" mỗi lần)
_missing_channels: set[str] = set()      # kênh không có trên máy này (R3: acc gắn kênh đó khỏi thử lại mỗi lần)


def user_agent_for(version: str, system: str | None = None) -> str:
    """User agent Chrome thường (không 'HeadlessChrome') đúng số phiên bản lớn của trình duyệt đang chạy.
    Chrome thật chỉ báo số lớn: Chrome/160.0.0.0."""
    major = str(version).split(".")[0]
    os_part = UA_OS.get(system or platform.system(), UA_OS["Windows"])
    return f"Mozilla/5.0 ({os_part}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"


def ua_major(user_agent: str | None) -> str | None:
    """'...Chrome/160.0.0.0...' -> '160' (cả HeadlessChrome/160...)."""
    m = re.search(r"Chrome/(\d+)", user_agent or "")
    return m.group(1) if m else None


def channel_order(setting: str | None) -> list[str]:
    """BROWSER_CHANNEL -> các kênh thử lần lượt."""
    s = (setting or "auto").strip().lower()
    if s in ("chrome", "chromium"):
        return [s]
    if s != "auto":
        logger.warning(f"BROWSER_CHANNEL='{setting}' không hợp lệ (auto|chrome|chromium) -> dùng auto")
    return ["chrome", "chromium"]


def _not_installed(first_line: str) -> bool:
    return "is not found" in first_line or "not installed" in first_line.lower()


def channels_to_try(prefer: str | None = None) -> list[str]:
    """Thứ tự kênh cho 1 lần mở. R3: acc đã gắn kênh (fingerprint_json['channel']) -> thử kênh đó trước, để acc
    không đổi 'máy' giữa các lần mở (Chrome và Chromium khác brands). Chưa gắn -> kênh đã mở được trong tiến trình
    này, hoặc theo BROWSER_CHANNEL. BROWSER_CHANNEL ép 1 kênh thì luôn theo cài đặt. Bỏ kênh đã biết không có."""
    from app.config import get_settings
    allowed = channel_order(get_settings().BROWSER_CHANNEL)
    if prefer in allowed:
        order = [prefer] + [c for c in allowed if c != prefer]
    else:
        order = [_working_channel] if _working_channel else allowed
    return [c for c in order if c not in _missing_channels] or order


async def launch_browser(p, headless: bool = True, proxy: dict | None = None, prefer: str | None = None,
                         opened: dict | None = None):
    """Mở trình duyệt theo BROWSER_CHANNEL: auto = thử Chrome cài trên máy, không có thì Chromium.
    Nhớ kênh mở được cho các lần sau trong cùng tiến trình. prefer: kênh acc đã gắn (R3); opened['channel']: kênh
    thực tế đã mở."""
    global _working_channel
    last_err = None
    for ch in channels_to_try(prefer):
        try:
            browser = await p.chromium.launch(channel=ch, headless=headless, proxy=proxy, args=LAUNCH_ARGS)
        except Exception as e:
            last_err = e
            first_line = (str(e).splitlines() or [""])[0][:150]       # tách ra: Python 3.11 không cho "" lồng trong f"..."
            logger.warning(f"Không mở được trình duyệt kênh '{ch}': {type(e).__name__}: {first_line}")
            if _not_installed(first_line):
                _missing_channels.add(ch)
            continue
        if _working_channel != ch:
            logger.info(f"Trình duyệt: kênh '{ch}', phiên bản {browser.version}")
        _working_channel = ch
        if opened is not None:
            opened["channel"] = ch
        return browser
    raise last_err


def context_user_agent(fp: dict, browser_version: str) -> str:
    """User agent cho context: của fingerprint_json nếu có và khớp phiên bản trình duyệt, không thì tự sinh.
    Lệch số phiên bản lớn với brands (do Chrome tự cập nhật) là dấu hiệu giả -> bỏ, sinh lại."""
    ua = (fp or {}).get("user_agent")
    major = str(browser_version).split(".")[0]
    if ua and "HeadlessChrome" not in ua and ua_major(ua) == major:
        return ua
    if ua:
        logger.warning(f"user_agent trong fingerprint_json (Chrome/{ua_major(ua)}) lệch trình duyệt {major} "
                       f"hoặc có HeadlessChrome -> dùng user agent sinh từ phiên bản thật")
    return user_agent_for(browser_version)


_real_meta: dict[str, dict | None] = {}     # phiên bản trình duyệt -> client hints thật của máy (đo 1 lần / tiến trình)
PROBE_URL = "https://probe.invalid/"


async def real_ua_metadata(browser) -> dict | None:
    """Client hints THẬT của trình duyệt trên máy này (brands, fullVersionList, platformVersion, kiến trúc...).
    Đo 1 lần mỗi phiên bản trong 1 tiến trình, bằng 1 context tạm không đặt user agent, trang giả (không ra mạng).
    Lý do (đo 23/12): đặt user_agent trong Playwright làm platformVersion thành '10.0' (Chrome thật báo 3 số,
    vd '19.0.0' trên Windows 11) — phải đặt lại client hints bằng số thật."""
    key = browser.version
    if key in _real_meta:
        return _real_meta[key]
    meta = None
    ctx = None
    try:
        ctx = await browser.new_context()
        await ctx.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html", body="<html></html>"))
        pg = await ctx.new_page()
        await pg.goto(PROBE_URL)
        he = await pg.evaluate("() => navigator.userAgentData && navigator.userAgentData.getHighEntropyValues("
                               "['platformVersion','architecture','bitness','fullVersionList','model','wow64'])")
        if he and not any("Headless" in b.get("brand", "") for b in he.get("brands", [])):
            meta = {k: he.get(k) for k in ("brands", "fullVersionList", "platform", "platformVersion",
                                           "architecture", "model", "bitness", "wow64")}
            meta["mobile"] = False
    except Exception as e:
        logger.warning(f"Không đo được client hints thật ({type(e).__name__}) — để Playwright tự đặt")
    finally:
        if ctx:
            try:
                await ctx.close()
            except Exception:
                pass
    _real_meta[key] = meta
    return meta


async def apply_ua_override(context, page, ua: str, langs: list[str], meta: dict | None):
    """Đặt user agent + client hints thật + danh sách ngôn ngữ cho 1 tab (giữ phiên CDP mở: đóng là mất).
    Giới hạn đã biết: Web Worker trong trang vẫn theo giá trị Playwright (platformVersion '10.0', ngôn ngữ 1 thứ)."""
    if not meta or page.is_closed():
        return
    try:
        cdp = await context.new_cdp_session(page)
        await cdp.send("Emulation.setUserAgentOverride",
                       {"userAgent": ua, "acceptLanguage": ",".join(langs), "userAgentMetadata": meta})
    except Exception as e:
        logger.debug(f"Không đặt được client hints cho tab: {type(e).__name__}: {str(e)[:100]}")


# ------------------------------------------------------------------ hồ sơ trình duyệt trên đĩa (plan 1.3)
PROFILE_ARGS = ["--disk-cache-size=104857600"]        # bộ nhớ đệm tối đa 100MB / acc
STAMP_NAME = "heyday_cookies_saved_at.txt"             # mốc lần cuối cookie của hồ sơ được chép ra file + DB
_channel_version: dict[str, str] = {}                  # kênh -> phiên bản đã thấy trong tiến trình này


def profiles_dir() -> Path:
    return SESSIONS_DIR / "profiles"


def profile_dir(fb_uid: str) -> Path:
    return profiles_dir() / str(fb_uid)


def _read_stamp(d: Path) -> datetime | None:
    try:
        return datetime.fromisoformat((d / STAMP_NAME).read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _write_stamp(d: Path, t: datetime | None):
    if t is None:
        return
    try:
        write_atomic(d / STAMP_NAME, t.isoformat())
    except Exception as e:
        logger.debug(f"Ghi mốc hồ sơ {d.name}: {type(e).__name__}")


def _last_version(d: Path) -> str | None:
    """Phiên bản Chrome mở hồ sơ lần trước (Chrome tự ghi file 'Last Version')."""
    try:
        return (d / "Last Version").read_text(encoding="utf-8").strip() or None
    except Exception:
        return None


def use_profile_for(account) -> bool:
    """Chỉ acc thật (dòng DB) mới có hồ sơ trên đĩa; acc giả (vd check_fingerprint) mở phiên tạm.
    Tắt hẳn bằng BROWSER_PROFILES=false."""
    from app.config import get_settings
    return bool(getattr(get_settings(), "BROWSER_PROFILES", True)) and hasattr(account, "_sa_instance_state")


def context_options(fp: dict, version: str) -> dict:
    """Tham số context (chung cho phiên tạm và hồ sơ trên đĩa) từ cấu hình thiết bị + phiên bản trình duyệt."""
    langs = fp.get("languages") or [fp.get("locale", "vi-VN")]
    return dict(
        viewport={"width": fp.get("width", 1366), "height": fp.get("height", 768)},
        screen=fp.get("screen") or {"width": fp.get("width", 1366), "height": fp.get("height", 768)},
        device_scale_factor=fp.get("device_scale_factor", 1),
        user_agent=context_user_agent(fp, version),
        locale=langs[0],
        timezone_id=fp.get("timezone", "Asia/Ho_Chi_Minh"),
        extra_http_headers={"Accept-Language": accept_language(langs)},
    )


async def launch_profile(p, user_data_dir: Path, fp: dict, headless: bool = True, proxy: dict | None = None,
                         opened: dict | None = None):
    """Mở hồ sơ trên đĩa (launch_persistent_context) theo BROWSER_CHANNEL; kênh acc đã gắn (fp['channel']) thử
    trước (R3); opened['channel']: kênh thực tế đã mở.
    User agent phải đặt lúc mở mà phải đúng phiên bản -> đoán (phiên bản đã thấy / file 'Last Version'),
    mở xong đối chiếu phiên bản thật; lệch (Chrome vừa tự cập nhật, hồ sơ mới) thì đóng, mở lại cho đúng.
    Hồ sơ đang bị tiến trình khác mở -> Chrome thoát ngay -> văng lỗi (nơi gọi xem profile_lock_holder)."""
    global _working_channel
    user_data_dir.mkdir(parents=True, exist_ok=True)
    last_err = None
    for ch in channels_to_try((fp or {}).get("channel")):
        guess = _channel_version.get(ch) or _last_version(user_data_dir) or "0"
        kw = dict(channel=ch, headless=headless, proxy=proxy, args=LAUNCH_ARGS + PROFILE_ARGS)
        try:
            context = await p.chromium.launch_persistent_context(str(user_data_dir), **kw, **context_options(fp, guess))
        except Exception as e:
            last_err = e
            first = (str(e).splitlines() or [""])[0][:150]
            if _not_installed(first):
                logger.warning(f"Không có trình duyệt kênh '{ch}': {first}")
                _missing_channels.add(ch)
                continue
            raise                                       # lỗi khác (hồ sơ đang bị khoá...) -> không thử kênh khác
        real = context.browser.version if context.browser else guess
        if _working_channel != ch:
            logger.info(f"Trình duyệt: kênh '{ch}', phiên bản {real}")
        _working_channel, _channel_version[ch] = ch, real
        if ua_major(user_agent_for(guess)) != ua_major(user_agent_for(real)):
            await context.close()
            context = await p.chromium.launch_persistent_context(str(user_data_dir), **kw, **context_options(fp, real))
        if opened is not None:
            opened["channel"] = ch
        return context
    raise last_err


WIN_LOCK, POSIX_LOCK = "lockfile", "SingletonLock"
SINGLETON_ERR = "ProcessSingleton"          # lỗi Chromium (Linux) khi hồ sơ đang bị trình duyệt khác giữ


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":                     # SingletonLock chỉ có trên Linux/macOS; Windows os.kill là tắt tiến trình
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def profile_lock_holder(d: Path) -> str | None:
    """R1: hồ sơ trình duyệt đang bị 1 trình duyệt khác giữ? Trả mô tả người giữ, không thì None.
    Đo thật 24/12: Windows — Chrome giữ file 'lockfile' (không mở đọc được) suốt phiên, đóng là xoá; Linux (kênh
    chromium) — 'SingletonLock' là symlink '<máy>-<pid>', khoá cũ cùng máy mà pid đã chết thì Chrome tự lấy lại."""
    win = d / WIN_LOCK
    if win.exists():
        try:
            with open(win, "rb"):
                pass
        except PermissionError:
            return "trình duyệt khác trên máy này đang mở hồ sơ"
        except OSError:
            pass
    lk = d / POSIX_LOCK
    if lk.is_symlink():
        try:
            return singleton_holder(os.readlink(lk))
        except OSError:
            return None
    return None


def singleton_holder(target: str) -> str | None:
    """Đích của symlink SingletonLock ('<máy>-<pid>') -> mô tả người giữ, hoặc None nếu là khoá cũ (pid đã chết).
    Khoá của máy khác (vd container cũ trước khi tạo lại, đọc chung thư mục sessions/) -> vẫn coi là bận: Chrome
    cũng từ chối mở; ghi chú việc bị dời có tên máy để dễ soát nếu đó là khoá bỏ quên."""
    host, _, pid = target.rpartition("-")
    if host and host != socket.gethostname():
        return f"hồ sơ đang bị khoá bởi máy khác ({host})"
    if pid.isdigit() and _pid_alive(int(pid)):
        return f"tiến trình {pid} trên máy này đang mở hồ sơ"
    return None


def _cookie_time(account, src: str) -> datetime | None:
    if src == "db":
        return getattr(account, "cookies_saved_at", None)
    if src == "file":
        return _file_time(cookie_path(account.fb_uid))
    return None


LOGIN_COOKIES = ("c_user", "xs", "datr", "sb", "fr")
LOGIN_COOKIE_DAYS = 365


def keep_login_cookies(cookies: list) -> list:
    """Cookie nhập tay thường không có hạn (expires -1 = cookie phiên) -> Chrome xoá khi đóng, hồ sơ trên đĩa mất
    đăng nhập (đo 23/12: nửa số file cookie như vậy). Cho các cookie đăng nhập của Facebook hạn 1 năm như Facebook
    tự đặt; máy chủ không thấy hạn cookie nên không lộ gì."""
    exp = time.time() + LOGIN_COOKIE_DAYS * 86400
    out = []
    for c in cookies:
        if c.get("name") in LOGIN_COOKIES and (c.get("expires") in (None, -1) or c.get("expires", 0) < 0):
            c = {**c, "expires": exp}
        out.append(c)
    return out


async def _load_cookies_into(context, account, from_profile: bool) -> str:
    """Nạp cookie DB/file vào context. Hồ sơ trên đĩa là nguồn chính: chỉ nạp khi hồ sơ chưa đăng nhập đúng acc,
    hoặc DB/file có cookie MỚI HƠN lần cuối hồ sơ được chép ra (vd nhập cookie mới, chạy trên máy khác).
    Trả về 'profile' | 'db' | 'file' | 'none'."""
    cookies, src = pick_cookies(account)
    register_cookies(cookies)                     # plan 5.4b: cookie đăng nhập không bao giờ hiện trong log
    if from_profile:
        prof_ok = cookies_logged_in(account.fb_uid, await context.cookies("https://www.facebook.com")) is None
        stamp, t = _read_stamp(profile_dir(account.fb_uid)), _cookie_time(account, src)
        newer = bool(cookies) and t is not None and (stamp is None or t > stamp)
        if prof_ok and not newer:
            return "profile"
    if not cookies:
        return "none"
    if from_profile:
        cookies = keep_login_cookies(cookies)
    try:
        await context.add_cookies(cookies)
    except Exception as e:
        logger.warning(f"add_cookies failed {account.fb_uid}: {e}")
    return src


@asynccontextmanager
async def browser_context(account, headless: bool = True):
    """
    account: ORM object Account — cần fb_uid, cookies_json, fingerprint_json, proxy_url.
    Yield: (page, context)

    Trước khi mở: qua cổng giãn cách của acc (plan 3.1, app/browser/session_gate.py) — lần mở trước của acc này
    (ở bất kỳ tiến trình nào) phải đã đóng đủ FB_SESSION_GAP_SECONDS + ngẫu nhiên. Đóng xong thì đặt lại cổng.
    """
    await session_gate.acquire(account.fb_uid)
    hb = asyncio.ensure_future(session_gate.heartbeat(account.fb_uid))
    try:
        async with _open_browser(account, headless) as pc:
            yield pc
    finally:
        hb.cancel()
        session_gate.release(account.fb_uid)


def _clean_profile_cache(fb_uid: str) -> None:
    """R5: bộ nhớ đệm hồ sơ quá PROFILE_CACHE_MAX_MB -> dọn. Không bao giờ làm hỏng việc mở trình duyệt."""
    from app.config import get_settings
    from app.browser.profile_cache import clean_cache
    try:
        clean_cache(profile_dir(fb_uid), getattr(get_settings(), "PROFILE_CACHE_MAX_MB", 0), fb_uid)
    except Exception as e:
        logger.warning(f"Dọn bộ nhớ đệm hồ sơ acc {fb_uid} lỗi: {type(e).__name__}: {str(e)[:120]}")


@asynccontextmanager
async def _open_browser(account, headless: bool = True):
    """
    Mở trình duyệt cho acc (không qua cổng giãn cách — chỉ browser_context gọi).

    Acc thật: mở hồ sơ trình duyệt riêng trên đĩa sessions/profiles/<uid> (plan 1.3) -> còn cookie, localStorage,
    IndexedDB, bộ nhớ đệm, lịch sử giữa các lần mở, như máy thật. Acc giả / BROWSER_PROFILES=false: phiên tạm.
    R1: hồ sơ đang bị trình duyệt khác giữ -> ProfileBusy (nơi gọi dời việc); mở hồ sơ lỗi vì lý do khác -> văng
    lỗi. KHÔNG mở phiên tạm thay thế: phiên tạm là trình duyệt sạch (mất localStorage, bộ nhớ đệm) đúng lúc dễ bị
    checkpoint nhất, và nếu trình duyệt kia thật sự đang chạy thì thành 2 phiên cùng lúc trên 1 acc.
    """
    proxy = _parse_proxy(account.proxy_url)
    register_proxy(proxy)                         # plan 5.4b: mật khẩu proxy không bao giờ hiện trong log
    fp = ensure_profile(account)                      # cấu hình thiết bị riêng của acc (plan 1.2)
    langs = fp.get("languages") or [fp.get("locale", "vi-VN")]

    async with async_playwright() as p:
        from_profile = use_profile_for(account)
        context = page = None
        opened: dict = {}
        if from_profile:
            _clean_profile_cache(account.fb_uid)                  # R5: trước khi mở, đang giữ cổng của acc
            try:
                context = await launch_profile(p, profile_dir(account.fb_uid), fp, headless=headless, proxy=proxy,
                                               opened=opened)
                browser = context.browser
                page = context.pages[0] if context.pages else None
            except Exception as e:
                first_line = (str(e).splitlines() or [""])[0][:120]   # tách ra: Python 3.11 không cho "" lồng trong f"..."
                holder = profile_lock_holder(profile_dir(account.fb_uid))
                if holder is None and SINGLETON_ERR in str(e):
                    holder = "trình duyệt khác đang mở hồ sơ"
                if holder:
                    logger.warning(f"Hồ sơ trình duyệt acc {account.fb_uid} đang bận: {holder} — dời việc")
                    raise session_gate.ProfileBusy(account.fb_uid, holder) from e
                logger.warning(f"Không mở được hồ sơ trình duyệt acc {account.fb_uid}: {type(e).__name__}: "
                               f"{first_line} — không mở phiên tạm thay thế (R1)")
                raise
        if not from_profile:
            browser = await launch_browser(p, headless=headless, proxy=proxy, prefer=fp.get("channel"), opened=opened)
            context = await browser.new_context(**context_options(fp, browser.version))
        fp = remember_channel(account, fp, opened.get("channel"))      # R3: gắn kênh lần đầu / cảnh báo đổi kênh
        ua = context_user_agent(fp, browser.version)
        meta = await real_ua_metadata(browser)

        await _load_cookies_into(context, account, from_profile)

        page = page or await context.new_page()
        await apply_ua_override(context, page, ua, langs, meta)

        def _on_page(pg):                                  # tab mới / cửa sổ bật lên sau này cũng được sửa
            asyncio.ensure_future(apply_ua_override(context, pg, ua, langs, meta))
        context.on("page", _on_page)
        # TẮT stealth_async vì bản 1.0.6 xung đột React của Facebook (ẩn nút Join).
        # Đã có cờ --disable-blink-features=AutomationControlled ở launch args là đủ.
        # (đã bỏ thư viện playwright-stealth khỏi requirements.txt 23/12 — muốn bật lại phải cài lại)

        try:
            yield page, context
        finally:
            # Refresh cookies trước khi đóng (FB rotate session liên tục)
            try:
                new_cookies = await context.cookies()
                if save_cookies(account.fb_uid, new_cookies):
                    saved_t = _file_time(cookie_path(account.fb_uid))
                    if from_profile:
                        _write_stamp(profile_dir(account.fb_uid), saved_t)
                    # cập nhật object đang dùng mà không đánh dấu "đã sửa": lần mở sau trong cùng phiên DB
                    # dùng cookie mới, và nơi gọi commit/rollback cũng không ghi đè hay làm mất nó
                    try:
                        set_committed_value(account, "cookies_json", new_cookies)
                        set_committed_value(account, "cookies_saved_at", saved_t)
                    except Exception:
                        pass
            except Exception as e:
                logger.warning(f"Lưu cookie acc {account.fb_uid} lỗi: {type(e).__name__}: {str(e)[:120]}")
            # Chrome có thể đã tự tắt (người bấm X, Ctrl+C, trình duyệt crash): đóng tiếp không được thì bỏ qua,
            # để không che mất lỗi/kết quả thật của khối bên trong
            for closer in (context.close, browser.close):
                try:
                    await closer()
                except Exception as e:
                    logger.debug(f"Đóng trình duyệt acc {account.fb_uid}: {type(e).__name__}")


# ------------------------------------------------------------------ 1 phiên trình duyệt cho 1 việc (plan 1.4)
class SharedBrowser:
    """Mở browser_context 1 LẦN cho cả 1 việc: share = vào group → share → xác minh; comment = vào group → comment.
    Trước 1.4 mỗi bước tự mở/đóng trình duyệt (3 lần / 1 share) — mỗi lần là 1 lần Facebook thấy trình duyệt mới
    khởi động, cookie bị nạp lại, hồ sơ trên đĩa bị mở/đóng liên tục.
    Mở lúc bước đầu tiên cần (không cần trình duyệt thì không mở), đóng khi ra khỏi `async with` (lưu cookie 1 lần).
    Tab đã chết (trình duyệt sập giữa chừng) thì bước sau mở lại phiên mới.
    Plan 3.6: mỗi lần mở phiên mới thì lướt bảng tin 15–45 giây trước khi làm (warmup.warm_up; WARMUP=false để tắt).

        async with SharedBrowser(acc) as sb:
            await join_group(acc, url, shared=sb)
            await share_to_group(acc, post_url, group, shared=sb)
    """

    def __init__(self, account, headless: bool = True, warmup: bool = True):
        self.account, self.headless, self.warmup = account, headless, warmup
        self._cm = None
        self._pc = None
        self.opens = 0
        self.warmups: list[dict] = []
        self.reads: list[dict] = []

    async def get(self):
        if self._pc is not None and self._pc[0].is_closed():
            logger.warning(f"Tab của acc {self.account.fb_uid} đã đóng giữa chừng — mở lại phiên trình duyệt")
            await self._close(None, None, None)
        if self._pc is None:
            self._cm = browser_context(self.account, headless=self.headless)
            self._pc = await self._cm.__aenter__()
            self.opens += 1
            from app.config import get_settings
            if self.warmup and warmup.ENABLED and get_settings().WARMUP:
                self.warmups.append(await warmup.warm_up(self._pc[0], label=f"acc {self.account.fb_uid}: "))
        return self._pc

    async def read_more(self) -> dict | None:
        """Plan 3.7 nuôi acc: gọi SAU KHI việc đã xong và đã ghi DB (job không còn 'running' lâu -> không bị coi là
        treo). Chỉ đọc trong phiên ĐANG mở (không mở thêm); acc thí điểm + AUTO_WARMUP; acc vừa bị checkpoint /
        chặn thì thôi. Không bao giờ ném lỗi."""
        from datetime import datetime, timezone
        acc = self.account
        if self._pc is None or self._pc[0].is_closed():
            return None
        if not (self.warmup and warmup.ENABLED and warmup.deep_read_enabled_for(acc)):
            return None
        until = getattr(acc, "rate_limit_until", None)
        if getattr(acc, "status", "active") != "active" or (until and until > datetime.now(timezone.utc)):
            logger.info(f"acc {acc.fb_uid}: nuôi acc bỏ qua — acc không còn active / đang bị giới hạn")
            return None
        r = await warmup.deep_read(self._pc[0], warmup.read_targets(acc), label=f"acc {acc.fb_uid}: ")
        self.reads.append(r)
        return r

    async def _close(self, et, ev, tb):
        cm, self._cm, self._pc = self._cm, None, None
        if cm is not None:
            try:
                await cm.__aexit__(et, ev, tb)
            except Exception as e:
                if e is not ev:
                    logger.debug(f"Đóng phiên trình duyệt acc {self.account.fb_uid}: {type(e).__name__}")

    async def __aenter__(self):
        return self

    async def __aexit__(self, et, ev, tb):
        await self._close(et, ev, tb)
        return False


@asynccontextmanager
async def use_page(account, shared: "SharedBrowser | None" = None, headless: bool = True):
    """(page, context) cho 1 bước: dùng phiên chung nếu có, không thì tự mở/đóng như trước."""
    if shared is not None:
        yield await shared.get()
    else:
        async with browser_context(account, headless=headless) as pc:
            yield pc
