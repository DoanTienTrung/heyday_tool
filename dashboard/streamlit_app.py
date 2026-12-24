"""
Giao diện quản lý HeyDay Share Tool.

Chạy:
    streamlit run dashboard/streamlit_app.py            (từ thư mục gốc dự án)
    docker compose up -d                                  (service `app`, cổng 8501)

Giao diện CHỈ đọc/ghi DB, không tự mở Facebook. Việc chạy trình duyệt do worker làm:
  - share_worker  : nhặt Share 'pending' -> join + share -> xác minh trạng thái thật
  - verify_worker : nhặt yêu cầu "kiểm tra duyệt" (share) và "kiểm tra bằng acc khác" (comment)
  - comment_worker: nhặt Comment 'pending' -> đăng qua API (Page) hoặc trình duyệt (acc)
  - scheduler     : kéo bài mới từ Page HeyDay + tự chia bài (jobs.py)

Bố cục: thẻ số bấm được (mở danh sách ngay bên dưới) + 4 tab: Bài viết · Kết quả share · Bình luận · Cài đặt.
"""
import asyncio
import hashlib
import html
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))   # add_accounts.py nằm cạnh file này

import pandas as pd
import streamlit as st
from loguru import logger
from sqlalchemy import func

from app.config import get_settings
from app.logfile import setup_file_log
from app.redact import redact
from app.ai.comment_gen import render_for_display
from app.db.models import Account, Comment, Group, Post, Share
from app.db.session import SessionLocal
from app.browser.proxy_audit import parse_proxy, proxy_label, proxy_warnings
from app import accounts_import as ai
from app import audit
from app import report
from add_accounts import render as add_accounts_section   # dashboard/add_accounts.py (plan 4.2)
from change_proxy import render as change_proxy_section   # dashboard/change_proxy.py (plan 4.3)
from app.scheduler import active_hours, ramp_up
from app.scheduler.dispatcher import (account_block_reason, dispatch_pairs, dispatch_post,
                                      group_block_reason, pair_accounts, select_accounts, select_groups)
from app.workers.verify_requests import (get_comment_request, get_request, request_busy, request_comment_verify,
                                         request_verify)

st.set_page_config(page_title="HeyDay Share Tool", page_icon="✈️", layout="wide",
                   initial_sidebar_state="collapsed")
settings = get_settings()
VN = timezone(timedelta(hours=7))
WEEKS = 8                      # số tuần của báo cáo tuần (plan T5)

# ---------------------------------------------------------------- trạng thái → chữ dễ hiểu
# status -> (chữ hiển thị, màu, giải thích ngắn)
SHARE_STATUS = {
    "pending":            ("Chờ đến lượt", "blue", "đã xếp lịch, worker sẽ share khi tới giờ"),
    "running":            ("Đang share", "blue", "worker đang mở Facebook để share"),
    "shared":             ("Đã đăng", "green", "bài đã hiện công khai trong group"),
    "shared_no_link":     ("Đã đăng", "green", "đã đăng nhưng chưa lấy được link"),
    "pending_approval":   ("Chờ admin duyệt", "yellow", "chỉ acc đã share và admin thấy bài"),
    "join_pending":       ("Chờ duyệt vào nhóm", "yellow", "acc đã xin vào group, chờ admin chấp nhận"),
    "shared_unconfirmed": ("Chưa xác nhận", "red", "đã bấm Đăng nhưng không thấy bài"),
    "join_failed":        ("Không vào được nhóm", "red", "group hỏi câu hỏi / chặn"),
    "join_limit":         ("Hết suất xin vào nhóm", "grey", "acc đã xin vào đủ số group hôm nay — không bấm thêm"),
    "account_checkpoint": ("Acc bị Facebook chặn", "red", "FB bắt xác minh người thật — acc đã chuyển sang checkpoint"),
    "network_error":      ("Lỗi mạng", "red", "mất mạng 2 lần liên tiếp — không tính lỗi cho group"),
    "join_restricted":    ("Acc bị hạn chế vào nhóm", "red", "Facebook tạm không cho acc tham gia nhóm — acc nghỉ 24 giờ"),
    "rejected_by_group":  ("Bị từ chối", "red", "admin group từ chối bài"),
    "removed_by_group":   ("Bị gỡ", "red", "admin gỡ bài sau khi đăng"),
    "skipped":            ("Bỏ qua", "grey", "bị hủy có chủ đích, không phải lỗi"),
}
# Comment: status -> (chữ, màu, giải thích). Status lạ = lỗi kỹ thuật (đỏ).
COMMENT_STATUS = {
    "pending":          ("Chờ đến lượt", "blue", "đã xếp lịch, comment worker sẽ đăng khi tới giờ"),
    "running":          ("Đang đăng", "blue", "worker đang đăng comment"),
    "posted":           ("Đã đăng", "green", "comment đã lên Facebook"),
    "hidden":           ("Bị ẩn", "yellow", "comment còn nhưng bị ẩn — người khác không thấy"),
    "deleted":          ("Đã mất", "grey", "comment không còn trên Facebook (bị xoá)"),
    "not_visible":      ("Người khác không thấy", "yellow", "acc khác mở link không thấy comment — bị ẩn hoặc đã xoá"),
    "skipped":          ("Bỏ qua", "grey", "acc không đủ điều kiện lúc tới lượt"),
    "tag_failed":       ("Tag lỗi", "red", "không chọn được @Page khi gõ comment — chưa đăng"),
    "join_pending":     ("Chờ duyệt vào nhóm", "yellow", "acc đã xin vào group, chờ admin chấp nhận"),
    "join_limit":       ("Hết suất xin vào nhóm", "grey", "acc đã xin vào đủ số group hôm nay"),
    "join_failed":      ("Không vào được nhóm", "red", "group hỏi câu hỏi / chặn"),
    "join_restricted":  ("Acc bị hạn chế vào nhóm", "red", "Facebook tạm không cho acc tham gia nhóm"),
    "account_checkpoint": ("Acc bị Facebook chặn", "red", "FB bắt xác minh — acc chuyển sang checkpoint"),
    "blocked":          ("Bị chặn comment", "red", "Facebook chặn tạm — acc nghỉ 24 giờ"),
    "network_error":    ("Lỗi mạng", "red", "mất mạng 2 lần liên tiếp"),
    "rate_limited":     ("Bị giới hạn", "red", "Graph API / Facebook giới hạn tần suất"),
}
COMMENT_FILTERS = {
    "all":     ("Tất cả", None),
    "posted":  ("Đã đăng", ("posted",)),
    "notag":   ("Đăng nhưng tag lỗi", None),       # posted/hidden mà tag_succeeded = False
    "hidden":  ("Bị ẩn / mất", ("hidden", "deleted", "not_visible")),
    "busy":    ("Đang chờ", ("pending", "running")),
    "failed":  ("Lỗi / bỏ qua", None),             # mọi status còn lại
}
POSTED = ("shared", "shared_no_link")
WAITING = ("pending_approval", "join_pending")
BUSY = ("pending", "running")
SKIPPED = ("skipped", "join_limit")   # bỏ qua có chủ đích, không phải lỗi
ACC_STATUSES = ["active", "paused", "checkpoint", "banned", "rate_limited"]
GROUP_STATUSES = ["active", "candidate", "disabled"]

# 4 thẻ số ở đầu trang: key -> (chữ, màu, danh sách status)
CARDS = {
    "posted":  ("Đã đăng công khai", "green", POSTED),
    "waiting": ("Đang chờ admin duyệt", "yellow", WAITING),
    "failed":  ("Bị từ chối / lỗi", "red", None),        # None = mọi status còn lại
    "busy":    ("Đang chờ share", "blue", BUSY),
}
FILTERS = {"all": "Tất cả", **{k: v[0] for k, v in CARDS.items()}, "skipped": "Bỏ qua"}
COLORS = {
    "green":  ("#E9F7EE", "#BFE5CB", "#17692E"),
    "yellow": ("#FFF6DB", "#F5DE9A", "#7A5300"),
    "red":    ("#FDECEC", "#F6C1C1", "#A61B1B"),
    "blue":   ("#E6F0FF", "#B9D3FA", "#164EA3"),
    "grey":   ("#F1F3F6", "#DADFE6", "#3E4A59"),
}


