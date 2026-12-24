"""Plan R3: kênh trình duyệt (chrome/chromium) là 1 phần của 'thiết bị' của acc — Chrome và Chromium khác brands.
Lần mở đầu gắn kênh vào fingerprint_json; lần sau thử kênh đó trước; phải mở kênh khác thì cảnh báo.
Không mở trình duyệt thật (Playwright giả), không ra mạng."""
import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import text

import app.browser.context as ctx
import app.browser.fingerprint as fpm
from app.db.models import Account
from conftest import load_script

cf = load_script("check_fingerprint")


def _settings(monkeypatch, channel="auto"):
    import app.config
    monkeypatch.setattr(app.config, "get_settings", lambda: SimpleNamespace(BROWSER_CHANNEL=channel))
    monkeypatch.setattr(ctx, "_working_channel", None)


# ------------------------------------------------------------------ thứ tự kênh
def test_channels_to_try(monkeypatch):
    _settings(monkeypatch)
    assert ctx.channels_to_try() == ["chrome", "chromium"]
    assert ctx.channels_to_try("chromium") == ["chromium", "chrome"]          # kênh acc đã gắn: thử trước
    assert ctx.channels_to_try("firefox") == ["chrome", "chromium"]           # giá trị lạ: bỏ qua
    monkeypatch.setattr(ctx, "_working_channel", "chromium")
    assert ctx.channels_to_try() == ["chromium"]                              # chưa gắn: như trước R3
    assert ctx.channels_to_try("chrome") == ["chrome", "chromium"]            # đã gắn chrome: vẫn thử chrome trước
    ctx._missing_channels.add("chrome")
    assert ctx.channels_to_try("chrome") == ["chromium"]                      # máy này không có chrome: khỏi thử lại


def test_channels_forced_setting_wins(monkeypatch):
    _settings(monkeypatch, "chromium")
    assert ctx.channels_to_try("chrome") == ["chromium"]
    ctx._missing_channels.add("chromium")
    assert ctx.channels_to_try("chrome") == ["chromium"]                      # không còn gì -> vẫn thử (để báo lỗi thật)


# ------------------------------------------------------------------ launch_profile / launch_browser
class FakePersistent:
    def __init__(self, ok):
        self.ok, self.calls = ok, []

    async def launch_persistent_context(self, user_data_dir, channel, **kw):
        self.calls.append(channel)
        if channel not in self.ok:
            raise RuntimeError(f"Chromium distribution '{channel}' is not found at ...")

        async def close():
            pass
        return SimpleNamespace(browser=SimpleNamespace(version="160.0.1.2"), close=close)


def test_launch_profile_prefers_account_channel(monkeypatch, tmp_path):
    _settings(monkeypatch)
    monkeypatch.setattr(ctx, "_channel_version", {"chrome": "160.0.1.2", "chromium": "160.0.1.2"})
    fc, opened = FakePersistent({"chrome", "chromium"}), {}
    asyncio.run(ctx.launch_profile(SimpleNamespace(chromium=fc), tmp_path, {"channel": "chromium"}, opened=opened))
    assert fc.calls == ["chromium"] and opened == {"channel": "chromium"}


def test_launch_profile_falls_back_and_remembers_missing(monkeypatch, tmp_path):
    _settings(monkeypatch)
    monkeypatch.setattr(ctx, "_channel_version", {"chromium": "160.0.1.2"})
    fc, opened = FakePersistent({"chromium"}), {}
    p = SimpleNamespace(chromium=fc)
    asyncio.run(ctx.launch_profile(p, tmp_path, {"channel": "chrome"}, opened=opened))
    assert fc.calls == ["chrome", "chromium"] and opened == {"channel": "chromium"}
    asyncio.run(ctx.launch_profile(p, tmp_path, {"channel": "chrome"}))
    assert fc.calls[2:] == ["chromium"]                                       # không thử lại chrome


class FakeChromium:
    def __init__(self, ok):
        self.ok, self.calls = ok, []

    async def launch(self, channel, **kw):
        self.calls.append(channel)
        if channel not in self.ok:
            raise RuntimeError(f"Chromium distribution '{channel}' is not found")
        return SimpleNamespace(version="160.0.1.2", channel=channel)


def test_launch_browser_prefer_and_opened(monkeypatch):
    _settings(monkeypatch)
    fc, opened = FakeChromium({"chrome", "chromium"}), {}
    b = asyncio.run(ctx.launch_browser(SimpleNamespace(chromium=fc), prefer="chromium", opened=opened))
    assert b.channel == "chromium" and fc.calls == ["chromium"] and opened == {"channel": "chromium"}


def test_launch_browser_marks_missing(monkeypatch):
    _settings(monkeypatch)
    fc = FakeChromium({"chromium"})
    asyncio.run(ctx.launch_browser(SimpleNamespace(chromium=fc), prefer="chrome"))
    assert ctx._missing_channels == {"chrome"}


