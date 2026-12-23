"""
Lấy bài trong group để comment (Task 2 — F2). Lưu vào posts với source='group_post', status='comment_only'
(share dispatcher chỉ share bài heyday_page nên không đụng tới các bài này).

  Cách 1 — import_own_shares(db): bài acc mình đã share Page vào group (shares có share_url), không cần mở Facebook.
  Cách 2 — scan_group(db, group, account): acc đọc feed group (fb_group_posts.find_group_posts), lọc rồi lưu:
           không phải bài do acc mình đăng / share Page, chưa có trong DB, đủ chữ,
           không phải quảng cáo (>= 2 nhóm dấu hiệu: sđt / liên hệ / link / giá-ưu đãi / nhận bán; hoặc người đăng
           >= 3 bài trong 1 lượt đọc), có từ khóa (hoặc nhắc tới Page); ưu tiên bài HỎI; tối đa GROUP_POSTS_PER_GROUP bài.
"""
import re
import unicodedata

from loguru import logger

from app.config import get_settings
from app.db.models import Account, Group, Post, Share

GROUP_SOURCE = "group_post"
GROUP_POST_STATUS = "comment_only"
OWN_SHARE_OK = ("shared", "shared_no_link")
_POST_ID_RE = re.compile(r"/groups/([^/?#]+)/(?:posts|permalink)/(\d+)")


def _fold(s: str) -> str:
    """Chuẩn hoá để so: chữ in đậm kiểu 𝐂𝐇𝐀̂𝐔 -> CHÂU (NFKC), bỏ dấu, chữ thường ('Vé máy bay' khớp 've may bay')."""
    s = unicodedata.normalize("NFKC", s or "").lower().replace("đ", "d")
    s = unicodedata.normalize("NFD", s)
    return " ".join("".join(ch for ch in s if unicodedata.category(ch) != "Mn").split())


# Dấu hiệu quảng cáo / bán hàng (so trên chữ đã _fold), chia theo NHÓM. Bài bị coi là quảng cáo khi có
# >= GROUP_POST_AD_MIN_SIGNALS nhóm khác nhau (1 dấu hiệu lẻ như "ib", "dịch vụ" thì vẫn giữ: hay gặp ở bài hỏi thật).
AD_SIGNALS = {
    "số điện thoại": re.compile(r"(?<!\d)0\d{2,3}[ .-]?\d{3}[ .-]?\d{3,4}(?!\d)|\+84"),
    "liên hệ": re.compile(r"\bzalo\b|\binbox\b|\bib\b|\blien he\b|\bhotline\b|\bnhan tin\b"),
    "link": re.compile(r"https?://|www\.|\.com\b|\.vn\b"),
    "giá / ưu đãi": re.compile(r"\bgia (chi )?tu\b|\bkhu hoi tu\b|\buu dai\b|\bgiam gia\b|\bkhuyen mai\b|\bsale\b|"
                              r"\bgia tot\b|\bgia re\b|\bchi tu\b"),
    "nhận bán": re.compile(r"\bnhan (dat|book|mua|gom|gui|ship|order|lam)\b|\bvan chuyen\b|\bdich vu\b|\bcombo\b|"
                           r"\bdat ngay\b|\bbooking\b|\bho tro 24/7\b"),
}
# Dấu hiệu bài hỏi / nhờ tư vấn
QUESTION_RE = re.compile(
    r"\?|\bcho (minh|em|toi|chau) hoi\b|\bai (biet|co|da|tung|di)\b|\bco ai\b|\bxin (kinh nghiem|tu van|review|y kien)\b|"
    r"\b(minh|em|toi|nha minh|e|mik) (can|muon|dang tim|dang can|tim|can tim|muon tim)\b|\bcan (tim|mua|dat|tu van|gap|hoi)\b|"
    r"\btu van (giup|dum|ho)\b|\bgiup (minh|em|voi)\b|\bnen (bay|dat|mua|chon|di)\b|\blam sao\b|\bthe nao\b|"
    r"\bbao nhieu\b|\bo dau\b|\bhoi chut\b|\bhoi xiu\b|"
    # cách viết tắt hay gặp: "mn cho e hỏi", "mik hỏi", "có xin đc ko ạ", "giới thiệu giúp e"
    r"\b(e|mik|mk|t|minh|em) (xin )?hoi\b|\b(ko|k|khong|hong|hok|kg) (a|ak|vay|nhi|nhe)\b|"
    r"\b(duoc|dc|đc) (ko|k|khong|hong)\b|\bgioi thieu\b|\bnho (moi nguoi|mn|mng|ca nha|anh chi)\b")
