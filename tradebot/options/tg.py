"""Короткие сообщения отдела опционов в общую группу (тем же ботом, что и отчёты; только отправка)."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def chat() -> str:
    try:
        moved = (ROOT / "state" / "crypto" / "group_id.txt").read_text().strip()
    except OSError:
        moved = ""
    group = os.getenv("TELEGRAM_GROUP_CHAT_ID", "").strip()
    return (moved if moved and group else group) or os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "")


def send(text: str) -> bool:
    if os.getenv("OPT_TELEGRAM", "on").lower() in ("off", "no", "0") or not text:
        return False
    token = os.getenv("CRYPTO_TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
    cid = chat()
    if not token or not cid:
        return False
    try:
        import requests
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": cid, "text": text[:3900], "disable_web_page_preview": "true"}, timeout=15)
        return r.status_code == 200
    except Exception as e:  # noqa: BLE001
        print(f"options tg: {type(e).__name__}", flush=True)
        return False
