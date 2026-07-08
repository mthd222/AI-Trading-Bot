"""Angel One SmartAPI — FREE Indian stock broker API (NSE/BSE).

Why this over Zerodha: the API costs nothing (Zerodha charges ~Rs 2,000/month),
and login is fully automatable with a TOTP secret — no daily manual browser step.

Setup:
1. Open a free Angel One account, then register an app at smartapi.angelbroking.com
   (get the API key).
2. Enable TOTP: smartapi.angelbroking.com/enable-totp — SAVE THE TOTP SECRET string.
3. pip install smartapi-python pyotp logzero websocket-client
4. Fill ANGEL_API_KEY / ANGEL_CLIENT_CODE / ANGEL_PIN / ANGEL_TOTP_SECRET in .env
5. Set markets.india.mode: live and markets.india.broker: angelone in config.yaml

SL/TP: the bot manages them (square-off market order on hit) via the monitor loop,
same as the Zerodha adapter. Uses intraday (MIS) product by default.
"""
import json
import logging
import os
import time

import requests

from .base import Broker
from .. import data as market_data

log = logging.getLogger("bot.angelone")

SCRIP_MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
_STATE_DIR = os.environ.get("BOT_STATE_DIR") or os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIP_CACHE = os.path.join(_STATE_DIR, "angel_scrips.json")


class AngelOneBroker(Broker):
    name = "angelone"

    def __init__(self):
        try:
            from SmartApi import SmartConnect
            import pyotp
        except ImportError as e:
            raise RuntimeError("pip install smartapi-python pyotp logzero websocket-client "
                               "to use Angel One live trading") from e

        api_key = os.environ.get("ANGEL_API_KEY")
        client_code = os.environ.get("ANGEL_CLIENT_CODE")
        pin = os.environ.get("ANGEL_PIN")
        totp_secret = os.environ.get("ANGEL_TOTP_SECRET")
        if not all([api_key, client_code, pin, totp_secret]):
            raise RuntimeError("Set ANGEL_API_KEY, ANGEL_CLIENT_CODE, ANGEL_PIN, ANGEL_TOTP_SECRET in .env")

        self.smart = SmartConnect(api_key=api_key)
        session = self.smart.generateSession(client_code, pin, pyotp.TOTP(totp_secret).now())
        if not session.get("status"):
            raise RuntimeError(f"Angel One login failed: {session.get('message')}")
        self._scrips: dict[str, dict] | None = None
        self.tracked: dict[str, dict] = {}
        log.info("Angel One connected: %s", client_code)

    # ---------- symbol resolution ----------
    def _load_scrips(self):
        if self._scrips is not None:
            return
        # Cache the (large) instrument master for 24h
        if os.path.exists(SCRIP_CACHE) and time.time() - os.path.getmtime(SCRIP_CACHE) < 86400:
            with open(SCRIP_CACHE) as f:
                self._scrips = json.load(f)
            return
        log.info("Downloading Angel One scrip master (one-time daily)…")
        rows = requests.get(SCRIP_MASTER_URL, timeout=60).json()
        self._scrips = {
            f"{r['exch_seg']}:{r['symbol']}": {"token": r["token"], "symbol": r["symbol"]}
            for r in rows if r.get("exch_seg") in ("NSE", "BSE")
        }
        with open(SCRIP_CACHE, "w") as f:
            json.dump(self._scrips, f)

    def _resolve(self, broker_symbol: str) -> tuple[str, str, str]:
        """'NSE:RELIANCE' -> (exchange, tradingsymbol 'RELIANCE-EQ', token)"""
        self._load_scrips()
        exchange, name = broker_symbol.split(":", 1)
        key = f"{exchange}:{name}-EQ"
        info = self._scrips.get(key)
        if not info:
            raise RuntimeError(f"Symbol {broker_symbol} not found in Angel One scrip master")
        return exchange, info["symbol"], info["token"]

    # ---------- Broker interface ----------
    def place_order(self, signal) -> dict:
        try:
            exchange, tradingsymbol, token = self._resolve(signal.broker_symbol)
            order_id = self.smart.placeOrder({
                "variety": "NORMAL",
                "tradingsymbol": tradingsymbol,
                "symboltoken": token,
                "transactiontype": "BUY" if signal.side == "long" else "SELL",
                "exchange": exchange,
                "ordertype": "MARKET",
                "producttype": "INTRADAY",
                "duration": "DAY",
                "quantity": str(int(signal.quantity)),
            })
        except Exception as e:
            return {"ok": False, "order_id": "", "message": f"Angel One rejected: {e}"}

        self.tracked[str(order_id)] = {
            "id": str(order_id),
            "symbol": signal.broker_symbol,
            "data_symbol": signal.data_symbol,
            "exchange": exchange,
            "tradingsymbol": tradingsymbol,
            "token": token,
            "side": signal.side,
            "entry": signal.entry,
            "stop_loss": signal.stop_loss,
            "take_profit": signal.take_profit,
            "quantity": int(signal.quantity),
        }
        return {"ok": True, "order_id": str(order_id),
                "message": "live market order placed on Angel One (bot manages SL/TP)"}

    def close_position(self, position_id: str, reason: str) -> dict:
        pos = self.tracked.get(position_id)
        if not pos:
            return {"ok": False, "order_id": position_id, "message": "position not tracked"}
        try:
            self.smart.placeOrder({
                "variety": "NORMAL",
                "tradingsymbol": pos["tradingsymbol"],
                "symboltoken": pos["token"],
                "transactiontype": "SELL" if pos["side"] == "long" else "BUY",
                "exchange": pos["exchange"],
                "ordertype": "MARKET",
                "producttype": "INTRADAY",
                "duration": "DAY",
                "quantity": str(pos["quantity"]),
            })
            self.tracked.pop(position_id, None)
            return {"ok": True, "order_id": position_id, "message": f"squared off ({reason})"}
        except Exception as e:
            return {"ok": False, "order_id": position_id, "message": f"square-off failed: {e}"}

    def monitor(self) -> list[dict]:
        """SL/TP management via live prices (same pattern as the Zerodha adapter)."""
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
