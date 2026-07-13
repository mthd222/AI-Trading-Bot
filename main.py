"""
AI Trading Bot — orchestrator (v1.2: direct execution + hedging + news trading).

Pipeline every scan interval:
  market data -> indicators -> rule prefilter -> Groq AI -> news blackout check
  -> risk checks -> direct broker execution with SL/TP (hedging-aware)
  -> continuous SL/TP monitoring -> fill/close notifications -> daily summary.

A separate, faster loop watches the economic calendar for the opt-in
news-breakout strategy (see config.yaml `news.breakout`).

Telegram is notification + read-only control only (status/balance/close) —
there is no trade approval step; every signal executes immediately.

Run:  python main.py
Stop: Ctrl+C
"""
import logging
import os
import signal as os_signal
import sys
import time
from contextlib import suppress
from datetime import datetime, timedelta, timezone

import yaml
from dotenv import load_dotenv

from bot import journal, strategy
from bot.hours import is_open
from bot.news import BreakoutTracker, NewsCalendar
from bot.notify import Notifier, format_signal
from bot.paper import PaperBroker
from bot.propfirm import PropFirmGuard
from bot.risk import RiskManager
from bot.telegram_control import TelegramControl

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    handlers=[logging.StreamHandler(),
              logging.FileHandler(os.path.join(os.environ.get("BOT_STATE_DIR", "."), "bot.log"))],
)
log = logging.getLogger("bot.main")

IST = timezone(timedelta(hours=5, minutes=30))


