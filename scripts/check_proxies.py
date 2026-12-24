"""
Kiểm tra proxy của từng acc qua https://ipinfo.io/json (plan 2.1) — đi qua CHÍNH proxy đó, KHÔNG vào Facebook.

    python scripts/check_proxies.py                   # mọi acc có proxy: chỉ in, không ghi gì
    python scripts/check_proxies.py --status active   # chỉ acc đang active
    python scripts/check_proxies.py --account-id 12   # 1 acc
    python scripts/check_proxies.py --apply           # ghi múi giờ + ngôn ngữ + IP/nước vào fingerprint_json

In mỗi acc: proxy (host:port, KHÔNG in user/mật khẩu), sống/chết, IP ra ngoài, nước, thành phố, nhà mạng, múi giờ,
và cấu hình thiết bị sẽ đổi thế nào. Nhiều acc dùng chung 1 proxy thì chỉ gọi ipinfo 1 lần.
Plan 2.3: IP ra ngoài khác lần ghi trước -> in rõ "⚠️ IP ra ngoài đã đổi ..." và --apply ghi lại IP cũ/giờ đổi
(proxy_ip_prev / proxy_ip_changed_at / proxy_ip_history) để dashboard + check_accounts.py cảnh báo.

--apply (chỉ với proxy sống):
  - timezone = múi giờ của IP (IP Việt Nam -> Asia/Ho_Chi_Minh). Lý do: IP nước ngoài + giờ Việt Nam là mâu thuẫn
    Facebook đọc được ngay (đo 23/12: 4 acc IP Việt Nam đều sống, acc chết đều đi IP nước ngoài).
  - ngôn ngữ: GIỮ tiếng Việt đứng đầu (acc là người Việt, viết tiếng Việt), thêm tiếng của nước có IP nếu chưa có
    — như người Việt ở nước ngoài.
  - lưu thêm proxy_ip, country, proxy_checked_at (bước 2.2 dùng để cảnh báo 2 acc chung IP / IP nước ngoài).
Cuối cùng in cảnh báo (app/browser/proxy_audit.py, cũng hiện ở tab Cài đặt của dashboard).
  Acc chưa có cấu hình thiết bị (plan 1.2) thì sinh luôn rồi chỉnh.
Proxy chết thì không đổi gì, chỉ báo.
"""
import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="WARNING")

from app.browser.proxy_audit import parse_proxy, proxy_label, proxy_warnings   # noqa: E402  (dùng chung với dashboard)

from app.browser.proxy_check import (COUNTRY_LANGS, IP_HISTORY_MAX, IPINFO_URL, TIMEOUT_S, TZ_ALIASES,  # noqa: E402,F401
                                     VN_TZ, check_many, fetch_ipinfo, languages_for, mask, planned_profile,
                                     proxy_key, proxy_url_for_httpx)


# ------------------------------------------------------------------ cấu hình thiết bị theo IP
def describe_change(old: dict | None, new: dict, generated: bool = False) -> str:
    """old = cấu hình hiện có (hoặc bản vừa sinh nếu acc chưa có — generated=True)."""
    parts = ["sinh cấu hình thiết bị"] if generated else []
    old = old or {}
    if old.get("timezone", VN_TZ) != new["timezone"]:
        parts.append(f"múi giờ {old.get('timezone', VN_TZ)} → {new['timezone']}")
    if (old.get("languages") or []) != new["languages"] and old.get("languages"):
        added = [x for x in new["languages"] if x not in old["languages"]]
        parts.append(f"thêm ngôn ngữ {','.join(added)}" if added else f"ngôn ngữ → {','.join(new['languages'])}")
    if old.get("proxy_ip") and new.get("proxy_ip") and old["proxy_ip"] != new["proxy_ip"]:
        parts.append(f"⚠️ IP ra ngoài đã đổi {old['proxy_ip']} → {new['proxy_ip']} (2.3: profile bị đổi IP)")
    return "; ".join(parts) or "không đổi cấu hình"


# ------------------------------------------------------------------ chạy
def check_accounts(accounts: list, fetch=fetch_ipinfo) -> list[dict]:
    """Mỗi acc 1 dòng kết quả; proxy dùng chung chỉ gọi 1 lần (dùng chung với check_accounts.py — R9)."""
    return check_many(accounts, fetch)


def report_line(row: dict, change: str | None) -> str:
    a, info = row["account"], row["info"]
    head = f"#{a.id:<3} {a.status:<10} {row['proxy']:<22}"
    if not info.get("ok"):
        return f"{head} ❌ CHẾT  {info.get('error')}"
    flag = "🇻🇳" if info.get("country") == "VN" else "🌐"
    loc = ", ".join(x for x in (info.get("city"), info.get("country")) if x)
    return (f"{head} ✅ {info.get('ip'):<15} {flag} {loc:<22} {info.get('timezone') or '-':<20} "
            f"{(info.get('org') or '')[:28]:<28} {info.get('ms')}ms" + (f"\n      → {change}" if change else ""))


def main(argv=None, fetch=None) -> int:
    from app.db.models import Account
    from app.db.session import SessionLocal

    ap = argparse.ArgumentParser(description="Kiểm tra proxy của acc qua ipinfo.io (không vào Facebook)")
    ap.add_argument("--account-id", type=int)
    ap.add_argument("--status", help="chỉ acc có trạng thái này (vd active)")
    ap.add_argument("--apply", action="store_true", help="ghi múi giờ/ngôn ngữ/IP vào fingerprint_json")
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

        rows = check_accounts(accounts, fetch or fetch_ipinfo)
        now = datetime.now(timezone.utc)
        n_dead = n_changed = 0
        for row in rows:
            a, info = row["account"], row["info"]
            change = None
            if info.get("ok"):
                new = planned_profile(a, info, now)
                from app.browser.fingerprint import is_profile, make_profile
                generated = not is_profile(a.fingerprint_json)
                change = describe_change(make_profile(a.fb_uid) if generated else a.fingerprint_json, new, generated)
                if args.apply:
                    a.fingerprint_json = new
                    n_changed += 1
            else:
                n_dead += 1
            print(report_line(row, change))

        alive = len(rows) - n_dead
        print(f"\n{len(rows)} acc: {alive} proxy sống, {n_dead} chết / chưa có proxy")

        # cảnh báo (plan 2.2) theo kết quả vừa kiểm tra; so trên MỌI acc để bắt trùng IP với acc ngoài danh sách
        fresh = {r["account"].id: planned_profile(r["account"], r["info"], now) for r in rows if r["info"].get("ok")}
        warns = proxy_warnings(db.query(Account).order_by(Account.id).all(), now, fps=fresh)
        icons = {"red": "🔴", "yellow": "🟡", "grey": "⚪"}
        print("\nCảnh báo:" if warns else "\nKhông có cảnh báo proxy.")
        for w in warns:
            print(f"  {icons[w['level']]} {w['text']}")
        if args.apply:
            from app import audit
            audit.record(db, "check_proxies", "check_proxies", f"{len(rows)} acc",        # nhật ký thao tác (plan R13)
                         f"ghi {n_changed} acc (proxy sống), {n_dead} chết / chưa có proxy", now=now)
            db.commit()
            print(f"Đã ghi fingerprint_json cho {n_changed} acc (proxy sống).")
        else:
            db.rollback()
            print("Chạy thử: chưa ghi gì. Thêm --apply để ghi múi giờ/ngôn ngữ/IP vào fingerprint_json.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
