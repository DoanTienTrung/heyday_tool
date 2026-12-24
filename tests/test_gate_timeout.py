"""Plan R2 + R6.
R2: chờ cổng giãn cách quá lâu (acc đang được mở ở chỗ khác) -> share/comment dời 30–60 phút với dấu chờ, không
thành 'error', không đẩy lùi đuôi hàng đợi; kiểm tra do người bấm báo lỗi dễ hiểu.
R6: file cookie / file mốc hồ sơ ghi nguyên tử — lỗi giữa chừng thì file cũ còn nguyên, không để file tạm.
Không mở trình duyệt thật (cổng giả báo hết giờ trước khi mở), không ra mạng."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

import app.browser.context as ctx
import app.browser.session_gate as sg
import app.workers.comment_worker as cw
import app.workers.group_membership as gm
import app.workers.share_worker as w
from app.db.models import Account, Comment, Group, Post, Share

NOW = lambda: datetime.now(timezone.utc)   # noqa: E731


@pytest.fixture
def gate_busy(monkeypatch):
    """Cổng giãn cách: acc đang được mở ở chỗ khác quá lâu -> SessionGateTimeout (trước khi mở trình duyệt)."""
    calls = []

    async def busy(fb_uid, max_wait=None):
        calls.append(fb_uid)
        raise sg.SessionGateTimeout(f"acc {fb_uid}: chờ mở trình duyệt quá 1500 giây")
    monkeypatch.setattr(sg, "acquire", busy)

    async def no_launch(*a, **k):
        raise AssertionError("không được mở trình duyệt khi cổng chưa cho")
    monkeypatch.setattr(ctx, "launch_browser", no_launch)
    monkeypatch.setattr(ctx, "launch_profile", no_launch)
    return calls


def _in_retry_window(t):
    return NOW() + timedelta(minutes=29) < t < NOW() + timedelta(minutes=61)


# ------------------------------------------------------------------ share
@pytest.fixture
def share_env(db):
    G = Group(fb_group_id="t_gt_g", name="TEST gt", url="https://www.facebook.com/groups/t_gt_g",
              status="active", fail_count=0, join_fail_count=0)
    A = Account(fb_uid="t_gt_A", status="active")
    P = Post(source="heyday_page", fb_post_id="t_gt_p", url="https://x/t_gt_p", content="Bài", status="dispatched")
    db.add_all([G, A, P]); db.commit()
    sh = Share(post_id=P.id, account_id=A.id, group_id=G.id, status="running", scheduled_at=NOW(), claimed_at=NOW())
    db.add(sh); db.commit()
    return db, sh, A, G, P


def test_share_gate_timeout_defers(share_env, gate_busy):
    db, sh, A, G, P = share_env
    asyncio.run(w.process_job(db, sh, "t"))
    db.expire_all()
    assert gate_busy == ["t_gt_A"]
    assert sh.status == "pending" and sh.claimed_at is None and _in_retry_window(sh.scheduled_at)
    assert sh.error_message.startswith(gm.GATE_MARK) and "chỗ khác" in sh.error_message
    assert A.status == "active" and (G.fail_count or 0) == 0                  # không phải lỗi của acc / group


def test_share_gate_timeout_keeps_network_retry_mark(share_env, gate_busy):
    """Đã thử lại 1 lần vì lỗi mạng -> dời vì cổng vẫn giữ dấu đó (không được thêm lượt thử lại)."""
    db, sh, *_ = share_env
    sh.error_message = f"{w.NETWORK_RETRY_MARK} mở trang: timeout"; db.commit()
    asyncio.run(w.process_job(db, sh, "t"))
    db.expire_all()
    assert sh.error_message.startswith(w.NETWORK_RETRY_MARK) and gm.GATE_MARK in sh.error_message


def test_share_deferred_by_gate_not_queue_tail(share_env, gate_busy):
    from app.scheduler import dispatcher
    db, sh, *_ = share_env
    asyncio.run(w.process_job(db, sh, "t"))
    G2 = Group(fb_group_id="t_gt_g2", name="TEST gt2", url="https://www.facebook.com/groups/t_gt_g2",
               status="active", fail_count=0, join_fail_count=0)
    A2 = Account(fb_uid="t_gt_A2", status="active")
    P2 = Post(source="heyday_page", fb_post_id="t_gt_p2", url="https://x/t_gt_p2", content="Bài 2", status="new")
    db.add_all([G2, A2, P2]); db.flush()
    created = dispatcher._create_shares(db, P2, [(G2, A2)], delay=1, jitter=0)
    assert created[0].scheduled_at < NOW() + timedelta(minutes=5)          # không xếp sau việc đang chờ cổng


def test_share_loop_does_not_mark_error(share_env, gate_busy, conn, monkeypatch):
    """Đi qua đúng vòng lặp worker: việc không bị ghi 'error' như trước R2."""
    from sqlalchemy.orm import Session
    db, sh, *_ = share_env
    monkeypatch.setattr(w, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    jobs = [sh.id]                                     # nhận đúng 1 việc rồi thoát (việc bị dời vẫn 'pending')
    monkeypatch.setattr(w, "claim_job", lambda db_, post_id=None: db_.get(Share, jobs.pop()) if jobs else None)
    monkeypatch.setattr(w, "has_unfinished", lambda db_, post_id: False)
    asyncio.run(w.worker_loop("t", stop_when_idle=True, post_id=sh.post_id))
    db.expire_all()
    assert sh.status == "pending" and gm.GATE_MARK in sh.error_message


# ------------------------------------------------------------------ comment
@pytest.fixture
def cmt_env(db):
    A = Account(fb_uid="t_gt_cA", status="active")
    P = Post(source="heyday_page", fb_post_id="t_gt_cp", url="https://x/t_gt_cp", content="Bài", status="done")
    db.add_all([A, P]); db.commit()
    c = Comment(post_id=P.id, account_id=A.id, strategy="browser", content="hay {TAG} nha", status="running",
                scheduled_at=NOW(), claimed_at=NOW())
    db.add(c); db.commit()
    return db, c, A


def test_comment_gate_timeout_defers(cmt_env, gate_busy):
    db, c, A = cmt_env
    asyncio.run(cw.process_job(db, c, "t"))
    db.expire_all()
    assert gate_busy == ["t_gt_cA"]
    assert c.status == "pending" and c.claimed_at is None and _in_retry_window(c.scheduled_at)
    assert c.error_message.startswith(gm.GATE_MARK) and A.status == "active"


def test_gate_retry_respects_active_hours(cmt_env, gate_busy, monkeypatch):
    """Dời vào đêm -> sang đầu giờ hoạt động (plan 3.3)."""
    from app.config import get_settings
    from app.scheduler import active_hours
    db, c, A = cmt_env
    retry = NOW() + timedelta(minutes=45)
    monkeypatch.setattr(gm, "gate_retry_at", lambda now=None: retry)
    s = retry.astimezone(active_hours.VN_TZ) + timedelta(hours=2)                  # giờ mở cửa: 2 tiếng sau lúc dời
    e = s + timedelta(hours=2)
    monkeypatch.setattr(get_settings(), "ACTIVE_HOURS", f"{s:%H:%M}-{e:%H:%M}")    # -> lúc dời chắc chắn ngoài giờ
    asyncio.run(cw.process_job(db, c, "t"))
    start = active_hours.next_start(retry)
    assert c.status == "pending" and active_hours.can_start(c.scheduled_at)
    assert start <= c.scheduled_at <= start + timedelta(minutes=active_hours.MORNING_SPREAD_MINUTES)


def test_gate_retry_window():
    times = [gm.gate_retry_at() for _ in range(50)]
    assert all(_in_retry_window(t) for t in times) and len({round(t.timestamp()) for t in times}) > 1


# ------------------------------------------------------------------ verify_worker (người bấm kiểm tra)
def test_verify_request_gate_busy_message(db, conn, monkeypatch):
    from sqlalchemy.orm import Session
    import app.workers.verify_worker as vw
    from app.workers import verify_requests as vr
    db.execute(text("UPDATE settings SET key = 'test_hidden:' || key WHERE key LIKE 'verify\\_%'"))   # huỷ cuối test
    P = Post(source="heyday_page", fb_post_id="t_gt_vp", url="https://x/t_gt_vp", content="Bài", status="done")
    db.add(P); db.commit()
    monkeypatch.setattr(vw, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))

    async def busy(db_, post, check=None):
        raise sg.SessionGateTimeout("acc 1: chờ mở trình duyệt quá 1500 giây")
    monkeypatch.setattr(vw, "verify_post_with_viewer", busy)
    vr.request_comment_verify(db, P.id)
    asyncio.run(vw.worker_loop(stop_when_idle=True))
    db.expire_all()
    req = vr.get_comment_request(db, P.id)
    assert req["status"] == "error" and req["error"] == vw.GATE_BUSY_MSG


# ------------------------------------------------------------------ R6: ghi file nguyên tử
def test_write_atomic_replaces_and_leaves_no_tmp(tmp_path):
    p = tmp_path / "cookies_1.json"
    p.write_text("cũ", encoding="utf-8")
    ctx.write_atomic(p, "mới")
    assert p.read_text(encoding="utf-8") == "mới" and [x.name for x in tmp_path.iterdir()] == ["cookies_1.json"]


def test_write_atomic_failure_keeps_old_file(tmp_path, monkeypatch):
    p = tmp_path / "cookies_1.json"
    p.write_text('[{"name": "c_user"}]', encoding="utf-8")

    def boom(src, dst):
        raise OSError("mất điện giữa chừng")
    monkeypatch.setattr(ctx.os, "replace", boom)
    with pytest.raises(OSError):
        ctx.write_atomic(p, "nửa chừng")
    assert p.read_text(encoding="utf-8") == '[{"name": "c_user"}]'
    assert [x.name for x in tmp_path.iterdir()] == ["cookies_1.json"]                # không để file tạm


def test_write_atomic_never_writes_target_directly(tmp_path, monkeypatch):
    """File thật chỉ đổi bằng os.replace từ file tạm cùng thư mục — không bao giờ ghi thẳng (ghi thẳng = nửa vời)."""
    import pathlib
    p = tmp_path / "cookies_1.json"
    p.write_text("cũ", encoding="utf-8")
    written, replaced = [], []
    real_write, real_replace = pathlib.Path.write_text, ctx.os.replace

    def spy_write(self, *a, **k):
        written.append(self)
        return real_write(self, *a, **k)

    def spy_replace(src, dst):
        replaced.append((pathlib.Path(src), pathlib.Path(dst)))
        return real_replace(src, dst)
    monkeypatch.setattr(pathlib.Path, "write_text", spy_write)
    monkeypatch.setattr(ctx.os, "replace", spy_replace)
    ctx.write_atomic(p, "mới")
    assert p not in written and len(replaced) == 1
    src, dst = replaced[0]
    assert dst == p and src != p and src.parent == p.parent and src in written


def test_save_cookies_goes_through_atomic_write(isolated_cookies, monkeypatch):
    uid = "100090000000777"
    cookies = [{"name": "c_user", "value": uid, "domain": ".facebook.com", "path": "/"},
               {"name": "xs", "value": "FAKExs", "domain": ".facebook.com", "path": "/"}]
    written = []
    real = ctx.write_atomic
    monkeypatch.setattr(ctx, "write_atomic", lambda p, t: (written.append(p.name), real(p, t)))
    assert ctx.save_cookies(uid, cookies, to_db=False)
    assert written == [f"cookies_{uid}.json"]
    assert json.loads((isolated_cookies / f"cookies_{uid}.json").read_text(encoding="utf-8"))[0]["value"] == uid
    ctx._write_stamp(isolated_cookies, NOW())
    assert written[-1] == ctx.STAMP_NAME and not list(isolated_cookies.glob(".*.tmp"))
