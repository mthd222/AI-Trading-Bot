"""Technical indicators in pure pandas/numpy (no TA-Lib needed)."""
import numpy as np
import pandas as pd


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def macd(close: pd.Series):
    line = ema(close, 12) - ema(close, 26)
    signal = line.ewm(span=9, adjust=False).mean()
    return line, signal, line - signal


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / period, adjust=False).mean()


def snapshot(df: pd.DataFrame) -> dict:
    """Indicator snapshot of the latest bar, fed to rules + the AI."""
    close = df["close"]
    macd_line, macd_sig, macd_hist = macd(close)
    a = atr(df)
    vol_avg = df["volume"].rolling(20).mean()
    last = -1
    return {
        "price": round(float(close.iloc[last]), 6),
        "ema20": round(float(ema(close, 20).iloc[last]), 6),
        "ema50": round(float(ema(close, 50).iloc[last]), 6),
        "ema200": round(float(ema(close, 200).iloc[last]), 6) if len(df) >= 200 else None,
        "rsi14": round(float(rsi(close).iloc[last]), 2),
        "macd_hist": round(float(macd_hist.iloc[last]), 6),
        "macd_hist_prev": round(float(macd_hist.iloc[last - 1]), 6),
        "atr14": round(float(a.iloc[last]), 6),
        "volume_ratio": round(float(df["volume"].iloc[last] / vol_avg.iloc[last]), 2)
        if vol_avg.iloc[last] and not np.isnan(vol_avg.iloc[last]) and vol_avg.iloc[last] > 0 else 1.0,
        "change_5bar_pct": round(float((close.iloc[last] / close.iloc[last - 5] - 1) * 100), 3),
        "change_20bar_pct": round(float((close.iloc[last] / close.iloc[last - 20] - 1) * 100), 3),
    }


def rule_prefilter(snap: dict) -> str | None:
    """Cheap rule check before spending an AI call.
    Returns 'long', 'short' or None (no setup worth analyzing)."""
    price, e20, e50 = snap["price"], snap["ema20"], snap["ema50"]
    r = snap["rsi14"]
    macd_up = snap["macd_hist"] > snap["macd_hist_prev"]
    macd_down = snap["macd_hist"] < snap["macd_hist_prev"]

    if price > e20 > e50 and 45 <= r <= 70 and macd_up:
        return "long"
    if r <= 32 and macd_up:               # oversold bounce
        return "long"
    if price < e20 < e50 and 30 <= r <= 55 and macd_down:
        return "short"
    if r >= 68 and macd_down:             # overbought fade
        return "short"
    return None
