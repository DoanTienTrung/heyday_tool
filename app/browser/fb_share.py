"""
Share bài gốc của Page vào Group.
Luồng:
1. Mở URL bài viết
   - Bài thường: modal bài viết -> tìm nút Chia sẻ (data-ad-rendering-role / sprite / aria / hình dạng hàng)
   - Reel (/reel/): trình xem toàn màn hình -> tìm nút Chia sẻ trong cột dọc (data-ad-rendering-role / SVG path / aria),
     chọn nút TRONG màn hình & gần tâm nhất (FB tải sẵn reel kế tiếp)
2. Chờ đúng modal 'Chia sẻ' -> bấm nút 'Nhóm'
3. Gõ tên nhóm vào ô tìm kiếm (CHỈ trong dialog, loại thanh tìm kiếm chung của FB)
   -> bấm kết quả đầu tiên KHỚP tên nhóm -> modal 'Tạo bài viết'
4. Tìm nút 'Đăng' NẰM TRONG modal 'Tạo bài viết', chờ hết disabled -> bấm
5. Bắt toast 'Đã chia sẻ lên nhóm của bạn' -> lấy permalink từ 'Xem bài viết'
   (fallback: vào group, tìm bài cấp ngoài có tên Page gốc -> hover link -> lấy permalink)
"""
import re
from pathlib import Path
from urllib.parse import urljoin
from loguru import logger

from app.browser.context import use_page
from app.browser.fb_account_check import detect_checkpoint

DEBUG_DIR = Path("test/debug")
DEBUG_DIR.mkdir(exist_ok=True, parents=True)

# Vị trí icon Share trong sprite của FB (lấy từ DevTools). Có thể đổi khi FB cập nhật icon.
SHARE_ICON_SPRITE_POS = "0px -588px"

# Đầu chuỗi 'd' của SVG path icon Share trên trang Reel (lấy từ DevTools). Có thể đổi khi FB cập nhật icon.
REEL_SHARE_SVG_PATH_PREFIX = "M12.863 3.156"

# Permalink bài trong group: /groups/<id hoặc slug>/posts/<số> hoặc /permalink/<số>
GROUP_POST_LINK_RE = re.compile(r"/groups/[^/?#]+/(?:posts|permalink)/(\d+)")

# Khung bài viết trong feed: FB dùng aria-posinset cho feed unit, role=article cho bài/bình luận
FEED_POST_SELECTOR = 'div[aria-posinset], div[role="article"]'

# Toast sau khi đăng thành công
TOAST_TEXT_RE = r"Đã chia sẻ lên nhóm|Shared to (your )?group"
TOAST_LINK_RE = r"^\s*(Xem bài viết|View post)\s*$"

# Group bật "duyệt bài": FB hiện banner "Đang chờ quản trị viên phê duyệt - 1 bài viết"
PENDING_APPROVAL_RE = re.compile(
    r"đang chờ[^.\n]{0,40}phê duyệt|chờ[^.\n]{0,40}duyệt|"
    r"pending (admin )?approval|awaiting (admin )?approval|waiting for (admin )?approval",
    re.I,
)

# Ô tìm nhóm trong modal chọn nhóm. LOẠI thanh tìm kiếm chung của FB trên header.
_NOT_GLOBAL_SEARCH = ':not([aria-label*="Tìm kiếm trên Facebook" i]):not([aria-label*="Search Facebook" i])'
GROUP_SEARCH_INPUT_SEL = ", ".join(
    f"{base}{_NOT_GLOBAL_SEARCH}"
    for base in (
        'input[placeholder*="nhóm" i]',
        'input[placeholder*="group" i]',
        'input[aria-label*="nhóm" i]',
        'input[aria-label*="group" i]',
        'input[type="search"]',
    )
)


async def _debug(page, name: str, full_page: bool = False):
    # full_page=True không chụp được phần cuộn BÊN TRONG modal -> mặc định False
    try:
        await page.screenshot(path=str(DEBUG_DIR / f"{name}.png"), full_page=full_page)
    except Exception:
        pass


async def _wait_idle(page, timeout: int = 15000):
    try:
        await page.wait_for_load_state("networkidle", timeout=timeout)
    except Exception:
        pass


async def _dump_dialogs(page):
    """Log text đầu của mọi dialog/menu đang mở."""
    dialogs = page.locator('div[role="dialog"]:visible, div[role="menu"]:visible')
    try:
        cnt = await dialogs.count()
    except Exception:
        return
    for i in range(cnt):
        try:
            d = dialogs.nth(i)
            role = await d.get_attribute("role")
            txt = (await d.inner_text())[:150].replace("\n", " | ")
            logger.debug(f"{role}[{i}]: {txt}")
        except Exception:
            pass


