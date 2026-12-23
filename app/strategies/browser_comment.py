"""
Strategy Browser — acc comment lên bài (bài trong group / bài Page) bằng trình duyệt, có tag @Page.
Task 2 — D1 (đăng + tag), D2 (kiểm tra tag trong DOM), D3 (lỗi rõ ràng, không làm worker chết).

    res = await comment_with_browser(account, post_url, text)      # text chứa "{TAG}" (từ comment_gen)
    res = await comment_with_browser(account, post_url, text, dry_run=True)   # gõ + chọn tag, KHÔNG gửi

Luồng:
  1. Mở bài -> kiểm tra trang chặn acc / trang đăng nhập / bài không xem được
  2. Tìm ô bình luận (nếu ẩn thì bấm nút 'Bình luận' rồi tìm lại, cuộn dần)
  3. Gõ phần trước {TAG} -> gõ '@' + tên Page từng từ một, chờ danh sách gợi ý,
     chọn gợi ý khớp ĐÚNG tên Page (không khớp -> tag_failed, xoá ô, KHÔNG đăng)
  4. Gõ phần sau {TAG} -> Enter
  5. Tìm comment vừa đăng trong trang: có link trỏ tới Page (ID / ID hồ sơ / username / tên) -> tag_succeeded;
     lấy comment_url từ link có 'comment_id='

status: posted | dry_run | no_comment_box | tag_failed | blocked | account_checkpoint | not_logged_in
        | post_unavailable | not_confirmed | error
"""
from __future__ import annotations

import base64
import random
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

from loguru import logger

from app.ai.prompts import TAG_PLACEHOLDER
from app.browser.context import use_page
from app.browser.fb_account_check import detect_checkpoint
from app.config import get_settings

DEBUG_DIR = Path("test/debug")
DEBUG_DIR.mkdir(exist_ok=True, parents=True)

COMMENT_BOX_SEL = (
    'div[role="textbox"][contenteditable="true"][aria-label*="bình luận" i], '
    'div[role="textbox"][contenteditable="true"][aria-label*="comment" i], '
    'div[role="textbox"][contenteditable="true"][aria-placeholder*="bình luận" i], '
    'div[role="textbox"][contenteditable="true"][aria-placeholder*="comment" i]'
)
OPEN_COMMENT_BTN_RE = re.compile(r"^\s*(Bình luận|Viết bình luận|Comment|Leave a comment|Write a comment)\s*$", re.I)
SUGGESTION_SEL = '[role="listbox"] [role="option"], ul[role="listbox"] li'
BLOCKED_RE = re.compile(
    r"tạm thời bị chặn|bạn tạm thời không thể|không thể bình luận|bình luận của bạn không (?:được|thể) đăng"
    r"|chúng tôi đã gỡ bình luận|temporarily blocked|you can.t comment|couldn.t post|comment couldn.t be posted"
    r"|we removed your comment",
    re.I,
)
UNAVAILABLE_RE = re.compile(r"không xem được nội dung này|bạn hiện không xem được nội dung này|content isn.t available", re.I)
TYPE_DELAY = (35, 85)            # ms giữa 2 phím (ngẫu nhiên cho giống người)
SUGGESTION_WAIT_MS = 3500
CONFIRM_WAIT_MS = 12000
SETTLE_WAIT_MS = 25000           # comment mới hiện ở trạng thái "Đang viết..." (id client:...), chờ FB lưu xong
PENDING_RE = re.compile(r"Đang viết|Đang đăng|Posting|Writing", re.I)


@dataclass
class BrowserCommentResult:
    status: str
    comment_url: str | None = None
    comment_id: str | None = None
    tag_succeeded: bool = False
    error: str | None = None
    tag_detail: str = ""

    @property
    def success(self) -> bool:
        return self.status == "posted"


def _norm(s: str) -> str:
    return " ".join((s or "").split()).casefold()


async def _shot(page, name: str) -> None:
    try:
        await page.screenshot(path=str(DEBUG_DIR / f"{name}.png"))
    except Exception:
        pass


async def _popups_text(page) -> str:
    loc = page.locator('div[role="dialog"]:visible, div[role="alert"]:visible, div[role="alertdialog"]:visible')
    parts = []
    try:
        for i in range(min(await loc.count(), 4)):
            parts.append(" ".join((await loc.nth(i).inner_text()).split())[:160])
    except Exception:
        pass
    return " || ".join(p for p in parts if p)


async def _type(page, text: str) -> None:
    if text:
        await page.keyboard.type(text, delay=random.randint(*TYPE_DELAY))


