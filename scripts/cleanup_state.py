"""
Dọn trạng thái cũ trước khi test thật với acc/proxy mới (plan.md — bước 0.3). KHÔNG mở Facebook.

Mặc định CHỈ IN ra những gì sẽ đổi. Thêm --apply mới sửa DB (1 giao dịch, lỗi thì không đổi gì).

  1. Share còn treo 'pending_approval' / 'shared_unconfirmed' cũ hơn --days ngày (tính từ lúc share)
     -> 'skipped', ghi chú giữ trạng thái cũ trong error_message (không xoá lịch sử).
  2. Acc 'checkpoint' -> 'paused'; acc 'active' mà cookie không còn đăng nhập được (thiếu c_user/xs,
     c_user không khớp uid) -> 'paused'. Acc khác giữ nguyên.
  3. Thống kê group requires_approval = True (chỉ in, không sửa).

    python scripts/cleanup_state.py                 # xem trước
    python scripts/cleanup_state.py --days 2        # chỉ dọn share treo quá 2 ngày (mặc định)
    python scripts/cleanup_state.py --apply         # sửa DB
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func

from app import audit
from app.browser.context import cookies_logged_in
from app.console import utf8_console
from app.db.models import Account, Group, Share
from app.db.session import SessionLocal

VN = timezone(timedelta(hours=7))
STALE_SHARE_STATUSES = ("pending_approval", "shared_unconfirmed")
OPEN_GROUP_STATUSES = ("pending_approval", "shared_unconfirmed", "rejected_by_group", "removed_by_group")


def find_changes(db, now: datetime, days: float) -> dict:
    """Những gì sẽ đổi (chưa sửa gì)."""
    edge = now - timedelta(days=days)
    when = func.coalesce(Share.shared_at, Share.claimed_at, Share.scheduled_at)
    shares = (db.query(Share).filter(Share.status.in_(STALE_SHARE_STATUSES), when < edge)
              .order_by(Share.id).all())
    accounts = []
    for a in db.query(Account).filter(Account.status.in_(("checkpoint", "active"))).order_by(Account.id):
        if a.status == "checkpoint":
            accounts.append((a, "đang checkpoint"))
        elif reason := cookies_logged_in(a.fb_uid, a.cookies_json):
            accounts.append((a, f"cookie không dùng được: {reason}"))
    counts = dict(db.query(Share.group_id, func.count(Share.id))
                  .filter(Share.status.in_(OPEN_GROUP_STATUSES)).group_by(Share.group_id).all())
    groups = db.query(Group).filter(Group.requires_approval.is_(True)).order_by(Group.id).all()
    return {"shares": shares, "accounts": accounts, "approval_groups": [(g, counts.get(g.id, 0)) for g in groups]}


def apply_changes(db, changes: dict, now: datetime) -> None:
    stamp = now.astimezone(VN).strftime("%d/%m %H:%M")
    for sh in changes["shares"]:
        old = sh.status
        sh.status = "skipped"
        sh.error_message = f"dọn {stamp}: trước đó '{old}' (treo quá lâu)" + (
            f" | {sh.error_message}" if sh.error_message else "")
        sh.error_message = sh.error_message[:1000]
    for a, _ in changes["accounts"]:
        a.status = "paused"
    sh_ids = ", ".join(f"#{sh.id}" for sh in changes["shares"]) or "-"
    acc_ids = ", ".join(f"#{a.id}" for a, _ in changes["accounts"]) or "-"
    audit.record(db, "cleanup_state", "cleanup_state", None,          # nhật ký thao tác (plan R13)
                 f"{len(changes['shares'])} share → skipped ({sh_ids}); {len(changes['accounts'])} acc → paused ({acc_ids})",
                 now=now)
    db.commit()


def _vn(dt) -> str:
    return dt.astimezone(VN).strftime("%d/%m %H:%M") if dt else "-"


def main(argv=None) -> int:
    utf8_console()                                   # R11: console Windows cp1252 không văng vì emoji / tiếng Việt
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=2, help="share treo cũ hơn bao nhiêu ngày thì dọn (mặc định 2)")
    ap.add_argument("--apply", action="store_true", help="sửa DB (mặc định chỉ in)")
    args = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    db = SessionLocal()
    try:
        ch = find_changes(db, now, args.days)
        print(f"🧹 Dọn trạng thái cũ ({'APPLY: sửa DB' if args.apply else 'xem trước: KHÔNG sửa DB'})\n")

        print(f"1) Share treo quá {args.days:g} ngày -> 'skipped': {len(ch['shares'])}")
        for sh in ch["shares"]:
            print(f"   share #{sh.id} bài #{sh.post_id} acc #{sh.account_id} group #{sh.group_id}"
                  f" · {sh.status} · {_vn(sh.shared_at or sh.claimed_at or sh.scheduled_at)}")

        print(f"\n2) Acc -> 'paused': {len(ch['accounts'])}")
        for a, why in ch["accounts"]:
            print(f"   acc #{a.id} {a.display_name or ''} · {a.status} · {why}")

        print(f"\n3) Group cần admin duyệt (requires_approval) — chỉ thống kê: {len(ch['approval_groups'])}")
        for g, n in ch["approval_groups"]:
            print(f"   group #{g.id} [{g.status}] {(g.name or g.fb_group_id)[:50]} · share chờ/từ chối/gỡ: {n}")

        if args.apply:
            apply_changes(db, ch, now)
            print(f"\n✅ Đã sửa: {len(ch['shares'])} share, {len(ch['accounts'])} acc.")
        else:
            print("\n(xem trước — DB không đổi. Thêm --apply để sửa.)")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
