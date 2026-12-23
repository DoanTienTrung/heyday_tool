"""
Chạy TẤT CẢ trong 1 cửa sổ: giao diện + share worker + comment worker + verify worker (+ scheduler nếu muốn).

    python scripts/run_all.py                    # giao diện + 3 worker, mở http://localhost:8501
    python scripts/run_all.py --scheduler        # thêm scheduler: tự kéo bài Page mỗi N phút
    python scripts/run_all.py --port 8600        # đổi cổng giao diện
    python scripts/run_all.py --no-verify        # không chạy verify worker
    python scripts/run_all.py --no-comment       # không chạy comment worker

Log của từng phần có tiền tố [ui] [share] [comment] [verify] [sched]. Bấm Ctrl+C để dừng tất cả.
Phần nào bị lỗi thoát sẽ tự khởi động lại sau 5 giây (giống restart: always của Docker).
"""
import argparse
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
stop = threading.Event()
procs: dict[str, subprocess.Popen] = {}


def run_forever(tag: str, cmd: list[str]) -> None:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    while not stop.is_set():
        # stdin=DEVNULL: không để tiến trình con chờ nhập từ bàn phím (Streamlit lần đầu hỏi email sẽ treo)
        p = subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        procs[tag] = p
        for line in p.stdout:
            print(f"[{tag}] {line.rstrip()}", flush=True)
        code = p.wait()
        if stop.is_set():
            return
        print(f"[{tag}] ⚠️ dừng (mã {code}), khởi động lại sau 5 giây...", flush=True)
        stop.wait(5)


def open_browser_when_ready(port: int) -> None:
    """Đợi giao diện sẵn sàng rồi mở trình duyệt (tối đa 60 giây)."""
    url = f"http://localhost:{port}"
    for _ in range(60):
        if stop.is_set():
            return
        try:
            urllib.request.urlopen(url, timeout=1)
            webbrowser.open(url)
            return
        except Exception:
            time.sleep(1)
    print(f"⚠️ Giao diện chưa lên sau 60 giây — xem log [ui] phía trên (cổng {port} có thể đang bị chiếm).", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8501)
    ap.add_argument("--scheduler", action="store_true", help="chạy thêm scheduler kéo bài từ Page")
    ap.add_argument("--no-verify", action="store_true")
    ap.add_argument("--no-comment", action="store_true", help="không chạy comment worker")
    args = ap.parse_args()

    services = {
        "ui": [PY, "-m", "streamlit", "run", "dashboard/streamlit_app.py",
               f"--server.port={args.port}", "--server.headless=true", "--browser.gatherUsageStats=false"],
        "share": [PY, "-m", "app.workers.share_worker"],
    }
    if not args.no_comment:
        # chỉ chạy comment đã có trong hàng đợi; tự xếp comment cho bài mới do scheduler lo (cần AUTO_COMMENT)
        services["comment"] = [PY, "-m", "app.workers.comment_worker"]
    if not args.no_verify:
        services["verify"] = [PY, "-m", "app.workers.verify_worker"]
    if args.scheduler:
        services["sched"] = [PY, "-m", "app.scheduler.jobs"]

    print(f"🚀 Khởi động: {', '.join(services)} — giao diện: http://localhost:{args.port}  (Ctrl+C để dừng)\n")
    threads = [threading.Thread(target=run_forever, args=(t, c), daemon=True) for t, c in services.items()]
    for th in threads:
        th.start()
    threading.Thread(target=open_browser_when_ready, args=(args.port,), daemon=True).start()
    try:
        while any(th.is_alive() for th in threads):
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n🛑 Đang dừng tất cả...")
    finally:
        stop.set()
        for p in procs.values():
            if p.poll() is None:
                p.terminate()
        for p in procs.values():
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        print("✅ Đã dừng")


if __name__ == "__main__":
    main()
