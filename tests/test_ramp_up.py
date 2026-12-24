"""Plan T1: tăng dần theo tuổi acc (app/scheduler/ramp_up.py). Acc mới chỉ đọc vài ngày, rồi làm nhẹ, rồi mới đủ trần.
Dispatcher, comment dispatcher, 2 worker và giới hạn vào group dùng chung luật. Không mở trình duyệt thật."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import app.workers.comment_worker as cw
import app.workers.group_membership as gm
import app.workers.share_worker as w
from app.config import Settings, get_settings
from app.db.models import Account, Comment, Group, Post, Share
from app.scheduler import comment_dispatcher as cd
from app.scheduler import dispatcher as d
from app.scheduler import ramp_up as ru
from test_shared_rest import _comment_steps, _share_steps, limits, opens   # noqa: F401 (fixture dùng lại)

VN = ru.VN_TZ
T = datetime(2030, 1, 30, 12, tzinfo=VN)            # "bây giờ" cố định cho test không cần DB


@pytest.fixture
def ramp(monkeypatch, limits):                       # noqa: F811 — limits: trần đầy đủ 4 share, 3 comment, 2 join, 6
    s = get_settings()
    for k, v in dict(RAMP_UP=True, RAMP_READ_ONLY_DAYS=5, RAMP_FULL_AFTER_DAYS=21, RAMP_LIGHT_MAX_SHARE=1,
                     RAMP_LIGHT_MAX_COMMENT=1, RAMP_LIGHT_MAX_JOIN=1, RAMP_LIGHT_MAX_ACTIONS=2).items():
        monkeypatch.setattr(s, k, v)
    return s


def acc_on_day(day: int, now: datetime = T):
    """Acc giả đang ở ngày thứ `day` (ngày nhập = ngày 1)."""
    return SimpleNamespace(created_at=(now - timedelta(days=day - 1)).astimezone(timezone.utc))


# ------------------------------------------------------------------ luật theo ngày
@pytest.mark.parametrize("day, stage, caps", [
    (1, ru.READ_ONLY, (0, 0, 0, 0)),
    (5, ru.READ_ONLY, (0, 0, 0, 0)),
    (6, ru.LIGHT, (1, 1, 1, 2)),
    (21, ru.LIGHT, (1, 1, 1, 2)),
    (22, ru.FULL, (4, 3, 2, 6)),
    (400, ru.FULL, (4, 3, 2, 6)),
])
def test_stages_by_day(ramp, day, stage, caps):
    lim = ru.limits_for(acc_on_day(day), T)
    assert (lim.stage, lim.day) == (stage, day)
    assert (lim.share, lim.comment, lim.join, lim.actions) == caps
    first = T.date() - timedelta(days=day - 1)
    expect_next = {ru.READ_ONLY: first + timedelta(days=5), ru.LIGHT: first + timedelta(days=21), ru.FULL: None}
    assert lim.next_stage_on == expect_next[stage]


def test_day_counts_by_vn_date(ramp):
    """Ngày tính theo lịch giờ VN, không theo 24 giờ hay ngày UTC."""
    late = SimpleNamespace(created_at=datetime(2030, 1, 10, 16, 30, tzinfo=timezone.utc))  # 23:30 VN 10/01 (DB trả UTC)
    assert ru.limits_for(late, datetime(2030, 1, 11, 0, 10, tzinfo=VN)).day == 2         # 40 phút sau: ngày 2
    early = SimpleNamespace(created_at=datetime(2030, 1, 9, 17, 10, tzinfo=timezone.utc))  # 00:10 VN 10/01
    assert ru.limits_for(early, datetime(2030, 1, 10, 23, 50, tzinfo=VN)).day == 1       # cùng ngày VN: ngày 1


def test_off_or_unknown_age_is_full(ramp, monkeypatch):
    assert ru.limits_for(SimpleNamespace(created_at=None), T).stage == ru.FULL             # không rõ ngày nhập
    monkeypatch.setattr(ramp, "RAMP_UP", False)
    lim = ru.limits_for(acc_on_day(1), T)
    assert (lim.stage, lim.share, lim.comment, lim.join, lim.actions) == (ru.FULL, 4, 3, 2, 6)


def test_light_never_above_full(ramp, monkeypatch):
    monkeypatch.setattr(ramp, "MAX_DAILY_SHARE_PER_ACC", 0)
    monkeypatch.setattr(ramp, "MAX_ACTIONS_PER_ACC_DAY", 1)
    lim = ru.limits_for(acc_on_day(10), T)
    assert (lim.stage, lim.share, lim.actions) == (ru.LIGHT, 0, 1)


def test_texts(ramp):
    ro, light, full = (ru.limits_for(acc_on_day(n), T) for n in (2, 10, 30))
    assert ru.stage_text(ro) == "acc mới, ngày 2 — chỉ đọc, từ 03/02 mới làm nhẹ"           # nhập 29/01
    assert ru.stage_text(light) == "acc mới, ngày 10 — làm nhẹ, từ 11/02 làm đủ"            # nhập 21/01
    assert ru.stage_text(full) == "đủ"
    assert ru.cap_reason(ro, "đã đủ 0 share hôm nay") == ru.stage_text(ro)                 # không nói "đủ 0 share"
    assert ru.cap_reason(light, "đã đủ 1 share hôm nay") == f"đã đủ 1 share hôm nay ({ru.stage_text(light)})"
    assert ru.cap_reason(full, "đã đủ 4 share hôm nay") == "đã đủ 4 share hôm nay"


def test_defaults():
    f = Settings.model_fields
    assert (f["RAMP_UP"].default, f["RAMP_READ_ONLY_DAYS"].default, f["RAMP_FULL_AFTER_DAYS"].default,
            f["RAMP_LIGHT_MAX_SHARE"].default, f["RAMP_LIGHT_MAX_COMMENT"].default, f["RAMP_LIGHT_MAX_JOIN"].default,
            f["RAMP_LIGHT_MAX_ACTIONS"].default) == (True, 5, 21, 1, 1, 1, 2)


# ------------------------------------------------------------------ nối vào dispatcher / worker (DB trong giao dịch huỷ)
NOW = lambda: datetime.now(timezone.utc)   # noqa: E731


@pytest.fixture
def world(db, ramp):
    G = Group(fb_group_id="t_ru_g", name="TEST ru", url="https://www.facebook.com/groups/t_ru_g",
              status="active", fail_count=0, join_fail_count=0)
    P = Post(source="heyday_page", fb_post_id="t_ru_p", url="https://x/t_ru_p", content="Bài", status="new")
    ages = {"young": 2, "light": 10, "old": 30}
    accs = {k: Account(fb_uid=f"t_ru_{k}", display_name=k, status="active",
                       created_at=datetime.now(VN) - timedelta(days=n - 1)) for k, n in ages.items()}
    db.add_all([G, P, *accs.values()]); db.flush()
    return dict(db=db, G=G, P=P, uids=[a.fb_uid for a in accs.values()], **accs)


def _done_today(acc, shares=0, comments=0):
    acc.daily_share_count, acc.daily_comment_count, acc.daily_reset_at = shares, comments, NOW()


def share_pick(wd):
    return {a.display_name for a in d.select_accounts(wd["db"], wd["P"], 50, uids=wd["uids"])}


def comment_pick(wd):
    return {a.display_name for a in cd.select_comment_accounts(wd["db"], wd["P"], 500)} & {"young", "light", "old"}


def test_dispatchers_follow_age(world):
    db = world["db"]
    assert share_pick(world) == {"light", "old"}                                # acc mới chỉ đọc: không xếp
    assert comment_pick(world) == {"light", "old"}
    _done_today(world["light"], shares=1)
    assert share_pick(world) == {"old"}                                         # làm nhẹ: 1 share/ngày
    assert comment_pick(world) == {"light", "old"}                              # comment vẫn còn 1 lượt
    _done_today(world["light"], comments=1)
    assert comment_pick(world) == {"old"}                                       # làm nhẹ: 1 comment/ngày
    assert share_pick(world) == {"light", "old"}                                # share vẫn còn 1 lượt
    _done_today(world["light"], shares=1, comments=1)
    assert comment_pick(world) == share_pick(world) == {"old"}
    assert "chỉ đọc" in d.account_block_reason(db, world["P"], world["young"])
    assert d.account_block_reason(db, world["P"], world["light"]).startswith("đã đủ 1 share hôm nay (acc mới, ngày 10")
    assert d.account_block_reason(db, world["P"], world["old"]) is None


def test_action_and_join_quota_follow_age(world):
    db = world["db"]
    assert [d.actions_left(db, world[k]) for k in ("young", "light", "old")] == [0, 2, 6]
    assert [gm.join_quota_left(db, world[k].id) for k in ("young", "light", "old")] == [0, 1, 2]
    gm.record(db, world["light"].id, world["G"].id, "pending_approval")         # bấm tham gia 1 lần hôm nay
    assert gm.join_quota_left(db, world["light"].id) == 0


def test_share_worker_skips_young_acc(world, opens, monkeypatch):           # noqa: F811
    db = world["db"]
    sh = Share(post_id=world["P"].id, account_id=world["young"].id, group_id=world["G"].id, status="running",
               scheduled_at=NOW(), claimed_at=NOW())
    db.add(sh); db.flush()
    used = _share_steps(monkeypatch)
    asyncio.run(w.process_job(db, sh, "t"))
    assert used == [] and opens["opened"] == 0
    assert sh.status == "skipped" and sh.error_message.startswith("acc acc mới, ngày 2 — chỉ đọc")


def test_share_worker_skips_light_acc_at_cap(world, opens, monkeypatch):    # noqa: F811
    db = world["db"]
    _done_today(world["light"], shares=1)
    sh = Share(post_id=world["P"].id, account_id=world["light"].id, group_id=world["G"].id, status="running",
               scheduled_at=NOW(), claimed_at=NOW())
    db.add(sh); db.flush()
    used = _share_steps(monkeypatch)
    asyncio.run(w.process_job(db, sh, "t"))
    assert used == [] and sh.status == "skipped" and "đã đủ 1 share hôm nay (acc mới, ngày 10" in sh.error_message


def test_comment_worker_skips_young_acc(world, opens, monkeypatch):         # noqa: F811
    db = world["db"]
    c = Comment(post_id=world["P"].id, account_id=world["young"].id, strategy="browser", content="hay {TAG}",
                status="running", scheduled_at=NOW(), claimed_at=NOW())
    db.add(c); db.flush()
    used = _comment_steps(monkeypatch)
    asyncio.run(cw.process_job(db, c, "t"))
    assert used == [] and opens["opened"] == 0
    assert c.status == "skipped" and "chỉ đọc" in c.error_message


def test_comment_worker_skips_light_acc_at_cap(world, opens, monkeypatch):    # noqa: F811
    db = world["db"]
    _done_today(world["light"], comments=1)
    c = Comment(post_id=world["P"].id, account_id=world["light"].id, strategy="browser", content="hay {TAG}",
                status="running", scheduled_at=NOW(), claimed_at=NOW())
    db.add(c); db.flush()
    used = _comment_steps(monkeypatch)
    asyncio.run(cw.process_job(db, c, "t"))
    assert used == [] and c.status == "skipped"
    assert c.error_message.startswith("acc đã đủ 1 comment hôm nay (acc mới, ngày 10")


def test_young_acc_does_not_join(world, monkeypatch):
    async def no_join(*a, **k):
        raise AssertionError("không được bấm tham gia")
    monkeypatch.setattr(gm, "join_group", no_join)
    res = asyncio.run(gm.ensure_member(world["db"], world["young"], world["G"]))
    assert res["ok"] is False and res["status"] == "join_limit" and "chỉ đọc" in res["note"]


def test_old_acc_unchanged(world, opens, monkeypatch):                      # noqa: F811
    """Acc đủ tuổi: share chạy như trước (không bị luật mới chặn)."""
    db = world["db"]
    sh = Share(post_id=world["P"].id, account_id=world["old"].id, group_id=world["G"].id, status="running",
               scheduled_at=NOW(), claimed_at=NOW())
    db.add(sh); db.flush()
    _share_steps(monkeypatch)
    asyncio.run(w.process_job(db, sh, "t"))
    assert sh.status == "shared"
