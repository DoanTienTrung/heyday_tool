"""
"Khởi động" phiên trình duyệt trước khi làm việc (plan 3.6): mở bảng tin, cuộn 3–5 lần, dừng đọc ngẫu nhiên —
tổng 15–45 giây (WARMUP_SECONDS_MIN/MAX). Thay kiểu "mở đúng 1 URL rồi bấm ngay" của bot.

"Nuôi acc" (plan 3.7, deep_read): làm xong việc thì đọc thêm 3–6 phút (AUTO_WARMUP_SECONDS_MIN/MAX) trong CÙNG phiên,
chia 2–3 chặng ngẫu nhiên: bảng tin, group acc ĐÃ vào, thông báo. CHỈ ĐỌC: chỉ mở URL facebook.com do code tự dựng,
cuộn chuột và dừng — không bấm gì (không like/share/comment/join, không mở link ngoài). Mặc định tắt (AUTO_WARMUP),
chỉ chạy cho acc thí điểm (AUTO_WARMUP_ACCOUNTS); không bắt đầu nếu đọc xong sẽ lấn sang giờ nghỉ (ACTIVE_HOURS).

- Gọi 1 lần mỗi khi SharedBrowser mở phiên mới (share / comment của worker). Chỗ khác (kiểm tra do người bấm,
  script tay) không khởi động.
- Có trần thời gian (WARMUP_SECONDS_MAX + GOTO_TIMEOUT_S): mạng chậm không kéo dài job.
- Lỗi (mạng, trang lạ) KHÔNG làm hỏng việc: ghi log rồi làm tiếp — bước thật sau đó tự phát hiện lỗi của nó.
"""
import asyncio
import random
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from loguru import logger

from app.config import get_settings

FEED_URL = "https://www.facebook.com/"
NOTIFICATIONS_URL = "https://www.facebook.com/notifications"
READ_STAGES = (2, 3)             # 3.7: số chặng đọc
READ_GROUPS_MAX = 3              # 3.7: tối đa bao nhiêu group đã vào được đưa vào danh sách chọn
READ_PAUSE_S = (5.0, 15.0)       # 3.7: dừng đọc trung bình sau mỗi lần cuộn
SCROLL_BACK_P = 0.15             # 3.7: thỉnh thoảng cuộn ngược lên đọc lại
SCROLLS = (3, 5)                 # số lần cuộn
SCROLL_PX = (350, 900)           # mỗi lần cuộn bao xa
GOTO_TIMEOUT_S = 25
ENABLED = True                   # test tắt (conftest) — không thì mọi test mở trình duyệt phải chờ 15–45 giây

_sleep = asyncio.sleep           # tách ra để test thay bằng đồng hồ giả


def plan(rng: random.Random | None = None) -> tuple[int, list[float]]:
    """(số lần cuộn, thời gian dừng sau mỗi lần cuộn). Tổng thời gian dừng nằm trong [WARMUP_SECONDS_MIN, MAX]."""
    rng = rng or random
    s = get_settings()
    lo, hi = sorted((float(s.WARMUP_SECONDS_MIN), float(s.WARMUP_SECONDS_MAX)))
    n = rng.randint(*SCROLLS)
    total = rng.uniform(lo, hi)
    weights = [rng.uniform(0.6, 1.4) for _ in range(n)]     # nhịp đọc không đều
    k = total / sum(weights)
    return n, [w * k for w in weights]


async def _run(page, url: str, n: int, pauses: list[float], rng, out: dict) -> None:
    await page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_S * 1000)
    out["opened"] = True
    for p in pauses:
        await page.mouse.wheel(0, rng.randint(*SCROLL_PX))
        out["scrolls"] += 1
        await _sleep(p)


async def warm_up(page, url: str = FEED_URL, rng: random.Random | None = None, label: str = "") -> dict:
    """Lướt bảng tin. Trả {"ok", "opened", "scrolls", "planned", "seconds", "error"}; không bao giờ ném lỗi."""
    rng = rng or random
    s = get_settings()
    n, pauses = plan(rng)
    out = {"ok": False, "opened": False, "scrolls": 0, "planned": n, "seconds": 0.0, "error": None}
    budget = float(s.WARMUP_SECONDS_MAX) + GOTO_TIMEOUT_S
    t0 = time.monotonic()
    try:
        await asyncio.wait_for(_run(page, url, n, pauses, rng, out), timeout=budget)
        out["ok"] = True
    except asyncio.TimeoutError:
        out["error"] = f"quá {budget:.0f} giây"
    except Exception as e:                                   # mạng, trang đóng... -> bỏ qua, làm việc chính
        out["error"] = f"{type(e).__name__}: {(str(e).splitlines() or [''])[0][:150]}"
    out["seconds"] = round(time.monotonic() - t0, 1)
    if out["ok"]:
        logger.info(f"{label}khởi động: lướt bảng tin {out['scrolls']} lần cuộn, {out['seconds']} giây")
    else:
        logger.warning(f"{label}khởi động không trọn ({out['scrolls']}/{n} lần cuộn): {out['error']} — làm việc tiếp")
    return out


# ------------------------------------------------------------------ 3.7: nuôi acc (đọc thêm sau khi làm xong việc)
def is_facebook_url(url: str) -> bool:
    """Chỉ https://facebook.com / *.facebook.com — không bao giờ mở link ngoài."""
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme == "https" and (host == "facebook.com" or host.endswith(".facebook.com"))


def _pilot_ids(raw: str | None) -> set[str]:
    return {x.strip() for x in (raw or "").split(",") if x.strip()}


