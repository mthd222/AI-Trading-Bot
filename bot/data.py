"""Market data via yfinance (free): Indian stocks (.NS), forex (=X), crypto (-USD)."""
import logging

import pandas as pd
import requests
import urllib3
import yfinance as yf

log = logging.getLogger("bot.data")

_TF_MAP = {"5m": "5m", "15m": "15m", "30m": "30m", "1h": "60m", "1d": "1d"}
_PERIOD = {"5m": "5d", "15m": "1mo", "30m": "1mo", "60m": "3mo", "1d": "1y"}
_SYMBOL_ALIASES = {
    "XAUUSD=X": "GC=F",  # Yahoo no longer serves XAUUSD=X reliably; use COMEX gold futures for signals.
}

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


def _build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    session.verify = False
    return session


def _download_yf(symbol: str, interval: str, period: str):
    session = _build_session()
    return yf.download(
        symbol,
        interval=interval,
        period=period,
        progress=False,
        auto_adjust=True,
        multi_level_index=False,
        timeout=30,
        threads=False,
        session=session,
    )


def get_candles(symbol: str, timeframe: str = "15m", bars: int = 200) -> pd.DataFrame | None:
    """Return OHLCV DataFrame (open/high/low/close/volume) or None on failure."""
    interval = _TF_MAP.get(timeframe, "15m")
    download_symbol = _SYMBOL_ALIASES.get(symbol, symbol)
    try:
        df = _download_yf(download_symbol, interval, _PERIOD.get(interval, "1mo"))
        if df is None or df.empty:
            log.warning("No data for %s", symbol)
            return None
        df = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
        df = df.dropna().tail(bars)
        if len(df) < 50:
            log.warning("Not enough candles for %s: got %s, need at least 50", symbol, len(df))
            return None
        return df
    except Exception as e:
        log.error("Data fetch failed for %s: %s", symbol, e)
        return None


def last_price(symbol: str) -> float | None:
    """Latest traded price (used for SL/TP monitoring in paper mode)."""
    download_symbol = _SYMBOL_ALIASES.get(symbol, symbol)
    try:
        df = _download_yf(download_symbol, "1m", "1d")
        if df is None or df.empty:
            return None
        return float(df["Close"].iloc[-1]) if "Close" in df else float(df["close"].iloc[-1])
    except Exception as e:
        log.error("Price fetch failed for %s: %s", symbol, e)
        return None
