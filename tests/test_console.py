"""Plan R11: script in tiếng Việt / emoji không văng UnicodeEncodeError trên console Windows cp1252."""
import io
import sys

import pytest

from app.console import utf8_console


def cp1252_stream():
    return io.TextIOWrapper(io.BytesIO(), encoding="cp1252")


def written(s) -> str:
    s.flush()
    return s.buffer.getvalue().decode("utf-8").replace("\r\n", "\n")      # Windows ghi xuống dòng là \r\n


def test_cp1252_console_really_breaks_without_fix():
    s = cp1252_stream()
    with pytest.raises(UnicodeEncodeError):
        print("🧹 Dọn trạng thái cũ", file=s)


def test_utf8_console_switches_to_utf8(monkeypatch):
    out, err = cp1252_stream(), cp1252_stream()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    utf8_console()
    print("🧹 Dọn trạng thái cũ ✅")
    print("lỗi ⚠️", file=sys.stderr)
    assert written(out) == "🧹 Dọn trạng thái cũ ✅\n" and written(err) == "lỗi ⚠️\n"


class OnlyErrors:
    """Luồng không cho đổi mã hoá, chỉ cho đổi cách xử lý lỗi."""
    def __init__(self):
        self.calls = []

    def reconfigure(self, **kw):
        if "encoding" in kw:
            raise ValueError("không đổi được mã hoá")
        self.calls.append(kw)


def test_falls_back_to_replace(monkeypatch):
    s = OnlyErrors()
    monkeypatch.setattr(sys, "stdout", s)
    monkeypatch.setattr(sys, "stderr", io.StringIO())             # không có reconfigure: bỏ qua, không văng
    utf8_console()
    assert s.calls == [{"errors": "replace"}]


@pytest.fixture
def cleanup(conn, monkeypatch):
    from sqlalchemy.orm import Session
    import app.db.session as dbs
    from conftest import load_script
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    return load_script("cleanup_state")


def test_cleanup_state_on_cp1252_console(cleanup, monkeypatch):
    """Đúng tình huống R11: chạy xem trước (không --apply) trên console cp1252 -> in được, không văng."""
    out = cp1252_stream()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", cp1252_stream())
    assert cleanup.main([]) == 0
    text = written(out)
    assert text.startswith("🧹 Dọn trạng thái cũ (xem trước: KHÔNG sửa DB)") and "--apply" in text


def test_check_accounts_on_cp1252_console(cleanup, monkeypatch):
    from conftest import load_script
    ca = load_script("check_accounts")
    out = cp1252_stream()
    monkeypatch.setattr(sys, "stdout", out)
    assert ca.main(["--account-id", "999999999", "--offline"]) == 2
    assert written(out) == "Không có acc nào khớp.\n"
