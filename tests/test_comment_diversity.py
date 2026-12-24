"""Plan 5.2a: comment đa dạng hơn — so trùng chặt hơn, tag không luôn ở đầu/cuối câu, comment của Page không tự tag
Page. Không gọi AI thật (AI giả / mẫu dự phòng), không đụng Facebook (Graph API giả)."""
import random
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import app.ai.comment_cache as cc
import app.ai.comment_gen as cg
import app.strategies.api_comment as api
import app.strategies.comment_verify as cv
from app import report
from app.ai.prompts import PAGE_TEMPLATES, TAG_PLACEHOLDER as TAG, TEMPLATES
from app.db.models import Comment, Post
from app.workers import comment_worker as cw

PAGE = "Tổng Đại Lý Vé Máy Bay Heybay"


def ok(text, existing=(), voice="customer"):
    return cg.validate_comment(text, list(existing), PAGE, voice)


# ------------------------------------------------------------------ so trùng chặt hơn
def test_similarity_limit_tighter():
    a = "Mình đang tính bay Phú Quốc tháng sau, chắc nhờ {TAG} canh vé giúp"
    b = "Mình cũng đang tính bay Đà Lạt tháng sau, nhờ {TAG} canh giúp vé rẻ"
    assert 0.6 <= cg._similar(a, b) < 0.75                       # ngưỡng cũ 0.75 cho qua
    assert "giống comment đã có" in ok(a, [b])
    assert ok("Năm ngoái nhà mình bay Huế, nhờ {TAG} xếp giờ bay hợp lý ghê", [b]) is None


def test_same_opening_rejected():
    old = "Cho mình hỏi chặng Hà Nội đi Sài Gòn bên {TAG} còn giờ sáng không"
    assert "mở đầu giống" in ok("Cho mình hỏi thêm về hành lý ký gửi, nhờ {TAG} tư vấn giúp nha", [old])
    assert ok("Cho em hỏi thêm về hành lý ký gửi, nhờ {TAG} tư vấn giúp nha", [old]) is None   # 2 chữ đầu trùng: được


# ------------------------------------------------------------------ vị trí tag
@pytest.mark.parametrize("text, pos", [
    ("{TAG} ơi, cho mình hỏi lịch bay dịp Tết với", "start"),
    ("  {TAG}, bài này hữu ích quá trời luôn đó", "start"),
    ("Thông tin hữu ích, lưu lại rồi, cảm ơn {TAG}", "end"),
    ("Thông tin hữu ích, lưu lại rồi, cảm ơn {TAG} ✈️!", "end"),
    ("Thông tin hữu ích, cảm ơn {TAG} nhiều nha", "middle"),
    ("Không có tag nào ở đây", None),
])
def test_tag_position(text, pos):
    assert cg.tag_position(text) == pos


def test_at_most_one_end_and_one_start_tag_per_post():
    end1 = "Bài viết dễ hiểu, lưu lại để dùng dần, cảm ơn {TAG}"
    end2 = "Đang tính đi Nhật mùa hoa anh đào, chắc phải hỏi {TAG}"
    start1 = "{TAG} ơi, chặng Hà Nội đi Đà Lạt cuối tuần còn vé không"
    start2 = "{TAG} cho mình xin lịch bay đi Phú Quốc tháng sau nha"
    mid = "Nhà mình cũng định bay Tết, để mình hỏi {TAG} thêm cho chắc"
    assert ok(end2) is None and "tag ở cuối" in ok(end2, [end1])
    assert ok(start2) is None and "tag ở đầu" in ok(start2, [start1])
    assert ok(end2, [start1, mid]) is None and ok(start2, [end1, mid]) is None
    assert ok(mid, [end1, start1]) is None                        # tag giữa câu: không giới hạn


def test_ensure_tag_does_not_pile_up_at_end():
    end_old = "Bài viết dễ hiểu, lưu lại để dùng dần, cảm ơn {TAG}"
    base = "Nhà mình cũng tính bay Đà Nẵng dịp lễ năm nay"
    random.seed(1)
    for _ in range(40):
        t = cg._ensure_tag(base, "customer", [end_old])
        assert t.count(TAG) == 1 and cg.tag_position(t) == "middle"
    seen = {cg.tag_position(cg._ensure_tag(base, "customer", [])) for _ in range(60)}
    assert seen == {"middle", "end"}                              # chưa có tag cuối nào -> được dùng 1 lần


