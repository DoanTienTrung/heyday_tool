"""
Kiểm tra trạng thái bài đã share vào group — CHỈ ĐỌC, không đăng/bấm gì.

Acc mở https://www.facebook.com/groups/<id>/my_pending_content ("Nội dung của bạn"):
  - bài còn trong mục "Đang chờ"          -> pending_approval
  - sidebar "Bị từ chối  N bài viết"      -> rejected_by_group
  - sidebar "Đã gỡ  N bài viết"           -> removed_by_group
Không thấy gì thì mở trang "Bài viết trong nhóm" của chính acc: /groups/<id>/user/<uid>/
  - có bài trỏ tới Page gốc                -> posted (đã hiển thị công khai)
  Trang này KHÔNG hiện bài đang chờ duyệt (đã kiểm tra 23/12: share#86 chờ duyệt -> "Không có bài viết mới",
  share#112 đã duyệt -> có bài, link tới heybayfanpage). Tab "Đã đăng" thì không tin được: share#112 đã
  hiện công khai mà tab vẫn trống, sidebar cũng không còn hiện số "N bài viết".
Vẫn không thấy thì mở trang group tìm banner "Đang chờ quản trị viên phê duyệt".
"""
import re
from pathlib import Path

from app.browser.context import use_page
from app.config import get_settings
from app.browser.fb_share import PENDING_APPROVAL_RE
from app.browser.fb_account_check import checkpoint_reason_from_text

DEBUG_DIR = Path("test/debug")
SOURCE_KEYWORD = "heybay"     # tên Page gốc, xuất hiện trong bài share

# Kết quả có thể ghi thẳng vào Share.status
FINAL_VERDICTS = ("pending_approval", "rejected_by_group", "removed_by_group", "posted")


def _count_re(label: str):
    """Khớp 'label [chỉ báo nội dung mới] N bài viết' (FB chèn dòng ẩn giữa nhãn và số)."""
    return re.compile(label + r"\s+(?:chỉ báo nội dung mới\s+)?[1-9]\d* bài viết")


async def _open(page, url: str) -> str:
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)
    try:
        await page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    await page.wait_for_timeout(3500)
    for _ in range(2):                       # đóng popup chào mừng nếu có
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(400)
    return (await page.inner_text("body")).lower()


# Bài của acc trên trang "Bài viết trong nhóm": có link tới Page gốc, hoặc chữ chứa từ khoá Page.
# Chỉ xét trong khung bài (aria-posinset / article), không xét cả body để tên group chứa "heybay" không gây nhầm.
# Khung bài khớp được đánh dấu data-hd-own="1" để lấy link bài ngay sau đó.
_OWN_POST_JS = """([ids, kw]) => {
  const items = [...document.querySelectorAll('div[aria-posinset], div[role="feed"] > div, div[role="article"]')]
    .filter(a => !a.parentElement.closest('div[aria-posinset], div[role="article"]'));
  for (const a of items) {
    const hrefs = [...a.querySelectorAll('a[href]')].map(x => (x.getAttribute('href') || '').toLowerCase());
    let how = null;
    if (hrefs.some(h => ids.some(id => h.includes(id)))) how = 'link';
    else if ((a.innerText || '').toLowerCase().includes(kw)) how = 'text';
    if (how) { a.setAttribute('data-hd-own', '1'); return how; }
  }
  return null;
}"""

# Link bài trong group: /groups/<id|tên>/posts/<số> hoặc /groups/<id|tên>/permalink/<số>
GROUP_POST_URL_RE = re.compile(r"/groups/([^/?#]+)/(?:posts|permalink)/(\d+)")
_OWN_LINKS_JS = """() => [...document.querySelectorAll('[data-hd-own="1"] a[href]')].map(a => a.href)"""


def group_post_url(href: str | None) -> str | None:
    """Chuẩn hoá về https://www.facebook.com/groups/<g>/posts/<id>/ ; không phải link bài group thì None."""
    m = GROUP_POST_URL_RE.search(href or "")
    return f"https://www.facebook.com/groups/{m.group(1)}/posts/{m.group(2)}/" if m else None


async def _find_own_post(page, source_keyword: str) -> str | None:
    """Trả về 'link'/'text' nếu thấy bài trỏ tới Page gốc trên trang đang mở, ngược lại None."""
    ids = [x.lower() for x in get_settings().tag_page_identifiers]
    for _ in range(3):                       # bài có thể tải chậm: cuộn thêm rồi xem lại
        found = await page.evaluate(_OWN_POST_JS, [ids, source_keyword.lower()])
        if found:
            return found
        await page.mouse.wheel(0, 1200)
        await page.wait_for_timeout(2500)
    return None


