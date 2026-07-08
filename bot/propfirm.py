"""Prop-firm challenge guard (FundedNext, FTMO, and similar).

Enforces challenge rules BEFORE the prop firm does, with a safety buffer:
  - Daily loss limit    (e.g. 5% of account size, resets at day start equity)
  - Maximum loss limit  (e.g. 10% of account size, vs initial balance)
  - Minimum trading days tracking
  - Profit target tracking
The bot halts at `safety_buffer_pct` (default 80%) of any limit, so a slipped
stop or spread spike can't breach the actual rule and burn the challenge.

In live MT5 mode the guard is fed real account equity; in paper mode it
simulates equity from closed-trade P&L. State persists to propfirm_state.json.
"""
import json
import logging
import os
from datetime import datetime, timezone

log = logging.getLogger("bot.propfirm")

_STATE_DIR = os.environ.get("BOT_STATE_DIR") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(_STATE_DIR, "propfirm_state.json")


class PropFirmGuard:
    def __init__(self, cfg: dict):
        p = cfg["propfirm"]
        self.provider = p.get("provider", "fundednext")
        self.size = float(p["account_size"])
        self.daily_limit = self.size * p["daily_loss_limit_pct"] / 100
        self.max_limit = self.size * p["max_loss_limit_pct"] / 100
        self.buffer = p.get("safety_buffer_pct", 80) / 100
        self.min_days = int(p.get("min_trading_days", 5))
        self.profit_target = self.size * p.get("profit_target_pct", 8) / 100
        self.brokers = set(p.get("applies_to_brokers", ["mt5"]))

        self.state = {
            "equity": self.size,
            "day": self._today(),
            "day_start_equity": self.size,
            "trading_days": [],
            "halted_day": False,
            "halted_all": False,
            "warned": [],          # e.g. ["2026-07-08:daily:50"]
        }
        self._load()

    # ---------- persistence ----------
    def _load(self):
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE) as f:
                    self.state.update(json.load(f))
            except Exception:
                log.warning("Corrupt propfirm_state.json — starting fresh")
        self._roll_day()

    def _save(self):
        with open(STATE_FILE, "w") as f:
            json.dump(self.state, f, indent=1)

    # ---------- day handling (prop firms typically reset at server midnight; we use UTC) ----------
    def _today(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _roll_day(self):
        today = self._today()
        if self.state["day"] != today:
            self.state["day"] = today
            self.state["day_start_equity"] = self.state["equity"]
            self.state["halted_day"] = False
            self._save()
            log.info("PropFirm: new trading day. Day-start equity %.2f", self.state["equity"])

    # ---------- API used by the bot ----------
    def covers(self, broker_name: str) -> bool:
        """Does this guard apply to trades routed to this broker?"""
        return broker_name in self.brokers

    def mark_trading_day(self):
        """FundedNext counts a trading day when you open a position."""
        self._roll_day()
        today = self._today()
        if today not in self.state["trading_days"]:
            self.state["trading_days"].append(today)
            self._save()

    def update_equity(self, equity: float) -> list[tuple[str, str]]:
        """Feed real broker equity (live MT5). Returns notification events."""
        self._roll_day()
        self.state["equity"] = float(equity)
        events = self._evaluate()
        self._save()
        return events

    def on_trade_closed(self, pnl: float) -> list[tuple[str, str]]:
        """Paper mode: simulate equity from closed P&L. Returns notification events."""
        self._roll_day()
        self.state["equity"] += pnl
        events = self._evaluate()
        self._save()
        return events

    def can_trade(self) -> tuple[bool, str]:
        self._roll_day()
        if self.state["halted_all"]:
            return False, "PropFirm guard: max loss buffer reached — bot permanently halted for this account"
        if self.state["halted_day"]:
            return False, "PropFirm guard: daily loss buffer reached — halted until next trading day"
        return True, ""

    # ---------- rule evaluation ----------
    def _evaluate(self) -> list[tuple[str, str]]:
        """Check limits; set halt flags; emit ('warning'|'halt', message) events once each."""
        events = []
        daily_loss = self.state["day_start_equity"] - self.state["equity"]
        total_loss = self.size - self.state["equity"]
        day = self.state["day"]

        def warn_once(key: str, msg: str):
            if key not in self.state["warned"]:
                self.state["warned"].append(key)
                events.append(("warning", msg))

        # --- daily loss ---
        if self.daily_limit > 0 and daily_loss > 0:
            frac = daily_loss / self.daily_limit
            if frac >= self.buffer and not self.state["halted_day"]:
                self.state["halted_day"] = True
                events.append(("halt", (
                    f"🚨 <b>PropFirm guard: DAILY halt</b>\n"
                    f"Daily loss {daily_loss:,.2f} reached {frac*100:.0f}% of the "
                    f"{self.daily_limit:,.2f} daily limit (buffer {self.buffer*100:.0f}%). "
                    f"No more trades until the next trading day.")))
            elif frac >= 0.5:
                warn_once(f"{day}:daily:50", (
                    f"⚠️ PropFirm: daily loss {daily_loss:,.2f} = {frac*100:.0f}% of the "
                    f"{self.daily_limit:,.2f} daily limit."))

        # --- max overall loss ---
        if self.max_limit > 0 and total_loss > 0:
            frac = total_loss / self.max_limit
            if frac >= self.buffer and not self.state["halted_all"]:
                self.state["halted_all"] = True
                events.append(("halt", (
                    f"🚨 <b>PropFirm guard: ACCOUNT halt</b>\n"
                    f"Drawdown {total_loss:,.2f} reached {frac*100:.0f}% of the "
                    f"{self.max_limit:,.2f} max loss limit. Bot halted to protect the challenge. "
                    f"Review manually before re-enabling (delete propfirm_state.json to reset).")))
            elif frac >= 0.5:
                warn_once(f"all:max:50", (
                    f"⚠️ PropFirm: total drawdown {total_loss:,.2f} = {frac*100:.0f}% of the "
                    f"{self.max_limit:,.2f} max loss limit."))

        # --- profit target ---
        profit = self.state["equity"] - self.size
        if self.profit_target > 0 and profit >= self.profit_target:
            warn_once("target", (
                f"🎉 <b>PropFirm: profit target reached!</b> "
                f"Equity {self.state['equity']:,.2f} (+{profit:,.2f}). "
                f"Trading days: {len(self.state['trading_days'])}/{self.min_days}."))

        return events

    # ---------- reporting ----------
    def status_text(self) -> str:
        self._roll_day()
        eq = self.state["equity"]
        daily_loss = max(0.0, self.state["day_start_equity"] - eq)
        total_loss = max(0.0, self.size - eq)
        profit = eq - self.size
        days = len(self.state["trading_days"])
        halted = "HALTED (account)" if self.state["halted_all"] else \
                 "HALTED (today)" if self.state["halted_day"] else "active"
        return (
            f"🏦 <b>{self.provider.title()} challenge</b> — {halted}\n"
            f"Equity: <code>{eq:,.2f}</code> ({'+' if profit >= 0 else ''}{profit:,.2f})\n"
            f"Daily loss used: <code>{daily_loss:,.2f}</code> / {self.daily_limit:,.2f}\n"
            f"Max loss used: <code>{total_loss:,.2f}</code> / {self.max_limit:,.2f}\n"
            f"Trading days: {days}/{self.min_days}"
            + (f"\nProfit target: {self.profit_target:,.2f}" if self.profit_target > 0 else "")
        )
