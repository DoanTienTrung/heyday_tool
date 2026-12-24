"""Plan 3.3: giờ nghỉ đêm, chặn cả 2 đầu (xếp lịch + worker). Giờ giả lập bằng 2 cách:
  - hàm thuần (is_active/next_start/clamp) nhận giờ cố định;
  - dispatcher / worker dùng giờ thật -> dời KHUNG giờ sao cho "bây giờ" rơi vào đêm (night_window) hoặc vào ngày.
Không mở trình duyệt, không ra mạng."""
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

import app.workers.comment_worker as cw
import app.workers.share_worker as w
from app.config import Settings, get_settings
from app.db.models import Account, Comment, Group, Post, Share
from app.scheduler import active_hours as ah
from app.scheduler import comment_dispatcher as cd
from app.scheduler import dispatcher as d

VN = ah.VN_TZ
NOW = lambda: datetime.now(timezone.utc)   # noqa: E731


def vn(day, h, m=0):
    return datetime(2026, 12, day, h, m, tzinfo=VN)


def hhmm(dt):
    v = dt.astimezone(VN)
    return f"{v.hour:02d}:{v.minute:02d}"


@pytest.fixture
def hours(monkeypatch):
    def set_(value):
        monkeypatch.setattr(get_settings(), "ACTIVE_HOURS", value)
    set_("07:00-23:00")
    return set_


@pytest.fixture
def night(hours):
    """Bây giờ là 'đêm': khung hoạt động bắt đầu sau 2h, kết thúc sau 4h. Trả về giờ mở cửa (đầu phút)."""
    now = NOW()
    hours(f"{hhmm(now + timedelta(hours=2))}-{hhmm(now + timedelta(hours=4))}")
    assert not ah.is_active()
    return ah.next_start()


@pytest.fixture
def day(hours):
    now = NOW()
    hours(f"{hhmm(now - timedelta(hours=1))}-{hhmm(now + timedelta(hours=2))}")
    assert ah.is_active()


# ------------------------------------------------------------------ hàm thuần

def test_default_is_7_to_23():
    assert Settings.model_fields["ACTIVE_HOURS"].default == "07:00-23:00"


@pytest.mark.parametrize("value,expected", [
    ("07:00-23:00", (420, 1380)), ("7:00-23:00", (420, 1380)), (" 22:00 - 06:00 ", (1320, 360)),
    ("08:30-24:00", (510, 1440)), ("", None), ("off", None), (None, None)])
def test_parse_ok(value, expected):
    assert ah.parse(value) == expected


@pytest.mark.parametrize("value", ["abc", "07:00", "25:00-23:00", "07:61-23:00", "07:00-07:00", "07-23"])
def test_parse_bad(value):
    with pytest.raises(ValueError):
        ah.parse(value)


def test_bad_setting_fails_at_startup():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, DATABASE_URL="postgresql://x", ACTIVE_HOURS="7h-23h")


def test_boundaries(hours):
    assert not ah.is_active(vn(23, 6, 59))
    assert ah.is_active(vn(23, 7, 0))
    assert ah.is_active(vn(23, 22, 59))
    assert not ah.is_active(vn(23, 23, 0))
    assert not ah.is_active(vn(24, 3, 0))


def test_next_start(hours):
    assert ah.next_start(vn(23, 23, 30)) == vn(24, 7, 0)          # tối -> sáng hôm sau
    assert ah.next_start(vn(24, 3, 0)) == vn(24, 7, 0)            # rạng sáng -> sáng cùng ngày
    assert ah.next_start(vn(24, 6, 59)) == vn(24, 7, 0)


def test_clamp(hours):
    assert ah.clamp(vn(23, 15, 0)) == vn(23, 15, 0)               # trong giờ: giữ nguyên
    for _ in range(20):
        t = ah.clamp(vn(23, 23, 40))
        assert vn(24, 7, 0) <= t <= vn(24, 7, 30) and ah.is_active(t)


def test_window_across_midnight(hours):
    hours("22:00-06:00")
    assert ah.is_active(vn(23, 23, 0)) and ah.is_active(vn(24, 5, 59))
    assert not ah.is_active(vn(23, 12, 0))
    assert ah.next_start(vn(23, 12, 0)) == vn(23, 22, 0)


def test_empty_means_always(hours):
    hours("")
    assert ah.is_active(vn(24, 3, 0)) and ah.clamp(vn(24, 3, 0)) == vn(24, 3, 0)
    assert ah.describe() == "không giới hạn"


# ------------------------------------------------------------------ dữ liệu

