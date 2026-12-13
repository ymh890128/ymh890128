"""推送：设置了 TELEGRAM_BOT_TOKEN 和 TELEGRAM_CHAT_ID 就发 Telegram，否则只打印到终端。"""

from __future__ import annotations

import os

import requests


def send(text: str) -> None:
    print(text, flush=True)
    print("-" * 60, flush=True)
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": text, "disable_web_page_preview": True},
            timeout=20,
        )
        if r.status_code != 200:
            print(f"[telegram] 发送失败 {r.status_code}: {r.text[:200]}", flush=True)
    except requests.RequestException as e:
        print(f"[telegram] 发送失败: {e}", flush=True)
