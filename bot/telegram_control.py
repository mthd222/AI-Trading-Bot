"""Telegram account controls: status, balances, open trades, P/L, and closes."""
from __future__ import annotations

import html
import logging

from . import journal

log = logging.getLogger("bot.telegram_control")


HELP_TEXT = """<b>Trading controls</b>

/status - bot, account, and open trade summary
/balance - paper and live MT5 balance/equity
/open - list open trades with close buttons
/pnl - today's closed P/L and floating P/L
/close &lt;id&gt; - close one trade by ticket/id
/close all - close all open paper and MT5 trades
/help - show this menu

Examples:
<code>/close 123456789</code>
<code>/close paper:abc123</code>
<code>/close mt5:123456789</code>"""


class TelegramControl:
    def __init__(self, bot):
        self.bot = bot

    def process_updates(self, updates: dict) -> None:
        for msg in updates.get("messages", []):
            self._handle_message((msg.get("text") or "").strip())
        for cb in updates.get("callbacks", []):
            self._handle_callback(cb)

    def _handle_message(self, text: str):
        if not text.startswith("/"):
            return
        command, _, arg = text.partition(" ")
        command = command.split("@", 1)[0].lower()
        arg = arg.strip()
        if command in ("/help", "/start", "/controls"):
            self._send(HELP_TEXT)
        elif command == "/status":
            self._send(self.status_text())
        elif command == "/balance":
            self._send(self.balance_text())
        elif command == "/open":
            self._send_open_trades()
        elif command == "/pnl":
            self._send(self.pnl_text())
        elif command == "/close":
            if not arg:
                self._send("Usage: <code>/close &lt;id&gt;</code> or <code>/close all</code>")
            else:
                self._send(self.close_text(arg))

    def _handle_callback(self, cb: dict) -> None:
        payload = cb.get("data", "")
        if not payload.startswith("control:"):
            self.bot.telegram.answer_callback(cb["callback_id"], "Unknown control.")
            return
        _, action, value = (payload.split(":", 2) + [""])[:3]
        if action == "refresh":
            self.bot.telegram.answer_callback(cb["callback_id"], "Refreshing.")
            self._send_open_trades()
        elif action == "close":
            self.bot.telegram.answer_callback(cb["callback_id"], "Closing trade.")
            self._send(self.close_text(value))
        else:
            self.bot.telegram.answer_callback(cb["callback_id"], "Unknown control.")

    def status_text(self) -> str:
        live_errors = self._ensure_live_brokers()
        open_positions = self._all_open_positions()
        news_cfg = self.bot.cfg.get("news", {})
        breakout_on = news_cfg.get("breakout", {}).get("enabled", False)
        lines = [
            "<b>Bot status</b>",
            f"Running: <code>{self.bot.running}</code>",
            "Execution mode: <code>direct (no approval step)</code>",
            f"Open trades: <code>{len(open_positions)}</code>",
            f"News filter: <code>{news_cfg.get('enabled', False)}</code>  "
            f"Breakout trading: <code>{breakout_on}</code>",
            "",
            self.balance_text(include_title=False),
        ]
        if self.bot.propfirm:
            lines.extend(["", html.escape(self.bot.propfirm.status_text())])
        if live_errors:
            lines.extend(["", "<b>Live broker warnings</b>", *[html.escape(e) for e in live_errors]])
        return "\n".join(lines)

    def balance_text(self, include_title: bool = True) -> str:
        live_errors = self._ensure_live_brokers()
        lines = ["<b>Balances</b>"] if include_title else []
        enabled_markets = [m for m, c in self.bot.cfg["markets"].items() if c.get("enabled")]
        if enabled_markets:
            lines.append("<b>Paper</b>")
            for market in enabled_markets:
                lines.append(f"{html.escape(market)}: <code>{self.bot.paper.balance(market):,.2f}</code>")

        for name, broker in self.bot.live_brokers.items():
            try:
                summary = broker.account_summary() if hasattr(broker, "account_summary") else None
            except Exception as exc:
                summary = {"ok": False, "message": str(exc)}
            if not summary:
                continue
            if not summary.get("ok"):
                lines.append(f"{html.escape(name)}: {html.escape(summary.get('message', 'unavailable'))}")
                continue
            currency = html.escape(str(summary["currency"]))
            lines.extend([
                f"<b>{html.escape(name.upper())}</b> account <code>{summary['login']}</code>",
                f"Balance: <code>{summary['balance']:,.2f} {currency}</code>",
                f"Equity: <code>{summary['equity']:,.2f} {currency}</code>",
                f"Floating P/L: <code>{summary['profit']:+,.2f} {currency}</code>",
                f"Free margin: <code>{summary['margin_free']:,.2f} {currency}</code>",
            ])
            if "margin_mode" in summary:
                lines.append(f"Margin mode: <code>{html.escape(summary['margin_mode'])}</code>")
        if live_errors:
            lines.extend(["<b>Live broker warnings</b>", *[html.escape(e) for e in live_errors]])
        return "\n".join(lines)

    def pnl_text(self) -> str:
        stats = journal.today_stats()
        floating = sum(pos.get("pnl", 0.0) for pos in self._all_open_positions())
        sign = "+" if stats["pnl"] >= 0 else ""
        fsign = "+" if floating >= 0 else ""
        return (
            "<b>P/L</b>\n"
            f"Closed today: <code>{sign}{stats['pnl']:,.2f}</code>\n"
            f"Closed trades: <code>{stats['closed']}</code>\n"
            f"Wins: <code>{stats['wins']}</code>\n"
            f"Floating open P/L: <code>{fsign}{floating:,.2f}</code>"
        )

    def _send_open_trades(self):
        positions = self._all_open_positions()
        if not positions:
            self._send("<b>Open trades</b>\nNo open trades.")
            return
        lines = ["<b>Open trades</b>"]
        buttons = []
        for pos in positions:
            broker_id = f"{pos['broker']}:{pos['id']}"
            sign = "+" if pos.get("pnl", 0.0) >= 0 else ""
            lines.append(
                f"<code>{html.escape(broker_id)}</code> "
                f"{html.escape(pos['side'].upper())} {html.escape(pos['symbol'])} "
                f"qty <code>{pos['quantity']}</code>\n"
                f"Entry <code>{pos['entry']}</code> Current <code>{pos.get('price', '')}</code> "
                f"P/L <code>{sign}{pos.get('pnl', 0.0):,.2f}</code>"
            )
            buttons.append([(f"Close {pos['symbol']} {pos['id']}", f"control:close:{broker_id}")])
        buttons.append([("Refresh", "control:refresh:open")])
        self.bot.telegram.send("\n\n".join(lines), buttons=buttons)

    def close_text(self, target: str) -> str:
        target = target.strip()
        if target.lower() == "all":
            results = [self._close_position(pos) for pos in self._all_open_positions()]
            if not results:
                return "No open trades to close."
            return "<b>Close all requested</b>\n" + "\n".join(results)

        pos = self._find_position(target)
        if not pos:
            return f"Trade not found: <code>{html.escape(target)}</code>"
        return self._close_position(pos)

    def _close_position(self, pos: dict) -> str:
        broker = self.bot.paper if pos["broker"] == "paper" else self.bot.live_brokers.get(pos["broker"])
        if broker is None:
            return f"{html.escape(pos['broker'])}:{html.escape(pos['id'])} broker unavailable"
        res = broker.close_position(pos["id"], "telegram")
        label = f"{pos['broker']}:{pos['id']} {pos['symbol']}"
        if res.get("ok"):
            pnl = res.get("pnl")
            if pnl is not None:
                journal.record("closed", pnl=pnl, note="telegram", symbol=pos["symbol"], market=pos.get("market", ""))
                return f"Closed <code>{html.escape(label)}</code> P/L <code>{pnl:+,.2f}</code>"
            journal.record("closed", note="telegram", symbol=pos["symbol"], market=pos.get("market", ""))
            return f"Closed <code>{html.escape(label)}</code>"
        return f"Close failed <code>{html.escape(label)}</code>: {html.escape(res.get('message', 'unknown error'))}"

    def _find_position(self, target: str) -> dict | None:
        target = target.strip()
        for pos in self._all_open_positions():
            broker_id = f"{pos['broker']}:{pos['id']}"
            if target == pos["id"] or target.lower() == broker_id.lower():
                return pos
        return None

    def _all_open_positions(self) -> list[dict]:
        positions = self._paper_positions()
        for name, broker in self.bot.live_brokers.items():
            if hasattr(broker, "open_positions"):
                try:
                    broker_positions = broker.open_positions()
                except Exception as exc:
                    log.warning("Telegram control could not read %s positions: %s", name, exc)
                    continue
                for pos in broker_positions:
                    pos.setdefault("broker", name)
                    positions.append(pos)
        return positions

    def _paper_positions(self) -> list[dict]:
        out = []
        for pos in self.bot.paper.open_positions():
            price = pos.get("last_price") or pos["entry"]
            direction = 1 if pos["side"] == "long" else -1
            pnl = (price - pos["entry"]) * direction * pos["quantity"]
            out.append({
                "broker": "paper",
                "id": pos["id"],
                "market": pos["market"],
                "symbol": pos["symbol"],
                "side": pos["side"],
                "quantity": pos["quantity"],
                "entry": pos["entry"],
                "price": round(price, 6),
                "stop_loss": pos["stop_loss"],
                "take_profit": pos["take_profit"],
                "pnl": round(pnl, 2),
            })
        return out

    def _ensure_live_brokers(self) -> list[str]:
        errors = []
        for market, mcfg in self.bot.cfg["markets"].items():
            if not mcfg.get("enabled") or mcfg.get("mode") != "live":
                continue
            name = mcfg["broker"]
            if name in self.bot.live_brokers:
                continue
            try:
                self.bot.live_brokers[name] = self.bot.broker_for(market)
            except Exception as exc:
                msg = f"{market}/{name}: {exc}"
                log.warning("Telegram control could not connect live broker: %s", msg)
                errors.append(msg)
        return errors

    def _send(self, text: str):
        if self.bot.telegram:
            self.bot.telegram.send(text)
