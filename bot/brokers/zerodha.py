"""Zerodha live trading via Kite Connect.

NOTE: Kite Connect API access costs ~Rs 2,000/month (developers.kite.trade).
Access tokens expire daily — regenerate each morning (see README).
Zerodha discontinued bracket orders, so the bot places the entry order and
manages SL/TP itself via the monitor loop (square-off market order on hit).
"""
import logging
import os

from .base import Broker
from .. import data as market_data

log = logging.getLogger("bot.zerodha")


class ZerodhaBroker(Broker):
    name = "zerodha"

    def __init__(self):
        try:
            from kiteconnect import KiteConnect
        except ImportError as e:
            raise RuntimeError("pip install kiteconnect to use Zerodha live trading") from e
        api_key = os.environ.get("KITE_API_KEY")
        access_token = os.environ.get("KITE_ACCESS_TOKEN")
        if not api_key or not access_token:
            raise RuntimeError("Set KITE_API_KEY and KITE_ACCESS_TOKEN in .env (token must be regenerated daily)")
        self.kite = KiteConnect(api_key=api_key)
        self.kite.set_access_token(access_token)
        # Local registry of open bot positions for SL/TP management
        self.tracked: dict[str, dict] = {}
        log.info("Zerodha connected: %s", self.kite.profile()["user_id"])

    def place_order(self, signal) -> dict:
        exchange, tradingsymbol = signal.broker_symbol.split(":", 1)
        txn = self.kite.TRANSACTION_TYPE_BUY if signal.side == "long" else self.kite.TRANSACTION_TYPE_SELL
        try:
            order_id = self.kite.place_order(
                variety=self.kite.VARIETY_REGULAR,
                exchange=exchange,
                tradingsymbol=tradingsymbol,
                transaction_type=txn,
                quantity=int(signal.quantity),
                product=self.kite.PRODUCT_MIS,      # intraday; change to CNC for delivery
                order_type=self.kite.ORDER_TYPE_MARKET,
            )
        except Exception as e:
            return {"ok": False, "order_id": "", "message": f"Kite rejected: {e}"}

        self.tracked[str(order_id)] = {
            "id": str(order_id),
            "symbol": signal.broker_symbol,
            "data_symbol": signal.data_symbol,
            "exchange": exchange,
            "tradingsymbol": tradingsymbol,
            "side": signal.side,
            "entry": signal.entry,
            "stop_loss": signal.stop_loss,
            "take_profit": signal.take_profit,
            "quantity": int(signal.quantity),
        }
        return {"ok": True, "order_id": str(order_id), "message": "live market order placed (bot manages SL/TP)"}

    def close_position(self, position_id: str, reason: str) -> dict:
        pos = self.tracked.get(position_id)
        if not pos:
            return {"ok": False, "order_id": position_id, "message": "position not tracked"}
        txn = self.kite.TRANSACTION_TYPE_SELL if pos["side"] == "long" else self.kite.TRANSACTION_TYPE_BUY
        try:
            self.kite.place_order(
                variety=self.kite.VARIETY_REGULAR,
                exchange=pos["exchange"],
                tradingsymbol=pos["tradingsymbol"],
                transaction_type=txn,
                quantity=pos["quantity"],
                product=self.kite.PRODUCT_MIS,
                order_type=self.kite.ORDER_TYPE_MARKET,
            )
            self.tracked.pop(position_id, None)
            return {"ok": True, "order_id": position_id, "message": f"squared off ({reason})"}
        except Exception as e:
            return {"ok": False, "order_id": position_id, "message": f"square-off failed: {e}"}

    def monitor(self) -> list[dict]:
        """SL/TP management: check live price for each tracked position."""
        events = []
        for pid in list(self.tracked.keys()):
            pos = self.tracked[pid]
            price = market_data.last_price(pos["data_symbol"])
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
                res = self.close_position(pid, hit)
                if res["ok"]:
                    direction = 1 if pos["side"] == "long" else -1
                    pnl = (price - pos["entry"]) * direction * pos["quantity"]
                    events.append({"position_id": pid, "symbol": pos["symbol"], "side": pos["side"],
                                   "pnl": round(pnl, 2), "reason": hit, "exit_price": price, "market": "india"})
        return events