def _card_css() -> str:
    out = []
    for key, (_, color, _) in CARDS.items():
        bg, bd, fg = COLORS[color]
        out.append(f".st-key-card_{key} button {{ background:{bg}; border:1px solid {bd}; color:{fg}; }}"
                   f".st-key-card_{key} button:hover {{ border-color:{fg}; color:{fg}; }}")
    return "\n".join(out)


CSS = """
<style>
html, body, [class*="css"], .stMarkdown { font-size: 17px; }
.block-container { max-width: 1300px; padding-top: 1.2rem; padding-bottom: 3rem; }
header[data-testid="stHeader"] { background: transparent; }
button[data-baseweb="tab"] { padding: 10px 22px; }
button[data-baseweb="tab"] p { font-size: 1.2rem; font-weight: 700; }
div[data-testid="stVerticalBlockBorderWrapper"] { border-radius: 14px; }
.hd-title { font-size: 2rem; font-weight: 800; margin: 0; line-height: 1.2; }
.hd-sub { color:#5f6b7a; font-size: 1rem; margin-top: 2px; }
.hd-sub b { color:#1F2933; }
/* thẻ số bấm được */
div[class*="st-key-card_"] button { width:100%; height: 112px; border-radius: 14px; padding: 12px 18px;
    display:flex; justify-content:flex-start; align-items:flex-start; text-align:left; }
div[class*="st-key-card_"] button p { white-space: pre-line; text-align:left; font-size: 1.02rem;
    font-weight: 650; line-height: 1.35; margin: 0; }
div[class*="st-key-card_"] button p::first-line { font-size: 2.2rem; font-weight: 800; line-height: 1.25; }
.sec { font-size: 1.3rem; font-weight: 750; margin: 0 0 2px; color:#1F2933; }
.hint { color:#5f6b7a; font-size: 0.98rem; margin-bottom: 8px; }
/* nhãn */
.pill { display:inline-block; padding:3px 11px; border-radius:999px; font-weight:650;
        font-size:0.9rem; white-space:nowrap; border:1px solid; margin: 1px 2px 1px 0; }
""" + "\n".join(
    f".pill.{c} {{ background:{bg}; color:{fg}; border-color:{bd}; }}" for c, (bg, bd, fg) in COLORS.items()
) + """
/* bảng */
.tbl-wrap { max-height: 520px; overflow:auto; border:1px solid #E3E8EF; border-radius:12px; background:#fff; }
.hd-table { width:100%; border-collapse:separate; border-spacing:0; font-size:1rem; }
.hd-table th { position:sticky; top:0; z-index:1; background:#F3F6FA; text-align:left; padding:10px 14px;
               font-weight:700; color:#334155; border-bottom:2px solid #E3E8EF; white-space:nowrap; }
.hd-table td { padding:10px 14px; border-bottom:1px solid #EEF1F5; vertical-align:middle; }
.hd-table tr:last-child td { border-bottom:none; }
.hd-table tr:hover td { background:#F8FBFF; }
.hd-table a { color:#1565C0; font-weight:650; text-decoration:none; white-space:nowrap; }
.hd-table a:hover { text-decoration:underline; }
.muted { color:#8A94A3; }
.hd-table td .muted { white-space:nowrap; }
.small { font-size: 0.88rem; }
.stButton button, .stFormSubmitButton button { font-size:1.02rem; font-weight:650; }
label p { font-size: 1rem !important; font-weight: 600; }
""" + _card_css() + "\n</style>"


# ---------------------------------------------------------------- tiện ích
def vn(dt) -> str:
    return dt.astimezone(VN).strftime("%d/%m %H:%M") if dt else ""


def esc(x) -> str:
    return html.escape(str(x)) if x not in (None, "") else ""


def pill(text: str, color: str) -> str:
    return f'<span class="pill {color}">{esc(text)}</span>'


def share_pill(s: str | None) -> str:
    text, color, why = SHARE_STATUS.get(s or "", (f"Lỗi ({s})", "red", "lỗi kỹ thuật khi share"))
    return f'<span class="pill {color}" title="{esc(why)}">{esc(text)}</span>'


def link(url: str | None, text: str) -> str:
    return f'<a href="{esc(url)}" target="_blank">{esc(text)} ↗</a>' if url else ""


def section(title: str, hint: str = "") -> None:
    st.markdown(f'<div class="sec">{esc(title)}</div>' + (f'<div class="hint">{hint}</div>' if hint else ""),
                unsafe_allow_html=True)


def table(headers: list[str], rows: list[list[str]]) -> None:
    """Bảng HTML: mỗi ô là chuỗi HTML đã escape sẵn."""
    th = "".join(f"<th>{esc(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    st.markdown(f'<div class="tbl-wrap"><table class="hd-table"><thead><tr>{th}</tr></thead>'
                f"<tbody>{body}</tbody></table></div>", unsafe_allow_html=True)


def acc_label(a: Account) -> str:
    return f"{a.display_name or a.fb_uid} ({a.fb_uid[-6:]})"


def log_action(action: str, target=None, detail=None, db=None) -> None:
    """Plan R13: ghi 1 dòng nhật ký thao tác. Có `db` thì ghi + commit trong phiên đó, không thì mở phiên riêng.
    Thao tác chính đã xong rồi -> nhật ký lỗi (vd quên chạy migrate) chỉ cảnh báo, không làm hỏng trang."""
    try:
        if db is not None:
            audit.record(db, "dashboard", action, target, detail)
            db.commit()
        else:
            with SessionLocal() as s:
                audit.record(s, "dashboard", action, target, detail)
                s.commit()
    except Exception as e:
        if db is not None:
            db.rollback()
        logger.warning(f"Không ghi được nhật ký thao tác {action}: {redact(e)}")
        st.warning("Không ghi được nhật ký thao tác — đã chạy `python scripts/migrate_admin_actions.py` chưa?")


def share_detail(db, created, extra: str = "") -> str:
    """Chi tiết nhật ký cho 1 lần bấm Share: số share + từng cặp acc → group."""
    pairs = []
    for sh in created:
        a, g = db.get(Account, sh.account_id), db.get(Group, sh.group_id)
        pairs.append(f"#{sh.account_id} {a.display_name if a else ''} → {g.name if g else '#' + str(sh.group_id)}")
    return f"{len(created)} share" + (f" · {extra}" if extra else "") + (": " + "; ".join(pairs) if pairs else "")


def post_snippet(p: Post, n: int = 80) -> str:
    return (p.content or p.url or "").replace("\n", " ").strip()[:n]


def bucket_of(status: str) -> str:
    for key, (_, _, sts) in CARDS.items():
        if sts and status in sts:
            return key
    return "skipped" if status in SKIPPED else "failed"


def count_buckets(statuses) -> dict:
    out = {k: 0 for k in FILTERS}
    for s in statuses:
        out[bucket_of(s)] += 1
        out["all"] += 1
    return out


def check_password() -> None:
    if not settings.DASHBOARD_PASSWORD or st.session_state.get("auth"):
        return
    st.title("✈️ HeyDay Share Tool")
    pw = st.text_input("Mật khẩu", type="password")
    if pw:
        if pw == settings.DASHBOARD_PASSWORD:
            st.session_state["auth"] = True
            log_action("login")
            st.rerun()
        else:
            log_action("login_failed")              # không bao giờ ghi chữ đã gõ
            st.error("Sai mật khẩu")
    st.stop()


def recent_posts(db) -> list[Post]:
    """Mới nhất lên đầu theo giờ đăng trên Page; bài thêm tay (không có giờ đăng) dùng giờ phát hiện."""
    newest = func.coalesce(Post.published_at, Post.detected_at)
    return (db.query(Post).filter(Post.source != "group_post")   # bài trong group chỉ để comment, không share
            .order_by(newest.desc(), Post.id.desc()).limit(60).all())


