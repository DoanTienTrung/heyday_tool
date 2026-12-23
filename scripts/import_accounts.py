"""Import 15 acc alive từ file test/01-... vào DB."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.session import SessionLocal
from app.db.models import Account

INPUT_FILE = Path("test/01-TAI-KHOAN-UID-COOKIE-PROXY.txt")

# Bỏ 2 acc: acc109 (checkpoint) + acc127 (trùng proxy với acc124)
SKIP_UIDS = {
    "61597119028461",  # acc109 — checkpoint
    "61597013847961",  # acc127 — trùng proxy
}


def parse_cookie_string(cookie_str: str) -> list[dict]:
    """'key1=val1; key2=val2; ...' → list dict (Playwright format)."""
    cookies = []
    for part in cookie_str.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        cookies.append({
            "name": name.strip(),
            "value": value.strip(),
            "domain": ".facebook.com",
            "path": "/",
        })
    return cookies


def parse_proxy(proxy_str: str) -> str:
    """'host:port:user:pass' → JSON string {server, username, password}."""
    parts = proxy_str.split(":")
    if len(parts) != 4:
        raise ValueError(f"Proxy sai format: {proxy_str}")
    host, port, user, pwd = parts
    return json.dumps({
        "server": f"http://{host}:{port}",
        "username": user,
        "password": pwd,
    })


def main():
    if not INPUT_FILE.exists():
        print(f"❌ Không tìm thấy {INPUT_FILE}")
        return

    db = SessionLocal()
    inserted = 0
    skipped = 0
    failed = 0

    try:
        for line_no, line in enumerate(INPUT_FILE.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            parts = line.split("|")
            if len(parts) != 3:
                print(f"⚠️  Dòng {line_no}: không đúng 3 phần — bỏ qua")
                continue

            uid, cookie_str, proxy_str = (p.strip() for p in parts)

            if uid in SKIP_UIDS:
                print(f"⏭️  Bỏ qua {uid} (SKIP_UIDS)")
                skipped += 1
                continue

            # Check đã có trong DB chưa
            existing = db.query(Account).filter(Account.fb_uid == uid).first()
            if existing:
                print(f"⏭️  {uid} đã có trong DB — skip")
                skipped += 1
                continue

            try:
                cookies = parse_cookie_string(cookie_str)
                proxy_json = parse_proxy(proxy_str)

                acc = Account(
                    fb_uid=uid,
                    display_name=f"acc_{uid[-6:]}",
                    cookies_json=cookies,
                    proxy_url=proxy_json,
                    fingerprint_json={},   # để trống — dùng default
                    status="active",
                )
                db.add(acc)
                db.flush()
                inserted += 1
                print(f"✅ Insert {uid}  ({len(cookies)} cookies)")
            except Exception as e:
                print(f"❌ Lỗi {uid}: {e}")
                db.rollback()
                failed += 1

        db.commit()
        print(f"\n📊 Kết quả: {inserted} insert | {skipped} skip | {failed} lỗi")
        print(f"📊 Tổng acc trong DB: {db.query(Account).count()}")
    finally:
        db.close()


if __name__ == "__main__":
    main()