@pytest.fixture
def env(db):
    G = Group(fb_group_id="t_ah_g", name="TEST ah", url="https://www.facebook.com/groups/t_ah_g",
              status="active", fail_count=0, join_fail_count=0)
    G2 = Group(fb_group_id="t_ah_g2", name="TEST ah2", url="https://www.facebook.com/groups/t_ah_g2",
               status="active", fail_count=0, join_fail_count=0)
    A = Account(fb_uid="t_ah_A", status="active")
    A2 = Account(fb_uid="t_ah_A2", status="active")
    P = Post(source="heyday_page", fb_post_id="t_ah_p", url="https://x/t_ah_p", content="Bài", status="new")
    db.add_all([G, G2, A, A2, P]); db.flush()
    return dict(db=db, G=G, G2=G2, A=A, A2=A2, P=P)


# ------------------------------------------------------------------ đầu 1: xếp lịch

def test_share_dispatch_at_night_goes_to_morning(env, night):
    db = env["db"]
    created = d._create_shares(db, env["P"], [(env["G"], env["A"]), (env["G2"], env["A2"])], delay=5, jitter=0)
    assert len(created) == 2
    t1, t2 = (s.scheduled_at for s in created)
    assert night <= t1 <= night + timedelta(minutes=ah.MORNING_SPREAD_MINUTES + 1)
    assert t2 - t1 == timedelta(minutes=5)                         # nối tiếp từ sáng, giữ khoảng cách
    assert all(ah.is_active(s.scheduled_at) for s in created)


def test_share_dispatch_daytime_unchanged(env, day):
    created = d._create_shares(env["db"], env["P"], [(env["G"], env["A"])], delay=5, jitter=0)
    assert created[0].scheduled_at - NOW() < timedelta(minutes=6)


def test_comment_dispatch_night_only_account_comment_moves(env, night, monkeypatch):
    db = env["db"]
    monkeypatch.setattr(cd, "_needs_api", lambda db_, post: True)
    monkeypatch.setattr(cd, "select_comment_accounts", lambda db_, post, n: [env["A"]])
    monkeypatch.setattr(cd, "pick_comments", lambda db_, post, n, voice="customer": [f"t {voice} {i}" for i in range(n)])
    created = cd.dispatch_comments(db, env["P"], n=2, delay_min=5, jitter_min=0)
    api = [c for c in created if c.account_id is None]
    acc = [c for c in created if c.account_id is not None]
    assert len(api) == 1 and len(acc) == 1
    assert api[0].scheduled_at < NOW() + timedelta(minutes=6)       # comment của Page (API) không phải chờ sáng
    assert night <= acc[0].scheduled_at and ah.is_active(acc[0].scheduled_at)


# ------------------------------------------------------------------ đầu 2: worker

def _share(env, when, acc=None, grp=None):
    s = Share(post_id=env["P"].id, account_id=(acc or env["A"]).id, group_id=(grp or env["G"]).id,
              status="pending", scheduled_at=when)
    env["db"].add(s); env["db"].flush()
    return s


def test_share_worker_does_not_claim_at_night(env, night):
    _share(env, NOW() - timedelta(minutes=1))
    assert w.claim_job(env["db"], post_id=env["P"].id) is None


def test_share_worker_claims_in_daytime(env, day):
    s = _share(env, NOW() - timedelta(minutes=1))
    assert w.claim_job(env["db"], post_id=env["P"].id) is s


def test_push_due_shares_to_morning(env, night):
    db = env["db"]
    due = _share(env, NOW() - timedelta(minutes=1))
    tonight = _share(env, night - timedelta(minutes=30), acc=env["A2"], grp=env["G2"])   # cũng rơi vào đêm
    later = night + timedelta(hours=1)
    other = Post(source="heyday_page", fb_post_id="t_ah_p2", url="https://x/t_ah_p2", content="B", status="new")
    db.add(other); db.flush()
    after = Share(post_id=other.id, account_id=env["A"].id, group_id=env["G"].id, status="pending", scheduled_at=later)
    db.add(after); db.flush()
    assert ah.push_to_morning(db, Share, Share.post_id.in_((env["P"].id, other.id))) == 2
    for s in (due, tonight):
        assert night <= s.scheduled_at <= night + timedelta(minutes=ah.MORNING_SPREAD_MINUTES)
    assert after.scheduled_at == later                              # đã ở giờ mở cửa: không động tới


def test_push_does_nothing_in_daytime(env, day):
    s = _share(env, NOW() - timedelta(minutes=1))
    before = s.scheduled_at
    assert ah.push_to_morning(env["db"], Share, Share.post_id == env["P"].id) == 0 and s.scheduled_at == before


