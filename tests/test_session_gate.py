"""Plan 3.1: cổng giãn cách giữa 2 lần mở trình duyệt của cùng 1 acc (app/browser/session_gate.py).
Chạy trên DB tạm (transaction huỷ cuối test), không mở trình duyệt thật."""
import asyncio
import contextlib
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import text

import app.browser.context as ctx
import app.browser.session_gate as sg
from app.db.models import Account
from conftest import load_script


@pytest.fixture
def gate(db, conn, monkeypatch):
    """Bật cổng; khoảng cách 1 giây, không ngẫu nhiên; acc A, B trong DB tạm."""
    from sqlalchemy.orm import Session
    import app.db.session as dbs
    monkeypatch.setattr(sg, "ENABLED", True)
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    monkeypatch.setattr(sg, "_settings", lambda: SimpleNamespace(
        FB_SESSION_GAP_SECONDS=1, FB_SESSION_GAP_JITTER_SECONDS=0, FB_SESSION_GATE_MAX_WAIT_SECONDS=30))
    monkeypatch.setattr(sg, "POLL_MAX_SECONDS", 0.2)
    db.add_all([Account(fb_uid="t_gate_A", status="active"), Account(fb_uid="t_gate_B", status="active")])
    db.commit()
    return db


def gate_left(db, uid):
    return db.execute(text("SELECT EXTRACT(EPOCH FROM (browser_gate_until - clock_timestamp())) FROM accounts "
                           "WHERE fb_uid = :u"), {"u": uid}).scalar()


def test_unknown_account_has_no_gate(gate):
    assert asyncio.run(sg.acquire("t_gate_khong_co")) < 0.5


def test_second_worker_waits_until_first_closes_plus_gap(gate):
    marks = {}

    async def first():
        await sg.acquire("t_gate_A")
        marks["open1"] = time.monotonic()
        await asyncio.sleep(0.8)                  # phiên đầu đang mở
        sg.release("t_gate_A")                    # đóng -> cổng = +1 giây
        marks["close1"] = time.monotonic()

    async def second():
        await asyncio.sleep(0.1)                  # xin sau, khi phiên đầu đang mở
        await sg.acquire("t_gate_A")
        marks["open2"] = time.monotonic()

    async def both():
        await asyncio.gather(first(), second())
    asyncio.run(both())
    assert marks["open2"] - marks["close1"] >= 0.9           # chờ đủ khoảng cách tính từ lúc đóng
    assert marks["open2"] - marks["open1"] >= 1.7


def test_other_account_not_blocked(gate):
    async def go():
        await sg.acquire("t_gate_A")
        t = time.monotonic()
        await sg.acquire("t_gate_B")
        return time.monotonic() - t
    assert asyncio.run(go()) < 0.5


def test_expired_busy_gate_opens_immediately(gate):
    """Tiến trình trước chết giữa chừng: cổng 'đang mở' hết hạn thì mở được ngay."""
    gate.execute(text("UPDATE accounts SET browser_gate_until = clock_timestamp() - interval '1 minute' "
                      "WHERE fb_uid='t_gate_A'"))
    gate.commit()
    assert asyncio.run(sg.acquire("t_gate_A")) < 0.5
    assert gate_left(gate, "t_gate_A") > sg.BUSY_SECONDS - 5           # giờ đang mở


def test_wait_too_long_raises(gate):
    sg._set_gate("t_gate_A", 100)
    t = time.monotonic()
    with pytest.raises(sg.SessionGateTimeout, match="quá 1 giây"):
        asyncio.run(sg.acquire("t_gate_A", max_wait=1))
    assert time.monotonic() - t < 2


def test_release_uses_gap_plus_jitter(gate, monkeypatch):
    monkeypatch.setattr(sg, "_settings", lambda: SimpleNamespace(
        FB_SESSION_GAP_SECONDS=90, FB_SESSION_GAP_JITTER_SECONDS=60, FB_SESSION_GATE_MAX_WAIT_SECONDS=30))
    lefts = []
    for _ in range(5):
        sg.release("t_gate_A")
        lefts.append(gate_left(gate, "t_gate_A"))
    assert all(88 <= x <= 151 for x in lefts) and len({round(x) for x in lefts}) > 1   # 90..150, có ngẫu nhiên


def test_heartbeat_keeps_long_session_busy(gate):
    async def go():
        await sg.acquire("t_gate_A")
        sg._set_gate("t_gate_A", 2)                   # giả sử hạn 'đang mở' sắp hết
        hb = asyncio.ensure_future(sg.heartbeat("t_gate_A", every=0.1))
        await asyncio.sleep(0.35)
        hb.cancel()
    asyncio.run(go())
    assert gate_left(gate, "t_gate_A") > sg.BUSY_SECONDS - 5


def test_disabled_gate_never_waits(gate, monkeypatch):
    monkeypatch.setattr(sg, "ENABLED", False)
    sg._set_gate("t_gate_A", 100)
    assert asyncio.run(sg.acquire("t_gate_A")) == 0.0


# ------------------------------------------------------------------ browser_context đi qua cổng

@pytest.fixture
def fake_open(monkeypatch):
    log = []

    @contextlib.asynccontextmanager
    async def fake(account, headless=True):
        log.append(time.monotonic())
        yield "page", "context"
    monkeypatch.setattr(ctx, "_open_browser", fake)
    return log


def test_browser_context_goes_through_gate(gate, fake_open):
    acc = gate.query(Account).filter_by(fb_uid="t_gate_A").one()

    async def go():
        async with ctx.browser_context(acc) as pc:
            assert pc == ("page", "context")
            closed = time.monotonic()
        async with ctx.browser_context(acc):
            pass
        return closed
    closed = asyncio.run(go())
    assert fake_open[1] - closed >= 0.9                       # lần mở thứ 2 chờ đủ khoảng cách


def test_browser_context_releases_on_error(gate, fake_open):
    acc = gate.query(Account).filter_by(fb_uid="t_gate_A").one()

    async def go():
        async with ctx.browser_context(acc):
            raise ValueError("lỗi giữa phiên")
    with pytest.raises(ValueError):
        asyncio.run(go())
    left = gate_left(gate, "t_gate_A")
    assert 0 < left <= 1.1                                    # đã chuyển từ 'đang mở' sang khoảng cách


# ------------------------------------------------------------------ migrate trên DB cũ (chưa có cột)

def test_migration_adds_column_on_old_db(conn):
    mig = load_script("migrate_browser_gate")
    conn.execute(text("ALTER TABLE accounts DROP COLUMN browser_gate_until"))       # giả DB cũ (huỷ cuối test)
    assert mig.apply(conn) == [("browser_gate_until", "timestamp with time zone")]
    assert mig.apply(conn) == [("browser_gate_until", "timestamp with time zone")]  # chạy lại vẫn an toàn