def test_ai_batch_all_ending_with_tag_only_one_kept(monkeypatch):
    """AI trả 3 câu đều '... cảm ơn {TAG}' -> chỉ giữ 1, còn lại bù bằng cách khác (không còn 3 câu tag cuối)."""
    lines = ["Thông tin về hành lý rất hữu ích cho chuyến sắp tới, cảm ơn {TAG}",
             "Nhà mình chuẩn bị bay Phú Quốc nên lưu lại liền, cảm ơn {TAG}",
             "Đúng lúc đang cần tìm hiểu giờ bay đêm, đọc xong yên tâm hẳn, cảm ơn {TAG}"]
    calls = []

    def fake_ai(model, system, user):
        calls.append(model)
        return "\n".join(lines)
    monkeypatch.setattr(cg, "_providers", lambda: [("fake", fake_ai, ["m1"])])
    out = cg.generate_comment_batch("Bài về hành lý ký gửi khi bay", k=3, page_name=PAGE)
    assert len(out) == 3
    assert sum(cg.tag_position(r.text) == "end" for r in out) == 1
    assert all(r.text.count(TAG) == 1 for r in out)
    for i, r in enumerate(out):                                   # cả bộ vẫn qua luật với nhau
        assert ok(r.text, [o.text for o in out[:i]]) is None, r.text


def test_customer_templates_give_distinct_valid_comments():
    random.seed(3)
    used = []
    for _ in range(5):
        t = cg._template("Săn vé máy bay giá tốt dịp Tết, hành lý 20kg", used, PAGE)
        assert ok(t, used) is None, t
        used.append(t)
    assert sum(cg.tag_position(t) == "end" for t in used) <= 1


# ------------------------------------------------------------------ comment của Page không tự tag Page
def test_page_voice_rejects_any_tag():
    assert "không tự tag" in ok("Anh/chị để lại hành trình, {TAG} báo giá ngay nhé", voice="page")
    assert "không tự tag" in ok("Anh/chị để lại hành trình, @Heybay báo giá ngay nhé", voice="page")
    assert ok("Anh/chị để lại hành trình và ngày bay, bên em báo giá ngay nhé", voice="page") is None
    assert "cần đúng 1" in ok("Anh/chị để lại hành trình và ngày bay, bên em báo giá ngay nhé")   # khách vẫn phải tag


def test_page_voice_strips_tag_from_ai_output():
    raw = "Anh/chị để lại hành trình, [TAG] báo giá và giờ bay phù hợp nhé"
    t = cg._ensure_tag(cg._clean(raw), "page")
    assert t == "Anh/chị để lại hành trình, bên em báo giá và giờ bay phù hợp nhé" and ok(t, voice="page") is None


def test_page_templates_and_prompt_have_no_tag(monkeypatch):
    assert all(TAG not in t and ok(t, voice="page") is None for t in PAGE_TEMPLATES)
    monkeypatch.setattr(cg, "_providers", lambda: [])             # không có AI -> mẫu dự phòng
    for _ in range(5):
        assert TAG not in cg.generate_comment_detailed("bài", voice="page", page_name=PAGE).text
    system, _ = cg._build_prompts("bài", "heyday_page", PAGE, [], voice="page")
    assert "Bắt buộc có đúng 1 lần" not in system and "KHÔNG tag Page" in system
    system, _ = cg._build_prompts("bài", "heyday_page", PAGE, [], voice="customer")
    assert "Bắt buộc có đúng 1 lần" in system and "GIỮA câu" in system


def test_old_page_pool_with_tag_not_reused(db, monkeypatch):
    """Kho biến thể cũ (giọng Page còn {TAG}) -> không dùng lại, sinh mới."""
    post = Post(source="heyday_page", fb_post_id="t_div_1", url="https://fb.com/t_div/1", content="Vé Tết", status="new")
    db.add(post); db.flush()
    cc.save_pool(post, ["Anh/chị để lại hành trình và ngày bay, {TAG} báo giá ngay nhé"], "page")
    fresh = "Anh/chị cần bay dịp Tết cứ để lại hành trình, bên em báo giá ngay ạ"
    monkeypatch.setattr(cc, "generate_comment_batch",
                        lambda *a, **k: [SimpleNamespace(text=fresh, provider="fake", model="m")])
    assert cc.pick_comments(db, post, 1, voice="page") == [fresh]


# ------------------------------------------------------------------ sau khi đăng: không tag = cố ý, không phải lỗi
def _c(content, status="posted", tag=False):
    return Comment(post_id=1, content=content, status=status, tag_succeeded=tag)


def test_mark_posted_untagged_page_comment_is_not_error():
    c = _c("Anh/chị để lại hành trình, bên em báo giá nhé", status="running")
    cw._mark_posted(c, "1_2", "https://fb.com/c", False, "comment không có tag nào", None)
    assert c.status == "posted" and c.tag_succeeded is None and c.error_message is None
    c = _c("Hay quá, để mình hỏi {TAG} thêm nha", status="running")
    cw._mark_posted(c, "1_3", "https://fb.com/c", False, "comment không có tag nào", None)
    assert c.tag_succeeded is False and "không có tag" in c.error_message     # comment có tag mà mất tag: vẫn báo


