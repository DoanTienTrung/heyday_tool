"""Plan 1.1: mở trình duyệt kênh chrome/chromium + user agent sinh từ browser.version; dụng cụ đo check_fingerprint.
Plan 1.2: cấu hình thiết bị riêng cho từng acc (app/browser/fingerprint.py) + client hints thật.
Không ra mạng: mọi request bị chặn, trả trang giả."""
import asyncio
from types import SimpleNamespace

import pytest

import app.browser.context as ctx
from conftest import load_script

cf = load_script("check_fingerprint")

# số đo thật 23/12 của chế độ ẩn mặc định (chưa sửa) — đủ các dấu hiệu bot
LEAKY = {
    "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "HeadlessChrome/160.0.8195.19 Safari/537.36",
    "brands": [{"brand": "Chromium", "version": "160"}, {"brand": "HeadlessChrome", "version": "160"},
               {"brand": "Not)A;Brand", "version": "99"}],
    "ua_platform": "Windows", "plugins": 0, "webdriver": False,
    "screen": [1366, 768], "inner": [1366, 768], "outer": [1366, 768], "dpr": 1,
    "languages": ["vi-VN"], "timezone": "Asia/Saigon",
    "high_entropy": {"platformVersion": "19.0.0"},
    "headers": {"sec-ch-ua": '"Chromium";v="160", "HeadlessChrome";v="160", "Not)A;Brand";v="99"',
                "sec-ch-ua-platform": '"Windows"'},
    "fingerprint_json": {},
}
CLEAN = {
    **LEAKY,
    "user_agent": ctx.user_agent_for("159.0.8154.113", "Windows"),
    "brands": [{"brand": "Google Chrome", "version": "159"}, {"brand": "Not/A)Brand", "version": "8"},
               {"brand": "Chromium", "version": "159"}],
    "plugins": 5,
    "headers": {"sec-ch-ua": '"Google Chrome";v="159", "Not/A)Brand";v="8", "Chromium";v="159"',
                "sec-ch-ua-platform": '"Windows"'},
}


def fails(m):
    return {name for level, name, _ in cf.evaluate(m) if level == "FAIL"}


# ------------------------------------------------------------------ user agent

@pytest.mark.parametrize("system,os_part", [
    ("Windows", "Windows NT 10.0; Win64; x64"),
    ("Linux", "X11; Linux x86_64"),
    ("Darwin", "Macintosh; Intel Mac OS X 10_15_7"),
    ("Plan9", "Windows NT 10.0; Win64; x64"),
])
def test_user_agent_for(system, os_part):
    ua = ctx.user_agent_for("160.0.8195.19", system)
    assert ua == f"Mozilla/5.0 ({os_part}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/160.0.0.0 Safari/537.36"
    assert "Headless" not in ua
    assert ctx.ua_major(ua) == "160"


def test_ua_major():
    assert ctx.ua_major(LEAKY["user_agent"]) == "160"
    assert ctx.ua_major("Firefox/1") is None
    assert ctx.ua_major(None) is None


@pytest.mark.parametrize("fp_ua,kept", [
    (None, False),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/160.0.0.0 Safari/537.36", True),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36", False),
    (LEAKY["user_agent"], False),
])
def test_context_user_agent(fp_ua, kept):
    fp = {"user_agent": fp_ua} if fp_ua else {}
    ua = ctx.context_user_agent(fp, "160.0.8195.19")
    assert (ua == fp_ua) is kept
    assert ctx.ua_major(ua) == "160" and "Headless" not in ua


# ------------------------------------------------------------------ chọn kênh

@pytest.mark.parametrize("setting,order", [
    ("auto", ["chrome", "chromium"]), (None, ["chrome", "chromium"]), (" Chromium ", ["chromium"]),
    ("chrome", ["chrome"]), ("firefox", ["chrome", "chromium"]),
])
def test_channel_order(setting, order):
    assert ctx.channel_order(setting) == order


class FakeChromium:
    def __init__(self, ok):
        self.ok, self.calls = ok, []

    async def launch(self, channel, **kw):
        self.calls.append(channel)
        if channel not in self.ok:
            raise RuntimeError(f"Chromium distribution '{channel}' is not found")
        return SimpleNamespace(version="160.0.1.2", channel=channel)


