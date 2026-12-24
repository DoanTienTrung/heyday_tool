"""
Strategy API — comment lên bài của Page bằng FB_PAGE_ACCESS_TOKEN (Task 2 — C1, C2).

Comment đứng tên CHÍNH PAGE (token là Page token), không phải tên acc.

    res = post_comment_api(post.fb_post_id, text)          # text chứa "{TAG}" (từ comment_gen)
    res.status        -> posted | token_invalid | permission_denied | post_not_found | blocked
                         | rate_limited | network_error | error | dry_run
    res.comment_id, res.comment_url, res.tag_succeeded, res.message, res.error

C1: POST /{post_id}/comments, message có tag dạng @[<TAG_PAGE_ID>].
C2: GET lại comment (message_tags) -> tag_succeeded = có tag trỏ tới 1 trong các mã của Page.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import httpx
from loguru import logger

from app.ai.prompts import TAG_PLACEHOLDER
from app.config import get_settings
from app.redact import redact

GRAPH = "https://graph.facebook.com/v20.0"
HTTP_TIMEOUT = 30
TAG_RECHECK_SECONDS = 3       # message_tags đôi khi chưa có ngay sau khi đăng -> đọc lại 1 lần


@dataclass
class ApiCommentResult:
    status: str
    comment_id: str | None = None
    comment_url: str | None = None
    tag_succeeded: bool | None = False   # None = comment không định tag (comment của Page — plan 5.2a)
    message: str = ""             # nội dung thật đã gửi lên (có @[id])
    error: str | None = None
    tag_detail: str = ""

    @property
    def success(self) -> bool:
        return self.status == "posted"


class GraphError(Exception):
    def __init__(self, http_status: int, code: int | None, subcode: int | None, message: str):
        super().__init__(message)
        self.http_status, self.code, self.subcode, self.message = http_status, code, subcode, message


def _http() -> httpx.Client:
    """Tách riêng để test thay bằng transport giả."""
    return httpx.Client(timeout=HTTP_TIMEOUT)


def _graph(method: str, path: str, **params) -> dict:
    params["access_token"] = get_settings().FB_PAGE_ACCESS_TOKEN
    with _http() as c:
        r = c.request(method, f"{GRAPH}/{path}", params=params if method == "GET" else None,
                      data=params if method != "GET" else None)
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code != 200 or "error" in body:
        err = body.get("error", {}) if isinstance(body, dict) else {}
        raise GraphError(r.status_code, err.get("code"), err.get("error_subcode"),
                         err.get("message") or r.text[:200])
    return body


def classify_error(e: GraphError) -> str:
    """Mã lỗi Graph API -> status dễ hiểu (https://developers.facebook.com/docs/graph-api/guides/error-handling)."""
    if e.code == 190:
        return "token_invalid"                 # token hết hạn / bị thu hồi
    if e.code in (10, 200) or (e.code is not None and 200 <= e.code < 300):
        return "permission_denied"             # thiếu quyền (pages_manage_engagement...)
    if e.code == 368:
        return "blocked"                       # bị chặn tạm thời vì chính sách / spam
    if e.code in (4, 17, 32, 613) or e.code == 80001:
        return "rate_limited"
    if e.code == 100 and e.subcode == 33:
        return "post_not_found"                # bài không tồn tại / không truy cập được
    return "error"


def build_message(text: str) -> str:
    """'{TAG}' -> '@[<TAG_PAGE_ID>]' (cú pháp tag của Graph API). Không có placeholder thì giữ nguyên."""
    return text.replace(TAG_PLACEHOLDER, f"@[{get_settings().TAG_PAGE_ID}]")


def check_tag(comment_id: str) -> tuple[bool, str, dict]:
    """C2: đọc lại comment, tag đúng = message_tags có id/username thuộc Page. Trả (ok, giải thích, dữ liệu)."""
    data = _graph("GET", comment_id, fields="id,message,message_tags,permalink_url,from,created_time")
    ok, detail = tag_match(data.get("message_tags") or [])
    return ok, detail, data


def tag_match(tags: list[dict]) -> tuple[bool, str]:
    """message_tags của 1 comment có tag Page không. Dùng chung cho đăng (C2) và kiểm tra lại (comment_verify)."""
    s = get_settings()
    ids = set(s.tag_page_identifiers)
    page_name = " ".join(s.TAG_PAGE_NAME.split()).casefold()
    for t in tags:
        if str(t.get("id")) in ids or str(t.get("username", "")) in ids:
            return True, f"tag '{t.get('name')}' (id {t.get('id')})"
        # Graph API trả ID riêng theo app (app-scoped) cho đối tượng được tag (đã gặp thật ở C3:
        # tag Page trả id 29240978268895626) -> so theo tên Page
        if " ".join(str(t.get("name", "")).split()).casefold() == page_name:
            return True, f"tag '{t.get('name')}' (id riêng theo app {t.get('id')}, khớp tên Page)"
    if tags:
        return False, "có tag nhưng không phải Page: " + ", ".join(f"{t.get('name')}({t.get('id')})" for t in tags)
    return False, "comment không có tag nào (message_tags trống)"


def post_comment_api(fb_post_id: str, text: str, dry_run: bool = False) -> ApiCommentResult:
    msg = build_message(text)
    if dry_run:
        return ApiCommentResult(status="dry_run", message=msg)

    # C1: đăng
    try:
        resp = _graph("POST", f"{fb_post_id}/comments", message=msg)
    except GraphError as e:
        status = classify_error(e)
        logger.warning(f"api_comment {fb_post_id}: {status} (code={e.code}/{e.subcode}) {e.message}")
        return ApiCommentResult(status=status, message=msg, error=f"[{e.code}/{e.subcode}] {e.message}"[:250])
    except httpx.HTTPError as e:
        return ApiCommentResult(status="network_error", message=msg, error=redact(str(e))[:250])

    comment_id = resp.get("id")
    res = ApiCommentResult(status="posted", comment_id=comment_id, message=msg)
    expect_tag = TAG_PLACEHOLDER in text      # comment của Page không tự tag mình (plan 5.2a)

    # C2: kiểm tra tag (đọc lại tối đa 2 lần) + lấy permalink
    for attempt in range(2):
        try:
            ok, detail, data = check_tag(comment_id)
        except (GraphError, httpx.HTTPError) as e:
            res.tag_detail = f"không đọc lại được comment: {e}"
            break
        res.tag_succeeded, res.tag_detail = ok, detail
        res.comment_url = data.get("permalink_url") or res.comment_url
        if ok or attempt == 1 or not expect_tag:
            break
        time.sleep(TAG_RECHECK_SECONDS)
    if not expect_tag:
        res.tag_succeeded, res.tag_detail = None, "không tag (comment của Page, cố ý)"

    if not res.comment_url and comment_id:
        res.comment_url = f"https://www.facebook.com/{comment_id.split('_')[0]}?comment_id={comment_id.split('_')[-1]}"
    logger.info(f"api_comment {fb_post_id}: posted {comment_id} | tag={res.tag_succeeded} ({res.tag_detail})")
    return res
