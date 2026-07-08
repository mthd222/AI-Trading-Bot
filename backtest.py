"""Quick backtest of the rule layer (no AI calls) with the same ATR SL/TP logic.

Usage:
    python backtest.py BTC-USD
    python backtest.py RELIANCE.NS EURUSD=X
    python backtest.py --auto
Gives a rough idea of the rule engine's edge. The live bot is stricter
(the AI rejects most rule signals), so treat this as an upper bound on trade count.
"""
import sys

import yaml

from bot import data, indicators


def backtest(symbol: str, cfg: dict):
    df = data.get_candles(symbol, "15m", bars=800)
    if df is None:
        print(f"{symbol}: no data")
        return

    sl_mult = cfg["risk"]["atr_sl_multiplier"]
    tp_mult = cfg["risk"]["atr_tp_multiplier"]
    atr = indicators.atr(df)

    trades = []
    open_trade = None

    for i in range(220, len(df)):
        row = df.iloc[i]
        if open_trade:
            side, sl, tp, entry = open_trade
            hit = None
            if side == "long":
                if row["low"] <= sl:
                    hit = ("stop_loss", sl)
                elif row["high"] >= tp:
                    hit = ("take_profit", tp)
            else:
                if row["high"] >= sl:
                    hit = ("stop_loss", sl)
                elif row["low"] <= tp:
                    hit = ("take_profit", tp)
            if hit:
                reason, px = hit
                direction = 1 if side == "long" else -1
                trades.append(((px - entry) / entry) * direction * 100)
                open_trade = None
            continue

        snap = indicators.snapshot(df.iloc[: i + 1])
        side = indicators.rule_prefilter(snap)
        if side:
            entry = float(row["close"])
            a = float(atr.iloc[i])
            if side == "long":
                open_trade = (side, entry - sl_mult * a, entry + tp_mult * a, entry)
            else:
                open_trade = (side, entry + sl_mult * a, entry - tp_mult * a, entry)

    if not trades:
        print(f"{symbol}: no completed trades in sample")
        return
    wins = [t for t in trades if t > 0]
    total = sum(trades)
    print(f"{symbol}: {len(trades)} trades | win rate {len(wins)/len(trades)*100:.0f}% | "
          f"total {total:+.2f}% | avg {total/len(trades):+.3f}%/trade")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--auto":
        symbols = ["EURUSD=X", "BTC-USD", "RELIANCE.NS"]
    else:
        symbols = sys.argv[1:] or ["BTC-USD", "EURUSD=X", "RELIANCE.NS"]
    with open("config.yaml") as f:
        config = yaml.safe_load(f)
    for s in symbols:
        backtest(s, config)