def shares_table(db, shares: list[Share], show_post: bool = True) -> None:
    """Bảng share dùng chung: thẻ số, tab Kết quả, xem 1 bài."""
    if not shares:
        st.markdown('<div class="muted">Không có share nào.</div>', unsafe_allow_html=True)
        return
    accs = {a.id: a for a in db.query(Account).filter(Account.id.in_({s.account_id for s in shares}))}
    groups = {g.id: g for g in db.query(Group).filter(Group.id.in_({s.group_id for s in shares}))}
    posts = {p.id: p for p in db.query(Post).filter(Post.id.in_({s.post_id for s in shares}))}
    rows = []
    for s in shares:
        if s.status in POSTED:
            lk = link(s.share_url, "Xem bài")
        elif s.status in WAITING:
            lk = '<span class="muted small">chưa công khai</span>'
        else:
            lk = ""
        when = vn(s.shared_at) or (f"lịch {vn(s.scheduled_at)}" if s.status in BUSY else "")
        row = [
            share_pill(s.status), esc(accs[s.account_id].display_name), esc(groups[s.group_id].name),
            esc(when), lk,
        ]
        if show_post:
            p = posts[s.post_id]
            row.insert(1, f"<b>#{p.id}</b> <span class='small'>{esc(post_snippet(p, 45))}</span>")
        rows.append(row)
    headers = ["Trạng thái", "Acc", "Group", "Thời gian", "Link"]
    if show_post:
        headers.insert(1, "Bài")
    table(headers, rows)


def shares_by_filter(db, key: str, limit: int = 200) -> list[Share]:
    q = db.query(Share)
    if key == "skipped":
        q = q.filter(Share.status.in_(SKIPPED))
    elif key == "failed":
        known = POSTED + WAITING + BUSY + SKIPPED
        q = q.filter(~Share.status.in_(known))
    elif key != "all":
        q = q.filter(Share.status.in_(CARDS[key][2]))
    return q.order_by(func.coalesce(Share.shared_at, Share.scheduled_at).desc().nullslast(),
                      Share.id.desc()).limit(limit).all()


# ---------------------------------------------------------------- đầu trang + thẻ số
def header():
    with SessionLocal() as db:
        counts = count_buckets(s for (s,) in db.query(Share.status).all())
        n_new = db.query(Post).filter(Post.status == "new").count()
        n_acc = db.query(Account).filter(Account.status == "active").count()

    left, right = st.columns([3.2, 1])
    with left:
        auto = "BẬT — tool tự chia bài mới" if settings.AUTO_DISPATCH else "TẮT — bạn tự bấm Share"
        st.markdown('<div class="hd-title">✈️ HeyDay Share Tool</div>'
                    f'<div class="hd-sub">Tự động: <b>{auto}</b> · {n_acc} acc đang dùng · '
                    f'{n_new} bài mới chưa share</div>', unsafe_allow_html=True)
    with right:
        if st.toggle("Tự làm mới (15 giây)", key="auto_refresh_on"):
            from streamlit_autorefresh import st_autorefresh
            st_autorefresh(interval=15000, key="auto_refresh")
        st.button("🔄 Làm mới", use_container_width=True, key="refresh_now")

    st.write("")
    sel = st.session_state.get("card")
    cols = st.columns(4)
    for col, (key, (label, _, _)) in zip(cols, CARDS.items()):
        with col, st.container(key=f"card_{key}"):
            mark = "  ▾" if sel == key else ""
            if st.button(f"{counts[key]}\n{label}{mark}", key=f"btn_{key}", use_container_width=True):
                st.session_state["card"] = None if sel == key else key
                st.rerun()
    if sel:
        bg, bd, fg = COLORS[CARDS[sel][1]]
        st.markdown(f"<style>.st-key-card_{sel} button {{ box-shadow: 0 0 0 3px {fg}; }}</style>",
                    unsafe_allow_html=True)
        with st.container(border=True):
            c1, c2 = st.columns([5, 1])
            c1.markdown(f'<div class="sec">{esc(CARDS[sel][0])} ({counts[sel]})</div>', unsafe_allow_html=True)
            if c2.button("✕ Đóng", use_container_width=True, key="close_card"):
                st.session_state["card"] = None
                st.rerun()
            with SessionLocal() as db:
                shares_table(db, shares_by_filter(db, sel))
    else:
        st.markdown('<div class="hint" style="margin-top:6px">👆 Bấm vào một ô số để xem danh sách share.</div>',
                    unsafe_allow_html=True)


# ---------------------------------------------------------------- tab 1: Bài viết
def post_result_cell(statuses: list[str], post_status: str) -> str:
    if not statuses:
        return pill("Mới — chưa share", "blue") if post_status == "new" else '<span class="muted">Chưa share</span>'
    c = count_buckets(statuses)
    chips = []
    if c["posted"]:
        chips.append(pill(f"{c['posted']} đã đăng", "green"))
    if c["waiting"]:
        chips.append(pill(f"{c['waiting']} chờ duyệt", "yellow"))
    if c["busy"]:
        chips.append(pill(f"{c['busy']} đang chờ share", "blue"))
    if c["failed"]:
        chips.append(pill(f"{c['failed']} từ chối / lỗi", "red"))
    if c["skipped"]:
        chips.append(pill(f"{c['skipped']} bỏ qua", "grey"))
    return "".join(chips)


def tab_posts():
    c1, c2 = st.columns([1, 2], gap="large")
    with c1:
        if st.button("📥 Kéo bài mới từ Page HeyDay", use_container_width=True, type="primary"):
            from app.scheduler.jobs import check_page_heyday_once   # import muộn: kéo theo apscheduler
            with st.spinner("Đang hỏi Facebook Graph API..."):
                res = asyncio.run(check_page_heyday_once())
            if res.get("error"):
                log_action("pull_posts", None, f"lỗi: {res['error']}")
                st.error(f"Lỗi: {redact(res['error'])} (kiểm tra FB_PAGE_ID / FB_PAGE_ACCESS_TOKEN trong .env)")
            else:
                log_action("pull_posts", None, f"{res['new']} bài mới, {res['existing']} bài đã có")
                st.success(f"{res['new']} bài mới, {res['existing']} bài đã có")
    with c2, st.expander("➕ Thêm bài bằng link (thủ công)"):
        u1, u2 = st.columns([4, 1])
        url = u1.text_input("Link bài", key="manual_url", placeholder="https://www.facebook.com/...",
                            label_visibility="collapsed")
        if u2.button("Thêm", use_container_width=True) and url.strip():
            with SessionLocal() as db:
                u = url.strip()
                if db.query(Post).filter(Post.url == u).first():
                    st.warning("Bài này đã có")
                else:
                    p = Post(source="manual", fb_post_id=hashlib.md5(u.encode()).hexdigest()[:16], url=u, status="new")
                    db.add(p)
                    db.flush()
                    audit.record(db, "dashboard", "add_post", f"bài #{p.id}", u)
                    db.commit()
                    st.success("Đã thêm")
                    st.rerun()

    with SessionLocal() as db:
        posts = recent_posts(db)
        if not posts:
            st.info("Chưa có bài nào. Bấm 'Kéo bài mới từ Page HeyDay'.")
            return
        by_post: dict[int, list[str]] = {}
        for pid, s in db.query(Share.post_id, Share.status).filter(Share.post_id.in_([p.id for p in posts])):
            by_post.setdefault(pid, []).append(s)

        with st.container(border=True):
            section("Bài viết từ Page", "Mới nhất ở trên. Cột <b>Kết quả</b> cho biết bài đã được share vào bao nhiêu group.")
            table(["Bài", "Đăng lúc", "Nội dung", "Kết quả", ""], [[
                f"<b>#{p.id}</b>", esc(vn(p.published_at or p.detected_at)),
                esc(post_snippet(p)) or '<span class="muted">(không có nội dung)</span>',
                post_result_cell(by_post.get(p.id, []), p.status),
                link(p.url, "Mở bài"),
            ] for p in posts])

        with st.container(border=True):
            section("Xem & share một bài",
                    "Chọn bài để xem đã share vào những group nào, rồi share thêm bên dưới.")
            labels = {p.id: f"#{p.id} · {post_snippet(p, 70)}" for p in posts}
            pid = st.selectbox("Bài", list(labels), format_func=labels.get, key="share_post")
            post = db.get(Post, pid)
            shares = db.query(Share).filter(Share.post_id == pid).order_by(Share.id).all()
            if shares:
                shares_table(db, shares, show_post=False)
            else:
                st.markdown('<div class="muted">Bài này chưa share vào group nào.</div>', unsafe_allow_html=True)
            st.write("")
            share_panel(db, post)


