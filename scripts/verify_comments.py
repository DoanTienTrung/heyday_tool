"""
Kiểm tra comment do acc đăng trên 1 bài bằng MỘT ACC KHÁC (acc xem) — Task 2, G2.
CHỈ ĐỌC trên Facebook: acc xem mở link từng comment, không bấm/gõ gì. Nhưng đây là ĐĂNG NHẬP FACEBOOK THẬT.
Logic nằm ở app/strategies/comment_verify.py + app/browser/fb_comment_check.py (dùng chung với verify_worker,
nút "Kiểm tra bằng acc khác" trên dashboard).

Mặc định chỉ in kết quả (dry-run: trạng thái comment không đổi). Thêm --apply để ghi trạng thái comment vào DB.
Riêng acc xem bị checkpoint / đăng xuất thì LUÔN ghi 'checkpoint' (kể cả dry-run) để không bị dùng lại.

Usage:
    python scripts/verify_comments.py --post-id 45                    # tự chọn acc xem, chỉ in
    python scripts/verify_comments.py --post-id 45 --viewer-id 6      # chọn tay acc xem (vẫn phải đủ điều kiện)
    python scripts/verify_comments.py --post-id 45 --show             # mở Chrome có giao diện để nhìn
    python scripts/verify_comments.py --post-id 45 --apply            # ghi kết quả vào DB

Không chạy khi verify_worker (run_all) đang kiểm tra cùng bài này.
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="WARNING")

from app.db.models import Post
from app.db.session import SessionLocal
from app.strategies.comment_verify import pick_viewer, verify_post_with_viewer, viewer_targets

VERDICT = {"visible": "còn hiện", "not_visible": "NGƯỜI KHÁC KHÔNG THẤY", "unknown": "chưa xác định",
           "post_unavailable": "acc xem không xem được bài", "checkpoint": "ACC XEM BỊ CHẶN",
           "logged_out": "ACC XEM BỊ ĐĂNG XUẤT"}


def _tag(d: dict) -> str:
    if d["verdict"] != "visible":
        return ""
    return " · có tag @Page" if d["tag_ok"] else " · KHÔNG có tag @Page"


async def main(argv=None, check=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--post-id", type=int, required=True)
    ap.add_argument("--viewer-id", type=int, help="chọn tay acc xem (mặc định: tự chọn acc lâu chưa dùng)")
    ap.add_argument("--apply", action="store_true", help="ghi kết quả vào DB (mặc định chỉ in)")
    ap.add_argument("--show", action="store_true", help="mở Chrome có giao diện")
    args = ap.parse_args(argv)

    if check is None:
        from app.browser.fb_comment_check import check_comments

        async def check(viewer, items):
            return await check_comments(viewer, items, headless=not args.show)

    db = SessionLocal()
    try:
        post = db.get(Post, args.post_id)
        if post is None:
            print(f"❌ Không có bài #{args.post_id}")
            return 1
        targets = viewer_targets(db, post)
        kind = "Page" if post.source == "heyday_page" else "Group"
        print(f"🔎 Bài #{post.id} ({kind}) · {len(targets)} comment của acc cần kiểm tra"
              f" · {'APPLY: ghi vào DB' if args.apply else 'dry-run: KHÔNG ghi DB'}")
        if not targets:
            print("Không có gì để kiểm tra (chỉ kiểm comment của acc, đã đăng, có link).")
            return 0
        viewer, note = pick_viewer(db, post, {c.account_id for c in targets if c.account_id}, only_id=args.viewer_id)
        if viewer is None:
            print(f"❌ {note}")
            return 1
        print(f"Acc xem: #{viewer.id} {viewer.display_name} (uid {viewer.fb_uid}) — đang mở Facebook...\n")

        out = await verify_post_with_viewer(db, post, check=check, viewer_id=viewer.id, apply=args.apply)
        for d in out["details"]:
            change = f"{d['before']} → {d['after']}" if d["after"] != d["before"] else f"giữ '{d['before']}'"
            print(f"  comment #{d['comment']} (acc #{d['account']}): {VERDICT.get(d['verdict'], d['verdict'])}"
                  f"{_tag(d)} · {change}\n      {d['note']}")
        print("\nTổng: " + ", ".join(f"{n} {VERDICT.get(k, k)}" for k, n in out["counts"].items()))
        print(out["note"])
        if out.get("viewer_blocked"):
            print(f"⚠️ Acc xem #{out['viewer']} đã chuyển 'checkpoint' trong DB (ghi cả khi chạy thử) — "
                  "tool không dùng acc này nữa.")
        if not args.apply:
            print("(dry-run — trạng thái comment không đổi. Thêm --apply để ghi.)")
        return 0
    finally:
        db.close()


def run() -> int:
    try:
        return asyncio.run(main())
    except KeyboardInterrupt:
        print("\n🛑 Đã thoát bằng Ctrl+C — chưa ghi gì vào DB.")
        return 130


if __name__ == "__main__":
    sys.exit(run())