# Dấu hiệu mạnh: có 1 cái là coi như bài của đại lý / bán vé (không cần đủ 2 nhóm)
STRONG_AD_RE = re.compile(
    r"\bphong ve\b|\bdai ly\b|^cho thue\b|\blien he\b|\btravel\b|\btourist\b|\bxuat ve\b|\bcombo\b|\bve doan\b|\bxa (soc|kho|gap)\b|"
    r"\b\d+([.,](\d+|x+))?\s?(k|tr|trieu)\d*\b|\bkhu hoi chi\b|"     # có giá tiền cụ thể (10.990k, 4tr, 1tr6) = đang bán
    r"\bnoi dia\b.{0,15}\bquoc te\b|\bib (em|minh|shop|ad)\b|\bho tro (kiem tra|dat|tu van|xuat)\b")
# Bài bán lại vé của chính mình: comment tag đại lý vào là lạc đề
PASS_TICKET_RE = re.compile(
    r"\bpas+\b.{0,25}\bve\b|\bnhuong\b.{0,15}\bve\b|\bthanh ly ve\b|\bban lai ve\b|\bdu ve\b|"
    r"\b(ko|k|khong) (di|bay) (dc|duoc)\b|\bai co nhu cau\b")


def ad_signals(text: str) -> dict[str, str]:
    t = _fold(text)
    return {name: m.group(0).strip() for name, rx in AD_SIGNALS.items() if (m := rx.search(t))}


def ad_reason(text: str) -> str | None:
    # bỏ tên Page HeyDay ("Tổng Đại Lý Vé Máy Bay Heybay") trước khi xét: chữ "đại lý" trong tên Page không phải quảng cáo
    text = re.sub(re.escape(get_settings().TAG_PAGE_NAME), " ", text or "", flags=re.I)
    if m := STRONG_AD_RE.search(_fold(text)):
        return f"quảng cáo / đại lý ('{m.group(0)}')"
    sig = ad_signals(text)
    if len(sig) >= get_settings().GROUP_POST_AD_MIN_SIGNALS:
        return "quảng cáo (" + ", ".join(f"{k}: '{v}'" for k, v in sig.items()) + ")"
    return None


def is_question(text: str) -> bool:
    return bool(QUESTION_RE.search(_fold(text)))


def keywords() -> list[str]:
    return [k.strip() for k in get_settings().GROUP_POST_KEYWORDS.split(",") if k.strip()]


# Từ khóa mà bỏ dấu dễ nhầm ("mua vé" ~ "mua về") -> chỉ khớp khi viết có dấu
ACCENT_ONLY_KEYWORDS = {"mua vé", "đặt vé"}


def matched_keyword(text: str, kws: list[str] | None = None) -> str | None:
    """Khớp nguyên cụm (có ranh giới từ: 'thanh lý' không khớp 'hành lý'); bỏ dấu để bắt cả bài viết không dấu."""
    acc = " ".join(unicodedata.normalize("NFKC", text or "").lower().split())
    fold = _fold(text)
    for k in kws or keywords():
        kl = k.lower()
        if re.search(rf"(?<!\w){re.escape(kl)}(?!\w)", acc):
            return k
        if kl not in ACCENT_ONLY_KEYWORDS and re.search(rf"(?<!\w){re.escape(_fold(k))}(?!\w)", fold):
            return k
    return None


def _fb_post_id(fb_group_id: str, post_id: str) -> str:
    return f"{fb_group_id}_{post_id}"


def _exists(db, fb_post_id: str, url: str) -> bool:
    return db.query(Post.id).filter((Post.fb_post_id == fb_post_id) | (Post.url == url)).first() is not None


