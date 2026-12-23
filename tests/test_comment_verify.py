"""Kiểm tra lại comment qua Graph API (strategies/comment_verify.verify_comment) — Graph giả, không gọi Facebook."""
import pytest

import app.strategies.comment_verify as cv
from app.db.models import Comment, Post
from app.strategies.api_comment import GraphError

PAGE_TAG = [{"id": "29240978268895626", "name": "Tổng Đại Lý Vé Máy Bay Heybay"}]
ANSWERS = {
    "C_VIS": {"id": "C_VIS", "is_hidden": False, "message_tags": PAGE_TAG},
    "C_HID": {"id": "C_HID", "is_hidden": True, "message_tags": PAGE_TAG},
    "C_NOTAG": {"id": "C_NOTAG", "is_hidden": False, "message_tags": []},
    "C_DEL": GraphError(400, 100, 33, "Unsupported get request. Object with ID 'x' does not exist"),
    "C_ERR": GraphError(500, 2, None, "Service temporarily unavailable"),
    "C_BACK": {"id": "C_BACK", "is_hidden": False, "message_tags": PAGE_TAG},
}


@pytest.fixture
def run(db, monkeypatch):
    def fake_graph(method, path, **k):
        a = ANSWERS[path]
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(cv, "_graph", fake_graph)
    pp = Post(source="heyday_page", fb_post_id="TESTV_page", url="u", content="t")
    gp = Post(source="group_post", fb_post_id="TESTV_grp", url="u", content="t")
    db.add_all([pp, gp]); db.flush()

    def _run(cid, status="posted", group=False, strategy="api"):
        c = Comment(post_id=(gp if group else pp).id, strategy=strategy, content="x {TAG}", status=status,
                    comment_id=cid, tag_succeeded=True)
        db.add(c); db.flush()
        return c, cv.verify_comment(db, c)
    return _run


def test_visible(run):
    c, r = run("C_VIS")
    assert c.status == "posted" and c.tag_succeeded and c.verified_at


def test_hidden(run):
    c, r = run("C_HID")
    assert c.status == "hidden" and "bị ẩn" in (c.error_message or "")


def test_tag_removed(run):
    c, r = run("C_NOTAG")
    assert c.status == "posted" and c.tag_succeeded is False


def test_deleted(run):
    c, r = run("C_DEL")
    assert c.status == "deleted"


def test_graph_error_keeps_status(run):
    c, r = run("C_ERR")
    assert r[0] == "error" and c.status == "posted" and c.verified_at is None


def test_unhidden_back_to_posted(run):
    c, r = run("C_BACK", status="hidden")
    assert c.status == "posted"


def test_group_comment_unsupported(run):
    c, r = run("G1", group=True)
    assert r[0] == "unsupported" and c.status == "posted"


def test_no_comment_id_unsupported(run):
    c, r = run(None)
    assert r[0] == "unsupported"


def test_pending_skipped(run):
    c, r = run("C_VIS", status="pending")
    assert r[0] == "skipped" and c.status == "pending"


def test_account_comment_not_found_is_unknown(run):
    """Token Page không đọc được comment của acc -> 'không tồn tại' chưa chắc đã bị xoá."""
    c, r = run("C_DEL", strategy="browser")
    assert r[0] == "unknown" and c.status == "posted"
