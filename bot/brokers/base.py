"""Broker interface. All brokers (paper, MT5/OctaFX, Zerodha) implement this."""
from abc import ABC, abstractmethod


class Broker(ABC):
    name = "base"

    @abstractmethod
    def place_order(self, signal) -> dict:
        """Execute entry with SL/TP. Returns {'ok': bool, 'order_id': str, 'message': str}."""

    @abstractmethod
    def close_position(self, position_id: str, reason: str) -> dict:
        """Close/square-off a position."""

    def monitor(self) -> list[dict]:
        """Return list of closed-position events since last call:
        [{'position_id', 'symbol', 'side', 'pnl', 'reason', 'exit_price'}].
        Brokers with native SL/TP (MT5) may return [] and rely on the platform."""
        return []
