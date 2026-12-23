"""
Join group Facebook — module reusable cho dispatcher/worker.

Bản sửa:
- Đợi lâu hơn sau click (5s thay vì 3s) để FB cập nhật UI
- Detect auto-join khi nút "Tham gia nhóm" biến mất (group public, không dialog)
- Mở rộng ALREADY_KEYWORDS bao gồm "đã tham gia", "đã tham gia nhóm"
"""
import re
from pathlib import Path
from loguru import logger

from app.browser.context import use_page
from app.browser.fb_account_check import detect_checkpoint

DEBUG_DIR = Path("test/debug")
DEBUG_DIR.mkdir(exist_ok=True, parents=True)

ALREADY_KEYWORDS = [
    "bạn là thành viên",
    "you're a member",
    "bạn đã trở thành thành viên",
    "bạn đã tham gia",
    "đã tham gia nhóm",
    "đã tham gia",
    "rời nhóm",
    "leave group",
    "member since",
    "member of this group",
]

PENDING_KEYWORDS = [
    "đã gửi yêu cầu",
    "yêu cầu của bạn đang chờ",
    "pending approval",
    "đang chờ phê duyệt",
    "đang chờ duyệt",
    "request to join",
    "awaiting approval",
]


# FB hạn chế acc (không phải lỗi của group): chặn tính năng / tham gia quá nhiều nhóm
RESTRICTED_RE = re.compile(
    r"tạm thời bị chặn|bạn tạm thời không thể|bạn không thể tham gia|đã tham gia quá nhiều|thử lại sau"
    r"|temporarily blocked|you can't join|you can.t use this feature|joined too many|try again later",
    re.I,
)


async def _shot(page, name: str) -> None:
    try:
        await page.screenshot(path=str(DEBUG_DIR / f"{name}.png"), full_page=False)
    except Exception:
        pass


async def _visible_popups_text(page, limit: int = 3) -> str:
    """Chữ đầu của các dialog / menu / thông báo đang hiện (để biết FB vừa hiện gì sau khi bấm)."""
    parts = []
    loc = page.locator('div[role="dialog"]:visible, div[role="menu"]:visible, div[role="alert"]:visible, div[role="status"]:visible')
    try:
        n = min(await loc.count(), limit)
        for i in range(n):
            el = loc.nth(i)
            role = await el.get_attribute("role")
            txt = " ".join((await el.inner_text()).split())[:120]
            if txt:
                parts.append(f"{role}: {txt}")
    except Exception:
        pass
    return " || ".join(parts)


async def _join_button_info(btn) -> str:
    try:
        return await btn.evaluate("""el => { const b = el.closest('button, [role="button"]') || el;
            const r = b.getBoundingClientRect();
            return `aria=${b.getAttribute('aria-label') || ''} disabled=${b.getAttribute('aria-disabled') || b.disabled || false} `
                 + `box=${Math.round(r.x)},${Math.round(r.y)},${Math.round(r.width)}x${Math.round(r.height)}`; }""")
    except Exception as e:
        return f"(không đọc được nút: {str(e)[:60]})"


async def _click_join(page, join_btn, mode: str) -> str | None:
    """mode='normal': click Playwright (fallback JS). mode='mouse': click chuột vào giữa nút. Trả về lỗi hoặc None."""
    try:
        await join_btn.scroll_into_view_if_needed(timeout=3000)
        await page.wait_for_timeout(500)
        if mode == "mouse":
            box = await join_btn.bounding_box()
            if not box:
                return "không lấy được toạ độ nút"
            await page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        else:
            await join_btn.click(timeout=8000)
        return None
    except Exception:
        try:
            await join_btn.evaluate("el => (el.closest('button, [role=\"button\"]') || el).click()")
            return None
        except Exception as e:
            return f"click fail: {str(e)[:100]}"


async def _find_join_button(page):
    for sel in ['[aria-label="Tham gia nhóm"]:visible', '[aria-label="Join group"]:visible']:
        loc = page.locator(sel).first
        if await loc.count() and await loc.is_visible():
            return loc
    for text in ["Tham gia nhóm", "Join group"]:
        loc = page.locator('div[role="button"]:visible, button:visible').filter(
            has_text=re.compile(f"^{re.escape(text)}$", re.I)
        ).first
        if await loc.count() and await loc.is_visible():
            return loc
    return None


