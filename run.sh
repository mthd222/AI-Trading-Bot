#!/usr/bin/env bash
# ============================================
#  AI Trading Bot — one-command launcher (Linux/macOS)
#  Usage: ./run.sh          (foreground)
#         ./run.sh -d       (background via nohup, log in state dir)
# ============================================
set -e
cd "$(dirname "$0")"

# --- 1. Python check ---
command -v python3 >/dev/null || { echo "[ERROR] python3 not found"; exit 1; }

# --- 2. Virtual environment ---
if [ ! -d ".venv" ]; then
    echo "[SETUP] Creating virtual environment…"
    python3 -m venv .venv
fi
source .venv/bin/activate

# --- 3. Dependencies (first run only) ---
if [ ! -f ".venv/.deps_installed" ]; then
    echo "[SETUP] Installing dependencies (one-time)…"
    pip install --quiet --upgrade pip
    pip install --quiet -r requirements.txt
    touch .venv/.deps_installed
fi

# --- 4. .env from template ---
if [ ! -f ".env" ]; then
    cp .env.example .env
    echo "[ACTION NEEDED] Created .env — edit it and fill in GROQ_API_KEY,"
    echo "TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (helper: python setup_telegram.py), then rerun."
    exit 1
fi

# --- 5. Start ---
if [ "$1" = "-d" ]; then
    nohup python main.py > /dev/null 2>&1 &
    echo "[START] Bot running in background (PID $!). Logs: bot.log. Stop: kill $!"
else
    echo "[START] AI Trading Bot running — trades execute directly, Telegram sends notifications only. Ctrl+C to stop."
    exec python main.py
fi