KEYWORD_SUGGESTIONS = ["vé máy bay", "du học", "canada", "úc", "mỹ", "châu âu", "nhật", "hàn quốc",
                       "định cư", "du lịch", "việt kiều", "săn vé"]


def share_panel(db, post: Post):
    mode = st.radio("Cách share", ["auto", "manual"], horizontal=True, key=f"mode_{post.id}",
                    format_func={"auto": "🤖 Tự động — tool tự chọn acc và group",
                                 "manual": "✋ Tự chọn — bạn chọn acc và group"}.get)
    if mode == "auto":
        share_auto(db, post)
    else:
        share_manual(db, post)


def share_auto(db, post: Post):
    # gợi ý từ khóa: chỉ hiện từ khóa có group, kèm số group dùng được ngay cho bài này
    usable_by_kw, total_by_kw = {}, {}
    for kw in KEYWORD_SUGGESTIONS:
        total = db.query(Group).filter(Group.name.ilike(f"%{kw}%")).count()
        if total:
            total_by_kw[kw] = total
            usable_by_kw[kw] = len(select_groups(db, post, 500, [kw]))
    db.rollback()
    opts = sorted(total_by_kw, key=lambda k: (-usable_by_kw[k], k))
    c1, c2 = st.columns([3, 1])
    with c1:
        picked = st.pills("Chủ đề group (bấm để chọn, chọn được nhiều)", opts, selection_mode="multi",
                          default=[k for k in opts if k == "vé máy bay"], key=f"kw_{post.id}",
                          format_func=lambda k: f"{k} · {usable_by_kw[k]}/{total_by_kw[k]}")
        extra = st.text_input("Từ khóa khác (không bắt buộc)", key=f"kwx_{post.id}", placeholder="vd: toronto")
        st.markdown('<div class="hint">Số <b>a/b</b>: a group dùng được ngay / b group có chữ đó.</div>',
                    unsafe_allow_html=True)
    n = c2.number_input("Số group", 1, 30, value=settings.N_GROUPS_PER_POST, key=f"n_{post.id}")
    keywords = list(picked or []) + [k.strip() for k in extra.split(",") if k.strip()]
    if not keywords:
        st.info("Chọn ít nhất 1 chủ đề group.")
        return

    groups = select_groups(db, post, int(n), keywords)
    accs = select_accounts(db, post, len(groups) + 50)
    pairs = pair_accounts(db, groups, accs)      # cùng cách ghép với lúc share thật (group candidate cần acc còn suất xin vào)
    db.rollback()                      # select_accounts có thể reset bộ đếm ngày trong bộ nhớ -> không ghi
    if not groups:
        st.warning("Không có group nào dùng được với chủ đề này ngay lúc này (đang nghỉ, đã share bài này, "
                   "hoặc từng từ chối). Thử chủ đề khác, hoặc chuyển sang ✋ Tự chọn để xem lý do từng group.")
        return
    if not accs:
        st.warning("Không có acc nào dùng được lúc này (đang nghỉ hoặc đã đủ lượt hôm nay). "
                   "Chuyển sang ✋ Tự chọn để xem acc nào rảnh lúc mấy giờ.")
        return
    if not pairs:
        st.warning("Không ghép được acc nào: các group còn lại đều phải xin vào mà acc đã hết suất xin vào hôm nay.")
        return
    st.markdown(f"**Tool sẽ share vào {len(pairs)} group:**")
    preview_pairs(pairs)
    if len(groups) > len(pairs):
        st.caption(f"Có {len(groups)} group dùng được nhưng chỉ ghép được {len(pairs)} acc phù hợp "
                   f"(acc rảnh / còn suất xin vào group mới) → share {len(pairs)} group.")
    if st.button(f"🚀 Share vào {len(pairs)} group", type="primary", key=f"go_auto_{post.id}"):
        created = dispatch_post(db, post, int(n), group_like=keywords)
        log_action("share_auto", f"bài #{post.id}", share_detail(db, created, "chủ đề: " + ", ".join(keywords)), db=db)
        done_message(created)


def share_manual(db, post: Post):
    groups = db.query(Group).filter(Group.status != "disabled").order_by(Group.name).all()
    g_reason = {g.id: group_block_reason(db, post, g) for g in groups}
    g_ok = [g for g in groups if g_reason[g.id] is None]
    g_by_id = {g.id: g for g in groups}

    accs = db.query(Account).order_by(Account.id).all()
    a_reason = {a.id: account_block_reason(db, post, a) for a in accs}
    a_ok = [a for a in accs if a_reason[a.id] is None]
    a_by_id = {a.id: a for a in accs}

    def g_label(gid):
        g = g_by_id[gid]
        return f"✅ {g.name}" if g.status == "active" else f"🚪 {g.name} (chưa vào — tool sẽ xin vào trước)"

    c1, c2 = st.columns(2, gap="large")
    with c1:
        g_sel = st.multiselect(f"Group ({len(g_ok)} chọn được) — gõ để tìm", [g.id for g in g_ok],
                               format_func=g_label, key=f"mg_{post.id}", placeholder="Gõ tên group…")
        blocked = [g for g in groups if g_reason[g.id]]
        with st.expander(f"Group không chọn được ({len(blocked)}) — xem lý do"):
            kw = st.text_input("Lọc", key=f"mgf_{post.id}", placeholder="vd: vé máy bay", label_visibility="collapsed")
            rows = [[esc(g.name), f'<span class="muted">{esc(g_reason[g.id])}</span>'] for g in blocked
                    if not kw.strip() or kw.strip().lower() in (g.name or "").lower()]
            if rows:
                table(["Group", "Lý do"], rows)
            else:
                st.caption("Không có.")
        add_group_box()
    with c2:
        a_sel = st.multiselect(f"Acc ({len(a_ok)} chọn được)", [a.id for a in a_ok],
                               format_func=lambda i: f"✅ {acc_label(a_by_id[i])}", key=f"ma_{post.id}",
                               placeholder="Chọn acc…")
        blocked_a = [a for a in accs if a_reason[a.id]]
        with st.expander(f"Acc không chọn được ({len(blocked_a)}) — xem lý do"):
            table(["Acc", "Lý do"], [[esc(acc_label(a)), f'<span class="muted">{esc(a_reason[a.id])}</span>']
                                     for a in blocked_a])
        st.markdown('<div class="hint">Mỗi acc share 1 group. Acc thứ 1 ghép với group thứ 1, acc thứ 2 với group thứ 2…</div>',
                    unsafe_allow_html=True)

    if not g_sel or not a_sel:
        st.info("Chọn ít nhất 1 group và 1 acc.")
        return
    pairs = [(g_by_id[g], a_by_id[a]) for g, a in zip(g_sel, a_sel)]
    st.markdown(f"**Sẽ share vào {len(pairs)} group:**")
    preview_pairs(pairs)
    if len(g_sel) > len(a_sel):
        st.warning(f"Bạn chọn {len(g_sel)} group nhưng chỉ {len(a_sel)} acc → chỉ share {len(pairs)} group đầu. "
                   "Chọn thêm acc nếu muốn share hết.")
    elif len(a_sel) > len(g_sel):
        st.caption(f"Thừa {len(a_sel) - len(g_sel)} acc — không dùng.")
    if st.button(f"🚀 Share vào {len(pairs)} group", type="primary", key=f"go_manual_{post.id}"):
        # kiểm tra lại ngay lúc bấm (trạng thái có thể đã đổi)
        bad = [f"{g.name}: {group_block_reason(db, post, g)}" for g, _ in pairs if group_block_reason(db, post, g)]
        bad += [f"{a.display_name}: {account_block_reason(db, post, a)}" for _, a in pairs if account_block_reason(db, post, a)]
        if bad:
            st.error("Không share được vì vừa có thay đổi:\n- " + "\n- ".join(bad))
            return
        created = dispatch_pairs(db, post, pairs)
        log_action("share_manual", f"bài #{post.id}", share_detail(db, created), db=db)
        for k in (f"mg_{post.id}", f"ma_{post.id}"):
            st.session_state.pop(k, None)
        done_message(created)


