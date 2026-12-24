"""
Scrape N bài mới nhất từ Page qua Graph API.
Nhanh hơn DOM scraping — chỉ 1-2 giây/lần, không cần browser.

Cần:
  FB_PAGE_ID (numeric page ID)
  FB_PAGE_ACCESS_TOKEN (long-lived Page Access Token)
"""
import re
from urllib.parse import urljoin

import httpx
from loguru import logger
from app.redact import redact

API_VERSION = "v20.0"
GRAPH_BASE = f"https://graph.facebook.com/{API_VERSION}"
FB_BASE = "https://www.facebook.com"

# Rút id định danh từ URL để chống trùng (cùng bài -> cùng khóa dù lấy từ endpoint nào)
_KEY_PATTERNS = [
    ("reel", re.compile(r"/reel/(\d+)")),
    ("post", re.compile(r"/posts/(\d+)")),
    ("video", re.compile(r"/videos/(\d+)")),
    ("story", re.compile(r"story_fbid=(\d+)")),
]


def _normalize_url(url: str) -> str:
    """Ghép tên miền cho URL tương đối (vd '/reel/123/' -> 'https://www.facebook.com/reel/123/')."""
    if not url:
        return ""
    return urljoin(FB_BASE, url)


def _canonical_key(url: str) -> str:
    """
    Khóa chống trùng rút từ URL. Cùng một bài/Reel -> cùng khóa, dù URL tuyệt đối hay tương đối,
    dù lấy từ endpoint /posts hay /videos. Không khớp mẫu nào -> dùng chính URL làm khóa.
    """
    for kind, pat in _KEY_PATTERNS:
        m = pat.search(url)
        if m:
            return f"{kind}:{m.group(1)}"
    return url


async def resolve_page_id(access_token: str, vanity: str | None = None) -> dict:
    """Resolve page ID từ token qua /me. Fallback thử vanity name nếu /me fail."""
    async with httpx.AsyncClient(timeout=30) as client:
        try:
            resp = await client.get(
                f"{GRAPH_BASE}/me",
                params={"fields": "id,name,username", "access_token": access_token},
            )
            data = resp.json()
            if "error" not in data and data.get("id"):
                return {
                    "page_id": data["id"],
                    "name": data.get("name"),
                    "username": data.get("username"),
                }
        except Exception as e:
            logger.debug(f"/me failed: {e}")

        if vanity:
            try:
                resp = await client.get(
                    f"{GRAPH_BASE}/{vanity}",
                    params={"fields": "id,name,username", "access_token": access_token},
                )
                data = resp.json()
                if "error" not in data and data.get("id"):
                    return {
                        "page_id": data["id"],
                        "name": data.get("name"),
                        "username": data.get("username"),
                    }
            except Exception as e:
                logger.debug(f"vanity resolve failed: {e}")

    return {"error": "Không resolve được page_id từ token"}


async def scrape_page_posts_api(
    access_token: str,
    page_id: str,
    max_posts: int = 10,
) -> dict:
    """
    Fetch N bài mới nhất từ page qua Graph API.

    Return:
      {"posts": [{"url", "text", "has_media", "is_reel", "fb_post_id", "created_time"}, ...]}
      hoặc {"error": "..."}
    """
    results = []
    seen_keys = set()   # chống trùng theo khóa rút từ URL, KHÔNG theo id của API

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            # 1. Fetch posts
            resp_posts = await client.get(
                f"{GRAPH_BASE}/{page_id}/posts",
                params={
                    "fields": "id,permalink_url,message,created_time,full_picture,attachments,shares",
                    "limit": max_posts,
                    "access_token": access_token,
                },
            )
            data_posts = resp_posts.json()
            if "error" in data_posts:
                err = data_posts["error"]
                return {"error": f"API posts: {err.get('message', 'unknown')}"}

            # 2. Fetch videos (bao gồm reels)
            all_items = []
            for p in data_posts.get("data", []):
                p["_source"] = "post"
                all_items.append(p)

            try:
                resp_videos = await client.get(
                    f"{GRAPH_BASE}/{page_id}/videos",
                    params={
                        "fields": "id,permalink_url,description,created_time,length",
                        "limit": max_posts,
                        "access_token": access_token,
                    },
                )
                data_videos = resp_videos.json()
                if "error" not in data_videos:
                    for v in data_videos.get("data", []):
                        v["_source"] = "video"
                        all_items.append(v)
                        # Không chống trùng theo id ở đây nữa: id của /posts và /videos khác nhau
                        # cho cùng một Reel -> chống trùng theo URL ở bước dưới.
            except Exception as e:
                logger.debug(f"videos endpoint skip: {e}")

            # 3. Sort by created_time desc
            all_items.sort(key=lambda x: x.get("created_time", ""), reverse=True)
            logger.info(f"Graph API: {len(all_items)} items (posts + videos)")

            for item in all_items:
                if len(results) >= max_posts:
                    break

                post_id = item.get("id", "")

                # 4. Permalink -> chuẩn hoá về URL tuyệt đối
                permalink = item.get("permalink_url", "")
                if not permalink and "_" in post_id:
                    page_part, post_part = post_id.split("_", 1)
                    permalink = (
                        f"{FB_BASE}/permalink.php"
                        f"?story_fbid={post_part}&id={page_part}"
                    )
                if not permalink:
                    continue

                permalink = _normalize_url(permalink)
                clean_url = permalink.split("?")[0]

                # 4b. Chống trùng theo khóa rút từ URL (cùng Reel/bài -> 1 lần)
                key = _canonical_key(permalink)
                if key in seen_keys:
                    continue
                seen_keys.add(key)

                # 5. Text
                message = item.get("message") or item.get("description") or ""

                # 6. Media
                attachments = item.get("attachments", {}).get("data", [])
                has_media = bool(item.get("full_picture")) or bool(attachments) or item.get("_source") == "video"

                # 7. Reel detection
                is_reel = (
                    "/reel" in clean_url.lower()
                    or item.get("_source") == "video"
                )
                # Attachments có video/reel cũng tính là reel
                for att in attachments:
                    att_type = (att.get("type") or "").lower()
                    if "video" in att_type or "reel" in att_type:
                        is_reel = True
                        break

                results.append({
                    "url": clean_url,
                    "text": message[:500],
                    "has_media": has_media,
                    "is_reel": is_reel,
                    "fb_post_id": post_id,
                    "created_time": item.get("created_time"),
                })

            return {"posts": results}

    except Exception as e:
        logger.exception("scrape_page_posts_api error")
        return {"error": redact(str(e))[:200]}          # lỗi httpx có URL kèm access_token