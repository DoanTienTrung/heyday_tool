"""Plan R5: dọn bộ nhớ đệm của hồ sơ trình duyệt (sessions/profiles/<uid>) khi nó phình quá PROFILE_CACHE_MAX_MB.

CHỈ xoá thư mục bộ nhớ đệm có trong danh sách cho phép, đúng vị trí (đo thật 24/12 trên hồ sơ Chrome 160):
  gốc hồ sơ : ShaderCache, GrShaderCache, GraphiteDawnCache, GPUPersistentCache   (bộ nhớ đệm đồ hoạ)
  Default/  : Cache (HTTP), Code Cache (JS đã dịch), GPUCache, DawnGraphiteCache, DawnWebGPUCache
Chrome tự tạo lại khi cần — giống người dùng thật bấm "xoá bộ nhớ đệm". KHÔNG BAO GIỜ đụng: cookie (Default/Network),
Local Storage, IndexedDB, Session Storage, lịch sử, Preferences, Last Version... — xoá những thứ đó acc thành máy mới.
Không đi theo symlink, không xoá gì ngoài thư mục hồ sơ. Hồ sơ đang bị trình duyệt khác giữ -> không dọn."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from loguru import logger

TOP_CACHE_DIRS = ("ShaderCache", "GrShaderCache", "GraphiteDawnCache", "GPUPersistentCache")
PROFILE_SUB = "Default"
PROFILE_CACHE_DIRS = ("Cache", "Code Cache", "GPUCache", "DawnGraphiteCache", "DawnWebGPUCache")
# để kiểm tra chéo: những thứ giữ "danh tính" của máy — không bao giờ được nằm trong danh sách xoá
NEVER_DELETE = ("Network", "Cookies", "Local Storage", "IndexedDB", "Session Storage", "Sessions", "History",
                "Preferences", "Secure Preferences", "Local State", "Last Version", "Login Data", "Web Data")
MB = 1024 * 1024


def cache_dirs(d: Path) -> list[Path]:
    """Các thư mục bộ nhớ đệm đang có trong hồ sơ d (bỏ symlink / junction của Windows, bỏ thứ không phải thư mục)."""
    cands = [d / n for n in TOP_CACHE_DIRS] + [d / PROFILE_SUB / n for n in PROFILE_CACHE_DIRS]
    return [p for p in cands if p.is_dir() and not _is_link(p)]


def _is_link(p: Path) -> bool:
    return p.is_symlink() or bool(getattr(p, "is_junction", lambda: False)())     # is_junction: Python 3.12+


def dir_size(p: Path) -> int:
    total = 0
    for root, dirs, files in os.walk(p, followlinks=False):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def cache_size(d: Path) -> int:
    return sum(dir_size(p) for p in cache_dirs(d))


def _rmtree(p: Path, fb_uid: str) -> None:
    """Xoá cả cây; file nào không xoá được (đang bị khoá) thì bỏ qua + cảnh báo, xoá tiếp phần còn lại."""
    def report(path, exc):
        logger.warning(f"Dọn bộ nhớ đệm acc {fb_uid}: không xoá được {Path(path).name}: {type(exc).__name__}")
    if sys.version_info >= (3, 12):
        shutil.rmtree(p, onexc=lambda fn, path, exc: report(path, exc))
    else:                                               # Python 3.11
        shutil.rmtree(p, onerror=lambda fn, path, ei: report(path, ei[1]))


def clean_cache(d: Path, max_mb: float, fb_uid: str = "") -> int:
    """Bộ nhớ đệm của hồ sơ d vượt max_mb -> xoá các thư mục bộ nhớ đệm. Trả số byte đã giải phóng (0 = không dọn).
    max_mb <= 0: tắt. Lỗi (file đang bị khoá...) chỉ cảnh báo, không bao giờ chặn việc mở trình duyệt."""
    from app.browser.context import profile_lock_holder
    if max_mb <= 0 or not d.is_dir():
        return 0
    before = cache_size(d)
    if before <= max_mb * MB:
        return 0
    holder = profile_lock_holder(d)
    if holder:
        logger.info(f"Bộ nhớ đệm hồ sơ acc {fb_uid} {before / MB:.0f}MB nhưng hồ sơ đang bận ({holder}) — để lần sau")
        return 0
    root = d.resolve()
    for p in cache_dirs(d):
        if root not in p.resolve().parents:            # phòng hờ: không bao giờ xoá ra ngoài hồ sơ
            continue
        _rmtree(p, fb_uid)
    freed = before - cache_size(d)
    logger.info(f"Dọn bộ nhớ đệm hồ sơ acc {fb_uid}: {before / MB:.0f}MB -> {(before - freed) / MB:.0f}MB "
                f"(giữ nguyên cookie, localStorage, lịch sử)")
    return freed
