"""Turns data + rules + AI into a concrete TradeSignal with SL/TP and size."""
import logging
import time
from dataclasses import dataclass, field

from . import ai, data, indicators, news

log = logging.getLogger("bot.strategy")


@dataclass
class TradeSignal:
    id: str
    market: str            # crypto | forex | india
    data_symbol: str       # yfinance symbol
    broker_symbol: str
    side: str              # long | short
    entry: float
    stop_loss: float
    take_profit: float
    quantity: float
    confidence: int
    reasoning: str
    mode: str              # paper | live
    created_at: float = field(default_factory=time.time)

    def risk_reward(self) -> float:
        risk = abs(self.entry - self.stop_loss)
        reward = abs(self.take_profit - self.entry)
        return round(reward / risk, 2) if risk else 0.0


_last_signal_ts: dict[str, float] = {}


def scan_symbol(market: str, sym: dict, cfg: dict, balance: float, mode: str,
                 calendar: "news.NewsCalendar | None" = None) -> TradeSignal | None:
    """Full pipeline for one symbol: candles -> indicators -> rules -> AI -> signal."""
    data_symbol, broker_symbol = sym["data"], sym["broker"]

    cooldown = cfg["ai"].get("cooldown_minutes", 60) * 60
    remaining = cooldown - (time.time() - _last_signal_ts.get(data_symbol, 0))
    if remaining > 0:
        log.info("No signal for %s: cooldown active for %.0f more minutes", broker_symbol, remaining / 60)
        return None

    news_cfg = cfg.get("news", {})
    if calendar is not None and news_cfg.get("enabled") and market in news_cfg.get("applies_to_markets", []):
        reason = calendar.blackout_reason(
            news.symbol_currencies(broker_symbol),
            news_cfg.get("block_minutes_before", 15),
            news_cfg.get("block_minutes_after", 15),
            news_cfg.get("min_impact", "high"),
        )
        if reason:
            log.info("No signal for %s: news blackout — %s", broker_symbol, reason)
            return None

    df = data.get_candles(data_symbol, cfg["markets"][market].get("timeframe", "15m"))
    if df is None:
        log.info("No signal for %s: market data unavailable", broker_symbol)
        return None

    snap = indicators.snapshot(df)
    side = indicators.rule_prefilter(snap)
    if not side:
        log.info("No signal for %s: no rule setup (price=%s rsi=%s macd_hist=%s)",
                 broker_symbol, snap["price"], snap["rsi14"], snap["macd_hist"])
        return None

    verdict = ai.analyze(market, data_symbol, snap, side, cfg["ai"]["model"])
    if not verdict:
        log.info("No signal for %s: AI rejected %s setup", broker_symbol, side)
        return None
    if verdict["confidence"] < cfg["ai"]["min_confidence"]:
        log.info("No signal for %s: AI confidence %s below min %s",
                 broker_symbol, verdict["confidence"], cfg["ai"]["min_confidence"])
        return None
    side = verdict["side"]

    entry = snap["price"]
    a = snap["atr14"]
    sl_mult = cfg["risk"]["atr_sl_multiplier"]
    tp_mult = cfg["risk"]["atr_tp_multiplier"]
    if side == "long":
        stop_loss, take_profit = entry - sl_mult * a, entry + tp_mult * a
    else:
        stop_loss, take_profit = entry + sl_mult * a, entry - tp_mult * a

    # Position size: risk a fixed % of balance between entry and SL
    risk_amount = balance * cfg["risk"]["risk_per_trade_pct"] / 100
    per_unit_risk = abs(entry - stop_loss)
    if per_unit_risk <= 0:
        log.info("No signal for %s: invalid risk distance", broker_symbol)
        return None
    quantity = risk_amount / per_unit_risk
    if market == "india":
        quantity = max(1, int(quantity))          # whole shares
    else:
        quantity = round(quantity, 6)

    _last_signal_ts[data_symbol] = time.time()

    return TradeSignal(
        id=f"{market}-{broker_symbol}-{int(time.time())}",
        market=market,
        data_symbol=data_symbol,
        broker_symbol=broker_symbol,
        side=side,
        entry=round(entry, 6),
        stop_loss=round(stop_loss, 6),
        take_profit=round(take_profit, 6),
        quantity=quantity,
        confidence=verdict["confidence"],
        reasoning=verdict.get("reasoning", ""),
        mode=mode,
    )


def news_breakout_scan(market: str, sym: dict, cfg: dict, balance: float, mode: str,
                        calendar: "news.NewsCalendar", tracker: "news.BreakoutTracker") -> TradeSignal | None:
    """Opt-in strategy (config.yaml `news.breakout`): arm a reference price ahead of a
    scheduled high-impact event, then fire in the direction of the post-release move once
    it clears a volatility threshold. Skips the AI gate — time-critical by design."""
    data_symbol, broker_symbol = sym["data"], sym["broker"]
    bcfg = cfg["news"]["breakout"]
    currencies = news.symbol_currencies(broker_symbol)
    min_impact = bcfg.get("min_impact", "high")
    trigger_minutes_after = bcfg.get("trigger_minutes_after", 10)

    event = calendar.upcoming(currencies, bcfg.get("arm_minutes_before", 3), min_impact)
    if event and not tracker.is_armed_for(broker_symbol, event):
        df = data.get_candles(data_symbol, cfg["markets"][market].get("timeframe", "15m"))
        price = data.last_price(data_symbol)
        if df is not None and price is not None:
            atr_value = float(indicators.atr(df).iloc[-1])
            tracker.arm(broker_symbol, event, price, atr_value)

    tracker.disarm_if_stale(broker_symbol, trigger_minutes_after)

    current_price = data.last_price(data_symbol)
    if current_price is None:
        return None
    result = tracker.check(broker_symbol, current_price, trigger_minutes_after,
                            bcfg.get("min_atr_multiple", 1.2))
    if not result:
        return None
    side, fired_event, atr_value = result

    cooldown = cfg["ai"].get("cooldown_minutes", 60) * 60
    remaining = cooldown - (time.time() - _last_signal_ts.get(data_symbol, 0))
    if remaining > 0:
        log.info("News breakout for %s ignored: symbol cooldown active", broker_symbol)
        return None

    entry = current_price
    sl_mult = cfg["risk"]["atr_sl_multiplier"]
    tp_mult = cfg["risk"]["atr_tp_multiplier"]
    if side == "long":
        stop_loss, take_profit = entry - sl_mult * atr_value, entry + tp_mult * atr_value
    else:
        stop_loss, take_profit = entry + sl_mult * atr_value, entry - tp_mult * atr_value

    risk_amount = balance * cfg["risk"]["risk_per_trade_pct"] / 100
    per_unit_risk = abs(entry - stop_loss)
    if per_unit_risk <= 0:
        return None
    quantity = risk_amount / per_unit_risk
    quantity = max(1, int(quantity)) if market == "india" else round(quantity, 6)

    _last_signal_ts[data_symbol] = time.time()

    return TradeSignal(
        id=f"{market}-{broker_symbol}-news-{int(time.time())}",
        market=market,
        data_symbol=data_symbol,
        broker_symbol=broker_symbol,
        side=side,
        entry=round(entry, 6),
        stop_loss=round(stop_loss, 6),
        take_profit=round(take_profit, 6),
        quantity=quantity,
        confidence=0,
        reasoning=f"News breakout: {fired_event['country']} {fired_event['impact'].upper()} '{fired_event['title']}'",
        mode=mode,
    )
