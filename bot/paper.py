"""Paper broker: live prices, virtual money, automatic SL/TP monitoring.
State persists to paper_state.json so restarts keep your portfolio."""
import json
import logging
import os
import time
import uuid

from . import data
from .brokers.base import Broker

log = logging.getLogger("bot.paper")

_STATE_DIR = os.environ.get("BOT_STATE_DIR") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(_STATE_DIR, "paper_state.json")


class PaperBroker(Broker):
    name = "paper"

    def __init__(self, starting_balance: float):
        self.state = {"balances": {}, "positions": {}, "history": []}
        self.starting_balance = starting_balance
        self._load()

    # ---------- persistence ----------
    def _load(self):
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE) as f:
                    self.state = json.load(f)
            except Exception:
                log.warning("Corrupt paper_state.json — starting fresh")
        self.state.setdefault("balances", {})
        self.state.setdefault("positions", {})
        self.state.setdefault("history", [])

    def _save(self):
        with open(STATE_FILE, "w") as f:
            json.dump(self.state, f, indent=1)

    def balance(self, market: str) -> float:
        return self.state["balances"].setdefault(market, self.starting_balance)

    # ---------- Broker interface ----------
    def place_order(self, signal) -> dict:
        pid = uuid.uuid4().hex[:10]
        cost_note = ""
        # For stocks, cap quantity by available (virtual) cash
        if signal.market == "india":
            max_qty = int(self.balance(signal.market) // signal.entry)
            if max_qty < 1:
                return {"ok": False, "order_id": "", "message": "insufficient paper cash"}
            if signal.quantity > max_qty:
                signal.quantity = max_qty
                cost_note = " (qty capped by cash)"

        self.state["positions"][pid] = {
            "id": pid,
            "market": signal.market,
            "data_symbol": signal.data_symbol,
            "symbol": signal.broker_symbol,
            "side": signal.side,
            "entry": signal.entry,
            "stop_loss": signal.stop_loss,
            "take_profit": signal.take_profit,
            "quantity": signal.quantity,
            "opened_at": time.time(),
        }
        self._save()
        log.info("[PAPER] %s %s %s @ %s SL %s TP %s", signal.side.upper(), signal.quantity,
                 signal.broker_symbol, signal.entry, signal.stop_loss, signal.take_profit)
        return {"ok": True, "order_id": pid, "message": f"paper fill @ {signal.entry}{cost_note}"}

    def close_position(self, position_id: str, reason: str) -> dict:
        pos = self.state["positions"].get(position_id)
        if not pos:
            return {"ok": False, "order_id": position_id, "message": "position not found"}
        price = data.last_price(pos["data_symbol"]) or pos["entry"]
        return self._close(pos, price, reason)

    def _close(self, pos: dict, exit_price: float, reason: str) -> dict:
        direction = 1 if pos["side"] == "long" else -1
        pnl = (exit_price - pos["entry"]) * direction * pos["quantity"]
        self.state["balances"][pos["market"]] = self.balance(pos["market"]) + pnl
        record = {**pos, "exit_price": exit_price, "pnl": round(pnl, 2),
                  "reason": reason, "closed_at": time.time()}
        self.state["history"].append(record)
        self.state["positions"].pop(pos["id"], None)
        self._save()
        log.info("[PAPER] closed %s %s @ %s (%s) pnl=%.2f", pos["side"], pos["symbol"], exit_price, reason, pnl)
        return {"ok": True, "order_id": pos["id"], "message": reason, "pnl": pnl, "exit_price": exit_price}

    def monitor(self) -> list[dict]:
        """Check open positions against live prices; close on SL/TP hit."""
        events = []
        for pid in list(self.state["positions"].keys()):
            pos = self.state["positions"][pid]
            price = data.last_price(pos["data_symbol"])
            if price is None:
                continue
            hit = None
            if pos["side"] == "long":
                if price <= pos["stop_loss"]:
                    hit = "stop_loss"
                elif price >= pos["take_profit"]:
                    hit = "take_profit"
            else:
                if price >= pos["stop_loss"]:
                    hit = "stop_loss"
                elif price <= pos["take_profit"]:
                    hit = "take_profit"
            if hit:
                res = self._close(pos, price, hit)
                events.append({
                    "position_id": pid, "symbol": pos["symbol"], "side": pos["side"],
                    "pnl": res["pnl"], "reason": hit, "exit_price": price,
                    "market": pos["market"],
                })
        return events

    def open_positions(self) -> list[dict]:
        return list(self.state["positions"].values())

    def today_closed(self) -> list[dict]:
        cutoff = time.time() - 24 * 3600
        return [h for h in self.state["history"] if h["closed_at"] >= cutoff]
