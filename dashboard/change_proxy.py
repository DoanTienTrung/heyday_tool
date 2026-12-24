"""Mục "🔁 Đổi proxy cho acc" của dashboard (plan 4.3): chọn acc → dán proxy mới (hoặc quay lại proxy cũ) →
Kiểm tra (ipinfo.io qua proxy, không vào Facebook) → Lưu. Logic ở app/proxy_change.py.
Không bao giờ hiện user/mật khẩu proxy (ô nhập là ô mật khẩu; kết quả chỉ có host:port)."""
import hashlib

import streamlit as st

from app import accounts_import as ai
from app import proxy_change as pc
from app.browser.proxy_audit import parse_proxy as parse_db_proxy, proxy_label
from app.db import session as dbs          # dbs.SessionLocal lúc gọi (test thay được)
from app.db.models import Account
from app.redact import redact

STATE, DONE = "px_state", "px_done"
SRC_NEW, SRC_PREV = "Proxy mới", "Quay lại proxy cũ"


def _accounts():
    with dbs.SessionLocal() as db:
        return [(a.id, a.display_name or "", a.status, proxy_label(parse_db_proxy(a.proxy_url)),
                 proxy_label(pc.prev_proxy(a)) if a.proxy_prev_url else None)
                for a in db.query(Account).order_by(Account.id).all()]


def render() -> None:
    st.markdown("**🔁 Đổi proxy cho acc**")
    st.caption("Kiểm tra gọi ipinfo.io qua proxy (không vào Facebook). Lưu xong: proxy cũ được giữ để quay lại; "
               "acc phải mở thử lại qua IP mới (đang active thì chuyển paused).")
    accs = _accounts()
    if not accs:
        st.info("Chưa có acc.")
        return
    names = {i: f"#{i} {n}" for i, n, *_ in accs}          # nhãn không đổi sau khi lưu (giữ lựa chọn ổn định)
    acc_id = st.selectbox("Acc", list(names), format_func=names.get, key="px_acc")
    _, _, status, cur, prev = next(a for a in accs if a[0] == acc_id)
    st.caption(f"Đang dùng: {cur} · trạng thái {status}" + (f" · proxy cũ: {prev}" if prev else ""))

    src = st.radio("Dùng", [SRC_NEW, SRC_PREV], key="px_src", horizontal=True) if prev else SRC_NEW
    raw = st.text_input("Proxy mới", key="px_new", type="password",
                        placeholder="host:port:user:pass hoặc http://user:pass@host:port") if src == SRC_NEW else ""
    sig = hashlib.sha256(f"{acc_id}\n{src}\n{raw}".encode("utf-8")).hexdigest()
    state = st.session_state.get(STATE)
    if state and state["sig"] != sig:                  # đổi acc / đổi proxy sau khi kiểm -> kiểm lại
        st.session_state.pop(STATE, None)
        state = None

    c1, c2 = st.columns(2)
    if c1.button("🌐 Kiểm tra proxy", key="px_check", disabled=src == SRC_NEW and not raw.strip()):
        st.session_state.pop(DONE, None)
        with st.spinner("Đang gọi ipinfo.io qua proxy..."), dbs.SessionLocal() as db:
            acc = db.get(Account, acc_id)
            chk = pc.check_new_proxy(db, acc, pc.prev_proxy(acc) if src == SRC_PREV else raw)
        state = {"sig": sig, "chk": chk}
        st.session_state[STATE] = state
    if c2.button("💾 Lưu proxy", key="px_save", type="primary", disabled=not (state and state["chk"].ok)):
        chk = state["chk"]
        try:
            with dbs.SessionLocal() as db:
                acc = db.get(Account, acc_id)
                res = pc.apply_proxy_change(db, acc, chk)
                db.commit()
        except ValueError as e:
            st.error(f"Không lưu: {redact(str(e))}")
        else:
            st.session_state.pop(STATE, None)
            st.session_state[DONE] = {"id": acc_id, "label": chk.label, "ip": chk.info.get("ip"),
                                      "paused": res["paused"]}
            st.rerun()                                 # bảng proxy phía trên hiện proxy mới

    if state:
        chk = state["chk"]
        if chk.errors:
            st.error("Không dùng được: " + redact("; ".join(chk.errors)))
        else:
            i = chk.info
            st.success(f"Proxy {chk.label} sống — IP {i.get('ip')}, nước {i.get('country') or '?'}, "
                       f"múi giờ {i.get('timezone') or '?'}. Bấm 💾 Lưu proxy để đổi.")
        for w in chk.warnings:
            st.warning(w)
    done = st.session_state.get(DONE)
    if done:
        st.success(f"Đã đổi proxy acc #{done['id']} sang {done['label']} (IP {done['ip']}). Proxy cũ được giữ để quay lại."
                   + (" Acc đã chuyển **paused**." if done["paused"] else ""))
        st.markdown("Mở thử lại qua IP mới (bạn tự chạy, có mở Facebook) — đạt thì mới bật active:")
        st.code(ai.trial_cmd(done["id"]), language="bash")