async def _log_icon_buttons(scope):
    """Log các nút có icon (toạ độ, aria-label, text) để tìm selector thật khi bị lỗi."""
    try:
        rows = await scope.evaluate("""(root) => Array.from(
                root.querySelectorAll('div[role="button"], span[role="button"], button'))
            .filter(b => { const r = b.getBoundingClientRect();
                           return r.width > 0 && r.height > 0 && b.querySelector('svg, i, img'); })
            .slice(0, 80)
            .map(b => { const r = b.getBoundingClientRect();
                return 'y=' + Math.round(r.top) + ' x=' + Math.round(r.left) +
                       ' | aria=' + (b.getAttribute('aria-label') || '') +
                       ' | text=' + (b.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 30); })""")
        for r in rows:
            logger.debug(f"icon_btn {r}")
    except Exception:
        pass


async def _get_post_dialog(page):
    dialogs = page.locator('div[role="dialog"]:visible')
    cnt = await dialogs.count()
    if cnt == 0:
        return None
    for i in range(cnt - 1, -1, -1):
        d = dialogs.nth(i)
        try:
            box = await d.bounding_box()
            if box and box["width"] >= 400 and box["height"] >= 300:
                txt = (await d.inner_text()).lower()
                if "những người đã chia sẻ" in txt or "people who shared" in txt:
                    continue
                return d
        except Exception:
            continue
    return dialogs.last


async def _find_share_button_in_dialog(dialog):
    """
    Tìm nút Chia sẻ của BÀI VIẾT (không phải của bình luận / ô nhập bình luận).
    Thứ tự (bền nhất trước):
      A. div[data-ad-rendering-role="share_button"] -> nút bao ngoài
      B. Icon sprite Share (background-position) -> nút bao ngoài
      C. aria-label (vd: "Chia sẻ bài viết của <Page>, 2 lượt chia sẻ")
      D. text "Chia sẻ"/"Share"
      E. Hình dạng: hàng nút icon + số (👍 3  💬 10  ↗ 1) -> nút THỨ 3 từ trái
    Phần tử trả về được gắn data-share-how để log biết bước nào đã bắt được.

    Lưu ý: Locator.evaluate_handle(fn, arg) gọi fn(element, arg)
    -> tham số 1 là chính dialog, tham số 2 là SHARE_ICON_SPRITE_POS.
    """
    if dialog is None:
        return None

    handle = await dialog.evaluate_handle("""(root, spritePos) => {
        const visible = el => {
            const r = el.getBoundingClientRect();
            const st = window.getComputedStyle(el);
            return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
        };
        const lab = b => (b.getAttribute('aria-label') || '').trim().toLowerCase();
        const txt = b => (b.innerText || '').trim().toLowerCase();
        const NUM = /^[\\d.,\\s]*(k|m|n|tr)?$/i;          // "", "3", "10", "1,2K", "1,2 N"
        const inComment = el => !!el.closest(
            '[role="article"][aria-label*="bình luận" i], [role="article"][aria-label*="comment" i], ' +
            '[role="article"][aria-label*="trả lời" i], [role="article"][aria-label*="reply" i]'
        );
        // Loại các nút nằm ngang hàng với ô nhập bình luận (emoji, camera, GIF, sticker...)
        const boxes = Array.from(root.querySelectorAll('[role="textbox"], [contenteditable="true"]'))
            .map(t => t.getBoundingClientRect()).filter(r => r.height > 0);
        const inComposerRow = b => {
            const r = b.getBoundingClientRect();
            return boxes.some(t => r.top < t.bottom && r.bottom > t.top);
        };
        const ok = b => b && visible(b) && !inComment(b) && !inComposerRow(b);
        const byTop = (a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top;
        const mark = (b, how) => { b.dataset.shareHow = how; return b; };
        // Từ một phần tử bên trong -> nút bấm được bao ngoài
        const clickableOf = el =>
            el.closest('div[role="button"], span[role="button"], button, a[role="link"]') ||
            (el.parentElement && el.parentElement.parentElement) || el.parentElement;

        // A. Thuộc tính ngữ nghĩa của FB (div rỗng 0x0 -> phải lấy phần tử cha để kiểm tra/click)
        const fromRole = Array.from(root.querySelectorAll('[data-ad-rendering-role="share_button"]'))
            .map(clickableOf)
            .filter(ok)
            .sort(byTop);
        if (fromRole.length) return mark(fromRole[0], 'data-ad-rendering-role');

        // B. Icon sprite Share
        const fromIcon = Array.from(root.querySelectorAll('i[data-visualcompletion="css-img"]'))
            .filter(i => (i.style.backgroundPosition || '').replace(/\\s+/g, ' ').trim() === spritePos)
            .map(clickableOf)
            .filter(b => ok(b) && NUM.test((b.innerText || '').trim()))
            .sort(byTop);
        if (fromIcon.length) return mark(fromIcon[0], 'sprite');

        const all = Array.from(root.querySelectorAll('div[role="button"], span[role="button"], button')).filter(ok);

        // C. aria-label
        for (const b of all) {
            const al = lab(b);
            if (al === 'chia sẻ' || al === 'share' ||
                al.startsWith('chia sẻ bài viết') || al.startsWith('share post') ||
                al.includes('gửi cho bạn bè') || al.includes('gửi nội dung này') ||
                al.includes('send this to friends')) return mark(b, 'aria');
        }
        // D. text đúng "Chia sẻ" / "Share"
        for (const b of all) {
            const t = txt(b);
            if (t === 'chia sẻ' || t === 'share') return mark(b, 'text');
        }

        // E. Hình dạng: hàng nút icon + số
        const iconBtns = all.filter(b =>
            b.querySelector('svg, i, img') && NUM.test((b.innerText || '').trim()));
        const rows = [];
        for (const b of iconBtns) {
            const r = b.getBoundingClientRect();
            const cy = r.top + r.height / 2;
            let row = rows.find(x => Math.abs(x.cy - cy) < 10);
            if (!row) { row = { cy, items: [] }; rows.push(row); }
            row.items.push(b);
        }
        rows.sort((a, b) => a.cy - b.cy);   // từ trên xuống: thanh của bài viết đứng trước bình luận
        for (const row of rows) {
            const items = row.items.filter(x => !row.items.some(y => y !== x && y.contains(x)));
            if (items.length < 3) continue;
            items.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
            const first3 = items.slice(0, 3);
            const spread = first3[2].getBoundingClientRect().left - first3[0].getBoundingClientRect().left;
            const hasNumber = first3.some(x => /\\d/.test(x.innerText || ''));
            if (spread > 450 || !hasNumber) continue;
            return mark(first3[2], 'row-shape');   // Thích, Bình luận, CHIA SẺ
        }
        return null;
    }""", SHARE_ICON_SPRITE_POS)
    return handle.as_element()


