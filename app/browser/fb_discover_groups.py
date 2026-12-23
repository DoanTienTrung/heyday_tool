"""
Discovery group public từ Facebook search bằng acc seed.
Fix: xử lý cả URL đầy đủ lẫn relative path; strip query; detect public/private tốt hơn.
"""
import re
from urllib.parse import quote
from loguru import logger

from app.browser.context import browser_context

SEARCH_URL_TEMPLATE = "https://www.facebook.com/search/groups/?q={keyword}"

BLOCKED_PATHS = {"feed", "discover", "create", "browse", "invites",
                 "your_groups", "joins", "search", "categories"}


async def discover_groups(account, keyword: str, max_groups: int = 20) -> dict:
    """
    Search group theo từ khóa, trả về list group.

    Return:
      {"groups": [{"fb_group_id", "name", "url", "is_numeric_id",
                   "is_public", "is_private", "members_text", "keyword"}]}
      hoặc {"error": "..."}
    """
    results = []
    search_url = SEARCH_URL_TEMPLATE.format(keyword=quote(keyword))

    async with browser_context(account, headless=True) as (page, _):
        try:
            await page.goto(search_url, wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(5000)

            body_low = (await page.inner_text("body")).lower()
            if any(k in body_low for k in [
                "đăng nhập vào facebook", "log in to facebook", "email hoặc số di động"
            ]):
                return {"error": "not_logged_in"}

            # Scroll load thêm
            for _ in range(5):
                await page.mouse.wheel(0, 800)
                await page.wait_for_timeout(2000)

            groups_raw = await page.evaluate("""() => {
                const results = [];
                const seen = new Set();
                const blocked = ['feed', 'discover', 'create', 'browse', 'invites',
                                 'your_groups', 'joins', 'search', 'categories'];

                const anchors = document.querySelectorAll('a[href]');

                for (const a of anchors) {
                    let href = a.getAttribute('href') || '';
                    if (!href.includes('/groups/')) continue;

                    // Chuẩn hoá path: URL đầy đủ → pathname; relative giữ nguyên
                    let path = href;
                    if (path.startsWith('http')) {
                        try {
                            path = new URL(path).pathname;
                        } catch (e) {
                            continue;
                        }
                    }
                    // Strip query và hash
                    path = path.split('?')[0].split('#')[0];

                    // Match /groups/<idOrVanity>
                    const m = path.match(/^\\/groups\\/([^\\/]+)/);
                    if (!m) continue;

                    const idOrVanity = m[1];
                    if (blocked.includes(idOrVanity.toLowerCase())) continue;
                    if (seen.has(idOrVanity)) continue;
                    seen.add(idOrVanity);

                    // Tìm card cha (article hoặc container)
                    let card = a.closest('[role="article"]') || a.closest('[role="listitem"]');
                    if (!card) {
                        let cur = a;
                        for (let i = 0; i < 6 && cur; i++) {
                            cur = cur.parentElement;
                            if (cur) {
                                const t = cur.innerText || '';
                                if (t.length > 60 && t.length < 3000) {
                                    card = cur;
                                    break;
                                }
                            }
                        }
                    }

                    const cardText = card ? (card.innerText || '') : '';

                    // Tên group: ưu tiên text của anchor; fallback dòng đầu card
                    let name = (a.innerText || '').trim().split('\\n')[0].trim();
                    if (!name || name.length < 3 || /^tham gia$/i.test(name)) {
                        const lines = cardText.split('\\n').map(s => s.trim()).filter(s => s.length > 3);
                        name = lines[0] || '';
                    }

                    // Detect public/private
                    const isPublic = /công khai|public group/i.test(cardText);
                    const isPrivate = /riêng tư|private group/i.test(cardText);

                    // Members text
                    let members = '';
                    const mm = cardText.match(/([\\d.,]+\\s*(?:K|M|N|nghìn|triệu)?)\\s*(?:thành viên|members)/i);
                    if (mm) members = mm[0];

                    results.push({
                        idOrVanity: idOrVanity,
                        name: name,
                        is_public: isPublic,
                        is_private: isPrivate,
                        members_text: members,
                    });
                }

                return results;
            }""")

            logger.info(f"Raw groups found for '{keyword}': {len(groups_raw)}")

            for g in groups_raw[:max_groups]:
                id_or_vanity = g["idOrVanity"]
                results.append({
                    "fb_group_id": id_or_vanity,
                    "name": g["name"],
                    "url": f"https://www.facebook.com/groups/{id_or_vanity}/",
                    "is_numeric_id": id_or_vanity.isdigit(),
                    "is_public": g.get("is_public", False),
                    "is_private": g.get("is_private", False),
                    "members_text": g.get("members_text", ""),
                    "keyword": keyword,
                })

            return {"groups": results}

        except Exception as e:
            logger.exception("discover_groups error")
            return {"error": str(e)[:200]}