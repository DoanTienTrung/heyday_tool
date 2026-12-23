"""
Kiểm tra comment bằng MỘT ACC KHÁC (acc xem) — Task 2, G2. CHỈ ĐỌC: mở link comment, không bấm/gõ gì.

Vì sao cần: token Page không đọc được comment do acc đăng (bài #45: 7 comment, Graph chỉ trả 5 của Page),
và không đọc được bài trong group. Acc xem nhìn như người ngoài: thấy comment -> còn hiện với mọi người.

    res = await check_comments(viewer, [(comment_url, comment_id), ...])     # 1 lần mở trình duyệt cho nhiều comment
    res[0].verdict, res[0].tag_ok, res[0].note

verdict:
  visible           thấy comment (tag_ok = có link tag tới Page không)
  not_visible       bài mở được, khu vực bình luận đã hiện (có comment khác), nhưng KHÔNG thấy comment này
                    -> người khác không thấy: bị ẩn HOẶC đã xoá (acc xem không phân biệt được)
  post_unavailable  acc xem không xem được bài (bài bị xoá / group riêng tư mà acc xem chưa vào)
  checkpoint        Facebook chặn acc xem  -> dừng, không kết luận gì về comment
  logged_out        acc xem bị đăng xuất   -> dừng, không kết luận gì về comment
  unknown           không đủ chắc để kết luận (chưa thấy comment nào hiện, trang lỗi...) -> giữ nguyên trạng thái
"""
from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from loguru import logger

from app.browser.context import browser_context, cookies_logged_in
from app.browser.fb_account_check import detect_checkpoint
from app.config import get_settings
from app.strategies.browser_comment import UNAVAILABLE_RE, _clean_comment_url, _decode_comment_id, tag_in_links

DEBUG_DIR = Path("test/debug")
FIND_WAIT_MS = 12000          # chờ comment hiện ra (FB tải bình luận chậm, có khi phải cuộn)
LOAD_WAIT_MS = 2500
STOP_VERDICTS = ("checkpoint", "logged_out")     # acc xem hỏng -> không kiểm tra tiếp các comment sau
DELAY_RANGE_S = (6.0, 10.0)                      # nghỉ giữa 2 comment cho giống người

# Mỗi link có 'comment_id=' -> (href, số thứ tự comment chứa nó). Comment chứa link = div[role=article] GẦN NHẤT
# (bài viết cũng là 1 article bọc ngoài, nên phải lấy cái gần nhất, không lấy cái ngoài cùng).
_CMT_LINKS_JS = """() => {
  const arts = Array.from(document.querySelectorAll('div[role="article"]'));
  return Array.from(document.querySelectorAll('a[href*="comment_id="]')).map(a => {
    const art = a.closest('div[role="article"]');
    return {href: a.getAttribute('href') || '', idx: art ? arts.indexOf(art) : -1};
  });
}"""
# Link của RIÊNG 1 comment: bỏ link nằm trong comment trả lời lồng bên trong (tag trong reply không tính)
_OWN_LINKS_JS = """el => Array.from(el.querySelectorAll('a[href]'))
  .filter(a => a.closest('div[role="article"]') === el)
  .map(a => ({href: a.getAttribute('href') || '', text: (a.innerText || '').trim()}))"""


@dataclass
class CommentCheckResult:
    verdict: str
    tag_ok: bool | None = None
    note: str = ""


def short_comment_id(comment_url: str | None, comment_id: str | None) -> str | None:
    """Phần số cuối của comment id ('POSTID_CID' -> 'CID'); lấy từ comment_id, không có thì từ link."""
    cid = comment_id
    if not cid and comment_url:
        q = parse_qs(urlparse(comment_url).query)
        cid = _decode_comment_id((q.get("reply_comment_id") or q.get("comment_id") or [None])[0])
    if not cid or cid.startswith("client:"):
        return None
    return cid.split("_")[-1]


async def _shot(page, name: str) -> None:
    try:
        DEBUG_DIR.mkdir(exist_ok=True, parents=True)
        await page.screenshot(path=str(DEBUG_DIR / f"{name}.png"))
    except Exception:
        pass


async def _blocked_state(page, context, fb_uid: str) -> CommentCheckResult | None:
    """Trang chặn acc / trang đăng nhập / bài không xem được -> kết quả; bình thường -> None."""
    if cp := await detect_checkpoint(page):
        return CommentCheckResult("checkpoint", note=f"Facebook chặn acc xem: {cp}")
    if reason := cookies_logged_in(fb_uid, await context.cookies("https://www.facebook.com")):
        return CommentCheckResult("logged_out", note=f"acc xem bị đăng xuất ({reason})")
    try:
        body = await page.inner_text("body", timeout=5000)
        html_low = (await page.content()).lower()
    except Exception:
        body, html_low = "", ""
    if "caafbloginhomepageroot" in html_low or ("đăng nhập" in body.lower() and "quên mật khẩu" in body.lower()):
        return CommentCheckResult("logged_out", note="acc xem đang ở trang đăng nhập")
    if UNAVAILABLE_RE.search(body):
        return CommentCheckResult("post_unavailable", note="acc xem không xem được bài")
    return None


