"""Live trading via MetaTrader 5 (Windows only) — works with ANY MT5 account:
FundedNext challenge accounts, OctaFX, Exness, and other MT5 brokers.

Setup:
1. Install the MT5 terminal and log into your account (FundedNext sends MT5
   credentials by email when you start a challenge — server name is in that email).
2. pip install MetaTrader5
3. Fill MT5_LOGIN / MT5_PASSWORD / MT5_SERVER in .env
   (e.g. server "FundedNext-Server" for challenges, "OctaFX-Demo" for OctaFX demo).
SL/TP are attached natively to the order — MT5 enforces them server-side.

Hedging: whether the account nets or hedges opposite-direction positions on the
same symbol is an account-side broker setting, not something this code controls.
On connect, the account's actual margin mode is read via account_info() and
logged/exposed (`self.hedging`, `account_summary()['margin_mode']`); the bot
warns via Telegram if it isn't hedging. On a hedging account, `place_order()`
always opens an independent new position (TRADE_ACTION_DEAL) regardless of any
existing position on the symbol, and `close_position()` always targets one
specific ticket — both already behave correctly for hedge accounts.
"""
import logging
import os
from pathlib import Path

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

        terminal_path = self._find_terminal_path()
        init_kwargs = {"timeout": 60_000}
        if terminal_path:
            init_kwargs["path"] = str(terminal_path)
            init_kwargs["portable"] = False
            log.info("Opening MetaTrader 5: %s", terminal_path)
        else:
            log.info("Opening MetaTrader 5 using the terminal registered with Windows")

        if not mt5.initialize(**init_kwargs):
            raise RuntimeError(f"MT5 initialize failed: {mt5.last_error()}. Is the MT5 terminal installed and logged in?")
        if login and password:
            if not mt5.login(int(login), password=password, server=server):
                err = mt5.last_error()
                mt5.shutdown()
                raise RuntimeError(f"MT5 login failed: {err}")
        info = mt5.account_info()
        if info is None:
            raise RuntimeError(f"MT5 account_info failed: {mt5.last_error()}")
        log.info("MT5 connected: account %s, balance %s %s", info.login, info.balance, info.currency)

        margin_modes = {
            getattr(mt5, "ACCOUNT_MARGIN_MODE_RETAIL_NETTING", 0): "netting",
            getattr(mt5, "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING", 2): "hedging",
            getattr(mt5, "ACCOUNT_MARGIN_MODE_EXCHANGE", 1): "exchange",
        }
        margin_mode = getattr(info, "margin_mode", None)
        self.margin_mode_name = margin_modes.get(margin_mode, "unknown")
        self.hedging = self.margin_mode_name == "hedging"
        log.info("MT5 account margin mode: %s", self.margin_mode_name.upper())

    def equity(self) -> float | None:
        """Live account equity — fed to the prop-firm guard (FundedNext etc.)."""
        info = self.mt5.account_info()
        return float(info.equity) if info else None

    def account_summary(self) -> dict:
        info = self.mt5.account_info()
        if info is None:
            return {"ok": False, "message": f"account_info failed: {self.mt5.last_error()}"}
        return {
            "ok": True,
            "login": info.login,
            "server": info.server,
            "currency": info.currency,
            "balance": float(info.balance),
            "equity": float(info.equity),
            "profit": float(info.profit),
            "margin": float(info.margin),
            "margin_free": float(info.margin_free),
            "margin_mode": self.margin_mode_name,
        }

    def open_positions(self) -> list[dict]:
        positions = self.mt5.positions_get()
        if not positions:
            return []
        out = []
        for pos in positions:
            side = "long" if pos.type == self.mt5.POSITION_TYPE_BUY else "short"
            out.append({
                "broker": "mt5",
                "id": str(pos.ticket),
                "symbol": pos.symbol,
                "side": side,
                "quantity": float(pos.volume),
                "entry": float(pos.price_open),
                "price": float(pos.price_current),
                "stop_loss": float(pos.sl),
                "take_profit": float(pos.tp),
                "pnl": float(pos.profit),
            })
        return out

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

    def _find_terminal_path(self) -> Path | None:
        configured = os.environ.get("MT5_TERMINAL_PATH", "")
        if configured:
            path = Path(configured).expanduser()
            if not path.is_file():
                raise RuntimeError(f"MT5_TERMINAL_PATH does not exist: {path}")
            return path

        roots = [
            os.getenv("ProgramFiles"),
            os.getenv("ProgramFiles(x86)"),
            os.getenv("LOCALAPPDATA"),
        ]
        exact_candidates = []
        for root in filter(None, roots):
            root_path = Path(root)
            exact_candidates.extend(
                [
                    root_path / "MetaTrader 5" / "terminal64.exe",
                    root_path / "Programs" / "MetaTrader 5" / "terminal64.exe",
                ]
            )
        for candidate in exact_candidates:
            if candidate.is_file():
                return candidate

        for root in filter(None, roots[:2]):
            matches = list(Path(root).glob("*/terminal64.exe"))
            if matches:
                return matches[0]
        return None

    def _filling_mode(self, symbol: str) -> int:
        si = self.mt5.symbol_info(symbol)
        if si is None:
            return self.mt5.ORDER_FILLING_FOK
        fill_flags = si.filling_mode
        if fill_flags & 1:
            return self.mt5.ORDER_FILLING_FOK
        if fill_flags & 2:
            return self.mt5.ORDER_FILLING_IOC
        return self.mt5.ORDER_FILLING_RETURN

    def _order_error(self, result) -> str:
        if result is None:
            return str(self.mt5.last_error())
        retcode = getattr(result, "retcode", None)
        comment = getattr(result, "comment", "") or str(self.mt5.last_error())
        server_disables_at = getattr(self.mt5, "TRADE_RETCODE_SERVER_DISABLES_AT", 10026)
        if retcode == server_disables_at:
            return (
                "AutoTrading disabled by server (retcode 10026). "
                "FundedNext/broker must allow EA/API trading on this account/server."
            )
        return f"{comment} (retcode {retcode})"

    def place_order(self, signal) -> dict:
        mt5 = self.mt5
        symbol = signal.broker_symbol
        lots = self._lot_size(symbol, signal.quantity)
        tick = mt5.symbol_info_tick(symbol)
        si = mt5.symbol_info(symbol)
        if tick is None:
            return {"ok": False, "order_id": "", "message": f"no tick data for {symbol}"}
        if si is None:
            return {"ok": False, "order_id": "", "message": f"no symbol info for {symbol}"}

        is_long = signal.side == "long"
        digits = si.digits
        price = round(tick.ask if is_long else tick.bid, digits)
        sl = round(float(signal.stop_loss), digits)
        tp = round(float(signal.take_profit), digits)
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": lots,
            "type": mt5.ORDER_TYPE_BUY if is_long else mt5.ORDER_TYPE_SELL,
            "price": price,
            "sl": sl,
            "tp": tp,
            "deviation": int(os.environ.get("MT5_SLIPPAGE", "20")),
            "magic": int(os.environ.get("MT5_MAGIC", "202401")),
            "comment": "AlgoBot",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._filling_mode(symbol),
        }
        log.info("[%s] Sending %s | lots=%s | price=%s | SL=%s | TP=%s | filling=%s",
                 symbol, "BUY" if is_long else "SELL", lots, price, sl, tp, request["type_filling"])
        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            return {"ok": False, "order_id": "", "message": f"MT5 rejected: {self._order_error(result)}"}
        return {"ok": True, "order_id": str(result.order),
                "message": f"live fill {lots} lots @ {result.price} (SL/TP server-side)"}

    def close_position(self, position_id: str, reason: str) -> dict:
        mt5 = self.mt5
        positions = mt5.positions_get(ticket=int(position_id))
        if not positions:
            return {"ok": False, "order_id": position_id, "message": "position not found"}
        pos = positions[0]
        tick = mt5.symbol_info_tick(pos.symbol)
        if tick is None:
            return {"ok": False, "order_id": position_id, "message": f"no tick data for {pos.symbol}"}
        si = mt5.symbol_info(pos.symbol)
        is_long = pos.type == mt5.POSITION_TYPE_BUY
        digits = si.digits if si else 5
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": pos.symbol,
            "volume": pos.volume,
            "type": mt5.ORDER_TYPE_SELL if is_long else mt5.ORDER_TYPE_BUY,
            "position": pos.ticket,
            "price": round(tick.bid if is_long else tick.ask, digits),
            "deviation": int(os.environ.get("MT5_SLIPPAGE", "20")),
            "magic": int(os.environ.get("MT5_MAGIC", "202401")),
            "comment": f"AIbot close: {reason}",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._filling_mode(pos.symbol),
        }
        result = mt5.order_send(request)
        ok = result is not None and result.retcode == mt5.TRADE_RETCODE_DONE
        return {"ok": ok, "order_id": position_id,
                "message": "closed" if ok else f"close failed: {self._order_error(result)}"}
