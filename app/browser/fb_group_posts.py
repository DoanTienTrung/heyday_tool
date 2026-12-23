"""
Tìm bài trong group để comment (Task 2 — F2, cách 2) — CHỈ ĐỌC, không đăng / bấm gì ngoài cuộn và rê chuột.

Acc (đã vào group) mở group ở chế độ "bài mới nhất", cuộn vài lần, đọc các bài cấp ngoài:
  link bài (/groups/<id>/posts/<pid> — FB chỉ điền link thật khi rê chuột vào giờ đăng),
  người đăng (tên + uid), đoạn chữ, có phải bài share/tag Page HeyDay không.
Lọc và lưu vào DB ở app/scheduler/group_post_finder.py.
"""
import re
from pathlib import Path
from urllib.parse import urljoin

from loguru import logger

from app.browser.context import browser_context
from app.browser.fb_account_check import detect_checkpoint
from app.config import get_settings

DEBUG_DIR = Path("test/debug")
FB = "https://www.facebook.com"
GROUP_POST_LINK_RE = re.compile(r"/groups/([^/?#]+)/(?:posts|permalink)/(\d+)")
FEED_ITEM_SEL = 'div[role="feed"] > div, div[aria-posinset]'
NOT_MEMBER_RE = re.compile(r"Tham gia nhóm|Join group|Đây là nhóm riêng tư|This group is private", re.I)
MAX_HOVER_PER_ITEM = 8

# Đọc 1 khung bài (chạy trong trình duyệt). Trả null nếu khung lồng trong khung khác / không có chữ.
_JS_READ_ITEM = r"""
(n) => {
  const sel = 'div[role="feed"] > div, div[aria-posinset]';
  if (n.parentElement && n.parentElement.closest(sel)) return null;
  const txt = el => ((el && el.innerText) || '').trim();
  const msgEl = n.querySelector('[data-ad-preview="message"], [data-ad-comet-preview="message"]');
  let message = txt(msgEl);
  if (!message) {           // dự phòng: khối chữ dir=auto dài nhất (không nằm trong bình luận)
    const blocks = Array.from(n.querySelectorAll('div[dir="auto"]'))
      .filter(d => !d.closest('[role="article"] [role="article"]'))
      .map(txt).filter(t => t.length > 0);
    message = blocks.sort((a, b) => b.length - a.length)[0] || '';
  }
  const authorA = n.querySelector('[data-ad-rendering-role="profile_name"] a, h2 a, h3 a, h4 a, strong a');
  const links = Array.from(n.querySelectorAll('a[href]')).map(a => ({
    href: a.getAttribute('href') || '', text: txt(a).slice(0, 80)}));
  return {
    message: message.slice(0, 1500),
    author: txt(authorA).split('\n')[0].slice(0, 120),
    author_href: authorA ? (authorA.getAttribute('href') || '') : '',
    links: links.slice(0, 60),
    full: txt(n).slice(0, 600),
  };
}
"""


def _uid_from_href(href: str) -> str | None:
    m = re.search(r"/user/(\d+)", href or "") or re.search(r"[?&]id=(\d+)", href or "")
    return m.group(1) if m else None


def _norm(s: str) -> str:
    return " ".join((s or "").split()).lower()


async def _shot(page, name: str) -> None:
    try:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(DEBUG_DIR / f"{name}.png"))
    except Exception:
        pass


async def _permalink(page, item, links: list[dict]) -> str | None:
    """Link bài: có sẵn trong href thì lấy; không thì rê chuột vào các link giờ đăng để FB điền href thật."""
    for l in links:
        if GROUP_POST_LINK_RE.search(l["href"]):
            return l["href"]
    anchors = item.locator('a[href="#"], a[href*="__cft__"], a[role="link"][href^="https://www.facebook.com/groups/"]')
    n = min(await anchors.count(), MAX_HOVER_PER_ITEM)
    for i in range(n):
        a = anchors.nth(i)
        try:
            await a.hover(timeout=1500)
            await page.wait_for_timeout(250)
            href = await a.get_attribute("href") or ""
        except Exception:
            continue
        if GROUP_POST_LINK_RE.search(href):
            return href
    return None


async def find_group_posts(account, group_url: str, max_items: int = 10, scrolls: int = 5,
                           headless: bool = True) -> dict:
    """
    Trả về {"status": ok | not_member | checkpoint | error, "posts": [...], "note": str}
    Mỗi post: {url, fb_group_id, post_id, author, author_uid, text, is_page_share}
    """
    s = get_settings()
    page_name = _norm(s.TAG_PAGE_NAME)
    page_ids = s.tag_page_identifiers
    uid = account.fb_uid
    sep = "&" if "?" in group_url else "?"
    url = f"{group_url.rstrip('/')}{sep}sorting_setting=CHRONOLOGICAL"
    posts: list[dict] = []
    seen: set[str] = set()

    async with browser_context(account, headless=headless) as (page, _):
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            try:
                await page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            await page.wait_for_timeout(3000)
            if cp := await detect_checkpoint(page):
                return {"status": "checkpoint", "posts": [], "note": cp}
            await page.keyboard.press("Escape")
            await _shot(page, f"gposts_1_open_{uid}")

            items = page.locator(FEED_ITEM_SEL)
            idx = 0
            for rnd in range(scrolls + 1):
                count = await items.count()
                while idx < count and len(posts) < max_items:
                    item = items.nth(idx)
                    idx += 1
                    try:
                        info = await item.evaluate(_JS_READ_ITEM)
                    except Exception:
                        continue
                    if not info:
                        continue
                    href = await _permalink(page, item, info["links"])
                    if not href:
                        logger.debug(f"gposts {uid}: bỏ 1 bài không lấy được link ({info['full'][:60]!r})")
                        continue
                    m = GROUP_POST_LINK_RE.search(href)
                    gid, pid = m.group(1), m.group(2)
                    if pid in seen:
                        continue
                    seen.add(pid)
                    hrefs = " ".join(l["href"] for l in info["links"])
                    is_page = page_name in _norm(info["full"]) or any(
                        x and (f"/{x}" in hrefs or f"id={x}" in hrefs) for x in page_ids)
                    posts.append({
                        "url": urljoin(FB, f"/groups/{gid}/posts/{pid}/"),
                        "fb_group_id": gid,
                        "post_id": pid,
                        "author": info["author"],
                        "author_uid": _uid_from_href(info["author_href"]),
                        "text": info["message"],
                        "is_page_share": bool(is_page),
                    })
                if len(posts) >= max_items or rnd == scrolls:
                    break
                await page.mouse.wheel(0, 1600)
                await page.wait_for_timeout(2200)

            await _shot(page, f"gposts_2_done_{uid}")
            if not posts:
                body = await page.inner_text("body")
                if NOT_MEMBER_RE.search(body) and await items.count() == 0:
                    return {"status": "not_member", "posts": [], "note": "acc chưa vào group / group riêng tư"}
                return {"status": "ok", "posts": [], "note": f"không đọc được bài nào ({await items.count()} khung)"}
            logger.info(f"gposts {uid}: đọc được {len(posts)} bài ở {group_url}")
            return {"status": "ok", "posts": posts, "note": ""}
        except Exception as e:
            logger.exception(f"gposts error {uid}")
            await _shot(page, f"gposts_error_{uid}")
            try:
                if cp := await detect_checkpoint(page):
                    return {"status": "checkpoint", "posts": posts, "note": cp}
            except Exception:
                pass
            return {"status": "error", "posts": posts, "note": str(e)[:250]}