async def _has_join_button(page) -> bool:
    """Check xem nút 'Tham gia nhóm' còn hiển thị không."""
    for sel in ['[aria-label="Tham gia nhóm"]:visible', '[aria-label="Join group"]:visible']:
        loc = page.locator(sel).first
        if await loc.count() and await loc.is_visible():
            return True
    # Fallback text
    for text in ["Tham gia nhóm", "Join group"]:
        loc = page.locator('div[role="button"]:visible, button:visible').filter(
            has_text=re.compile(f"^{re.escape(text)}$", re.I)
        ).first
        if await loc.count() and await loc.is_visible():
            return True
    return False


async def _handle_dialog(page, uid: str) -> tuple[str, str]:
    """Xử lý dialog câu hỏi group. Trả về (status, note)."""
    await page.wait_for_timeout(2500)
    dialog = page.locator('div[role="dialog"]:visible').first
    if not await dialog.count():
        return "no_dialog", ""

    try:
        await page.screenshot(path=str(DEBUG_DIR / f"join_dialog_{uid}.png"), full_page=False)
    except Exception:
        pass

    # Detect câu hỏi textarea (không handle — bỏ qua group)
    if await dialog.locator("textarea").count():
        dlg_text = (await dialog.inner_text())[:200].replace("\n", " ")
        return "has_question", dlg_text

    # Tick checkbox quy tắc
    checkboxes = dialog.locator('input[type="checkbox"]')
    cb_cnt = await checkboxes.count()
    for i in range(cb_cnt):
        cb = checkboxes.nth(i)
        try:
            if not await cb.is_checked():
                await cb.click(timeout=3000, force=True)
                await page.wait_for_timeout(500)
        except Exception:
            try:
                await cb.evaluate("el => (el.closest('label') || el.parentElement || el).click()")
                await page.wait_for_timeout(500)
            except Exception:
                pass

    await page.wait_for_timeout(1500)

    # Tìm nút "Gửi" enabled
    send_patterns = [r"^Gửi$", r"^Send$", r"^Tham gia nhóm$", r"^Join group$", r"^Join$"]
    send_btn = None
    for attempt in range(10):
        for pat in send_patterns:
            loc = dialog.locator('div[role="button"]:visible, button:visible').filter(
                has_text=re.compile(pat, re.I)
            ).last
            if await loc.count() and await loc.is_visible():
                is_disabled = await loc.evaluate("""el => {
                    if (el.disabled === true) return true;
                    if (el.getAttribute('aria-disabled') === 'true') return true;
                    const p = el.closest('button, [role="button"]');
                    if (p && (p.disabled === true || p.getAttribute('aria-disabled') === 'true')) return true;
                    return false;
                }""")
                if not is_disabled:
                    send_btn = loc
                    break
        if send_btn:
            break
        await page.wait_for_timeout(600)

    if not send_btn:
        return "send_disabled", "Nút Gửi không enable"

    try:
        await send_btn.click(timeout=8000)
    except Exception:
        try:
            await send_btn.evaluate("el => (el.closest('button, [role=\"button\"]') || el).click()")
        except Exception as e:
            return "click_failed", str(e)[:150]

    # Đợi dialog đóng
    for _ in range(10):
        await page.wait_for_timeout(800)
        if not await dialog.count():
            return "submitted", "dialog closed"

    return "submitted_unknown", "dialog vẫn mở sau click"


