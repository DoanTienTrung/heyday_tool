"""Plan 5.4b: cookie, mật khẩu acc, mật khẩu proxy, token không bao giờ hiện trong log / DB / giao diện.
Mọi bí mật trong test là giá trị GIẢ."""
import asyncio
from datetime import datetime, timezone

import httpx
import pytest
from loguru import logger

import app.browser.fb_scrape_api as scrape
import app.redact as rd
import app.workers.share_worker as w
from app.config import get_settings
from app.db.models import Account, AccountGroup, Comment, Group, Post, Setting, Share
from app.redact import redact

PROXY_PASS = "FakeProxyPass_93kd"
XS = "FAKExs%3A42%3AAbCdEfGh123"
PAGE_TOKEN = "EAAGfaketoken1234567890abcdefXYZ"
ACC_PASS = "FakeAccPass#2026"
SECRETS = (PROXY_PASS, XS, PAGE_TOKEN, ACC_PASS)


@pytest.fixture(autouse=True)
def clean_registry(monkeypatch):
    monkeypatch.setattr(rd, "_secrets", set())


def leaked(text: str) -> list[str]:
    return [s for s in SECRETS if s in text]


# ------------------------------------------------------------------ mẫu

@pytest.mark.parametrize("raw,must_keep", [
    (f"Client error '400' for url 'https://graph.facebook.com/v19.0/me?fields=id&access_token={PAGE_TOKEN}'",
     "https://graph.facebook.com/v19.0/me?fields=id&access_token=***"),
    (f"token mới: {PAGE_TOKEN} hết hạn", "token mới: EAA*** hết hạn"),
    (f"ProxyError http://user123:{PROXY_PASS}@203.0.113.50:8000", "http://***@203.0.113.50:8000"),
    (f"{{'server': 'http://1.2.3.4:80', 'username': 'u', 'password': '{PROXY_PASS}'}}", "'password': '***'"),
    (f'{{"server": "http://1.2.3.4:80", "password": "{PROXY_PASS}"}}', '"password": "***"'),
    (f"[{{'name': 'xs', 'value': '{XS}', 'domain': '.facebook.com'}}]", "'name': 'xs', 'value': '***'"),
    (f"cookie: c_user=100012345; xs={XS}; datr=FAKEdatr123456", "c_user=100012345; xs=***; datr=***"),
    (f"login form email=a@b.vn&pass=x&password={ACC_PASS}", "password=***"),
    (f"{{'two_fa_secret': 'JBSWY3DPFAKE2FA', 'password_email': '{ACC_PASS}'}}", "'two_fa_secret': '***'"),
])
def test_patterns(raw, must_keep):
    out = redact(raw)
    assert must_keep in out and not leaked(out) and "JBSWY3DPFAKE2FA" not in out


@pytest.mark.parametrize("text", [
    "acc#3 → share xong https://www.facebook.com/groups/12345/posts/678/",
    "proxy 203.0.113.50:8000 · IP 113.161.1.2 (VN)",
    "[chờ acc nghỉ] acc nghỉ 6h giữa 2 thao tác — làm lúc 08:15 24/12",
    "Lỗi: Page.goto: net::ERR_TIMED_OUT at https://www.facebook.com/reel/1/",
    "cookie c_user=100012345 không khớp uid",                # uid không phải bí mật
    "group 'Vé máy bay giá rẻ' cần duyệt",
])
def test_normal_text_unchanged(text):
    assert redact(text) == text


def test_registered_values_and_truncated_tail():
    rd.register_proxy({"server": "http://1.2.3.4:80", "username": "u", "password": PROXY_PASS})
    rd.register_cookies([{"name": "c_user", "value": "100012345"}, {"name": "xs", "value": XS}])
    rd.register_secret(ACC_PASS)
    rd.register_secret("abc")                                 # quá ngắn: không đăng ký (tránh che nhầm)
    out = redact(f"lỗi lạ {PROXY_PASS} / {XS} / {ACC_PASS} / uid 100012345 / abc")
    assert not leaked(out) and "100012345" in out and "abc" in out
    assert redact(f"...lỗi bị cắt ở đây {PROXY_PASS[:9]}") == "...lỗi bị cắt ở đây ***"   # str(e)[:N] cắt giữa


