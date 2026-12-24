"""
Đổi proxy cho nhiều acc một lúc từ 1 file — bản dòng lệnh của nút "🔁 Đổi proxy cho acc" trên dashboard (plan 4.3).
MẶC ĐỊNH CHỈ XEM TRƯỚC (kiểm tra, không lưu) — thêm --apply mới lưu.

    python scripts/change_proxies.py                  # đọc test/proxy_moi.txt, kiểm tra từng proxy, KHÔNG lưu
    python scripts/change_proxies.py --apply          # lưu các dòng đạt
    python scripts/change_proxies.py --file test/proxy_moi_2.txt

File: mỗi dòng `id acc|proxy`, proxy dạng host:port:user:pass hoặc http://user:pass@host:port.
Dòng bắt đầu bằng # và dòng chưa điền proxy được bỏ qua. test/proxy_moi*.txt đã nằm trong .gitignore.

Kiểm tra giống dashboard: proxy đúng dạng, không trùng proxy / IP ra ngoài của acc khác (và của dòng khác trong file),
gọi ipinfo.io qua proxy (KHÔNG vào Facebook) xem còn sống, IP, nước. IP nước ngoài: cảnh báo, vẫn cho lưu.
Lưu giống dashboard: giữ proxy cũ để quay lại, múi giờ/ngôn ngữ theo IP mới, xoá mốc mở thử, acc active -> paused,
ghi nhật ký thao tác (nguồn change_proxies). Sau đó mở thử lại từng acc ở MÁY SẼ CHẠY THẬT.
Không bao giờ in user/mật khẩu proxy — chỉ host:port.
"""
import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from loguru import logger

logger.remove()
logger.add(sys.stderr, level="WARNING")

from app import proxy_change as pc                       # noqa: E402
from app.accounts_import import parse_proxy_text, trial_cmd   # noqa: E402
from app.browser.proxy_audit import proxy_label           # noqa: E402
from app.console import utf8_console                      # noqa: E402
from app.redact import redact                             # noqa: E402

DEFAULT_FILE = ROOT / "test" / "proxy_moi.txt"
SOURCE = "change_proxies"
UNUSED = ("checkpoint", "banned")


@dataclass
class Line:
    no: int                                  # số dòng trong file
    acc_id: int | None = None
    raw: str = ""                            # proxy như trong file — KHÔNG in ra
    acc: object = None
    chk: object = None
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and self.chk is not None and self.chk.ok


def parse_file(text: str) -> list[Line]:
    """Các dòng đã điền proxy (bỏ dòng trống, dòng # và dòng chưa điền)."""
    out = []
    for no, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        left, sep, right = s.partition("|")
        ln = Line(no=no, raw=right.strip())
        if not sep:
            ln.errors.append("thiếu dấu | (cần dạng id acc|proxy)")
        elif not left.strip().isdigit():
            ln.errors.append("id acc phải là số")
        else:
            ln.acc_id = int(left.strip())
        if sep and not ln.raw and not ln.errors:
            continue                          # chưa điền proxy
        out.append(ln)
    return out


def check_lines(db, lines: list[Line], fetch=None) -> list[Line]:
    """Kiểm tra từng dòng (gọi ipinfo.io qua proxy). Không ghi gì."""
    from app.db.models import Account
    seen_acc, seen_proxy, seen_ip = {}, {}, {}
    for ln in lines:
        if ln.errors:
            continue
        if ln.acc_id in seen_acc:
            ln.errors.append(f"acc #{ln.acc_id} đã có ở dòng {seen_acc[ln.acc_id]}")
            continue
        seen_acc[ln.acc_id] = ln.no
        ln.acc = db.get(Account, ln.acc_id)
        if ln.acc is None:
            ln.errors.append(f"không có acc #{ln.acc_id}")
            continue
        if ln.acc.status in UNUSED:
            ln.warnings.append(f"acc đang {ln.acc.status} — đổi proxy cũng chưa dùng được")
        try:
            proxy = parse_proxy_text(ln.raw)
        except ValueError as e:
            ln.errors.append(str(e))
            continue
        label = proxy_label(proxy)
        if label in seen_proxy:
            ln.errors.append(f"proxy {label} đã có ở dòng {seen_proxy[label]}")
            continue
        seen_proxy[label] = ln.no
        ln.chk = pc.check_new_proxy(db, ln.acc, proxy, **({"fetch": fetch} if fetch else {}))
        ln.errors += ln.chk.errors
        ln.warnings += ln.chk.warnings
        ip = (ln.chk.info or {}).get("ip")
        if ln.chk.ok and ip:
            if ip in seen_ip:
                ln.errors.append(f"IP ra ngoài {ip} trùng dòng {seen_ip[ip]}")
            else:
                seen_ip[ip] = ln.no
    return lines


