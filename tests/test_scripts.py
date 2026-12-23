"""Các script chạy tay: run_all (chọn dịch vụ), rename_accounts (nhận câu từ chối tên), open_acc_browser (đọc trạng thái acc).
Test có Chromium dùng trang giả (page.route), không ra Facebook."""
import asyncio
import contextlib
import io
import json
import sys
import types

import pytest

from conftest import load_script


# ------------------------------------------------------------------ run_all
@pytest.mark.parametrize("argv, expected", [
    ([], ["comment", "share", "ui", "verify"]),
    (["--no-comment"], ["share", "ui", "verify"]),
    (["--scheduler", "--no-verify"], ["comment", "sched", "share", "ui"]),
], ids=["mac_dinh", "no_comment", "scheduler_no_verify"])
def test_run_all_services(argv, expected, monkeypatch):
    ra = load_script("run_all")
    got = {}
    monkeypatch.setattr(ra, "run_forever", lambda tag, cmd: got.__setitem__(tag, cmd))
    monkeypatch.setattr(ra, "open_browser_when_ready", lambda port: None)
    monkeypatch.setattr(sys, "argv", ["run_all.py"] + argv)
    with contextlib.redirect_stdout(io.StringIO()):
        ra.main()
    assert sorted(got) == expected
    if "comment" in got:
        assert got["comment"][1:] == ["-m", "app.workers.comment_worker"]


# ------------------------------------------------------------------ rename_accounts
def _rename_page(banner):
    return f"""<html><body><div>Name</div><div id=b></div>
<input type=text value="Adasdada"><input type=text value=""><input type=text value="Ưdadadad">
<button id=rv>Review change</button>
<script>const MSG = {json.dumps(banner)};
document.getElementById('rv').onclick = () => {{ document.getElementById('b').innerText = MSG; }};</script>
</body></html>"""


@pytest.mark.browser
@pytest.mark.parametrize("banner, note_part", [
    ("It looks like you're trying to include a title or symbol in your name. Please keep in mind that we require "
     "everyone to use the name they use in everyday life", "title or symbol"),
    ("Chúng tôi yêu cầu mọi người lấy tên mà họ sử dụng trong cuộc sống hàng ngày", None),
    ("", "vẫn ở form"),
], ids=["tieng_anh", "tieng_viet", "ket_o_form"])
def test_rename_rejected(banner, note_part, isolated_cookies, monkeypatch, tmp_path):
    ra = load_script("rename_accounts")
    monkeypatch.setattr(ra, "DEBUG_DIR", tmp_path)
    import app.browser.context as ctx
    real = ctx.browser_context

    @contextlib.asynccontextmanager
    async def fake(acc, headless=True):
        async with real(acc, headless=True) as (page, context):
            await page.route("**/accountscenter.facebook.com/**",
                             lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8",
                                                 body=_rename_page(banner)))
            yield page, context
    monkeypatch.setattr(ra, "browser_context", fake)
    acc = types.SimpleNamespace(fb_uid="999", proxy_url=None, cookies_json=None, fingerprint_json=None, password=None)
    st, note = asyncio.run(ra.rename_one(acc, "Đinh Cẩm Tú", apply=True))
    assert st == "name_rejected"
    if note_part:
        assert note_part in note


# ------------------------------------------------------------------ open_acc_browser
PAGES = {"cp": "Wallace ơi, hãy xác nhận bạn là người thật để sử dụng trang cá nhân của mình. Tiếp tục",
         "login": "Đăng nhập vào Facebook. Email hoặc số di động. Mật khẩu",
         "feed": "Bạn đang nghĩ gì? Bảng feed"}


@pytest.mark.browser
@pytest.mark.parametrize("kind, logged, expected", [
    ("cp", True, "checkpoint"),
    ("login", False, "logged_out"),
    ("login", True, "logged_out"),          # có cookie nhưng Facebook vẫn hiện form đăng nhập
    ("feed", True, "ok"),
], ids=["checkpoint", "dang_xuat", "cookie_nhung_form_login", "vao_bang_tin"])
def test_open_acc_page_state(kind, logged, expected, isolated_cookies):
    oa = load_script("open_acc_browser")
    from app.browser.context import browser_context
    uid = "999"

    async def state():
        acc = types.SimpleNamespace(fb_uid=uid, proxy_url=None, cookies_json=None, fingerprint_json=None)
        async with browser_context(acc, headless=True) as (page, context):
            await page.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8",
                                                         body=f"<html><body>{PAGES[kind]}</body></html>"))
            if logged:
                await context.add_cookies([{"name": "c_user", "value": uid, "domain": ".facebook.com", "path": "/"},
                                           {"name": "xs", "value": "x", "domain": ".facebook.com", "path": "/"}])
            await page.goto("https://www.facebook.com/")
            return await oa.page_state(page, context, uid)
    assert asyncio.run(state())[0] == expected


# ---- open_acc_browser: thoát giữa chừng (đóng Chrome bằng dấu X, Ctrl+C)
FEED_HTML = f"<html><body>{PAGES['feed']}</body></html>"


