"""Báo cáo CSV share + comment theo ngày (app/report.py)."""
import csv
import io
from datetime import date, datetime, timedelta, timezone

import pytest

from app import report
from app.ai.prompts import TAG_PLACEHOLDER
from app.db.models import Account, Comment, Group, Post, Share

VN = report.VN
D = date(2030, 1, 15)                                  # ngày giả, không trùng dữ liệu thật


def at(h, m=0, d=D):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=VN)


def test_day_range_vn():
    lo, hi = report.day_range(D)
    assert lo == datetime(2030, 1, 14, 17, tzinfo=timezone.utc)      # 00:00 VN = 17:00 UTC hôm trước
    assert hi - lo == timedelta(days=1)
    lo2, hi2 = report.day_range(D, D + timedelta(days=2))
    assert hi2 - lo2 == timedelta(days=3)


@pytest.fixture
def data(db):
    A = Account(fb_uid="t_rep_100000123456", display_name="Test Acc", status="active",
                cookies_json=[{"name": "xs", "value": "COOKIE_BI_MAT"}], proxy_url='{"password":"PROXY_BI_MAT"}',
                password="PASS_BI_MAT")
    G = Group(fb_group_id="tg_rep", name="Nhóm Vé Máy Bay Test", url="https://www.facebook.com/groups/tg_rep")
    posts = [Post(source="heyday_page", fb_post_id=f"t_rep_p{i}", url=f"https://www.facebook.com/x/posts/{i}",
                  content=f"Bài {i}", status="done") for i in range(4)]
    GP = Post(source="group_post", fb_post_id="t_rep_gp", fb_group_id="tg_rep",
              url="https://www.facebook.com/groups/tg_rep/posts/9/", content="Bài group", status="comment_only")
    db.add_all([A, G, GP, *posts]); db.flush()

    def S(p, **kw):
        return Share(post_id=p.id, account_id=A.id, group_id=G.id, **kw)
    db.add_all([
        S(posts[0], status="shared", shared_at=at(23, 59), verified_at=at(23, 59),
          share_url="https://www.facebook.com/groups/tg_rep/posts/77/"),                  # cuối ngày -> có
        S(posts[1], status="no_group_icon", claimed_at=at(8), error_message="Không tìm thấy nút Nhóm"),  # lỗi
        S(posts[2], status="pending", scheduled_at=at(10)),                                # chưa chạy
        S(posts[3], status="shared", shared_at=at(0, 1, D + timedelta(days=1))),           # 00:01 hôm sau -> không
    ])
    db.add_all([
        Comment(post_id=posts[0].id, account_id=None, strategy="api", status="posted", tag_succeeded=True,
                content=f"{TAG_PLACEHOLDER} chào bạn, vé Tết đã có", posted_at=at(9), comment_url="https://fb/c1"),
        Comment(post_id=GP.id, account_id=A.id, strategy="browser", content="=1+1 thử công thức",
                status="tag_failed", claimed_at=at(11), error_message="không chọn được @Page"),
        Comment(post_id=GP.id, account_id=A.id, strategy="browser", content="hôm qua", status="posted",
                posted_at=at(23, 0, D - timedelta(days=1))),                               # hôm trước -> không
    ])
    db.flush()
    return A


def test_filter_by_day(db, data):
    lo, hi = report.day_range(D)
    sh = report.query_shares(db, lo, hi)
    assert [s.status for s in sh] == ["no_group_icon", "pending", "shared"]   # xếp theo giờ, bỏ 00:01 hôm sau
    assert [c.status for c in report.query_comments(db, lo, hi)] == ["posted", "tag_failed"]
    assert len(report.query_shares(db, *report.day_range(D, D + timedelta(days=1)))) == 4


def test_share_rows(db, data):
    sh = report.query_shares(db, *report.day_range(D))
    rows = report.share_rows(db, sh, {"shared": "Đã đăng", "pending": "Chờ đến lượt"})
    r = rows[-1]
    assert list(r) == report.SHARE_COLUMNS
    assert r["Thời gian (giờ VN)"] == "15/01/2030 23:59"
    assert r["Trạng thái"] == "Đã đăng" and r["Group"] == "Nhóm Vé Máy Bay Test"
    assert r["Link bài share"].endswith("/posts/77/")
    assert r["Acc"] == f"#{data.id} Test Acc (123456)"                    # chỉ 6 số cuối UID
    assert rows[0]["Trạng thái"] == "Lỗi (no_group_icon)" and rows[0]["Ghi chú / lỗi"]


def test_comment_rows(db, data):
    cm = report.query_comments(db, *report.day_range(D))
    rows = report.comment_rows(db, cm)
    assert list(rows[0]) == report.COMMENT_COLUMNS
    assert rows[0]["Người đăng"] == "Page (API)" and rows[0]["Tag @Page"] == "Có"
    assert rows[0]["Nội dung"].startswith("@")                            # placeholder -> @Tên Page
    assert rows[1]["Loại bài"] == "Group" and rows[1]["Tag @Page"] == ""
    assert rows[1]["Trạng thái"] == "tag_failed"                          # không truyền nhãn -> giữ mã


def test_csv_format_and_safety(db, data):
    lo, hi = report.day_range(D)
    crows = report.comment_rows(db, report.query_comments(db, lo, hi))
    srows = report.share_rows(db, report.query_shares(db, lo, hi))
    raw = report.to_csv(crows, report.COMMENT_COLUMNS)
    assert raw.startswith(b"\xef\xbb\xbf")                                # BOM: Excel đọc đúng tiếng Việt
    parsed = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    assert len(parsed) == 3 and parsed[0] == report.COMMENT_COLUMNS
    ci = report.COMMENT_COLUMNS.index("Nội dung")
    assert parsed[1][ci].startswith("'@") and parsed[2][ci].startswith("'=")   # chặn công thức Excel
    assert "chào bạn, vé Tết" in parsed[1][ci]
    text = (raw + report.to_csv(srows, report.SHARE_COLUMNS)).decode("utf-8-sig")
    for secret in ("COOKIE_BI_MAT", "PROXY_BI_MAT", "PASS_BI_MAT", "t_rep_100000123456"):
        assert secret not in text


def test_empty_csv_has_header():
    assert report.to_csv([], report.SHARE_COLUMNS).decode("utf-8-sig").strip() == ",".join(report.SHARE_COLUMNS)
