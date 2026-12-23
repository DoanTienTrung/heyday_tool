"""
B3 — Cache comment AI trong posts.ai_comment.

posts.ai_comment lưu "kho biến thể" của bài: JSON {"customer": [...], "page": [...]} (mỗi phần tử 1 comment có {TAG});
kho "page" (giọng chính Page) dùng cho comment API, kho "customer" cho acc comment bằng trình duyệt.
  - Lần đầu cần comment cho bài: gọi AI 1 LẦN sinh nhiều biến thể (số cần + POOL_EXTRA), lưu vào kho.
  - Các acc sau của cùng bài: lấy biến thể CHƯA dùng trong kho (không gọi AI).
  - Kho hết biến thể chưa dùng: gọi AI thêm 1 lần, nối vào kho.
"Đã dùng" = đã có trong bảng comments của bài (content), nên 2 acc không bao giờ nhận cùng 1 câu.

Dùng ở dispatcher comment (E1) — chọn nội dung lúc tạo record (comments.content NOT NULL):
    texts = pick_comments(db, post, n)     # list[str] khác nhau, chưa commit; chỗ gọi tự commit
"""
from __future__ import annotations

import json

from loguru import logger

from app.ai.comment_gen import generate_comment_batch, validate_comment
from app.config import get_settings
from app.db.models import Comment, Post

POOL_EXTRA = 2          # sinh dư để lần sau không phải gọi AI ngay


def _load_all(post: Post) -> dict[str, list[str]]:
    """posts.ai_comment: {"customer": [...], "page": [...]}; dữ liệu cũ (JSON list / chuỗi) = kho giọng khách."""
    raw = (post.ai_comment or "").strip()
    if not raw:
        return {}
    if raw[0] in "[{":
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {"customer": [raw]}
        if isinstance(data, list):
            return {"customer": [x for x in data if isinstance(x, str) and x.strip()]}
        return {k: [x for x in v if isinstance(x, str) and x.strip()] for k, v in data.items() if isinstance(v, list)}
    return {"customer": [raw]}        # dữ liệu cũ: 1 comment dạng chuỗi


def load_pool(post: Post, voice: str = "customer") -> list[str]:
    return _load_all(post).get(voice, [])


def save_pool(post: Post, pool: list[str], voice: str = "customer") -> None:
    data = _load_all(post)
    data[voice] = list(dict.fromkeys(pool))
    post.ai_comment = json.dumps(data, ensure_ascii=False)


def used_comments(db, post_id: int) -> list[str]:
    return [c for (c,) in db.query(Comment.content).filter(Comment.post_id == post_id).all() if c]


def pick_comments(db, post: Post, n: int, voice: str = "customer") -> list[str]:
    """
    Trả về n comment khác nhau cho bài, ưu tiên lấy từ kho; thiếu thì gọi AI 1 lần để bổ sung kho.
    voice="page": giọng chính Page (comment API); "customer": giọng người dùng (acc comment bằng trình duyệt).
    """
    if n <= 0:
        return []
    page = get_settings().TAG_PAGE_NAME
    # Khoá dòng bài: 2 lần dispatch chạy cùng lúc không lấy trùng biến thể / ghi đè kho của nhau
    post = db.query(Post).filter(Post.id == post.id).populate_existing().with_for_update().one()
    used = used_comments(db, post.id)
    pool = load_pool(post, voice)

    chosen: list[str] = []
    for c in pool:
        if len(chosen) >= n:
            break
        if c not in used and c not in chosen and validate_comment(c, used + chosen, page, voice) is None:
            chosen.append(c)

    if len(chosen) < n:
        need = n - len(chosen) + POOL_EXTRA
        new = generate_comment_batch(post.content or "", post.source, need, existing=used + pool, voice=voice)
        providers = sorted({f"{r.provider}/{r.model}" if r.model else r.provider for r in new})
        logger.info(f"comment_cache: post {post.id} [{voice}] kho {len(pool)} → sinh thêm {len(new)} ({', '.join(providers)})")
        for r in new:
            if r.text not in pool:
                pool.append(r.text)
            if len(chosen) < n and r.text not in used and r.text not in chosen:
                chosen.append(r.text)
        save_pool(post, pool, voice)
        db.flush()
    else:
        logger.info(f"comment_cache: post {post.id} [{voice}] lấy {len(chosen)} từ kho ({len(pool)} biến thể), không gọi AI")
    return chosen
