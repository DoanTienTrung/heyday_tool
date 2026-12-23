"""
F2 — lấy bài trong group để comment.

Cách 1 (không mở Facebook): bài acc mình đã share vào group
    python scripts/test_find_group_posts.py --import-shares            # xem trước
    python scripts/test_find_group_posts.py --import-shares --save     # lưu vào posts

Cách 2 (acc đọc feed group — chỉ đọc, không đăng):
    python scripts/test_find_group_posts.py --group-id 52 --account-id 4            # in bài đọc được + lý do chọn/loại
    python scripts/test_find_group_posts.py --group-id 52 --account-id 4 --save     # lưu bài được chọn vào posts
    ... --join     # acc chưa vào group thì BẤM tham gia trước (thao tác thật, tính vào giới hạn join/ngày)
Quét TẤT CẢ group đã có acc vào (chỉ đọc, không join; mỗi group 1 acc thành viên) + thống kê:
    python scripts/test_find_group_posts.py --all                 # in thống kê + ghi test/group_scan_results.csv
    python scripts/test_find_group_posts.py --all --save          # lưu luôn bài được chọn vào posts
    python scripts/test_find_group_posts.py --all --from-group 50 # quét tiếp từ group id 50 trở đi
Ảnh chụp: test/debug/gposts_*_<fb_uid>.png
"""
import argparse
import asyncio
import csv
import random
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="INFO", format="  log: {message}")

from app.browser.fb_group_posts import find_group_posts
from app.db.models import Account, Group, Share
from app.db.session import SessionLocal
from app.scheduler import group_post_finder as gpf
from app.workers import group_membership as gm


def main():
    sys.stdout.reconfigure(line_buffering=True)   # in ra ngay từng dòng (ghi ra file / dừng giữa chừng không mất kết quả)
    ap = argparse.ArgumentParser()
    ap.add_argument("--import-shares", action="store_true")
    ap.add_argument("--group-id", type=int, help="id trong bảng groups")
    ap.add_argument("--account-id", type=int)
    ap.add_argument("--max", type=int, default=20, help="đọc tối đa N bài")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--join", action="store_true", help="acc chưa vào group thì tham gia trước")
    ap.add_argument("--all", action="store_true", help="quét mọi group đã có acc vào (chỉ đọc)")
    ap.add_argument("--from-group", type=int, default=0, help="--all: bắt đầu từ group id này")
    args = ap.parse_args()

    db = SessionLocal()
    try:
        if args.import_shares:
            got = gpf.import_own_shares(db, dry_run=not args.save)
            print(f"\n{'Đã lưu' if args.save else 'Sẽ lưu'} {len(got)} bài share của acc mình làm bài group"
                  + ("" if args.save else " (XEM TRƯỚC — thêm --save để lưu)"))
            for p in got:
                print(f"  {'posts#' + str(p.id) if p.id else '-'} {p.url}  [{p.author_name}]")
            return

        if args.all:
            scan_all(db, args.max, args.save, args.from_group)
            return

        if not (args.group_id and args.account_id):
            ap.error("cần --import-shares hoặc --group-id + --account-id")
        grp, acc = db.get(Group, args.group_id), db.get(Account, args.account_id)
        if not grp or not acc:
            print("❌ Không có group / acc này")
            return
        members = [a.id for a in gpf.member_accounts(db, grp)]
        print(f"Group #{grp.id} '{grp.name}'\n  {grp.url}\nAcc #{acc.id} {acc.display_name or acc.fb_uid} ({acc.status})")
        print(f"Acc đã vào group này (theo DB): {members or 'chưa có'}")
        if acc.id not in members:
            if not args.join:
                print(f"❌ Acc #{acc.id} chưa vào group này (theo DB). Thêm --join để acc tham gia trước "
                      f"(còn {gm.join_quota_left(db, acc.id)} lượt join hôm nay), hoặc chọn acc trong {members}")
                return
            jr = asyncio.run(gm.ensure_member(db, acc, grp))
            db.commit()
            print(f"Join: {jr['status']} — {jr['note']}")
            if not jr["ok"]:
                print("❌ Chưa vào được group → dừng")
                return
        db.commit()   # nhả transaction trước khi mở browser

        res = asyncio.run(find_group_posts(acc, grp.url, max_items=args.max))
        print(f"\nstatus={res['status']} {res['note']} | đọc được {len(res['posts'])} bài")
        rows = gpf.filter_found(db, grp, res["posts"])
        for i, (fp, reason) in enumerate(rows, 1):
            mark = "✅ CHỌN" if reason is None else f"— loại: {reason}"
            print(f"\n{i}. {mark}\n   {fp['url']}\n   người đăng: {fp['author']} (uid {fp['author_uid']})"
                  f"\n   chữ: {fp['text'][:160]!r}")
        chosen = [fp for fp, reason in rows if reason is None]
        if args.save and chosen:
            saved = gpf.save_found(db, grp, chosen)
            print(f"\n💾 Đã lưu {len(saved)} bài: " + ", ".join(f"posts#{p.id}" for p in saved))
        else:
            print(f"\n{len(chosen)} bài được chọn" + ("" if args.save else " (chưa lưu — thêm --save để lưu)"))
    finally:
        db.close()