def preview_pairs(pairs) -> None:
    table(["Acc", "Group", "Ghi chú"], [[
        esc(a.display_name), esc(g.name),
        " ".join(x for x in [
            pill("chưa vào — sẽ xin vào trước", "blue") if g.status != "active" else "",
            pill("group duyệt bài", "yellow") if g.requires_approval else "",
        ] if x) or '<span class="muted">—</span>',
    ] for g, a in pairs])


def done_message(created) -> None:
    if created:
        st.success(f"Đã xếp lịch {len(created)} share (cách nhau khoảng {settings.SHARE_DELAY_MINUTES} phút). "
                   "Tool sẽ tự share lần lượt — bấm 'Làm mới' để xem tiến độ.")
    else:
        st.warning("Không xếp được share nào.")


def parse_group_url(url: str) -> str | None:
    m = re.search(r"facebook\.com/groups/([^/?#]+)", url.strip())
    return m.group(1) if m else None


def add_group_box() -> None:
    with st.expander("➕ Thêm group mới (chưa có trong danh sách)"):
        url = st.text_input("Link group", key="new_grp_url", placeholder="https://www.facebook.com/groups/...")
        name = st.text_input("Tên group (đúng như trên Facebook)", key="new_grp_name",
                             help="Tool tìm group theo tên trong hộp chia sẻ của Facebook, nên tên phải đúng.")
        if st.button("Thêm group", key="new_grp_btn"):
            gid = parse_group_url(url)
            if not gid or not name.strip():
                st.error("Cần link dạng facebook.com/groups/... và tên group.")
                return
            with SessionLocal() as db:
                if db.query(Group).filter(Group.fb_group_id == gid).first():
                    st.warning("Group này đã có trong danh sách.")
                    return
                g = Group(fb_group_id=gid, name=name.strip(), url=f"https://www.facebook.com/groups/{gid}",
                          status="candidate", join_status="not_joined")
                db.add(g)
                db.flush()
                audit.record(db, "dashboard", "add_group", f"group #{g.id} {g.name}", g.url)
                db.commit()
            st.success("Đã thêm. Group hiện trong danh sách với dấu 🚪 (tool sẽ xin vào trước khi share).")
            st.rerun()


# ---------------------------------------------------------------- tab 2: Kết quả share
VERIFY_STATE = {"requested": "Đã gửi, chờ worker nhận", "running": "Đang kiểm tra trên Facebook…", "done": "Xong"}


def stale_note(req: dict | None) -> str:
    """Plan 5.3: yêu cầu còn ghi 'đang chờ/đang chạy' nhưng đã treo quá 30 phút (worker bị tắt) -> báo bấm lại."""
    if req and req.get("status") in ("requested", "running") and not request_busy(req):
        return " — treo quá 30 phút (worker bị tắt?), bấm để gửi lại"
    return ""


def tab_results():
    with SessionLocal() as db:
        counts = count_buckets(s for (s,) in db.query(Share.status).all())
        with st.container(border=True):
            section("Tất cả share", "Mới nhất ở trên. Di chuột vào nhãn trạng thái để xem giải thích.")
            opts = list(FILTERS)
            key = st.segmented_control("Lọc", opts, format_func=lambda k: f"{FILTERS[k]} ({counts[k]})",
                                       default="all", key="result_filter", label_visibility="collapsed")
            shares_table(db, shares_by_filter(db, key or "all"))

        share_verify_box(db)


def share_verify_box(db) -> None:
    """Kiểm tra lại share đang chờ duyệt của 1 bài (gửi yêu cầu cho verify_worker)."""
    with st.container(border=True):
        section("Kiểm tra lại bài chờ duyệt",
                "Tool mở lại từng group bằng đúng acc đã share để xem admin đã duyệt, từ chối hay gỡ bài "
                "(chỉ đọc, không đăng gì). Nên kiểm tra sau vài giờ hoặc 1 ngày.")
        rows = (db.query(Share.post_id, func.count(Share.id))
                .filter(Share.status.in_(("pending_approval", "shared_unconfirmed", "shared_no_link")))
                .group_by(Share.post_id).all())
        if not rows:
            st.markdown('<div class="muted">Không có bài nào đang chờ duyệt.</div>', unsafe_allow_html=True)
            return
        n_by_post = dict(rows)
        posts = {p.id: p for p in db.query(Post).filter(Post.id.in_(n_by_post))}
        pid = st.selectbox("Bài", sorted(n_by_post, reverse=True), key="verify_post",
                           format_func=lambda i: f"#{i} · {n_by_post[i]} share chờ duyệt · {post_snippet(posts[i], 55)}")
        req = get_request(db, pid)
        busy = request_busy(req)                     # plan 5.3: treo quá 30 phút thì mở lại nút (như nút comment)
        c1, c2 = st.columns([1, 2])
        if c1.button("🔎 Kiểm tra bài này", disabled=busy, type="primary", use_container_width=True):
            request_verify(db, pid)
            log_action("verify_shares", f"bài #{pid}", f"{n_by_post[pid]} share chờ duyệt", db=db)
            st.rerun()
        if req:
            txt = VERIFY_STATE.get(req.get("status"), req.get("status"))
            if req.get("counts"):
                txt += " — " + ", ".join(f"{n} {SHARE_STATUS.get(k, (k,))[0].lower() if k != 'posted' else 'đã đăng'}"
                                         for k, n in req["counts"].items())
            if req.get("error"):
                txt += f" — lỗi: {req['error']}"
            txt += stale_note(req)
            c2.markdown(f'<div class="hint" style="padding-top:8px">Lần gần nhất: <b>{esc(txt)}</b></div>',
                        unsafe_allow_html=True)


# ---------------------------------------------------------------- tab 3: Bình luận
def comment_pill(c: Comment) -> str:
    text, color, why = COMMENT_STATUS.get(c.status or "", (f"Lỗi ({c.status})", "red", "lỗi kỹ thuật khi comment"))
    return f'<span class="pill {color}" title="{esc(why)}">{esc(text)}</span>'


def comment_bucket(c: Comment) -> str:
    if report.tag_state(c) == "failed":     # comment của Page không tag là cố ý, không tính (plan 5.2a)
        return "notag"
    for key, (_, sts) in COMMENT_FILTERS.items():
        if sts and c.status in sts:
            return key
    return "failed"


def comments_table(db, comments: list[Comment]) -> None:
    if not comments:
        st.markdown('<div class="muted">Không có comment nào.</div>', unsafe_allow_html=True)
        return
    accs = {a.id: a for a in db.query(Account).filter(Account.id.in_({c.account_id for c in comments if c.account_id}))}
    posts = {p.id: p for p in db.query(Post).filter(Post.id.in_({c.post_id for c in comments}))}
    rows = []
    for c in comments:
        p = posts.get(c.post_id)
        where = pill("Page", "blue") if p and p.source == "heyday_page" else pill("Group", "grey")
        who = "<b>Page</b> <span class='muted small'>(API)</span>" if c.account_id is None else \
            f"{esc(accs[c.account_id].display_name if c.account_id in accs else c.account_id)} <span class='muted small'>(trình duyệt)</span>"
        full = render_for_display(c.content or "")
        short = full if len(full) <= 110 else full[:107] + "…"
        tag = {"ok": pill("✓ có tag", "green"), "failed": pill("✗ không tag", "red"),
               "not_needed": '<span class="muted" title="Page không tự tag mình">không cần tag</span>'
               }.get(report.tag_state(c), '<span class="muted">—</span>')
        when = vn(c.posted_at) or (f"lịch {vn(c.scheduled_at)}" if c.status in ("pending", "running") else "")
        note = c.error_message or ""
        rows.append([
            f'<span title="{esc(note)}">{comment_pill(c)}</span>',
            f"{where} <b>#{c.post_id}</b>" + (f" <a href=\"{esc(p.url)}\" target=\"_blank\">↗</a>" if p else ""),
            who, f'<span class="small" title="{esc(full)}">{esc(short)}</span>', tag, esc(when),
            link(c.comment_url, "Xem comment") if c.status in ("posted", "hidden", "not_visible") else "",
        ])
    table(["Trạng thái", "Bài", "Người đăng", "Nội dung", "Tag @Page", "Thời gian", "Link"], rows)


