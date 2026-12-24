"""Plan 4.3: đổi proxy cho 1 acc — kiểm tra (ipinfo.io qua proxy, không vào Facebook) → lưu, giữ proxy cũ để quay lại.

Quy tắc:
  - proxy mới sai dạng / giống hệt proxy đang dùng / host:port đang gán cho acc khác  -> lỗi, không lưu
  - proxy chết (thử lại 1 lần) / IP thoát trùng IP của acc khác                       -> lỗi, không lưu
  - IP nước ngoài                                                                       -> cảnh báo, vẫn cho lưu
  - lưu: proxy cũ vào proxy_prev_url, cấu hình thiết bị theo IP mới (múi giờ, ngôn ngữ),
         (2.3) đây là đổi proxy CÓ CHỦ ĐÍCH nên không tính là "bị đổi IP" (track_change=False),
         XOÁ mốc mở thử (trial_ok_at) và acc đang active -> paused: phải mở thử lại qua IP mới rồi mới bật active
         (sự cố #12: acc chạy ngay trên IP mới khi chưa kiểm tra đăng nhập).
Không bao giờ trả user/mật khẩu proxy ra ngoài (chỉ host:port)."""
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.accounts_import import parse_proxy_text
from app.browser.proxy_audit import parse_proxy as parse_db_proxy, proxy_label
from app.redact import register_proxy

PAUSE_TO = "paused"


@dataclass
class ProxyCheck:
    proxy: dict | None = None
    info: dict | None = None
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.proxy is not None and bool(self.info and self.info.get("ok")) and not self.errors

    @property
    def label(self) -> str:
        return proxy_label(self.proxy)


def _same(a: dict | None, b: dict | None) -> bool:
    keys = ("server", "username", "password")
    return bool(a and b) and all((a.get(k) or None) == (b.get(k) or None) for k in keys)


def db_conflicts(db, acc, proxy: dict, ip: str | None = None) -> list:
    """Lỗi do DB (không ra mạng): giống hệt proxy đang dùng; host:port của acc khác; IP thoát trùng acc khác."""
    from app.db.models import Account
    errors = []
    if _same(proxy, parse_db_proxy(acc.proxy_url)):
        errors.append("giống hệt proxy đang dùng")
    for other in db.query(Account).filter(Account.id != acc.id).order_by(Account.id).all():
        p = parse_db_proxy(other.proxy_url)
        if p and proxy_label(p) == proxy_label(proxy):
            errors.append(f"proxy {proxy_label(proxy)} đang dùng cho acc #{other.id}")
        if ip and (other.fingerprint_json or {}).get("proxy_ip") == ip:
            errors.append(f"IP thoát {ip} trùng acc #{other.id}")
    return errors


def check_new_proxy(db, acc, new, fetch=None) -> ProxyCheck:
    """new: chữ người dán (host:port:user:pass | URL) hoặc dict {server, username?, password?} (proxy cũ)."""
    chk = ProxyCheck()
    try:
        chk.proxy = dict(new) if isinstance(new, dict) else parse_proxy_text(new)
    except ValueError as e:
        chk.errors.append(str(e))
        return chk
    register_proxy(chk.proxy)
    chk.errors += db_conflicts(db, acc, chk.proxy)
    if chk.errors:
        return chk                                       # khỏi gọi mạng khi đã biết không lưu được
    if fetch is None:
        from app.browser.proxy_check import fetch_ipinfo as fetch
    info = fetch(chk.proxy)
    if not info.get("ok"):
        info = fetch(chk.proxy)                          # lỗi mạng thoáng qua: thử lại 1 lần
    chk.info = info
    if not info.get("ok"):
        chk.errors.append(f"proxy không dùng được: {info.get('error')}")
        return chk
    chk.errors += db_conflicts(db, acc, chk.proxy, info.get("ip"))
    if info.get("country") and info["country"] != "VN":
        chk.warnings.append(f"IP nước ngoài ({info['country']}) — nên dùng proxy Việt Nam")
    return chk


def apply_proxy_change(db, acc, chk: ProxyCheck, now: datetime | None = None, source: str = "dashboard") -> dict:
    """Ghi proxy đã kiểm. Kiểm lại DB ngay trước khi ghi (acc khác có thể vừa lấy proxy / IP này).
    Ghi kèm 1 dòng nhật ký thao tác (plan R13; chỉ host:port, không user/mật khẩu).
    Trả {"paused": acc vừa bị chuyển paused}. Người gọi commit."""
    from app import audit
    from app.browser.proxy_check import planned_profile
    if not chk.ok:
        raise ValueError("proxy chưa kiểm tra đạt")
    errors = db_conflicts(db, acc, chk.proxy, chk.info.get("ip"))
    if errors:
        raise ValueError("; ".join(errors))
    now = now or datetime.now(timezone.utc)
    old_label = proxy_label(parse_db_proxy(acc.proxy_url))
    acc.proxy_prev_url = acc.proxy_url
    acc.proxy_url = json.dumps(chk.proxy)
    acc.proxy_changed_at = now
    acc.fingerprint_json = planned_profile(acc, chk.info, now, track_change=False)   # 2.3: đổi proxy có chủ đích
    acc.trial_ok_at = None
    paused = acc.status == "active"
    if paused:
        acc.status = PAUSE_TO
    audit.record(db, source, "change_proxy", audit.acc_ref(acc),
                 f"proxy {old_label} → {chk.label} (IP {chk.info.get('ip') or '?'}, "
                 f"nước {chk.info.get('country') or '?'})" + (f"; active → {PAUSE_TO}" if paused else ""), now=now)
    return {"paused": paused}


def prev_proxy(acc) -> dict | None:
    """Proxy cũ (để quay lại) — chỉ khi nó có user/mật khẩu hoặc server hợp lệ."""
    return parse_db_proxy(acc.proxy_prev_url)