def test_settings_secrets(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "FB_PAGE_ACCESS_TOKEN", "PlainFakeToken_77")
    monkeypatch.setattr(s, "GROQ_API_KEY", "gsk_fakegroqkey_123")
    monkeypatch.setattr(s, "DATABASE_URL", "postgresql://heyday:FakeDbPass_55@localhost:5433/heyday")
    out = redact("PlainFakeToken_77 gsk_fakegroqkey_123 FakeDbPass_55")
    assert out == "*** *** ***"
    kw = s.AUTO_GROUP_KEYWORDS.split(",")[0].strip()
    if len(kw) >= rd.MIN_LEN:
        assert redact(kw) == kw                               # từ khoá group không phải bí mật


def test_redact_obj_nested():
    out = rd.redact_obj({"status": "error", "error": f"x access_token={PAGE_TOKEN}", "n": 3,
                         "items": [f"pw password={ACC_PASS}"]})
    assert out["n"] == 3 and out["status"] == "error" and not leaked(str(out))


# ------------------------------------------------------------------ log (loguru)

@pytest.fixture
def captured():
    lines = []
    hid = logger.add(lambda m: lines.append(str(m)), level="DEBUG", diagnose=True, backtrace=True)
    yield lines
    logger.remove(hid)


def _launch(proxy, cookies):
    raise RuntimeError(f"Browser.launch failed: proxy http://u:{proxy['password']}@1.2.3.4:80")


def test_log_messages_masked(captured):
    logger.info(f"gọi https://graph.facebook.com/me?access_token={PAGE_TOKEN}")
    assert captured and not leaked("".join(captured)) and "access_token=***" in captured[0]


def test_exception_traceback_has_no_variable_values(captured):
    """Chế độ diagnose của loguru in giá trị biến (proxy, cookie) trên dòng lỗi -> phải bị chặn, traceback vẫn đọc được."""
    def job():
        proxy = {"server": "http://1.2.3.4:80", "username": "u", "password": PROXY_PASS}
        cookies = [{"name": "xs", "value": XS}]
        rd.register_proxy(proxy)
        _launch(proxy, cookies)
    try:
        job()
    except RuntimeError:
        logger.exception("share_to_group error")
    text = "".join(captured)
    assert not leaked(text)
    assert "share_to_group error" in text and "RuntimeError: Browser.launch failed" in text and "_launch" in text


def test_masking_survives_script_style_handlers(captured):
    """Script hay gọi logger.remove() rồi logger.add(...) — bộ che vẫn áp dụng."""
    lines = []
    hid = logger.add(lambda m: lines.append(str(m)), level="INFO", diagnose=True)
    try:
        logger.info(f"proxy {{'password': '{PROXY_PASS}'}}")
    finally:
        logger.remove(hid)
    assert lines and not leaked(lines[0])


# ------------------------------------------------------------------ Graph API: lỗi httpx kèm URL có token

def test_graph_error_hidden_in_result_and_log(captured, monkeypatch):
    def boom(request):
        raise httpx.ConnectError(f"không kết nối được {request.url}", request=request)

    real = httpx.AsyncClient
    monkeypatch.setattr(scrape.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(boom), **kw))
    res = asyncio.run(scrape.scrape_page_posts_api(PAGE_TOKEN, "123", max_posts=1))
    assert "error" in res and "access_token=***" in res["error"] and not leaked(res["error"])
    assert not leaked("".join(captured))


# ------------------------------------------------------------------ DB: cột lưu lỗi / ghi chú

@pytest.fixture
def rows(db):
    G = Group(fb_group_id="t_rd_g", name="TEST rd", url="https://www.facebook.com/groups/t_rd_g", status="active")
    A = Account(fb_uid="t_rd_A", status="active")
    P = Post(source="heyday_page", fb_post_id="t_rd_p", url="https://x/t_rd_p", content="Bài", status="dispatched")
    db.add_all([G, A, P]); db.flush()
    return db, G, A, P


def test_error_columns_masked_on_save(rows):
    db, G, A, P = rows
    rd.register_secret(ACC_PASS)
    sh = Share(post_id=P.id, account_id=A.id, group_id=G.id, status="error",
               error_message=f"proxy http://u:{PROXY_PASS}@h:1 lỗi")
    c = Comment(post_id=P.id, account_id=A.id, strategy="api", content="x", status="error",
                error_message=f"url ...&access_token={PAGE_TOKEN}")
    ag = AccountGroup(account_id=A.id, group_id=G.id, status="failed", note=f"lỗi {ACC_PASS}")
    st = Setting(key="t_rd_req", value={"status": "error", "error": f"xs={XS}"})
    db.add_all([sh, c, ag, st]); db.flush()
    db.expire_all()
    stored = " ".join([db.get(Share, sh.id).error_message, db.get(Comment, c.id).error_message,
                       db.get(AccountGroup, ag.id).note, str(db.get(Setting, "t_rd_req").value)])
    assert not leaked(stored) and "***" in stored


