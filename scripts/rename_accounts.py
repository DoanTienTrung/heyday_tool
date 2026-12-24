"""
Đổi tên Facebook của acc theo danh sách trong test/new_names.csv (cột: uid,full_name).

Facebook: đổi tên xong KHÔNG đổi lại được trong 60 ngày -> mặc định chỉ DRY-RUN
(điền form + chụp ảnh, KHÔNG bấm lưu). Thêm --apply mới thật sự đổi.

Tên Việt 'Họ Đệm Tên' được tách: Họ = từ đầu, Tên = từ cuối, Tên đệm = phần giữa.
Form (đã kiểm tra bằng ảnh): https://accountscenter.facebook.com/profiles/<uid>/name/
  3 ô: Tên / Tên đệm / Họ, nút 'Xem lại thay đổi'.
Các bước SAU nút đó (xác nhận / hỏi mật khẩu) chưa kiểm chứng -> chụp ảnh từng bước, gặp lạ thì dừng.

Usage:
    python scripts/rename_accounts.py --uid <uid>            # dry-run 1 acc
    python scripts/rename_accounts.py --uid <uid> --apply    # đổi thật 1 acc
    python scripts/rename_accounts.py --all --apply --delay 1800      # nhiều acc, cách nhau 30 phút
    python scripts/rename_accounts.py --uids 615...,615... --apply    # vài acc chọn sẵn, cách nhau 30 phút
"""
import argparse
import asyncio
import csv
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="WARNING")

from app import audit
from app.db.session import SessionLocal
from app.db.models import Account
from app.browser.context import browser_context

NAMES_FILE = Path("test/new_names.csv")
DEBUG_DIR = Path("test/debug")
NAME_URL = "https://accountscenter.facebook.com/profiles/{uid}/name/?entrypoint=fb_account_center"

REVIEW_BTN = re.compile(r"^\s*(Xem lại thay đổi|Review changes?)\s*$", re.I)
CONFIRM_BTN = re.compile(r"^\s*(Xong|Done|Lưu thay đổi|Lưu|Xác nhận|Tiếp tục|Save changes?|Confirm|Continue)\s*$", re.I)
# Khung đỏ FB hiện khi từ chối tên (ở lại form, không sang bước xem trước) — đã thấy ở ảnh 3_review.
# FB hiện tiếng Việt hoặc tiếng Anh tuỳ acc; 23/12 acc #15 gặp bản tiếng Anh:
#   "It looks like you're trying to include a title or symbol in your name. ... use the name they use in everyday life"
NAME_REJECTED = re.compile(
    r"yêu cầu mọi người lấy tên|yêu cầu mọi người dùng tên|danh xưng|ký hiệu"
    r"|name they (?:go by|use) in everyday life|title or symbol|isn't allowed|can't use this name",
    re.I,
)


def split_vi_name(full: str) -> tuple[str, str, str]:
    """'Nguyễn Thu Hà' -> (ten='Hà', dem='Thu', ho='Nguyễn')."""
    parts = full.split()
    if len(parts) < 2:
        raise ValueError(f"Tên cần ít nhất 2 từ: {full!r}")
    return parts[-1], " ".join(parts[1:-1]), parts[0]


async def _fields(page):
    """3 ô input trần (không aria-label), thứ tự trên form: Tên, Tên đệm, Họ (đã kiểm tra DOM)."""
    inputs = page.locator('input[type="text"]:visible')
    return inputs.nth(0), inputs.nth(1), inputs.nth(2)


async def _read(page) -> str:
    ten, dem, ho = await _fields(page)
    vals = [(await f.input_value()).strip() for f in (ho, dem, ten)]
    return " ".join(v for v in vals if v)


async def _open_form(page, uid: str):
    await page.goto(NAME_URL.format(uid=uid), wait_until="domcontentloaded", timeout=60000)
    ten, _, _ = await _fields(page)
    await ten.wait_for(state="visible", timeout=20000)
    await page.wait_for_timeout(1500)


