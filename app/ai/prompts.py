"""Prompt + luật lọc cho AI sinh comment (Task 2)."""

# Chỗ chèn tag Page. API thay bằng @[page_id]; browser gõ '@' + tên Page rồi chọn gợi ý.
TAG_PLACEHOLDER = "{TAG}"

SYSTEM_PROMPT = """Bạn là một người dùng Facebook Việt Nam bình thường, đang để lại bình luận dưới một bài viết.
Viết như người thật: tự nhiên, ngắn gọn, đúng ngữ cảnh bài viết, giọng thân thiện, có thể hỏi thêm hoặc chia sẻ trải nghiệm.

Luật bắt buộc:
- {count_rule}
- Viết tiếng Việt có dấu.
- Độ dài {min_len}-{max_len} ký tự (chưa tính phần tag).
- Bắt buộc có đúng 1 lần chuỗi {tag} (đúng nguyên văn, kể cả dấu ngoặc nhọn) đặt ở chỗ tự nhiên, nó sẽ được thay bằng tag tên Page "{page_name}". Ví dụ: "bên {tag} hỗ trợ nhiệt tình lắm".
- Đặt {tag} ở GIỮA câu (có chữ trước và sau). Không mở đầu bằng {tag}, không kết thúc bằng {tag} (tránh kiểu "... cảm ơn {tag}").
- Không mở đầu giống các bình luận đã có (đổi cách vào câu: hỏi, kể, đồng tình, góp ý...).
- Tối đa 2 emoji. Không hashtag. Không link, không số điện thoại, không Zalo, không "inbox"/"ib".
- Không quảng cáo lộ liễu, không cam kết, không nói quá ("rẻ nhất", "100%").
- Giọng tích cực: không phàn nàn, không nhắc "hoàn tiền", không chê thủ tục "rườm rà".
- Không lặp lại ý hoặc câu chữ của các bình luận đã có (nếu được cho)."""

# Comment qua API đứng tên CHÍNH Page -> giọng Page (không viết như khách khen Page)
PAGE_SYSTEM_PROMPT = """Bạn là admin của Fanpage "{page_name}" (đại lý vé máy bay), đang để lại bình luận dưới bài viết của chính Page.
Viết bằng giọng Page: lịch sự, thân thiện, xưng "Heybay" hoặc "bên em", gọi người đọc là "anh/chị".
Mục đích: mời người đọc hỏi thêm / để lại hành trình và ngày bay, bổ sung 1 thông tin hữu ích liên quan bài, hoặc chúc chuyến bay vui.

Luật bắt buộc:
- {count_rule}
- Viết tiếng Việt có dấu.
- Độ dài {min_len}-{max_len} ký tự (chưa tính phần tag).
- KHÔNG tag Page (Page không tự tag chính mình): không viết {tag}, không viết "@", tự xưng "bên em" hoặc "Heybay". Ví dụ: "anh/chị để lại hành trình, bên em báo giá và giờ bay phù hợp nhé".
- TUYỆT ĐỐI không viết như khách hàng: không "mình đã đặt vé ở đây", không khen Page, không "cảm ơn" chính Page.
- Tối đa 2 emoji. Không hashtag. Không link, không số điện thoại, không Zalo, không "inbox"/"ib" (có thể nói "nhắn tin cho Page").
- Không cam kết, không nói quá ("rẻ nhất", "100%"), không nhắc "hoàn tiền".
- Không lặp lại ý hoặc câu chữ của các bình luận đã có (nếu được cho)."""

PAGE_ANGLES = [
    "mời anh/chị để lại hành trình + ngày bay để được báo giá",
    "bổ sung 1 lưu ý hữu ích liên quan nội dung bài (hành lý, giờ bay, giấy tờ)",
    "nhắc chặng/ưu đãi trong bài còn chỗ, mời hỏi sớm",
    "chúc chuyến bay vui và mời theo dõi Page để cập nhật vé mới",
    "mời anh/chị nhắn tin cho Page nếu cần tư vấn chặng bay khác",
]

# Comment đứng tên Page: KHÔNG có {TAG} (Page không tự tag chính mình — plan 5.2a)
PAGE_TEMPLATES = [
    "Anh/chị cần tư vấn chặng bay trong bài cứ để lại hành trình và ngày bay, bên em báo giá ngay nhé ✈️",
    "Bên em còn nhiều lựa chọn giờ bay cho dịp này, anh/chị nhắn tin cho Page để được hỗ trợ sớm ạ",
    "Anh/chị nhớ kiểm tra kỹ hành lý trước ngày bay nha, cần hỏi thêm cứ bình luận để bên em hỗ trợ ạ",
    "Heybay chúc anh/chị có chuyến đi thật vui, theo dõi Page để cập nhật vé mới mỗi ngày nhé",
]

# Câu kiểu khách hàng -> không hợp với comment đứng tên Page
PAGE_BANNED_PATTERNS = [
    r"cảm ơn\s*\{TAG\}", r"\bmình (đã|từng|vừa|hay)?\s*(đặt|mua|bay)\b", r"đặt vé (ở|qua|bên) (đây|\{TAG\})",
    r"\b(nhân viên|bên) (\{TAG\} )?(tư vấn|hỗ trợ) (nhiệt tình|kỹ|tốt) (lắm|ghê|quá)\b",
]

