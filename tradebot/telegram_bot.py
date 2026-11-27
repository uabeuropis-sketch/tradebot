"""Telegram control panel (long polling, no extra dependencies).

Commands (only from TELEGRAM_ALLOWED_CHAT_ID):
  /status  — account equity, mode, pause state, positions
  /report  — last journal entries
  /pause   — stop opening new trades
  /resume  — resume
  /baskets — state of each basket (value is tracked by the daily cycle)
  /resume_basket s1 — restart a basket paused by the -15% drawdown stop (after review)
  /kill    — ask for confirmation, then /kill_confirm liquidates everything and pauses
"""
from __future__ import annotations

import time

import requests

from . import broker as brk
from .config import Settings, get_settings
from .journal import recent

API = "https://api.telegram.org/bot{token}/{method}"


class TelegramPanel:
    def __init__(self, settings: Settings | None = None):
        self.s = settings or get_settings()
        if not self.s.telegram_token or not self.s.telegram_chat_id:
            raise RuntimeError("Set TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_CHAT_ID in .env")
        self.offset = 0
        self.kill_requested_at = 0.0

    def _call(self, method: str, **params):
        r = requests.post(API.format(token=self.s.telegram_token, method=method), json=params, timeout=40)
        r.raise_for_status()
        return r.json()

    def send(self, text: str) -> None:
        self._call("sendMessage", chat_id=self.s.telegram_chat_id, text=text[:4000])

    def handle(self, text: str) -> str:
        cmd = text.strip().split()[0].lower() if text.strip() else ""
        if cmd in ("/start", "/help"):
            return __doc__.split("Commands", 1)[1]
        if cmd == "/pause":
            brk.set_paused(True, "telegram /pause")
            return "⏸ Бот на паузе: новые сделки не открываются."
        if cmd == "/resume":
            brk.set_paused(False)
            return "▶️ Бот снова работает."
        if cmd == "/baskets":
            b = brk.load_baskets()
            if not b:
                return "Корзин пока нет (дневной цикл ещё не запускался)."
            return "\n".join(f"{k}: {'⏸ пауза — ' + v['paused'] if v.get('paused') else '▶️ работает'}"
                             f" | пик ${v.get('peak', 0):,.2f}" for k, v in sorted(b.items()))
        if cmd == "/resume_basket":
            parts = text.split()
            if len(parts) < 2:
                return "Укажи корзину, например: /resume_basket s1"
            return brk.resume_basket(parts[1].lower())
        if cmd == "/report":
            rows = recent(10)
            if not rows:
                return "Журнал пуст."
            return "\n".join(f"{r['time_utc'][:16]} {r['strategy']} {r['side']} {r['symbol']} "
                             f"${float(r['notional']):.0f} ({r['mode']})" for r in rows)
        if cmd == "/status":
            return self._status()
        if cmd == "/kill":
            self.kill_requested_at = time.time()
            return "⚠️ Закрыть ВСЕ позиции и поставить бота на паузу? Ответь /kill_confirm в течение 60 сек."
        if cmd == "/kill_confirm":
            if time.time() - self.kill_requested_at > 60:
                return "Нет активного запроса /kill. Отправь /kill ещё раз."
            brk.AlpacaBroker(self.s).close_all()
            brk.set_paused(True, "telegram kill switch")
            return "🛑 Все позиции закрываются, бот на паузе."
        return "Не понял команду. /help"

    def _status(self) -> str:
        mode = "PAPER" if self.s.paper else "LIVE"
        lines = [f"Режим: {mode} | Пауза: {'да' if brk.is_paused() else 'нет'}"]
        try:
            b = brk.AlpacaBroker(self.s)
            a = b.account_summary()
            day = a["equity"] / a["last_equity"] - 1 if a["last_equity"] else 0
            lines.append(f"Счёт: ${a['equity']:,.2f} (день {day:+.2%}), кэш ${a['cash']:,.2f}")
            for p in b.positions():
                lines.append(f"  {p['symbol']}: ${p['market_value']:,.2f} (P/L {p['unrealized_pl']:+,.2f})")
        except Exception as e:  # keep the panel alive even if Alpaca is down
            lines.append(f"Alpaca недоступна: {type(e).__name__}")
        return "\n".join(lines)

    def run_forever(self) -> None:
        self.send("🤖 Пульт запущен. /help — список команд.")
        while True:
            try:
                upd = self._call("getUpdates", offset=self.offset, timeout=30)
                for u in upd.get("result", []):
                    self.offset = u["update_id"] + 1
                    msg = u.get("message") or {}
                    if str(msg.get("chat", {}).get("id")) != str(self.s.telegram_chat_id):
                        continue  # ignore strangers
                    self.send(self.handle(msg.get("text", "")))
            except requests.RequestException:
                time.sleep(5)
