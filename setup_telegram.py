"""One-time helper: prints your Telegram chat id.

1. Create a bot with @BotFather (/newbot) and put the token in .env
2. Send any message to your new bot in Telegram
3. Run:  python setup_telegram.py
"""
import os

import requests
from dotenv import load_dotenv

load_dotenv()
token = os.environ.get("TELEGRAM_BOT_TOKEN")
if not token:
    raise SystemExit("Set TELEGRAM_BOT_TOKEN in .env first (get it from @BotFather).")

r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=15).json()
if not r.get("ok"):
    raise SystemExit(f"Telegram error: {r}")

chats = {u["message"]["chat"]["id"]: u["message"]["chat"].get("first_name", "?")
         for u in r["result"] if "message" in u}
if not chats:
    raise SystemExit("No messages found. Send your bot a message in Telegram first, then rerun.")

for cid, name in chats.items():
    print(f"TELEGRAM_CHAT_ID={cid}   ({name})")
print("\nCopy the TELEGRAM_CHAT_ID line into your .env")
