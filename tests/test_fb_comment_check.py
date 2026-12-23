"""fb_comment_check: acc xem mở link comment và đọc xem comment còn hiện / có tag không.
Trang Facebook giả (page.route), không ra Facebook."""
import asyncio
import base64
import contextlib
import types

import pytest

import app.browser.fb_comment_check as fcc

PAGE_NAME = "HeyDay Test Page"
IDENTS = ["heybayfanpage", "100000000000001"]
UID = "999"
LOGGED = [{"name": "c_user", "value": UID, "domain": ".facebook.com", "path": "/"},
          {"name": "xs", "value": "x", "domain": ".facebook.com", "path": "/"}]
CP_TEXT = "Wallace ơi, hãy xác nhận bạn là người thật để sử dụng trang cá nhân của mình. Tiếp tục"


def _cmt(cid, text, tag=False, inner="", href=None):
    tag_html = f' <a href="/heybayfanpage">{PAGE_NAME}</a>' if tag else ""
    href = href or f"/heybayfanpage/posts/123?comment_id={cid}"
    return (f'<div role="article"><a href="/user{cid}">Người {cid}</a> {text}{tag_html} '
            f'<a href="{href}">1 giờ</a>{inner}</div>')


def _post(comments="", script=""):
    return (f'<html><body><div role="article" id="post"><p>Bài viết của Page</p>'
            f'<div id="cmts">{comments}</div></div><script>{script}</script></body></html>')


B64 = base64.b64encode(b"comment:123_555").decode().rstrip("=")
LATE = _cmt("555", "đến muộn", tag=True).replace("'", "\\'")
CASES = {   # case -> (html, verdict, tag_ok)
    "thay_co_tag": (_post(_cmt("556", "khác") + _cmt("555", "chào", tag=True)), "visible", True),
    "thay_khong_tag": (_post(_cmt("556", "khác") + _cmt("555", "chào")), "visible", False),
    "tag_chi_trong_reply": (_post(_cmt("555", "chào", inner=_cmt("557", "reply", tag=True))), "visible", False),
    "comment_la_reply": (_post(_cmt("111", "cha", inner=_cmt("x", "con", tag=True,
                                                             href="/heybayfanpage/posts/123?comment_id=111&reply_comment_id=555"))),
                         "visible", True),
    "id_dang_base64": (_post(_cmt("x", "chào", tag=True, href=f"/heybayfanpage/posts/123?comment_id={B64}")),
                       "visible", True),
    "hien_cham": (_post(_cmt("556", "khác"),
                        script=f"setTimeout(() => document.getElementById('cmts').insertAdjacentHTML('beforeend', '{LATE}'), 1500)"),
                  "visible", True),
    "khong_thay": (_post(_cmt("556", "khác") + _cmt("557", "khác nữa")), "not_visible", None),
    "chua_co_comment_nao": (_post(), "unknown", None),
    "bai_khong_xem_duoc": ("<html><body>Bạn hiện không xem được nội dung này</body></html>", "post_unavailable", None),
    "checkpoint": (f"<html><body>{CP_TEXT}</body></html>", "checkpoint", None),
}


def _url(case, cid="555"):
    return f"https://www.facebook.com/heybayfanpage/posts/{case}?comment_id={cid}"


@pytest.fixture
def fake_fb(isolated_cookies, monkeypatch, tmp_path):
    """browser_context thật (Chromium headless) nhưng mọi trang trả HTML giả theo tên case trong link."""
    import app.browser.context as ctx
    real = ctx.browser_context
    monkeypatch.setattr(fcc, "DEBUG_DIR", tmp_path / "debug")
    monkeypatch.setattr(fcc, "FIND_WAIT_MS", 3000)
    monkeypatch.setattr(fcc, "LOAD_WAIT_MS", 200)

    def html_for(url):
        case = url.split("?")[0].rstrip("/").split("/")[-1]
        return CASES[case][0] if case in CASES else _post()

    @contextlib.asynccontextmanager
    async def fake(acc, headless=True):
        async with real(acc, headless=True) as (page, context):
            await context.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8",
                                                            body=html_for(r.request.url)))
            yield page, context
    monkeypatch.setattr(fcc, "browser_context", fake)
    return tmp_path / "debug"


def _viewer(logged=True):
    return types.SimpleNamespace(fb_uid=UID, proxy_url=None, fingerprint_json=None,
                                 cookies_json=[dict(c) for c in LOGGED] if logged else None)


def _run(items, logged=True):
    return asyncio.run(fcc.check_comments(_viewer(logged), items, delay_range=(0, 0),
                                          page_name=PAGE_NAME, identifiers=IDENTS))


@pytest.mark.parametrize("url, cid, expected", [
    (None, "123_555", "555"),
    ("https://www.facebook.com/p/posts/1?comment_id=555", None, "555"),
    ("https://www.facebook.com/p/posts/1?comment_id=111&reply_comment_id=555", None, "555"),
    (f"https://www.facebook.com/p/posts/1?comment_id={B64}", None, "555"),
    (None, "client:abc", None),
    (None, None, None),
], ids=["tu_comment_id", "tu_link", "reply_trong_link", "base64_trong_link", "id_tam", "khong_co_gi"])
def test_short_comment_id(url, cid, expected):
    assert fcc.short_comment_id(url, cid) == expected


@pytest.mark.browser
def test_check_many_cases(fake_fb):
    """Một trình duyệt, kiểm tra lần lượt mọi trường hợp (trừ trường hợp làm dừng cả lượt)."""
    cases = [c for c in CASES if c != "checkpoint"]
    res = _run([(_url(c), None) for c in cases] + [(None, None)])
    got = {c: (r.verdict, r.tag_ok) for c, r in zip(cases + ["khong_co_link"], res)}
    want = {c: CASES[c][1:] for c in cases} | {"khong_co_link": ("unknown", None)}
    assert got == want
    assert "bị ẩn hoặc đã xoá" in res[cases.index("khong_thay")].note
    shots = {p.name for p in fake_fb.iterdir()}
    assert shots == {"cmtcheck_555_not_visible.png", "cmtcheck_555_unknown.png"}


@pytest.mark.browser
def test_checkpoint_stops_the_run(fake_fb):
    """Acc xem bị chặn → dừng, comment sau không kết luận (unknown), không đổi gì."""
    res = _run([(_url("thay_co_tag"), None), (_url("checkpoint"), None), (_url("thay_co_tag"), None)])
    assert [r.verdict for r in res] == ["visible", "checkpoint", "unknown"]
    assert "chưa kiểm tra" in res[2].note


@pytest.mark.browser
def test_logged_out_viewer(fake_fb):
    res = _run([(_url("thay_co_tag"), None), (_url("thay_co_tag"), None)], logged=False)
    assert [r.verdict for r in res] == ["logged_out", "unknown"]
