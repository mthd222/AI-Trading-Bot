"""SQLite trade journal — every signal, decision and closed trade is recorded."""
import os
import sqlite3
import time

_STATE_DIR = os.environ.get("BOT_STATE_DIR") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(_STATE_DIR, "journal.db")


def _conn():
    c = sqlite3.connect(DB)
    c.execute("""CREATE TABLE IF NOT EXISTS journal (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL,
        signal_id TEXT,
        market TEXT,
        symbol TEXT,
        side TEXT,
        event TEXT,          -- signal | approved | rejected | expired | filled | closed | error
        entry REAL, stop_loss REAL, take_profit REAL, quantity REAL,
        confidence INTEGER,
        pnl REAL,
        note TEXT
    )""")
    return c


def record(event: str, sig=None, pnl: float | None = None, note: str = "", symbol: str = "", market: str = ""):
    c = _conn()
    if sig is not None:
        c.execute(
            "INSERT INTO journal (ts, signal_id, market, symbol, side, event, entry, stop_loss, take_profit, quantity, confidence, pnl, note) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (time.time(), sig.id, sig.market, sig.broker_symbol, sig.side, event,
             sig.entry, sig.stop_loss, sig.take_profit, sig.quantity, sig.confidence, pnl, note))
    else:
        c.execute("INSERT INTO journal (ts, event, pnl, note, symbol, market) VALUES (?,?,?,?,?,?)",
                  (time.time(), event, pnl, note, symbol, market))
    c.commit()
    c.close()


def today_stats() -> dict:
    c = _conn()
    since = time.time() - 24 * 3600
    row = c.execute(
        "SELECT COUNT(*), COALESCE(SUM(pnl),0), SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END) "
        "FROM journal WHERE event='closed' AND ts>=?", (since,)).fetchone()
    signals = c.execute("SELECT COUNT(*) FROM journal WHERE event='signal' AND ts>=?", (since,)).fetchone()[0]
    c.close()
    closed, pnl, wins = row
    return {"signals": signals, "closed": closed or 0, "pnl": round(pnl or 0, 2), "wins": wins or 0}
