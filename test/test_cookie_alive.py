"""
Test cookie còn sống không cho từng acc trong file 01.
- Detect login page bằng NỘI DUNG trang (không chỉ URL)
- Proxy: dùng username/password riêng (Playwright không nhận auth qua URL)
- Chạy tuần tự, delay 45s giữa các acc
- Output: test/test_results.csv

Usage (từ thư mục heyday-tool):
    python test/test_cookie_alive.py
    python test/test_cookie_alive.py --limit 1
"""
import argparse
import asyncio
import csv
from pathlib import Path
from playwright.async_api import async_playwright

# ---------- CẤU HÌNH ----------
INPUT_FILE = Path("test/01-TAI-KHOAN-UID-COOKIE-PROXY.txt")
OUTPUT_FILE = Path("test/test_results.csv")
DEBUG_DIR = Path("test/debug")
DEBUG_DIR.mkdir(exist_ok=True, parents=True)
DELAY_SECONDS = 45
HEADLESS = True
# ------------------------------


def parse_input_file(path: Path) -> list[dict]:
    """Đọc file 01: UID|cookie_string|proxy"""
    accounts = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        parts = line.split("|")
        if len(parts) != 3:
            print(f"⚠️  Dòng {line_no}: không đúng 3 phần (có {len(parts)}) — bỏ qua")
            continue
        uid, cookie_str, proxy_str = parts
        accounts.append({
            "uid": uid.strip(),
            "cookie_str": cookie_str.strip(),
            "proxy_str": proxy_str.strip(),
        })
    return accounts


def parse_cookie_string(cookie_str: str) -> list[dict]:
    """'key1=val1; key2=val2; ...' → list {name, value, domain, path}"""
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


def parse_proxy(proxy_str: str) -> dict:
    """'ip:port:user:pass' → dict Playwright cần (server + username + password riêng)"""
    parts = proxy_str.split(":")
    if len(parts) != 4:
        raise ValueError(f"Proxy sai format: {proxy_str}")
    host, port, user, pwd = parts
    return {
        "server": f"http://{host}:{port}",
        "username": user,
        "password": pwd,
    }


def detect_page_state(url: str, body: str, html: str) -> tuple[str, str]:
    """
    Phân tích nội dung trang → trả về (status, reason)
    status: alive | dead | checkpoint | unusual
    """
    url_low = url.lower()
    body_low = body.lower()

    # 1. Checkpoint (URL có /checkpoint)
    if "/checkpoint" in url_low:
        return "checkpoint", "url has /checkpoint"

    # 2. Login page (dấu hiệu rõ ràng nhất — React homepage)
    if "caafbloginhomepageroot" in html.lower():
        return "dead", "CAAFBLoginHomepageRoot (login homepage)"

    # 3. Login page — dấu hiệu tiếng Việt
    if "đăng nhập" in body_low and "quên mật khẩu" in body_low:
        return "dead", "trang login (Đăng nhập + Quên mật khẩu)"

    # 4. Login page — dấu hiệu tiếng Anh
    if "log in" in body_low and "forgot password" in body_low:
        return "dead", "login page (Log in + Forgot password)"

    # 5. URL chứa /login
    if "/login" in url_low:
        return "dead", "redirect to /login"

    # 6. Có dấu hiệu đã login (News Feed, sidebar, profile...)
    if "facebook.com" in url_low:
        # Nếu body rất ngắn → có thể chưa load xong
        if len(body) < 200:
            return "unusual", f"body quá ngắn ({len(body)} ký tự) — có thể chưa load"
        return "alive", ""

    return "unusual", f"URL không phải facebook: {url[:100]}"


async def check_one(acc: dict, idx: int) -> dict:
    """Check 1 acc. Trả về dict kết quả."""
    result = {"stt": idx, "uid": acc["uid"], "status": "unknown", "url": "", "note": ""}
    try:
        cookies = parse_cookie_string(acc["cookie_str"])
        proxy = parse_proxy(acc["proxy_str"])

        # Check c_user cookie có khớp UID không
        c_user = next((c["value"] for c in cookies if c["name"] == "c_user"), None)
        if c_user and c_user != acc["uid"]:
            result["status"] = "mismatch"
            result["note"] = f"c_user={c_user} != uid"
            return result

        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=HEADLESS,
                proxy=proxy,
                args=["--disable-blink-features=AutomationControlled"],
            )
            context = await browser.new_context(
                viewport={"width": 1366, "height": 768},
                locale="vi-VN",
                timezone_id="Asia/Ho_Chi_Minh",
            )
            await context.add_cookies(cookies)
            page = await context.new_page()

            try:
                await page.goto(
                    "https://www.facebook.com/",
                    wait_until="domcontentloaded",
                    timeout=30_000,
                )
                # Chờ nội dung render thêm (React load sau DOM)
                await page.wait_for_timeout(5_000)

                final_url = page.url
                body = await page.inner_text("body")
                html = await page.content()

                result["url"] = final_url[:200]
                status, reason = detect_page_state(final_url, body, html)
                result["status"] = status
                if reason:
                    result["note"] = reason

            except Exception as e:
                result["status"] = "error"
                result["note"] = str(e)[:200]
            finally:
                await context.close()
                await browser.close()
    except Exception as e:
        result["status"] = "error"
        result["note"] = f"setup: {str(e)[:200]}"
    return result


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Chỉ chạy N acc đầu")
    args = parser.parse_args()

    print(f"📂 Đọc {INPUT_FILE}")
    if not INPUT_FILE.exists():
        print(f"❌ Không tìm thấy {INPUT_FILE} — kiểm tra lại đường dẫn")
        return
    accounts = parse_input_file(INPUT_FILE)
    if args.limit:
        accounts = accounts[:args.limit]
    print(f"✓ Có {len(accounts)} acc cần test\n")

    results = []
    emoji_map = {
        "alive": "✅", "dead": "❌", "checkpoint": "⚠️",
        "error": "💥", "mismatch": "🔀", "unusual": "❓",
    }

    for i, acc in enumerate(accounts, 1):
        print(f"[{i}/{len(accounts)}] Test UID {acc['uid']}...", end=" ", flush=True)
        r = await check_one(acc, i)
        results.append(r)
        print(f"{emoji_map.get(r['status'], '❓')} {r['status']} — {r['url'][:70]}")
        if r["note"]:
            print(f"    ↳ {r['note'][:120]}")

        # Ghi CSV ngay sau mỗi acc
        with OUTPUT_FILE.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["stt", "uid", "status", "url", "note"])
            w.writeheader()
            w.writerows(results)

        if i < len(accounts):
            print(f"    ⏳ Đợi {DELAY_SECONDS}s trước acc kế...")
            await asyncio.sleep(DELAY_SECONDS)

    print("\n" + "=" * 60)
    print("📊 TỔNG KẾT")
    print("=" * 60)
    stats = {}
    for r in results:
        stats[r["status"]] = stats.get(r["status"], 0) + 1
    for k, v in stats.items():
        print(f"  {k:12s}: {v}")
    print(f"\n💾 Chi tiết: {OUTPUT_FILE}")


if __name__ == "__main__":
    asyncio.run(main())