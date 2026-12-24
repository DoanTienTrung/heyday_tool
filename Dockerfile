FROM python:3.13-slim

WORKDIR /app

# cài Playwright deps
RUN apt-get update && apt-get install -y \
    wget curl gnupg ca-certificates \
    libnss3 libatk-bridge2.0-0 libdrm2 libxkbcommon0 \
    libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
    libgbm1 libasound2 fonts-liberation libu2f-udev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements.txt
# Image chạy test (docker-compose.test.yml, plan D.0): DEV=1 cài thêm pytest. Image chạy thật giữ nguyên (DEV=0).
ARG DEV=0
RUN if [ "$DEV" = "1" ]; then pip install --no-cache-dir -r requirements-dev.txt; fi

# cài browser cho Playwright
RUN playwright install chromium
RUN playwright install-deps chromium

COPY . .

# Giao diện quản lý (Streamlit). Các service scheduler/worker ghi đè lệnh này trong docker-compose.
CMD ["streamlit", "run", "dashboard/streamlit_app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]