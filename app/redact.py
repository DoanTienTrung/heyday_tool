"""
Che bí mật trước khi ra log / DB / giao diện (plan 5.4b): cookie đăng nhập, mật khẩu acc, mật khẩu proxy, token, API key.

Hai lớp:
  1. Giá trị đã biết: token / key / mật khẩu trong settings (.env) + giá trị đăng ký lúc chạy (register_secret):
     mật khẩu proxy, cookie đăng nhập, mật khẩu acc. Gặp ở đâu thay bằng ***.
  2. Mẫu: access_token=..., user:pass@ trong URL, "password": "...", cookie xs/datr/sb/fr, token Facebook EAA...

Gắn vào:
  - loguru (install_logging — gọi 1 lần trong app/__init__.py): mọi dòng log, kể cả traceback của logger.exception.
    Traceback in ra dạng thường, KHÔNG kèm giá trị biến (chế độ diagnose của loguru in cả proxy/cookie đang dùng).
  - các cột chữ lưu lỗi trong DB (app/db/models.py) -> dashboard đọc ra cũng đã che.
"""
import re
import traceback

MASK = "***"
MIN_LEN = 6                       # giá trị ngắn hơn không đăng ký (tránh che nhầm chữ thường)
_secrets: set[str] = set()

_SETTING_SECRET = re.compile(r"(TOKEN|API_KEY|SECRET|PASSWORD)$|_KEY$")
_SECRET_KEYS = r"password|password_email|two_fa_secret|totp|secret|token|access_token|api_key"
_PATTERNS = [
    # ?access_token=...&  /  password=...  (URL, form, chuỗi lỗi httpx)
    (re.compile(r"(?i)\b(access_token|client_secret|api_key|apikey|token|password|passwd|pwd|secret)=([^&\s'\"<>]+)"),
     r"\1=" + MASK),
    # token Facebook (Page / user) dạng EAA...
    (re.compile(r"\bEAA[A-Za-z0-9]{20,}"), "EAA" + MASK),
    # scheme://user:pass@host -> scheme://***@host
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)[^\s/@:'\"]+:[^\s/@'\"]+@"), r"\1" + MASK + "@"),
    # "password": "..." / 'two_fa_secret': '...' (dict / JSON in ra)
    (re.compile(r"(?i)(['\"](?:" + _SECRET_KEYS + r")['\"]\s*:\s*)(['\"])(?:(?!\2).)*\2"), r"\1\2" + MASK + r"\2"),
    # cookie dạng dict: {'name': 'xs', 'value': '...'}
    (re.compile(r"(?i)(['\"]name['\"]\s*:\s*['\"](?:xs|datr|sb|fr|presence|spin)['\"]\s*,\s*['\"]value['\"]\s*:\s*)"
                r"(['\"])(?:(?!\2).)*\2"), r"\1\2" + MASK + r"\2"),
    # cookie dạng header: xs=...; datr=...
    (re.compile(r"\b(xs|datr|sb|fr)=([^;\s&'\"]+)"), r"\1=" + MASK),
]


def register_secret(value) -> None:
    """Đăng ký 1 giá trị bí mật (mật khẩu proxy, cookie, mật khẩu acc) để mọi chỗ in ra đều che."""
    if isinstance(value, str) and len(value.strip()) >= MIN_LEN:
        _secrets.add(value.strip())


def register_cookies(cookies) -> None:
    """Cookie đăng nhập Facebook (trừ c_user = uid, không bí mật)."""
    for c in cookies or []:
        if isinstance(c, dict) and c.get("name") in ("xs", "datr", "sb", "fr"):
            register_secret(c.get("value"))


def register_proxy(proxy: dict | None) -> None:
    if isinstance(proxy, dict):
        register_secret(proxy.get("password"))


def _settings_secrets() -> list[str]:
    """Token / key / mật khẩu trong settings. Không bao giờ ném lỗi (chạy bên trong logging)."""
    try:
        from app.config import get_settings
        s = get_settings()
        names = list(getattr(type(s), "model_fields", None) or vars(s))
        out = [v for n in names if _SETTING_SECRET.search(n) and isinstance(v := getattr(s, n, None), str)]
        m = re.match(r"^[a-z0-9+]+://[^:/@]+:([^@]+)@", str(getattr(s, "DATABASE_URL", "") or ""))
        if m:
            out.append(m.group(1))          # mật khẩu DB trong DATABASE_URL
        return [v for v in out if len(v) >= MIN_LEN]
    except Exception:                       # chưa có .env (script lẻ), settings giả trong test -> chỉ dùng mẫu
        return []


def redact(text) -> str:
    """Trả về chuỗi đã che. Không phải chuỗi -> đổi sang chuỗi trước."""
    if text is None:
        return text
    if not isinstance(text, str):
        text = str(text)
    for sec in sorted(set(_settings_secrets()) | _secrets, key=len, reverse=True):
        if sec in text:
            text = text.replace(sec, MASK)
        else:                               # chuỗi lỗi bị cắt ngắn giữa chừng: che phần đầu bí mật còn sót ở cuối
            for k in range(len(sec) - 1, MIN_LEN - 1, -1):
                if text.endswith(sec[:k]):
                    text = text[:-k] + MASK
                    break
    for rx, rep in _PATTERNS:
        text = rx.sub(rep, text)
    return text


def redact_obj(value):
    """Che mọi chuỗi trong dict / list (giá trị JSON lưu DB)."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: redact_obj(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_obj(v) for v in value]
    return value


def _patch(record) -> None:
    record["message"] = redact(record["message"])
    exc = record["exception"]
    if exc is not None and exc.type is not None:
        tb = "".join(traceback.format_exception(exc.type, exc.value, exc.traceback))   # không kèm giá trị biến
        record["message"] = f"{record['message']}\n{redact(tb).rstrip()}"
        record["exception"] = None


_installed = False


def install_logging() -> None:
    """Gắn bộ che vào loguru (1 lần). Áp cho mọi handler, kể cả handler script tự thêm sau logger.remove()."""
    global _installed
    if _installed:
        return
    from loguru import logger
    logger.configure(patcher=_patch)
    _installed = True
