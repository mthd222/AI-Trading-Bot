"""
AI Trading Bot — orchestrator (v1.1: prop-firm guard + Angel One).

Pipeline every scan interval:
  market data -> indicators -> rule prefilter -> Groq AI -> risk checks
  -> Telegram approval (buttons) -> broker execution with SL/TP
  -> continuous SL/TP monitoring -> fill/close notifications -> daily summary.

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
from bot.approvals import ApprovalManager
from bot.hours import is_open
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
        self.approvals = ApprovalManager(self.telegram, self.cfg) if self.telegram else None
        self.controls = TelegramControl(self) if self.telegram else None
        self.approval_required = self.cfg.get("approval", {}).get("required", False)
        self.paper = PaperBroker(self.cfg["risk"]["paper_starting_balance"])
        self.risk = RiskManager(self.cfg)
        pf = self.cfg.get("propfirm", {})
        self.propfirm = PropFirmGuard(self.cfg) if pf.get("enabled") else None
        self.live_brokers: dict[str, object] = {}
        self._last_scan = 0.0
        self._last_summary_day = ""
        self.running = True

    # ---------- broker selection ----------
    def broker_for(self, market: str):
        mcfg = self.cfg["markets"][market]
        if mcfg["mode"] != "live":
            return self.paper
        name = mcfg["broker"]
        if name not in self.live_brokers:
            self.live_brokers[name] = build_live_broker(name)   # may raise
        return self.live_brokers[name]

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
                sig = strategy.scan_symbol(market, sym, self.cfg, balance, mcfg["mode"])
                if not sig:
                    continue
                signaled += 1
                journal.record("signal", sig)
                log.info("SIGNAL %s %s conf=%s%%", sig.side.upper(), sig.broker_symbol, sig.confidence)

                if self.approval_required:
                    if not self.approvals:
                        msg = "Approval required, but Telegram notifications are disabled; order was not sent."
                        journal.record("error", sig, note=msg)
                        log.warning("%s %s", msg, sig.broker_symbol)
                        self.notifier.info(
                            f"[TradingBot] Approval blocked: {sig.broker_symbol}",
                            f"Approval blocked for {sig.broker_symbol}: {msg}")
                        continue
                    status = self.approvals.submit(sig)
                    if status == "auto_approved":
                        self.execute(sig)
                    elif status == "blocked":
                        msg = "Approval required, but Telegram is not configured; order was not sent."
                        journal.record("error", sig, note=msg)
                        self.notifier.info(
                            f"[TradingBot] Approval blocked: {sig.broker_symbol}",
                            f"Approval blocked for {sig.broker_symbol}: {msg}")
                    elif status == "failed":
                        msg = "Telegram send failed; approval request was not delivered, order was not sent."
                        journal.record("error", sig, note=msg)
                        log.error("%s %s", msg, sig.broker_symbol)
                    # else: pending — Telegram buttons decide
                    if self.notifier.email and self.notifier.email.enabled:
                        self.notifier.email.send(
                            f"[TradingBot] Signal: {sig.side.upper()} {sig.broker_symbol} ({sig.confidence}%)",
                            f"{sig.side.upper()} {sig.broker_symbol}\nEntry {sig.entry} SL {sig.stop_loss} "
                            f"TP {sig.take_profit} Qty {sig.quantity}\nR:R {sig.risk_reward()}\n\n"
                            f"{sig.reasoning}\n\nApprove or reject in Telegram.")
                else:
                    self.execute(sig)   # approval not required -> auto mode

        log.info("Scan complete: %s symbol(s) scanned, %s signal(s) generated", scanned, signaled)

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

    # ---------- approvals ----------
    def handle_approvals(self, callbacks: list[dict] | None = None):
        if not self.approvals:
            return
        for action, sig in self.approvals.process(callbacks):
            journal.record(action, sig)
            if action == "approved":
                self.execute(sig)

    def handle_telegram(self):
        if not self.telegram:
            return
        updates = self.telegram.poll_updates()
        approval_callbacks = updates.get("callbacks", [])
        if self.controls:
            approval_callbacks = self.controls.process_updates(updates)
        self.handle_approvals(approval_callbacks)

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
                           "🤖 <b>AI Trading Bot started</b>\nScanning for setups. "
                           "You'll receive signals here for approval.\n\n"
                           "Send /help for balance, P/L, open trades, and close controls.")
        scan_every = self.cfg["loop"]["scan_interval_minutes"] * 60
        monitor_every = self.cfg["loop"]["monitor_interval_seconds"]
        last_monitor = 0.0

        while self.running:
            try:
                now = time.time()
                self.handle_telegram()                # commands + approval buttons
                if now - last_monitor >= monitor_every:
                    self.monitor()
                    last_monitor = now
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
