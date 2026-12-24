"""Plan R1: hồ sơ trình duyệt của acc đang bị 1 trình duyệt khác giữ -> ProfileBusy -> share/comment dời 30–60 phút
(như R2), KHÔNG mở phiên tạm (trình duyệt sạch, dễ bị checkpoint, có thể thành 2 phiên cùng lúc trên 1 acc).
Mở hồ sơ lỗi vì lý do khác -> văng lỗi thật, cũng không mở phiên tạm.
Không mở trình duyệt thật (launch_profile giả), không ra mạng."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import app.browser.context as ctx
import app.browser.session_gate as sg
import app.workers.comment_worker as cw
import app.workers.group_membership as gm
import app.workers.share_worker as w
from app.db.models import Account, Comment, Group, Post, Share

NOW = lambda: datetime.now(timezone.utc)   # noqa: E731
CLOSED = "BrowserType.launch_persistent_context: Target page, context or browser has been closed"   # đo thật trên Windows


# ------------------------------------------------------------------ nhận diện khoá hồ sơ
def test_windows_lockfile_held_is_busy(tmp_path, monkeypatch):
    (tmp_path / ctx.WIN_LOCK).write_text("")

    def held(*a, **k):
        raise PermissionError("đang bị Chrome giữ")
    monkeypatch.setattr(ctx, "open", held, raising=False)        # đo thật: Chrome đang mở -> mở đọc bị PermissionError
    assert "máy này" in ctx.profile_lock_holder(tmp_path)


def test_windows_stale_lockfile_is_not_busy(tmp_path):
    (tmp_path / ctx.WIN_LOCK).write_text("")                     # còn file mà mở được = Chrome không giữ
    assert ctx.profile_lock_holder(tmp_path) is None


def test_no_lock_is_not_busy(tmp_path):
    assert ctx.profile_lock_holder(tmp_path) is None
    assert ctx.profile_lock_holder(tmp_path / "chua-co") is None


def test_singleton_lock_holder(monkeypatch):
    host = ctx.socket.gethostname()
    monkeypatch.setattr(ctx, "_pid_alive", lambda pid: pid == 21)
    assert "21" in ctx.singleton_holder(f"{host}-21")                        # cùng máy, tiến trình còn sống
    assert ctx.singleton_holder(f"{host}-99") is None                        # cùng máy, tiến trình đã chết: khoá cũ
    assert "may-khac" in ctx.singleton_holder("may-khac-21")                 # máy khác (container khác) giữ
    assert ctx.singleton_holder(f"{host}-abc") is None


def test_pid_alive_never_kills_on_windows(monkeypatch):
    """Trên Windows os.kill là TẮT tiến trình -> không được gọi."""
    monkeypatch.setattr(ctx.os, "name", "nt")
    monkeypatch.setattr(ctx.os, "kill", lambda *a: pytest.fail("không được gọi os.kill trên Windows"))
    assert ctx._pid_alive(1234) is True


# ------------------------------------------------------------------ _open_browser: không mở phiên tạm
@pytest.fixture
def no_temp(monkeypatch):
    async def temp(*a, **k):
        raise AssertionError("không được mở phiên tạm thay hồ sơ (R1)")
    monkeypatch.setattr(ctx, "launch_browser", temp)


def _launch_fails(monkeypatch, msg=CLOSED):
    async def fail(*a, **k):
        raise RuntimeError(msg)
    monkeypatch.setattr(ctx, "launch_profile", fail)


async def _open(acc):
    async with ctx.browser_context(acc, headless=True):
        raise AssertionError("không được mở được")


@pytest.fixture
def acc(db, isolated_cookies):
    a = Account(fb_uid="t_pb_A", status="active", fingerprint_json={})
    db.add(a); db.commit()
    return a


def test_locked_profile_raises_profile_busy(acc, no_temp, monkeypatch):
    _launch_fails(monkeypatch)
    monkeypatch.setattr(ctx, "profile_lock_holder", lambda d: "trình duyệt khác trên máy này đang mở hồ sơ")
    with pytest.raises(sg.ProfileBusy) as ei:
        asyncio.run(_open(acc))
    assert isinstance(ei.value, sg.AccountBusy) and "máy này" in ei.value.why and "t_pb_A" in str(ei.value)


def test_singleton_error_message_is_busy(acc, no_temp, monkeypatch):
    """Linux: lỗi ghi rõ ProcessSingleton (đo thật trong Docker) -> bận dù không đọc được khoá."""
    _launch_fails(monkeypatch, "Failed to create a ProcessSingleton for your profile directory.")
    monkeypatch.setattr(ctx, "profile_lock_holder", lambda d: None)
    with pytest.raises(sg.ProfileBusy):
        asyncio.run(_open(acc))


def test_other_profile_error_raises_without_temp_session(acc, no_temp, monkeypatch):
    errs = []
    monkeypatch.setattr(ctx.logger, "warning", lambda m: errs.append(m))
    _launch_fails(monkeypatch, "hồ sơ hỏng")
    monkeypatch.setattr(ctx, "profile_lock_holder", lambda d: None)
    with pytest.raises(RuntimeError, match="hồ sơ hỏng") as ei:
        asyncio.run(_open(acc))
    assert not isinstance(ei.value, sg.AccountBusy)                          # lỗi thật -> không dời vô hạn
    assert any("không mở phiên tạm" in e for e in errs)


def test_busy_profile_releases_gate(acc, no_temp, monkeypatch):
    """Hồ sơ bận vẫn trả cổng giãn cách (không giữ cổng của acc tới khi hết hạn)."""
    released = []
    monkeypatch.setattr(sg, "release", lambda uid: released.append(uid))
    _launch_fails(monkeypatch)
    monkeypatch.setattr(ctx, "profile_lock_holder", lambda d: "x")
    with pytest.raises(sg.ProfileBusy):
        asyncio.run(_open(acc))
    assert released == ["t_pb_A"]


# ------------------------------------------------------------------ worker: dời như R2
@pytest.fixture
def profile_busy(monkeypatch, no_temp, isolated_cookies):
    _launch_fails(monkeypatch)
    monkeypatch.setattr(ctx, "profile_lock_holder", lambda d: "hồ sơ đang bị khoá bởi máy khác (may-cu)")


def _in_retry_window(t):
    return NOW() + timedelta(minutes=29) < t < NOW() + timedelta(minutes=61)


def test_share_profile_busy_defers(db, profile_busy):
    G = Group(fb_group_id="t_pb_g", name="TEST pb", url="https://www.facebook.com/groups/t_pb_g",
              status="active", fail_count=0, join_fail_count=0)
    A = Account(fb_uid="t_pb_sA", status="active", fingerprint_json={})
    P = Post(source="heyday_page", fb_post_id="t_pb_p", url="https://x/t_pb_p", content="Bài", status="dispatched")
    db.add_all([G, A, P]); db.commit()
    sh = Share(post_id=P.id, account_id=A.id, group_id=G.id, status="running", scheduled_at=NOW(), claimed_at=NOW())
    db.add(sh); db.commit()
    asyncio.run(w.process_job(db, sh, "t"))
    db.expire_all()
    assert sh.status == "pending" and sh.claimed_at is None and _in_retry_window(sh.scheduled_at)
    assert sh.error_message.startswith(gm.GATE_MARK) and "may-cu" in sh.error_message     # lý do cụ thể để soát
    assert A.status == "active" and (G.fail_count or 0) == 0


def test_comment_profile_busy_defers(db, profile_busy):
    A = Account(fb_uid="t_pb_cA", status="active", fingerprint_json={})
    P = Post(source="heyday_page", fb_post_id="t_pb_cp", url="https://x/t_pb_cp", content="Bài", status="done")
    db.add_all([A, P]); db.commit()
    c = Comment(post_id=P.id, account_id=A.id, strategy="browser", content="hay {TAG} nha", status="running",
                scheduled_at=NOW(), claimed_at=NOW())
    db.add(c); db.commit()
    asyncio.run(cw.process_job(db, c, "t"))
    db.expire_all()
    assert c.status == "pending" and _in_retry_window(c.scheduled_at)
    assert c.error_message.startswith(gm.GATE_MARK) and "may-cu" in c.error_message and A.status == "active"


def test_gate_note_reason_optional():
    t = NOW()
    assert "(" + "lý do" + ")" in gm.gate_note(t, "lý do") and "()" not in gm.gate_note(t)
