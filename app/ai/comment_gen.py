"""
AI sinh comment tiếng Việt cho 1 bài (Task 2 — B1). KHÔNG đụng Facebook, KHÔNG ghi DB.

    text = generate_comment(post_text, post_source="heyday_page", existing=[...])
    res  = generate_comment_detailed(...)   # -> CommentResult(text, provider, model, attempts)

Thứ tự: Gemini -> Groq -> mẫu có sẵn (template). Mỗi AI thử vài model (model trong config bị ngừng thì
tự chuyển sang model dự phòng), mỗi model tối đa 2 lần nếu kết quả không qua luật lọc.

Comment giọng khách (acc, voice="customer") chứa ĐÚNG 1 lần TAG_PLACEHOLDER ("{TAG}") để chỗ đăng thay bằng tag Page:
  - API:     text.replace("{TAG}", "@[<page_id>]")
  - Browser: gõ phần trước, gõ '@' + tên Page, chọn gợi ý, gõ phần sau.
Comment giọng Page (voice="page", đăng bằng API đứng tên chính Page) KHÔNG có {TAG}: Page không tự tag mình (plan 5.2a).

Luật lọc: độ dài COMMENT_MIN_LEN..COMMENT_MAX_LEN (tính cả tên Page khi đã tag), tối đa 2 emoji,
không từ cấm (link, SĐT, zalo, hashtag, nói quá...), và so với các comment đã có của cùng bài (plan 5.2a):
không giống >= SIMILARITY_LIMIT, không mở đầu bằng cùng SAME_OPENING_WORDS chữ, mỗi bài tối đa 1 comment
có tag ở đầu và 1 comment có tag ở cuối (còn lại tag nằm giữa câu).
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

import httpx
from loguru import logger

from app.config import get_settings
from app.ai.prompts import (
    ANGLES, BANNED_PATTERNS, BATCH_USER_PROMPT, COUNT_RULE_BATCH, COUNT_RULE_SINGLE, SOURCE_DESC, SYSTEM_PROMPT, TAG_PLACEHOLDER, TEMPLATES,
    TOPIC_KEYWORDS, USER_PROMPT, PAGE_ANGLES, PAGE_BANNED_PATTERNS, PAGE_SYSTEM_PROMPT, PAGE_TEMPLATES,
)

# voice: "customer" = giọng người dùng (acc comment bằng trình duyệt); "page" = giọng chính Page (comment API)
VOICES = ("customer", "page")

GEMINI_FALLBACK_MODELS = ["gemini-flash-latest", "gemini-2.5-flash"]
GROQ_FALLBACK_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
HTTP_TIMEOUT = 25          # gemini-flash-latest hay quá tải: chờ lâu thì chuyển model khác
MAX_EMOJI = 2
SIMILARITY_LIMIT = 0.6           # giống >= 60% so với comment đã có -> loại (plan 5.2a: trước là 0.75)
SAME_OPENING_WORDS = 3           # mở đầu bằng cùng 3 chữ với comment đã có -> loại
PAGE_SELF = "bên em"             # comment của Page lỡ có {TAG} -> thay bằng cách Page tự xưng
MIN_OWN_LEN = 20                 # phần chữ tự viết (không tính tên Page) tối thiểu bao nhiêu ký tự
TRIES_PER_MODEL = 2

_BANNED_RE = [re.compile(p, re.I) for p in BANNED_PATTERNS]
_PAGE_BANNED_RE = [re.compile(p, re.I) for p in PAGE_BANNED_PATTERNS]
# Từ viết hoa giữa chữ hợp lệ (tên hãng / sản phẩm): không tách
_CAMEL_OK = {"vietjet", "airasia", "jetstar", "tiktok", "youtube", "wechat", "paypal", "iphone", "ipad", "esim", "evisa",
             "vietravel", "booking.com", "traveloka", "skyteam", "macbook", "airpods", "heybay", "heyday"}
_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U00002B00-\U00002BFF\U0001F000-\U0001F2FF]"
)
_PREFIX_RE = re.compile(r"^\s*(?:bình luận|comment)\s*[:：-]\s*", re.I)
# Model hay viết sai placeholder: {tag}, [TAG], @TAG, {Tag} ...
_TAG_VARIANTS_RE = re.compile(r"[\{\[]\s*tag\s*[\}\]]|@tag\b", re.I)


@dataclass
class CommentResult:
    text: str
    provider: str            # gemini | groq | template
    model: str = ""
    attempts: list[str] = field(default_factory=list)   # lý do các lần bị loại (để log/debug)


class _ProviderError(Exception):
    """Lỗi gọi API (mạng, key, model không tồn tại...) -> chuyển model/AI khác."""


# ------------------------------------------------------------------ làm sạch + kiểm tra
def _fix_joined(text: str) -> str:
    """AI hay dính chữ: 'điMỹ' -> 'đi Mỹ'. Chỉ tách khi trước chữ hoa có >= 2 chữ thường và từ không phải tên hãng."""
    def fix_word(w: str) -> str:
        if w.lower().strip(".,!?…:;()\"'") in _CAMEL_OK:
            return w
        out, run = [], 0
        for ch in w:
            if ch.isupper() and run >= 2:
                out.append(" ")
            out.append(ch)
            run = run + 1 if ch.islower() else 0
        return "".join(out)
    return " ".join(fix_word(w) for w in text.split(" "))


def _clean(raw: str) -> str:
    lines = [_PREFIX_RE.sub("", ln).strip() for ln in (raw or "").splitlines()]
    lines = [ln for ln in lines if ln]
    if not lines:
        return ""
    # Model đôi khi trả nhiều dòng: lấy dòng có tag, không có thì dòng dài nhất
    tagged = [ln for ln in lines if _TAG_VARIANTS_RE.search(ln) or TAG_PLACEHOLDER in ln]
    text = (tagged or sorted(lines, key=len, reverse=True))[0]
    text = text.strip().strip('"“”\'').strip()
    text = _TAG_VARIANTS_RE.sub(TAG_PLACEHOLDER, text)
    return _fix_joined(" ".join(text.split()))


def _rendered_len(text: str, page_name: str) -> int:
    return len(text.replace(TAG_PLACEHOLDER, "@" + page_name))


def _similar(a: str, b: str) -> float:
    norm = lambda s: re.sub(r"\W+", " ", s.replace(TAG_PLACEHOLDER, "").lower()).strip()
    return SequenceMatcher(None, norm(a), norm(b)).ratio()


def wants_tag(text: str | None) -> bool:
    """Comment này có định tag Page không (comment của Page thì không — plan 5.2a)."""
    return TAG_PLACEHOLDER in (text or "")


def tag_position(text: str | None) -> str | None:
    """start | middle | end (bỏ qua dấu câu / emoji); None = không có tag."""
    if not wants_tag(text):
        return None
    before, _, after = text.partition(TAG_PLACEHOLDER)
    if not re.search(r"\w", before):
        return "start"
    if not re.search(r"\w", after):
        return "end"
    return "middle"


def _opening(text: str) -> str:
    words = re.sub(r"[\W_]+", " ", text.replace(TAG_PLACEHOLDER, " ").lower()).split()
    return " ".join(words[:SAME_OPENING_WORDS]) if len(words) >= SAME_OPENING_WORDS else ""


def validate_comment(text: str, existing: list[str], page_name: str, voice: str = "customer") -> str | None:
    """None = đạt. Ngược lại trả về lý do bị loại."""
    s = get_settings()
    n_tag = text.count(TAG_PLACEHOLDER)
    if voice == "page":
        if n_tag or re.search(r"@\w", text):
            return "comment của Page không tự tag Page"
    elif n_tag != 1:
        return f"cần đúng 1 {TAG_PLACEHOLDER}, có {n_tag}"
    own = re.sub(r"[\W_]+", " ", text.replace(TAG_PLACEHOLDER, "")).strip()
    if len(own) < MIN_OWN_LEN:
        return f"phần chữ ngoài tag quá ngắn ({len(own)} < {MIN_OWN_LEN})"
    if not re.match(r"[\w{]", text.lstrip()):
        return "mở đầu bằng ký tự lạ"
    length = _rendered_len(text, page_name)
    if not (s.COMMENT_MIN_LEN <= length <= s.COMMENT_MAX_LEN):
        return f"độ dài {length} ngoài {s.COMMENT_MIN_LEN}-{s.COMMENT_MAX_LEN}"
    n_emoji = len(_EMOJI_RE.findall(text))
    if n_emoji > MAX_EMOJI:
        return f"{n_emoji} emoji (tối đa {MAX_EMOJI})"
    for rx in _BANNED_RE:
        if m := rx.search(text.replace(TAG_PLACEHOLDER, "")):
            return f"chứa từ cấm '{m.group(0)}'"
    if voice == "page":
        for rx in _PAGE_BANNED_RE:
            if m := rx.search(text):
                return f"giọng khách, không hợp comment của Page ('{m.group(0)}')"
    pos, opening = tag_position(text), _opening(text)
    for old in existing:
        if not old:
            continue
        if (r := _similar(text, old)) >= SIMILARITY_LIMIT:
            return f"giống comment đã có {r:.0%}"
        if opening and opening == _opening(old):
            return f"mở đầu giống comment đã có ('{opening}')"
        if pos in ("start", "end") and tag_position(old) == pos:
            return f"tag ở {'đầu' if pos == 'start' else 'cuối'} câu như comment đã có"
    return None


_ADD_TAG = [                          # model quên tag -> gắn thêm (vị trí, mẫu)
    ("middle", "{base}, để mình hỏi {tag} thêm nha"),
    ("middle", "{base}, chắc mình nhắn {tag} hỏi thêm"),
    ("end", "{base} — cảm ơn {tag}"),
]


def _ensure_tag(text: str, voice: str = "customer", existing: list[str] | None = None) -> str:
    """Giọng khách quên tag -> gắn thêm, ưu tiên vị trí chưa có ở bài (không dồn hết về cuối câu).
    Giọng Page: bỏ tag (Page không tự tag mình) -> thay bằng cách Page tự xưng."""
    if voice == "page":
        return text.replace(TAG_PLACEHOLDER, PAGE_SELF)
    if TAG_PLACEHOLDER in text:
        return text
    if not re.search(r"\w", text):
        return ""                    # dòng rỗng / chỉ có dấu -> bỏ, không gắn tag vào khoảng trống
    taken = {tag_position(e) for e in existing or []}
    options = [tpl for pos, tpl in _ADD_TAG if pos == "middle" or pos not in taken]
    return random.choice(options).format(base=text.rstrip(" .!"), tag=TAG_PLACEHOLDER)


# ------------------------------------------------------------------ gọi AI
def _build_prompts(post_text: str, post_source: str, page_name: str, existing: list[str],
                   k: int = 1, voice: str = "customer") -> tuple[str, str]:
    s = get_settings()
    # chừa chỗ cho phần tag (tên Page) trong giới hạn độ dài
    room = max(s.COMMENT_MIN_LEN + 10, s.COMMENT_MAX_LEN - len(page_name) - 20)
    count_rule = COUNT_RULE_SINGLE if k == 1 else COUNT_RULE_BATCH.format(k=k)
    sys_tpl = PAGE_SYSTEM_PROMPT if voice == "page" else SYSTEM_PROMPT
    system = sys_tpl.format(min_len=s.COMMENT_MIN_LEN, max_len=room, tag=TAG_PLACEHOLDER,
                            page_name=page_name, count_rule=count_rule)
    existing_txt = "\n".join(f"- {e}" for e in existing[-10:]) or "(chưa có)"
    user = USER_PROMPT.format(
        source_desc=SOURCE_DESC.get(post_source, "bài đăng trên Facebook").format(page_name=page_name),
        post_text=(post_text or "(bài chỉ có ảnh/video, không có chữ)")[:1500],
        existing=existing_txt,
        angle=random.choice(PAGE_ANGLES if voice == "page" else ANGLES),
    )
    return system, user


def _call_gemini(model: str, system: str, user: str) -> str:
    s = get_settings()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"temperature": 1.0, "maxOutputTokens": 2048},
    }
    try:
        r = httpx.post(url, params={"key": s.GEMINI_API_KEY}, json=body, timeout=HTTP_TIMEOUT)
    except httpx.HTTPError as e:
        raise _ProviderError(f"mạng: {e}") from e
    if r.status_code != 200:
        raise _ProviderError(f"HTTP {r.status_code}: {r.text[:150]}")
    try:
        parts = r.json()["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts if not p.get("thought"))
    except (KeyError, IndexError) as e:
        raise _ProviderError(f"phản hồi lạ: {r.text[:150]}") from e


def _call_groq(model: str, system: str, user: str) -> str:
    s = get_settings()
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 1.0,
        "max_tokens": 2048,
    }
    if model.startswith("openai/gpt-oss"):
        body["reasoning_effort"] = "low"
    try:
        r = httpx.post("https://api.groq.com/openai/v1/chat/completions", json=body, timeout=HTTP_TIMEOUT,
                       headers={"Authorization": f"Bearer {s.GROQ_API_KEY}"})
    except httpx.HTTPError as e:
        raise _ProviderError(f"mạng: {e}") from e
    if r.status_code != 200:
        raise _ProviderError(f"HTTP {r.status_code}: {r.text[:150]}")
    try:
        return r.json()["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError) as e:
        raise _ProviderError(f"phản hồi lạ: {r.text[:150]}") from e


def _providers() -> list[tuple[str, callable, list[str]]]:
    s = get_settings()
    out = []
    if s.GEMINI_API_KEY:
        out.append(("gemini", _call_gemini, list(dict.fromkeys([s.GEMINI_MODEL, *GEMINI_FALLBACK_MODELS]))))
    if s.GROQ_API_KEY:
        out.append(("groq", _call_groq, list(dict.fromkeys([s.GROQ_MODEL, *GROQ_FALLBACK_MODELS]))))
    return out


# ------------------------------------------------------------------ mẫu dự phòng
def detect_topic(post_text: str) -> str:
    low = (post_text or "").lower()
    scores = {t: sum(low.count(k) for k in kws) for t, kws in TOPIC_KEYWORDS.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else "chung"


def _template(post_text: str, existing: list[str], page_name: str, voice: str = "customer") -> str:
    if voice == "page":
        pool = list(PAGE_TEMPLATES)
    else:
        topic = detect_topic(post_text)
        pool = TEMPLATES[topic] + TEMPLATES["chung"]
    random.shuffle(pool)
    for t in pool:
        if validate_comment(t, existing, page_name, voice) is None:
            return t
    return pool[0]    # hết mẫu khác nhau: vẫn trả về (chỗ gọi sẽ thấy trùng trong log)


# ------------------------------------------------------------------ hàm chính
def generate_comment_detailed(post_text: str, post_source: str = "heyday_page", page_name: str | None = None,
                              existing: list[str] | None = None, voice: str = "customer") -> CommentResult:
    s = get_settings()
    page_name = page_name or s.TAG_PAGE_NAME
    existing = [e for e in (existing or []) if e]
    attempts: list[str] = []

    for provider, call, models in _providers():
        for model in models:
            model_dead = False
            for _ in range(TRIES_PER_MODEL):
                system, user = _build_prompts(post_text, post_source, page_name, existing, voice=voice)
                try:
                    raw = call(model, system, user)
                except _ProviderError as e:
                    attempts.append(f"{provider}/{model}: {e}")
                    logger.debug(f"comment_gen {provider}/{model} lỗi: {e}")
                    model_dead = True
                    break
                text = _ensure_tag(_clean(raw), voice, existing)
                reason = validate_comment(text, existing, page_name, voice)
                if reason is None:
                    return CommentResult(text, provider, model, attempts)
                attempts.append(f"{provider}/{model}: loại ({reason}): {text[:80]}")
                logger.debug(f"comment_gen {provider}/{model} bị loại: {reason} | {text}")
            if not model_dead:
                break       # model chạy được nhưng 2 lần đều không qua luật -> sang AI khác

    text = _template(post_text, existing, page_name, voice)
    return CommentResult(text, "template", "", attempts)


_NUMBERING_RE = re.compile(r"^\s*(?:\d+\s*[.)\-:]|[-•*–])\s*")


def _build_batch_user(post_text: str, post_source: str, page_name: str, existing: list[str], k: int,
                      voice: str = "customer") -> str:
    base = PAGE_ANGLES if voice == "page" else ANGLES
    angles = random.sample(base, k) if k <= len(base) else [random.choice(base) for _ in range(k)]
    return BATCH_USER_PROMPT.format(
        source_desc=SOURCE_DESC.get(post_source, "bài đăng trên Facebook").format(page_name=page_name),
        post_text=(post_text or "(bài chỉ có ảnh/video, không có chữ)")[:1500],
        existing="\n".join(f"- {e}" for e in existing[-10:]) or "(chưa có)",
        k=k,
        angles="\n".join(f"- {a}" for a in angles),
    ).replace("như {k} người khác nhau viết".format(k=k), "mỗi câu một ý khác nhau" if voice == "page" else "như {k} người khác nhau viết".format(k=k))


def generate_comment_batch(post_text: str, post_source: str = "heyday_page", k: int = 3,
                           existing: list[str] | None = None, page_name: str | None = None,
                           voice: str = "customer") -> list[CommentResult]:
    """
    Sinh k comment khác nhau cho 1 bài, ưu tiên 1 LẦN gọi AI (mỗi dòng 1 comment).
    Thiếu (bị luật lọc loại) thì bù bằng AI khác, cuối cùng bù từng cái một (generate_comment_detailed -> mẫu).
    """
    s = get_settings()
    page_name = page_name or s.TAG_PAGE_NAME
    existing = [e for e in (existing or []) if e]
    out: list[CommentResult] = []
    attempts: list[str] = []
    taken = lambda: existing + [o.text for o in out]

    for provider, call, models in _providers():
        for model in models:
            want = k - len(out)
            system, _ = _build_prompts(post_text, post_source, page_name, existing, k=want, voice=voice)
            user = _build_batch_user(post_text, post_source, page_name, taken(), want, voice)
            try:
                raw = call(model, system, user)
            except _ProviderError as e:
                attempts.append(f"{provider}/{model}: {e}")
                logger.debug(f"comment_gen batch {provider}/{model} lỗi: {e}")
                continue                      # model lỗi -> model dự phòng
            for line in (raw or "").splitlines():
                text = _ensure_tag(_clean(_NUMBERING_RE.sub("", line)), voice, taken())
                if len(text) < 10:
                    continue
                reason = validate_comment(text, taken(), page_name, voice)
                if reason is None:
                    out.append(CommentResult(text, provider, model, list(attempts)))
                    if len(out) >= k:
                        return out
                else:
                    attempts.append(f"{provider}/{model}: loại ({reason}): {text[:80]}")
            break                             # model chạy được: thiếu thì thử AI kế tiếp
        if len(out) >= k:
            return out

    while len(out) < k:                       # bù từng cái (AI đơn lẻ -> mẫu)
        out.append(generate_comment_detailed(post_text, post_source, page_name, taken(), voice))
    return out


def generate_comment(post_text: str, post_source: str = "heyday_page", page_name: str | None = None,
                     existing: list[str] | None = None) -> str:
    return generate_comment_detailed(post_text, post_source, page_name, existing).text


def render_for_display(text: str, page_name: str | None = None) -> str:
    """Thay placeholder bằng '@Tên Page' để xem trước / log."""
    return text.replace(TAG_PLACEHOLDER, "@" + (page_name or get_settings().TAG_PAGE_NAME))
