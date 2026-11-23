#!/usr/bin/env python3
"""Send a text file to the user's Telegram via @nora492bot.
Credentials: this project's own .env first, else the shared local fallback
~/workspace/crypto-price-monitor/.env. Values are never printed.
Usage: send_tg.py <message_file>  -- splits into <3900-char chunks, plain text.
"""
import sys, json, urllib.request, urllib.parse, pathlib

HERE = pathlib.Path(__file__).resolve().parent
ENV_CANDIDATES = [HERE / ".env",
                  pathlib.Path.home() / "workspace/crypto-price-monitor/.env"]

def load_env():
    for p in ENV_CANDIDATES:
        if p.exists():
            env = {}
            for line in p.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
            if env.get("TELEGRAM_BOT_TOKEN") and env.get("TELEGRAM_CHAT_ID"):
                return env
    return {}

def main():
    if len(sys.argv) != 2:
        print("usage: send_tg.py <message_file>"); return 2
    text = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8").strip()
    if not text:
        print("empty message"); return 2
    env = load_env()
    token, chat = env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("missing TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID"); return 1
    chunks, cur = [], ""
    for para in text.split("\n"):
        if len(cur) + len(para) + 1 > 3900:
            chunks.append(cur); cur = para
        else:
            cur = cur + "\n" + para if cur else para
    if cur: chunks.append(cur)
    ids = []
    for c in chunks:
        data = urllib.parse.urlencode({"chat_id": chat, "text": c}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
        with urllib.request.urlopen(req, timeout=30) as r:
            resp = json.loads(r.read())
        if not resp.get("ok"):
            print("telegram send failed:", resp.get("description")); return 1
        ids.append(resp["result"]["message_id"])
    print("sent message_ids:", ",".join(str(i) for i in ids))
    return 0

if __name__ == "__main__":
    sys.exit(main())