async def _scan(page, comment_url: str, short: str) -> tuple[int | None, int]:
    """(số thứ tự article của comment cần tìm hoặc None, số comment KHÁC đang hiện)."""
    links = await page.evaluate(_CMT_LINKS_JS)
    target, others = None, set()
    for l in links:
        _, cid = _clean_comment_url(l["href"], comment_url)
        if not cid or cid.startswith("client:"):
            continue
        if cid.split("_")[-1] == short:
            if l["idx"] >= 0 and target is None:
                target = l["idx"]
        else:
            others.add(cid.split("_")[-1])
    return target, len(others)


async def check_on_page(page, context, fb_uid: str, comment_url: str, comment_id: str | None,
                        identifiers: list[str], page_name: str) -> CommentCheckResult:
    """Kiểm tra 1 comment trên trang đang mở của acc xem."""
    short = short_comment_id(comment_url, comment_id)
    if not comment_url or not short:
        return CommentCheckResult("unknown", note="comment chưa có link / id — không kiểm tra được")
    try:
        await page.goto(comment_url, wait_until="domcontentloaded", timeout=45000)
    except Exception as e:
        return CommentCheckResult("unknown", note=f"mở link lỗi: {type(e).__name__}")
    try:
        await page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    await page.wait_for_timeout(LOAD_WAIT_MS)
    if blocked := await _blocked_state(page, context, fb_uid):
        return blocked

    target, n_others, waited = None, 0, 0
    while True:
        target, n_others = await _scan(page, comment_url, short)
        if target is not None or waited >= FIND_WAIT_MS:
            break
        if waited and waited % 3000 == 0:                    # thỉnh thoảng cuộn để FB tải thêm bình luận
            await page.mouse.wheel(0, 700)
        await page.wait_for_timeout(1000)
        waited += 1000

    if target is None:
        if blocked := await _blocked_state(page, context, fb_uid):   # bị chặn giữa chừng
            return blocked
        if n_others == 0:
            await _shot(page, f"cmtcheck_{short}_unknown")
            return CommentCheckResult("unknown", note="chưa thấy comment nào hiện trên bài — chưa đủ chắc để kết luận")
        await _shot(page, f"cmtcheck_{short}_not_visible")
        return CommentCheckResult("not_visible",
                                  note=f"acc xem thấy {n_others} comment khác nhưng không thấy comment này "
                                       "(bị ẩn hoặc đã xoá)")

    art = page.locator('div[role="article"]').nth(target)
    tag_ok, tag_note = tag_in_links(await art.evaluate(_OWN_LINKS_JS), identifiers, page_name)
    return CommentCheckResult("visible", tag_ok=tag_ok, note=f"acc xem thấy comment; {tag_note}")


async def check_comments(viewer, items: list[tuple[str | None, str | None]], delay_range=DELAY_RANGE_S,
                         page_name: str | None = None, identifiers: list[str] | None = None,
                         headless: bool = True) -> list[CommentCheckResult]:
    """Dùng acc xem kiểm tra lần lượt nhiều comment (cùng 1 trình duyệt). items = [(comment_url, comment_id)].
    Luôn trả đủ len(items) kết quả; acc xem bị chặn/đăng xuất thì các comment còn lại = 'unknown'."""
    s = get_settings()
    page_name = page_name or s.TAG_PAGE_NAME
    identifiers = s.tag_page_identifiers if identifiers is None else identifiers
    results: list[CommentCheckResult] = []
    async with browser_context(viewer, headless=headless) as (page, context):
        for i, (url, cid) in enumerate(items):
            if results and results[-1].verdict in STOP_VERDICTS:
                results.append(CommentCheckResult("unknown", note=f"chưa kiểm tra — acc xem gặp '{results[-1].verdict}'"))
                continue
            if i:
                await asyncio.sleep(random.uniform(*delay_range))
            try:
                res = await check_on_page(page, context, viewer.fb_uid, url, cid, identifiers, page_name)
            except Exception as e:
                logger.exception(f"fb_comment_check {viewer.fb_uid}: lỗi khi kiểm tra {url}")
                res = CommentCheckResult("unknown", note=f"lỗi khi kiểm tra: {type(e).__name__}: {str(e)[:120]}")
            logger.info(f"fb_comment_check {viewer.fb_uid}: {url} -> {res.verdict} ({res.note[:100]})")
            results.append(res)
    return results
