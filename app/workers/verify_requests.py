"""Yêu cầu kiểm tra lại (module nhẹ: giao diện và verify_worker cùng dùng).

Mỗi yêu cầu là 1 dòng bảng settings, value={"status": "requested" | "running" | "done" | "error", ...}:
  verify_req:<post_id>  kiểm tra lại các share đang chờ duyệt của bài (acc đã share mở lại group)
  verify_cmt:<post_id>  kiểm tra comment của acc trên bài bằng 1 acc khác (acc xem) — Task 2, G2/G3
"""
from datetime import datetime, timedelta, timezone

from app.db.models import Setting

KEY_PREFIX = "verify_req:"
CMT_PREFIX = "verify_cmt:"
STALE_AFTER = timedelta(minutes=30)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _request(db, key: str) -> None:
    row = db.get(Setting, key)
    value = {"status": "requested", "requested_at": now_iso()}
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))
    db.commit()


def _get(db, key: str) -> dict | None:
    row = db.get(Setting, key)
    return dict(row.value) if row else None


def request_verify(db, post_id: int) -> None:
    """Giao diện gọi để yêu cầu kiểm tra lại share của 1 bài; verify_worker sẽ nhặt."""
    _request(db, f"{KEY_PREFIX}{post_id}")


def get_request(db, post_id: int) -> dict | None:
    return _get(db, f"{KEY_PREFIX}{post_id}")


def request_comment_verify(db, post_id: int) -> None:
    """Giao diện gọi để yêu cầu kiểm tra comment của acc trên 1 bài bằng acc xem; verify_worker sẽ nhặt."""
    _request(db, f"{CMT_PREFIX}{post_id}")


def get_comment_request(db, post_id: int) -> dict | None:
    return _get(db, f"{CMT_PREFIX}{post_id}")


def request_busy(req: dict | None, now: datetime | None = None) -> bool:
    """Yêu cầu còn đang chờ / đang chạy (giao diện khoá nút). Treo quá 30 phút — worker bị tắt giữa chừng —
    thì coi như hết bận để gửi lại được."""
    if not req or req.get("status") not in ("requested", "running"):
        return False
    try:
        t = datetime.fromisoformat(req.get("started_at") or req.get("requested_at"))
    except (TypeError, ValueError):
        return True
    return (now or datetime.now(timezone.utc)) - t < STALE_AFTER
