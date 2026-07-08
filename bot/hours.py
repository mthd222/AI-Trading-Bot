"""Market-hours checks (IST-based for NSE)."""
from datetime import datetime, time as dtime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
UTC = timezone.utc


def is_open(kind: str) -> bool:
    if kind == "24x7":
        return True
    if kind == "forex":
        # Forex: Mon 00:00 UTC – Fri 21:00 UTC (approx; weekend closed)
        now = datetime.now(UTC)
        if now.weekday() == 5:  # Saturday
            return False
        if now.weekday() == 6:  # Sunday — opens ~21:00 UTC
            return now.time() >= dtime(21, 0)
        if now.weekday() == 4:  # Friday — closes ~21:00 UTC
            return now.time() < dtime(21, 0)
        return True
    if kind == "nse":
        now = datetime.now(IST)
        if now.weekday() >= 5:
            return False
        return dtime(9, 15) <= now.time() <= dtime(15, 30)
    return True
