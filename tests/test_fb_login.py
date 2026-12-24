"""Plan 1.5: fb_login (tay) và fb_login_auto đi qua browser_context(acc): proxy + cấu hình thiết bị của acc.
Không ra mạng, không đụng Facebook thật: trang đăng nhập là trang giả (page/context.route)."""
import asyncio
import json

import pytest

import app.browser.context as ctx
import app.browser.fb_login as fl
import app.browser.fb_login_auto as fla
from app.browser.fingerprint import accept_language
from app.db.models import Account

PROXY = {"server": "http://10.0.0.1:8000", "username": "u", "password": "p"}


@pytest.fixture
def accounts(db, isolated_cookies):
    a = Account(fb_uid="t_login_px", status="active", proxy_url=json.dumps(PROXY), fingerprint_json={})
    b = Account(fb_uid="t_login_np", status="active", proxy_url=None, fingerprint_json={})
    db.add_all([a, b])
    db.commit()
    return {"proxy": a, "noproxy": b}


# ------------------------------------------------------------------ chọn acc

def test_load_requires_db_account(accounts):
    with pytest.raises(fl.LoginRefused, match="chưa có trong DB"):
        fl.load_login_account("t_login_khong_co")


def test_load_requires_proxy_unless_allowed(accounts):
    with pytest.raises(fl.LoginRefused, match="chưa có proxy"):
        fl.load_login_account("t_login_np")
    assert fl.load_login_account("t_login_np", allow_direct=True).fb_uid == "t_login_np"
    acc = fl.load_login_account("t_login_px")
    assert json.loads(acc.proxy_url) == PROXY and acc.fingerprint_json == {}      # đọc được sau khi đóng phiên


def test_refused_never_opens_browser(accounts, monkeypatch):
    monkeypatch.setattr(ctx, "launch_browser", lambda *a, **k: pytest.fail("không được mở trình duyệt"))
    monkeypatch.setattr(ctx, "launch_profile", lambda *a, **k: pytest.fail("không được mở trình duyệt"))
    assert asyncio.run(fla.auto_login("t_login_np", "pw")) is False
    assert asyncio.run(fl.interactive_login("t_login_np", ask=lambda: "")) is False


# ------------------------------------------------------------------ tham số mở trình duyệt

class Stop(Exception):
    pass


@pytest.fixture
def launch_spy(monkeypatch):
    seen = {}

    async def spy_profile(p, user_data_dir, fp, headless=True, proxy=None, opened=None):
        seen.update(headless=headless, proxy=proxy, profile=user_data_dir.name, device=fp.get("screen"))
        raise Stop()

    async def spy_temp(p, headless=True, proxy=None, **kw):       # R1: hồ sơ lỗi -> KHÔNG mở phiên tạm
        seen.update(temp_proxy=proxy)
        raise Stop()
    monkeypatch.setattr(ctx, "launch_profile", spy_profile)
    monkeypatch.setattr(ctx, "launch_browser", spy_temp)
    return seen


def test_auto_login_launches_with_account_proxy(accounts, launch_spy):
    assert asyncio.run(fla.auto_login("t_login_px", "pw")) is False          # Stop -> coi như lỗi, không văng
    assert launch_spy["headless"] is True and launch_spy["proxy"] == PROXY
    assert launch_spy["profile"] == "t_login_px" and launch_spy["device"]          # hồ sơ + cấu hình thiết bị của acc
    assert "temp_proxy" not in launch_spy                                         # R1: không mở phiên tạm


def test_interactive_login_launches_with_account_proxy(accounts, launch_spy):
    with pytest.raises(Stop):
        asyncio.run(fl.interactive_login("t_login_px", ask=lambda: ""))
    assert launch_spy["headless"] is False and launch_spy["proxy"] == PROXY
    assert launch_spy["profile"] == "t_login_px" and launch_spy["device"]


def test_auto_login_error_hides_password(accounts, monkeypatch):
    logs = []
    monkeypatch.setattr(fla.logger, "error", lambda m: logs.append(m))

    async def boom(*a, **k):
        raise RuntimeError("fill failed with value MatKhau123")
    monkeypatch.setattr(ctx, "launch_profile", boom)
    monkeypatch.setattr(ctx, "launch_browser", boom)
    assert asyncio.run(fla.auto_login("t_login_px", "MatKhau123")) is False
    assert logs and "MatKhau123" not in logs[0] and "***" in logs[0]


