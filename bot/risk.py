"""Portfolio-level risk guards: max open trades, daily loss circuit breaker."""
import logging
from datetime import datetime, timedelta, timezone

log = logging.getLogger("bot.risk")

IST = timezone(timedelta(hours=5, minutes=30))


class RiskManager:
    def __init__(self, cfg: dict):
        self.cfg = cfg["risk"]
        self._day = self._today()
        self._daily_pnl = 0.0
        self.halted = False

    def _today(self) -> str:
        return datetime.now(IST).strftime("%Y-%m-%d")

    def _roll_day(self):
        if self._today() != self._day:
            self._day = self._today()
            self._daily_pnl = 0.0
            if self.halted:
                log.info("New day — trading resumed after daily-loss halt.")
            self.halted = False

    def record_pnl(self, pnl: float, balance: float):
        self._roll_day()
        self._daily_pnl += pnl
        limit = -balance * self.cfg["max_daily_loss_pct"] / 100
        if self._daily_pnl <= limit and not self.halted:
            self.halted = True
            log.warning("Daily loss limit hit (%.2f). Trading halted until tomorrow.", self._daily_pnl)

    def can_open(self, open_trades: int) -> tuple[bool, str]:
        self._roll_day()
        if self.halted:
            return False, "daily loss limit reached — halted until tomorrow"
        if open_trades >= self.cfg["max_open_trades"]:
            return False, f"max open trades ({self.cfg['max_open_trades']}) reached"
        return True, ""

    @property
    def daily_pnl(self) -> float:
        self._roll_day()
        return self._daily_pnl
