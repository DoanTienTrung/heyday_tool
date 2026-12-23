"""
B2 — Test AI sinh comment (KHÔNG đụng Facebook, KHÔNG ghi DB).

    python scripts/test_comment_gen.py            # 3 bài mẫu + 5 comment cho cùng 1 bài
    python scripts/test_comment_gen.py --offline  # chỉ test luật lọc + mẫu dự phòng, không gọi AI

Kết quả mong đợi: 3 comment khác nhau đúng chủ đề; 5 comment cùng bài khác nhau; đều có đúng 1 {TAG},
độ dài trong khoảng, <= 2 emoji, không từ cấm.
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loguru import logger

logger.remove()

from app.config import get_settings
from app.ai import comment_gen as cg
from app.ai.prompts import TAG_PLACEHOLDER

SAMPLES = {
    "du học": ("group_post",
               "Kinh nghiệm chuẩn bị hành lý cho du học sinh sang Canada nhập học tháng 1: nên mang áo ấm loại nào, "
               "giấy tờ cần để trong hành lý xách tay, và mẹo đổi tiền trước khi bay."),
    "vé máy bay": ("heyday_page",
                   "Có bao nhiêu tiện ích trong danh sách này bạn đã từng sử dụng rồi? 🤔 Đừng bỏ qua những dịch vụ "
                   "hữu ích tại sân bay: phòng chờ, sạc điện thoại miễn phí, nước uống, khu vui chơi trẻ em..."),
    "tuyển dụng": ("group_post",
                   "Công ty du lịch tuyển 3 nhân viên tư vấn vé máy bay, làm việc tại Quận 1, lương cứng 8-12 triệu "
                   "+ hoa hồng, ưu tiên ứng viên có kinh nghiệm bán vé, biết tiếng Anh giao tiếp."),
}


def show(label: str, res: cg.CommentResult, existing: list[str], page_name: str) -> bool:
    shown = cg.render_for_display(res.text, page_name)
    ok = cg.validate_comment(res.text, [e for e in existing if e != res.text], page_name) is None
    n_emoji = len(cg._EMOJI_RE.findall(res.text))
    print(f"  [{label}] {res.provider}/{res.model or '-'} | {len(shown)} ký tự | emoji={n_emoji} | "
          f"tag={res.text.count(TAG_PLACEHOLDER)} | {'ĐẠT' if ok else 'KHÔNG ĐẠT'}")
    print(f"     → {shown}")
    for a in res.attempts:
        print(f"       (lần bị loại/lỗi: {a[:140]})")
    return ok


def offline():
    page = get_settings().TAG_PAGE_NAME
    cases = [
        ("Đợt trước mình đặt vé qua {TAG}, tư vấn kỹ lắm", None),
        ("Đặt vé qua {TAG} nhé, zalo 0901234567", "từ cấm"),
        ("Hay quá {TAG} 😍😍😍", "emoji / độ dài"),
        ("Bài viết hay quá, cảm ơn bạn đã chia sẻ thông tin hữu ích này nha", "thiếu tag"),
        ("Ai cũng nên biết mấy tiện ích này, cảm ơn {TAG} nhiều", None),
        ("Xem thêm tại https://abc.vn nhé {TAG}", "từ cấm"),
    ]
    print("Luật lọc:")
    for text, expect in cases:
        r = cg.validate_comment(text, [], page)
        print(f"  {'đạt ' if r is None else 'loại'} | mong đợi: {expect or 'đạt'} | {r or ''} | {text}")
    print("Trùng ý:", cg.validate_comment("Đợt trước mình đặt vé qua {TAG}, được tư vấn kỹ lắm",
                                          ["Đợt trước mình đặt vé qua {TAG}, tư vấn kỹ lắm"], page))
    print("Làm sạch:", repr(cg._ensure_tag(cg._clean('Bình luận: "Mình đặt vé ở [TAG] rồi, ổn áp!"'))))
    print("Mẫu dự phòng (5 lần cùng bài vé máy bay):")
    used = []
    for _ in range(5):
        t = cg._template(SAMPLES["vé máy bay"][1], used, page)
        used.append(t)
        print("   →", cg.render_for_display(t, page))
    print("  khác nhau:", len(set(used)), "/ 5")


def online():
    page = get_settings().TAG_PAGE_NAME
    print("1) 3 bài mẫu khác chủ đề")
    all_ok, first = True, []
    for topic, (source, text) in SAMPLES.items():
        res = cg.generate_comment_detailed(text, source)
        all_ok &= show(topic, res, [], page)
        first.append(res.text)
    print(f"   khác nhau: {len(set(first))}/3\n")

    print("2) 5 comment cho cùng 1 bài (vé máy bay) — truyền comment đã có để tránh trùng")
    existing: list[str] = []
    for i in range(1, 6):
        t0 = time.time()
        res = cg.generate_comment_detailed(SAMPLES["vé máy bay"][1], "heyday_page", existing=existing)
        all_ok &= show(f"{i} · {time.time() - t0:.1f}s", res, existing, page)
        existing.append(res.text)
    print(f"   khác nhau: {len(set(existing))}/5")
    print("\nKẾT LUẬN:", "ĐẠT" if all_ok and len(set(existing)) == 5 and len(set(first)) == 3 else "CÓ MỤC KHÔNG ĐẠT")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()
    offline() if args.offline else online()
