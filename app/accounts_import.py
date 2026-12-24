"""
Nhập acc Facebook mới từ file / chữ dán vào (plan 4.1). Dùng chung cho scripts/import_accounts.py và dashboard (4.2).

    rows = parse_text(text, "uid|cookie|proxy")       # đọc + kiểm từng dòng (không ra mạng)
    validate(db, rows)                                # đối chiếu DB: uid đã có, proxy trùng acc khác
    check_proxies(rows)                               # (tuỳ chọn) gọi ipinfo.io qua proxy: sống/chết, IP, nước, trùng IP
    import_rows(db, rows)                             # ghi các dòng hợp lệ trong 1 giao dịch, acc mới ở 'paused'

Cột khai báo theo thứ tự (`--format`), ngăn bằng `|`:
    uid  cookie  proxy  pass  2fa  email  email_pass  name   (- = bỏ qua cột đó)
Cookie: dạng header "c_user=...; xs=...; ..." hoặc JSON [{"name","value",...}].
Proxy:  host:port:user:pass | host:port | http(s)/socks5://user:pass@host:port.

Lỗi dòng nào báo dòng đó, không ghi dòng sai. Xem trước (preview_rows) không bao giờ chứa cookie / mật khẩu.
"""
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

from app.browser.context import cookies_logged_in
from app.browser.fingerprint import make_profile
from app.browser.proxy_audit import parse_proxy as parse_db_proxy, proxy_label
from app.redact import register_cookies, register_proxy, register_secret

COLUMNS = {
    "uid": "fb_uid", "cookie": "cookies", "proxy": "proxy", "pass": "password", "2fa": "two_fa",
    "email": "email", "email_pass": "email_pass", "name": "name", "-": None,
}
DEFAULT_FORMAT = "uid|cookie|proxy"
NEW_STATUS = "paused"            # acc mới chưa chạy ngay: mở thử được (4.2) rồi mới bật active
LOGIN_COOKIES = ("c_user", "xs", "datr", "sb", "fr")


class FormatError(ValueError):
    pass


@dataclass
class Row:
    line_no: int
    fb_uid: str = ""
    cookies: list = field(default_factory=list)
    proxy: dict | None = None
    password: str | None = None
    two_fa: str | None = None
    email: str | None = None
    email_pass: str | None = None
    name: str | None = None
    ip: dict | None = None                       # kết quả ipinfo (check_proxies)
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


# ------------------------------------------------------------------ đọc
def parse_format(fmt: str | None) -> list:
    cols = [c.strip().lower() for c in (fmt or DEFAULT_FORMAT).split("|")]
    unknown = [c for c in cols if c not in COLUMNS]
    if unknown:
        raise FormatError(f"cột lạ: {', '.join(unknown)} (dùng được: {', '.join(k for k in COLUMNS if k != '-')})")
    named = [c for c in cols if c != "-"]
    if len(named) != len(set(named)):
        raise FormatError("có cột khai báo 2 lần")
    if "uid" not in cols:
        raise FormatError("thiếu cột uid")
    if "cookie" not in cols and "pass" not in cols:
        raise FormatError("cần ít nhất cột cookie hoặc pass")
    return cols


