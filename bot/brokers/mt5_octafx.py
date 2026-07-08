"""Live trading via MetaTrader 5 (Windows only) — works with ANY MT5 account:
FundedNext challenge accounts, OctaFX, Exness, and other MT5 brokers.

Setup:
1. Install the MT5 terminal and log into your account (FundedNext sends MT5
   credentials by email when you start a challenge — server name is in that email).
2. pip install MetaTrader5
3. Fill MT5_LOGIN / MT5_PASSWORD / MT5_SERVER in .env
   (e.g. server "FundedNext-Server" for challenges, "OctaFX-Demo" for OctaFX demo).
SL/TP are attached natively to the order — MT5 enforces them server-side.
"""
import logging
import os

from .base import Broker

log = logging.getLogger("bot.mt5")


class MT5Broker(Broker):
    name = "mt5-octafx"

    def __init__(self):
        try:
            import MetaTrader5 as mt5
        except ImportError as e:
            raise RuntimeError("pip install MetaTrader5 (Windows only) to use OctaFX live trading") from e
        self.mt5 = mt5
        login = os.environ.get("MT5_LOGIN")
        password = os.environ.get("MT5_PASSWORD")
        server = os.environ.get("MT5_SERVER", "OctaFX-Demo")
        kwargs = {}
        if login and password:
            kwargs = {"login": int(login), "password": password, "server": server}
        if not mt5.initialize(**kwargs):
            raise RuntimeError(f"MT5 initialize failed: {mt5.last_error()}. Is the MT5 terminal installed and logged in?")
        info = mt5.account_info()
        log.info("MT5 connected: account %s, balance %s %s", info.login, info.balance, info.currency)

    def equity(self) -> float | None:
        """Live account equity — fed to the prop-firm guard (FundedNext etc.)."""
        info = self.mt5.account_info()
        return float(info.equity) if info else None

    def _lot_size(self, symbol: str, quantity: float) -> float:
        """Convert 'units' to lots, respecting the symbol's volume constraints."""
        si = self.mt5.symbol_info(symbol)
        if si is None:
            raise RuntimeError(f"Unknown MT5 symbol {symbol}")
        if not si.visible:
            self.mt5.symbol_select(symbol, True)
        contract = si.trade_contract_size or 100000
        lots = max(si.volume_min, min(si.volume_max, round(quantity / contract, 2)))
        step = si.volume_step or 0.01
        return round(round(lots / step) * step, 2)

    def place_order(self, signal) -> dict:
        mt5 = self.mt5
        symbol = signal.broker_symbol
        lots = self._lot_size(symbol, signal.quantity)
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            return {"ok": False, "order_id": "", "message": f"no tick data for {symbol}"}

        is_long = signal.side == "long"
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": lots,
            "type": mt5.ORDER_TYPE_BUY if is_long else mt5.ORDER_TYPE_SELL,
            "price": tick.ask if is_long else tick.bid,
            "sl": float(signal.stop_loss),
            "tp": float(signal.take_profit),
            "deviation": 20,
            "magic": 90210,
            "comment": f"AIbot {signal.confidence}%",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            msg = getattr(result, "comment", str(mt5.last_error()))
            return {"ok": False, "order_id": "", "message": f"MT5 rejected: {msg}"}
        return {"ok": True, "order_id": str(result.order),
                "message": f"live fill {lots} lots @ {result.price} (SL/TP server-side)"}

    def close_position(self, position_id: str, reason: str) -> dict:
        mt5 = self.mt5
        positions = mt5.positions_get(ticket=int(position_id))
        if not positions:
            return {"ok": False, "order_id": position_id, "message": "position not found"}
        pos = positions[0]
        tick = mt5.symbol_info_tick(pos.symbol)
        is_long = pos.type == mt5.POSITION_TYPE_BUY
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": pos.symbol,
            "volume": pos.volume,
            "type": mt5.ORDER_TYPE_SELL if is_long else mt5.ORDER_TYPE_BUY,
            "position": pos.ticket,
            "price": tick.bid if is_long else tick.ask,
            "deviation": 20,
            "magic": 90210,
            "comment": f"AIbot close: {reason}",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        result = mt5.order_send(request)
        ok = result is not None and result.retcode == mt5.TRADE_RETCODE_DONE
        return {"ok": ok, "order_id": position_id,
                "message": "closed" if ok else f"close failed: {mt5.last_error()}"}
