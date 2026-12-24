"""
Mở Chrome CÓ GIAO DIỆN bằng đúng cookie + proxy + fingerprint của 1 acc, để NGƯỜI tự thao tác
(giải checkpoint "xác nhận bạn là người thật", xem thông báo, kiểm tra bài...). Script không tự bấm gì trên Facebook.

    python scripts/open_acc_browser.py --account-id 2
    python scripts/open_acc_browser.py --account-id 2 --url https://www.facebook.com/checkpoint/

Làm xong trong Chrome thì quay lại cửa sổ này bấm Enter (đừng tự tắt Chrome bằng dấu X):
  - script đọc lại trang: còn checkpoint / bị đăng xuất / vào được bảng tin
  - đóng Chrome -> cookie mới tự lưu vào file + DB (chỉ khi còn đăng nhập đúng acc, app/browser/context.py)
  - vào được bảng tin -> ghi mốc "mở thử đạt" (accounts.trial_ok_at, plan 4.2: acc mới chỉ bật active khi có mốc này)
  - nếu vào được bảng tin và acc chưa 'active' -> hỏi có chuyển sang 'active' không (gõ y mới đổi)
Lỡ tắt Chrome bằng dấu X hoặc bấm Ctrl+C: script báo đã thoát, KHÔNG đổi trạng thái acc
(cookie mới có thể không kịp lưu, cookie cũ trong DB vẫn giữ nguyên).

Không chạy khi worker đang dùng acc này (share/comment 'running'): 2 trình duyệt cùng 1 cookie dễ bị Facebook để ý.
"""
import argparse
import asyncio
import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="WARNING")

from app import audit
from app.browser.context import browser_context, cookies_logged_in
from app.browser.fb_account_check import detect_checkpoint
from app.db.models import Account, Comment, Share
from app.db.session import SessionLocal

SOURCE = "open_acc_browser"            # nguồn trong nhật ký thao tác (plan R13)

LOGIN_MARKERS = ("email hoặc số di động", "đăng nhập vào facebook", "email or mobile number", "log in to facebook")


async def page_state(page, context, fb_uid: str) -> tuple[str, str]:
    """('checkpoint'|'logged_out'|'ok', ghi chú) — chỉ đọc trang đang mở."""
    if cp := await detect_checkpoint(page):
        return "checkpoint", cp[:100]
    cookies = await context.cookies("https://www.facebook.com")
    if reason := cookies_logged_in(fb_uid, cookies):
        return "logged_out", reason
    try:
        body = (await page.inner_text("body", timeout=5000)).lower()
    except Exception:
        body = ""
    if any(m in body for m in LOGIN_MARKERS):
        return "logged_out", "đang ở trang đăng nhập"
    return "ok", "còn đăng nhập, không thấy trang checkpoint"


def mark_trial(acc, state: str, now=None) -> bool:
    """Plan 4.2: mở thử đạt (vào được bảng tin, không checkpoint, cookie khớp uid) -> ghi mốc trial_ok_at."""
    if state != "ok":
        return False
    from datetime import datetime, timezone
    acc.trial_ok_at = now or datetime.now(timezone.utc)
    return True


async def read_state(page, context, fb_uid: str) -> tuple[str, str]:
    """Như page_state, nhưng Chrome/tab đã bị đóng thì trả ('closed', ...) thay vì văng lỗi."""
    if page.is_closed():
        return "closed", "Chrome/tab đã bị đóng"
    try:
        return await page_state(page, context, fb_uid)
    except Exception as e:
        # lỗi có thể tới trước sự kiện 'close' của tab, nên xét cả loại/nội dung lỗi
        if page.is_closed() or type(e).__name__ == "TargetClosedError" or "has been closed" in str(e):
            return "closed", "Chrome/tab đã bị đóng"
        raise


async def ask(prompt: str = "") -> str:
    """input() chạy ở luồng nền 'daemon': nếu không ai bấm Enter (Chrome bị đóng, Ctrl+C)
    thì luồng này không giữ chương trình lại (asyncio.to_thread sẽ bắt chờ tới khi có Enter)."""
    loop = asyncio.get_running_loop()
    fut = loop.create_future()

    def deliver(value: str) -> None:
        if not fut.done():
            fut.set_result(value)

    def run() -> None:
        try:
            value = input(prompt)
        except Exception:          # EOFError... coi như bấm Enter rỗng
            value = ""
        try:
            loop.call_soon_threadsafe(deliver, value)
        except RuntimeError:       # vòng lặp đã đóng — không còn ai chờ
            pass

    threading.Thread(target=run, daemon=True).start()
    return await fut