def tab_comments():
    from app.strategies.comment_verify import VERIFIABLE, VIEWER_VERIFIABLE, verify_comment   # import muộn: kéo theo httpx/Graph
    s = settings
    with SessionLocal() as db:
        all_c = db.query(Comment).order_by(func.coalesce(Comment.posted_at, Comment.scheduled_at).desc().nullslast(),
                                           Comment.id.desc()).limit(300).all()
        counts = {k: 0 for k in COMMENT_FILTERS}
        for c in all_c:
            counts[comment_bucket(c)] += 1
            counts["all"] += 1
        auto = "BẬT" if s.AUTO_COMMENT else "TẮT"
        with st.container(border=True):
            section("Tất cả comment",
                    f"Tự comment bài mới: <b>{auto}</b> (AUTO_COMMENT) · bài Page: 1 comment của Page qua API + "
                    f"{max(s.N_COMMENTS_PER_POST - 1, 0)} của acc · bài trong group: {s.N_COMMENTS_PER_GROUP_POST} của acc. "
                    "Di chuột vào nhãn trạng thái để xem ghi chú, vào nội dung để xem đủ câu.")
            key = st.segmented_control("Lọc comment", list(COMMENT_FILTERS),
                                       format_func=lambda k: f"{COMMENT_FILTERS[k][0]} ({counts[k]})",
                                       default="all", key="comment_filter", label_visibility="collapsed")
            key = key or "all"
            comments_table(db, [c for c in all_c if key == "all" or comment_bucket(c) == key])

        with st.container(border=True):
            section("Kiểm tra lại comment trên bài Page",
                    "Hỏi Facebook (Graph API, chỉ đọc) xem từng comment đã đăng còn hiện không, có bị ẩn hay bị xoá, "
                    "tag @Page còn đúng không. Comment do <b>acc</b> đăng: Graph API có thể không đọc được "
                    "(báo 'không xác định' — mở link xem tay). Comment trong group chưa kiểm tra được bằng cách này.")
            page_ids = {p.id for p in db.query(Post.id).filter(Post.source == "heyday_page")}
            todo = [c for c in all_c if c.status in VERIFIABLE and c.post_id in page_ids]
            n_group = sum(1 for c in all_c if c.status in VERIFIABLE and c.post_id not in page_ids)
            st.caption(f"{len(todo)} comment trên bài Page có thể kiểm tra"
                       + (f" · {n_group} comment trong group (bỏ qua)" if n_group else ""))
            if st.button(f"🔎 Kiểm tra {len(todo)} comment", type="primary", disabled=not todo, key="verify_comments"):
                res: dict[str, int] = {}
                with st.spinner("Đang hỏi Facebook Graph API..."):
                    for c in todo:
                        verdict, _ = verify_comment(db, c)
                        res[verdict] = res.get(verdict, 0) + 1
                    db.commit()
                names = {"visible": "đang hiện", "hidden": "bị ẩn", "deleted": "đã mất", "error": "lỗi khi hỏi",
                         "unsupported": "không kiểm tra được", "skipped": "bỏ qua",
                         "unknown": "không xác định (Graph không đọc được comment của acc)"}
                msg = ", ".join(f"{n} {names.get(k, k)}" for k, n in res.items())
                log_action("verify_comments_api", f"{len(todo)} comment", msg, db=db)
                (st.warning if res.get("hidden") or res.get("deleted") or res.get("error") else st.success)(
                    f"Đã kiểm tra: {msg}. Bấm 'Làm mới' để thấy trạng thái mới trong bảng.")

        viewer_verify_section(db, VIEWER_VERIFIABLE)


VIEWER_VERDICT = {"visible": "còn hiện", "not_visible": "người khác không thấy", "unknown": "chưa xác định",
                  "post_unavailable": "acc xem không xem được bài", "checkpoint": "acc xem bị chặn",
                  "logged_out": "acc xem bị đăng xuất"}


def viewer_verify_section(db, statuses) -> None:
    with st.container(border=True):
        section("Kiểm tra bằng acc khác",
                "Tool đăng nhập <b>1 acc khác</b> (không phải người đăng; bài group thì acc đã vào group) và mở link "
                "từng comment do acc đăng — chỉ đọc, không bấm gì. Thấy comment → còn hiện + kiểm tra tag; không thấy "
                "→ 'Người khác không thấy' (bị ẩn hoặc đã xoá). Dùng được cho cả bài Page và bài trong group. "
                "Đây là đăng nhập Facebook thật; cần verify worker đang chạy (run_all). "
                "Yêu cầu treo quá 30 phút (worker bị tắt giữa chừng) thì gửi lại được.")
        rows = (db.query(Comment.post_id, func.count(Comment.id))
                .filter(Comment.strategy != "api", Comment.status.in_(statuses), Comment.comment_url.isnot(None))
                .group_by(Comment.post_id).all())
        if not rows:
            st.markdown('<div class="muted">Không có comment nào của acc cần kiểm tra.</div>', unsafe_allow_html=True)
            return
        n_by_post = dict(rows)
        posts = {p.id: p for p in db.query(Post).filter(Post.id.in_(n_by_post))}
        pid = st.selectbox("Bài", sorted(n_by_post, reverse=True), key="viewer_verify_post",
                           format_func=lambda i: f"#{i} · {'Page' if posts[i].source == 'heyday_page' else 'Group'} · "
                                                 f"{n_by_post[i]} comment của acc · {post_snippet(posts[i], 50)}")
        req = get_comment_request(db, pid)
        c1, c2 = st.columns([1, 2])
        if c1.button("🔎 Kiểm tra bằng acc khác", disabled=request_busy(req), type="primary",
                     use_container_width=True, key="viewer_verify_btn"):
            request_comment_verify(db, pid)
            log_action("verify_comments_viewer", f"bài #{pid}", f"{n_by_post[pid]} comment của acc", db=db)
            st.rerun()
        if req:
            txt = VERIFY_STATE.get(req.get("status"), req.get("status"))
            if req.get("counts"):
                txt += " — " + ", ".join(f"{n} {VIEWER_VERDICT.get(k, k)}" for k, n in req["counts"].items())
            if req.get("note"):
                txt += f" · {req['note']}"
            if req.get("error"):
                txt += f" — lỗi: {req['error']}"
            txt += stale_note(req)
            c2.markdown(f'<div class="hint" style="padding-top:8px">Lần gần nhất: <b>{esc(txt)}</b></div>',
                        unsafe_allow_html=True)


# ---------------------------------------------------------------- tab 4: Báo cáo
def tab_report():
    from datetime import datetime as _dt
    today = _dt.now(VN).date()
    daily_report_section(today)
    weekly_report_section(today)
    audit_section(today)


