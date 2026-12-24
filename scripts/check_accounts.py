"""
Sức khoẻ từng acc trước khi chạy thật (plan R9) — 1 bảng PASS/WARN/FAIL thay cho 4 lệnh rời.
CHỈ ĐỌC: không ghi DB, không ghi đĩa, KHÔNG vào Facebook.

    python scripts/check_accounts.py                   # mọi acc; gọi ipinfo.io qua proxy của từng acc
    python scripts/check_accounts.py --status active   # chỉ acc đang active
    python scripts/check_accounts.py --account-id 3    # 1 acc
    python scripts/check_accounts.py --offline         # không gọi mạng: dùng lần kiểm proxy trước trong DB
    python scripts/check_accounts.py --browser         # đo thêm dấu vân tay trình duyệt (trang giả, không ra mạng)

Các mục:
  Trạng thái  active + đã mở thử thành công (4.2); checkpoint/banned = FAIL
  Cookie      bản mới nhất (DB hoặc file) còn đăng nhập đúng acc, c_user/xs chưa hết hạn (0.2) — không in cookie
  Hồ sơ       đã có hồ sơ trình duyệt trên đĩa chưa, đang bị trình duyệt khác giữ không (1.3, R1)
  Thiết bị    có cấu hình thiết bị, sinh trên đúng hệ điều hành này, kênh trình duyệt (1.2, R3)
  Proxy       proxy sống, IP Việt Nam (2.1) — không in user/mật khẩu proxy
  Múi giờ     múi giờ/ngôn ngữ trong cấu hình khớp IP, IP ra ngoài không đổi (2.1 --apply)
  Trùng IP    chung IP ra ngoài / chung proxy với acc khác (2.2)
  Trình duyệt (--browser) user agent / brands / màn hình... khớp cấu hình (check_fingerprint)
Mã thoát: 0 = không acc nào FAIL, 1 = có FAIL, 2 = không có acc khớp.
"""
import argparse
import asyncio
import functools
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger  # noqa: E402

logger.remove()
logger.add(sys.stderr, level="ERROR")

from app.account_health import CHECKS, FAIL, PASS, WARN, account_report, worst  # noqa: E402
from app.browser.proxy_check import fetch_ipinfo  # noqa: E402
from app.console import utf8_console  # noqa: E402

BROWSER = "Trình duyệt"


@functools.lru_cache(maxsize=1)
def _check_fingerprint():
    spec = importlib.util.spec_from_file_location("check_fingerprint", Path(__file__).with_name("check_fingerprint.py"))
    cf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cf)
    return cf


def browser_check(account) -> tuple[str, str]:
    """Đo bằng check_fingerprint: acc giả mang cấu hình của acc, không cookie, không proxy, trang giả."""
    cf = _check_fingerprint()
    try:
        m = asyncio.run(cf.measure(account))
    except Exception as e:
        return FAIL, f"không mở được trình duyệt: {type(e).__name__}: {(str(e).splitlines() or [''])[0][:100]}"
    bad = [(lv, name) for lv, name, _ in cf.evaluate(m) if lv != "OK"]
    level = worst(FAIL if lv == "FAIL" else WARN for lv, _ in bad)
    return level, ("; ".join(f"{lv} {n}" for lv, n in bad) or "khớp cấu hình") + f" (kênh {m.get('channel')})"


def print_report(rows: list[dict], with_browser: bool) -> None:
    names = list(CHECKS) + ([BROWSER] if with_browser else [])
    short = {n: n[:10] for n in names}
    print(f"{'Acc':<5}{'trạng thái':<13}" + "".join(f"{short[n]:<11}" for n in names) + "KẾT LUẬN")
    for r in rows:
        a, ch = r["account"], r["checks"]
        print(f"#{a.id:<4}{(a.status or '?'):<13}" + "".join(f"{ch[n][0]:<11}" for n in names) + r["level"])
    print()
    for r in rows:
        bad = [(n, lv, d) for n, (lv, d) in r["checks"].items() if lv != PASS]
        if bad:
            print(f"#{r['account'].id}:")
            for n, lv, d in bad:
                print(f"   {lv} {n}: {d}")
    n_fail = sum(r["level"] == FAIL for r in rows)
    n_warn = sum(r["level"] == WARN for r in rows)
    print(f"\n{len(rows)} acc: {len(rows) - n_fail - n_warn} PASS, {n_warn} WARN, {n_fail} FAIL")


def main(argv=None, fetch=None) -> int:
    utf8_console()                                     # R11: console Windows cp1252 không văng vì chữ có dấu
    from app.config import get_settings
    from app.db.models import Account
    from app.db.session import SessionLocal

    ap = argparse.ArgumentParser(description="Sức khoẻ từng acc (chỉ đọc, không vào Facebook)")
    ap.add_argument("--account-id", type=int)
    ap.add_argument("--status", help="chỉ acc có trạng thái này (vd active)")
    ap.add_argument("--offline", action="store_true", help="không gọi ipinfo.io qua proxy")
    ap.add_argument("--browser", action="store_true", help="đo thêm dấu vân tay trình duyệt (trang giả)")
    args = ap.parse_args(argv)

    db = SessionLocal()
    try:
        q = db.query(Account).order_by(Account.id)
        if args.account_id is not None:
            q = q.filter(Account.id == args.account_id)
        if args.status:
            q = q.filter(Account.status == args.status)
        accounts = q.all()
        if not accounts:
            print("Không có acc nào khớp.")
            return 2
        everyone = db.query(Account).order_by(Account.id).all()
        rows = account_report(accounts, online=not args.offline, fetch=fetch or fetch_ipinfo,
                              channel_setting=get_settings().BROWSER_CHANNEL, all_accounts=everyone)
        if args.browser:
            for r in rows:
                r["checks"][BROWSER] = browser_check(r["account"])
                r["level"] = worst(lv for lv, _ in r["checks"].values())
        print(("Không gọi mạng (--offline)." if args.offline else "Đã gọi ipinfo.io qua proxy của từng acc.")
              + " Không vào Facebook, không ghi gì.\n")
        print_report(rows, args.browser)
        return 1 if any(r["level"] == FAIL for r in rows) else 0
    finally:
        db.rollback()                                  # chỉ đọc: không để lại thay đổi nào
        db.close()


if __name__ == "__main__":
    sys.exit(main())
