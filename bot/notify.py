"""Notifications: Telegram (fills/closes/monitoring + read-only controls) + email (SMTP)."""
import logging
import os
import smtplib
from email.mime.text import MIMEText

import requests

log = logging.getLogger("bot.notify")

TG_API = "https://api.telegram.org/bot{token}/{method}"


class Telegram:
    def __init__(self):
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        self.chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
        self.enabled = bool(self.token and self.chat_id)
        self._offset = 0
        if not self.enabled:
            log.warning("Telegram not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)")

    def _call(self, method: str, payload: dict) -> dict | None:
        try:
            r = requests.post(TG_API.format(token=self.token, method=method), json=payload, timeout=15)
            res = r.json()
            if not res.get("ok"):
                log.error("Telegram %s returned error: %s", method, res)
            return res
        except Exception as e:
            log.error("Telegram %s failed: %s", method, e)
            return None

    def send(self, text: str, buttons: list | None = None) -> int | None:
        """Send message. buttons = [[('label','callback_data'), ...]]. Returns message_id."""
        if not self.enabled:
            return None
        payload = {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML"}
        if buttons:
            payload["reply_markup"] = {
                "inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]
            }
        res = self._call("sendMessage", payload)
        if res and res.get("ok"):
            return res["result"]["message_id"]
        log.error("Telegram send failed: %s", res)
        return None

    def _chat_allowed(self, chat_id) -> bool:
        return str(chat_id) == str(self.chat_id)

    def edit(self, message_id: int, text: str):
        if self.enabled and message_id:
            self._call("editMessageText", {"chat_id": self.chat_id, "message_id": message_id,
                                           "text": text, "parse_mode": "HTML"})

    def poll_updates(self) -> dict:
        """Fetch Telegram commands and button presses for the configured chat."""
        if not self.enabled:
            return {"callbacks": [], "messages": []}
        res = self._call("getUpdates", {"offset": self._offset + 1, "timeout": 0,
                                        "allowed_updates": ["callback_query", "message"]})
        out = {"callbacks": [], "messages": []}
        if res and res.get("ok"):
            for upd in res["result"]:
                self._offset = max(self._offset, upd["update_id"])
                cq = upd.get("callback_query")
                if cq:
                    msg = cq.get("message") or {}
                    chat = msg.get("chat") or {}
                    if self._chat_allowed(chat.get("id")):
                        log.info("Telegram callback received: %s", cq.get("data", ""))
                        out["callbacks"].append({
                            "data": cq.get("data", ""),
                            "callback_id": cq["id"],
                            "message_id": msg.get("message_id"),
                        })
                    else:
                        log.warning("Ignoring Telegram callback from unauthorized chat %s", chat.get("id"))
                        self.answer_callback(cq["id"], "Unauthorized chat.")
                    continue

                msg = upd.get("message") or {}
                chat = msg.get("chat") or {}
                if self._chat_allowed(chat.get("id")):
                    log.info("Telegram message received: %s", msg.get("text", ""))
                    out["messages"].append({
                        "text": msg.get("text", ""),
                        "message_id": msg.get("message_id"),
                    })
                elif msg.get("text"):
                    log.warning("Ignoring Telegram message from unauthorized chat %s: %s",
                                chat.get("id"), msg.get("text", ""))
        return out

    def poll_callbacks(self) -> list[dict]:
        """Fetch pending button presses: [{'data': str, 'callback_id': str}]"""
        return self.poll_updates()["callbacks"]

    def answer_callback(self, callback_id: str, text: str):
        if self.enabled:
            self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})


class Email:
    def __init__(self):
        self.host = os.environ.get("EMAIL_SMTP_HOST", "")
        self.port = int(os.environ.get("EMAIL_SMTP_PORT", "587") or 587)
        self.user = os.environ.get("EMAIL_USER", "")
        self.password = os.environ.get("EMAIL_PASSWORD", "")
        self.to = os.environ.get("EMAIL_TO", "") or self.user
        self.enabled = bool(self.host and self.user and self.password)

    def send(self, subject: str, body: str):
        if not self.enabled:
            return
        try:
            msg = MIMEText(body)
            msg["Subject"] = subject
            msg["From"] = self.user
            msg["To"] = self.to
            with smtplib.SMTP(self.host, self.port, timeout=20) as s:
                s.starttls()
                s.login(self.user, self.password)
                s.sendmail(self.user, [self.to], msg.as_string())
        except Exception as e:
            log.error("Email send failed: %s", e)


class Notifier:
    """Unified fan-out to Telegram + email based on config toggles."""

    def __init__(self, cfg: dict):
        n = cfg.get("notifications", {})
        self.telegram = Telegram() if n.get("telegram", True) else None
        self.email = Email() if n.get("email", False) else None

    def info(self, subject: str, body_html: str, body_plain: str | None = None):
        if self.telegram:
            self.telegram.send(body_html)
        if self.email and self.email.enabled:
            self.email.send(subject, body_plain or _strip_html(body_html))


def _strip_html(s: str) -> str:
    for tag in ("<b>", "</b>", "<i>", "</i>", "<code>", "</code>"):
        s = s.replace(tag, "")
    return s


def format_signal(sig) -> str:
    emoji = "🟢 LONG" if sig.side == "long" else "🔴 SHORT"
    return (
        f"<b>{emoji} — {sig.broker_symbol}</b> ({sig.market}, {sig.mode})\n\n"
        f"Entry: <code>{sig.entry}</code>\n"
        f"Stop-loss: <code>{sig.stop_loss}</code>\n"
        f"Take-profit: <code>{sig.take_profit}</code>  (R:R {sig.risk_reward()})\n"
        f"Quantity: <code>{sig.quantity}</code>\n"
        f"AI confidence: <b>{sig.confidence}%</b>\n\n"
        f"<i>{sig.reasoning}</i>"
    )