def daily_report_section(today) -> None:
    with st.container(border=True):
        section("Báo cáo share + comment",
                "Chọn 1 ngày hoặc 1 khoảng ngày (giờ Việt Nam) rồi tải file CSV — mở được bằng Excel / Google Sheets. "
                "Share tính theo lúc share (share lỗi: lúc worker chạy), comment theo lúc đăng. "
                "File không chứa cookie, proxy hay mật khẩu.")
        picked = st.date_input("Ngày", value=(today, today), max_value=today, format="DD/MM/YYYY", key="report_days")
        days = [d for d in (picked if isinstance(picked, (tuple, list)) else (picked,)) if d]
        if not days:
            st.info("Chọn ngày để xem báo cáo.")
            return
        d0, d1 = days[0], days[-1]
        lo, hi = report.day_range(d0, d1)
        tag = d0.strftime("%Y%m%d") + ("" if d1 == d0 else "-" + d1.strftime("%Y%m%d"))
        label = d0.strftime("%d/%m/%Y") + ("" if d1 == d0 else " – " + d1.strftime("%d/%m/%Y"))

        with SessionLocal() as db:
            shares = report.query_shares(db, lo, hi)
            comments = report.query_comments(db, lo, hi)
            s_rows = report.share_rows(db, shares, {k: v[0] for k, v in SHARE_STATUS.items()})
            c_rows = report.comment_rows(db, comments, {k: v[0] for k, v in COMMENT_STATUS.items()})

        sc = count_buckets(s.status for s in shares)
        cc = {k: 0 for k in COMMENT_FILTERS}
        for c in comments:
            cc[comment_bucket(c)] += 1
        n_tag = sum(1 for c in comments if c.status in ("posted", "hidden") and c.tag_succeeded)
        st.markdown(f"**Share {label}:** {len(shares)} · đã đăng {sc['posted']} · chờ duyệt {sc['waiting']} · "
                    f"lỗi / từ chối {sc['failed']} · đang chờ {sc['busy']} · bỏ qua {sc['skipped']}")
        st.markdown(f"**Comment {label}:** {len(comments)} · đã đăng {cc['posted'] + cc['notag']} "
                    f"(có tag {n_tag}) · bị ẩn / mất {cc['hidden']} · lỗi / bỏ qua {cc['failed']} · đang chờ {cc['busy']}")

        b1, b2 = st.columns(2)
        b1.download_button(f"📥 Tải CSV share ({len(s_rows)} dòng)",
                           report.to_csv(s_rows, report.SHARE_COLUMNS), file_name=f"share_{tag}.csv",
                           mime="text/csv", use_container_width=True, key="dl_share")
        b2.download_button(f"📥 Tải CSV comment ({len(c_rows)} dòng)",
                           report.to_csv(c_rows, report.COMMENT_COLUMNS), file_name=f"comment_{tag}.csv",
                           mime="text/csv", use_container_width=True, key="dl_comment")
        if s_rows:
            with st.expander(f"Xem trước share ({len(s_rows)})"):
                st.dataframe(pd.DataFrame(s_rows), hide_index=True, use_container_width=True)
        if c_rows:
            with st.expander(f"Xem trước comment ({len(c_rows)})"):
                st.dataframe(pd.DataFrame(c_rows), hide_index=True, use_container_width=True)


def weekly_report_section(today) -> None:
    """Plan T5: so từng tuần để biết các thay đổi chống checkpoint có lợi thật không."""
    with st.container(border=True):
        section("Báo cáo tuần",
                f"{WEEKS} tuần gần nhất (thứ Hai – Chủ nhật, giờ Việt Nam). <b>Acc bị checkpoint / khoá</b> = acc đang "
                "checkpoint/banned, đổi trạng thái trong tuần đó (mốc trước khi có cột này là ước tính). "
                "<b>Comment acc</b> không tính comment của Page qua API. Tuần này chưa hết nên số còn tăng.")
        with SessionLocal() as db:
            rows = report.weekly_rows(db, WEEKS, today)
        st.dataframe(pd.DataFrame(rows, columns=report.WEEK_COLUMNS), hide_index=True, use_container_width=True)
        st.download_button("📥 Tải CSV báo cáo tuần", report.to_csv(rows, report.WEEK_COLUMNS),
                           file_name=f"bao_cao_tuan_{today:%Y%m%d}.csv", mime="text/csv", key="dl_week")


def audit_section(today) -> None:
    """Plan R13: nhật ký thao tác quản trị theo ngày + CSV."""
    with st.container(border=True):
        section("Nhật ký thao tác quản trị",
                "Mọi thao tác ghi DB trên dashboard (share, sửa acc/group, đổi proxy, nhập acc, bấm kiểm tra, kéo bài, "
                "đăng nhập) và script chạy với --apply. Giờ Việt Nam, mới nhất ở trên. Dashboard dùng chung 1 mật khẩu "
                "nên chỉ biết <b>làm gì, lúc nào, ở máy nào</b> — không biết người nào.")
        picked = st.date_input("Ngày", value=(today, today), max_value=today, format="DD/MM/YYYY", key="audit_days")
        days = [d for d in (picked if isinstance(picked, (tuple, list)) else (picked,)) if d]
        if not days:
            st.info("Chọn ngày để xem nhật ký.")
            return
        d0, d1 = days[0], days[-1]
        lo, hi = report.day_range(d0, d1)
        with SessionLocal() as db:
            rows = audit.rows(audit.query(db, lo, hi))
        if not rows:
            st.markdown('<div class="muted">Không có thao tác nào trong những ngày này.</div>', unsafe_allow_html=True)
            return
        st.dataframe(pd.DataFrame(rows, columns=audit.COLUMNS), hide_index=True, use_container_width=True)
        st.download_button(f"📥 Tải CSV nhật ký ({len(rows)} dòng)", report.to_csv(rows, audit.COLUMNS),
                           file_name=f"nhat_ky_{audit.day_tag(d0, d1)}.csv", mime="text/csv", key="dl_audit")


# ---------------------------------------------------------------- proxy của acc (plan 2.2)
PROXY_LEVEL = {"red": ("Nguy hiểm", "red"), "yellow": ("Nên để ý", "yellow"), "grey": ("Chưa rõ", "grey")}


def proxy_section(db) -> None:
    """Bảng proxy từng acc (không bao giờ hiện user/mật khẩu) + cảnh báo trùng IP / IP nước ngoài."""
    accs = db.query(Account).order_by(Account.id).all()
    warns = proxy_warnings(accs)
    n_red = sum(w["level"] == "red" for w in warns)
    section(f"Proxy của acc — {n_red} cảnh báo đỏ" if n_red else "Proxy của acc",
            "Số liệu lấy từ lần kiểm tra gần nhất. Kiểm tra lại: chạy "
            "<b>python scripts/check_proxies.py --apply</b> (gọi ipinfo.io qua proxy, không vào Facebook). "
            "Đổi proxy 1 acc: mục <b>🔁 Đổi proxy cho acc</b> bên dưới bảng.")
    if warns:
        table(["Mức", "Cảnh báo"], [[pill(*PROXY_LEVEL[w["level"]]), esc(w["text"])] for w in warns])
    else:
        st.success("Không có cảnh báo proxy.")
    rows = []
    for a in accs:
        fp = a.fingerprint_json or {}
        country = fp.get("country")
        flag = pill(country, "green" if country == "VN" else "yellow") if country else '<span class="muted">-</span>'
        checked = fp.get("proxy_checked_at")
        rows.append([f"#{a.id}", esc(a.display_name), esc(a.status), esc(proxy_label(parse_proxy(a.proxy_url))),
                     esc(fp.get("proxy_ip")), flag, esc(fp.get("timezone")),
                     esc(vn(datetime.fromisoformat(checked))) if checked else '<span class="muted">chưa</span>',
                     esc(vn(a.proxy_changed_at)) if a.proxy_changed_at else '<span class="muted">-</span>'])
    table(["Acc", "Tên", "Trạng thái", "Proxy", "IP ra ngoài", "Nước", "Múi giờ", "Kiểm tra lúc", "Đổi proxy lúc"], rows)


# ---------------------------------------------------------------- tab 5: Cài đặt
def ramp_text(s) -> str:
    """Plan T1: mô tả 3 giai đoạn của acc mới."""
    if not s.RAMP_UP:
        return "Tắt — mọi acc dùng trần đầy đủ"
    return (f"ngày 1–{s.RAMP_READ_ONLY_DAYS}: chỉ đọc · tới ngày {s.RAMP_FULL_AFTER_DAYS}: tối đa "
            f"{s.RAMP_LIGHT_MAX_SHARE} share, {s.RAMP_LIGHT_MAX_COMMENT} comment, {s.RAMP_LIGHT_MAX_JOIN} lần vào group, "
            f"{s.RAMP_LIGHT_MAX_ACTIONS} thao tác/ngày · sau đó: trần đầy đủ (tính từ ngày nhập acc)")


