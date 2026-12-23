"""Lưu cookie vào cả file và DB, không ghi đè cookie tốt bằng cookie đã đăng xuất (app/browser/context.py)."""
import asyncio
import json
import time

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

import app.browser.context as ctxm
import app.db.session as dbs
from app.db.models import Account

UID = "999000111222"


def ck(uid=UID, xs="XS_NEW", extra=None):
    cs = [{"name": "c_user", "value": uid, "domain": ".facebook.com", "path": "/"},
          {"name": "xs", "value": xs, "domain": ".facebook.com", "path": "/"}] if uid else []
    return cs + (extra or [])


def xs_of(cs):
    return {c["name"]: c["value"] for c in cs}.get("xs") if cs else None


@pytest.mark.parametrize("cookies, ok", [
    (ck(), True),
    (ck(uid=None), False),            # không có c_user
    (ck(uid="123"), False),           # c_user của acc khác
    ([ck()[0]], False),               # thiếu xs
    ([], False),
])
def test_cookies_logged_in(cookies, ok):
    assert (ctxm.cookies_logged_in(UID, cookies) is None) == ok


@pytest.fixture
def env(conn, monkeypatch, tmp_path):
    """Cookie ghi vào thư mục tạm; save_cookies_db dùng session trong transaction tạm."""
    monkeypatch.setattr(ctxm, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    db = Session(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
    acc = Account(fb_uid=UID, cookies_json=ck(xs="XS_OLD"), status="active")
    db.add(acc); db.commit()

    def dbval():
        return db.execute(text("SELECT cookies_json FROM accounts WHERE fb_uid=:u"), {"u": UID}).scalar()

    def fileval(uid=UID):
        return json.loads((tmp_path / f"cookies_{uid}.json").read_text(encoding="utf-8"))
    yield dict(db=db, acc=acc, dbval=dbval, fileval=fileval, tmp=tmp_path)
    db.close()


def test_save_good_cookies_to_file_and_db(env):
    assert ctxm.save_cookies(UID, ck(xs="XS_A")) is True
    assert xs_of(env["fileval"]()) == "XS_A"
    assert xs_of(env["dbval"]()) == "XS_A"


def test_logged_out_cookies_do_not_overwrite(env):
    ctxm.save_cookies(UID, ck(xs="XS_A"))
    assert ctxm.save_cookies(UID, ck(uid=None, extra=[{"name": "fr", "value": "x"}])) is False
    assert xs_of(env["fileval"]()) == "XS_A"
    assert xs_of(env["dbval"]()) == "XS_A"


def test_account_not_in_db_still_saves_file(env):
    assert ctxm.save_cookies("555", ck(uid="555")) is True
    assert (env["tmp"] / "cookies_555.json").exists()


@pytest.mark.browser
def test_browser_context_roundtrip(env):
    """Chromium cục bộ, không proxy, không mở trang nào: nạp cookie từ DB, đóng thì lưu cookie đã xoay."""
    db, acc = env["db"], env["acc"]
    db.execute(text("UPDATE accounts SET cookies_json = CAST(:c AS json) WHERE fb_uid=:u"),
               {"c": json.dumps(ck(xs="XS_DB")), "u": UID})
    db.commit(); db.refresh(acc)

    async def use_browser(new_xs):
        async with ctxm.browser_context(acc, headless=True) as (page, context):
            got = {c["name"]: c["value"] for c in await context.cookies("https://www.facebook.com")}
            await context.add_cookies([{"name": "xs", "value": new_xs, "domain": ".facebook.com", "path": "/"}])
            return got

    assert asyncio.run(use_browser("XS_ROTATED")).get("xs") == "XS_DB"          # nạp từ DB
    assert xs_of(env["dbval"]()) == "XS_ROTATED"                                  # đóng -> DB nhận cookie mới
    assert xs_of(env["fileval"]()) == "XS_ROTATED"
    assert xs_of(acc.cookies_json) == "XS_ROTATED" and acc not in db.dirty       # nơi gọi commit không ghi đè
    assert asyncio.run(use_browser("XS_2")).get("xs") == "XS_ROTATED"            # lần sau dùng cookie mới nhất

    async def logout():
        async with ctxm.browser_context(acc, headless=True) as (page, context):
            await context.clear_cookies()
    asyncio.run(logout())
    assert xs_of(env["dbval"]()) == "XS_2"                                        # bị đăng xuất -> giữ cookie tốt


@pytest.mark.slow
def test_locked_account_row_skips_without_hanging(engine, monkeypatch):
    """Nơi khác đang khoá dòng account -> save_cookies_db bỏ qua sau ~5 s (lock_timeout), không treo."""
    from sqlalchemy.orm import sessionmaker
    monkeypatch.setattr(dbs, "SessionLocal", sessionmaker(bind=engine))
    holder = engine.connect(); htx = holder.begin()
    try:
        row = holder.execute(text("SELECT fb_uid, cookies_json FROM accounts ORDER BY id LIMIT 1 FOR UPDATE")).first()
        if row is None:
            pytest.skip("DB chưa có account nào")
        t0 = time.time()
        r = ctxm.save_cookies_db(row[0], row[1])     # ghi lại đúng giá trị cũ: nếu lọt cũng không đổi gì
        dt = time.time() - t0
    finally:
        htx.rollback(); holder.close()
    # thử lại 3 lần × lock_timeout 3 s + nghỉ 1 s giữa các lần ≈ 11 s; vẫn không treo
    assert r is False and 8 <= dt < 20


# ------------------------------------------------------------------ plan 0.2: chọn cookie mới hơn giữa DB và file
from datetime import datetime, timedelta, timezone   # noqa: E402
import os                                            # noqa: E402


def _set_file(tmp, cookies, when: datetime):
    p = tmp / f"cookies_{UID}.json"
    p.write_text(json.dumps(cookies), encoding="utf-8")
    os.utime(p, (when.timestamp(), when.timestamp()))


def _acc(db_cookies, db_t):
    import types
    return types.SimpleNamespace(fb_uid=UID, cookies_json=db_cookies, cookies_saved_at=db_t)


T0 = datetime(2026, 12, 23, 8, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("db_xs, db_t, file_xs, file_t, want_xs, want_src", [
    ("XS_DB", T0, "XS_FILE", T0 + timedelta(hours=1), "XS_FILE", "file"),     # ghi DB hụt -> file mới hơn
    ("XS_DB", T0 + timedelta(hours=1), "XS_FILE", T0, "XS_DB", "db"),         # DB mới hơn (vd nhập acc lại)
    ("XS_DB", T0, "XS_FILE", T0, "XS_DB", "db"),                              # bằng nhau -> DB
    ("XS_DB", None, "XS_FILE", T0, "XS_FILE", "file"),                        # dữ liệu cũ chưa có mốc -> file
    ("XS_DB", T0, None, None, "XS_DB", "db"),                                 # không có file
    (None, None, "XS_FILE", T0, "XS_FILE", "file"),                           # DB trống
    ("XS_DB", T0, "BAD", T0 + timedelta(hours=1), "XS_DB", "db"),             # file mới hơn nhưng đã đăng xuất
], ids=["file_moi_hon", "db_moi_hon", "bang_nhau", "db_chua_co_moc", "khong_file", "db_trong", "file_dang_xuat"])
def test_pick_cookies(db_xs, db_t, file_xs, file_t, want_xs, want_src, monkeypatch, tmp_path):
    monkeypatch.setattr(ctxm, "SESSIONS_DIR", tmp_path)
    synced = []
    monkeypatch.setattr(ctxm, "save_cookies_db", lambda uid, c, attempts=3, saved_at=None: synced.append(xs_of(c)) or True)
    if file_xs:
        _set_file(tmp_path, ck(uid=None) if file_xs == "BAD" else ck(xs=file_xs), file_t)
    cookies, src = ctxm.pick_cookies(_acc(ck(xs=db_xs) if db_xs else None, db_t))
    assert (xs_of(cookies), src) == (want_xs, want_src)
    # file thắng DB đang có -> chép vào DB; các trường hợp khác không ghi gì
    assert synced == (["XS_FILE"] if want_src == "file" and db_xs else [])


def test_pick_cookies_syncs_file_into_db(env):
    """Trên DB tạm: file mới hơn -> nạp file và DB được cập nhật luôn, kèm mốc giờ."""
    db, acc = env["db"], env["acc"]
    acc.cookies_saved_at = T0
    db.commit()
    _set_file(env["tmp"], ck(xs="XS_FILE"), T0 + timedelta(hours=2))
    cookies, src = ctxm.pick_cookies(acc)
    assert (xs_of(cookies), src) == ("XS_FILE", "file")
    assert xs_of(env["dbval"]()) == "XS_FILE"
    t = db.execute(text("SELECT cookies_saved_at FROM accounts WHERE fb_uid=:u"), {"u": UID}).scalar()
    assert t == T0 + timedelta(hours=2)
    assert xs_of(acc.cookies_json) == "XS_FILE" and acc not in db.dirty


def test_save_retries_then_succeeds(env, monkeypatch):
    """Lần 1 ghi DB hụt (giả lập dòng bị khoá) -> thử lại -> lần 2 ghi được, kèm mốc giờ."""
    monkeypatch.setattr(ctxm, "DB_RETRY_WAIT_S", 0)
    real = dbs.SessionLocal
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        s = real()
        if calls["n"] == 1:
            def boom(*a, **k):
                raise RuntimeError("lock timeout (giả lập)")
            s.execute = boom
        return s
    monkeypatch.setattr(dbs, "SessionLocal", flaky)
    assert ctxm.save_cookies(UID, ck(xs="XS_RETRY")) is True
    assert calls["n"] == 2 and xs_of(env["dbval"]()) == "XS_RETRY"
    t = env["db"].execute(text("SELECT cookies_saved_at FROM accounts WHERE fb_uid=:u"), {"u": UID}).scalar()
    assert t is not None and abs((t - ctxm._file_time(env["tmp"] / f"cookies_{UID}.json")).total_seconds()) < 1
