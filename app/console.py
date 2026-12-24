"""Plan R11: script in tiếng Việt / emoji không được văng UnicodeEncodeError trên console Windows (cp1252) khi không
đặt PYTHONIOENCODING=utf-8 (anh Rob chạy script trên Windows). Gọi utf8_console() đầu main() của script."""
import sys


def utf8_console() -> None:
    """stdout/stderr -> UTF-8 (như PYTHONIOENCODING=utf-8 mà run_all.py / Docker đã đặt); không đổi được mã hoá thì
    ít nhất thay ký tự không in được bằng '?' — không bao giờ văng vì 1 ký tự."""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            try:
                s.reconfigure(errors="replace")
            except Exception:
                pass                                    # luồng không phải TextIOWrapper (vd bị thay khi test): bỏ qua
