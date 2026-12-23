"""Login thủ công 1 acc Facebook → lưu cookie vào sessions/cookies_<uid>.json VÀ accounts.cookies_json (DB).

    python -m app.browser.fb_login <fb_uid>
    python -m app.browser.fb_login <fb_uid> --allow-direct   # acc chưa có proxy: cho phép dùng IP của máy (không nên)

Plan 1.5: mở trình duyệt qua đúng browser_context(acc) như mọi chỗ khác — cùng proxy, cùng cấu hình thiết bị,
cùng user agent của acc. Trước 23/12 file này mở Chromium trần (IP nhà, không proxy, cấu hình mặc định): mỗi lần
làm mới cookie acc lại hiện ra từ IP lạ + "máy" lạ — đúng kiểu dễ bị checkpoint.
Acc phải có trong DB (để biết proxy). Acc chưa có proxy thì từ chối, trừ khi ghi rõ --allow-direct.
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from app.browser.context import browser_context, cookie_path, cookies_logged_in, save_cookies

LOGIN_URL = "https://www.facebook.com/"


class LoginRefused(Exception):
    """Không mở trình duyệt: acc không có trong DB / chưa có proxy."""


def load_login_account(fb_uid: str, allow_direct: bool = False):
    """Acc trong DB để đăng nhập (đọc xong đóng phiên DB; object vẫn đọc được thuộc tính)."""
    from app.db.models import Account
    from app.db.session import SessionLocal
    db = SessionLocal()
    try:
        acc = db.query(Account).filter(Account.fb_uid == str(fb_uid)).first()
        if acc is None:
            raise LoginRefused(f"acc {fb_uid} chưa có trong DB — thêm acc (kèm proxy) trước rồi mới login")
        if not acc.proxy_url and not allow_direct:
            raise LoginRefused(f"acc {fb_uid} chưa có proxy — login bằng IP của máy này dễ bị checkpoint. "
                               f"Gán proxy cho acc, hoặc chạy lại với --allow-direct nếu chắc chắn")
        _ = (acc.cookies_json, acc.cookies_saved_at, acc.fingerprint_json)   # nạp hết trước khi đóng phiên
        return acc
    finally:
        db.close()


async def interactive_login(fb_uid: str, allow_direct: bool = False, ask=input) -> bool:
    """Mở Chrome có giao diện bằng proxy + cấu hình của acc; người tự đăng nhập rồi bấm Enter."""
    try:
        acc = load_login_account(fb_uid, allow_direct)
    except LoginRefused as e:
        print(f"❌ {e}")
        return False

    async with browser_context(acc, headless=False) as (page, context):
        await page.goto(LOGIN_URL, wait_until="domcontentloaded")

        print("\n" + "=" * 60)
        print(f">>> Chrome đã mở (proxy + cấu hình thiết bị của acc). Login THỦ CÔNG acc {fb_uid}.")
        print(">>> Login xong, vào được News Feed thì quay lại đây.")
        print(">>> Nhấn Enter để lưu cookie...")
        print("=" * 60)
        await asyncio.to_thread(ask)

        try:
            cookies = await context.cookies()
        except Exception:
            print("❌ Chrome đã bị đóng trước khi lưu — chưa lưu cookie. Chạy lại và bấm Enter trước khi tắt Chrome.")
            return False
        if reason := cookies_logged_in(fb_uid, cookies):
            print(f"❌ Chưa lưu: cookie không dùng được ({reason}). Login đúng acc {fb_uid} rồi chạy lại.")
            return False
        if save_cookies(fb_uid, cookies):
            print(f"✅ Đã lưu {len(cookies)} cookies → {cookie_path(fb_uid)} + DB (accounts.cookies_json)")
            return True
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Login thủ công 1 acc qua proxy của acc")
    ap.add_argument("fb_uid")
    ap.add_argument("--allow-direct", action="store_true", help="acc chưa có proxy: cho dùng IP của máy (không nên)")
    args = ap.parse_args(argv)
    return 0 if asyncio.run(interactive_login(args.fb_uid, args.allow_direct)) else 1


if __name__ == "__main__":
    sys.exit(main())