def _comment(env, acc, when):
    c = Comment(post_id=env["P"].id, account_id=acc.id if acc else None, strategy="browser" if acc else "api",
                content="x", status="pending", scheduled_at=when)
    env["db"].add(c); env["db"].flush()
    return c


def test_comment_worker_night_claims_only_page_api(env, night):
    db = env["db"]
    browser = _comment(env, env["A"], NOW() - timedelta(minutes=2))
    api = _comment(env, None, NOW() - timedelta(minutes=1))
    assert cw.claim_job(db, post_id=env["P"].id) is api             # comment Page qua API vẫn chạy
    assert cw.claim_job(db, post_id=env["P"].id) is None            # comment của acc thì không
    assert browser.status == "pending"
    assert ah.push_to_morning(db, Comment, Comment.post_id == env["P"].id, Comment.account_id.isnot(None)) == 1
    assert night <= browser.scheduled_at


# ------------------------------------------------------------------ mọi chỗ dời lịch trong worker cũng không rơi vào đêm

def test_worker_defer_never_lands_at_night(env, night):
    s = _share(env, NOW())
    s.status = "running"
    w._defer(s, NOW() + timedelta(minutes=30), "[chờ acc nghỉ] x", "t")      # +30 phút vẫn là đêm
    assert s.status == "pending" and night <= s.scheduled_at and ah.is_active(s.scheduled_at)


def test_network_retry_never_lands_at_night(env, night):
    s = _share(env, NOW())
    w._handle_network_error(s, "net::ERR_TIMED_OUT", "share", "t")
    assert s.status == "pending" and night <= s.scheduled_at


def test_comment_retry_at_night(env, night):
    acc_c = _comment(env, env["A"], NOW())
    api_c = _comment(env, None, NOW())
    cw._retry_or_fail(acc_c, "network_error", "net::ERR", "t")
    cw._retry_or_fail(api_c, "rate_limited", "429", "t")
    assert night <= acc_c.scheduled_at                               # comment của acc: sang sáng
    assert api_c.scheduled_at < NOW() + timedelta(minutes=cw.RETRY_MINUTES + 1)   # Page/API: thử lại sau 10 phút


def test_comment_defer_never_lands_at_night(env, night):
    c = _comment(env, env["A"], NOW())
    cw._defer(c, NOW() + timedelta(minutes=10), "[chờ acc nghỉ] x", "t")
    assert night <= c.scheduled_at


# ------------------------------------------------------------------ vòng lặp worker lúc đêm

@pytest.fixture
def loop_db(env, monkeypatch):
    db = env["db"]
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(w, "SessionLocal", lambda: db)
    monkeypatch.setattr(cw, "SessionLocal", lambda: db)
    return db


def test_share_loop_at_night_pushes_and_exits(env, night, loop_db, monkeypatch):
    s = _share(env, NOW() - timedelta(minutes=1))
    called = []

    async def no_job(*a, **kw):
        called.append(1)
    monkeypatch.setattr(w, "process_job", no_job)
    w.asyncio.run(w.worker_loop("t", stop_when_idle=True, post_id=env["P"].id))   # --once: không treo tới sáng
    assert called == [] and s.status == "pending" and night <= s.scheduled_at


def test_comment_loop_at_night_runs_api_only(env, night, loop_db, monkeypatch):
    browser = _comment(env, env["A"], NOW() - timedelta(minutes=2))
    api = _comment(env, None, NOW() - timedelta(minutes=1))
    done = []

    async def fake_process(db, c, name):
        done.append(c.id)
        c.status = "posted"
        db.commit()
    monkeypatch.setattr(cw, "process_job", fake_process)
    cw.asyncio.run(cw.worker_loop("t", stop_when_idle=True, post_id=env["P"].id))
    assert done == [api.id] and browser.status == "pending" and night <= browser.scheduled_at


# ------------------------------------------------------------------ plan 3.6: không bắt đầu việc sát giờ nghỉ

def test_no_new_job_in_last_minutes(hours):
    assert ah.can_start(vn(23, 22, 54)) and not ah.can_start(vn(23, 22, 56))   # 5 phút cuối: không bắt đầu
    assert ah.is_active(vn(23, 22, 56))                                          # nhưng vẫn là "trong giờ"
    t = ah.clamp(vn(23, 22, 57))
    assert vn(24, 7, 0) <= t <= vn(24, 7, 30)


def test_worker_does_not_start_right_before_closing(env, hours):
    now = NOW()
    hours(f"{hhmm(now - timedelta(hours=1))}-{hhmm(now + timedelta(minutes=3))}")   # còn ~3 phút là nghỉ
    assert ah.is_active() and not ah.can_start()
    _share(env, now - timedelta(minutes=1))
    assert w.claim_job(env["db"], post_id=env["P"].id) is None
