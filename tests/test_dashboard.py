"""Dashboard Streamlit chạy được (AppTest, chỉ đọc DB): không lỗi, đủ 5 tab, có các khu vực chính."""
import pytest


@pytest.mark.slow
def test_dashboard_renders(engine, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from conftest import ROOT
    monkeypatch.chdir(ROOT)
    at = AppTest.from_file(str(ROOT / "dashboard" / "streamlit_app.py"), default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    labels = [t.label for t in at.tabs]
    assert len(labels) == 5
    for name in ("Bài viết", "Kết quả share", "Bình luận", "Báo cáo", "Cài đặt"):
        assert any(name in lb for lb in labels), labels
    md = " ".join(m.value for m in at.markdown)
    for part in ("Tất cả comment", "Kiểm tra lại comment trên bài Page", "Kiểm tra bằng acc khác", "Proxy của acc",
                 "Báo cáo share + comment", "Báo cáo tuần", "Acc mới tăng dần (RAMP_UP)", "Thêm acc", "Đổi proxy cho acc"):
        assert part in md, part
    # có comment của acc cần kiểm tra thì có nút gửi yêu cầu, ngược lại có dòng báo không có
    btns = [b.label for b in at.button]
    assert "🔎 Kiểm tra bằng acc khác" in btns or "Không có comment nào của acc cần kiểm tra" in md