async def rename_one(acc, full_name: str, apply: bool) -> tuple[str, str]:
    uid = acc.fb_uid
    ten_v, dem_v, ho_v = split_vi_name(full_name)
    shot = lambda n: str(DEBUG_DIR / f"rename_{uid}_{n}.png")

    async with browser_context(acc, headless=True) as (page, _):
        try:
            await _open_form(page, uid)
            current = await _read(page)
            await page.screenshot(path=shot("1_before"))
            if current.lower() == full_name.lower():
                return "already", f"tên hiện tại đã là '{current}'"

            ten, dem, ho = await _fields(page)
            for field, val in ((ten, ten_v), (dem, dem_v), (ho, ho_v)):
                f = field
                await f.click()
                await f.fill("")
                if val:
                    await f.press_sequentially(val, delay=60)
            await page.wait_for_timeout(800)
            await page.screenshot(path=shot("2_filled"))

            if not apply:
                return "dry_run", f"'{current}' -> '{full_name}' (chưa lưu)"

            review = page.get_by_role("button", name=REVIEW_BTN).first
            await review.wait_for(state="visible", timeout=8000)
            await review.click()
            await page.wait_for_timeout(3500)
            await page.screenshot(path=shot("3_review"))

            # FB từ chối tên: vẫn ở form (nút 'Xem lại thay đổi' còn đó) + hiện khung cảnh báo
            if await review.is_visible():
                banner = page.get_by_text(NAME_REJECTED).first
                if await banner.count():
                    msg = " ".join((await banner.inner_text()).split())[:160]
                    return "name_rejected", f"Facebook từ chối tên '{full_name}': {msg} (chưa lưu gì)"
                # Không nhận ra câu cảnh báo nhưng vẫn kẹt ở form và không hỏi mật khẩu -> coi như bị từ chối
                if not await page.locator('input[type="password"]:visible').count():
                    return "name_rejected", (f"Facebook không cho qua bước xem lại với tên '{full_name}' "
                                             "(vẫn ở form, chưa lưu gì) — xem ảnh 3_review")

            # Có thể hỏi lại mật khẩu
            pw = page.locator('input[type="password"]:visible').first
            if await pw.count():
                if not acc.password:
                    return "need_password", "FB đòi mật khẩu nhưng DB không có (xem ảnh 3_review)"
                await pw.fill(acc.password)
                await page.wait_for_timeout(500)

            confirm = page.get_by_role("button", name=CONFIRM_BTN).last
            try:
                await confirm.wait_for(state="visible", timeout=8000)
            except Exception:
                return "unknown_step", "không thấy nút xác nhận sau 'Xem lại thay đổi' (xem ảnh 3_review)"
            await confirm.click()
            await page.wait_for_timeout(6000)
            await page.screenshot(path=shot("4_after"))

            # Kiểm chứng: mở lại form đọc tên
            await _open_form(page, uid)
            after = await _read(page)
            await page.screenshot(path=shot("5_verify"))
            if after.lower() == full_name.lower():
                return "renamed", f"'{current}' -> '{after}'"
            return "not_changed", f"vẫn là '{after}' (có thể FB chờ duyệt, xem ảnh 4_after/5_verify)"
        except Exception as e:
            try:
                await page.screenshot(path=shot("error"))
            except Exception:
                pass
            return "error", str(e)[:200]


def load_names() -> dict[str, str]:
    if not NAMES_FILE.exists():
        raise FileNotFoundError(f"Thiếu {NAMES_FILE} (cột: uid,full_name)")
    with NAMES_FILE.open(encoding="utf-8-sig", newline="") as f:
        return {r["uid"].strip(): r["full_name"].strip() for r in csv.DictReader(f) if r.get("uid")}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", help="chỉ đổi 1 acc")
    ap.add_argument("--all", action="store_true", help="đổi tất cả acc trong file")
    ap.add_argument("--uids", help="nhiều uid, cách nhau dấu phẩy")
    ap.add_argument("--apply", action="store_true", help="thật sự lưu (mặc định chỉ dry-run)")
    ap.add_argument("--delay", type=int, default=1800, help="giây nghỉ giữa 2 acc (cộng ngẫu nhiên 0-50%%)")
    args = ap.parse_args()
    if not args.uid and not args.all and not args.uids:
        ap.error("Cần --uid <uid>, --uids <uid1,uid2> hoặc --all")

    DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    names = load_names()
    if args.uids:
        uids = [u.strip() for u in args.uids.split(",") if u.strip()]
    else:
        uids = [args.uid] if args.uid else list(names)

    db = SessionLocal()
    try:
        print(f"{'⚠️  APPLY' if args.apply else '🧪 DRY-RUN'}: {len(uids)} acc\n")
        for i, uid in enumerate(uids, 1):
            acc = db.query(Account).filter(Account.fb_uid == uid).first()
            if not acc or uid not in names:
                print(f"[{i}/{len(uids)}] {uid}: ⏭️  không có trong DB hoặc file tên")
                continue
            print(f"[{i}/{len(uids)}] {uid} -> '{names[uid]}' ...", end=" ", flush=True)
            status, note = await rename_one(acc, names[uid], args.apply)
            print(f"{status} — {note}")
            if status == "renamed":
                audit.record(db, "rename_accounts", "rename_account", f"acc #{acc.id}",     # plan R13
                             f"tên '{acc.display_name or ''}' → '{names[uid]}'")
                acc.display_name = names[uid]
                db.commit()
            if status == "name_rejected":
                print("   💡 Acc này để hôm khác, thử tên khác (vd. tên nữ / trung tính) trong test/new_names.csv")
            if status in ("need_password", "unknown_step", "error", "not_changed", "name_rejected"):
                print("   ⛔ Dừng để tránh đổi hàng loạt khi có bất thường. Xem ảnh test/debug/rename_*.png")
                break
            if args.apply and status == "renamed" and i < len(uids):
                wait = args.delay + random.randint(0, args.delay // 2)
                print(f"   ⏳ nghỉ {wait}s")
                await asyncio.sleep(wait)
    finally:
        db.close()


if __name__ == "__main__":
    asyncio.run(main())