# ------------------------------------------------------------------ bước 2: ô bình luận
async def _find_comment_box(page):
    """Ô bình luận đang hiển thị (ưu tiên ô trong dialog bài viết nếu có)."""
    boxes = page.locator(COMMENT_BOX_SEL)
    try:
        n = await boxes.count()
    except Exception:
        return None
    visible = []
    for i in range(n):
        b = boxes.nth(i)
        try:
            if await b.is_visible():
                visible.append(b)
        except Exception:
            continue
    if not visible:
        return None
    for b in visible:               # ô nằm trong dialog bài viết đứng trên cùng
        try:
            if await b.evaluate("el => !!el.closest('[role=\"dialog\"]')"):
                return b
        except Exception:
            pass
    return visible[0]


async def _open_comment_box(page):
    box = await _find_comment_box(page)
    if box:
        return box
    # Ô bị ẩn: bấm nút 'Bình luận' (reel / bài thu gọn), cuộn dần tìm
    for step in range(6):
        btns = page.locator('div[role="button"]:visible, span[role="button"]:visible, button:visible').filter(
            has_text=OPEN_COMMENT_BTN_RE)
        aria_btn = page.locator('[aria-label="Viết bình luận"]:visible, [aria-label="Bình luận"]:visible, '
                                '[aria-label="Leave a comment"]:visible, [aria-label="Comment"]:visible')
        for loc in (aria_btn, btns):
            try:
                if await loc.count():
                    await loc.first.click(timeout=4000)
                    await page.wait_for_timeout(1500)
                    if box := await _find_comment_box(page):
                        return box
            except Exception:
                pass
        await page.mouse.wheel(0, 700)
        await page.wait_for_timeout(1000)
        if box := await _find_comment_box(page):
            return box
    return None


# ------------------------------------------------------------------ bước 3: tag @Page
async def _pick_suggestion(page, page_name: str):
    """Chờ danh sách gợi ý, trả về option có tên khớp Page (None nếu không có)."""
    want = _norm(page_name)
    waited = 0
    while waited <= SUGGESTION_WAIT_MS:
        opts = page.locator(SUGGESTION_SEL)
        try:
            n = min(await opts.count(), 12)
            for i in range(n):
                o = opts.nth(i)
                if not await o.is_visible():
                    continue
                first_line = _norm((await o.inner_text()).split("\n")[0])
                if first_line == want or first_line.startswith(want):
                    return o
        except Exception:
            pass
        await page.wait_for_timeout(300)
        waited += 300
    return None


async def _suggestion_texts(page) -> list[str]:
    try:
        opts = page.locator(SUGGESTION_SEL)
        return [" ".join((await opts.nth(i).inner_text()).split())[:50] for i in range(min(await opts.count(), 6))]
    except Exception:
        return []


async def _insert_tag(page, page_name: str) -> tuple[bool, str]:
    """Gõ '@' + tên Page từng từ, chọn gợi ý khớp. Trả (thành công, ghi chú)."""
    words = page_name.split()
    await _type(page, "@")
    seen: list[str] = []
    for i, w in enumerate(words):
        await _type(page, ("" if i == 0 else " ") + w)
        if i < 1:                    # gõ ít nhất 2 từ rồi mới xét gợi ý
            continue
        opt = await _pick_suggestion(page, page_name)
        if opt is not None:
            try:
                await opt.click(timeout=4000)
            except Exception:
                await page.keyboard.press("Enter")
            await page.wait_for_timeout(600)
            return True, f"chọn gợi ý sau khi gõ {i + 1} từ"
        seen = await _suggestion_texts(page) or seen
    return False, "không thấy gợi ý khớp tên Page" + (f" (gợi ý có: {seen})" if seen else " (không hiện danh sách gợi ý)")


async def _clear_box(page, box) -> None:
    try:
        await box.click(timeout=3000)
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Delete")
        await page.keyboard.press("Escape")
    except Exception:
        pass


# ------------------------------------------------------------------ bước 5: tìm comment vừa đăng + kiểm tra tag
def _decode_comment_id(raw: str | None) -> str | None:
    """FB có lúc để comment_id dạng base64 ('comment:POSTID_CID') -> đổi về 'POSTID_CID' như Graph API."""
    if not raw or raw.isdigit() or raw.startswith("client:"):
        return raw
    try:
        txt = base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8")
    except Exception:
        return raw
    m = re.fullmatch(r"comment:(\d+_\d+)", txt)
    return m.group(1) if m else raw


