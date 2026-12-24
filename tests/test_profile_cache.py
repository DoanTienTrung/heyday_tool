"""Plan R5: dọn bộ nhớ đệm hồ sơ trình duyệt — chỉ thư mục bộ nhớ đệm trong danh sách, không bao giờ đụng cookie,
localStorage, IndexedDB, lịch sử. Hồ sơ giả trong thư mục tạm; 1 test mở Chrome thật trên trang giả (không ra mạng)."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import app.browser.context as ctx
import app.browser.profile_cache as pc
from app.db.models import Account

KEEP = ["Default/Network/Cookies", "Default/Local Storage/leveldb/000003.log", "Default/IndexedDB/x/1.ldb",
        "Default/Session Storage/a", "Default/History", "Default/Preferences", "Local State", "Last Version",
        "Default/Service Worker/CacheStorage/c1", "component_crx_cache/x", ctx.STAMP_NAME]
CACHE = ["ShaderCache/data_0", "GrShaderCache/data_1", "GraphiteDawnCache/d", "GPUPersistentCache/p",
         "Default/Cache/Cache_Data/f_000001", "Default/Code Cache/js/abc", "Default/GPUCache/data_2",
         "Default/DawnGraphiteCache/g", "Default/DawnWebGPUCache/w"]


def make_profile(d: Path, cache_kb: int = 64) -> Path:
    for rel in KEEP:
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(b"giu")
    for rel in CACHE:
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(b"x" * cache_kb * 1024)
    return d


def files(d: Path) -> set[str]:
    return {p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file()}


def test_lists_never_overlap():
    names = set(pc.TOP_CACHE_DIRS) | set(pc.PROFILE_CACHE_DIRS)
    assert not names & set(pc.NEVER_DELETE)
    assert "Network" not in names and "Service Worker" not in names


def test_clean_removes_only_cache(tmp_path):
    d = make_profile(tmp_path / "p")
    assert pc.cache_size(d) == len(CACHE) * 64 * 1024
    freed = pc.clean_cache(d, max_mb=0.1, fb_uid="u")                    # 576KB > 100KB -> dọn
    assert freed == len(CACHE) * 64 * 1024
    assert files(d) == set(KEEP)                                          # cookie, localStorage, ... còn nguyên
    assert all((d / f).read_bytes() == b"giu" for f in KEEP)
    assert pc.clean_cache(d, max_mb=0.1) == 0                             # đã sạch: không làm gì


def test_under_limit_or_disabled_keeps_everything(tmp_path):
    d = make_profile(tmp_path / "p")
    before = files(d)
    assert pc.clean_cache(d, max_mb=300) == 0 and files(d) == before
    assert pc.clean_cache(d, max_mb=0) == 0 and files(d) == before        # 0 = tắt
    assert pc.clean_cache(tmp_path / "chua-co", max_mb=0.1) == 0


def test_busy_profile_not_cleaned(tmp_path, monkeypatch):
    d = make_profile(tmp_path / "p")
    before = files(d)
    monkeypatch.setattr(ctx, "profile_lock_holder", lambda p: "tiến trình 42 đang mở")
    assert pc.clean_cache(d, max_mb=0.1) == 0 and files(d) == before


def test_locked_file_does_not_stop_the_rest(tmp_path, monkeypatch):
    d = make_profile(tmp_path / "p")
    warns = []
    monkeypatch.setattr(pc.logger, "warning", lambda m: warns.append(m))
    real_unlink = os.unlink

    def unlink(path, *a, **k):
        if str(path).endswith("data_1"):
            raise PermissionError("đang bị khoá")
        return real_unlink(path, *a, **k)
    monkeypatch.setattr(os, "unlink", unlink)
    freed = pc.clean_cache(d, max_mb=0.1)
    left = files(d) - set(KEEP)
    assert left == {"GrShaderCache/data_1"} and freed == (len(CACHE) - 1) * 64 * 1024
    assert any("data_1" in w for w in warns)


def _link_dir(target: Path, link: Path) -> None:
    """symlink; Windows không có quyền tạo symlink thì dùng junction (không cần quyền admin)."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        if os.name != "nt":
            pytest.skip("máy này không cho tạo symlink")
        import _winapi
        _winapi.CreateJunction(str(target), str(link))


