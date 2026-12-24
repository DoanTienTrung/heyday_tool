"""
Nhập acc Facebook mới từ file (plan 4.1). MẶC ĐỊNH CHỈ XEM TRƯỚC — thêm --apply mới ghi DB.

    python scripts/import_accounts.py --file acc_moi.txt                              # xem trước, không ghi
    python scripts/import_accounts.py --file acc_moi.txt --format "uid|pass|2fa|email|cookie|proxy"
    python scripts/import_accounts.py --file acc_moi.txt --check-proxy                # + gọi ipinfo.io qua proxy
    python scripts/import_accounts.py --file acc_moi.txt --check-proxy --apply        # ghi các dòng hợp lệ

Cột: uid cookie proxy pass 2fa email email_pass name (- = bỏ qua). Mặc định "uid|cookie|proxy".
Acc mới ở trạng thái 'paused' — mở thử (scripts/open_acc_browser.py) được rồi mới bật active trên dashboard.
Không bao giờ in cookie, mật khẩu, 2FA hay user/mật khẩu proxy. Không đụng Facebook (--check-proxy chỉ gọi ipinfo.io).
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="WARNING")

from app import accounts_import as ai   # noqa: E402
from app.redact import redact          # noqa: E402

SHOW = ("dòng", "uid", "tên", "cookie", "proxy", "IP", "mật khẩu", "2FA", "kết quả")


def report(rows) -> str:
    lines = []
    for p in ai.preview_rows(rows):
        lines.append("  ".join(f"{k}={p[k]}" for k in SHOW))
        if p["lưu ý"]:
            lines.append(f"      lưu ý: {p['lưu ý']}")
    return redact("\n".join(lines))


def main(argv=None, fetch=None) -> int:
    ap = argparse.ArgumentParser(description="Nhập acc Facebook mới (mặc định chỉ xem trước)")
    ap.add_argument("--file", required=True, help="file acc, mỗi dòng 1 acc")
    ap.add_argument("--format", default=ai.DEFAULT_FORMAT, help=f'thứ tự cột, mặc định "{ai.DEFAULT_FORMAT}"')
    ap.add_argument("--sep", default="|", help="ký tự ngăn cột (mặc định |)")
    ap.add_argument("--check-proxy", action="store_true", help="gọi ipinfo.io qua từng proxy (sống/chết, IP, nước)")
    ap.add_argument("--apply", action="store_true", help="ghi các dòng hợp lệ vào DB (trạng thái paused)")
    args = ap.parse_args(argv)

    path = Path(args.file)
    if not path.exists():
        print(f"❌ Không thấy file {path}")
        return 2
    try:
        rows = ai.parse_text(path.read_text(encoding="utf-8-sig"), args.format, args.sep)
    except ai.FormatError as e:
        print(f"❌ --format sai: {e}")
        return 2
    if not rows:
        print("File không có dòng acc nào.")
        return 1

    from app.db.session import SessionLocal
    db = SessionLocal()
    try:
        ai.validate(db, rows)
        if args.check_proxy:
            ai.check_proxies(db, rows, **({"fetch": fetch} if fetch else {}))
        print(report(rows))
        good = [r for r in rows if r.ok]
        print(f"\n{len(rows)} dòng: {len(good)} hợp lệ, {len(rows) - len(good)} lỗi"
              + ("" if args.check_proxy else " · chưa kiểm proxy (thêm --check-proxy)"))
        if not args.apply:
            print("Chỉ xem trước — chưa ghi gì. Thêm --apply để nhập các dòng hợp lệ.")
            return 0
        if not good:
            print("Không có dòng hợp lệ để nhập.")
            return 1
        created = ai.import_rows(db, rows, source="import_accounts")   # kèm nhật ký thao tác (plan R13)
        print(f"✅ Đã nhập {len(created)} acc (trạng thái {ai.NEW_STATUS}): "
              + ", ".join(f"#{a.id} {a.display_name}" for a in created))
        print("Tiếp theo: mở thử từng acc (scripts/open_acc_browser.py) rồi bật active trên dashboard.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
