@echo off
REM ============================================
REM  AI Trading Bot - one-command launcher (Windows)
REM  Usage: double-click run.bat  (or run it in cmd)
REM ============================================
cd /d "%~dp0"

REM --- 1. Check Python ---
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found. Install it from https://python.org and tick "Add to PATH".
    pause & exit /b 1
)

REM --- 2. Create virtual environment on first run ---
if not exist ".venv" (
    echo [SETUP] Creating virtual environment...
    python -m venv .venv
)
call .venv\Scripts\activate.bat

REM --- 3. Install dependencies on first run (marker file) ---
if not exist ".venv\.deps_installed" (
    echo [SETUP] Installing dependencies - one-time, takes a minute...
    pip install --quiet --upgrade pip
    pip install --quiet -r requirements.txt
    type nul > .venv\.deps_installed
)

REM --- 4. Create .env from template if missing ---
if not exist ".env" (
    copy .env.example .env >nul
    echo.
    echo [ACTION NEEDED] Created .env - open it in Notepad and fill in:
    echo    GROQ_API_KEY        (free: console.groq.com)
    echo    TELEGRAM_BOT_TOKEN  (from @BotFather)
    echo    TELEGRAM_CHAT_ID    (run: python setup_telegram.py after setting the token)
    echo.
    notepad .env
)

REM --- 5. Warn if Telegram chat id still empty, offer helper ---
findstr /C:"TELEGRAM_CHAT_ID=" .env | findstr /R "TELEGRAM_CHAT_ID=.." >nul
if errorlevel 1 (
    echo [HINT] TELEGRAM_CHAT_ID is empty. Send your bot a message, then run:
    echo        .venv\Scripts\python setup_telegram.py
)

REM --- 6. Run automatic backtest before launching live bot ---
echo.
echo [BACKTEST] Running automatic backtest...
python backtest.py --auto
if errorlevel 1 (
    echo [WARN] Backtest had an issue. Continuing with bot startup.
)

echo.
echo [START] AI Trading Bot running - trades execute directly, Telegram sends notifications only. Ctrl+C to stop.
python main.py

pause

REM --- 7. Optional: push current changes to GitHub ---
set /p PUSH_REPO="Push current changes to GitHub? [y/N]: "
if /I "%PUSH_REPO%"=="y" (
    git status --short
    git add .
    git commit -m "Update bot launcher and trading setup"
    git push origin main
)