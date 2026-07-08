"""Approval workflow: signal -> Telegram message with buttons -> approve/reject/expire."""
import logging
import time

from .notify import Telegram, format_signal

log = logging.getLogger("bot.approvals")


class ApprovalManager:
    def __init__(self, telegram: Telegram, cfg: dict):
        self.tg = telegram
        self.required = cfg["approval"]["required"]
        self.timeout = cfg["approval"]["timeout_minutes"] * 60
        self.pending: dict[str, dict] = {}   # signal_id -> {signal, message_id, ts}

    def submit(self, signal) -> str:
        """Returns 'auto_approved', 'pending', 'blocked', or 'failed'."""
        if not self.required:
            return "auto_approved"
        if not self.tg or not self.tg.enabled:
            log.warning("Approval required, but Telegram is not configured; signal %s blocked", signal.id)
            return "blocked"
        text = format_signal(signal) + "\n\n⏳ Awaiting your approval…"
        message_id = self.tg.send(text, buttons=[[
            ("✅ Approve", f"approve:{signal.id}"),
            ("❌ Reject", f"reject:{signal.id}"),
        ]])
        if message_id is None:
            log.error("Telegram send failed for signal %s; approval not sent", signal.id)
            return "failed"
        self.pending[signal.id] = {"signal": signal, "message_id": message_id, "ts": time.time()}
        return "pending"

    def process(self, callbacks: list[dict] | None = None) -> list[tuple[str, object]]:
        """Poll Telegram; returns [('approved'|'rejected', signal)] and expires stale ones."""
        results = []
        for cb in callbacks if callbacks is not None else self.tg.poll_callbacks():
            data = cb["data"]
            if ":" not in data:
                continue
            action, sig_id = data.split(":", 1)
            item = self.pending.pop(sig_id, None)
            if not item:
                self.tg.answer_callback(cb["callback_id"], "Signal already handled or expired.")
                continue
            sig = item["signal"]
            if action == "approve":
                self.tg.answer_callback(cb["callback_id"], "Approved — executing.")
                self.tg.edit(item["message_id"], format_signal(sig) + "\n\n✅ <b>APPROVED — executing…</b>")
                results.append(("approved", sig))
            else:
                self.tg.answer_callback(cb["callback_id"], "Rejected.")
                self.tg.edit(item["message_id"], format_signal(sig) + "\n\n❌ <b>REJECTED</b>")
                results.append(("rejected", sig))

        # Expire stale
        now = time.time()
        for sig_id in list(self.pending.keys()):
            item = self.pending[sig_id]
            if now - item["ts"] > self.timeout:
                self.pending.pop(sig_id)
                self.tg.edit(item["message_id"],
                             format_signal(item["signal"]) + "\n\n⌛ <b>EXPIRED</b> (no response)")
                log.info("Signal %s expired without approval", sig_id)
        return results
