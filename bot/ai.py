"""Groq LLM signal analysis. Free tier: https://console.groq.com"""
import json
import logging
import os

import requests

log = logging.getLogger("bot.ai")

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

SYSTEM_PROMPT = """You are a disciplined intraday/swing trading analyst. You receive a technical
snapshot of one instrument and a suggested direction from a rule engine.

Decide whether this is a high-probability trade. Be selective — most setups should be rejected.
Consider: trend alignment (EMA20/50/200), RSI position, MACD momentum, volume confirmation,
and recent price change (avoid chasing extended moves).

Respond with ONLY a JSON object, no other text:
{
  "decision": "trade" | "skip",
  "side": "long" | "short",
  "confidence": 0-100,
  "reasoning": "one or two short sentences"
}"""


def analyze(market: str, symbol: str, snap: dict, suggested_side: str, model: str) -> dict | None:
    """Ask the LLM to validate a setup. Returns parsed dict or None on failure/skip."""
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        log.error("GROQ_API_KEY not set")
        return None

    user_msg = json.dumps({
        "market": market,
        "symbol": symbol,
        "suggested_side": suggested_side,
        "technical_snapshot": snap,
    }, indent=1)

    try:
        r = requests.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "temperature": 0.2,
                "max_tokens": 250,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_msg},
                ],
            },
            timeout=30,
        )
        r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"]
        out = json.loads(content)
        if out.get("decision") != "trade":
            log.info("AI skipped %s: %s", symbol, out.get("reasoning"))
            return None
        if out.get("side") not in ("long", "short"):
            return None
        out["confidence"] = int(out.get("confidence", 0))
        return out
    except Exception as e:
        log.error("Groq call failed for %s: %s", symbol, e)
        return None