def test_api_comment_untagged_reads_once_no_wait(monkeypatch):
    calls = []

    def fake_graph(method, path, **kw):
        calls.append(method)
        return {"id": "P_C1"} if method == "POST" else {"id": "P_C1", "message_tags": [], "permalink_url": "https://fb.com/x"}
    monkeypatch.setattr(api, "_graph", fake_graph)
    monkeypatch.setattr(api.time, "sleep", lambda s: pytest.fail("không được chờ đọc lại tag"))
    res = api.post_comment_api("P", "Anh/chị để lại hành trình, bên em báo giá nhé")
    assert res.status == "posted" and res.tag_succeeded is None and res.comment_url == "https://fb.com/x"
    assert calls == ["POST", "GET"] and "@[" not in res.message


def test_verify_keeps_untagged_page_comment(db, monkeypatch):
    post = Post(source="heyday_page", fb_post_id="t_div_2", url="https://fb.com/t_div/2", content="x", status="done")
    db.add(post); db.flush()
    c = Comment(post_id=post.id, strategy="api", content="Bên em còn vé Tết, anh/chị hỏi sớm nhé", status="posted",
                comment_id="C1")
    db.add(c); db.flush()
    c.tag_succeeded = None                        # như sau _mark_posted (lúc tạo, cột mặc định False)
    monkeypatch.setattr(cv, "check_comment", lambda cid: ("visible", False, "đang hiện; không có tag"))
    cv.verify_comment(db, c)
    assert c.status == "posted" and c.tag_succeeded is None
    viewer = SimpleNamespace(id=99)
    cv.apply_viewer_result(c, SimpleNamespace(verdict="visible", tag_ok=False, note=""), viewer, datetime.now(timezone.utc))
    assert c.tag_succeeded is None


@pytest.mark.parametrize("content, status, tag, state, text", [
    ("Bên em còn vé Tết, anh/chị hỏi sớm nhé", "posted", None, "not_needed", "Không cần (comment của Page)"),
    ("Hay quá, để mình hỏi {TAG} thêm nha", "posted", True, "ok", "Có"),
    ("Hay quá, để mình hỏi {TAG} thêm nha", "hidden", False, "failed", "Không"),
    ("Hay quá, để mình hỏi {TAG} thêm nha", "pending", False, None, ""),
])
def test_tag_state_for_report_and_dashboard(content, status, tag, state, text):
    c = _c(content, status, tag)
    assert report.tag_state(c) == state and report.TAG_TEXT.get(report.tag_state(c), "") == text


@pytest.mark.parametrize("seed", range(5))
def test_ai_forgot_tag_not_added_at_end_when_post_has_one(monkeypatch, seed):
    """AI quên tag cả 3 câu, bài đã có 1 comment tag cuối -> tag gắn thêm phải nằm giữa câu, giữ đủ 3 câu của AI."""
    end_old = "Bài viết dễ hiểu, lưu lại để dùng dần, cảm ơn {TAG}"
    lines = ["Nhà mình cũng tính bay Đà Nẵng dịp lễ năm nay",
             "Hành lý ký gửi 20kg là vừa đủ cho chuyến đi ngắn ngày",
             "Đọc xong mới biết giờ bay đêm cũng có nhiều lựa chọn ghê"]
    monkeypatch.setattr(cg, "_providers", lambda: [("fake", lambda m, s, u: "\n".join(lines), ["m1"])])
    random.seed(seed)
    out = cg.generate_comment_batch("Bài về hành lý", k=3, existing=[end_old], page_name=PAGE)
    assert [r.provider for r in out] == ["fake"] * 3
    assert all(cg.tag_position(r.text) == "middle" for r in out)


@pytest.mark.parametrize("seed", range(5))
def test_single_ai_forgot_tag_not_added_at_end_when_post_has_one(monkeypatch, seed):
    end_old = "Bài viết dễ hiểu, lưu lại để dùng dần, cảm ơn {TAG}"
    calls = []

    def fake_ai(model, system, user):
        calls.append(model)
        return "Nhà mình cũng tính bay Đà Nẵng dịp lễ năm nay"
    monkeypatch.setattr(cg, "_providers", lambda: [("fake", fake_ai, ["m1"])])
    random.seed(seed)
    r = cg.generate_comment_detailed("Bài về hành lý", existing=[end_old], page_name=PAGE)
    assert r.provider == "fake" and len(calls) == 1 and cg.tag_position(r.text) == "middle"
