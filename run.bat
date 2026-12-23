@echo off
rem Bấm đúp file này để chạy giao diện + worker trong 1 cửa sổ. Đóng cửa sổ hoặc Ctrl+C để dừng.
cd /d "%~dp0"
".venv\Scripts\python.exe" scripts\run_all.py %*
pause