def report_line(ln: Line) -> str:
    head = f"dòng {ln.no}"
    if ln.acc is not None:
        head += f" · acc #{ln.acc.id} {ln.acc.display_name or ''} [{ln.acc.status}]"
    elif ln.acc_id is not None:
        head += f" · acc #{ln.acc_id}"
    if ln.chk is not None and ln.chk.proxy:
        head += f" · {ln.chk.label}"
        info = ln.chk.info or {}
        if info.get("ok"):
            head += f" → IP {info.get('ip')}, nước {info.get('country') or '?'}, múi giờ {info.get('timezone') or '?'}"
    out = [f"{'✅' if ln.ok else '❌'} {head}"]
    out += [f"      lỗi: {e}" for e in ln.errors]
    out += [f"      lưu ý: {w}" for w in ln.warnings]
    return redact("\n".join(out))


def main(argv=None, fetch=None) -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="Đổi proxy cho nhiều acc từ file (mặc định chỉ xem trước)")
    ap.add_argument("--file", default=str(DEFAULT_FILE), help="file `id acc|proxy`, mặc định test/proxy_moi.txt")
    ap.add_argument("--apply", action="store_true", help="lưu các dòng đạt")
    args = ap.parse_args(argv)

    path = Path(args.file)
    if not path.exists():
        print(f"❌ Không thấy file {path}")
        return 2
    lines = parse_file(path.read_text(encoding="utf-8-sig"))
    if not lines:
        print(f"File {path} chưa có dòng nào điền proxy (dạng: id acc|host:port:user:pass).")
        return 2

    from app.db.session import SessionLocal
    db = SessionLocal()
    try:
        print(f"🔁 Đổi proxy ({'APPLY: lưu các dòng đạt' if args.apply else 'xem trước: KHÔNG lưu'}) — "
              "kiểm tra qua ipinfo.io, không vào Facebook\n")
        check_lines(db, lines, fetch)
        for ln in lines:
            print(report_line(ln))
        good = [ln for ln in lines if ln.ok]
        print(f"\n{len(lines)} dòng: {len(good)} đạt, {len(lines) - len(good)} lỗi")
        if not args.apply:
            db.rollback()
            print("Chỉ xem trước — chưa lưu gì. Thêm --apply để lưu các dòng đạt.")
            return 0 if len(good) == len(lines) else 1
        done = []
        for ln in good:
            try:
                res = pc.apply_proxy_change(db, ln.acc, ln.chk, source=SOURCE)
            except ValueError as e:              # kiểm lại DB ngay trước khi ghi: có thể vừa trùng
                ln.errors.append(str(e))
                print(redact(f"❌ dòng {ln.no} · acc #{ln.acc.id}: không lưu — {e}"))
                continue
            done.append((ln, res))
        db.commit()
        for ln, res in done:
            print(f"✅ acc #{ln.acc.id} {ln.acc.display_name or ''} → {ln.chk.label}"
                  + (" · chuyển paused" if res["paused"] else ""))
        print(f"\nĐã đổi proxy {len(done)} acc. Proxy cũ được giữ để quay lại (nút 🔁 trên dashboard).")
        if done:
            print("Tiếp theo — mở thử lại từng acc qua IP mới, ở MÁY SẼ CHẠY THẬT (có mở Facebook, bạn tự chạy):")
            for ln, _ in done:
                print(f"   {trial_cmd(ln.acc.id)}")
        return 0 if len(done) == len(lines) else 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
