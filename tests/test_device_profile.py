"""Plan 1.2: mỗi acc một cấu hình thiết bị cố định (app/browser/fingerprint.py), lưu accounts.fingerprint_json.
Không ra mạng: test mở trình duyệt dùng trang giả."""
import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import text

import app.browser.context as ctx
import app.browser.fingerprint as fpm
from app.db.models import Account

STABLE = lambda prof: {k: v for k, v in prof.items() if k != "created_at"}


# ------------------------------------------------------------------ sinh cấu hình

def test_make_profile_deterministic():
    assert STABLE(fpm.make_profile("100001")) == STABLE(fpm.make_profile("100001"))


def test_profiles_differ_between_accounts():
    profs = {str(STABLE(fpm.make_profile(f"uid{i}"))) for i in range(30)}
    assert len(profs) >= 10                 # 30 acc không thể dồn vào vài "máy"


@pytest.mark.parametrize("os_name", ["Windows", "Linux", "Darwin"])
def test_profile_is_consistent(os_name):
    for i in range(60):
        p = fpm.make_profile(f"u{i}", os_name)
        sw, sh = p["screen"]["width"], p["screen"]["height"]
        assert (sw, sh, p["device_scale_factor"]) in fpm.SCREENS[os_name]
        assert p["width"] == sw and 0 < p["height"] < sh                  # cửa sổ nằm trong màn hình
        taskbar = round(fpm.TASKBAR_PX[os_name] / p["device_scale_factor"])
        assert sh - taskbar - p["height"] in fpm.CHROME_UI_PX
        assert p["locale"] == p["languages"][0] == "vi-VN"
        assert p["timezone"] == "Asia/Ho_Chi_Minh" and p["os"] == os_name
        assert "user_agent" not in p                                      # user agent luôn theo Chrome đang chạy
        assert fpm.is_profile(p)


def test_accept_language():
    assert fpm.accept_language(["vi-VN"]) == "vi-VN"
    assert fpm.accept_language(["vi-VN", "vi", "en-US", "en"]) == "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7"


@pytest.mark.parametrize("fp,ok", [({}, False), (None, False), ({"width": 1366}, False),
                                   ({"version": 1, "screen": {"width": 1, "height": 1}}, True)])
def test_is_profile(fp, ok):
    assert fpm.is_profile(fp) is ok


# ------------------------------------------------------------------ ensure_profile (đọc / lưu DB)

@pytest.fixture
def savepoint_db(conn, monkeypatch):
    from sqlalchemy.orm import Session
    import app.db.session as dbs
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))


def _stored(db, uid):
    return db.execute(text("SELECT fingerprint_json FROM accounts WHERE fb_uid=:u"), {"u": uid}).scalar()


def test_ensure_profile_saves_for_db_account(db, savepoint_db):
    acc = Account(fb_uid="t_fp_1", status="active", fingerprint_json={})
    db.add(acc)
    db.commit()
    prof = fpm.ensure_profile(acc)
    assert STABLE(prof) == STABLE(fpm.make_profile("t_fp_1"))
    assert _stored(db, "t_fp_1") == prof and acc.fingerprint_json == prof
    assert fpm.ensure_profile(acc) == prof                    # lần sau: đọc lại đúng bản đó


def test_ensure_profile_keeps_existing(db, savepoint_db, monkeypatch):
    old = {**fpm.make_profile("t_fp_2"), "screen": {"width": 1000, "height": 700}, "width": 1000, "height": 600}
    acc = Account(fb_uid="t_fp_2", status="active", fingerprint_json=old)
    db.add(acc)
    db.commit()
    monkeypatch.setattr(fpm, "make_profile", lambda *a, **k: pytest.fail("không được sinh lại"))
    assert fpm.ensure_profile(acc) == old


def test_ensure_profile_other_process_wins(db, savepoint_db):
    """Tiến trình khác đã lưu cấu hình trong lúc mình đang cầm object cũ -> dùng bản trong DB, không ghi đè."""
    acc = Account(fb_uid="t_fp_3", status="active", fingerprint_json={})
    db.add(acc)
    db.commit()
    theirs = {**fpm.make_profile("khac"), "width": 999}
    db.execute(text("UPDATE accounts SET fingerprint_json = CAST(:f AS json) WHERE fb_uid='t_fp_3'"),
               {"f": __import__("json").dumps(theirs)})
    db.commit()
    assert fpm.ensure_profile(acc) == theirs
    assert _stored(db, "t_fp_3") == theirs


