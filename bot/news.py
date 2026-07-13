"""Economic calendar (free ForexFactory JSON feed, no API key needed).

Two independent features built on the same calendar cache:

1. Avoidance filter (default-on): `NewsCalendar.blackout_reason()` blocks new
   signal generation for a symbol's currencies around high-impact releases —
   see `strategy.scan_symbol()`. This is the safe default and matches what
   most prop-firm challenges (FundedNext etc.) require.

2. Breakout strategy (opt-in, `news.breakout.enabled` in config.yaml):
   `BreakoutTracker` arms a reference price ahead of a scheduled high-impact
   event, then fires a signal in the direction of the post-release move once
   it exceeds a volatility threshold. Higher risk — off by default.
"""
import logging
import time
from datetime import datetime, timezone

import requests

log = logging.getLogger("bot.news")

CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"

_IMPACT_RANK = {"low": 1, "medium": 2, "high": 3}

# ForexFactory has no gold/silver events of its own; XAU/XAG move on USD data.
_CCY_ALIASES = {"XAU": "USD", "XAG": "USD"}


def symbol_currencies(broker_symbol: str) -> set[str]:
    """Infer ISO currency codes a broker symbol is exposed to, e.g. EURUSD -> {EUR, USD}."""
    s = broker_symbol.upper().replace("/", "").replace("-", "").replace(":", "")
    codes = set()
    for i in range(0, len(s) - 2, 3):
        chunk = s[i:i + 3]
        if chunk.isalpha():
            codes.add(_CCY_ALIASES.get(chunk, chunk))
    return codes


def _parse_event_time(item: dict) -> float | None:
    raw = item.get("date")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


class NewsCalendar:
    """Fetches + caches the weekly economic calendar."""

    def __init__(self, cache_minutes: int = 30):
        self.cache_minutes = cache_minutes
        self._events: list[dict] = []
        self._fetched_at = 0.0

    def _refresh(self):
        if self._events and time.time() - self._fetched_at < self.cache_minutes * 60:
            return
        try:
            r = requests.get(CALENDAR_URL, timeout=15)
            r.raise_for_status()
            raw = r.json()
        except Exception as e:
            log.warning("Economic calendar fetch failed (keeping stale cache): %s", e)
            self._fetched_at = time.time()   # avoid hammering a failing endpoint
            return
        events = []
        for item in raw or []:
            ts = _parse_event_time(item)
            if ts is None:
                continue
            events.append({
                "title": item.get("title", ""),
                "country": (item.get("country") or "").upper(),
                "impact": (item.get("impact") or "").lower(),
                "ts": ts,
            })
        self._events = events
        self._fetched_at = time.time()
        log.info("Economic calendar refreshed: %s events", len(events))

    def events_in_window(self, currencies: set[str], start_ts: float, end_ts: float,
                          min_impact: str = "high") -> list[dict]:
        self._refresh()
        min_rank = _IMPACT_RANK.get(min_impact, 3)
        return sorted(
            (e for e in self._events
             if e["country"] in currencies
             and _IMPACT_RANK.get(e["impact"], 0) >= min_rank
             and start_ts <= e["ts"] <= end_ts),
            key=lambda e: e["ts"],
        )

    def blackout_reason(self, currencies: set[str], before_minutes: int, after_minutes: int,
                         min_impact: str = "high") -> str | None:
        """Is `now` inside a no-trade window around a high-impact event for these currencies?"""
        now = time.time()
        events = self.events_in_window(
            currencies, now - after_minutes * 60, now + before_minutes * 60, min_impact)
        if not events:
            return None
        e = events[0]
        when = datetime.fromtimestamp(e["ts"], tz=timezone.utc).strftime("%H:%M UTC")
        return f"{e['country']} {e['impact'].upper()}-impact '{e['title']}' at {when}"

    def upcoming(self, currencies: set[str], within_minutes: int,
                 min_impact: str = "high") -> dict | None:
        now = time.time()
        events = self.events_in_window(currencies, now, now + within_minutes * 60, min_impact)
        return events[0] if events else None


class BreakoutTracker:
    """Per-symbol arm/trigger state machine for the opt-in news-breakout strategy."""

    def __init__(self):
        self._armed: dict[str, dict] = {}

    @staticmethod
    def _event_key(event: dict) -> str:
        return f"{event['country']}|{event['title']}|{event['ts']}"

    def is_armed_for(self, broker_symbol: str, event: dict) -> bool:
        armed = self._armed.get(broker_symbol)
        return bool(armed and armed["event_key"] == self._event_key(event))

    def arm(self, broker_symbol: str, event: dict, reference_price: float, atr_value: float):
        self._armed[broker_symbol] = {
            "event_key": self._event_key(event),
            "event": event,
            "reference_price": reference_price,
            "atr": atr_value,
            "armed_at": time.time(),
        }
        log.info("Armed news breakout for %s ahead of %s %s (ref price %.6f)",
                 broker_symbol, event["country"], event["title"], reference_price)

    def disarm_if_stale(self, broker_symbol: str, trigger_minutes_after: int):
        armed = self._armed.get(broker_symbol)
        if not armed:
            return
        deadline = armed["event"]["ts"] + trigger_minutes_after * 60
        if time.time() > deadline:
            log.info("News breakout window expired for %s without a trigger", broker_symbol)
            self._armed.pop(broker_symbol, None)

    def check(self, broker_symbol: str, current_price: float, trigger_minutes_after: int,
              min_atr_multiple: float) -> tuple[str, dict, float] | None:
        """One-shot: if the release has happened and price has moved far enough, fire and clear."""
        armed = self._armed.get(broker_symbol)
        if not armed:
            return None
        event_ts = armed["event"]["ts"]
        now = time.time()
        if now < event_ts or now > event_ts + trigger_minutes_after * 60:
            return None
        atr_value = armed["atr"]
        if atr_value <= 0:
            return None
        move = current_price - armed["reference_price"]
        if abs(move) < min_atr_multiple * atr_value:
            return None
        side = "long" if move > 0 else "short"
        self._armed.pop(broker_symbol, None)
        return side, armed["event"], atr_value