async def _find_reel_share_button(page, tries: int = 12):
    """
    Tìm nút Chia sẻ trên trang Reel (cột nút dọc bên phải video).
    Chỉ chọn nút NẰM TRONG màn hình và GẦN TÂM màn hình nhất,
    vì FB thường tải sẵn reel kế tiếp (cũng có nút Share) trong DOM.
    Phần tử bấm phải NHỎ (<= 160px) để không leo lên nhầm khung video.
    """
    js = """(svgPrefix) => {
        const visible = el => {
            const r = el.getBoundingClientRect();
            const st = window.getComputedStyle(el);
            return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
        };
        const inView = el => {
            const r = el.getBoundingClientRect();
            return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth;
        };
        const small = el => {
            const r = el.getBoundingClientRect();
            return r.width <= 160 && r.height <= 160;
        };
        const cx = innerWidth / 2, cy = innerHeight / 2;
        const dist = el => {
            const r = el.getBoundingClientRect();
            return Math.hypot(r.left + r.width / 2 - cx, r.top + r.height / 2 - cy);
        };
        // Đi lên từ icon tới phần tử bấm được, nhưng KHÔNG vượt quá kích thước nút
        const clickableOf = el => {
            const btn = el.closest('[role="button"], button, a');
            if (btn && small(btn)) return btn;
            let cur = el, best = el;
            for (let k = 0; k < 4 && cur && cur.parentElement; k++) {
                cur = cur.parentElement;
                if (small(cur)) best = cur; else break;
            }
            return best;
        };
        const mark = (b, how) => { b.dataset.shareHow = how; return b; };
        const pick = arr => arr
            .filter(b => b && visible(b) && inView(b) && small(b))
            .sort((a, b) => dist(a) - dist(b))[0];

        // A. data-ad-rendering-role (phòng khi Reel cũng có)
        let b = pick(Array.from(document.querySelectorAll('[data-ad-rendering-role="share_button"]')).map(clickableOf));
        if (b) return mark(b, 'reel:data-ad-rendering-role');

        // B. Dấu vân tay SVG path của icon Share
        b = pick(Array.from(document.querySelectorAll('svg path'))
            .filter(p => (p.getAttribute('d') || '').startsWith(svgPrefix))
            .map(p => clickableOf(p.closest('svg'))));
        if (b) return mark(b, 'reel:svg-path');

        // C. aria-label
        b = pick(Array.from(document.querySelectorAll('[role="button"][aria-label], button[aria-label]'))
            .filter(x => {
                const al = (x.getAttribute('aria-label') || '').trim().toLowerCase();
                return al === 'chia sẻ' || al === 'share' || al.startsWith('chia sẻ ') || al.startsWith('share ');
            }));
        if (b) return mark(b, 'reel:aria');

        return null;
    }"""
    for _ in range(tries):
        handle = await page.evaluate_handle(js, REEL_SHARE_SVG_PATH_PREFIX)
        el = handle.as_element()
        if el:
            return el
        await page.wait_for_timeout(800)   # UI reel tải chậm hơn video
    return None