def _clean_comment_url(href: str, post_url: str) -> tuple[str, str | None]:
    """Trả (link comment dựa trên link bài, comment_id). Không dùng page.url vì FB hay đổi thành profile.php."""
    q = parse_qs(urlparse(urljoin(post_url, href)).query)
    cid = _decode_comment_id((q.get("reply_comment_id") or q.get("comment_id") or [None])[0])
    if not cid:
        return "", None
    short = cid.split("_")[-1]
    return f"{post_url.split('?')[0]}?comment_id={short}", cid


async def _find_posted_comment(page, fragment: str):
    """Comment (article) cuối cùng có chứa đoạn chữ của mình."""
    frag = _norm(fragment)[:40]
    arts = page.locator('div[role="article"]')
    try:
        n = await arts.count()
    except Exception:
        return None
    for i in range(n - 1, -1, -1):
        a = arts.nth(i)
        try:
            if frag and frag in _norm(await a.inner_text()):
                return a
        except Exception:
            continue
    return None


# link KHÔNG phải tag: link giờ đăng / bài / ảnh / comment (vd '1 phút' -> /heybayfanpage/posts/...)
NOT_TAG_HREF_RE = re.compile(r"/posts/|/permalink|/photo|/videos?/|/reel/|story_fbid|comment_id|/groups/|/hashtag/", re.I)


def _is_profile_href(href: str, ident: str) -> bool:
    """href trỏ thẳng tới trang cá nhân/Page: /<id|username>[/][?...] hoặc profile.php?id=<id>."""
    path = urlparse(href).path.rstrip("/")
    if path.lower() == f"/{ident}".lower():
        return True
    return path.endswith("/profile.php") and parse_qs(urlparse(href).query).get("id", [""])[0] == ident


async def _check_tag_in(article, identifiers: list[str], page_name: str) -> tuple[bool, str]:
    links = await article.evaluate("""el => Array.from(el.querySelectorAll('a[href]')).map(a =>
        ({href: a.getAttribute('href') || '', text: (a.innerText || '').trim()}))""")
    return tag_in_links(links, identifiers, page_name)


def tag_in_links(links: list[dict], identifiers: list[str], page_name: str) -> tuple[bool, str]:
    """links = [{href, text}] của 1 comment -> (có tag Page không, ghi chú). Dùng chung với fb_comment_check."""
    want = _norm(page_name)
    cands = [l for l in links if not NOT_TAG_HREF_RE.search(l["href"])]
    for l in cands:                 # chữ của link đúng tên Page = tag (FB render tag thành link mang tên Page)
        if _norm(l["text"]) == want:
            return True, f"link tag '{l['text']}' -> {l['href'][:80]}"
    for l in cands:                 # tên hiển thị bị rút gọn: link trỏ thẳng tới Page
        if any(x and _is_profile_href(l["href"], x) for x in identifiers):
            return True, f"link tới Page '{l['text']}' -> {l['href'][:80]}"
    return False, "comment không có link tag tới Page" + (f" (link có: {[l['text'] for l in links][:5]})" if links else "")


async def _comment_url_in(article, post_url: str) -> tuple[str | None, str | None]:
    hrefs = await article.evaluate("el => Array.from(el.querySelectorAll('a[href*=\"comment_id=\"]')).map(a => a.getAttribute('href'))")
    for h in hrefs:
        url, cid = _clean_comment_url(h, post_url)
        if cid:
            return url, cid
    return None, None


