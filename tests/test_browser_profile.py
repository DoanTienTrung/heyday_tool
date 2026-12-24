"""Plan 1.3: mỗi acc một hồ sơ trình duyệt trên đĩa (sessions/profiles/<uid>, launch_persistent_context).
Không ra mạng: trang giả (context.route). Hồ sơ nằm trong thư mục tạm của test (isolated_cookies)."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import text

import app.browser.context as ctx
from app.db.models import Account

UID = "t_prof_1"


def ck(xs, uid=UID):
    return [{"name": "c_user", "value": uid, "domain": ".facebook.com", "path": "/"},
            {"name": "xs", "value": xs, "domain": ".facebook.com", "path": "/"}]


def fake(route):
    return route.fulfill(status=200, content_type="text/html", body="<html><body>feed</body></html>")


async def session(acc, action=None):
    """Mở browser_context, vào trang giả, chạy action(page); trả (localStorage 'k', xs hiện có)."""
    async with ctx.browser_context(acc, headless=True) as (page, context):
        await context.route("**/*", fake)
        await page.goto("https://www.facebook.com/")
        if action:
            await page.evaluate(action)
        ls = await page.evaluate("() => localStorage.getItem('k')")
        xs = {c["name"]: c["value"] for c in await context.cookies("https://www.facebook.com")}.get("xs")
    return ls, xs


@pytest.fixture
def acc(db, isolated_cookies):
    a = Account(fb_uid=UID, status="active", cookies_json=ck("XS_A"),
                cookies_saved_at=datetime.now(timezone.utc) - timedelta(days=1), fingerprint_json={})
    db.add(a)
    db.commit()
    return a


def _set_db_cookies(db, acc, cookies, t):
    db.execute(text("UPDATE accounts SET cookies_json = CAST(:c AS json), cookies_saved_at = :t WHERE fb_uid = :u"),
               {"c": __import__("json").dumps(cookies), "t": t, "u": UID})
    db.commit()
    db.refresh(acc)


# ------------------------------------------------------------------ mở bằng trình duyệt thật (trang giả)

@pytest.mark.browser
def test_local_storage_survives_reopen(acc, isolated_cookies):
    assert asyncio.run(session(acc, "() => localStorage.setItem('k', 'lan-1')")) == ("lan-1", "XS_A")
    d = isolated_cookies / "profiles" / UID
    assert d.is_dir() and (d / ctx.STAMP_NAME).exists() and (d / "Last Version").exists()
    assert asyncio.run(session(acc))[0] == "lan-1"                       # lần mở sau vẫn còn


@pytest.mark.browser
def test_profile_cookies_are_primary(acc, db, isolated_cookies):
    """DB/file có cookie KHÁC nhưng CŨ HƠN lần cuối hồ sơ chép ra -> giữ cookie của hồ sơ."""
    asyncio.run(session(acc))
    stamp = ctx._read_stamp(isolated_cookies / "profiles" / UID)
    ctx.cookie_path(UID).unlink()
    _set_db_cookies(db, acc, ck("XS_CU"), stamp - timedelta(hours=1))
    assert asyncio.run(session(acc))[1] == "XS_A"


@pytest.mark.browser
def test_newer_db_cookies_restore_profile(acc, db, isolated_cookies):
    """DB mới hơn hồ sơ (nhập cookie mới / chạy máy khác) -> nạp vào hồ sơ."""
    asyncio.run(session(acc))
    ctx.cookie_path(UID).unlink()
    _set_db_cookies(db, acc, ck("XS_MOI"), datetime.now(timezone.utc) + timedelta(hours=1))
    assert asyncio.run(session(acc))[1] == "XS_MOI"


@pytest.mark.browser
def test_locked_profile_is_busy_no_temp_session(acc, monkeypatch):
    """R1 bằng Chrome thật: hồ sơ đang mở -> lần mở thứ 2 báo ProfileBusy, không mở phiên tạm; phiên 1 vẫn chạy."""
    import app.browser.session_gate as sg

    async def temp(*a, **k):
        raise AssertionError("không được mở phiên tạm (R1)")
    monkeypatch.setattr(ctx, "launch_browser", temp)

    async def nested():
        async with ctx.browser_context(acc, headless=True) as (page1, c1):
            await c1.route("**/*", fake)
            await page1.goto("https://www.facebook.com/")
            with pytest.raises(sg.ProfileBusy):
                async with ctx.browser_context(acc, headless=True):          # cùng acc, hồ sơ đang mở
                    pass
            await page1.evaluate("() => localStorage.setItem('k', 'v')")     # phiên 1 không bị ảnh hưởng
            return await page1.evaluate("() => localStorage.getItem('k')")
    assert asyncio.run(nested()) == "v"


@pytest.mark.browser
def test_fake_account_and_switch_off_use_no_profile(acc, isolated_cookies, monkeypatch):
    fake_acc = SimpleNamespace(fb_uid="t_prof_fake", cookies_json=None, cookies_saved_at=None,
                               fingerprint_json={}, proxy_url=None)
    asyncio.run(session(fake_acc))
    import app.config
    monkeypatch.setattr(app.config, "get_settings",
                        lambda: SimpleNamespace(BROWSER_PROFILES=False, BROWSER_CHANNEL="auto"))
    asyncio.run(session(acc))
    assert not (isolated_cookies / "profiles").exists()


def test_keep_login_cookies():
    cs = [{"name": "c_user", "value": "1"}, {"name": "xs", "value": "x", "expires": -1},
          {"name": "fr", "value": "f", "expires": 2000000000}, {"name": "wd", "value": "w", "expires": -1}]
    out = {c["name"]: c.get("expires") for c in ctx.keep_login_cookies(cs)}
    assert out["c_user"] > 1.7e9 and out["xs"] > 1.7e9          # cookie phiên -> có hạn 1 năm
    assert out["fr"] == 2000000000 and out["wd"] == -1             # có hạn sẵn / không phải cookie đăng nhập: giữ
    assert cs[1]["expires"] == -1                                  # không sửa list gốc


# ------------------------------------------------------------------ launch_profile (không mở trình duyệt)

class FakePersistent:
    def __init__(self, real="160.0.1.2", missing=(), error=None):
        self.real, self.missing, self.error, self.calls = real, set(missing), error, []

    async def launch_persistent_context(self, user_data_dir, channel, user_agent, **kw):
        self.calls.append((channel, ctx.ua_major(user_agent)))
        if channel in self.missing:
            raise RuntimeError(f"Chromium distribution '{channel}' is not found at ...")
        if self.error:
            raise self.error

        async def close():
            pass
        return SimpleNamespace(browser=SimpleNamespace(version=self.real), close=close)


@pytest.fixture
def fresh(monkeypatch, tmp_path):
    import app.config
    monkeypatch.setattr(app.config, "get_settings", lambda: SimpleNamespace(BROWSER_CHANNEL="auto"))
    monkeypatch.setattr(ctx, "_working_channel", None)
    monkeypatch.setattr(ctx, "_channel_version", {})
    return tmp_path / "prof"


def test_launch_profile_relaunches_when_version_unknown(fresh):
    fc = FakePersistent()
    asyncio.run(ctx.launch_profile(SimpleNamespace(chromium=fc), fresh, {}))
    assert fc.calls == [("chrome", "0"), ("chrome", "160")]             # đoán sai -> mở lại đúng user agent
    asyncio.run(ctx.launch_profile(SimpleNamespace(chromium=fc), fresh, {}))
    assert fc.calls[2:] == [("chrome", "160")]                          # lần sau: đoán đúng, mở 1 lần


def test_launch_profile_uses_last_version_file(fresh):
    fresh.mkdir(parents=True)
    (fresh / "Last Version").write_text("160.0.1.2")
    fc = FakePersistent()
    asyncio.run(ctx.launch_profile(SimpleNamespace(chromium=fc), fresh, {}))
    assert fc.calls == [("chrome", "160")]


def test_launch_profile_channel_fallback_and_lock(fresh):
    fc = FakePersistent(missing={"chrome"})
    asyncio.run(ctx.launch_profile(SimpleNamespace(chromium=fc), fresh, {}))
    assert [c for c, _ in fc.calls][:2] == ["chrome", "chromium"]
    assert ctx._missing_channels == {"chrome"}                          # R3: nhớ máy này không có chrome
    ctx._working_channel = None
    ctx._missing_channels.clear()                                        # như tiến trình mới
    locked = FakePersistent(error=RuntimeError("Target page, context or browser has been closed"))
    with pytest.raises(RuntimeError, match="has been closed"):
        asyncio.run(ctx.launch_profile(SimpleNamespace(chromium=locked), fresh, {}))
    assert [c for c, _ in locked.calls] == ["chrome"]                   # hồ sơ bị khoá: không thử kênh khác
