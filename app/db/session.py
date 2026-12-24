from sqlalchemy import create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import sessionmaker
from app.config import get_settings

DRIVER = "postgresql+psycopg2"          # requirements.txt cài psycopg2-binary


def db_url(raw: str) -> URL:
    """DATABASE_URL -> URL có ghi rõ driver psycopg2.
    SQLAlchemy 2.1 coi 'postgresql://' là driver psycopg (v3) — dự án không cài -> lỗi lúc mở (gặp ở Docker, plan D.0).
    'postgres://' (kiểu Heroku) SQLAlchemy không nhận -> đổi luôn. Driver khác đã ghi rõ thì giữ nguyên."""
    u = make_url("postgresql://" + raw[len("postgres://"):] if raw.startswith("postgres://") else raw)
    return u.set(drivername=DRIVER) if u.drivername == "postgresql" else u


def safe_url(raw: str) -> str:
    """Địa chỉ DB để in ra màn hình / log: mật khẩu thay bằng ***."""
    return db_url(raw).render_as_string(hide_password=True)


settings = get_settings()
engine = create_engine(db_url(settings.DATABASE_URL), pool_pre_ping=True, pool_size=10)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
