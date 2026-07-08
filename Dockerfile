# AI Trading Bot — container image
#
# Covers: paper trading (all markets) + LIVE Angel One / Zerodha (Indian stocks).
# NOT covered: live MT5 (FundedNext/OctaFX/Exness) — the MetaTrader5 Python
# package is Windows-only, so run that leg directly on a Windows machine.
#
# Build:  docker build -t ai-trading-bot .
# Run:    docker compose up -d        (recommended — see docker-compose.yml)

FROM python:3.11-slim

# Sane Python defaults for long-running containers
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Kolkata \
    BOT_STATE_DIR=/app/state

WORKDIR /app

# Install dependencies first (cached layer)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    # Free Indian broker API (small, pure-python deps) — remove if unused
    && pip install --no-cache-dir smartapi-python pyotp logzero websocket-client

# App code
COPY config.yaml main.py backtest.py setup_telegram.py ./
COPY bot/ ./bot/

# Persistent state (paper portfolio, journal, prop-firm state, logs) lives in a volume
RUN mkdir -p /app/state && useradd -m botuser && chown -R botuser /app
USER botuser
VOLUME ["/app/state"]

CMD ["python", "main.py"]