def _short_reason(reason: str | None) -> str:
    if reason is None:
        return "CHỌN"
    for key in ("quảng cáo", "người đăng có", "bài do acc", "bài share", "đã có", "ít chữ",
                "không phải bài hỏi", "không có từ khóa", "đã đủ"):
        if reason.startswith(key):
            return key
    return reason[:20]


def scan_all(db, max_items: int, save: bool, from_group: int = 0) -> None:
    """Mỗi group có acc vào: chọn 1 acc thành viên (acc dùng ít nhất trong lượt quét), đọc feed, lọc, thống kê."""
    groups = [g for g in db.query(Group).filter(Group.status != "disabled", Group.id >= from_group).order_by(Group.id).all()
              if gpf.member_accounts(db, g)]
    print(f"Quét {len(groups)} group (đọc tối đa {max_items} bài/group){' — LƯU bài được chọn' if save else ''}\n")
    used: Counter = Counter()
    blocked: set[int] = set()
    rows_csv, summary = [], []
    for gi, grp in enumerate(groups, 1):
        busy = {i for (i,) in db.query(Share.account_id).filter(Share.status == "running").all()}
        cands = [a for a in gpf.member_accounts(db, grp) if a.id not in blocked and a.id not in busy]
        if not cands:
            print(f"[{gi}/{len(groups)}] #{grp.id} {grp.name[:45]} — bỏ qua: không có acc thành viên rảnh")
            summary.append((grp, None, "không có acc", 0, 0, Counter()))
            continue
        acc = min(cands, key=lambda a: (used[a.id], a.id))
        used[acc.id] += 1
        db.commit()
        res = asyncio.run(find_group_posts(acc, grp.url, max_items=max_items))
        if res["status"] == "checkpoint":
            blocked.add(acc.id)
            print(f"⚠️  acc#{acc.id} bị Facebook bắt xác minh — không dùng tiếp trong lượt quét này")
        rows = gpf.filter_found(db, grp, res["posts"])
        reasons = Counter(_short_reason(r) for _, r in rows)
        chosen = [fp for fp, r in rows if r is None]
        print(f"[{gi}/{len(groups)}] #{grp.id} {grp.name[:45]} | acc#{acc.id} | {res['status']} | "
              f"đọc {len(rows)} | chọn {len(chosen)} | " + ", ".join(f"{k}: {v}" for k, v in reasons.most_common()))
        for fp in chosen:
            print(f"      ✅ {fp['url']}\n         {fp['text'][:140]!r}")
        if save and chosen:
            saved = gpf.save_found(db, grp, chosen)
            print("      💾 " + ", ".join(f"posts#{p.id}" for p in saved))
        for fp, r in rows:
            rows_csv.append({"group_id": grp.id, "group": grp.name, "account_id": acc.id, "url": fp["url"],
                             "author": fp["author"], "reason": r or "CHỌN", "text": (fp["text"] or "")[:300]})
        summary.append((grp, acc.id, res["status"], len(rows), len(chosen), reasons))
        if gi < len(groups):
            asyncio.run(asyncio.sleep(random.uniform(5, 12)))   # nghỉ giữa 2 group cho giống người

    out = Path("test/group_scan_results.csv")
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["group_id", "group", "account_id", "url", "author", "reason", "text"])
        w.writeheader()
        w.writerows(rows_csv)
    total_read = sum(x[3] for x in summary)
    total_pick = sum(x[4] for x in summary)
    allr = sum((x[5] for x in summary), Counter())
    print(f"\n===== TỔNG: {len(groups)} group | đọc {total_read} bài | chọn {total_pick} bài")
    print("Lý do loại: " + ", ".join(f"{k}: {v}" for k, v in allr.most_common() if k != "CHỌN"))
    print("Group có bài chọn: " + (", ".join(f"#{g.id} ({n})" for g, _, _, _, n, _ in summary if n) or "không có"))
    print(f"Chi tiết từng bài: {out}")


if __name__ == "__main__":
    main()
