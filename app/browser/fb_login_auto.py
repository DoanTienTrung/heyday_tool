"""Auto-login Facebook bằng email/UID + password (không cần thao tác tay).

Plan 1.5: đi qua browser_context(acc) như mọi chỗ khác — cùng proxy, cùng cấu hình thiết bị, cùng user agent của
acc (trước 23/12 mở Chromium trần, không proxy). Acc phải có trong DB; chưa có proxy thì từ chối, trừ khi
allow_direct=True. Cookie cũ còn đăng nhập đúng acc thì không gõ lại mật khẩu.
"""
from loguru import logger

from app.browser.context import browser_context, cookies_logged_in, save_cookies
from app.browser.fb_login import LoginRefused, load_login_account
from app.redact import register_secret

LOGIN_URL = "https://www.facebook.com/login/"
LOAD_WAIT_MS = 2000
TYPE_WAIT_MS = 500
AFTER_SUBMIT_WAIT_MS = 5000


async def auto_login(fb_uid: str, password: str, allow_direct: bool = False, headless: bool = True) -> bool:
    register_secret(password)                     # plan 5.4b: mọi log / lỗi đều che mật khẩu
    """Đăng nhập bằng UID + mật khẩu qua proxy của acc, lưu cookie nếu thành công. True nếu login được."""
    try:
        acc = load_login_account(fb_uid, allow_direct)
    except LoginRefused as e:
        logger.error(f"Không login: {e}")
        return False

    try:
        async with browser_context(acc, headless=headless) as (page, context):
            await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(LOAD_WAIT_MS)

            if "/checkpoint" in page.url:
                logger.error(f"Checkpoint ngay khi mở: acc {fb_uid} bị bắt xác minh")
                return False
            # cookie cũ (nạp sẵn trong browser_context) còn đăng nhập -> Facebook chuyển khỏi trang login
            if "/login" not in page.url and not cookies_logged_in(fb_uid, await context.cookies()):
                logger.info(f"✅ Acc {fb_uid} vẫn còn đăng nhập — không cần gõ mật khẩu")
                return True

            email_input = page.locator('#email, input[name="email"]').first
            await email_input.fill(fb_uid)
            await page.wait_for_timeout(TYPE_WAIT_MS)

            pass_input = page.locator('#pass, input[name="pass"]').first
            await pass_input.fill(password)
            await page.wait_for_timeout(TYPE_WAIT_MS)

            login_btn = page.locator('button[name="login"], [aria-label="Đăng nhập"]').first
            if await login_btn.count():
                await login_btn.click(timeout=5000)
            else:
                await pass_input.press("Enter")

            await page.wait_for_timeout(AFTER_SUBMIT_WAIT_MS)

            url_now = page.url
            if "/checkpoint" in url_now:
                logger.error(f"Checkpoint: acc {fb_uid} bị bắt xác minh (2FA/SMS)")
                return False
            if "/login" in url_now:
                logger.error(f"Login fail: vẫn ở trang login ({url_now[:80]})")
                return False

            cookies = await context.cookies()
            if not save_cookies(fb_uid, cookies):          # cookie chưa đăng nhập đúng acc -> coi như fail
                logger.error(f"Login xong nhưng cookie không dùng được: {fb_uid}")
                return False
            logger.info(f"✅ Auto-login thành công: {fb_uid} ({len(cookies)} cookies)")
            return True
    except Exception as e:
        msg = str(e)[:150].replace(password, "***") if password else str(e)[:150]   # không bao giờ in mật khẩu
        logger.error(f"auto_login {fb_uid} lỗi: {type(e).__name__}: {msg}")
        return False