def parse_cookies(text: str) -> list:
    """Header 'a=1; b=2' hoặc JSON [{name, value, ...}] -> list cookie kiểu Playwright (.facebook.com)."""
    text = (text or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise ValueError(f"cookie JSON hỏng ({e.msg})") from None
        out = []
        for c in data if isinstance(data, list) else []:
            if isinstance(c, dict) and c.get("name") and c.get("value") is not None:
                out.append({"name": str(c["name"]), "value": str(c["value"]),
                            "domain": c.get("domain") or ".facebook.com", "path": c.get("path") or "/"})
        return out
    out = []
    for part in text.split(";"):
        if "=" in part:
            name, value = part.split("=", 1)
            if name.strip():
                out.append({"name": name.strip(), "value": value.strip(), "domain": ".facebook.com", "path": "/"})
    return out


def parse_proxy_text(text: str) -> dict:
    """'host:port:user:pass' | 'host:port' | 'scheme://user:pass@host:port' -> {server, username?, password?}."""
    text = (text or "").strip()
    if not text:
        raise ValueError("thiếu proxy")
    if "://" in text:
        u = urlsplit(text)
        if u.scheme not in ("http", "https", "socks5"):
            raise ValueError(f"kiểu proxy '{u.scheme}' không hỗ trợ (http, https, socks5)")
        try:
            host, port = u.hostname, u.port
        except ValueError:
            raise ValueError("cổng proxy không hợp lệ") from None
        user, pwd, scheme = u.username, u.password, u.scheme
    else:
        parts = text.split(":")
        if len(parts) not in (2, 4):
            raise ValueError("proxy sai dạng (cần host:port hoặc host:port:user:pass)")
        host, port_s = parts[0], parts[1]
        user, pwd = (parts[2], parts[3]) if len(parts) == 4 else (None, None)
        scheme = "http"
        if not port_s.isdigit():
            raise ValueError("cổng proxy không phải số")
        port = int(port_s)
    if not host or not port or not (1 <= port <= 65535):
        raise ValueError("thiếu host hoặc cổng proxy sai")
    p = {"server": f"{scheme}://{host}:{port}"}
    if user:
        p["username"], p["password"] = user, pwd or ""
    return p


def parse_text(text: str, fmt: str | None = None, sep: str = "|") -> list:
    """Đọc từng dòng (bỏ dòng trống và dòng bắt đầu bằng #). Lỗi định dạng cột -> FormatError."""
    cols = parse_format(fmt)
    rows = []
    for no, line in enumerate((text or "").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        r = Row(line_no=no)
        rows.append(r)
        parts = [p.strip() for p in line.split(sep)]
        if len(parts) != len(cols):
            r.errors.append(f"có {len(parts)} cột, định dạng cần {len(cols)} ({'|'.join(cols)})")
            continue
        vals = dict(zip(cols, parts))
        r.fb_uid = vals.get("uid", "")
        r.password = vals.get("pass") or None
        r.two_fa = (vals.get("2fa") or "").replace(" ", "") or None
        r.email = vals.get("email") or None
        r.email_pass = vals.get("email_pass") or None
        r.name = vals.get("name") or None
        for sec in (r.password, r.two_fa, r.email_pass):
            register_secret(sec)                                     # 5.4b: không lọt ra log
        if not re.fullmatch(r"\d{5,20}", r.fb_uid):
            r.errors.append("uid phải là dãy số")
        if "cookie" in vals:
            try:
                r.cookies = parse_cookies(vals["cookie"])
            except ValueError as e:
                r.errors.append(str(e))
            register_cookies(r.cookies)
            if r.cookies and (why := cookies_logged_in(r.fb_uid, r.cookies)):
                r.errors.append(f"cookie không dùng được: {why}")
        if not r.cookies:
            r.warnings.append("không có cookie — phải đăng nhập (fb_login) trước khi dùng")
        if "proxy" in vals:
            try:
                r.proxy = parse_proxy_text(vals["proxy"])
                register_proxy(r.proxy)
            except ValueError as e:
                r.errors.append(str(e))
        else:
            r.errors.append("thiếu proxy (acc không được chạy bằng IP của máy)")
        if r.two_fa and not re.fullmatch(r"[A-Za-z2-7]{16,64}=*", r.two_fa):
            r.warnings.append("mã 2FA không giống khoá TOTP (base32)")
    _dup_in_file(rows, lambda r: r.fb_uid, "uid trùng dòng {0}")
    _dup_in_file(rows, lambda r: proxy_label(r.proxy) if r.proxy else None, "proxy trùng dòng {0}")
    return rows


def _dup_in_file(rows, key, msg):
    seen = {}
    for r in rows:
        k = key(r)
        if not k:
            continue
        if k in seen:
            r.errors.append(msg.format(seen[k]))
        else:
            seen[k] = r.line_no


# ------------------------------------------------------------------ đối chiếu DB / mạng
def _known_accounts(db):
    from app.db.models import Account
    return db.query(Account).all()


def validate(db, rows: list) -> list:
    """uid đã có trong DB; proxy (host:port) đã gán cho acc khác. Thêm lỗi vào từng dòng."""
    accs = _known_accounts(db)
    by_uid = {a.fb_uid: a for a in accs}
    by_proxy = {}
    for a in accs:
        p = parse_db_proxy(a.proxy_url)
        if p:
            by_proxy.setdefault(proxy_label(p), a)
    for r in rows:
        if r.fb_uid in by_uid:
            r.errors.append(f"uid đã có trong DB (acc #{by_uid[r.fb_uid].id})")
        if r.proxy and (a := by_proxy.get(proxy_label(r.proxy))):
            r.errors.append(f"proxy đang dùng cho acc #{a.id}")
    return rows


def check_proxies(db, rows: list, fetch=None) -> list:
    """Gọi ipinfo.io qua proxy từng dòng (không đụng Facebook): chết -> lỗi; trùng IP thoát với acc khác / dòng khác
    -> lỗi; IP nước ngoài -> cảnh báo. Kết quả để ở row.ip (dùng cho cấu hình thiết bị lúc nhập)."""
    if fetch is None:
        from app.browser.proxy_check import fetch_ipinfo as fetch
    ip_owner = {}
    for a in _known_accounts(db):
        ip = (a.fingerprint_json or {}).get("proxy_ip")
        if ip:
            ip_owner.setdefault(ip, f"acc #{a.id}")
    for r in rows:
        if not r.proxy:
            continue
        info = fetch(r.proxy)
        if not info.get("ok"):
            info = fetch(r.proxy)                 # lỗi mạng thoáng qua: thử lại 1 lần
        r.ip = info
        if not info.get("ok"):
            r.errors.append(f"proxy không dùng được: {info.get('error')}")
            continue
        ip = info.get("ip")
        if ip in ip_owner:
            r.errors.append(f"IP thoát {ip} trùng {ip_owner[ip]}")
        else:
            ip_owner[ip] = f"dòng {r.line_no}"
        if info.get("country") and info["country"] != "VN":
            r.warnings.append(f"IP nước ngoài ({info['country']}) — nên dùng proxy Việt Nam")
    return rows


# ------------------------------------------------------------------ xem trước / ghi
def preview_rows(rows: list) -> list:
    """Bảng xem trước — KHÔNG có cookie, mật khẩu, 2FA, email, user/mật khẩu proxy."""
    out = []
    for r in rows:
        names = {c["name"] for c in r.cookies}
        ip = r.ip or {}
        out.append({
            "dòng": r.line_no, "uid": r.fb_uid, "tên": r.name or default_name(r.fb_uid),
            "cookie": f"{len(r.cookies)} ({'có' if {'c_user', 'xs'} <= names else 'thiếu'} c_user+xs)" if r.cookies else "-",
            "proxy": proxy_label(r.proxy) if r.proxy else "-",
            "IP": f"{ip.get('ip')} ({ip.get('country')})" if ip.get("ok") else ("-" if not ip else "lỗi"),
            "mật khẩu": "có" if r.password else "-", "2FA": "có" if r.two_fa else "-",
            "email": "có" if r.email else "-",
            "kết quả": "OK" if r.ok else "LỖI: " + "; ".join(r.errors),
            "lưu ý": "; ".join(r.warnings),
        })
    return out


def default_name(fb_uid: str) -> str:
    return f"acc_{fb_uid[-6:]}" if fb_uid else "-"


def build_profile(r: Row, now: datetime) -> dict:
    """Cấu hình thiết bị riêng (1.2); đã kiểm proxy thì theo IP thoát (múi giờ, ngôn ngữ — 2.1)."""
    if r.ip and r.ip.get("ok"):
        from types import SimpleNamespace
        from app.browser.proxy_check import planned_profile
        return planned_profile(SimpleNamespace(fb_uid=r.fb_uid, fingerprint_json=None), r.ip, now)
    return make_profile(r.fb_uid)


def import_rows(db, rows: list, status: str = NEW_STATUS, now: datetime | None = None,
                source: str = "dashboard") -> list:
    """Ghi các dòng hợp lệ trong 1 giao dịch (lỗi giữa chừng -> không ghi gì). Kiểm lại DB ngay trước khi ghi.
    Ghi kèm 1 dòng nhật ký thao tác (plan R13) trong cùng giao dịch; `source` = dashboard / tên script."""
    from app import audit
    from app.db.models import Account
    now = now or datetime.now(timezone.utc)
    validate(db, [r for r in rows if r.ok])           # có thể acc vừa được nhập ở chỗ khác
    created = []
    try:
        for r in rows:
            if not r.ok:
                continue
            acc = Account(
                fb_uid=r.fb_uid, display_name=r.name or default_name(r.fb_uid), status=status,
                cookies_json=r.cookies or None, cookies_saved_at=now if r.cookies else None,
                proxy_url=json.dumps(r.proxy), fingerprint_json=build_profile(r, now),
                password=r.password, two_fa_secret=r.two_fa, email=r.email, password_email=r.email_pass,
            )
            db.add(acc)
            created.append(acc)
        db.flush()
        if created:
            audit.record(db, source, "import_accounts", f"{len(created)} acc",
                         f"trạng thái {status}: " + ", ".join(audit.acc_ref(a) for a in created), now=now)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return created


# ------------------------------------------------------------------ bật active (plan 4.2)
def trial_cmd(acc_id) -> str:
    return f"python scripts/open_acc_browser.py --account-id {acc_id}"


def apply_status_edits(db, records, source: str = "dashboard") -> tuple:
    """Lưu tên / trạng thái sửa trên bảng acc của dashboard ({"id", "Tên", "Trạng thái"}).
    Acc chưa mở thử đạt (trial_ok_at trống) KHÔNG được bật active — giữ trạng thái cũ, trả lý do.
    Mỗi acc đổi -> 1 dòng nhật ký thao tác (plan R13), cùng giao dịch.
    Trả (số acc đã đổi, danh sách bị từ chối)."""
    from app import audit
    from app.db.models import Account
    changed, refused = 0, []
    for row in records:
        a = db.get(Account, row["id"])
        if a is None:
            continue
        name, status = row["Tên"], row["Trạng thái"]
        if status == "active" and a.status != "active" and a.trial_ok_at is None:
            refused.append(f"#{a.id} {a.display_name}: chưa mở thử đạt — chạy `{trial_cmd(a.id)}` trước")
            status = a.status
        if a.display_name != name or a.status != status:
            what = []
            if a.display_name != name:
                what.append(f"tên '{a.display_name or ''}' → '{name or ''}'")
            if a.status != status:
                what.append(f"trạng thái {a.status} → {status}")
            audit.record(db, source, "edit_account", f"acc #{a.id}", "; ".join(what))
            a.display_name, a.status = name, status
            changed += 1
    db.commit()
    return changed, refused
