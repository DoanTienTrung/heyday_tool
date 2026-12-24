"""
Log ra file theo ngày (plan R12). Mỗi tiến trình (worker share / comment / verify, scheduler, dashboard) gọi
setup_file_log("<thành phần>") 1 lần lúc khởi động -> ghi thêm vào

    <LOG_DIR>/<YYYY-MM-DD>/<thành phần>-<tên máy>.log        (ngày theo giờ Việt Nam, không theo giờ của máy)

- Mỗi tiến trình 1 file riêng: không có 2 tiến trình ghi chung 1 file (Docker chạy 2 bản worker-share -> 2 tên máy
  khác nhau). Tiến trình chết rồi chạy lại thì ghi nối tiếp vào file cũ của ngày đó.
- Qua 00:00 giờ VN thì tự sang thư mục ngày mới; lúc đó xoá thư mục ngày cũ hơn LOG_RETENTION_DAYS (chỉ xoá thư mục
  tên đúng dạng YYYY-MM-DD, không đụng file khác trong LOG_DIR).
- Mật khẩu / cookie / token vẫn bị che: bộ che (app/redact.py) gắn vào loguru cho MỌI handler, kể cả handler này.
- LOG_TO_FILE=false thì không ghi file (log vẫn in ra màn hình như trước).
"""
import os
import re
import shutil
import socket
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from loguru import logger

VN = timezone(timedelta(hours=7))
DAY_DIR = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_lock = threading.Lock()
_handler_id: int | None = None


def file_name(component: str, host: str | None = None) -> str:
    """'share' -> 'share-<tên máy>.log' (bỏ ký tự lạ để luôn là tên file hợp lệ)."""
    host = host or socket.gethostname() or "may"
    return f"{_SAFE.sub('_', component)}-{_SAFE.sub('_', host)}.log"


def purge_old(root: Path, keep_days: int, today: date) -> list[str]:
    """Xoá thư mục ngày (YYYY-MM-DD) cũ hơn keep_days ngày tính tới today. Trả tên các thư mục đã xoá."""
    if keep_days <= 0 or not root.is_dir():
        return []
    edge = today - timedelta(days=keep_days)
    gone = []
    for d in root.iterdir():
        if not (d.is_dir() and not d.is_symlink() and DAY_DIR.match(d.name)):
            continue
        try:
            day = date.fromisoformat(d.name)
        except ValueError:
            continue
        if day < edge:
            shutil.rmtree(d, ignore_errors=True)
            gone.append(d.name)
    return sorted(gone)


class DailyFile:
    """Sink của loguru: ghi vào thư mục của ngày (giờ VN) theo thời điểm của từng dòng log."""

    def __init__(self, root: Path, name: str, keep_days: int):
        self.root, self.name, self.keep_days = Path(root), name, keep_days
        self.day: date | None = None
        self.fh = None

    def path_for(self, day: date) -> Path:
        return self.root / day.isoformat() / self.name

    def _open(self, day: date) -> None:
        self.close()
        p = self.path_for(day)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(p, "a", encoding="utf-8", errors="replace")
        self.day = day
        try:
            purge_old(self.root, self.keep_days, day)
        except OSError:
            pass                                          # dọn log cũ lỗi thì thôi, không làm hỏng việc ghi log

    def emit(self, record: dict) -> None:
        t = record["time"].astimezone(VN)
        if t.date() != self.day or self.fh is None:
            self._open(t.date())
        level = record["level"].name
        self.fh.write(f"{t:%Y-%m-%d %H:%M:%S} | {level:<7} | {record['name']}:{record['line']} | {record['message']}\n")
        self.fh.flush()

    def __call__(self, message) -> None:
        self.emit(message.record)          # không đặt tên write(): loguru sẽ coi là luồng văn bản

    def close(self) -> None:
        if self.fh is not None:
            try:
                self.fh.close()
            finally:
                self.fh = None


def setup_file_log(component: str, settings=None) -> Path | None:
    """Gắn log ra file cho tiến trình này (1 lần; gọi lại không thêm handler). Trả thư mục log, hoặc None nếu tắt."""
    global _handler_id
    if settings is None:
        from app.config import get_settings
        settings = get_settings()
    if not getattr(settings, "LOG_TO_FILE", True):
        return None
    root = Path(getattr(settings, "LOG_DIR", "logs") or "logs")
    with _lock:
        if _handler_id is None:
            sink = DailyFile(root, file_name(component), int(getattr(settings, "LOG_RETENTION_DAYS", 30)))
            _handler_id = logger.add(sink, level=getattr(settings, "LOG_LEVEL", "INFO"), format="{message}",
                                      catch=True)
            logger.info(f"Ghi log ra file: {root.resolve() / '<ngày>' / sink.name} (pid {os.getpid()})")
    return root


def _reset_for_tests() -> None:
    """Chỉ dùng trong test: gỡ handler để test sau gắn lại từ đầu."""
    global _handler_id
    with _lock:
        if _handler_id is not None:
            logger.remove(_handler_id)
            _handler_id = None