# ---------------------------------------------------------------- cách 1
def import_own_shares(db, dry_run: bool = False) -> list[Post]:
    """
    Bài acc mình đã share vào group -> Post group_post (nội dung = bài gốc của Page để AI hiểu ngữ cảnh).
    - Chỉ lấy share mà acc share còn 'active': bài của acc bị khoá/đăng xuất thường bị Facebook ẩn
      (share #70 của acc #4 -> acc khác vào comment gặp post_unavailable).
    - published_at = mốc muộn hơn giữa lúc share và lúc bộ kiểm tra thấy bài đã duyệt (verified_at):
      share chờ duyệt được duyệt sau 24h vẫn còn trong cửa sổ COMMENT_POST_MAX_AGE_HOURS.
    """
    created = []
    rows = (db.query(Share, Group, Post)
            .join(Group, Group.id == Share.group_id).join(Post, Post.id == Share.post_id)
            .join(Account, Account.id == Share.account_id)
            .filter(Share.status.in_(OWN_SHARE_OK), Share.share_url.isnot(None),
                    Account.status == "active").all())
    for sh, grp, src in rows:
        m = _POST_ID_RE.search(sh.share_url or "")
        if not m:
            continue
        fid = _fb_post_id(grp.fb_group_id, m.group(2))
        if _exists(db, fid, sh.share_url):
            continue
        p = Post(source=GROUP_SOURCE, fb_post_id=fid, fb_group_id=grp.fb_group_id, url=sh.share_url,
                 content=src.content, author_name=f"acc#{sh.account_id} (share bài Page #{src.id})",
                 status=GROUP_POST_STATUS,
                 published_at=max((t for t in (sh.shared_at, sh.verified_at) if t), default=None))
        created.append(p)
        logger.info(f"  📥 share#{sh.id} → bài group '{grp.name}' {sh.share_url}")
        if not dry_run:
            db.add(p)
    if not dry_run:
        db.commit()
    return created


# ---------------------------------------------------------------- cách 2
def filter_found(db, grp: Group, found: list[dict]) -> list[tuple[dict, str | None]]:
    """
    Trả [(post, lý do bị loại hoặc None nếu chọn)] theo thứ tự đọc được.
    Bài hỏi / nhờ tư vấn được ưu tiên chọn trước; GROUP_POST_REQUIRE_QUESTION=True thì CHỈ chọn bài hỏi.
    """
    s = get_settings()
    our_uids = {u for (u,) in db.query(Account.fb_uid).all()}
    kws = keywords()
    by_author: dict[str, int] = {}
    for fp in found:
        key = fp.get("author_uid") or fp.get("author") or ""
        if key:
            by_author[key] = by_author.get(key, 0) + 1

    reasons: list[str | None] = []
    for fp in found:
        fid = _fb_post_id(grp.fb_group_id, fp["post_id"])
        text = fp.get("text") or ""
        n_author = by_author.get(fp.get("author_uid") or fp.get("author") or "", 0)
        if fp.get("author_uid") and fp["author_uid"] in our_uids:
            reason = "bài do acc mình đăng"
        elif _exists(db, fid, fp["url"]):
            reason = "đã có trong DB"
        elif len(text) < s.GROUP_POST_MIN_TEXT:
            reason = f"ít chữ ({len(text)} < {s.GROUP_POST_MIN_TEXT})"
        elif PASS_TICKET_RE.search(_fold(text)):
            reason = "bài pass / nhượng vé"
        elif ad := ad_reason(text):
            reason = ad
        elif n_author >= s.GROUP_POST_MAX_PER_AUTHOR:
            reason = f"người đăng có {n_author} bài trong lượt đọc (đăng quảng cáo)"
        elif not (fp.get("is_page_share") or matched_keyword(text, kws)):   # bài nhắc tới Page HeyDay thì luôn liên quan
            reason = "không có từ khóa"
        elif s.GROUP_POST_REQUIRE_QUESTION and not is_question(text):
            reason = "không phải bài hỏi / nhờ tư vấn"
        else:
            reason = None
        reasons.append(reason)

    # Chọn tối đa GROUP_POSTS_PER_GROUP bài: bài hỏi trước, rồi tới bài thường (theo thứ tự đọc)
    ok_idx = [i for i, r in enumerate(reasons) if r is None]
    ok_idx.sort(key=lambda i: (not is_question(found[i].get("text") or ""), i))
    for rank, i in enumerate(ok_idx):
        if rank >= s.GROUP_POSTS_PER_GROUP:
            reasons[i] = f"đã đủ {s.GROUP_POSTS_PER_GROUP} bài cho group này"
    return list(zip(found, reasons))


def save_found(db, grp: Group, chosen: list[dict]) -> list[Post]:
    created = []
    for fp in chosen:
        p = Post(source=GROUP_SOURCE, fb_post_id=_fb_post_id(grp.fb_group_id, fp["post_id"]),
                 fb_group_id=grp.fb_group_id, url=fp["url"], content=fp.get("text"),
                 author_name=(fp.get("author") or "")[:255], status=GROUP_POST_STATUS)
        db.add(p)
        created.append(p)
    db.commit()
    return created


def member_accounts(db, grp: Group) -> list[Account]:
    """Acc active đã vào group (account_groups + kết quả join của share worker)."""
    from app.workers.group_membership import member_ids
    return (db.query(Account).filter(Account.id.in_(member_ids(db, grp.id)), Account.status == "active")
            .order_by(Account.id).all())
