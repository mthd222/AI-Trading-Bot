# AI Trading Bot

Automated multi-market trading bot with AI signal analysis, **direct trade execution** (no approval step), automatic stop-loss/take-profit, hedging-aware MT5 execution, a news-avoidance/breakout module, and a **prop-firm challenge guard** (FundedNext-style daily/max loss rules). Supports **Indian stocks (NSE), forex pairs, and crypto** — in paper mode (virtual money, live prices) or live mode (FundedNext/OctaFX via MT5, Angel One free API, Zerodha).

**How a trade happens:** the bot scans markets on a schedule → technical rules find a candidate setup → **Groq AI (free, Llama 3.3 70B)** validates it and assigns confidence → a news filter blocks the signal if it falls in a high-impact news blackout window → risk engine sizes the position (1% risk, ATR-based SL/TP) → the order **executes immediately** with stop-loss and take-profit attached → Telegram notifies you of the fill → the bot monitors positions and notifies you of every SL/TP hit → daily P&L summary at 18:00 IST. Telegram is notification + read-only controls only — there's no approve/reject step, so review your `config.yaml` risk settings before going live.

## Quick start — one command

**Windows:** double-click `run.bat` (or type `run.bat` in cmd). It creates a virtual environment, installs everything, opens `.env` in Notepad on first run for your keys, then starts the bot.

**Linux/macOS:** `./run.sh` (or `./run.sh -d` to run in the background). **Docker:** `docker compose up -d`.

## Manual setup (what the launcher automates)

```bash
cd AI_Trading_Bot
pip install -r requirements.txt
copy .env.example .env
```