async def _bring_into_view(page, el) -> bool:
    """Cuộn nút ra giữa khung nhìn và xác nhận nó không bị phần tử khác che."""
    try:
        await el.evaluate("""n => (n.closest('[role="button"], button') || n)
            .scrollIntoView({block: 'center', inline: 'nearest'})""")
    except Exception:
        return False
    await page.wait_for_timeout(400)
    try:
        return await el.evaluate("""n => {
            const b = n.closest('[role="button"], button') || n;
            const r = b.getBoundingClientRect();
            if (!r.width || !r.height) return false;
            const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
            if (cx < 0 || cy < 0 || cx > innerWidth || cy > innerHeight) return false;
            const top = document.elementFromPoint(cx, cy);
            return !!top && (top === b || b.contains(top));
        }""")
    except Exception:
        return False


async def _scroll_dialog_to_action_bar(page, dialog, max_steps: int = 15):
    """Tìm nút Chia sẻ trong DOM trước; chỉ cuộn dần khi chưa thấy. Trả về nút hoặc None."""
    box = await dialog.bounding_box()
    vp = page.viewport_size or {"width": 1280, "height": 720}
    if box:
        x = min(box["x"] + box["width"] / 2, vp["width"] - 5)
        y = min(box["y"] + box["height"] / 2, vp["height"] - 5)
        await page.mouse.move(x, y)

    for _ in range(max_steps + 1):
        btn = await _find_share_button_in_dialog(dialog)
        if btn:
            if not await _bring_into_view(page, btn):
                # Đã đúng nút nhưng có thể bị che -> _click_safely vẫn có fallback JS click
                logger.debug("share_btn tìm thấy nhưng có thể bị che")
            return btn
        await page.mouse.wheel(0, 250)      # bước nhỏ để nội dung kịp render
        await page.wait_for_timeout(700)

    await _log_icon_buttons(dialog)
    return None


async def _click_safely(page, el):
    try:
        await el.click(timeout=5000)
        return True
    except Exception:
        try:
            await el.evaluate("node => (node.closest('[role=\"button\"], button, a') || node).click()")
            return True
        except Exception:
            return False


async def _find_share_modal(page, timeout: int = 10000):
    """Chờ đúng modal 'Chia sẻ'. KHÔNG có fallback: không thấy thì trả None."""
    dlg = page.locator('div[role="dialog"]').filter(
        has_text=re.compile(r"Chia sẻ lên|Gửi bằng Messenger|Share to|Send in Messenger", re.I)
    ).last
    try:
        await dlg.wait_for(state="visible", timeout=timeout)
        return dlg
    except Exception:
        return None


NHOM_TEXT_RE = re.compile(r"^\s*(Nhóm|Groups?|Chia sẻ lên nhóm|Share to a group)\s*$", re.I)
NHOM_ARIA_SEL = '[aria-label="Nhóm"], [aria-label="Groups"], [aria-label="Group"], [aria-label="Chia sẻ lên nhóm"]'

# JS: tìm phần tử HIỂN THỊ có chữ đúng 'Nhóm' trong các dialog đang mở, ưu tiên dialog trên cùng (cuối DOM).
_JS_FIND_NHOM = r"""(re_src) => {
  const re = new RegExp(re_src, 'i');
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
           r.top < innerHeight && r.left < innerWidth && s.visibility !== 'hidden' && s.display !== 'none'; };
  const dialogs = Array.from(document.querySelectorAll('div[role="dialog"]'))
    .filter(d => vis(d) && /Chia sẻ lên|Share to/i.test(d.innerText || '')).reverse();
  for (const d of dialogs) {
    for (const el of d.querySelectorAll('span, div, a')) {
      if (el.children.length > 1) continue;
      if (!re.test((el.innerText || '').trim()) || !vis(el)) continue;
      const r = el.getBoundingClientRect();
      return {x: r.left + r.width / 2, y: r.top + r.height / 2, text: el.innerText.trim()};
    }
  }
  return null;
}"""


async def _first_visible(page, loc, limit: int = 15):
    """
    Trả về phần tử ĐANG HIỂN THỊ và NẰM TRONG MÀN HÌNH đầu tiên của locator
    (bỏ qua bản ẩn / bản đẩy ra ngoài màn hình mà FB render sẵn).
    """
    try:
        n = min(await loc.count(), limit)
    except Exception:
        return None
    vp = page.viewport_size or {"width": 1366, "height": 768}
    for i in range(n):
        el = loc.nth(i)
        try:
            if not await el.is_visible():
                continue
            box = await el.bounding_box()
            if not box or box["width"] <= 0 or box["height"] <= 0:
                continue
            cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            if 0 <= cx <= vp["width"] and 0 <= cy <= vp["height"]:
                return el
        except Exception:
            continue
    return None


async def _log_nhom_candidates(share_dialog):
    """Ghi lại các ứng viên 'Nhóm' (số lượng, hiện/ẩn, toạ độ) để lần sau lỗi biết vì sao."""
    for label, loc in (("text", share_dialog.get_by_text(NHOM_TEXT_RE)),
                       ("aria", share_dialog.locator(NHOM_ARIA_SEL))):
        try:
            n = await loc.count()
            info = []
            for i in range(min(n, 6)):
                el = loc.nth(i)
                info.append(f"{await el.is_visible()}@{await el.bounding_box()}")
            logger.debug(f"nhom candidates [{label}]: count={n} | {info}")
        except Exception as e:
            logger.debug(f"nhom candidates [{label}]: lỗi {e}")