def tab_settings():
    with st.container(border=True):
        section("Cấu hình đang chạy",
                "Chỉ để xem. Muốn đổi: sửa file <b>.env</b> rồi tắt (Ctrl+C) và chạy lại <b>run_all.py</b>.")
        s = settings
        kw = s.AUTO_GROUP_KEYWORDS.strip() or "mọi group"
        table(["Mục", "Giá trị"], [[esc(a), f"<b>{esc(b)}</b>"] for a, b in [
            ("Tự chia bài mới (AUTO_DISPATCH)", "Bật" if s.AUTO_DISPATCH else "Tắt"),
            ("Số group mỗi bài (N_GROUPS_PER_POST)", s.N_GROUPS_PER_POST),
            ("Chỉ group có tên chứa (AUTO_GROUP_KEYWORDS)", kw),
            ("Kéo bài từ Page", f"{s.CHECK_POST_INTERVAL_MINUTES} phút/lần"),
            ("Khoảng cách giữa 2 share", f"{s.SHARE_DELAY_MINUTES} phút + ngẫu nhiên 0–{s.SHARE_JITTER_MINUTES} phút"),
            ("Giờ acc hoạt động (ACTIVE_HOURS)", active_hours.describe()),
            ("Acc nghỉ giữa 2 thao tác (share, comment, vào group)", f"{s.ACCOUNT_COOLDOWN_HOURS} giờ"),
            ("Tối đa thao tác/acc/ngày (share + comment + vào group)", s.MAX_ACTIONS_PER_ACC_DAY),
            ("Group nghỉ giữa 2 lần nhận bài", f"{s.GROUP_COOLDOWN_MINUTES // 60} giờ" if s.GROUP_COOLDOWN_MINUTES % 60 == 0
             else f"{s.GROUP_COOLDOWN_MINUTES} phút"),
            ("Tối đa share/acc/ngày", s.MAX_DAILY_SHARE_PER_ACC),
            ("Bỏ group bị từ chối/gỡ", f"≥ {s.GROUP_MAX_REJECTS} lần trong {s.GROUP_REJECT_LOOKBACK_DAYS} ngày"),
            ("Group chưa vào (candidate) tối đa mỗi bài", s.MAX_CANDIDATE_GROUPS_PER_POST),
            ("Tự comment bài mới (AUTO_COMMENT)", "Bật" if s.AUTO_COMMENT else "Tắt"),
            ("Comment mỗi bài Page / bài trong group", f"{s.N_COMMENTS_PER_POST} / {s.N_COMMENTS_PER_GROUP_POST}"),
            ("Khoảng cách giữa 2 comment", f"{s.COMMENT_DELAY_MINUTES} phút + ngẫu nhiên 0–{s.COMMENT_JITTER_MINUTES} phút"),
            ("Tối đa comment/acc/ngày", s.MAX_DAILY_COMMENT_PER_ACC),
            ("Acc mới tăng dần (RAMP_UP)", ramp_text(s)),
        ]])

    with SessionLocal() as db, st.container(border=True):
        accs = db.query(Account).order_by(Account.id).all()
        n_active = sum(a.status == "active" for a in accs)
        section(f"Acc Facebook — {n_active}/{len(accs)} đang dùng",
                "Sửa <b>Tên</b> hoặc <b>Trạng thái</b> rồi bấm Lưu. <b>active</b> = được dùng để share, "
                "<b>paused</b> = tạm nghỉ. Acc <b>Mở thử = chưa</b> không bật active được (mở thử đạt trước).")
        df = pd.DataFrame([{
            "id": a.id, "Tên": a.display_name, "Trạng thái": a.status,
            "Share hôm nay": a.daily_share_count or 0, "Share gần nhất": vn(a.last_share_at),
            "Comment hôm nay": a.daily_comment_count or 0, "Comment gần nhất": vn(a.last_comment_at),
            "Thao tác gần nhất": vn(a.last_action_at), "Mở thử": vn(a.trial_ok_at) if a.trial_ok_at else "chưa",
            "Giai đoạn": ramp_up.stage_text(ramp_up.limits_for(a)), "uid": a.fb_uid,
        } for a in accs])
        edited = st.data_editor(
            df, hide_index=True, use_container_width=True, key="acc_editor", height=400,
            disabled=["id", "uid", "Share hôm nay", "Share gần nhất", "Comment hôm nay", "Comment gần nhất",
                      "Thao tác gần nhất", "Mở thử", "Giai đoạn"],
            column_config={
                "id": st.column_config.NumberColumn(width="small"),
                "Tên": st.column_config.TextColumn(width="medium"),
                "Trạng thái": st.column_config.SelectboxColumn(options=ACC_STATUSES, required=True, width="small"),
            },
        )
        if st.button("💾 Lưu acc", type="primary"):
            changed, refused = ai.apply_status_edits(db, edited.to_dict("records"))
            st.success(f"Đã lưu {changed} acc")
            for msg in refused:
                st.warning(f"Không bật active {msg}")

    with st.container(border=True):
        add_accounts_section(section)

    with SessionLocal() as db, st.container(border=True):
        proxy_section(db)
        change_proxy_section()

    with SessionLocal() as db, st.container(border=True):
        section("Group Facebook",
                "<b>active</b> = đã vào group, được dùng để share · <b>candidate</b> = chưa vào, chưa dùng · "
                "<b>disabled</b> = không bao giờ dùng.")
        c1, c2 = st.columns([2, 1])
        kw = c1.text_input("Lọc theo tên", value="", key="grp_kw", placeholder="vd: vé máy bay")
        only = c2.selectbox("Trạng thái", ["tất cả"] + GROUP_STATUSES, key="grp_status")
        q = db.query(Group).order_by(Group.id)
        if kw.strip():
            q = q.filter(Group.name.ilike(f"%{kw.strip()}%"))
        if only != "tất cả":
            q = q.filter(Group.status == only)
        groups = q.all()
        st.caption(f"{len(groups)} group")
        df = pd.DataFrame([{
            "id": g.id, "Tên": g.name, "Trạng thái": g.status, "Duyệt bài": bool(g.requires_approval),
            "Đã share": g.total_shares or 0, "Bị từ chối/lỗi": g.fail_count or 0,
            "Share gần nhất": vn(g.last_share_at),
        } for g in groups])
        edited = st.data_editor(
            df, hide_index=True, use_container_width=True, key="grp_editor", height=400,
            disabled=[c for c in df.columns if c != "Trạng thái"],
            column_config={
                "id": st.column_config.NumberColumn(width="small"),
                "Tên": st.column_config.TextColumn(width="large"),
                "Trạng thái": st.column_config.SelectboxColumn(options=GROUP_STATUSES, required=True, width="small"),
            },
        )
        if st.button("💾 Lưu group", type="primary"):
            changed = 0
            for row in edited.to_dict("records"):
                g = db.get(Group, row["id"])
                if g.status != row["Trạng thái"]:
                    audit.record(db, "dashboard", "edit_group", f"group #{g.id} {g.name}",
                                 f"trạng thái {g.status} → {row['Trạng thái']}")
                    g.status = row["Trạng thái"]
                    changed += 1
            db.commit()
            st.success(f"Đã lưu {changed} group")


# ---------------------------------------------------------------- main
def main():
    setup_file_log("dashboard")     # plan R12: log theo ngày ra file (gọi lại mỗi lần trang chạy lại: chỉ gắn 1 lần)
    check_password()
    st.markdown(CSS, unsafe_allow_html=True)
    header()
    t1, t2, t3, t4, t5 = st.tabs(["📰  Bài viết", "📋  Kết quả share", "💬  Bình luận", "📥  Báo cáo", "⚙️  Cài đặt"])
    with t1:
        tab_posts()
    with t2:
        tab_results()
    with t3:
        tab_comments()
    with t4:
        tab_report()
    with t5:
        tab_settings()


if __name__ == "__main__":        # Streamlit chạy file này với tên __main__; test thì import
    main()
