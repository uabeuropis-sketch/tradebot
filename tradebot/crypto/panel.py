"""Пульт крипто-ботов в Telegram (long polling, без лишних библиотек).

Владелец (TELEGRAM_ALLOWED_CHAT_ID) может всё.
Зрители (TELEGRAM_VIEWER_CHAT_IDS, через запятую) только смотрят: команды просмотра работают,
управляющие команды получают вежливый отказ. Отчёты и тревоги приходят и владельцу, и зрителям.
Сообщения из остальных чатов игнорируются.
"""
from __future__ import annotations

import os
import time

import requests

from .engine import NAMES, Engine

API = "https://api.telegram.org/bot{token}/{method}"

HELP = """Команды крипто-ботов:
/status — счёт, просадка, плечо, паузы
/positions — открытые позиции
/report — отчёт по каждому боту
/week — недельный разбор
/pause — не открывать новые сделки (открытые остаются)
/resume — снова открывать сделки
/resume_all — перезапуск после тормоза (пик счёта сбрасывается)
/resume_bot ladder|grid|breakout|trend — включить бота после паузы
/leverage 2 — плечо портфеля (только вниз от потолка в .env)
/rebalance — вернуть доли ботов к целевым сейчас
/brain — последние решения мозга по заявкам ботов
/arena — арена агрессивных ботов: таблица, у каждого свой счёт
/kill — закрыть ВСЁ (попросит подтверждение)"""

VIEW_HELP = """У тебя доступ только на просмотр. Команды:
/status — счёт, просадка, плечо, паузы
/positions — открытые позиции
/report — отчёт по каждому боту
/week — недельный разбор
/brain — последние решения мозга по заявкам ботов
/arena — арена агрессивных ботов
Дневные и недельные отчёты и тревоги будут приходить сами."""

VIEW_CMDS = {"/start", "/help", "/status", "/positions", "/report", "/week", "/brain", "/arena"}

VIEW_DENIED = ("🙏 Извини, у тебя доступ только на просмотр, менять ничего нельзя. "
               "Доступные команды: /status, /positions, /report, /week, /brain. "
               "Если нужно что-то поменять, напиши владельцу.")


def parse_ids(raw: str) -> set[str]:
    return {x.strip() for x in (raw or "").replace(";", ",").split(",") if x.strip()}


def handle(eng: Engine, text: str, state: dict, viewer: bool = False) -> str:
    parts = text.strip().split()
    if not parts:
        return VIEW_HELP if viewer else HELP
    cmd = parts[0].lower().split("@")[0]
    arg = parts[1].lower() if len(parts) > 1 else ""
    if viewer and cmd not in VIEW_CMDS:
        return VIEW_DENIED
    if cmd in ("/start", "/help"):
        return VIEW_HELP if viewer else HELP
    if cmd == "/status":
        return eng.report(daily=False).split("\n\n")[0]
    if cmd == "/positions":
        return eng.positions_text()
    if cmd == "/report":
        return eng.report(daily=False)
    if cmd == "/week":
        return eng.weekly_review() if eng.week_start else "Недельный разбор появится после первого дневного отчёта."
    if cmd == "/arena":
        ar = getattr(eng, "arena", None)
        if ar is None:
            return "Арена выключена (ARENA=off в .env)."
        return ar.table() + "\n\n" + ar.positions_text().replace("Открытых позиций нет.", "Открытых позиций на арене нет.")
    if cmd == "/brain":
        return eng.brain.recent_text() + "\n\n" + eng.brain.day_summary(reset=False)
    if cmd == "/pause":
        eng.pause("пауза из Telegram")
        return "⏸ Новые сделки не открываются. Открытые позиции и их стопы продолжают работать."
    if cmd == "/resume":
        return eng.resume()
    if cmd == "/resume_all":
        return eng.resume_all()
    if cmd == "/resume_bot":
        if arg not in NAMES:
            return "Укажи бота: " + ", ".join(NAMES)
        return eng.resume_bot(arg)
    if cmd == "/leverage":
        try:
            return eng.set_leverage(float(arg.replace(",", ".").rstrip("x")))
        except ValueError:
            return f"Пример: /leverage 2. Сейчас {eng.mult:g}x, потолок {eng.cfg.leverage:g}x."
    if cmd == "/rebalance":
        return eng.rebalance()
    if cmd == "/kill":
        state["kill_at"] = time.time()
        return "⚠️ Закрыть ВСЕ позиции и поставить ботов на паузу? Ответь /kill_confirm в течение 60 секунд."
    if cmd == "/kill_confirm":
        if time.time() - state.get("kill_at", 0) > 60:
            return "Нет активного запроса. Отправь /kill ещё раз."
        state["kill_at"] = 0
        return eng.kill()
    return "Не понял команду. /help"


class CryptoPanel:
    def __init__(self, eng: Engine, token: str | None = None, chat_id: str | None = None,
                 viewer_ids: str | None = None):
        self.eng = eng
        self.token = token or os.getenv("CRYPTO_TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.chat_id = str(chat_id or os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "")).strip()
        raw = os.getenv("TELEGRAM_VIEWER_CHAT_IDS", "") if viewer_ids is None else viewer_ids
        self.viewers = parse_ids(raw) - {self.chat_id}
        self.enabled = bool(self.token and self.chat_id)
        self.offset = 0
        self.state: dict = {}

    def _call(self, method: str, **params):
        r = requests.post(API.format(token=self.token, method=method), json=params, timeout=40)
        r.raise_for_status()
        return r.json()

    def role(self, chat_id) -> str | None:
        cid = str(chat_id)
        if cid == self.chat_id:
            return "owner"
        if cid in self.viewers:
            return "viewer"
        return None

    def send_to(self, chat_id: str, text: str) -> None:
        for i in range(0, len(text), 3900):
            try:
                self._call("sendMessage", chat_id=chat_id, text=text[i:i + 3900])
            except requests.RequestException as e:   # токен в лог не пишем
                print(f"telegram send failed: {type(e).__name__}", flush=True)

    def send(self, text: str) -> None:
        """Отчёты и тревоги: владельцу и всем зрителям."""
        if not self.enabled:
            print(text, flush=True)
            return
        for cid in [self.chat_id, *sorted(self.viewers)]:
            self.send_to(cid, text)

    def reply(self, msg: dict) -> str | None:
        """Ответ на одно входящее сообщение (None = чужой чат, молчим)."""
        role = self.role(msg.get("chat", {}).get("id"))
        if role is None:
            return None
        return handle(self.eng, msg.get("text", "") or "", self.state, viewer=(role == "viewer"))

    def poll_forever(self) -> None:
        if not self.enabled:
            return
        while True:
            try:
                upd = self._call("getUpdates", offset=self.offset, timeout=30)
                for u in upd.get("result", []):
                    self.offset = u["update_id"] + 1
                    msg = u.get("message") or {}
                    answer = self.reply(msg)
                    if answer is None:
                        continue  # чужие чаты игнорируем
                    self.send_to(str(msg["chat"]["id"]), answer)
            except requests.RequestException:
                time.sleep(5)