# ------------------------------------------------------------------ đăng nhập trên trang giả (trình duyệt thật)

FORM = """<html><body><form method="post" action="/login/submit">
<input id="email" name="email"><input id="pass" name="pass" type="password">
<button name="login" type="submit">Đăng nhập</button></form>
<script>if (document.cookie.includes('c_user=')) location.replace('https://www.facebook.com/');</script>
</body></html>"""


def fake_facebook(uid, outcome, seen):
    """outcome: ok | checkpoint | wrong — kết quả sau khi bấm Đăng nhập."""
    after = {"ok": "https://www.facebook.com/", "checkpoint": "https://www.facebook.com/checkpoint/1501/",
             "wrong": "https://www.facebook.com/login/?error=1"}[outcome]

    async def handler(route):
        req = route.request
        if req.resource_type == "document":
            seen.setdefault("headers", []).append({k: req.headers.get(k) for k in ("user-agent", "accept-language")})
        url = req.url
        if url.startswith("https://www.facebook.com/login/submit"):
            seen["posted"] = req.post_data
            js = (f"document.cookie='c_user={uid}; path=/'; document.cookie='xs=XS1; path=/';" if outcome == "ok" else "")
            body = f"<html><script>{js} location.replace('{after}');</script></html>"
        elif url.startswith("https://www.facebook.com/login"):
            body = FORM
        else:
            body = "<html><body>News Feed</body></html>"
        await route.fulfill(status=200, content_type="text/html", body=body)
    return handler


@pytest.fixture
def fast_and_fake(monkeypatch):
    """Rút ngắn thời gian chờ + gắn trang giả vào mọi context browser_context mở ra."""
    monkeypatch.setattr(fla, "LOAD_WAIT_MS", 300)
    monkeypatch.setattr(fla, "TYPE_WAIT_MS", 50)
    monkeypatch.setattr(fla, "AFTER_SUBMIT_WAIT_MS", 1200)
    state = {"handler": None}
    real = ctx.browser_context

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def wrapped(acc, headless=True):
        async with real(acc, headless=headless) as (page, context):
            await context.route("**/*", state["handler"])
            yield page, context
    monkeypatch.setattr(fla, "browser_context", wrapped)
    return state


@pytest.mark.browser
@pytest.mark.parametrize("outcome,ok", [("ok", True), ("checkpoint", False), ("wrong", False)])
def test_auto_login_on_fake_page(accounts, fast_and_fake, db, outcome, ok):
    seen = {}
    fast_and_fake["handler"] = fake_facebook("t_login_np", outcome, seen)
    assert asyncio.run(fla.auto_login("t_login_np", "pw-test", allow_direct=True)) is ok
    assert "email=t_login_np" in seen["posted"] and "pass=pw-test" in seen["posted"]
    # trang đăng nhập thấy đúng "máy" của acc: user agent thường + ngôn ngữ theo cấu hình đã lưu
    db.expire_all()
    prof = db.query(Account).filter_by(fb_uid="t_login_np").one().fingerprint_json
    h = seen["headers"][0]
    assert "Headless" not in h["user-agent"] and h["accept-language"] == accept_language(prof["languages"])
    saved = db.query(Account).filter_by(fb_uid="t_login_np").one().cookies_json
    assert (ctx.cookies_logged_in("t_login_np", saved) is None) is ok


@pytest.mark.browser
def test_auto_login_skips_when_still_logged_in(accounts, fast_and_fake, db):
    acc = accounts["noproxy"]
    acc.cookies_json = [{"name": "c_user", "value": "t_login_np", "domain": ".facebook.com", "path": "/"},
                        {"name": "xs", "value": "XS0", "domain": ".facebook.com", "path": "/"}]
    db.commit()
    seen = {}
    fast_and_fake["handler"] = fake_facebook("t_login_np", "wrong", seen)
    assert asyncio.run(fla.auto_login("t_login_np", "pw-test", allow_direct=True)) is True
    assert "posted" not in seen                                  # không gõ lại mật khẩu