async def _click_nhom_icon(page, share_dialog, timeout_ms: int = 10000):
    """
    Bấm vào icon 'Nhóm' trong modal Chia sẻ.
    Bài viết thường: FB render sẵn bản ẨN của hàng 'Chia sẻ lên' -> phần tử khớp ĐẦU TIÊN có thể bị ẩn,
    nên phải chọn phần tử đang hiển thị (không dùng .first), chờ thêm vì hàng này tải sau.
    """
    candidates = [
        share_dialog.get_by_text("Nhóm", exact=True),
        share_dialog.locator(NHOM_ARIA_SEL),
        share_dialog.get_by_text(NHOM_TEXT_RE),
    ]
    waited = 0
    while waited <= timeout_ms:
        for loc in candidates:
            el = await _first_visible(page, loc)
            if el is not None and await _click_safely(page, el):
                return True
        # Fallback: tự dò trong mọi dialog đang mở rồi click theo toạ độ
        try:
            hit = await page.evaluate(_JS_FIND_NHOM, NHOM_TEXT_RE.pattern)
        except Exception:
            hit = None
        if hit:
            logger.debug(f"nhom via JS: {hit}")
            await page.mouse.click(hit["x"], hit["y"])
            return True
        await page.wait_for_timeout(500)
        waited += 500

    await _log_nhom_candidates(share_dialog)
    return False


async def _select_group(page, group_name: str, uid) -> bool:
    """
    Gõ tên nhóm vào ô tìm kiếm rồi bấm kết quả ĐẦU TIÊN KHỚP tên nhóm.
    - Ô tìm kiếm chỉ được tìm BÊN TRONG dialog đang hiện, và loại thanh 'Tìm kiếm trên Facebook'
      (trên trang Reel thanh này đứng trước trong DOM và bị modal che -> click treo).
    - Không bấm 'kết quả đầu tiên' mù quáng để tránh đăng nhầm nhóm.
    """
    search_dialog = page.locator('div[role="dialog"]:visible').filter(
        has=page.locator(GROUP_SEARCH_INPUT_SEL)
    ).last
    search_input = search_dialog.locator(GROUP_SEARCH_INPUT_SEL).first
    try:
        await search_input.wait_for(state="visible", timeout=8000)
    except Exception:
        logger.debug("Không thấy ô tìm kiếm nhóm trong dialog")
        return False

    try:
        info = await search_input.evaluate(
            "n => 'aria=' + (n.getAttribute('aria-label') || '') + ' | placeholder=' + (n.getAttribute('placeholder') || '')"
        )
        logger.debug(f"group search input: {info}")
    except Exception:
        pass

    try:
        await search_input.click(timeout=5000)
    except Exception:
        # Bị che -> focus bằng JS rồi vẫn gõ được
        await search_input.evaluate("n => n.focus()")
    await search_input.fill("")
    # Gõ từng ký tự để FB (React) nhận sự kiện input và chạy tìm kiếm
    # (Playwright < 1.38: đổi thành search_input.type(group_name, delay=60))
    await search_input.press_sequentially(group_name, delay=60)
    await page.wait_for_timeout(2500)
    await _debug(page, f"share_5_search_group_{uid}")

    name_re = re.compile(re.escape(group_name.strip()), re.I)
    candidates = [
        search_dialog.locator('[role="option"], [role="listitem"], [role="button"], a').filter(has_text=name_re).first,
        search_dialog.get_by_text(name_re).first,
    ]
    for loc in candidates:
        try:
            await loc.wait_for(state="visible", timeout=8000)
        except Exception:
            continue
        try:
            info = (await loc.inner_text()).strip().replace("\n", " | ")[:100]
            logger.debug(f"group result chosen: {info}")
        except Exception:
            pass
        if await _click_safely(page, loc):
            await page.wait_for_timeout(2500)
            await _debug(page, f"share_6_selected_group_{uid}")
            return True

    logger.debug(f"Không thấy kết quả khớp tên nhóm: {group_name}")
    return False


