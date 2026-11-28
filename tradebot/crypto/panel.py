"""Пульт крипто-ботов в Telegram (long polling, без лишних библиотек).

Роли (всё задаётся в .env):
- владелец, TELEGRAM_ALLOWED_CHAT_ID: может всё и подтверждает заявки партнёров;
- партнёры, TELEGRAM_PARTNER_CHAT_IDS (через запятую): всё смотрят, разбор сделок, вопросы ИИ текстом и голосом.
  Управляющие команды партнёра (/pause, /leverage 2 …) не выполняются сразу, а уходят владельцу заявкой:
  владелец отвечает /approve N или /reject N. Идеи по стратегии: /idea текст (записываются в журнал заявок);
- зрители, TELEGRAM_VIEWER_CHAT_IDS: только смотрят (команды просмотра, отчёты, тревоги).
Отчёты и тревоги приходят всем трём ролям. Сообщения из остальных чатов игнорируются.
"""
from __future__ import annotations

import csv
import os
import time
from datetime import datetime, timezone

import requests

from . import assistant
from .engine import NAMES, Engine

API = "https://api.telegram.org/bot{token}/{method}"
FILE_API = "https://api.telegram.org/file/bot{token}/{path}"

HELP = """Команды крипто-ботов:
/status — счёт, просадка, плечо, паузы
/positions — открытые позиции
/trades — последние сделки с пояснениями (/trades 20 — больше)
/report — отчёт по каждому боту
/week — недельный разбор
/brain — последние решения мозга по заявкам ботов
/pause — не открывать новые сделки (открытые остаются)
/resume — снова открывать сделки
/resume_all — перезапуск после тормоза (пик счёта сбрасывается)
/resume_bot ladder|grid|breakout|trend — включить бота после паузы
/leverage 2 — плечо портфеля (только вниз от потолка в .env)
/rebalance — вернуть доли ботов к целевым сейчас
/kill — закрыть ВСЁ (попросит подтверждение)
/requests — заявки партнёров; /approve N или /reject N
Любой вопрос простым текстом или голосом: отвечает ИИ по данным бота."""

PARTNER_HELP = """Ты партнёр: всё видишь и можешь спрашивать, изменения подтверждает владелец.
/status — счёт, просадка, плечо, паузы
/positions — открытые позиции
/trades — последние сделки с пояснениями (/trades 20 — больше)
/report — отчёт по каждому боту
/week — недельный разбор
/brain — последние решения мозга
/idea текст — предложить изменение стратегии (уйдёт владельцу и в журнал заявок)
/pause, /resume, /resume_bot, /leverage, /rebalance, /kill — уйдут владельцу на подтверждение
Любой вопрос простым текстом или голосом: «почему вошли в SOL?», «как дела у грида за неделю?»"""

VIEW_HELP = """У тебя доступ только на просмотр. Команды:
/status — счёт, просадка, плечо, паузы
/positions — открытые позиции
/trades — последние сделки с пояснениями
/report — отчёт по каждому боту
/week — недельный разбор
/brain — последние решения мозга по заявкам ботов
Дневные и недельные отчёты и тревоги будут приходить сами."""

VIEW_CMDS = {"/start", "/help", "/status", "/positions", "/trades", "/report", "/week", "/brain"}
CONTROL_CMDS = {"/pause", "/resume", "/resume_all", "/resume_bot", "/leverage", "/rebalance", "/kill"}

VIEW_DENIED = ("🙏 Извини, у тебя доступ только на просмотр, менять ничего нельзя. "
               "Доступные команды: /status, /positions, /trades, /report, /week, /brain. "
               "Если нужно что-то поменять, напиши владельцу.")

AI_DAILY_LIMIT = int(os.getenv("AI_DAILY_LIMIT", "40"))   # вопросов ИИ в сутки на человека (защита от расходов)


def parse_ids(raw: str) -> set[str]:
    return {x.strip() for x in (raw or "").replace(";", ",").split(",") if x.strip()}


def _cmd(text: str) -> tuple[str, str]:
    parts = (text or "").strip().split()
    if not parts or not parts[0].startswith("/"):
        return "", ""
    return parts[0].lower().split("@")[0], (parts[1].lower() if len(parts) > 1 else "")


