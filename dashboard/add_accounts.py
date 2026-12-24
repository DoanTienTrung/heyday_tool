"""Mục "➕ Thêm acc" của dashboard (plan 4.2): dán chữ / tải file → Xem trước → Kiểm tra proxy → Nhập.
Tách khỏi streamlit_app.py để gọn file và test được riêng (AppTest.from_function).
Dùng app/accounts_import.py; bảng xem trước không bao giờ hiện cookie, mật khẩu, 2FA, user/mật khẩu proxy."""
import hashlib

import pandas as pd
import streamlit as st

from app import accounts_import as ai
from app.db import session as dbs          # dbs.SessionLocal lúc gọi (test thay được)

IMPORT_KEY, IMPORT_DONE = "acc_import", "acc_import_done"
IMPORT_HINT = ("Mỗi dòng 1 acc, các cột ngăn bằng <b>|</b> theo đúng <b>Thứ tự cột</b>. Cột dùng được: "
               "<b>uid cookie proxy pass 2fa email email_pass name</b> (<b>-</b> = bỏ qua cột đó). "
               "Làm lần lượt: <b>Xem trước</b> → <b>Kiểm tra proxy</b> (gọi ipinfo.io qua proxy, không vào Facebook) → "
               "<b>Nhập</b>. Acc mới ở trạng thái <b>paused</b>: mở thử từng acc đạt rồi mới bật active.")


def render(section=None) -> None:
    """Plan 4.2: nhập acc mới từ chữ dán / file — Xem trước → Kiểm tra proxy → Nhập (dùng app/accounts_import.py).
    Bảng xem trước không bao giờ hiện cookie, mật khẩu, 2FA, user/mật khẩu proxy."""
    if section is None:
        st.subheader("➕ Thêm acc")
        st.markdown(IMPORT_HINT, unsafe_allow_html=True)
    else:
        section("➕ Thêm acc", IMPORT_HINT)
    fmt = st.text_input("Thứ tự cột", value=ai.DEFAULT_FORMAT, key="imp_fmt")
    text = st.text_area("Dán danh sách acc", key="imp_text", height=130,
                        placeholder="100012345678901|c_user=100012345678901; xs=...; datr=...|host:port:user:pass")
    up = st.file_uploader("hoặc tải file .txt", type=["txt"], key="imp_file")
    if up is not None:
        text = up.getvalue().decode("utf-8-sig", errors="replace")
    sig = hashlib.sha256(f"{fmt}\n{text}".encode("utf-8")).hexdigest()
    state = st.session_state.get(IMPORT_KEY)
    if state and state["sig"] != sig:              # sửa chữ / đổi file sau khi xem trước -> làm lại từ đầu
        st.session_state.pop(IMPORT_KEY, None)
        state = None

    def fresh_rows():
        rows = ai.parse_text(text, fmt)
        with dbs.SessionLocal() as db:
            ai.validate(db, rows)
        return rows

    c1, c2, c3 = st.columns(3)
    if c1.button("👀 Xem trước", key="imp_preview", disabled=not text.strip()):
        st.session_state.pop(IMPORT_DONE, None)
        try:
            state = {"sig": sig, "rows": fresh_rows(), "checked": False}
            st.session_state[IMPORT_KEY] = state
        except ai.FormatError as e:
            st.error(f"Thứ tự cột sai: {e}")
    if c2.button("🌐 Kiểm tra proxy", key="imp_check", disabled=state is None):
        with st.spinner("Đang gọi ipinfo.io qua từng proxy..."):
            rows = fresh_rows()                    # đọc lại để bấm nhiều lần không cộng dồn lỗi
            with dbs.SessionLocal() as db:
                ai.check_proxies(db, rows)
        state = {"sig": sig, "rows": rows, "checked": True}
        st.session_state[IMPORT_KEY] = state
    good = [r for r in state["rows"] if r.ok] if state else []
    if c3.button(f"📥 Nhập {len(good)} acc hợp lệ", key="imp_apply", type="primary",
                 disabled=not (state and state["checked"] and good)):
        with dbs.SessionLocal() as db:
            created = ai.import_rows(db, state["rows"])
            st.session_state[IMPORT_DONE] = [(a.id, a.display_name) for a in created]
        st.session_state.pop(IMPORT_KEY, None)
        state = None

    if state:
        rows = state["rows"]
        st.dataframe(pd.DataFrame(ai.preview_rows(rows)), hide_index=True, use_container_width=True)
        n_bad = len(rows) - len(good)
        msg = f"{len(rows)} dòng: {len(good)} hợp lệ, {n_bad} lỗi (dòng lỗi sẽ không được nhập)."
        if not state["checked"]:
            st.info(msg + " Bấm 🌐 Kiểm tra proxy trước khi nhập.")
        elif good:
            st.success(msg + " Proxy đã kiểm — có thể nhập.")
        else:
            st.warning(msg)
    done = st.session_state.get(IMPORT_DONE)
    if done:
        st.success(f"Đã nhập {len(done)} acc ở trạng thái paused: " + ", ".join(f"#{i} {n}" for i, n in done))
        st.markdown("Tiếp theo — mở thử từng acc (bạn tự chạy, có mở Facebook). Vào được bảng tin, không checkpoint "
                    "thì script ghi mốc **mở thử đạt** và hỏi bật active:")
        st.code("\n".join(ai.trial_cmd(i) for i, _ in done), language="bash")