def test_linked_cache_dir_not_followed(tmp_path):
    outside = tmp_path / "ngoai"
    outside.mkdir()
    (outside / "quan-trong.txt").write_bytes(b"x" * 300 * 1024)
    d = make_profile(tmp_path / "p")
    import shutil
    shutil.rmtree(d / "Default" / "Cache")
    _link_dir(outside, d / "Default" / "Cache")
    assert d / "Default" / "Cache" not in pc.cache_dirs(d)               # không coi là bộ nhớ đệm của hồ sơ
    assert pc.cache_size(d) == (len(CACHE) - 1) * 64 * 1024             # không đếm dung lượng bên ngoài
    pc.clean_cache(d, max_mb=0.1)
    assert (outside / "quan-trong.txt").exists()


# ------------------------------------------------------------------ nối vào lần mở trình duyệt
class Stop(Exception):
    pass


@pytest.fixture
def acc(db, isolated_cookies):
    a = Account(fb_uid="t_pc_1", status="active", fingerprint_json={})
    db.add(a); db.commit()
    return a


def _open(acc):
    async def run():
        async with ctx.browser_context(acc, headless=True):
            pass
    return asyncio.run(run())


def test_cleaned_before_profile_launch(acc, monkeypatch):
    from app.config import get_settings
    order = []
    monkeypatch.setattr(get_settings(), "PROFILE_CACHE_MAX_MB", 123)
    monkeypatch.setattr(pc, "clean_cache", lambda d, mb, uid="": order.append(("clean", d.name, mb, uid)) or 0)

    async def launch(*a, **k):
        order.append(("launch",))
        raise Stop()
    monkeypatch.setattr(ctx, "launch_profile", launch)
    monkeypatch.setattr(ctx, "profile_lock_holder", lambda d: None)
    with pytest.raises(Stop):
        _open(acc)
    assert order == [("clean", "t_pc_1", 123, "t_pc_1"), ("launch",)]


def test_clean_error_never_blocks_opening(acc, monkeypatch):
    def boom(*a, **k):
        raise OSError("đĩa lỗi")
    monkeypatch.setattr(pc, "clean_cache", boom)
    launched = []

    async def launch(*a, **k):
        launched.append(1)
        raise Stop()
    monkeypatch.setattr(ctx, "launch_profile", launch)
    monkeypatch.setattr(ctx, "profile_lock_holder", lambda d: None)
    with pytest.raises(Stop):
        _open(acc)
    assert launched == [1]


# ------------------------------------------------------------------ Chrome thật
def fake(route):
    return route.fulfill(status=200, content_type="text/html",
                         body="<html><canvas id=c></canvas><script>document.getElementById('c')"
                              ".getContext('webgl')</script></html>")


@pytest.mark.browser
def test_real_profile_keeps_login_and_storage_after_clean(acc, db, monkeypatch, isolated_cookies):
    from app.config import get_settings
    uid = "t_pc_1"
    acc.cookies_json = [{"name": "c_user", "value": uid, "domain": ".facebook.com", "path": "/"},
                        {"name": "xs", "value": "XS_A", "domain": ".facebook.com", "path": "/"}]
    acc.cookies_saved_at = datetime.now(timezone.utc) - timedelta(days=1)
    db.commit()

    async def session(set_k=False):
        async with ctx.browser_context(acc, headless=True) as (page, context):
            await context.route("**/*", fake)
            await page.goto("https://www.facebook.com/")
            if set_k:
                await page.evaluate("() => localStorage.setItem('k', 'v')")
            ls = await page.evaluate("() => localStorage.getItem('k')")
            xs = {c["name"]: c["value"] for c in await context.cookies("https://www.facebook.com")}.get("xs")
        return ls, xs

    asyncio.run(session(set_k=True))
    d = ctx.profile_dir(uid)
    assert pc.cache_dirs(d)                                               # Chrome thật đã tạo bộ nhớ đệm
    freed = []
    real = pc.clean_cache
    monkeypatch.setattr(pc, "clean_cache", lambda *a, **k: freed.append(real(*a, **k)) or freed[-1])
    monkeypatch.setattr(get_settings(), "PROFILE_CACHE_MAX_MB", 0.0001)   # ép dọn ở lần mở sau
    assert asyncio.run(session()) == ("v", "XS_A")                        # vẫn còn localStorage + đăng nhập
    assert freed and freed[0] > 0


def test_symlink_flag_excluded(tmp_path, monkeypatch):
    """Cùng ý trên mọi máy (Windows không tạo được symlink thật khi không có quyền admin)."""
    d = make_profile(tmp_path / "p")
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "GPUCache" or real(self))
    names = {p.name for p in pc.cache_dirs(d)}
    assert "GPUCache" not in names and "Code Cache" in names
