"""
Nhận ra trang Facebook chặn acc (checkpoint), dùng chung cho share / join / verify.

Đã gặp thật (22/12, ảnh verify_w96_group.png, verify_w98_group.png):
  "<Tên> ơi, hãy xác nhận bạn là người thật để sử dụng trang cá nhân của mình" + nút "Tiếp tục".
Khi trang này hiện, mọi thao tác sau đó đều vô nghĩa -> acc phải chuyển sang 'checkpoint'.
"""
import re

CHECKPOINT_RE = re.compile(
    r"xác nhận bạn là người thật"
    r"|confirm (?:that )?you(?:'|’)?re (?:a real person|human)"
    r"|tài khoản của bạn đã bị (?:khóa|khoá|đình chỉ|vô hiệu hóa|vô hiệu hoá)"
    r"|chúng tôi đã đình chỉ tài khoản"
    r"|your account (?:has been|is) (?:locked|suspended|disabled)"
    r"|we suspended your account",
    re.I,
)


def checkpoint_reason_from_text(text: str) -> str | None:
    m = CHECKPOINT_RE.search(text or "")
    return m.group(0) if m else None


async def detect_checkpoint(page) -> str | None:
    """Trả về lý do (chuỗi ngắn) nếu trang hiện tại là trang chặn acc, ngược lại None."""
    try:
        url = page.url or ""
    except Exception:
        url = ""
    if "/checkpoint" in url:
        return f"chuyển tới {url[:80]}"
    try:
        body = await page.inner_text("body", timeout=5000)
    except Exception:
        return None
    return checkpoint_reason_from_text(body)
