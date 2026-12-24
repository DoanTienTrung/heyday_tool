"""share_worker xử lý lỗi: lỗi mạng thử lại 1 lần, acc bị chặn -> checkpoint, lỗi thường cộng lỗi cho group."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import app.workers.share_worker as w
from app.db.models import Account, Group, Post, Share

ERR_NET = "Page.goto: net::ERR_TIMED_OUT at https://www.facebook.com/reel/1/\nCall log:\n  - navigating to ..."
J_OK = {"status": "joined", "note": ""}
pytestmark = pytest.mark.usefixtures("no_join_wait")   # test các bước sau join; chờ sau join test ở test_join_wait.py


@pytest.fixture
def env(db):
    G = Group(fb_group_id="t_swe_g", name="TEST swe", url="https://www.facebook.com/groups/t_swe_g",
              status="candidate", fail_count=0, join_fail_count=0)
    A = Account(fb_uid="t_swe_A", status="active")
    P = Post(source="heyday_page", fb_post_id="t_swe_p", url="https://x/t_swe_p", content="Bài", status="dispatched")
    db.add_all([G, A, P]); db.commit()
    return db, G, A, P


def run(env, monkeypatch, join_res, share_res=None, verify_res=("not_found", "", None), prev_error=None):
    db, G, A, P = env
    sh = Share(post_id=P.id, account_id=A.id, group_id=G.id, status="running", scheduled_at=datetime.now(timezone.utc),
               error_message=prev_error)
    db.add(sh); db.flush()

    async def fj(a, u, **kw): return join_res
    async def fs(a, u, g, **kw): return share_res
    async def fv(*a, **kw): return verify_res
    monkeypatch.setattr(w, "join_group", fj)
    monkeypatch.setattr(w, "share_to_group", fs)
    monkeypatch.setattr(w, "check_share_status", fv)
    asyncio.run(w.process_job(db, sh, "t"))
    return sh


def test_network_error_first_time_retries(env, monkeypatch):
    sh = run(env, monkeypatch, J_OK, {"success": False, "status": "error", "share_url": None, "error": ERR_NET})
    _, G, A, _ = env
    assert sh.status == "pending" and sh.error_message.startswith(w.NETWORK_RETRY_MARK)
    assert sh.scheduled_at > datetime.now(timezone.utc) + timedelta(minutes=5)
    assert (G.fail_count or 0) == 0 and A.status == "active"


def test_network_error_second_time_fails(env, monkeypatch):
    sh = run(env, monkeypatch, J_OK, {"success": False, "status": "error", "share_url": None, "error": ERR_NET},
             prev_error=f"{w.NETWORK_RETRY_MARK} share: Page.goto: net::ERR_TIMED_OUT")
    assert sh.status == "network_error" and (env[1].fail_count or 0) == 0


def test_network_error_on_join_retries_without_join_fail(env, monkeypatch):
    sh = run(env, monkeypatch, {"status": "error", "note": "Page.goto: net::ERR_CONNECTION_RESET at https://..."})
    assert sh.status == "pending" and (env[1].join_fail_count or 0) == 0


def test_tool_error_counts_group_fail(env, monkeypatch):
    sh = run(env, monkeypatch, J_OK, {"success": False, "status": "no_group_icon", "share_url": None,
                                      "error": "Không tìm thấy nút Nhóm"})
    assert sh.status == "no_group_icon" and env[1].fail_count == 1 and env[2].status == "active"


def test_non_network_error_counts_group_fail(env, monkeypatch):
    sh = run(env, monkeypatch, J_OK, {"success": False, "status": "error", "share_url": None,
                                      "error": "Locator.click: Timeout 5000ms exceeded"})
    assert sh.status == "error" and env[1].fail_count == 1


def test_join_error_counts_join_fail(env, monkeypatch):
    sh = run(env, monkeypatch, {"status": "error", "note": "dialog=no_dialog, nút join còn đó"})
    assert sh.status == "join_failed" and env[1].join_fail_count == 1


@pytest.mark.parametrize("join_res, share_res, verify_res", [
    (J_OK, {"success": False, "status": "shared_unconfirmed", "share_url": "x", "error": "no toast"},
     ("checkpoint", "Facebook chặn acc: xác nhận bạn là người thật", None)),
    (J_OK, {"success": False, "status": "account_checkpoint", "share_url": None,
            "error": "Facebook bắt xác minh acc (sau khi bấm Đăng)"}, ("not_found", "", None)),
    ({"status": "checkpoint", "note": "Facebook bắt xác minh acc (mở group)"}, None, None),
], ids=["verify_thay_trang_chan", "share_gap_trang_chan", "join_gap_trang_chan"])
def test_checkpoint_marks_account(env, monkeypatch, join_res, share_res, verify_res):
    sh = run(env, monkeypatch, join_res, share_res, verify_res)
    _, G, A, _ = env
    assert sh.status == "account_checkpoint" and A.status == "checkpoint"
    assert (G.fail_count or 0) == 0 and (G.join_fail_count or 0) == 0     # không phải lỗi của group


def test_pending_approval(env, monkeypatch):
    sh = run(env, monkeypatch, J_OK, {"success": True, "status": "shared", "share_url": "x", "error": None},
             ("pending_approval", "thấy bài", None))
    assert sh.status == "pending_approval" and env[2].status == "active"