async def join_group(account, group_url: str, shared=None) -> dict:
    """
    Join group bằng acc. Trả về {"status": ..., "note": ...}
    Status:
      - joined: vừa join thành công (group public auto-approve)
      - already_member: đã là thành viên từ trước
      - pending_approval: đã gửi yêu cầu, chờ admin duyệt
      - needs_question: group có câu hỏi → bỏ qua
      - blocked: group chặn xem nội dung
      - checkpoint: Facebook đang chặn acc (bắt xác minh người thật) — không phải lỗi của group
      - restricted: Facebook tạm hạn chế acc tham gia nhóm — không phải lỗi của group
      - error: lỗi khác
    """
    uid = account.fb_uid

    async def checkpoint_result(where: str) -> dict | None:
        reason = await detect_checkpoint(page)
        if not reason:
            return None
        try:
            await page.screenshot(path=str(DEBUG_DIR / f"join_checkpoint_{uid}.png"))
        except Exception:
            pass
        logger.warning(f"acc {uid}: Facebook chặn acc ({where}): {reason}")
        return {"status": "checkpoint", "note": f"Facebook bắt xác minh acc ({where}): {reason}"}

    async with use_page(account, shared) as (page, _):   # shared: phiên chung của cả việc (plan 1.4)
        try:
            await page.goto(group_url, wait_until="domcontentloaded", timeout=60000)
            try:
                await page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            await page.wait_for_timeout(4000)
            if cp := await checkpoint_result("mở group"):
                return cp

            body_low = (await page.inner_text("body")).lower()

            if any(k in body_low for k in ALREADY_KEYWORDS):
                return {"status": "already_member", "note": ""}

            if any(k in body_low for k in PENDING_KEYWORDS):
                return {"status": "pending_approval", "note": ""}

            if "không xem được nội dung này" in body_low:
                return {"status": "blocked", "note": "FB chặn xem group"}

            # Tìm nút Tham gia
            join_btn = await _find_join_button(page)

            if not join_btn:
                # Check nút "Đã tham gia"
                already_btn = page.locator('div[role="button"]:visible, button:visible').filter(
                    has_text=re.compile(r"^\s*(Đã tham gia|Joined|Member)\s*$", re.I)
                ).first
                if await already_btn.count() and await already_btn.is_visible():
                    return {"status": "already_member", "note": "nút Đã tham gia"}
                return {"status": "error", "note": "Không tìm thấy nút join"}

            btn_info = await _join_button_info(join_btn)
            await _shot(page, f"join_1_before_{uid}")

            # Click join. Lần 1 bấm thường; nếu FB không phản ứng gì (không hộp thoại, nút vẫn còn)
            # thì bấm lại 1 lần bằng chuột vào giữa nút (gặp ở #93: 'dialog=no_dialog, nút join còn đó').
            popups = ""
            for attempt, mode in enumerate(("normal", "mouse"), 1):
                if err := await _click_join(page, join_btn, mode):
                    return {"status": "error", "note": err}

                # Handle dialog (có thể không có → auto-join)
                dialog_status, dialog_note = await _handle_dialog(page, uid)

                # Đợi lâu hơn cho FB cập nhật UI (5s)
                await page.wait_for_timeout(5000)
                await _shot(page, f"join_2_after_click{attempt}_{uid}")
                # Trang chặn acc cũng làm 'nút join biến mất' -> phải loại trước, kẻo báo nhầm 'joined'
                if cp := await checkpoint_result("sau khi bấm Tham gia"):
                    return cp

                popups = await _visible_popups_text(page)
                # Chỉ xét chữ trong hộp thoại/thông báo, không xét cả trang (bài trong group có thể chứa 'thử lại sau')
                if m := RESTRICTED_RE.search(popups):
                    logger.warning(f"acc {uid}: Facebook hạn chế tham gia nhóm: {m.group(0)}")
                    return {"status": "restricted", "note": f"Facebook hạn chế acc: {m.group(0)} | {popups}"[:250]}

                if dialog_status != "no_dialog" or not await _has_join_button(page):
                    break
                logger.debug(f"join {uid}: lần {attempt} bấm không có phản ứng ({btn_info}) | popups={popups!r}")
                if attempt == 1:
                    join_btn = await _find_join_button(page) or join_btn

            # === CHECK AUTO-JOIN: nút join biến mất? ===
            if dialog_status not in ("has_question", "send_disabled", "click_failed"):
                still_has_btn = await _has_join_button(page)
                body_after = (await page.inner_text("body")).lower()

                if not still_has_btn:
                    if any(k in body_after for k in PENDING_KEYWORDS):
                        return {"status": "pending_approval", "note": "auto-join → pending"}
                    return {"status": "joined", "note": "auto-joined (nút join biến mất)"}

            # === FALLBACK: detect qua body text ===
            body_after = (await page.inner_text("body")).lower()

            if dialog_status == "has_question":
                return {"status": "needs_question", "note": dialog_note}

            if dialog_status in ("send_disabled", "click_failed"):
                return {"status": "error", "note": dialog_note}

            if any(k in body_after for k in ALREADY_KEYWORDS):
                return {"status": "joined", "note": ""}

            if any(k in body_after for k in PENDING_KEYWORDS):
                return {"status": "pending_approval", "note": ""}

            if dialog_status == "submitted":
                return {"status": "pending_approval", "note": "submitted, chưa rõ trạng thái"}

            return {"status": "error",
                    "note": f"dialog={dialog_status}, nút join còn đó sau 2 lần bấm | {btn_info} | {popups}"[:250]}

        except Exception as e:
            logger.exception(f"join_group error {uid}")
            try:
                if cp := await checkpoint_result("khi gặp lỗi"):
                    return cp
            except Exception:
                pass
            return {"status": "error", "note": str(e)[:200]}