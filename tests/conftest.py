"""
Cấu hình chung cho pytest.

Test chạy trên DB Postgres thật (docker, cổng 5433) nhưng mọi thay đổi nằm trong 1 transaction và bị ROLLBACK
khi test xong -> DB không đổi. Không test nào mở Facebook thật hay gọi AI.
DB không kết nối được thì các test cần DB tự bỏ qua (skip).

Chạy:
    pytest                    # tất cả
    pytest -m "not browser"   # bỏ các test mở Chromium (nhanh hơn)
"""
import sys
from pathlib import Path

import pytest
from loguru import logger

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

logger.remove()                      # log của app không làm rối kết quả test


def load_script(name: str):
    """Nạp scripts/<name>.py như module (thư mục scripts không phải package)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"script_{name}", ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def no_session_gate(monkeypatch):
    """Tắt cổng giãn cách mở trình duyệt (plan 3.1) cho mọi test — không thì 2 lần mở cùng acc phải chờ 90 giây.
    Test của chính cổng (test_session_gate.py) bật lại."""
    import app.browser.session_gate as sg
    monkeypatch.setattr(sg, "ENABLED", False)


@pytest.fixture
def isolated_cookies(conn, monkeypatch, tmp_path):
    """Cookie ghi vào thư mục tạm, ghi DB đi vào transaction tạm (dùng cho test mở Chromium thật)."""
    from sqlalchemy.orm import Session
    import app.browser.context as ctxm
    import app.db.session as dbs
    monkeypatch.setattr(ctxm, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    return tmp_path


@pytest.fixture(scope="session")
def engine():
    from app.db.session import engine as eng
    try:
        with eng.connect():
            pass
    except Exception as e:           # chưa bật docker postgres
        pytest.skip(f"không kết nối được DB: {type(e).__name__}")
    return eng


@pytest.fixture
def conn(engine):
    """Kết nối có transaction ngoài cùng; test xong thì rollback toàn bộ."""
    c = engine.connect()
    outer = c.begin()
    yield c
    outer.rollback()
    c.close()


@pytest.fixture
def db(conn):
    """Session trong transaction tạm: db.commit() chỉ chốt savepoint, cuối test vẫn rollback hết."""
    from sqlalchemy.orm import Session
    s = Session(bind=conn, join_transaction_mode="create_savepoint")
    yield s
    s.close()