class SingleInstanceLock:
    def __init__(self, path: str):
        self.path = path
        self.file = None

    def acquire(self) -> bool:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.file = open(self.path, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            self.file = None
            return False
        self.file.seek(0)
        self.file.truncate()
        self.file.write(str(os.getpid()))
        self.file.flush()
        return True

    def release(self):
        if not self.file:
            return
        with suppress(Exception):
            if os.name == "nt":
                import msvcrt
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
        with suppress(Exception):
            self.file.close()
        self.file = None


def load_config() -> dict:
    with open("config.yaml") as f:
        return yaml.safe_load(f)


def build_live_broker(name: str):
    """Lazily construct a live broker adapter. Raises with a clear message if unavailable."""
    if name == "mt5":
        from bot.brokers.mt5_octafx import MT5Broker
        return MT5Broker()
    if name == "zerodha":
        from bot.brokers.zerodha import ZerodhaBroker
        return ZerodhaBroker()
    if name == "angelone":
        from bot.brokers.angelone import AngelOneBroker
        return AngelOneBroker()
    raise RuntimeError(f"Unknown broker '{name}'")


class TradingBot:
    def __init__(self):
        load_dotenv()
        self.cfg = load_config()
        self.notifier = Notifier(self.cfg)
        self.telegram = self.notifier.telegram
        self.controls = TelegramControl(self) if self.telegram else None
        self.paper = PaperBroker(self.cfg["risk"]["paper_starting_balance"])
        self.risk = RiskManager(self.cfg)
        pf = self.cfg.get("propfirm", {})
        self.propfirm = PropFirmGuard(self.cfg) if pf.get("enabled") else None
        news_cfg = self.cfg.get("news", {})
        self.news_calendar = NewsCalendar(cache_minutes=news_cfg.get("cache_minutes", 30))
        self.news_tracker = BreakoutTracker()
        self.live_brokers: dict[str, object] = {}
        self._hedging_warned: set[str] = set()
        self._last_scan = 0.0
        self._last_news_check = 0.0
        self._last_summary_day = ""
        self.running = True

    # ---------- broker selection ----------
    def broker_for(self, market: str):
        mcfg = self.cfg["markets"][market]
        if mcfg["mode"] != "live":
            return self.paper
        name = mcfg["broker"]
        if name not in self.live_brokers:
            broker = build_live_broker(name)   # may raise
            self.live_brokers[name] = broker
            self._check_hedging(name, broker)
        return self.live_brokers[name]

    def _check_hedging(self, name: str, broker) -> None:
        """MT5 hedging vs netting is an account-side setting the bot can't change —
        verify it once per broker connection and warn if it isn't hedging."""
        if name in self._hedging_warned or not hasattr(broker, "hedging"):
            return
        self._hedging_warned.add(name)
        if not broker.hedging:
            mode = getattr(broker, "margin_mode_name", "unknown")
            msg = (f"⚠️ <b>MT5 account is NOT in hedging mode</b> (mode: {mode}). "
                   f"Opposite-direction trades on the same symbol will be netted by the "
                   f"broker instead of held as separate hedge positions. Ask your broker "
                   f"to switch the account to hedging if that's not intended.")
            log.warning("Broker %s margin mode is %s, not hedging", name, mode)
            self.notifier.info(f"[TradingBot] {name} margin mode warning", msg)
        else:
            log.info("Broker %s confirmed in hedging mode", name)

    # ---------- scanning ----------
    def scan(self):
        scanned = 0
        signaled = 0
        for market, mcfg in self.cfg["markets"].items():
            if not mcfg.get("enabled"):
                continue
            if not is_open(mcfg.get("trading_hours", "24x7")):
                continue

            ok, reason = self.risk.can_open(len(self.paper.open_positions()) + self._live_open_count())
            if not ok:
                log.info("Skipping scans: %s", reason)
                return

            # Prop-firm guard (FundedNext etc.): block covered markets when halted
            if self.propfirm and self.propfirm.covers(mcfg["broker"]):
                pf_ok, pf_reason = self.propfirm.can_trade()
                if not pf_ok:
                    log.info("Skipping %s: %s", market, pf_reason)
                    continue

            balance = self.paper.balance(market)
            for sym in mcfg["symbols"]:
                scanned += 1
                sig = strategy.scan_symbol(market, sym, self.cfg, balance, mcfg["mode"], self.news_calendar)
                if not sig:
                    continue
                signaled += 1
                journal.record("signal", sig)
                log.info("SIGNAL %s %s conf=%s%%", sig.side.upper(), sig.broker_symbol, sig.confidence)
                self.execute(sig)

        log.info("Scan complete: %s symbol(s) scanned, %s signal(s) generated", scanned, signaled)

    # ---------- news breakout (opt-in, separate faster cadence) ----------
    def check_news_breakouts(self):
        bcfg = self.cfg.get("news", {}).get("breakout", {})
        if not bcfg.get("enabled"):
            return
        for market in bcfg.get("markets", []):
            mcfg = self.cfg["markets"].get(market)
            if not mcfg or not mcfg.get("enabled"):
                continue
            if not is_open(mcfg.get("trading_hours", "24x7")):
                continue
            ok, reason = self.risk.can_open(len(self.paper.open_positions()) + self._live_open_count())
            if not ok:
                continue
            if self.propfirm and self.propfirm.covers(mcfg["broker"]):
                pf_ok, _ = self.propfirm.can_trade()
                if not pf_ok:
                    continue

            balance = self.paper.balance(market)
            for sym in mcfg["symbols"]:
                sig = strategy.news_breakout_scan(
                    market, sym, self.cfg, balance, mcfg["mode"], self.news_calendar, self.news_tracker)
                if not sig:
                    continue
                journal.record("signal", sig, note="news_breakout")
                log.info("NEWS BREAKOUT %s %s", sig.side.upper(), sig.broker_symbol)
                self.execute(sig)

    def _live_open_count(self) -> int:
        n = 0
        for b in self.live_brokers.values():
            try:
                if hasattr(b, "open_positions"):
                    n += len(b.open_positions())
                else:
                    n += len(getattr(b, "tracked", {}) or {})
            except Exception as e:
                log.warning("Could not count live positions: %s", e)
        return n

    # ---------- execution ----------
    def execute(self, sig):
        try:
            broker = self.broker_for(sig.market)
        except Exception as e:
            journal.record("error", sig, note=str(e))
            self.notifier.info(f"[TradingBot] Broker error {sig.broker_symbol}",
                               f"⚠️ <b>Broker unavailable</b> for {sig.broker_symbol}: {e}")
            return
        res = broker.place_order(sig)
        if res.get("ok"):
            if self.propfirm and self.propfirm.covers(self.cfg["markets"][sig.market]["broker"]):
                self.propfirm.mark_trading_day()
            journal.record("filled", sig, note=res["message"])
            self.notifier.info(
                f"[TradingBot] Filled: {sig.side.upper()} {sig.broker_symbol}",
                f"🎯 <b>Order filled</b>\n{format_signal(sig)}\n\n{res['message']}")
        else:
            journal.record("error", sig, note=res["message"])
            self.notifier.info(
                f"[TradingBot] Order FAILED: {sig.broker_symbol}",
                f"⚠️ <b>Order failed</b> for {sig.broker_symbol}: {res['message']}")
            log.warning("Execution failed for %s: %s", sig.broker_symbol, res.get("message", "unknown error"))

    # ---------- monitoring ----------
    def monitor(self):
        events = list(self.paper.monitor())
        for b in self.live_brokers.values():
            events += b.monitor()
        for ev in events:
            pnl = ev.get("pnl", 0.0)
            self.risk.record_pnl(pnl, self.paper.balance(ev.get("market", "crypto")))
            journal.record("closed", pnl=pnl, note=ev["reason"], symbol=ev["symbol"], market=ev.get("market", ""))
            self._propfirm_update(ev)
            emoji = "🏆" if ev["reason"] == "take_profit" else "🛑"
            sign = "+" if pnl >= 0 else ""
            self.notifier.info(
                f"[TradingBot] {ev['reason']} {ev['symbol']} {sign}{pnl:.2f}",
                f"{emoji} <b>{ev['reason'].replace('_', ' ').title()}</b> — {ev['symbol']} "
                f"({ev['side']})\nExit: <code>{ev['exit_price']}</code>\n"
                f"P&L: <b>{sign}{pnl:.2f}</b>")

    # ---------- prop-firm guard ----------
    def _propfirm_update(self, ev: dict):
        """Feed closed-trade P&L (or real MT5 equity when live) to the guard."""
        if not self.propfirm:
            return
        market = ev.get("market", "")
        broker_name = self.cfg["markets"].get(market, {}).get("broker", "")
        if not self.propfirm.covers(broker_name):
            return
        mt5 = self.live_brokers.get("mt5")
        if mt5 is not None and hasattr(mt5, "equity"):
            eq = mt5.equity()
            pf_events = self.propfirm.update_equity(eq) if eq is not None else []
        else:
            pf_events = self.propfirm.on_trade_closed(ev.get("pnl", 0.0))
        for kind, msg in pf_events:
            subject = "PropFirm HALT" if kind == "halt" else "PropFirm warning"
            self.notifier.info(f"[TradingBot] {subject}", msg)

    # ---------- telegram (notifications + read-only controls only) ----------
    def handle_telegram(self):
        if not self.telegram:
            return
        updates = self.telegram.poll_updates()
        if self.controls:
            self.controls.process_updates(updates)

    # ---------- daily summary ----------
    def daily_summary(self):
        now = datetime.now(IST)
        hour = self.cfg["notifications"].get("daily_summary_hour_ist", 18)
        day = now.strftime("%Y-%m-%d")
        if now.hour == hour and self._last_summary_day != day:
            self._last_summary_day = day
            s = journal.today_stats()
            balances = "\n".join(f"  {m}: <code>{self.paper.balance(m):,.2f}</code>"
                                 for m in self.cfg["markets"] if self.cfg["markets"][m].get("enabled"))
            winrate = f"{s['wins']}/{s['closed']}" if s["closed"] else "–"
            sign = "+" if s["pnl"] >= 0 else ""
            pf_block = f"\n\n{self.propfirm.status_text()}" if self.propfirm else ""
            self.notifier.info(
                f"[TradingBot] Daily summary {day}: {sign}{s['pnl']}",
                f"📊 <b>Daily summary — {day}</b>\n\n"
                f"Signals: {s['signals']}\nTrades closed: {s['closed']} (wins {winrate})\n"
                f"P&L today: <b>{sign}{s['pnl']}</b>\n\nPaper balances:\n{balances}{pf_block}")

    # ---------- main loop ----------
    def run(self):
        log.info("Bot started. Markets: %s",
                 ", ".join(m for m, c in self.cfg["markets"].items() if c.get("enabled")))
        self.notifier.info("[TradingBot] Started",
                           "🤖 <b>AI Trading Bot started</b>\nScanning for setups and trading "
                           "directly — no approval step. You'll be notified here when a trade "
                           "executes, closes, or needs attention.\n\n"
                           "Send /help for balance, P/L, open trades, and close controls.")
        scan_every = self.cfg["loop"]["scan_interval_minutes"] * 60
        monitor_every = self.cfg["loop"]["monitor_interval_seconds"]
        news_every = self.cfg.get("news", {}).get("breakout", {}).get("check_interval_seconds", 60)
        last_monitor = 0.0

        while self.running:
            try:
                now = time.time()
                self.handle_telegram()                # commands + notifications only
                if now - last_monitor >= monitor_every:
                    self.monitor()
                    last_monitor = now
                if now - self._last_news_check >= news_every:
                    self.check_news_breakouts()
                    self._last_news_check = now
                if now - self._last_scan >= scan_every:
                    self.scan()
                    self._last_scan = now
                self.daily_summary()
            except KeyboardInterrupt:
                break
            except Exception as e:
                log.exception("Loop error: %s", e)
            time.sleep(3)

        log.info("Bot stopped.")
        self.notifier.info("[TradingBot] Stopped", "🔌 Bot stopped.")


def main():
    state_dir = os.environ.get("BOT_STATE_DIR", ".")
    lock = SingleInstanceLock(os.path.join(state_dir, "bot.lock"))
    if not lock.acquire():
        log.error("Another bot instance is already running. Stop the old python/main.py process before starting again.")
        return 1

    bot = TradingBot()

    def _stop(*_):
        bot.running = False
    try:
        os_signal.signal(os_signal.SIGINT, _stop)
        os_signal.signal(os_signal.SIGTERM, _stop)
    except Exception:
        pass
    try:
        bot.run()
    finally:
        lock.release()


if __name__ == "__main__":
    sys.exit(main())