1. **Groq AI key** (free): [console.groq.com](https://console.groq.com) → API Keys → paste into `GROQ_API_KEY`.
2. **Telegram**: message [@BotFather](https://t.me/BotFather) → `/newbot` → paste token into `TELEGRAM_BOT_TOKEN` → send your bot any message → run `python setup_telegram.py` → paste the printed `TELEGRAM_CHAT_ID`.
3. **Email** (optional): Gmail App Password ([myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords)) into `EMAIL_*`.
4. Start: `python main.py`

Everything starts in **paper mode** — no broker account or money needed. Edit `config.yaml` to choose symbols, risk %, scan interval, and news-filter settings.

## Going live

**FundedNext prop challenge (forex + crypto, via MetaTrader 5, Windows):** FundedNext accounts run on MT5, so the standard adapter works — install the MT5 terminal, log in with the credentials FundedNext emails you (server name is in that email), `pip install MetaTrader5`, fill `MT5_LOGIN/MT5_PASSWORD/MT5_SERVER` in `.env`, set `markets.forex.mode: live`. The same adapter works with OctaFX, Exness, or any MT5 broker. SL/TP are enforced server-side by MT5 — they trigger even if your PC goes offline.

**Prop-firm guard:** the `propfirm:` section in `config.yaml` mirrors your challenge dashboard (account size, 5% daily loss, 10% max loss, 5 min trading days, profit target). The bot tracks equity (real MT5 equity when live), counts trading days, warns you on Telegram at 50% of any limit, and **halts trading at 80% of a limit** — so a bad day stops the bot before it burns your challenge. Halt/warning thresholds are configurable; delete `propfirm_state.json` to reset for a new challenge.

**Indian stocks — Angel One (FREE, recommended):** SmartAPI costs nothing. Open a free Angel One account, create an app at [smartapi.angelbroking.com](https://smartapi.angelbroking.com), enable TOTP and save the secret, `pip install smartapi-python pyotp logzero websocket-client`, fill the `ANGEL_*` vars in `.env`, set `markets.india.mode: live`. Login is fully automatic (TOTP) — no daily manual step. The bot manages SL/TP by monitoring prices and squaring off (MIS intraday).

**Indian stocks — Zerodha (alternative):** Kite Connect costs ~₹2,000/month and its access token must be regenerated manually every morning. Set `markets.india.broker: zerodha` if you prefer it.

## Hedging mode (MT5)

Whether an MT5 account **nets** or **hedges** opposite-direction positions on the same symbol is a broker/account-side setting — the bot can't flip it, but it verifies it automatically. On connect, `bot/brokers/mt5_octafx.py` reads the account's real margin mode via `account_info()`, logs it, and sends a one-time Telegram warning if the account isn't in hedging mode. `/status` and `/balance` also show the current margin mode. On a hedging account, opening a new signal on a symbol that already has an open position creates an independent second position rather than netting against it — no extra config needed, just make sure your MT5 account itself is provisioned for hedging (FundedNext and most retail forex accounts are, by default).

## News trading (forex-focused)

Economic-calendar data comes from the free ForexFactory JSON feed — no API key needed. Two independent, config-driven behaviors in the `news:` section of `config.yaml`:

- **Avoidance filter** (`news.enabled`, on by default) — blocks new signal generation for a symbol's currencies for a window before/after high-impact releases (NFP, rate decisions, etc.). This is the safer default and matches most prop-firm challenge rules.
- **Breakout strategy** (`news.breakout.enabled`, off by default, opt-in per market) — arms a reference price shortly before a scheduled high-impact event, then fires a trade in the direction of the post-release move once it clears an ATR-based volatility threshold. Runs on its own faster loop (`news.breakout.check_interval_seconds`) so it can react within the trigger window. This skips the AI confidence gate by design (time-critical) and carries materially more risk than the normal signal path — many prop-firm challenges explicitly prohibit trading during news, so check your challenge rules before enabling it on a funded account.

## Files

`main.py` orchestrator · `config.yaml` all settings · `bot/strategy.py` signal pipeline + news-breakout scan · `bot/ai.py` Groq analysis · `bot/indicators.py` EMA/RSI/MACD/ATR + rule prefilter · `bot/news.py` economic calendar, news-avoidance filter, breakout tracker · `bot/risk.py` risk limits & daily-loss circuit breaker · `bot/propfirm.py` FundedNext/prop challenge guard (`propfirm_state.json`) · `bot/paper.py` paper broker (state in `paper_state.json`) · `bot/brokers/` MT5 (FundedNext/OctaFX, hedging-aware) + Angel One + Zerodha adapters · `bot/telegram_control.py` Telegram notifications + read-only controls · `bot/notify.py` Telegram + email · `bot/journal.py` SQLite trade log (`journal.db`) · `backtest.py` quick rule-layer backtest.

## Risk controls (config.yaml)

Risk per trade 1% of balance · stop-loss 1.5×ATR, take-profit 2.5×ATR (≈1.67 reward:risk) · max 4 open trades · trading halts for the day at −4% daily loss · per-symbol 60-min signal cooldown · high-impact news blackout window (default ±15 min) · NSE trades only during market hours (9:15–15:30 IST). Every signal that clears these checks executes immediately — there is no manual approval step.

## Telegram controls

Send these commands to your configured Telegram bot chat while `main.py` is running:

`/help` command menu | `/status` bot/account summary | `/balance` paper + live MT5 balance/equity | `/open` open trades with Close buttons | `/pnl` closed and floating P/L | `/close <id>` close one trade | `/close all` close every open paper/MT5 trade.

Use the full ID shown by `/open`, for example `paper:abc123` or `mt5:123456789`, when closing a specific trade.

## Hosting

**Your PC:** just `python main.py` (must be running during market hours; required anyway for MT5 live).

**Docker (recommended for servers):**

```bash
docker compose up -d          # build + run in background, auto-restarts
docker compose logs -f        # follow the bot log
```

State (paper portfolio, journal, prop-firm tracking, logs) persists in the `bot-state` volume across restarts and rebuilds. **Docker limitation:** the `MetaTrader5` package is Windows-only, so a Linux container handles paper trading + live Angel One/Zerodha, but the live FundedNext/MT5 leg must run on a Windows machine (your PC or a Windows VPS). Wine-based MT5 containers exist but are fragile — not recommended for real money.

**Free cloud (24/7):** Oracle Cloud Always-Free VM (ARM, 4 cores/24GB — genuinely free) → install Docker → copy the folder → `docker compose up -d`. Railway/Render free tiers sleep — not suitable for a trading loop.

## Important warnings

- **Trading involves substantial risk of loss.** This bot is a tool, not financial advice; no strategy — AI or otherwise — guarantees profits. Backtest and paper trade for at least a few weeks before going live, and only trade money you can afford to lose.
- Start live trading on **demo/small size**. Verify OctaFX and CFD trading are permitted in your jurisdiction (forex/CFD rules in India are restrictive — RBI permits only INR-pair derivatives on Indian exchanges; offshore forex trading may violate FEMA).
- yfinance quotes can lag a few seconds to minutes; paper fills are approximations.
- Free Groq tier has rate limits — the rule prefilter keeps AI calls low, but very large symbol lists may hit them.