@pytest.fixture
def never_enter(monkeypatch):
    """input() không bao giờ trả về (người không bấm Enter); cuối test thả ra để luồng nền kết thúc."""
    import threading
    gate = threading.Event()

    def blocked(prompt=""):
        gate.wait(30)
        raise EOFError
    yield blocked
    gate.set()


def _fake_ctx(oa, monkeypatch, uid, on_open=None, delay=0.5):
    import app.browser.context as ctx
    real = ctx.browser_context

    @contextlib.asynccontextmanager
    async def fake(acc, headless=False):
        async with real(acc, headless=True) as (page, context):
            await page.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8",
                                                         body=FEED_HTML))
            await context.add_cookies([{"name": "c_user", "value": uid, "domain": ".facebook.com", "path": "/"},
                                       {"name": "xs", "value": "x", "domain": ".facebook.com", "path": "/"}])
            if on_open:
                asyncio.get_running_loop().call_later(delay, lambda: asyncio.ensure_future(on_open(page, context)))
            yield page, context
    monkeypatch.setattr(oa, "browser_context", fake)


def _acc(conn, status):
    from sqlalchemy.orm import Session
    from app.db.models import Account
    s = Session(bind=conn, join_transaction_mode="create_savepoint")
    a = Account(fb_uid="test_oab_999", display_name="Test OAB", status=status)
    s.add(a)
    s.commit()
    return s, a


@pytest.mark.browser
def test_open_acc_wait_enter_or_close(isolated_cookies, monkeypatch, never_enter):
    """Tab bị đóng khi đang chờ Enter → trả False ngay, không treo; bấm Enter → True."""
    oa = load_script("open_acc_browser")
    from app.browser.context import browser_context
    acc = types.SimpleNamespace(fb_uid="999", proxy_url=None, cookies_json=None, fingerprint_json=None)

    async def go(input_fn, close):
        monkeypatch.setattr(oa, "input", input_fn, raising=False)
        async with browser_context(acc, headless=True) as (page, context):
            if close:
                asyncio.get_running_loop().call_later(0.3, lambda: asyncio.ensure_future(page.close()))
            got = await asyncio.wait_for(oa.wait_enter_or_close(page), 10)
            return got, await oa.read_state(page, context, "999")
    got, st = asyncio.run(go(never_enter, close=True))
    assert got is False and st[0] == "closed"
    got, _ = asyncio.run(go(lambda prompt="": "", close=False))
    assert got is True


@pytest.mark.browser
@pytest.mark.parametrize("delay", [0.0, 0.3, 1.5], ids=["dong_ngay", "dong_luc_doc_trang", "dong_luc_cho_enter"])
def test_open_acc_chrome_closed_keeps_status(delay, isolated_cookies, conn, monkeypatch, never_enter, capsys):
    """Tắt Chrome (đóng cả trình duyệt) ở nhiều thời điểm trước khi bấm Enter → báo rõ, không đổi trạng thái,
    không văng lỗi."""
    s, a = _acc(conn, "checkpoint")
    oa = load_script("open_acc_browser")
    _fake_ctx(oa, monkeypatch, a.fb_uid, on_open=lambda page, context: context.browser.close(), delay=delay)
    monkeypatch.setattr(oa, "input", never_enter, raising=False)
    monkeypatch.setattr(sys, "argv", ["open_acc_browser.py", "--account-id", str(a.id)])
    assert oa.run() == 0
    out = capsys.readouterr().out
    assert "Chrome đã bị đóng trước khi bấm Enter" in out and "'checkpoint'" in out
    s.expire_all()
    assert s.get(type(a), a.id).status == "checkpoint"


@pytest.mark.browser
def test_open_acc_enter_then_activate(isolated_cookies, conn, monkeypatch, capsys):
    """Đường bình thường vẫn chạy: bấm Enter, vào được bảng tin, gõ y → acc checkpoint chuyển active."""
    s, a = _acc(conn, "checkpoint")
    oa = load_script("open_acc_browser")
    _fake_ctx(oa, monkeypatch, a.fb_uid)
    answers = iter(["", "y"])
    monkeypatch.setattr(oa, "input", lambda prompt="": next(answers), raising=False)
    monkeypatch.setattr(sys, "argv", ["open_acc_browser.py", "--account-id", str(a.id)])
    assert oa.run() == 0
    assert "Sau khi bạn thao tác: ok" in capsys.readouterr().out
    s.expire_all()
    assert s.get(type(a), a.id).status == "active"


def test_open_acc_ctrl_c(monkeypatch, capsys):
    """Ctrl+C → in 1 dòng giải thích, mã thoát 130, không in traceback."""
    oa = load_script("open_acc_browser")

    async def interrupted():
        raise KeyboardInterrupt
    monkeypatch.setattr(oa, "main", interrupted)
    assert oa.run() == 130
    assert "Đã thoát bằng Ctrl+C — không đổi trạng thái acc" in capsys.readouterr().out