def deep_read_enabled_for(account) -> bool:
    """AUTO_WARMUP bật và acc nằm trong danh sách thí điểm ("*" = mọi acc)."""
    s = get_settings()
    if not getattr(s, "AUTO_WARMUP", False):
        return False
    ids = _pilot_ids(getattr(s, "AUTO_WARMUP_ACCOUNTS", ""))
    return "*" in ids or str(getattr(account, "id", "")) in ids


def read_targets(account) -> list[str]:
    """URL các group acc ĐÃ vào (account_groups.status='joined'), chỉ link facebook.com. Lỗi DB -> []."""
    try:
        from app.db.models import AccountGroup, Group
        from app.db.session import SessionLocal
        db = SessionLocal()
        try:
            rows = (db.query(Group.url).join(AccountGroup, AccountGroup.group_id == Group.id)
                    .filter(AccountGroup.account_id == account.id, AccountGroup.status == "joined").all())
        finally:
            db.close()
        return [u for (u,) in rows if u and is_facebook_url(u)]
    except Exception as e:
        logger.warning(f"nuôi acc {getattr(account, 'fb_uid', '?')}: không đọc được danh sách group ({type(e).__name__})")
        return []


def read_plan(groups: list[str], rng: random.Random | None = None) -> tuple[float, list[dict]]:
    """(tổng giây, các chặng [{kind, url, pauses, scrolls}]). 2–3 chặng chọn ngẫu nhiên trong bảng tin, thông báo,
    tối đa READ_GROUPS_MAX group đã vào; thời gian chia không đều theo chặng; tổng trong [MIN, MAX]."""
    rng = rng or random
    s = get_settings()
    lo, hi = sorted((float(s.AUTO_WARMUP_SECONDS_MIN), float(s.AUTO_WARMUP_SECONDS_MAX)))
    groups = [g for g in groups if is_facebook_url(g)]
    cands = [("feed", FEED_URL), ("notifications", NOTIFICATIONS_URL)]
    cands += [("group", g) for g in rng.sample(groups, min(len(groups), READ_GROUPS_MAX))]
    picked = rng.sample(cands, min(len(cands), rng.randint(*READ_STAGES)))
    total = rng.uniform(lo, hi)
    shares = [rng.uniform(0.6, 1.4) for _ in picked]
    k = total / sum(shares)
    stages = []
    for (kind, url), w in zip(picked, shares):
        t = w * k
        n = max(1, round(t / rng.uniform(*READ_PAUSE_S)))
        weights = [rng.uniform(0.5, 1.5) for _ in range(n)]
        kk = t / sum(weights)
        stages.append({"kind": kind, "url": url, "pauses": [x * kk for x in weights]})
    return total, stages


async def _read_stage(page, st: dict, rng, out: dict) -> None:
    rec = {"kind": st["kind"], "ok": False, "scrolls": 0, "error": None}
    out["stages"].append(rec)
    try:
        await page.goto(st["url"], wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_S * 1000)
        out["pages"] += 1
        for p in st["pauses"]:
            dy = rng.randint(*SCROLL_PX)
            await page.mouse.wheel(0, -dy // 2 if rng.random() < SCROLL_BACK_P else dy)
            rec["scrolls"] += 1
            await _sleep(p)
        rec["ok"] = True
    except asyncio.CancelledError:
        raise
    except Exception as e:                                   # 1 chặng lỗi -> sang chặng sau
        rec["error"] = f"{type(e).__name__}: {(str(e).splitlines() or [''])[0][:150]}"


async def deep_read(page, groups: list[str], rng: random.Random | None = None, label: str = "",
                    now: datetime | None = None) -> dict:
    """Nuôi acc 3.7. Trả {"ok", "skipped", "pages", "stages", "planned_seconds", "seconds", "error"};
    không bao giờ ném lỗi. Có trần thời gian cứng (tổng dự kiến + mỗi chặng 1 lần GOTO_TIMEOUT_S)."""
    from app.scheduler import active_hours
    rng = rng or random
    total, stages = read_plan(groups, rng)
    out = {"ok": False, "skipped": None, "pages": 0, "stages": [], "planned_seconds": round(total, 1),
           "seconds": 0.0, "error": None}
    now = now or datetime.now(timezone.utc)
    if not active_hours.can_start(now + timedelta(seconds=total)):
        out["skipped"] = "đọc xong sẽ lấn sang giờ nghỉ"
        logger.info(f"{label}nuôi acc: bỏ qua — {out['skipped']}")
        return out
    budget = total + GOTO_TIMEOUT_S * len(stages)
    t0 = time.monotonic()

    async def run():
        for st in stages:
            await _read_stage(page, st, rng, out)
    try:
        await asyncio.wait_for(run(), timeout=budget)
        out["ok"] = bool(out["pages"])
        if not out["ok"]:
            out["error"] = "không mở được trang nào"
    except asyncio.TimeoutError:
        out["error"] = f"quá {budget:.0f} giây"
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {(str(e).splitlines() or [''])[0][:150]}"
    out["seconds"] = round(time.monotonic() - t0, 1)
    kinds = ", ".join(f"{r['kind']}{'' if r['ok'] else ' (lỗi)'}" for r in out["stages"])
    msg = f"{label}nuôi acc: {out['pages']} trang [{kinds}], {out['seconds']} giây"
    (logger.info if out["ok"] else logger.warning)(msg + (f" — {out['error']}" if out["error"] else ""))
    return out
