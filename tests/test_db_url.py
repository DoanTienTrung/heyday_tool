"""Plan D.0: địa chỉ DB luôn dùng driver psycopg2 (SQLAlchemy 2.1 coi 'postgresql://' là psycopg v3 — không cài),
và in địa chỉ DB không lộ mật khẩu. Dữ liệu giả, không kết nối."""
import pytest

from app.db.session import DRIVER, db_url, engine, safe_url
from conftest import load_script

PW = "FakeDbPw_5521"


@pytest.mark.parametrize("raw", [
    f"postgresql://u:{PW}@postgres:5432/heyday",
    f"postgres://u:{PW}@postgres:5432/heyday",
    f"postgresql+psycopg2://u:{PW}@postgres:5432/heyday",
])
def test_plain_urls_use_psycopg2(raw):
    u = db_url(raw)
    assert u.drivername == DRIVER and u.password == PW and u.host == "postgres" and u.database == "heyday"


def test_explicit_other_driver_kept():
    assert db_url(f"postgresql+psycopg://u:{PW}@h/d").drivername == "postgresql+psycopg"


def test_engine_uses_installed_driver():
    assert engine.dialect.driver == "psycopg2"


def test_safe_url_hides_password(monkeypatch, capsys):
    assert PW not in safe_url(f"postgresql://u:{PW}@h:5432/d") and "***" in safe_url(f"postgresql://u:{PW}@h:5432/d")
    mod = load_script("init_db")
    monkeypatch.setattr(mod, "get_settings", lambda: type("S", (), {"DATABASE_URL": f"postgresql://u:{PW}@h:5432/d"})())
    monkeypatch.setattr(mod.Base.metadata, "create_all", lambda bind: None)        # không tạo bảng thật
    mod.main()
    out = capsys.readouterr().out
    assert PW not in out and "u:***@h:5432/d" in out