def test_worker_crash_message_masked(rows, monkeypatch):
    """Lỗi bất ngờ trong job: worker ghi error_message bằng UPDATE hàng loạt (không qua bộ che của cột)."""
    db, G, A, P = rows
    sh = Share(post_id=P.id, account_id=A.id, group_id=G.id, status="pending", scheduled_at=datetime.now(timezone.utc))
    db.add(sh); db.commit()

    async def crash(db_, share, name):
        raise RuntimeError(f"(psycopg.errors) ... [parameters: {{'proxy_url': '{{\"password\": \"{PROXY_PASS}\"}}'}}]")
    monkeypatch.setattr(w, "process_job", crash)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(w, "SessionLocal", lambda: db)
    asyncio.run(w.worker_loop("t", stop_when_idle=True, post_id=P.id))
    db.expire_all()
    got = db.get(Share, sh.id)
    assert got.status == "error" and not leaked(got.error_message)


def test_save_cookies_registers_values(isolated_cookies):
    from app.browser.context import save_cookies
    save_cookies("t_rd_uid", [{"name": "c_user", "value": "999"}, {"name": "xs", "value": XS}], to_db=False)
    assert redact(f"lạ {XS}") == "lạ ***"


# ------------------------------------------------------------------ giao diện: dashboard không hiện bí mật

def _all_text(at) -> str:
    """Gom mọi thứ dashboard hiển thị (chữ, bảng, ô nhập) thành 1 chuỗi."""
    parts = []
    for kind in ("markdown", "caption", "text", "code", "json", "title", "header", "subheader", "error", "warning",
                 "info", "success", "metric", "dataframe", "table", "text_input", "text_area", "selectbox",
                 "expander", "tabs"):
        for el in getattr(at, kind, []):
            for attr in ("value", "label", "body", "proto"):
                v = getattr(el, attr, None)
                if v is not None:
                    parts.append(v.to_string() if hasattr(v, "to_string") else str(v))
    return "\n".join(parts)


@pytest.mark.slow
def test_dashboard_shows_no_secrets(conn, monkeypatch):
    import json as _json
    from sqlalchemy.orm import Session
    from streamlit.testing.v1 import AppTest
    from conftest import ROOT
    import app.db.session as dbs

    s = Session(bind=conn, join_transaction_mode="create_savepoint")
    s.add(Account(fb_uid="t_rd_dash", display_name="T rd dash", status="active",
                  proxy_url=_json.dumps({"server": "http://203.0.113.50:8000", "username": "u", "password": PROXY_PASS}),
                  cookies_json=[{"name": "c_user", "value": "t_rd_dash"}, {"name": "xs", "value": XS}],
                  password=ACC_PASS, two_fa_secret="JBSWY3DPFAKE2FA", fingerprint_json={}))
    s.commit()
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Session(bind=conn, join_transaction_mode="create_savepoint"))
    monkeypatch.chdir(ROOT)
    at = AppTest.from_file(str(ROOT / "dashboard" / "streamlit_app.py"), default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    text = _all_text(at)
    assert "T rd dash" in text                                  # acc test có hiện trên giao diện
    assert "203.0.113.50:8000" in text                           # proxy chỉ hiện host:port
    assert not leaked(text) and "JBSWY3DPFAKE2FA" not in text


def test_redact_never_raises_with_odd_settings(monkeypatch):
    """Bộ che chạy bên trong logging: settings giả / hỏng cũng không được làm hỏng log."""
    from types import SimpleNamespace
    import app.config as cfg
    monkeypatch.setattr(cfg, "get_settings", lambda: SimpleNamespace(FB_PAGE_ACCESS_TOKEN="NsFakeToken_123"))
    assert redact("x NsFakeToken_123 y") == "x *** y"
    monkeypatch.setattr(cfg, "get_settings", lambda: (_ for _ in ()).throw(RuntimeError("no .env")))
    assert redact(f"password={ACC_PASS}") == "password=***"