# ------------------------------------------------------------------ gắn kênh vào fingerprint_json
@pytest.fixture
def savepoint_db(conn, monkeypatch):
    from sqlalchemy.orm import Session
    import app.db.session as dbs
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))


def _stored(db, uid):
    return db.execute(text("SELECT fingerprint_json FROM accounts WHERE fb_uid=:u"), {"u": uid}).scalar()


@pytest.fixture
def acc(db, savepoint_db):
    a = Account(fb_uid="t_ch_1", status="active", fingerprint_json=fpm.make_profile("t_ch_1"))
    db.add(a); db.commit()
    return a


def test_first_open_records_channel(db, acc, monkeypatch):
    fp = acc.fingerprint_json
    new = fpm.remember_channel(acc, fp, "chrome")
    assert new == {**fp, "channel": "chrome"} and _stored(db, "t_ch_1") == new
    assert acc.fingerprint_json == new and acc not in db.dirty                 # không đánh dấu 'đã sửa'
    warns = []
    monkeypatch.setattr(fpm.logger, "warning", lambda m: warns.append(m))
    assert fpm.remember_channel(acc, new, "chrome") is new and warns == []    # lần sau: không ghi, không cảnh báo


def test_other_channel_keeps_recorded_and_warns(db, acc, monkeypatch):
    warns = []
    monkeypatch.setattr(fpm.logger, "warning", lambda m: warns.append(m))
    fp = fpm.remember_channel(acc, acc.fingerprint_json, "chrome")
    assert fpm.remember_channel(acc, fp, "chromium") == fp                     # giữ kênh cũ trong cấu hình
    assert _stored(db, "t_ch_1")["channel"] == "chrome"
    assert any("máy mới" in w for w in warns)


def test_other_process_recorded_first_wins(db, acc, monkeypatch):
    warns = []
    monkeypatch.setattr(fpm.logger, "warning", lambda m: warns.append(m))
    fp = dict(acc.fingerprint_json)                                           # đọc trước: chưa có kênh
    db.execute(text("UPDATE accounts SET fingerprint_json = (fingerprint_json::jsonb || '{\"channel\": \"chromium\"}')::json "
                    "WHERE fb_uid = 't_ch_1'"))                               # tiến trình khác vừa gắn chromium
    new = fpm.remember_channel(acc, fp, "chrome")
    assert new["channel"] == "chromium" and _stored(db, "t_ch_1")["channel"] == "chromium"
    assert warns


def test_fake_account_not_recorded(monkeypatch):
    monkeypatch.setattr(fpm, "save_channel_db", lambda *a: pytest.fail("acc giả không được ghi DB"))
    fake = SimpleNamespace(fb_uid="fp-check", fingerprint_json={"version": 1})
    assert fpm.remember_channel(fake, fake.fingerprint_json, "chrome") == {"version": 1}


def test_no_profile_in_db_is_safe(db, savepoint_db):
    a = Account(fb_uid="t_ch_2", status="active", fingerprint_json=None)
    db.add(a); db.commit()
    assert fpm.save_channel_db("t_ch_2", "chrome") is None and _stored(db, "t_ch_2") is None
    assert fpm.save_channel_db("khong_co_acc", "chrome") is None


def test_proxy_change_keeps_channel():
    from datetime import datetime, timezone
    from app.browser.proxy_check import planned_profile
    a = SimpleNamespace(fb_uid="t_ch_3", fingerprint_json={**fpm.make_profile("t_ch_3"), "channel": "chromium"})
    fp = planned_profile(a, {"ok": True, "ip": "1.2.3.4", "country": "VN"}, datetime.now(timezone.utc))
    assert fp["channel"] == "chromium"


def test_temp_session_prefers_account_channel(monkeypatch):
    """Acc giả / BROWSER_PROFILES=false (phiên tạm) cũng thử kênh đã gắn trước."""
    seen = {}

    class Stop(Exception):
        pass

    async def spy(p, headless=True, proxy=None, prefer=None, opened=None):
        seen["prefer"] = prefer
        raise Stop()
    monkeypatch.setattr(ctx, "launch_browser", spy)
    fake = SimpleNamespace(fb_uid="fp-check", cookies_json=None, cookies_saved_at=None, proxy_url=None,
                           fingerprint_json={**fpm.make_profile("fp-check"), "channel": "chromium"})

    async def run():
        async with ctx.browser_context(fake):
            pass
    with pytest.raises(Stop):
        asyncio.run(run())
    assert seen == {"prefer": "chromium"}


# ------------------------------------------------------------------ check_fingerprint
def test_check_fingerprint_channel_rule():
    def level(fp_ch, opened):
        m = {"fingerprint_json": {"channel": fp_ch} if fp_ch else {}, "channel": opened}
        return {n: lv for lv, n, _ in cf.evaluate(m)}.get("Kênh trình duyệt = cấu hình")
    assert level("chrome", "chrome") == "OK"
    assert level("chrome", "chromium") == "WARN"
    assert level(None, "chrome") is None                                      # chưa gắn: không kiểm
