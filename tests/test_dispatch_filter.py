"""dispatch_new_posts: bài Page + bài thêm tay được tự chia share, bài trong group thì không."""
import app.scheduler.dispatcher as d
from app.db.models import Post


def test_manual_posts_dispatched_group_posts_not(db, monkeypatch):
    for p in db.query(Post).filter(Post.status == "new"):
        p.status = "test_hidden"
    mk = lambda src, st="new": Post(source=src, fb_post_id=f"TEST_{src}_{st}", url=f"https://fb.com/t/{src}",
                                    content="t", status=st)
    db.add_all([mk("heyday_page"), mk("manual"), mk("group_post", "comment_only"), mk("group_post")])
    db.flush()
    seen = []
    monkeypatch.setattr(d, "dispatch_post", lambda db_, p, n, group_like=None: seen.append(p.source) or [1])
    n = d.dispatch_new_posts(db)
    assert sorted(seen) == ["heyday_page", "manual"]      # bài group (kể cả lỡ có status 'new') bị bỏ qua
    assert n == 2
