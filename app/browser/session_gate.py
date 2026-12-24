"""
Cổng giãn cách mở trình duyệt theo acc (plan 3.1).

Hai lần mở trình duyệt của CÙNG 1 acc phải cách nhau >= FB_SESSION_GAP_SECONDS + ngẫu nhiên 0..JITTER giây, tính
từ lúc phiên trước ĐÓNG. Đặt trong browser_context nên mọi đường đều qua: worker share/comment/verify, script,
open_acc_browser, dashboard. Phối hợp giữa nhiều tiến trình qua cột accounts.browser_gate_until (giờ thật của DB — clock_timestamp()):
  - xin lượt (acquire): 1 câu UPDATE nguyên tử — chỉ thắng khi cổng đã mở (NULL hoặc đã qua);
    thắng thì đặt cổng = bây giờ + BUSY ("đang mở"), thua thì ngủ rồi xin lại;
  - đang mở: cứ HEARTBEAT giây đẩy cổng thêm BUSY (phiên dài như open_acc_browser không bị người khác chen vào);
  - đóng (release): cổng = bây giờ + GAP + ngẫu nhiên.
Tiến trình chết giữa chừng: cổng tự mở sau tối đa BUSY giây.
Acc không có trong DB (acc giả của check_fingerprint, test) thì không có cổng.
"""
import asyncio
import random
import time

from loguru import logger
from sqlalchemy import text

BUSY_SECONDS = 600            # "đang mở" giữ cổng tối đa 10 phút nếu không ai gia hạn (tiến trình chết)
HEARTBEAT_SECONDS = 120
POLL_MAX_SECONDS = 5.0
LOCK_TIMEOUT = "3s"
ENABLED = True                # test tắt đi để các test mở trình duyệt không phải chờ 90 giây


class AccountBusy(RuntimeError):
    """Acc đang được mở ở chỗ khác (worker khác hoặc mở tay) -> nơi gọi dời việc, không coi là lỗi (R1, R2)."""


class SessionGateTimeout(AccountBusy):
    """Chờ cổng quá FB_SESSION_GATE_MAX_WAIT_SECONDS (R2)."""


class ProfileBusy(AccountBusy):
    """Hồ sơ trình duyệt của acc đang bị 1 trình duyệt khác giữ (R1) — không mở phiên tạm thay thế."""

    def __init__(self, fb_uid: str, why: str):
        super().__init__(f"acc {fb_uid}: {why}")
        self.why = why


def _settings():
    from app.config import get_settings
    return get_settings()


def gap_seconds() -> float:
    s = _settings()
    return float(s.FB_SESSION_GAP_SECONDS) + random.uniform(0, float(s.FB_SESSION_GAP_JITTER_SECONDS))


def _session():
    from app.db.session import SessionLocal
    return SessionLocal()


def try_acquire(fb_uid: str) -> tuple[bool, float | None]:
    """(được mở?, còn phải chờ bao nhiêu giây). Acc không có trong DB -> (True, None)."""
    db = _session()
    try:
        db.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
        won = db.execute(text(
            "UPDATE accounts SET browser_gate_until = clock_timestamp() + make_interval(secs => :busy) "
            "WHERE fb_uid = :u AND (browser_gate_until IS NULL OR browser_gate_until <= clock_timestamp()) RETURNING id"),
            {"busy": BUSY_SECONDS, "u": str(fb_uid)}).first()
        if won:
            db.commit()
            return True, 0.0
        row = db.execute(text("SELECT EXTRACT(EPOCH FROM (browser_gate_until - clock_timestamp())) FROM accounts "
                              "WHERE fb_uid = :u"), {"u": str(fb_uid)}).first()
        db.commit()
        if row is None:
            return True, None                       # không phải acc trong DB
        return False, max(0.0, float(row[0] or 0))
    except Exception as e:
        db.rollback()
        logger.debug(f"Cổng giãn cách acc {fb_uid}: {type(e).__name__} — thử lại")
        return False, 1.0                           # dòng acc đang bị khoá: chờ chút rồi xin lại
    finally:
        db.close()


def _set_gate(fb_uid: str, seconds: float) -> None:
    db = _session()
    try:
        db.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
        db.execute(text("UPDATE accounts SET browser_gate_until = clock_timestamp() + make_interval(secs => :s) WHERE fb_uid = :u"),
                   {"s": float(seconds), "u": str(fb_uid)})
        db.commit()
    except Exception as e:
        db.rollback()
        logger.warning(f"Ghi cổng giãn cách acc {fb_uid} lỗi: {type(e).__name__}: {str(e)[:100]}")
    finally:
        db.close()


async def acquire(fb_uid: str, max_wait: float | None = None) -> float:
    """Chờ tới lượt mở trình duyệt cho acc. Trả về số giây đã chờ. Quá max_wait -> SessionGateTimeout."""
    if not ENABLED:
        return 0.0
    max_wait = float(_settings().FB_SESSION_GATE_MAX_WAIT_SECONDS if max_wait is None else max_wait)
    t0 = time.monotonic()
    told = False
    while True:
        ok, left = try_acquire(fb_uid)
        waited = time.monotonic() - t0
        if ok:
            if waited >= 1:
                logger.info(f"Acc {fb_uid}: đã chờ {waited:.0f} giây cho đủ giãn cách giữa 2 lần mở trình duyệt")
            return waited
        if waited + min(left or 0, POLL_MAX_SECONDS) > max_wait:
            raise SessionGateTimeout(f"acc {fb_uid}: chờ mở trình duyệt quá {max_wait:.0f} giây "
                                     f"(phiên trước chưa đóng hoặc cổng còn {left:.0f} giây)")
        if not told and (left or 0) > 3:
            logger.warning(f"Acc {fb_uid}: chờ khoảng {left:.0f} giây cho đủ giãn cách giữa 2 lần mở trình duyệt")
            told = True
        await asyncio.sleep(min(max(left or 0, 0.2), POLL_MAX_SECONDS))


def release(fb_uid: str, gap: float | None = None) -> None:
    """Phiên đã đóng: lần mở sau của acc phải chờ gap giây (mặc định GAP + ngẫu nhiên)."""
    if not ENABLED:
        return
    _set_gate(fb_uid, gap_seconds() if gap is None else gap)


async def heartbeat(fb_uid: str, every: float = HEARTBEAT_SECONDS) -> None:
    """Chạy nền trong lúc phiên mở: gia hạn 'đang mở' để phiên dài không bị chen."""
    if not ENABLED:
        return
    while True:
        await asyncio.sleep(every)
        _set_gate(fb_uid, BUSY_SECONDS)