async def _find_post_button(page, timeout: int = 10000):
    """
    Tìm nút 'Đăng' NẰM TRONG modal 'Tạo bài viết' (không chọn dialog theo thứ tự),
    rồi chờ nút hết disabled (FB khoá nút khi đang tải preview).
    """
    compose = page.locator('div[role="dialog"]:visible').filter(
        has_text=re.compile(r"Tạo bài viết|Create post", re.I)
    )
    candidates = [
        compose.locator('[aria-label="Đăng"]:visible, [aria-label="Post"]:visible').first,
        compose.locator('div[role="button"]:visible, button:visible').filter(
            has_text=re.compile(r"^\s*(Đăng|Post)\s*$", re.I)
        ).first,
    ]
    btn = None
    for loc in candidates:
        try:
            await loc.wait_for(state="visible", timeout=timeout // 2)
            btn = loc
            break
        except Exception:
            continue
    if btn is None:
        return None

    # Chờ hết disabled (tối đa ~10s)
    for _ in range(20):
        try:
            disabled = await btn.get_attribute("aria-disabled")
        except Exception:
            disabled = None
        if disabled != "true":
            return btn
        await page.wait_for_timeout(500)
    logger.debug("Nút Đăng vẫn disabled sau 10s")
    return None


def _source_name_from_share_aria(aria: str):
    """'Chia sẻ bài viết của <Tên Page>, 2 lượt chia sẻ' -> '<Tên Page>'. Reel không có tên -> None."""
    m = re.search(r"(?:Chia sẻ bài viết của|Share post by|Share .+? post by)\s+(.+?)(?:,\s*[\d.,]+\s|$)", aria or "", re.I)
    return m.group(1).strip() if m else None


async def _wait_share_toast(page, uid, timeout: int = 12000):
    """
    Chờ toast 'Đã chia sẻ lên nhóm của bạn' sau khi bấm Đăng.
    Trả về (confirmed: bool, permalink: str | None).
    'Xem bài viết' được tìm TRONG CÙNG KHUNG với dòng thông báo, không tìm toàn trang.
    """
    toast_text = page.get_by_text(re.compile(TOAST_TEXT_RE, re.I)).first
    try:
        await toast_text.wait_for(state="visible", timeout=timeout)
    except Exception:
        logger.debug("Không thấy toast 'Đã chia sẻ lên nhóm'")
        return False, None

    await _debug(page, f"share_8_toast_{uid}")

    # Đi lên tối đa 6 cấp từ dòng thông báo tới khung có chứa 'Xem bài viết'
    handle = await toast_text.evaluate_handle("""(node, linkRe) => {
        const re = new RegExp(linkRe, 'i');
        let box = node;
        for (let k = 0; k < 6 && box; k++, box = box.parentElement) {
            const link = Array.from(box.querySelectorAll('a, [role="link"], [role="button"]'))
                .find(el => re.test((el.innerText || '').trim()));
            if (link) return link;
        }
        return null;
    }""", TOAST_LINK_RE)
    link = handle.as_element()
    if not link:
        logger.debug("Có toast nhưng không thấy 'Xem bài viết'")
        return True, None

    # 1) Đọc href trực tiếp
    href = await link.get_attribute("href") or ""
    # 2) Chưa có href thật -> hover rồi đọc lại
    if not GROUP_POST_LINK_RE.search(href):
        try:
            await link.hover(timeout=2000)
            await page.wait_for_timeout(300)
            href = await link.get_attribute("href") or ""
        except Exception:
            pass
    if GROUP_POST_LINK_RE.search(href):
        return True, urljoin("https://www.facebook.com", href.split("?")[0])

    # 3) Là nút không có href -> bấm rồi đọc URL trang
    try:
        await link.click(timeout=5000)
        await page.wait_for_url(re.compile(GROUP_POST_LINK_RE.pattern), timeout=15000)
        m_url = page.url
        if GROUP_POST_LINK_RE.search(m_url):
            return True, m_url.split("?")[0]
    except Exception:
        logger.debug(f"Bấm 'Xem bài viết' không ra permalink (url hiện tại: {page.url})")
    return True, None


async def _log_feed_diagnostics(page, max_items: int = 8):
    """
    Log những gì code THẤY trong feed group: số khung bài, text đầu,
    và các link có '/groups/' bên trong -> để biết vì sao không lấy được permalink.
    """
    try:
        info = await page.evaluate("""(sel) => {
            const all = Array.from(document.querySelectorAll(sel));
            const top = all.filter(n => !(n.parentElement && n.parentElement.closest(sel)));
            return {
                url: location.href,
                n_article: document.querySelectorAll('div[role="article"]').length,
                n_posinset: document.querySelectorAll('div[aria-posinset]').length,
                n_top: top.length,
                items: top.slice(0, %d).map((n, i) => ({
                    i,
                    kind: n.hasAttribute('aria-posinset') ? 'posinset=' + n.getAttribute('aria-posinset') : 'article',
                    text: (n.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 120),
                    links: Array.from(n.querySelectorAll('a[href]'))
                        .map(a => (a.getAttribute('href') || '').slice(0, 140))
                        .filter(h => h.includes('/groups/') || h === '#' || h.startsWith('/'))
                        .slice(0, 8),
                })),
            };
        }""" % max_items, FEED_POST_SELECTOR)
        logger.debug(f"feed url={info['url']} | role=article: {info['n_article']} | "
                     f"aria-posinset: {info['n_posinset']} | top-level: {info['n_top']}")
        for it in info["items"]:
            logger.debug(f"  feed#{it['i']} [{it['kind']}] text={it['text']}")
            for h in it["links"]:
                logger.debug(f"      link: {h}")
    except Exception as e:
        logger.debug(f"feed diagnostics failed: {e}")


async def _get_group_post_link(page, group_url: str, uid, expect_text=None, max_articles: int = 8):
    """
    Mở group (ưu tiên sắp theo mới nhất), tìm bài CẤP NGOÀI (không lồng trong bài khác)
    có chứa expect_text (tên Page gốc), hover các link để FB điền href thật,
    rồi trả về permalink dạng /groups/<id>/posts/<post_id>/ . Không thấy -> None (kèm log chẩn đoán).
    """
    sep = "&" if "?" in group_url else "?"
    await page.goto(f"{group_url}{sep}sorting_setting=CHRONOLOGICAL",
                    wait_until="domcontentloaded", timeout=45000)
    await _wait_idle(page, 20000)
    await page.wait_for_timeout(4000)
    # Cuộn nhẹ để feed kịp tải các bài đầu
    await page.mouse.wheel(0, 800)
    await page.wait_for_timeout(2500)
    await _debug(page, f"share_9_group_{uid}", full_page=True)

    posts = page.locator(FEED_POST_SELECTOR)
    cnt = min(await posts.count(), 60)
    checked = 0
    for i in range(cnt):
        if checked >= max_articles:
            break
        art = posts.nth(i)
        try:
            # Bỏ khung lồng trong khung khác (bình luận, bài gốc nhúng bên trong bài share)
            nested = await art.evaluate(
                "(n, sel) => !!(n.parentElement && n.parentElement.closest(sel))", FEED_POST_SELECTOR
            )
            if nested:
                continue
            checked += 1

            txt = (await art.inner_text()).lower()
            if expect_text and expect_text.lower() not in txt:
                continue

            links = art.locator('a[href]')
            n = min(await links.count(), 25)
            for j in range(n):
                a = links.nth(j)
                href = await a.get_attribute("href") or ""
                if not GROUP_POST_LINK_RE.search(href):
                    # FB thường chỉ điền href thật khi hover link thời gian
                    try:
                        await a.hover(timeout=1500)
                        await page.wait_for_timeout(250)
                        href = await a.get_attribute("href") or ""
                    except Exception:
                        continue
                m = GROUP_POST_LINK_RE.search(href)
                if m:
                    clean = urljoin("https://www.facebook.com", href.split("?")[0])
                    logger.debug(f"permalink found in feed item #{i}: {clean}")
                    return clean
        except Exception:
            continue

    logger.debug(f"Không tìm được permalink (expect_text={expect_text!r}, checked={checked})")
    await _log_feed_diagnostics(page)
    return None


async def share_to_group(account, post_url: str, group: dict, shared=None) -> dict:
    uid = account.fb_uid
    group_name = group["name"]
    group_url = group.get("url") or f"https://www.facebook.com/groups/{group['fb_group_id']}"
    source_name = None   # tên Page gốc, dùng để xác minh bài trong group

    async def checkpoint_result(where: str) -> dict | None:
        """FB bắt xác minh acc -> dừng ngay, worker sẽ chuyển acc sang 'checkpoint'."""
        reason = await detect_checkpoint(page)
        if not reason:
            return None
        await _debug(page, f"share_checkpoint_{uid}")
        logger.warning(f"acc {uid}: Facebook chặn acc ({where}): {reason}")
        return {"success": False, "status": "account_checkpoint", "share_url": None,
                "error": f"Facebook bắt xác minh acc ({where}): {reason}"}

    async with use_page(account, shared) as (page, _):   # shared: phiên chung của cả việc (plan 1.4)
        try:
            # 1. Mở bài gốc
            await page.goto(post_url, wait_until="domcontentloaded", timeout=45000)
            await _wait_idle(page, 20000)
            await page.wait_for_timeout(3500)
            await _debug(page, f"share_1_post_{uid}")
            if cp := await checkpoint_result("mở bài"):
                return cp

            body_low = (await page.inner_text("body")).lower()
            html_low = (await page.content()).lower()
            if "caafbloginhomepageroot" in html_low or ("đăng nhập" in body_low and "quên mật khẩu" in body_low):
                return {"success": False, "status": "not_logged_in", "share_url": None, "error": "login page"}
            if "không xem được nội dung này" in body_low or "content isn't available" in body_low:
                return {"success": False, "status": "post_unavailable", "share_url": None, "error": "cannot view post"}

            # 2. Tìm nút Chia sẻ (Reel và bài thường có giao diện khác nhau)
            is_reel = "/reel/" in page.url
            logger.debug(f"opened url={page.url} | is_reel={is_reel}")

            if is_reel:
                share_btn = await _find_reel_share_button(page)
                await _debug(page, f"share_2_action_bar_{uid}")
                if not share_btn:
                    await _log_icon_buttons(page.locator("body"))
                    return {"success": False, "status": "no_share_button", "share_url": None, "error": "Không tìm thấy nút Chia sẻ trên Reel"}
            else:
                post_dialog = await _get_post_dialog(page)
                if not post_dialog:
                    return {"success": False, "status": "no_post_dialog", "share_url": None, "error": "Không thấy modal bài viết"}

                share_btn = await _scroll_dialog_to_action_bar(page, post_dialog, max_steps=15)
                await _debug(page, f"share_2_action_bar_{uid}")
                if not share_btn:
                    return {"success": False, "status": "no_share_button", "share_url": None, "error": "Không tìm thấy nút Chia sẻ trong bài viết"}

            try:
                share_aria = await share_btn.evaluate(
                    "n => (n.closest('[role=\"button\"], button') || n).getAttribute('aria-label') || ''"
                )
                how = await share_btn.evaluate("n => n.dataset.shareHow || '?'")
                text = await share_btn.evaluate("n => (n.innerText || '').trim().slice(0, 60)")
                box = await share_btn.bounding_box()
                source_name = _source_name_from_share_aria(share_aria)
                logger.debug(f"share_btn chosen: how={how} | aria={share_aria} | text={text} | "
                             f"box={box} | source={source_name}")
            except Exception:
                pass

            await page.wait_for_timeout(300)
            if not await _click_safely(page, share_btn):
                return {"success": False, "status": "click_share_failed", "share_url": None, "error": "Không click được nút Chia sẻ"}

            await page.wait_for_timeout(1500)
            await _debug(page, f"share_3_share_modal_{uid}")

            # 3. Chờ đúng modal Chia sẻ
            share_dialog = await _find_share_modal(page)
            if not share_dialog:
                await _dump_dialogs(page)
                return {"success": False, "status": "no_share_modal", "share_url": None, "error": "Không thấy modal Chia sẻ"}

            # 4. Bấm 'Nhóm'
            if not await _click_nhom_icon(page, share_dialog):
                await _dump_dialogs(page)
                await _debug(page, f"share_4_no_group_icon_{uid}")
                return {"success": False, "status": "no_group_icon", "share_url": None, "error": "Không tìm thấy nút Nhóm trong modal Chia sẻ"}

            await page.wait_for_timeout(2000)
            await _debug(page, f"share_4_after_click_group_{uid}")

            # 5. Tìm & chọn nhóm
            if not await _select_group(page, group_name, uid):
                await _dump_dialogs(page)
                return {"success": False, "status": "group_not_found", "share_url": None, "error": f"Không chọn được nhóm '{group_name}'"}

            # 6. Modal 'Tạo bài viết' -> bấm Đăng
            post_btn = await _find_post_button(page)
            if not post_btn:
                await _dump_dialogs(page)
                await _debug(page, f"share_7_no_post_btn_{uid}")
                return {"success": False, "status": "no_post_button", "share_url": None, "error": "Không thấy nút Đăng (hoặc nút vẫn bị khoá)"}

            try:
                info = await post_btn.evaluate(
                    "n => 'aria=' + (n.getAttribute('aria-label') || '') + ' | text=' + (n.innerText || '').trim().slice(0, 30)"
                )
                logger.debug(f"post_btn chosen: {info}")
            except Exception:
                pass

            if not await _click_safely(page, post_btn):
                return {"success": False, "status": "click_post_failed", "share_url": None, "error": "Không click được nút Đăng"}

            # 7. Bắt toast ngay sau khi Đăng (toast tự tắt sau vài giây)
            confirmed, permalink = await _wait_share_toast(page, uid)
            permalink_from = "toast" if permalink else None
            logger.debug(f"toast confirmed={confirmed} | permalink_from_toast={permalink}")
            await _debug(page, f"share_8_after_post_{uid}")
            if not confirmed and (cp := await checkpoint_result("sau khi bấm Đăng")):
                return cp

            # 8. Fallback: vào group lục feed
            if not permalink:
                permalink = await _get_group_post_link(page, group_url, uid, expect_text=source_name)
                if permalink:
                    permalink_from = "feed"

            if permalink:
                logger.debug(f"permalink_from={permalink_from} | {permalink}")
                return {"success": True, "status": "shared", "share_url": permalink, "error": None}

            # Popup chào mừng sau khi vừa vào group có thể che feed -> đóng trước khi đọc
            for _ in range(2):
                await page.keyboard.press("Escape")
                await page.wait_for_timeout(500)
            if cp := await checkpoint_result("khi mở group kiểm tra"):
                return cp
            group_body = (await page.inner_text("body")).lower()
            if PENDING_APPROVAL_RE.search(group_body):
                return {"success": True, "status": "pending_approval", "share_url": group_url, "error": None}

            if confirmed:
                return {"success": True, "status": "shared_no_link", "share_url": group_url, "error": "Đã có toast xác nhận nhưng không lấy được permalink"}

            # Không có toast, không thấy bài trong feed -> không có bằng chứng đã đăng
            return {"success": False, "status": "shared_unconfirmed", "share_url": group_url,
                    "error": "Đã bấm Đăng nhưng không thấy xác nhận (toast/feed)"}

        except Exception as e:
            logger.exception("share_to_group error")
            await _debug(page, f"share_error_{uid}")
            try:
                if cp := await checkpoint_result("khi gặp lỗi"):
                    return cp
            except Exception:
                pass
            return {"success": False, "status": "error", "share_url": None, "error": str(e)[:250]}