def handle(eng: Engine, text: str, state: dict, viewer: bool = False) -> str:
    """Команды пульта. viewer=True: только просмотр."""
    parts = (text or "").strip().split()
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
    if cmd == "/trades":
        n = int(arg) if arg.isdigit() else 10
        return assistant.trades_text(eng.cfg.state_dir, max(1, min(n, 40)))
    if cmd == "/report":
        return eng.report(daily=False)
    if cmd == "/week":
        return eng.weekly_review() if eng.week_start else "Недельный разбор появится после первого дневного отчёта."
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
                 viewer_ids: str | None = None, partner_ids: str | None = None):
        self.eng = eng
        self.token = token or os.getenv("CRYPTO_TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.chat_id = str(chat_id or os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "")).strip()
        raw_p = os.getenv("TELEGRAM_PARTNER_CHAT_IDS", "") if partner_ids is None else partner_ids
        raw_v = os.getenv("TELEGRAM_VIEWER_CHAT_IDS", "") if viewer_ids is None else viewer_ids
        self.partners = parse_ids(raw_p) - {self.chat_id}
        self.viewers = parse_ids(raw_v) - {self.chat_id} - self.partners   # партнёр важнее зрителя
        self.enabled = bool(self.token and self.chat_id)
        self.offset = 0
        self.state: dict = {}
        self.requests: dict[int, dict] = {}     # заявки партнёров, ждут /approve или /reject
        self.next_req = 1
        self.ai_used: dict[str, tuple[str, int]] = {}   # чат -> (день, сколько вопросов)
        self.ask_fn = assistant.ask
        self.transcribe_fn = assistant.transcribe

    # ---------- роли и отправка ----------
    def role(self, chat_id) -> str | None:
        cid = str(chat_id)
        if cid == self.chat_id:
            return "owner"
        if cid in self.partners:
            return "partner"
        if cid in self.viewers:
            return "viewer"
        return None

    def _call(self, method: str, **params):
        r = requests.post(API.format(token=self.token, method=method), json=params, timeout=40)
        r.raise_for_status()
        return r.json()

    def send_to(self, chat_id: str, text: str) -> None:
        if not self.enabled:
            print(text, flush=True)
            return
        for i in range(0, len(text), 3900):
            try:
                self._call("sendMessage", chat_id=chat_id, text=text[i:i + 3900])
            except requests.RequestException as e:   # токен в лог не пишем
                print(f"telegram send failed: {type(e).__name__}", flush=True)

    def send(self, text: str) -> None:
        """Отчёты и тревоги: владельцу, партнёрам и зрителям."""
        if not self.enabled:
            print(text, flush=True)
            return
        for cid in [self.chat_id, *sorted(self.partners), *sorted(self.viewers)]:
            self.send_to(cid, text)

    # ---------- заявки партнёров ----------
    def _log_request(self, r: dict, status: str) -> None:
        if not self.eng.persist:
            return
        f = self.eng.cfg.state_dir / "requests.csv"
        f.parent.mkdir(parents=True, exist_ok=True)
        new = not f.exists()
        with f.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(["time_utc", "id", "from", "kind", "text", "status"])
            w.writerow([datetime.now(timezone.utc).isoformat(timespec="seconds"), r["id"], r["who"],
                        r["kind"], r["text"], status])

    def _new_request(self, who: str, chat: str, kind: str, text: str) -> int:
        n = self.next_req
        self.next_req += 1
        self.requests[n] = {"id": n, "who": who, "chat": chat, "kind": kind, "text": text}
        self._log_request(self.requests[n], "ждёт")
        what = f"команду {text}" if kind == "команда" else f"изменение стратегии: «{text}»"
        tail = (f"Выполнить: /approve {n}, отказать: /reject {n}" if kind == "команда" else
                f"/approve {n} — взять в разбор (сначала проверка на истории), /reject {n} — отклонить")
        self.send_to(self.chat_id, f"📝 Заявка №{n} от {who}: {what}\n{tail}")
        return n

    def _requests_text(self) -> str:
        if not self.requests:
            return "Заявок нет."
        return "📝 Ждут решения:\n" + "\n".join(
            f"№{r['id']} от {r['who']}: {r['kind']} {r['text']}" for r in self.requests.values())

    def _decide(self, arg: str, approve: bool) -> str:
        if not arg.isdigit() or int(arg) not in self.requests:
            return "Нет такой заявки. /requests — список."
        r = self.requests.pop(int(arg))
        if not approve:
            self._log_request(r, "отклонено")
            res = f"❌ Заявка №{r['id']} отклонена владельцем."
        elif r["kind"] == "команда":
            out = handle(self.eng, r["text"], self.state)   # /kill и тут попросит /kill_confirm у владельца
            self._log_request(r, "выполнено")
            res = f"✅ Заявка №{r['id']} ({r['text']}) одобрена владельцем.\n{out}"
        else:
            self._log_request(r, "в разбор")
            res = (f"✅ Идея №{r['id']} взята в разбор. Сначала проверим её на истории, "
                   f"на ботов она попадёт только после проверки и «да» владельца.")
        self.send_to(r["chat"], res)
        return res

    # ---------- входящие ----------
    def _ai_allowed(self, cid: str) -> bool:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        d, n = self.ai_used.get(cid, (day, 0))
        if d != day:
            n = 0
        if n >= AI_DAILY_LIMIT:
            return False
        self.ai_used[cid] = (day, n + 1)
        return True

    def _voice_text(self, msg: dict) -> str:
        v = msg.get("voice") or msg.get("audio")
        try:
            path = self._call("getFile", file_id=v["file_id"])["result"]["file_path"]
            r = requests.get(FILE_API.format(token=self.token, path=path), timeout=60)
            r.raise_for_status()
            audio = r.content
        except (requests.RequestException, KeyError, TypeError) as e:
            print(f"voice download failed: {type(e).__name__}", flush=True)
            return ""
        return self.transcribe_fn(audio) or ""

    def reply(self, msg: dict) -> str | None:
        """Ответ на одно входящее сообщение (None = чужой чат, молчим)."""
        cid = str(msg.get("chat", {}).get("id"))
        role = self.role(cid)
        if role is None:
            return None
        who = (msg.get("from") or {}).get("first_name") or ("владелец" if role == "owner" else "партнёр")
        text = msg.get("text", "") or ""
        heard = ""
        if not text and (msg.get("voice") or msg.get("audio")):
            if role == "viewer":
                return VIEW_DENIED
            text = self._voice_text(msg)
            if not text:
                return ("🎙 Не смог разобрать голосовое. Если голос ещё не подключён, владельцу нужно вписать "
                        "OPENAI_API_KEY в .env. Можно написать текстом.")
            heard = f"🎙 Услышал: «{text}»\n\n"
        if role == "viewer":
            return handle(self.eng, text, self.state, viewer=True)
        cmd, arg = _cmd(text)
        if role == "owner":
            if cmd == "/requests":
                return self._requests_text()
            if cmd in ("/approve", "/reject"):
                return self._decide(arg, cmd == "/approve")
            if cmd == "/idea":
                return "Свои идеи пиши прямо в чат проекта с Claude, там их и проверим на истории."
        if role == "partner":
            if cmd in ("/start", "/help"):
                return PARTNER_HELP
            if cmd == "/idea":
                idea = text.strip()[len("/idea"):].strip()
                if not idea:
                    return "Напиши идею после команды, например: /idea грид шире до 3% на PEPE"
                n = self._new_request(who, cid, "идея", idea)
                return heard + f"📝 Идея №{n} отправлена владельцу и записана в журнал заявок."
            if cmd == "/kill_confirm":
                return "Подтверждает /kill только владелец. Твой /kill уходит ему заявкой."
            if cmd in CONTROL_CMDS:
                n = self._new_request(who, cid, "команда", " ".join(text.split()[:2]))
                return heard + f"📝 Команда ушла владельцу на подтверждение (заявка №{n}). Сообщу, когда он решит."
            if cmd in ("/requests", "/approve", "/reject"):
                return "Заявки подтверждает только владелец."
        if cmd:
            return heard + handle(self.eng, text, self.state)
        # простой текст или голос → ИИ (только объясняет, ничего не меняет)
        if not self._ai_allowed(cid):
            return f"🤖 Лимит {AI_DAILY_LIMIT} вопросов в сутки исчерпан, завтра снова можно. Команды работают."
        return heard + self.ask_fn(text, assistant.context_text(self.eng), who)

    def poll_forever(self) -> None:
        if not self.enabled:
            return
        while True:
            try:
                upd = self._call("getUpdates", offset=self.offset, timeout=30)
                for u in upd.get("result", []):
                    self.offset = u["update_id"] + 1
                    msg = u.get("message") or {}
                    try:
                        answer = self.reply(msg)
                    except Exception as e:   # одна кривая команда не должна ронять пульт
                        print(f"panel error: {type(e).__name__}: {e}", flush=True)
                        answer = "Что-то пошло не так с этой командой, посмотри журнал сервера."
                    if answer is None:
                        continue  # чужие чаты игнорируем
                    self.send_to(str(msg["chat"]["id"]), answer)
            except requests.RequestException:
                time.sleep(5)