async def _own_post_link(page) -> str | None:
    """Link bài của khung đã đánh dấu. FB thường để href='#' ở mốc thời gian tới khi rê chuột vào,
    nên đọc 1 lần, chưa có thì rê chuột qua các link trong khung rồi đọc lại. Không bấm gì.
    Lỗi gì cũng trả None: không lấy được link thì vẫn giữ kết luận 'posted'."""
    try:
        return await _own_post_link_inner(page)
    except Exception:
        return None


async def _own_post_link_inner(page) -> str | None:
    for attempt in range(2):
        for href in await page.evaluate(_OWN_LINKS_JS):
            if url := group_post_url(href):
                return url
        if attempt == 0:
            links = page.locator('[data-hd-own="1"] a[href]')
            for i in range(min(await links.count(), 25)):
                try:
                    await links.nth(i).hover(timeout=1000)
                except Exception:
                    pass
            await page.wait_for_timeout(500)
    return None


def record_verify(share, verdict: str, post_url: str | None, now) -> None:
    """Ghi lại 1 lần kiểm tra vào Share (chưa commit): đếm lượt, có kết luận thì ghi verified_at,
    có link bài thì thay share_url nếu share_url đang không phải link bài (vd. chỉ là link group)."""
    share.verify_attempts = (share.verify_attempts or 0) + 1
    if verdict in FINAL_VERDICTS:
        share.verified_at = now
    if post_url and not group_post_url(share.share_url):
        share.share_url = post_url


def _checkpoint(page, body: str) -> str | None:
    if "/checkpoint" in page.url:
        return f"chuyển tới {page.url[:80]}"
    return checkpoint_reason_from_text(body)


async def check_share_status(account, fb_group_id: str, tag: str,
                             source_keyword: str = SOURCE_KEYWORD, shared=None) -> tuple[str, str, str | None]:
    """Trả về (verdict, note, post_url). verdict: FINAL_VERDICTS | checkpoint | not_found | error.
    checkpoint = Facebook đang chặn acc (bắt xác minh người thật) -> không kết luận được gì về bài.
    post_url = link bài trong group khi thấy bài ở trang 'Bài viết trong nhóm' của acc, còn lại None."""
    out: dict = {}
    verdict, note = await _check(account, fb_group_id, tag, source_keyword, out, shared)
    return verdict, note, out.get("post_url")


async def _check(account, fb_group_id: str, tag: str, source_keyword: str, out: dict,
                 shared=None) -> tuple[str, str]:
    DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    base = f"https://www.facebook.com/groups/{fb_group_id}"
    async with use_page(account, shared) as (page, _):   # shared: phiên chung của cả việc (plan 1.4)
        try:
            body = await _open(page, f"{base}/my_pending_content")
            await page.screenshot(path=str(DEBUG_DIR / f"verify_{tag}_pending.png"))
            if cp := _checkpoint(page, body):
                return "checkpoint", f"Facebook chặn acc: {cp}"
            if source_keyword in body:
                return "pending_approval", "thấy bài trong my_pending_content"
            if _count_re("bị từ chối").search(body):
                return "rejected_by_group", "bài nằm ở mục 'Bị từ chối'"
            if _count_re("đã gỡ").search(body):
                return "removed_by_group", "bài nằm ở mục 'Đã gỡ'"
            posted_count = bool(_count_re("đã đăng").search(body))

            if member_uid := getattr(account, "fb_uid", None):
                body = await _open(page, f"{base}/user/{member_uid}/")
                if cp := _checkpoint(page, body):
                    return "checkpoint", f"Facebook chặn acc: {cp}"
                found = await _find_own_post(page, source_keyword)
                await page.screenshot(path=str(DEBUG_DIR / f"verify_{tag}_member.png"))
                if found:
                    out["post_url"] = await _own_post_link(page)
                    return "posted", (f"thấy bài ở trang 'Bài viết trong nhóm' của acc ({found} tới Page)"
                                      + ("" if out["post_url"] else ", chưa lấy được link bài"))
            if posted_count:
                return "posted", "có bài ở mục 'Đã đăng' (đã hiển thị công khai)"

            body = await _open(page, base)
            await page.screenshot(path=str(DEBUG_DIR / f"verify_{tag}_group.png"))
            if cp := _checkpoint(page, body):
                return "checkpoint", f"Facebook chặn acc: {cp}"
            if PENDING_APPROVAL_RE.search(body):
                return "pending_approval", "thấy banner chờ phê duyệt ở trang group"
            return "not_found", "không thấy bằng chứng (xem ảnh verify_*.png)"
        except Exception as e:
            return "error", str(e)[:150]
