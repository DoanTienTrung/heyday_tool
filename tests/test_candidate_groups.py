"""Chế độ tự động dùng thêm group 'candidate' (dispatcher.select_groups / pair_accounts / dispatch_post)."""
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

import app.scheduler.dispatcher as d
from app.config import get_settings
from app.db.models import Account, AccountGroup, Group, Post

NOW = datetime.now(timezone.utc)
OLD = datetime(2026, 12, 1, tzinfo=timezone.utc)


def names(gs):
    return [g.name[2:] for g in gs]


@pytest.fixture
def w(db):
    """Ẩn group/acc thật (trong transaction tạm), tạo 5 group active, 4 candidate (C1 cần duyệt), 8 acc."""
    db.execute(text("UPDATE groups SET status='test_hidden' WHERE status IN ('active','candidate')"))
    db.execute(text("UPDATE accounts SET status='test_hidden' WHERE status='active'"))

    def G(name, st, appr=False):
        return Group(fb_group_id=f"TESTG_{name}", name=f"T {name}", url=f"https://fb.com/groups/{name}", status=st,
                     requires_approval=appr, join_fail_count=0, fail_count=0)
    A = [G(f"A{i}", "active") for i in range(1, 6)]
    C = [G("C1", "candidate", appr=True), G("C2", "candidate"), G("C3", "candidate"), G("C4", "candidate")]
    accs = [Account(fb_uid=f"TESTU{i}", display_name=f"acc{i}", status="active") for i in range(1, 9)]
    db.add_all(A + C + accs); db.flush()
    post = Post(source="heyday_page", fb_post_id="TESTP_cand", url="https://fb.com/p", content="t", status="new")
    db.add(post); db.commit()
    return dict(db=db, A=A, C=C, accs=accs, post=post)


def test_mix_active_and_candidates(w):
    g = d.select_groups(w["db"], w["post"], 5, max_candidates=2)
    assert names(g) == ["A1", "A2", "A3", "C2", "C3"]       # candidate không cần duyệt đứng trước C1


def test_candidates_off(w):
    assert names(d.select_groups(w["db"], w["post"], 5, max_candidates=0)) == ["A1", "A2", "A3", "A4", "A5"]


def test_default_from_config(w):
    g = d.select_groups(w["db"], w["post"], 5)
    assert sum(1 for x in g if x.status == "candidate") == get_settings().MAX_CANDIDATE_GROUPS_PER_POST


@pytest.mark.parametrize("n, expected", [(2, ["A1", "C2"]), (1, ["A1"])])
def test_at_most_half_candidates(w, n, expected):
    assert names(d.select_groups(w["db"], w["post"], n, max_candidates=2)) == expected


def test_no_extra_candidates_when_few_active(w):
    for a in w["A"][1:]:
        a.status = "test_hidden"
    w["db"].flush()
    assert names(d.select_groups(w["db"], w["post"], 5, max_candidates=2)) == ["A1", "C2", "C3"]


def _setup_membership(w):
    db, A, C, accs = w["db"], w["A"], w["C"], w["accs"]
    for gg in (A[3], A[4]):                                   # acc1 hết suất xin vào hôm nay
        db.add(AccountGroup(account_id=accs[0].id, group_id=gg.id, status="joined", requested_at=NOW))
    db.add(AccountGroup(account_id=accs[1].id, group_id=C[1].id, status="pending", requested_at=OLD))  # acc2 từng chờ C2
    db.add(AccountGroup(account_id=accs[4].id, group_id=C[2].id, status="joined", requested_at=OLD))   # acc5 đã vào C3
    db.flush()


def test_pair_accounts(w):
    _setup_membership(w)
    db, post = w["db"], w["post"]
    pairs = d.pair_accounts(db, d.select_groups(db, post, 5, max_candidates=2), d.select_accounts(db, post, 50))
    pm = {g.name[2:]: a.display_name for g, a in pairs}
    assert pm.get("C3") == "acc5"                             # đã là thành viên
    assert pm.get("C2") not in ("acc1", "acc2", None)         # acc1 hết suất, acc2 từng bị chờ duyệt
    assert len(set(pm.values())) == len(pm) == 5              # mỗi group 1 acc khác nhau
    assert "acc1" in [pm.get(x) for x in ("A1", "A2", "A3")]  # group active không cần xin vào


def test_drop_candidate_when_no_join_quota(w):
    _setup_membership(w)
    db, post, A = w["db"], w["post"], w["A"]
    for a in w["accs"]:
        for gg in (A[3], A[4]):
            if not db.query(AccountGroup).filter_by(account_id=a.id, group_id=gg.id).first():
                db.add(AccountGroup(account_id=a.id, group_id=gg.id, status="joined", requested_at=NOW))
    db.flush()
    pairs = d.pair_accounts(db, d.select_groups(db, post, 5, max_candidates=2), d.select_accounts(db, post, 50))
    pm = {g.name[2:]: a.display_name for g, a in pairs}
    assert "C2" not in pm and pm.get("C3") == "acc5" and len(pm) == 4


def test_dispatch_post_creates_shares(w):
    _setup_membership(w)
    db, post = w["db"], w["post"]
    created = d.dispatch_post(db, post, 5, delay_min=0.1, jitter_min=0)
    statuses = [db.get(Group, x.group_id).status for x in created]
    assert len(created) == 5 and statuses.count("candidate") == 2
    assert post.status == "dispatched"