async def wait_enter_or_close(page) -> bool:
    """Chờ người bấm Enter. True = đã bấm Enter; False = tab/Chrome bị đóng trước."""
    if page.is_closed():
        return False
    closed = asyncio.get_running_loop().create_future()
    page.once("close", lambda *_: closed.done() or closed.set_result(None))
    enter = asyncio.ensure_future(ask())
    done, _ = await asyncio.wait({enter, closed}, return_when=asyncio.FIRST_COMPLETED)
    if enter not in done:
        enter.cancel()
    return enter in done


CLOSED_MSG = ("⚠️ Chrome đã bị đóng trước khi bấm Enter — không đọc lại được trang, giữ nguyên trạng thái "
              "'{status}'. Lần sau bấm Enter ở cửa sổ này thay vì tắt Chrome bằng dấu X.")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account-id", type=int, required=True)
    ap.add_argument("--url", default="https://www.facebook.com/", help="trang mở đầu tiên")
    args = ap.parse_args()

    db = SessionLocal()
    acc = db.get(Account, args.account_id)
    if acc is None:
        print(f"❌ Không có acc #{args.account_id}")
        return
    busy = (db.query(Share.id).filter(Share.account_id == acc.id, Share.status == "running").first()
            or db.query(Comment.id).filter(Comment.account_id == acc.id, Comment.status == "running").first())
    if busy:
        print(f"❌ Acc #{acc.id} đang được worker dùng (share/comment 'running') — đợi xong hoặc tắt run_all rồi chạy lại")
        return
    server = json.loads(acc.proxy_url)["server"] if acc.proxy_url else "không có proxy"
    print(f"Acc #{acc.id} {acc.display_name} (uid {acc.fb_uid}) · trạng thái DB: {acc.status} · proxy {server}")
    print("Đang mở Chrome... (lần đầu có thể mất 10-20 giây)\n")

    async with browser_context(acc, headless=False) as (page, context):
        try:
            await page.goto(args.url, wait_until="domcontentloaded", timeout=90000)
        except Exception as e:
            print(f"⚠️ Mở trang chậm/lỗi ({type(e).__name__}) — bạn vẫn thao tác được trong Chrome")
        state, note = await read_state(page, context, acc.fb_uid)
        print(f"Lúc mở: {state} — {note}")
        print("=" * 64)
        print(">>> Thao tác trong Chrome (giải checkpoint / bấm Tiếp tục / nhập captcha...).")
        print(">>> Xong thì quay lại đây bấm Enter. ĐỪNG tắt Chrome bằng dấu X.")
        print("=" * 64)
        if await wait_enter_or_close(page):
            try:
                await page.goto("https://www.facebook.com/", wait_until="domcontentloaded", timeout=60000)
                await page.wait_for_timeout(4000)
            except Exception:
                pass
            state, note = await read_state(page, context, acc.fb_uid)
        else:
            state = "closed"
        if state != "closed":
            print(f"\nSau khi bạn thao tác: {state} — {note}")
    # ra khỏi khối trên = Chrome đã đóng, cookie (nếu còn đăng nhập) đã lưu vào file + DB

    db.refresh(acc)
    if mark_trial(acc, state):
        audit.record(db, SOURCE, "trial_ok", audit.acc_ref(acc), f"trạng thái {acc.status}")   # plan R13
        db.commit()
        print("✅ Mở thử đạt — đã ghi mốc (acc mới được phép bật active trên dashboard)")
    if state == "closed":
        print("\n" + CLOSED_MSG.format(status=acc.status))
    elif state == "ok" and acc.status != "active":
        ans = (await ask(f"Acc đang '{acc.status}'. Chuyển sang 'active' để tool dùng lại? (y/N): ")).strip().lower()
        if ans == "y":
            audit.record(db, SOURCE, "activate_account", audit.acc_ref(acc), f"trạng thái {acc.status} → active")
            acc.status = "active"
            acc.rate_limit_until = None
            db.commit()
            print(f"✅ Acc #{acc.id} → active")
        else:
            print("Giữ nguyên trạng thái.")
    elif state != "ok":
        print(f"Acc vẫn chưa dùng được ({state}) — giữ nguyên trạng thái '{acc.status}'.")
    db.close()


INTERRUPT_MSG = ("\n🛑 Đã thoát bằng Ctrl+C — không đổi trạng thái acc. Cookie mới có thể chưa kịp lưu "
                 "(nếu phía trên có dòng 'Lưu cookie ... lỗi' thì là vì vậy); cookie cũ trong DB vẫn giữ nguyên.")


def run() -> int:
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print(INTERRUPT_MSG)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(run())