def test_ensure_profile_os_mismatch_warns_not_changes(monkeypatch):
    msgs = []
    monkeypatch.setattr(fpm.logger, "warning", lambda m: msgs.append(m))
    prof = fpm.make_profile("t_fp_4", "Darwin")
    acc = SimpleNamespace(fb_uid="t_fp_4", fingerprint_json=prof)
    monkeypatch.setattr(fpm, "real_os", lambda: "Windows")
    assert fpm.ensure_profile(acc) is prof
    assert msgs and "Darwin" in msgs[0] and "Windows" in msgs[0]


def test_ensure_profile_fake_account_not_saved(monkeypatch):
    """Acc giả (không phải dòng DB, vd check_fingerprint) -> không đụng DB."""
    monkeypatch.setattr(fpm, "save_profile_db", lambda *a: pytest.fail("không được ghi DB"))
    acc = SimpleNamespace(fb_uid="t_fp_5", fingerprint_json={})
    assert STABLE(fpm.ensure_profile(acc)) == STABLE(fpm.make_profile("t_fp_5"))


# ------------------------------------------------------------------ mở trình duyệt thật (trang giả)

PAGE_JS = """async () => ({screen: [screen.width, screen.height], inner: [innerWidth, innerHeight],
  dpr: devicePixelRatio, languages: navigator.languages, ua: navigator.userAgent,
  pv: (await navigator.userAgentData.getHighEntropyValues(['platformVersion'])).platformVersion})"""


async def _open_and_read(acc):
    async with ctx.browser_context(acc, headless=True) as (page, context):
        await context.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html", body="<html></html>"))
        await page.goto("https://www.facebook.com/")
        main = await page.evaluate(PAGE_JS)
        async with context.expect_page() as pi:              # cửa sổ bật lên cũng mang cấu hình acc
            await page.evaluate("() => window.open('https://www.facebook.com/popup')")
        pop = await pi.value
        await pop.wait_for_load_state()
        await asyncio.sleep(0.3)
        popup = await pop.evaluate(PAGE_JS)
    return main, popup


@pytest.mark.browser
def test_browser_uses_and_keeps_profile(db, isolated_cookies):
    a = Account(fb_uid="t_fp_b1", status="active", fingerprint_json={})
    b = Account(fb_uid="t_fp_b2", status="active", fingerprint_json={})
    db.add_all([a, b])
    db.commit()
    m1, pop = asyncio.run(_open_and_read(a))
    prof = _stored(db, "t_fp_b1")
    assert fpm.is_profile(prof)
    assert prof["channel"] == ctx._working_channel in ("chrome", "chromium")      # R3: gắn kênh lần mở đầu
    assert m1["screen"] == [prof["screen"]["width"], prof["screen"]["height"]]
    assert m1["inner"] == [prof["width"], prof["height"]]
    assert abs(m1["dpr"] - prof["device_scale_factor"]) < 0.01
    assert m1["languages"] == prof["languages"]
    assert "Headless" not in m1["ua"]
    if fpm.real_os() == "Linux":
        assert m1["pv"] == ""                                              # Chromium trên Linux báo rỗng (D.0)
    else:
        assert m1["pv"].count(".") == 2                                    # platformVersion thật, 3 số
    assert pop["languages"] == prof["languages"] and pop["pv"] == m1["pv"]

    m2, _ = asyncio.run(_open_and_read(a))                                # mở lại: y hệt
    assert m2 == m1 and _stored(db, "t_fp_b1") == prof

    mb, _ = asyncio.run(_open_and_read(b))                                # acc khác: "máy" khác
    assert STABLE(_stored(db, "t_fp_b2")) != STABLE(prof)
    assert (mb["screen"], mb["inner"], mb["dpr"], mb["languages"]) != (m1["screen"], m1["inner"], m1["dpr"], m1["languages"])