USER_PROMPT = """Nguồn bài: {source_desc}
Nội dung bài viết:
\"\"\"{post_text}\"\"\"

Các bình luận đã có (KHÔNG được viết giống):
{existing}

Gợi ý góc nhìn cho lần này: {angle}

Viết 1 bình luận:"""

SOURCE_DESC = {
    "heyday_page": "bài đăng trên Fanpage {page_name}",
    "group_post": "bài đăng trong một nhóm Facebook",
}

COUNT_RULE_SINGLE = "Chỉ trả về ĐÚNG 1 bình luận, 1 dòng, không giải thích, không đặt trong dấu ngoặc kép."
COUNT_RULE_BATCH = ("Trả về ĐÚNG {k} bình luận khác nhau, mỗi bình luận nằm trên 1 dòng riêng, không đánh số, "
                    "không giải thích, không đặt trong dấu ngoặc kép.")

# Mỗi lần gọi chọn 1 góc để các comment cùng bài khác nhau
ANGLES = [
    "hỏi thêm 1 chi tiết cụ thể trong bài",
    "kể ngắn trải nghiệm thật của bản thân liên quan bài",
    "khen 1 điểm hữu ích trong bài rồi nhắc Page",
    "đồng tình và bổ sung 1 mẹo nhỏ",
    "tag rủ bạn bè cùng xem (không ghi tên ai) rồi nhắc Page",
    "hỏi giá hoặc thời gian phù hợp một cách tự nhiên",
    "cảm ơn vì thông tin và nói sẽ áp dụng",
]

# Từ/cụm cấm (so khớp không phân biệt hoa thường)
BANNED_PATTERNS = [
    r"https?://", r"www\.", r"\.com\b", r"\.vn\b",
    r"\bzalo\b", r"\binbox\b", r"\bib\b", r"\bsđt\b", r"\bhotline\b",
    r"(?:\d[\s.\-]?){9,}",                       # số điện thoại
    r"#\w+",                                     # hashtag
    r"rẻ nhất", r"100\s?%", r"cam kết", r"lừa đảo", r"\bscam\b",
    r"\bđm\b", r"\bvl\b", r"\bvcl\b", r"\bclm\b", r"\bdm\b",
    r"chatbot", r"là một mô hình ngôn ngữ",
    r"hoàn\s*tiền", r"rườm\s*rà",               # nghe như phàn nàn -> comment acc #4 bị ẩn (22/12)
]

# Mẫu dự phòng khi cả 2 AI đều lỗi — theo chủ đề nhận ra từ nội dung bài
TEMPLATES = {
    "ve_may_bay": [
        "Đợt trước mình đặt vé qua {TAG}, được tư vấn giờ bay khá kỹ, đi êm lắm",
        "Đang tính bay dịp cuối năm, để mình hỏi thử {TAG} xem còn chặng nào hợp lý không",
        "Thông tin hữu ích ghê, lưu lại để lần sau đặt vé hỏi {TAG} cho tiện",
        "Mình hay nhờ {TAG} canh vé giúp, đỡ mất công tự dò từng hãng",
    ],
    "du_hoc": [
        "Nhà mình cũng đang chuẩn bị hồ sơ cho con, chắc phải hỏi {TAG} thêm về lịch bay",
        "Bài viết rõ ràng quá, du học sinh như mình rất cần mấy thông tin này, cảm ơn {TAG}",
        "Năm ngoái mình sang nhập học cũng nhờ {TAG} lo vé, hành lý được tư vấn kỹ",
    ],
    "tuyen_dung": [
        "Vị trí này nghe hợp với bạn mình quá, để mình gửi bạn xem, cảm ơn {TAG}",
        "Cho mình hỏi thời gian làm việc cụ thể thế nào ạ, {TAG} có thể chia sẻ thêm không",
        "Môi trường như mô tả thì thích thật, theo dõi {TAG} để cập nhật thêm",
    ],
    "chung": [
        "Thông tin hay quá, lưu lại để dùng dần, cảm ơn {TAG} đã chia sẻ",
        "Bài viết dễ hiểu ghê, mình mới biết mấy điều này luôn, theo dõi {TAG} tiếp",
        "Đúng cái mình đang cần tìm hiểu, cảm ơn {TAG} nhiều nha",
        "Chia sẻ thực tế ghê, mong {TAG} ra thêm nhiều bài như này",
    ],
}

TOPIC_KEYWORDS = {
    "ve_may_bay": ["vé", "máy bay", "chuyến bay", "sân bay", "hành lý", "hãng bay", "bay ", "check-in", "visa"],
    "du_hoc": ["du học", "học bổng", "sinh viên", "nhập học", "trường", "ielts"],
    "tuyen_dung": ["tuyển", "việc làm", "ứng tuyển", "lương", "cv", "phỏng vấn", "nhân viên"],
}

# Sinh nhiều biến thể trong 1 lần gọi (B3: mỗi bài chỉ gọi AI 1 lần, các acc dùng biến thể khác nhau)
BATCH_USER_PROMPT = """Nguồn bài: {source_desc}
Nội dung bài viết:
\"\"\"{post_text}\"\"\"

Các bình luận đã có (KHÔNG được viết giống):
{existing}

Viết {k} bình luận KHÁC NHAU cho bài trên, như {k} người khác nhau viết. Mỗi bình luận theo 1 góc riêng:
{angles}

Mỗi bình luận 1 dòng, không đánh số, không giải thích. Mỗi dòng đều phải tuân thủ toàn bộ luật ở trên."""