# ------------------------------------------------------------------ hàm chính
async def comment_with_browser(account, post_url: str, text: str, dry_run: bool = False,
                               page_name: str | None = None, shared=None) -> BrowserCommentResult:
    s = get_settings()
    page_name = page_name or s.TAG_PAGE_NAME
    identifiers = s.tag_page_identifiers
    uid = account.fb_uid
    before, _, after = text.partition(TAG_PLACEHOLDER)
    has_tag = TAG_PLACEHOLDER in text

    async with use_page(account, shared) as (page, _):   # shared: phiên chung của cả việc (plan 1.4)
        try:
            # 1. Mở bài
            await page.goto(post_url, wait_until="domcontentloaded", timeout=45000)
            try:
                await page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            await page.wait_for_timeout(2500)
            await _shot(page, f"comment_1_post_{uid}")
            if cp := await detect_checkpoint(page):
                return BrowserCommentResult("account_checkpoint", error=f"Facebook chặn acc (mở bài): {cp}")
            body = await page.inner_text("body")
            html_low = (await page.content()).lower()
            if "caafbloginhomepageroot" in html_low or ("đăng nhập" in body.lower() and "quên mật khẩu" in body.lower()):
                return BrowserCommentResult("not_logged_in", error="trang đăng nhập (cookie hết hạn)")
            if UNAVAILABLE_RE.search(body):
                return BrowserCommentResult("post_unavailable", error="không xem được bài")

            # 2. Ô bình luận
            box = await _open_comment_box(page)
            if box is None:
                await _shot(page, f"comment_2_no_box_{uid}")
                return BrowserCommentResult("no_comment_box", error="không thấy ô bình luận (bài tắt bình luận / chưa vào group?)")
            await box.click(timeout=5000)
            await page.wait_for_timeout(500)

            # 3. Gõ + tag
            await _type(page, before.rstrip() + (" " if before.strip() else ""))
            tag_note = "nội dung không có {TAG}"
            if has_tag:
                ok, tag_note = await _insert_tag(page, page_name)
                if not ok:
                    await _shot(page, f"comment_3_tag_failed_{uid}")
                    await _clear_box(page, box)
                    return BrowserCommentResult("tag_failed", error=tag_note, tag_detail=tag_note)
            rest = after.lstrip() if has_tag else after
            if has_tag and rest:
                # FB thường tự thêm 1 dấu cách sau tag
                typed_so_far = await box.inner_text()
                ends_space = typed_so_far[-1:].isspace()
                if rest[0] in ",.!?…)":
                    if ends_space:   # bỏ dấu cách FB tự thêm để không thành "Heybay ,"
                        await page.keyboard.press("Backspace")
                elif not ends_space:
                    rest = " " + rest
            await _type(page, rest)
            await page.wait_for_timeout(500)
            await _shot(page, f"comment_4_typed_{uid}")

            if dry_run:
                typed = " ".join((await box.inner_text()).split())
                await _clear_box(page, box)
                return BrowserCommentResult("dry_run", tag_succeeded=has_tag, tag_detail=f"{tag_note} | ô đã gõ: {typed[:120]}")

            # 4. Gửi
            await page.keyboard.press("Enter")

            # 5. Xác nhận: comment xuất hiện / bị chặn / trang chặn acc
            fragment = max((before.strip(), after.strip()), key=len)
            waited, article = 0, None
            while waited <= CONFIRM_WAIT_MS:
                await page.wait_for_timeout(1000)
                waited += 1000
                popups = await _popups_text(page)
                if m := BLOCKED_RE.search(popups):
                    await _shot(page, f"comment_5_blocked_{uid}")
                    return BrowserCommentResult("blocked", error=f"Facebook chặn bình luận: {m.group(0)} | {popups[:150]}")
                if cp := await detect_checkpoint(page):
                    return BrowserCommentResult("account_checkpoint", error=f"Facebook chặn acc (sau khi gửi): {cp}")
                article = await _find_posted_comment(page, fragment)
                if article is not None:
                    break
            if article is None:
                await _shot(page, f"comment_5_after_{uid}")
                return BrowserCommentResult("not_confirmed", error="đã gửi nhưng không thấy comment xuất hiện")

            # 6. Chờ FB lưu xong: hết "Đang viết...", có comment_id thật (không phải client:...) thì tag mới thành link
            url = cid = None
            settled, waited = False, 0
            while waited <= SETTLE_WAIT_MS:
                article = await _find_posted_comment(page, fragment) or article
                try:
                    pending = bool(PENDING_RE.search(await article.inner_text()))
                except Exception:
                    pending = True
                url, cid = await _comment_url_in(article, post_url)
                if not pending and cid and not cid.startswith("client:"):
                    settled = True
                    break
                await page.wait_for_timeout(1000)
                waited += 1000
            await _shot(page, f"comment_5_after_{uid}")
            if not settled:
                note = "FB chưa lưu xong comment (vẫn 'Đang viết...' / id tạm) — cần verify lại sau"
                logger.warning(f"browser_comment {uid}: {note}")
                return BrowserCommentResult("posted", comment_url=None, comment_id=None, tag_succeeded=False,
                                            tag_detail=note)

            tag_ok, tag_detail = await _check_tag_in(article, identifiers, page_name) if has_tag else (False, "không tag")
            logger.info(f"browser_comment {uid}: posted {cid or '?'} | tag={tag_ok} ({tag_detail})")
            return BrowserCommentResult("posted", comment_url=url, comment_id=cid, tag_succeeded=tag_ok, tag_detail=tag_detail)

        except Exception as e:
            logger.exception(f"browser_comment error {uid}")
            await _shot(page, f"comment_error_{uid}")
            try:
                if cp := await detect_checkpoint(page):
                    return BrowserCommentResult("account_checkpoint", error=f"Facebook chặn acc: {cp}")
            except Exception:
                pass
            return BrowserCommentResult("error", error=str(e)[:250])