def _settings(monkeypatch, channel):
    import app.config
    monkeypatch.setattr(app.config, "get_settings", lambda: SimpleNamespace(BROWSER_CHANNEL=channel))
    monkeypatch.setattr(ctx, "_working_channel", None)


def test_launch_falls_back_and_remembers(monkeypatch):
    _settings(monkeypatch, "auto")
    fc = FakeChromium(ok={"chromium"})
    p = SimpleNamespace(chromium=fc)
    b = asyncio.run(ctx.launch_browser(p))
    assert b.channel == "chromium" and fc.calls == ["chrome", "chromium"]
    asyncio.run(ctx.launch_browser(p))                      # lần sau: không thử lại chrome
    assert fc.calls == ["chrome", "chromium", "chromium"]


def test_launch_prefers_chrome(monkeypatch):
    _settings(monkeypatch, "auto")
    fc = FakeChromium(ok={"chrome", "chromium"})
    assert asyncio.run(ctx.launch_browser(SimpleNamespace(chromium=fc))).channel == "chrome"
    assert fc.calls == ["chrome"]


def test_launch_explicit_channel_missing_raises(monkeypatch):
    _settings(monkeypatch, "chrome")
    fc = FakeChromium(ok={"chromium"})
    with pytest.raises(RuntimeError, match="not found"):
        asyncio.run(ctx.launch_browser(SimpleNamespace(chromium=fc)))
    assert fc.calls == ["chrome"] and ctx._working_channel is None


# ------------------------------------------------------------------ evaluate (hàm thuần)

def test_evaluate_flags_default_headless():
    f = fails(LEAKY)
    assert {"Không còn HeadlessChrome", "plugins > 0"} <= f


def test_evaluate_clean_passes():
    assert fails(CLEAN) == set()


@pytest.mark.parametrize("change,expect", [
    ({"user_agent": ctx.user_agent_for("158.0.0.0", "Windows")}, "Phiên bản user agent = brands"),
    ({"user_agent": ctx.user_agent_for("159.0.0.0", "Linux")}, "Hệ điều hành khớp nhau"),
    ({"headers": {**CLEAN["headers"], "sec-ch-ua-platform": '"Linux"'}}, "Hệ điều hành khớp nhau"),
    ({"webdriver": True}, "webdriver không bật"),
    ({"timezone": "Asia/Bangkok"}, "Múi giờ = cấu hình"),
    ({"languages": ["en-US"]}, "Ngôn ngữ = cấu hình"),
    ({"fingerprint_json": {"width": 1280, "height": 720}}, "Cửa sổ = cấu hình"),
    ({"headers": {**CLEAN["headers"], "sec-ch-ua": '"HeadlessChrome";v="159"'}}, "Không còn HeadlessChrome"),
])
def test_evaluate_catches(change, expect):
    assert expect in fails({**CLEAN, **change})


def test_evaluate_window_and_platform_version_now_fail():
    """2 điểm lạ của 1.1 đã sửa ở 1.2 -> giờ là FAIL nếu quay lại."""
    f = fails({**CLEAN, "outer": [1366, 858], "high_entropy": {"platformVersion": "10.0"}})
    assert {"Cửa sổ ≤ màn hình", "platformVersion đúng kiểu Chrome thật"} <= f
    # cửa sổ phóng to trên Windows thò ra 8px mỗi bên: +16 vẫn hợp lệ
    assert fails({**CLEAN, "outer": [1382, 784]}) == set()


def test_evaluate_profile_fields():
    fp = {"version": 1, "screen": {"width": 1536, "height": 864}, "width": 1536, "height": 739,
          "device_scale_factor": 1.25, "languages": ["vi-VN", "vi", "en"], "timezone": "Asia/Ho_Chi_Minh", "os": "Windows"}
    good = {**CLEAN, "fingerprint_json": fp, "screen": [1536, 864], "inner": [1536, 739], "outer": [1536, 829],
            "dpr": 1.25, "languages": ["vi-VN", "vi", "en"],
            "headers": {**CLEAN["headers"], "accept-language": "vi-VN,vi;q=0.9,en;q=0.8"}}
    assert fails(good) == set()
    assert "Màn hình = cấu hình" in fails({**good, "screen": [1366, 768], "outer": [1366, 768]})
    assert "Tỉ lệ điểm ảnh = cấu hình" in fails({**good, "dpr": 1})
    assert "Ngôn ngữ = cấu hình" in fails({**good, "languages": ["vi-VN"]})
    assert "Header Accept-Language = cấu hình" in fails({**good, "headers": {**good["headers"], "accept-language": "vi-VN"}})
    hdr_pv = {**good["headers"], "sec-ch-ua-platform-version": '"10.0"'}
    assert "Header platform-version = JS" in fails({**good, "headers": hdr_pv})


