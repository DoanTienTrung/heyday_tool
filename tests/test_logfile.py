"""Plan R12: log ra file theo ngày giờ VN (app/logfile.py). Ghi vào thư mục tạm, không mạng, không DB."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from loguru import logger

from app import logfile as lf
from app.redact import register_secret


@pytest.fixture(autouse=True)
def clean_handler():
    lf._reset_for_tests()
    yield
    lf._reset_for_tests()


def cfg(tmp_path, **kw):
    base = dict(LOG_TO_FILE=True, LOG_DIR=str(tmp_path / "logs"), LOG_RETENTION_DAYS=30, LOG_LEVEL="INFO")
    return SimpleNamespace(**{**base, **kw})


def at(utc: datetime):
    """Ghi 1 dòng log như thể lúc `utc` (giữ múi UTC: máy chạy test có thể đang ở giờ VN)."""
    return logger.patch(lambda r: r.update(time=utc))


def files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*.log"))


def test_file_name_is_safe():
    assert lf.file_name("share", "may-1") == "share-may-1.log"
    assert lf.file_name("share", "DESKTOP ABC/1") == "share-DESKTOP_ABC_1.log"


def test_writes_by_vn_date(tmp_path):
    root = lf.setup_file_log("share", cfg(tmp_path))
    name = lf.file_name("share")
    at(datetime(2030, 1, 9, 16, 59, tzinfo=timezone.utc)).info("truoc nua dem")    # 23:59 VN ngày 09
    at(datetime(2030, 1, 9, 17, 0, tzinfo=timezone.utc)).info("sau nua dem")       # 00:00 VN ngày 10
    lf._reset_for_tests()                                                            # đóng file
    day9 = (root / "2030-01-09" / name).read_text(encoding="utf-8")
    day10 = (root / "2030-01-10" / name).read_text(encoding="utf-8")
    assert "2030-01-09 23:59:00 | INFO" in day9 and "truoc nua dem" in day9 and "sau nua dem" not in day9
    assert "2030-01-10 00:00:00 | INFO" in day10 and "sau nua dem" in day10


def test_secret_is_masked_in_file(tmp_path):
    root = lf.setup_file_log("comment", cfg(tmp_path))
    register_secret("MATKHAU_BI_MAT_123")
    at(datetime(2030, 1, 9, 5, tzinfo=timezone.utc)).warning("proxy loi user:MATKHAU_BI_MAT_123@host")
    lf._reset_for_tests()
    text = "".join(p.read_text(encoding="utf-8") for p in root.rglob("*.log"))
    assert "proxy loi" in text and "MATKHAU_BI_MAT_123" not in text


def test_level_and_append(tmp_path):
    c = cfg(tmp_path, LOG_LEVEL="WARNING")
    root = lf.setup_file_log("verify", c)
    t = datetime(2030, 1, 9, 5, tzinfo=timezone.utc)
    at(t).info("khong ghi")
    at(t).warning("lan 1")
    lf._reset_for_tests()
    lf.setup_file_log("verify", c)                                                   # tiến trình chạy lại
    at(t).warning("lan 2")
    lf._reset_for_tests()
    text = (root / "2030-01-09" / lf.file_name("verify")).read_text(encoding="utf-8")
    assert "khong ghi" not in text and text.index("lan 1") < text.index("lan 2")      # ghi nối tiếp, không đè


def test_setup_once_and_off(tmp_path):
    c = cfg(tmp_path)
    assert lf.setup_file_log("dashboard", c) is not None
    first = lf._handler_id
    lf.setup_file_log("dashboard", c)                                                # dashboard gọi mỗi lần chạy lại
    assert lf._handler_id == first
    lf._reset_for_tests()
    assert lf.setup_file_log("dashboard", cfg(tmp_path, LOG_TO_FILE=False)) is None
    assert lf._handler_id is None


def test_purge_old_only_day_dirs(tmp_path):
    root = tmp_path / "logs"
    for name in ("2030-01-01", "2030-01-10", "2030-01-11", "ghi-chu", "2030-13-99", "20290101"):
        (root / name).mkdir(parents=True)
        (root / name / "x.log").write_text("x", encoding="utf-8")
    (root / "doc-ky.txt").write_text("giu", encoding="utf-8")
    gone = lf.purge_old(root, 10, date(2030, 1, 20))                                 # giữ từ 10/01
    assert gone == ["2030-01-01"]
    left = sorted(p.name for p in root.iterdir())
    assert left == ["20290101", "2030-01-10", "2030-01-11", "2030-13-99", "doc-ky.txt", "ghi-chu"]   # chỉ xoá đúng dạng YYYY-MM-DD
    assert lf.purge_old(root, 0, date(2030, 1, 20)) == []                            # 0 = không xoá


def test_new_day_purges_old(tmp_path):
    root = tmp_path / "logs"
    old = root / "2029-11-01"
    old.mkdir(parents=True)
    lf.setup_file_log("scheduler", cfg(tmp_path, LOG_RETENTION_DAYS=30))
    at(datetime(2030, 1, 9, 5, tzinfo=timezone.utc)).info("ngay moi")
    lf._reset_for_tests()
    assert not old.exists() and (root / "2030-01-09").is_dir()


def test_entry_points_call_setup(monkeypatch):
    """Mỗi tiến trình chạy lâu đều gắn log file lúc khởi động."""
    import inspect
    import app.workers.comment_worker as cw
    import app.workers.share_worker as sw
    import app.workers.verify_worker as vw
    from conftest import ROOT
    assert 'setup_file_log("share")' in inspect.getsource(sw.main)
    assert 'setup_file_log("comment")' in inspect.getsource(cw.main)
    assert 'setup_file_log("verify")' in inspect.getsource(vw.main)
    jobs = (ROOT / "app" / "scheduler" / "jobs.py").read_text(encoding="utf-8")
    assert 'setup_file_log("scheduler")' in jobs.split('if __name__ == "__main__":')[-1]
    dash = (ROOT / "dashboard" / "streamlit_app.py").read_text(encoding="utf-8")
    assert 'setup_file_log("dashboard")' in dash.split("def main():")[-1]