def test_evaluate_worker():
    ua = CLEAN["user_agent"]
    same = {"user_agent": ua, "languages": ["vi-VN"], "platformVersion": "19.0.0"}
    levels = lambda wk: {n: l for l, n, _ in cf.evaluate({**CLEAN, "worker": wk})}
    assert levels(same)["Worker: ngôn ngữ, platformVersion = trang"] == "OK"
    assert levels({**same, "platformVersion": "10.0"})["Worker: ngôn ngữ, platformVersion = trang"] == "WARN"
    assert levels({**same, "user_agent": LEAKY["user_agent"]})["Worker: user agent = trang"] == "FAIL"


# ------------------------------------------------------------------ đo thật (trình duyệt cục bộ, trang giả)

@pytest.mark.browser
@pytest.mark.parametrize("channel", ["chromium", "chrome"])
def test_measure_real_browser(channel, monkeypatch, tmp_path):
    monkeypatch.setattr(ctx, "SESSIONS_DIR", tmp_path)
    _settings(monkeypatch, channel)
    try:
        m = asyncio.run(cf.measure())
    except Exception as e:
        if channel == "chrome" and "not found" in str(e).lower():
            pytest.skip("máy không cài Google Chrome")
        raise
    assert "HeadlessChrome" not in m["user_agent"]
    assert "HeadlessChrome" not in str(m["brands"]) + m["headers"].get("sec-ch-ua", "")
    assert m["plugins"] > 0
    assert ctx.ua_major(m["user_agent"]) == m["browser_version"].split(".")[0]
    assert fails(m) == set()
    assert list(tmp_path.iterdir()) == []                   # không lưu cookie nào


@pytest.mark.browser
def test_main_uses_account_fingerprint(db, conn, monkeypatch, tmp_path, capsys):
    """--account-id: đọc cấu hình thiết bị đã lưu của acc (chỉ đọc) và đo đúng cấu hình đó."""
    from sqlalchemy.orm import Session
    import app.db.session as dbs
    from app.db.models import Account
    acc = Account(fb_uid="fp-test-1", display_name="fp test", status="paused",
                  fingerprint_json={"version": 1, "os": ctx.platform.system(), "screen": {"width": 1280, "height": 800},
                                    "width": 1280, "height": 720, "device_scale_factor": 1, "locale": "en-US",
                                    "languages": ["en-US", "en"], "timezone": "Asia/Ho_Chi_Minh"})
    db.add(acc)
    db.commit()
    monkeypatch.setattr(ctx, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    monkeypatch.setattr(ctx, "_working_channel", None)
    assert cf.main(["--account-id", str(acc.id)]) == 0
    out = capsys.readouterr().out
    assert "đo 1280×720, cần 1280×720" in out and "['en-US', 'en']" in out and "đã lưu trong DB" in out
    assert "KHÔNG ĐẠT" not in out
    assert cf.main(["--account-id", "999999999"]) == 2


@pytest.mark.parametrize("os_name, pv, ok", [
    ("Windows", "19.0.0", True), ("Windows", "10.0", False), ("Windows", "", False),
    ("Linux", "", True), ("Linux", "6.6.87", True), ("Linux", "10.0", False),          # D.0: Linux báo rỗng
])
def test_platform_version_rule_per_os(os_name, pv, ok):
    m = {**CLEAN, "ua_platform": os_name, "user_agent": ctx.user_agent_for("159.0.8154.113", os_name),
         "headers": {**CLEAN["headers"], "sec-ch-ua-platform": f'"{os_name}"'}, "high_entropy": {"platformVersion": pv}}
    assert ("platformVersion đúng kiểu Chrome thật" not in fails(m)) == ok
