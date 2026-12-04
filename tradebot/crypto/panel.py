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
import json
import re
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from . import assistant, ops
from .engine import NAMES, Engine

API = "https://api.telegram.org/bot{token}/{method}"
FILE_API = "https://api.telegram.org/file/bot{token}/{path}"

HELP = """Команды крипто-ботов:
/status — счёт, просадка, плечо, паузы
/positions — открытые позиции
/trades — последние сделки с пояснениями (/trades 20 — больше)
/diary — дневник трейдера за сутки: итог, кривая прибыли, ключевые сделки с обоснованием и уроком
/find — поиск сделок по меткам: /find сетка минус вчера, /find похожие на 705, /find метки — все метки
/export 5 — CSV-файл всех сделок за 5 дней с обоснованием входа (для Excel)
/trade 15 — карточка сделки по её номеру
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
/arena — арена агрессивных ботов: таблица, у каждого свой счёт
/market — рынок сейчас: режим, RSI, фандинг, подсказки по всем монетам
/ta SOL — подробный теханализ монеты с картинкой
/stocks — боты на акциях (бумага Alpaca)
/health — дежурный: всё ли в порядке с данными и потоками
/risk — риск-офис: весь портфель, перекос, стресс-тест BTC ±10%
/center — надзор Центра: отклонения, вызовы Claude, паузы мозга
/desks — отделы: их точность, база знаний, карта «режим рынка → боты», отказы мозга
/platform — многостратегийная платформа: режим рынка, включённые капсулы и их доли
/book — книга режимов: какие стратегии входят в этом режиме, доли основного, разброс
/toolkit — инструментарий мозга и учебный кошелёк: какие стратегии под этот рынок (/toolkit full — весь каталог)
/pipeline — конвейер арена → учебный кошелёк → ядро и честная мерка «с открытыми»
/kb — база трейдера: какая сейчас ситуация на рынке, оглавление полок, поиск (/kb слова); /shelf id — полка, стратегия или игрок
/coins — база монет арены: какими торговать, как каждая себя ведёт
/heads — сводка начальников отделов, /checkup — чекап согласованности, /promises — договорённости и доказательства, /alerts — очередь тревог Центра и автопилот, /scout — отдел разведки, /roster — кто на каких правилах, /board — табло основного по стратегиям, /passport — паспорта стратегий и снятие
/deputy — мозг-заместитель: карта решений, быстрый цикл обучения, спор отделов, поток ошибок
/case 123 — дело сделки или решения мозга со всех полок библиотеки
/inquest — разбор причин убыточных сделок: отдел, обрыв, что надо было сделать; табель ответственности
/exam — воскресный экзамен ботов на кризисах прошлых лет
/model — как строится модель: что сделано сегодня в каждом отделе и оценка Центра
/stocks_resume [бот] — снять акции (или одного бота) с паузы после тормоза
/requests — заявки партнёров; /approve N или /reject N
/questions — вопросы партнёра, по которым ещё нет вывода (В-N)
/intro — ввод в курс дела для нового участника (то, что получает партнёр при входе)
/version, /update, /restart, /settings — сервер: версия, обновить сейчас, перезапуск, настройки
Под предложениями Claude (🗳 Р-N) кнопки ✅ / ❌: решает твоё нажатие, только для бумаги
Любой вопрос простым текстом или голосом: отвечает ИИ по данным бота."""

PARTNER_HELP = """Ты партнёр: всё видишь и можешь спрашивать, изменения рассматривает Центр принятия решений.
/status — счёт, просадка, плечо, паузы
/positions — открытые позиции
/trades — последние сделки с пояснениями (/trades 20 — больше)
/diary — дневник трейдера за сутки: итог, кривая прибыли, ключевые сделки с обоснованием и уроком
/find — поиск сделок по меткам: /find сетка минус вчера, /find похожие на 705, /find метки — все метки
/export 5 — CSV-файл всех сделок за 5 дней с обоснованием входа (для Excel)
/trade 15 — карточка сделки по её номеру
/report — отчёт по каждому боту
/week — недельный разбор
/brain — последние решения мозга
/arena — арена агрессивных ботов
/market — рынок сейчас, /ta SOL — теханализ монеты
/stocks — боты на акциях (бумага Alpaca)
/health — дежурный: всё ли в порядке с данными и потоками
/risk — риск-офис: весь портфель, перекос, стресс-тест BTC ±10%
/center — надзор Центра: отклонения, вызовы Claude, паузы мозга
/desks — отделы: их точность, база знаний, карта «режим рынка → боты», отказы мозга
/platform — многостратегийная платформа: режим рынка, включённые капсулы и их доли
/book — книга режимов: какие стратегии входят в этом режиме, доли основного, разброс
/toolkit — инструментарий мозга и учебный кошелёк: какие стратегии под этот рынок (/toolkit full — весь каталог)
/pipeline — конвейер арена → учебный кошелёк → ядро и честная мерка «с открытыми»
/kb — база трейдера: какая сейчас ситуация на рынке, оглавление полок, поиск (/kb слова); /shelf id — полка, стратегия или игрок
/coins — база монет арены: какими торговать, как каждая себя ведёт
/heads — сводка начальников отделов, /checkup — чекап согласованности, /promises — договорённости и доказательства, /alerts — очередь тревог Центра и автопилот, /scout — отдел разведки, /roster — кто на каких правилах, /board — табло основного по стратегиям, /passport — паспорта стратегий и снятие
/deputy — мозг-заместитель: карта решений, быстрый цикл обучения, спор отделов, поток ошибок
/case 123 — дело сделки или решения мозга со всех полок библиотеки
/inquest — разбор причин убыточных сделок: отдел, обрыв, что надо было сделать; табель ответственности
/exam — воскресный экзамен ботов на кризисах прошлых лет
/model — как строится модель: что сделано сегодня в каждом отделе и оценка Центра
/idea текст — идея по стратегии (/idea без текста — шаблон), проверим на истории за сутки
/feedback текст — твои выводы и предложения за день (каждый вечер в 21:00 по Минску бот спросит сам)
/survey текст — дополнить ответы о твоём боковом усреднении на акциях
/pause, /resume, /resume_bot, /stocks_resume, /leverage, /rebalance, /kill — обращение рассмотрит Центр принятия решений
/questions — твои вопросы, по которым ещё ждём вывод
/intro — ввод в курс дела: что, где и как торгуем, позиции, выводы
Любой вопрос простым текстом или голосом: «почему вошли в SOL?», «как дела у грида за неделю?»
Каждый вопрос получает номер В-N. Когда мы с Claude примем по нему решение, вывод придёт ответом на твоё сообщение."""

VIEW_HELP = """У тебя доступ только на просмотр. Команды:
/status — счёт, просадка, плечо, паузы
/positions — открытые позиции
/trades — последние сделки с пояснениями
/diary — дневник трейдера за сутки: итог, кривая прибыли, ключевые сделки с обоснованием и уроком
/find — поиск сделок по меткам: /find сетка минус вчера, /find похожие на 705, /find метки — все метки
/export 5 — CSV-файл всех сделок за 5 дней с обоснованием входа (для Excel)
/report — отчёт по каждому боту
/week — недельный разбор
/brain — последние решения мозга по заявкам ботов
/arena — арена агрессивных ботов
/market — рынок сейчас, /ta SOL — теханализ монеты
/stocks — боты на акциях (бумага Alpaca)
/health — дежурный: всё ли в порядке с данными и потоками
/risk — риск-офис: весь портфель, перекос, стресс-тест BTC ±10%
/center — надзор Центра: отклонения, вызовы Claude, паузы мозга
/desks — отделы: их точность, база знаний, карта «режим рынка → боты», отказы мозга
/platform — многостратегийная платформа: режим рынка, включённые капсулы и их доли
/book — книга режимов: какие стратегии входят в этом режиме, доли основного, разброс
/toolkit — инструментарий мозга и учебный кошелёк: какие стратегии под этот рынок (/toolkit full — весь каталог)
/pipeline — конвейер арена → учебный кошелёк → ядро и честная мерка «с открытыми»
/kb — база трейдера: какая сейчас ситуация на рынке, оглавление полок, поиск (/kb слова); /shelf id — полка, стратегия или игрок
/coins — база монет арены: какими торговать, как каждая себя ведёт
/heads — сводка начальников отделов, /checkup — чекап согласованности, /promises — договорённости и доказательства, /alerts — очередь тревог Центра и автопилот, /scout — отдел разведки, /roster — кто на каких правилах, /board — табло основного по стратегиям, /passport — паспорта стратегий и снятие
/deputy — мозг-заместитель: карта решений, быстрый цикл обучения, спор отделов, поток ошибок
/case 123 — дело сделки или решения мозга со всех полок библиотеки
/inquest — разбор причин убыточных сделок: отдел, обрыв, что надо было сделать; табель ответственности
/exam — воскресный экзамен ботов на кризисах прошлых лет
/model — как строится модель: что сделано сегодня в каждом отделе и оценка Центра
Дневные и недельные отчёты и тревоги будут приходить сами."""

VIEW_CMDS = {"/start", "/help", "/status", "/positions", "/trades", "/trade", "/report", "/week", "/brain", "/arena", "/stocks", "/health", "/risk", "/center", "/desks", "/coins", "/exam", "/model", "/intro", "/market", "/ta", "/heads", "/checkup", "/case", "/promises", "/alerts", "/roster", "/board", "/passport", "/deputy", "/inquest", "/platform", "/scout", "/book", "/toolkit", "/pipeline", "/kb", "/shelf", "/export", "/diary", "/find", "/tags"}

HOT_S = 3600            # 02.12: после вопроса к Claude час забираем ответы из журнала каждые 20 с, а не раз в 5 минут
RELEASE = "Mercury 04.12"   # при смене версии бот один раз присылает команде письмо о выпуске (docs/RELEASE_RU.md)
RELEASE_DOC = Path(__file__).resolve().parents[2] / "docs" / "RELEASE_RU.md"

# Шаблон идеи (v1.14): по нему Claude проверяет идею на истории за сутки и отвечает на вопрос В-N.
IDEA_TEMPLATE = """Опиши идею по шаблону, тогда проверю её на истории с комиссиями за сутки:
/idea
рынок: какие монеты или акции (SOL, ETH… или «любые ликвидные»)
таймфрейм: 1м / 15м / 1ч / 4ч / день
вход: когда входим и в какую сторону (лонг/шорт)
выход: где берём прибыль
стоп: где признаём ошибку
размер: доля счёта или плечо (необязательно)
Можно своими словами и голосом, главное — вход, выход и стоп."""
IDEA_PARTS = {"рынок": ("рынок", "монет", "акци", "btc", "eth", "sol", "любые", "тикер"),
              "вход": ("вход", "входим", "покуп", "лонг", "шорт", "откр"),
              "выход": ("выход", "тейк", "прибыль", "фикс", "закры", "продаж"),
              "стоп": ("стоп", "убыт", "ошибк", "ликвид")}


def split_parts(text: str, limit: int = 3800) -> list[str]:
    """Длинное письмо — частями по абзацам (Телеграм берёт ≤4096 знаков), без разрыва посреди фразы."""
    parts, cur = [], ""
    for para in text.split("\n\n"):
        while len(para) > limit:                 # один абзац длиннее лимита — режем по строкам/знакам
            cut = para.rfind("\n", 0, limit)
            cut = cut if cut > 0 else limit
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(para[:cut])
            para = para[cut:].lstrip("\n")
        if cur and len(cur) + 2 + len(para) > limit:
            parts.append(cur)
            cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        parts.append(cur)
    return parts


def idea_missing(text: str) -> list[str]:
    t = text.lower()
    return [k for k, keys in IDEA_PARTS.items() if not any(w in t for w in keys)]


# Просьбы к боту в группе без слова «бот» (v1.15): «дай отчёт», «покажи позиции», «сколько заработали?».
# Сообщение, начатое с имени человека («Серёг, …», «Стас, …»), — разговор людей, бот молчит.
REQUEST_STARTS = ("дай", "покажи", "пришли", "скинь", "расскажи", "объясни", "сделай", "выведи", "сколько", "почему",
                  "зачем", "что с ", "что по ", "как дела", "какие", "какой", "какая", "когда", "отчёт", "отчет", "статус",
                  "итог", "сводк", "разбер", "проанализ", "оцени", "подскажи", "напомни")
PEOPLE_STARTS = ("серг", "серёг", "серег", "серый", "серёж", "сереж", "стас", "станислав", "игоревна")


SLOW_REPLY_SEC = float(os.getenv("SLOW_REPLY_SEC", "60"))
GROUP_REPLY = os.getenv("GROUP_REPLY", "all").lower()   # all — бот отвечает на всё в группе; mention — только на обращения
SMALL_TALK = {"ок", "окей", "ok", "да", "нет", "ага", "угу", "ясно", "понял", "поняла", "понятно", "спасибо", "спс",
              "хорошо", "ладно", "отлично", "супер", "класс", "+", "++", "👍", "👌", "🙏", "🔥", "😂", "))", ")"}


def is_small_talk(t: str) -> bool:
    w = t.strip().lower().strip(" .,!?")
    return not w or w in SMALL_TALK or (len(w) <= 2 and not w.isalnum())


def looks_like_request(t: str) -> bool:
    t = t.strip().lower().lstrip("«\"'.,!- ")
    if not t or t.startswith(PEOPLE_STARTS):
        return False
    return t.startswith(REQUEST_STARTS)


# Ввод в курс дела (v1.13): приходит партнёру сам, когда он входит в общую группу или впервые пишет боту,
# и по команде /intro в любой момент. Живые цифры берутся из ботов в момент отправки.
INTRO_ABOUT = """👋 {name}, добро пожаловать в команду! Вот всё, что сейчас происходит, коротко.

🎯 Что делаем. Учимся торговать системно: несколько ботов торгуют по правилам, «мозг» проверяет каждую сделку
до открытия, а ИИ-аналитик (Claude) каждый день разбирает рынок и работу ботов и улучшает их.
Цель этапа — быстро найти, что работает, и отработать выходы и защиту.

📍 Где и как. Бессрочные фьючерсы Coinbase, сейчас только БУМАЖНЫЙ счёт $10 000 (живых денег нет),
плечо до 4x, лонг и шорт. Боты работают круглосуточно на сервере, проверенный код ставится сам.

🏗 Как устроено принятие решений (три уровня):
1) Боты. Каждый смотрит минутные и часовые свечи Coinbase и по своим правилам подаёт заявку:
   монета, сторона, сумма и обоснование («пробой максимума 20 дней», «откат к ступени» и т.п.).
2) Мозг (риск-менеджер, без человека, за доли секунды). Каждую заявку одобряет, урезает или отклоняет:
   лимит на одну сделку, на одну монету и на все позиции вместе (плечо не выше 4x), перекос в одну сторону,
   прибыль должна покрывать комиссию, встречные позиции разных ботов по одной монете запрещены,
   дневной лимит убытка, свежесть цен, слишком частые заявки, цена вне рынка. Итоговый размер ставки
   задаёт мозг. Выходы и стопы он не блокирует никогда. Каждое решение с причиной пишется в журнал (/brain),
   а за 3 странных действия за час бот уходит на автопаузу.
3) Claude (ИИ-аналитик). Сам не торгует и сделки не открывает. Утром — брифинг: новостной фон и режим рынка
   (какие боты сегодня к месту), потом разбор журнала сделок и решений мозга, вечером итог и план.
   Предлагает улучшения, проверяет их на истории с комиссиями и только потом выкатывает в ботов.

📡 На какие данные опираемся. Боты и мозг торгуют только по ценам и свечам Coinbase. Новостной фон
для брифинга Claude собирает из CoinGecko и CoinMarketCap (рынок, доминация, плечо, фандинг, ликвидации),
LunarCrush (соцсети и настроения) и Alpha Vantage (S&P 500, ставка ФРС, инфляция, календарь макро).
Прогноз режима на день записываем и вечером сверяем с тем, что вышло, считая попадания.

🤖 Основные боты:
• Лесенка — докупает ступенями на откатах в растущем рынке, выходит частями.
• Грид 2% — сетка заявок через 2% в боковике, берёт движения туда-обратно.
• Пробой — медленный пробой максимума/минимума за несколько дней, стоп по волатильности.
• Тренд 4ч — следует за трендом на 4-часовых свечах, лонг и шорт.
🏟 Арена: отдельные агрессивные боты, у каждого свой бумажный счёт $10 000, соревнуются между собой (/arena).

🛡 Защита: при −15% бот или корзина встаёт на паузу, при −3% за день по всем — пауза всего, при сбое цен
новые входы стоп. Путь любой стратегии: проверка на истории → бумага 4–8 недель → небольшие живые деньги.

🗓 Ритм дня: утром брифинг и разбор, о каждой сделке сообщение с номером (/trade N), в 20:30 по Минску итог дня,
в 21:00 бот спросит твои выводы. Журнал работы Claude приходит сюда же.

❓ Как участвовать: пиши вопросы прямо здесь (к боту: «бот, …» или ответом на его сообщение), идеи — /idea текст.
Каждый вопрос получает номер В-N, а вывод придёт ответом на твоё сообщение. Все команды: /help"""
CONTROL_CMDS = {"/pause", "/resume", "/resume_all", "/resume_bot", "/stocks_resume", "/leverage", "/rebalance", "/kill"}

VIEW_DENIED = ("🙏 Извини, у тебя доступ только на просмотр, менять ничего нельзя. "
               "Доступные команды: /status, /positions, /trades, /report, /week, /brain, /arena. "
               "Если нужно что-то поменять, напиши: обращение рассмотрит Центр принятия решений.")

AI_DAILY_LIMIT = int(os.getenv("AI_DAILY_LIMIT", "40"))   # вопросов ИИ в сутки на человека (защита от расходов)
FEEDBACK_TIME_UTC = os.getenv("FEEDBACK_TIME_UTC", "18:00")  # 18:00 UTC = 21:00 по Минску: вопрос партнёру о выводах дня
FEEDBACK_WAIT_H = 12                                        # сколько часов следующий ответ партнёра считаем отзывом

FEEDBACK_ASK = ("🗣 {name}, вечерний вопрос: что ты видишь по сегодняшней торговле?\n"
                "Что понравилось, что насторожило, что бы ты поменял? Можно голосом. "
                "Твой ответ сохраню в журнал, его разберём при улучшении ботов.\n\n{day}")

# Дружеские шутки для партнёра (просьба владельца 28.11.2026): обращение с рифмой и вечерний «главный вопрос».
# PARTNER_JOKES=off выключает, PARTNER_NICK задаёт обращение.
PARTNER_JOKES = os.getenv("PARTNER_JOKES", "on").lower() != "off"
QUESTION_TAGS = True      # подпись «🔖 В-N» под ответом партнёру (в тестах выключается, чтобы сравнивать ответы точно)
PARTNER_NICK = os.getenv("PARTNER_NICK", "")   # пусто = каждый раз новое: Сережка, Серёга, Серый, Сергей, Игоревна…
RHYMES = ["Сережка-картошка", "Сережка — золотая ложка", "Сережка, подожди немножко",
          "Сережка — хитрая кошка", "Сережка — свет в окошке", "Сережка — трейдер понемножку",
          "Серёга — недотрога", "Серёга, нас ждёт дорога", "Серёга — графиков у нас много",
          "Серый — волк матёрый", "Серый — трейдер смелый", "Серый — парень умелый",
          "Сергей — король морей", "Сергей, налей-ка и не робей", "Сергей — гроза медвежьих дней",
          "Сережкин — король пирожкин", "Сережкин — хозяин ложкин",
          "Игоревна — всё ровненько", "Игоревна — графики в норме, поровну", "Игоревна, не волнуйся, всё под контролем, ровно"]
FUNNY_QUESTION = "\n\nИ главный вопрос дня, без него никак: как ты сегодня покакал? 💩😄"


NICKS = ["Сережка", "Серёга", "Серый", "Сергей", "Сережкин", "Игоревна"]


def nick() -> str:
    import random
    return PARTNER_NICK or random.choice(NICKS)


def joke_prefix() -> str:
    import random
    return f"Хорошо, {random.choice(RHYMES)}! 😄\n\n"


# Один раз, когда партнёр впервые напишет боту: вопросы о его стратегии бокового усреднения на акциях
SURVEY_ASK = ("📋 {name}, у меня к тебе несколько вопросов о твоём боковом усреднении на акциях, "
              "чтобы честно проверить его на истории:\n"
              "1) Как ты определяешь, что акция в боковике?\n"
              "2) На каких акциях торгуешь?\n"
              "3) Какой шаг докупки и сколько раз докупаешь?\n"
              "4) Где берёшь прибыль?\n"
              "5) Что делаешь, если цена выходит из боковика вниз?\n"
              "6) Какую доходность получал сам и за какой период?\n"
              "Ответь одним сообщением, можно голосом. Дописать потом: /survey текст")

# Меню команд (кнопка «Меню» в Telegram), своё для каждой роли
MENU_VIEW = [("status", "счёт, просадка, плечо"), ("positions", "открытые позиции"),
             ("trades", "сделки с пояснениями"), ("trade", "сделка по номеру, /trade 15"), ("report", "отчёт по ботам"), ("week", "недельный разбор"),
             ("brain", "решения мозга"), ("stocks", "боты на акциях"), ("help", "все команды")]
MENU_PARTNER = MENU_VIEW[:-1] + [("intro", "ввод в курс дела"), ("questions", "мои вопросы без вывода"), ("feedback", "выводы и предложения за день"), ("idea", "идея по стратегии"),
                                 ("pause", "попросить паузу (рассмотрит Центр принятия решений)"), ("help", "все команды")]
MENU_GROUP = MENU_VIEW[:-1] + [("intro", "ввод в курс дела"), ("feedback", "выводы и предложения за день"), ("idea", "идея по стратегии"),
                               ("requests", "заявки партнёров"), ("questions", "вопросы без вывода"),
                               ("help", "все команды")]
MENU_OWNER = MENU_VIEW[:-1] + [("requests", "заявки партнёров"), ("pause", "пауза новых сделок"),
                               ("resume", "снова торговать"), ("leverage", "плечо, например /leverage 2"),
                               ("stocks_resume", "акции: снять с паузы"), ("kill", "закрыть всё"),
                               ("version", "сервер: какая версия стоит"), ("update", "сервер: обновить сейчас"),
                               ("restart", "сервер: перезапустить ботов"), ("settings", "сервер: настройки"),
                               ("help", "все команды")]


def _utc_second(hhmm: str, default: int) -> int:
    try:
        h, m = (hhmm.strip().split(":") + ["0"])[:2]
        return (int(h) % 24) * 3600 + (int(m) % 60) * 60
    except ValueError:
        return default


def parse_ids(raw: str) -> set[str]:
    return {x.strip() for x in (raw or "").replace(";", ",").split(",") if x.strip()}


def reply_quote(msg: dict, n: int = 1500) -> str:
    """Текст или подпись сообщения бота, на которое человек ответил (карточка сделки, отчёт). Пусто — не ответ боту."""
    rt = msg.get("reply_to_message") or {}
    if not (rt.get("from") or {}).get("is_bot"):
        return ""
    t = " ".join(str(rt.get("text") or rt.get("caption") or "").split())
    return t if len(t) <= n else t[:n - 1] + "…"


def _cmd(text: str) -> tuple[str, str]:
    parts = (text or "").strip().split()
    if not parts or not parts[0].startswith("/"):
        return "", ""
    return parts[0].lower().split("@")[0], (parts[1].lower() if len(parts) > 1 else "")


CHART_RE = re.compile(r"(?:^/chart(?:@\S+)?\s+|(?:скрин|график|картинк)\w*\D{0,40}?)(?:№\s*)?([аa]-?\s*\d+|\d+)", re.I)


def chart_request(text: str) -> str:
    """Номер сделки, если просят её картинку: «/chart 15», «скрин сделки А-3», «пришли график по №12»."""
    m = CHART_RE.search((text or "").strip())
    if not m:
        return ""
    raw = m.group(1).replace(" ", "")
    return ("А-" + raw.lstrip("аaАA-")) if raw[0] in "аaАA" else raw


def export_trades_csv(state_dir, days: int, now: float) -> tuple[str, bytes]:
    """Строки trades.csv за последние days дней — как есть (там уже обоснование и решение мозга), с BOM для Excel."""
    import csv as _csv
    import io
    f = Path(state_dir) / "trades.csv"
    if not f.exists():
        return "", b""
    since = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(now - days * 86400))
    with f.open(newline="") as fh:
        rows = list(_csv.reader(fh))
    if not rows:
        return "", b""
    head, body = rows[0], [r for r in rows[1:] if len(r) > 1 and r[1][:16] >= since]
    if not body:
        return "", b""
    out = io.StringIO()
    w = _csv.writer(out)
    w.writerow(head)
    w.writerows(body)
    name = f"mercury_trades_{days}d_{time.strftime('%Y%m%d', time.gmtime(now))}.csv"
    return name, ("\ufeff" + out.getvalue()).encode("utf-8")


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
        parts = eng.report(daily=False).split("\n\n")
        out = [parts[0]] + [x for x in parts[1:] if x.startswith("⏸ Паузы")]
        try:                                     # 02.12: план мозга (главный трейдер) — первым делом в статусе
            from . import regime_book
            if regime_book.on():
                out.append("🧠 План мозга: " + regime_book.plan_text(eng, short=True) + " Подробно: /book")
        except Exception:  # noqa: BLE001
            pass
        try:                                     # 01.12: директивы Центра мозгу — видны в /status
            from . import directives
            now = eng.now or time.time()
            out.append(directives.get(eng).text(now, " · основной"))
            ar = getattr(eng, "arena", None)
            if ar is not None:
                out.append(directives.get(ar).text(now, " · арена"))
        except Exception:  # noqa: BLE001
            pass
        mr = getattr(eng, "mirror", None)            # 02.12: зеркало на демо Binance для TradersDiaries
        if mr is not None:
            out.append(mr.text())
        return "\n\n".join(out)
    if cmd == "/positions":
        return eng.positions_text()
    if cmd == "/trades":
        n = int(arg) if arg.isdigit() else 10
        return assistant.trades_text(eng.cfg.state_dir, max(1, min(n, 40)))
    if cmd == "/report":
        return eng.report(daily=False)
    if cmd == "/week":
        return eng.weekly_review() if eng.week_start else "Недельный разбор появится после первого дневного отчёта."
    if cmd == "/trade":
        if not arg:
            return "Укажи номер: /trade 15 (сделки арены: /trade А-3). Номер есть в каждом сообщении о сделке."
        tid = arg.replace("a-", "а-")
        ar = getattr(eng, "arena", None)
        d = ar.cfg.state_dir if (tid.startswith("а-") and ar is not None) else eng.cfg.state_dir
        return assistant.trade_card(d, tid) or f"Сделки №{arg} нет в базе."
    if cmd == "/arena":
        ar = getattr(eng, "arena", None)
        if ar is None:
            return "Арена выключена (ARENA=off в .env)."
        return ar.table() + "\n\n" + ar.positions_text().replace("Открытых позиций нет.", "Открытых позиций на арене нет.")
    if cmd in ("/stocks", "/stocks_resume"):
        st = getattr(eng, "stocks", None)
        if st is None:
            return "Боты на акциях выключены (STOCKS=off или нет ключей Alpaca paper в .env)."
        with st.lock:
            if cmd == "/stocks":
                return "📈 Акции (бумага Alpaca)\n" + st.table()
            return st.resume(parts[1] if len(parts) > 1 else "")
    if cmd == "/desks":
        return desks_text(eng)
    if cmd == "/book":
        from . import regime_book
        ar = getattr(eng, "arena", None)
        t = regime_book.text(eng)
        if ar is not None:
            s = regime_book.spread(ar)
            if s["bots"]:
                t += (f"\nАрена: не в своём режиме {s['bots_off']} из {s['bots']} ботов с позициями, "
                      f"${s['usd_off']:,.0f} из ${s['usd']:,.0f} — только выходят.")
        return t
    if cmd in ("/kb", "/shelf"):
        from .. import kb               # 03.12 база трейдера: полки ситуаций, стратегии, игроки
        arg = text.strip().split(maxsplit=1)[1] if len(text.strip().split(maxsplit=1)) > 1 else ""
        return kb.kb_command(arg, eng) if cmd == "/kb" else kb.shelf_command(arg)
    if cmd == "/toolkit":
        from . import toolkit
        if len(parts) > 1 and parts[1].lower() in ("full", "все", "всё"):
            return toolkit.catalog_text(full=True)
        return toolkit.text(eng)
    if cmd == "/pipeline":           # А-1 конвейер арена → учебный кошелёк → ядро (прогон — утренний комитет)
        from . import honest, pipeline
        sd = eng.cfg.state_dir
        h = honest.book(eng.account.sleeves, getattr(eng, "prices", {}) or {})
        return pipeline.text(sd) + "\n\n" + honest.text(h, getattr(eng, "names", {}))
    if cmd == "/platform":
        ar = getattr(eng, "arena", None)
        pf = getattr(ar, "pods", None) if ar is not None else None
        return pf.text() if pf is not None else "Платформа капсул живёт на арене; арена сейчас не запущена."
    if cmd == "/inquest":
        from . import inquest, tradedb
        ar = getattr(eng, "arena", None)
        return inquest.status_text(tradedb.folder(eng.cfg.state_dir), tradedb.folder(ar.cfg.state_dir) if ar else None,
                                   eng.now or None)
    if cmd == "/exam":
        from . import exam
        ad = (getattr(eng, "arena", None) or eng).cfg.state_dir
        try:
            res = json.loads((ad / "exam" / "latest.json").read_text())
        except (OSError, ValueError):
            return "🎓 Экзамена ещё не было: он идёт по воскресеньям в 7:00 по Минску."
        return exam.text(res, exam.load_history(ad))
    if cmd == "/coins":
        return coins_text(eng)
    if cmd == "/model":
        from . import progress
        return progress.daily(eng.cfg.state_dir, eng.now or None)
    if cmd == "/deputy":
        from . import deputy
        return deputy.text(eng, getattr(eng, "arena", None))
    if cmd == "/heads":
        from . import heads
        return heads.text(heads.build(eng.cfg.state_dir, eng, eng.now or None))
    if cmd == "/checkup":
        ck = getattr(eng, "checkup", None)
        return ck.text() if ck else "Чекап ещё не запущен."
    if cmd == "/promises":
        from . import promises
        return promises.text(promises.run(eng.cfg.state_dir, eng, getattr(eng, "arena", None), eng.now or None))
    if cmd == "/passport":
        from . import passport
        return passport.text(passport.run(eng.cfg.state_dir, list(eng.account.sleeves), now=eng.now or None))
    if cmd == "/board":
        from . import scoreboard
        return scoreboard.text(scoreboard.build(eng.cfg.state_dir, eng, now=eng.now or None))
    if cmd == "/roster":
        from . import roster
        return roster.text(roster.build(eng, getattr(eng, "arena", None), now=eng.now or None))
    if cmd == "/alerts":
        from . import alertq, continuity
        return alertq.text(eng.cfg.state_dir, eng.now or None) + "\n\n" + continuity.text(eng.cfg.state_dir, eng.now or None)
    if cmd == "/scout":
        from . import arenaproc, hunt, scout
        return scout.text(eng.cfg.state_dir) + "\n\n" + hunt.text(arenaproc.arena_dir(eng.cfg.state_dir))
    if cmd == "/case":
        from . import library
        return library.case_text(eng.cfg.state_dir, parts[1] if len(parts) > 1 else "")
    if cmd == "/risk":
        ro = getattr(eng, "riskoffice", None)
        out = ro.status() if ro else "Риск-офис ещё не запущен."
        for e_ in (eng, getattr(eng, "arena", None)):         # 01.12 стоп-кран риск-офиса (crane.py)
            if e_ is not None and getattr(e_, "crane", None) is not None:
                out += "\n\n" + e_.crane.text(e_)
                from . import budget
                out += "\n" + budget.text(e_)
        return out
    if cmd == "/center":
        ov = getattr(eng, "oversight", None)
        return ov.status() if ov else "Надзор Центра ещё не запущен."
    if cmd == "/health":
        wd = getattr(eng, "watchdog", None)
        return wd.status() if wd else "Дежурный ещё не запущен."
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


DIARY_PAGE_CAPTION = ("📔 Дневник трейдера страницей, как в TradersDiaries: открой файл в браузере. Кривая прибыли, "
                      "открытые позиции, сделки по неделям и дням; нажми на сделку — график, исполнения и обоснование.")


def diary_page(eng) -> bytes | None:
    """Страница дневника (diary_html) из живого движка: позиции, счёт, сделки за 30 дней."""
    try:
        from . import diary_html
        try:
            eq = eng.account.equity(eng.prices)
        except Exception:  # noqa: BLE001
            eq = None
        return diary_html.render(eng.cfg.state_dir, diary_html.open_positions(eng), eq,
                                 getattr(eng.cfg, "paper_capital", 10000)).encode("utf-8")
    except Exception as e:  # noqa: BLE001
        print(f"diary page error: {type(e).__name__}: {e}", flush=True)
        return None


class CryptoPanel:
    def __init__(self, eng: Engine, token: str | None = None, chat_id: str | None = None,
                 viewer_ids: str | None = None, partner_ids: str | None = None, group_id: str | None = None):
        self.eng = eng
        self.hot_until = 0.0
        self.token = token or os.getenv("CRYPTO_TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.chat_id = str(chat_id or os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "")).strip()
        raw_p = os.getenv("TELEGRAM_PARTNER_CHAT_IDS", "") if partner_ids is None else partner_ids
        raw_v = os.getenv("TELEGRAM_VIEWER_CHAT_IDS", "") if viewer_ids is None else viewer_ids
        self.partners = parse_ids(raw_p) - {self.chat_id}
        self.viewers = parse_ids(raw_v) - {self.chat_id} - self.partners   # партнёр важнее зрителя
        self.enabled = bool(self.token and self.chat_id)
        # Общая группа «владелец + партнёр + бот» (v1.12): отчёты идут в группу, а не в личные чаты.
        # В группе бот отвечает, только когда к нему обращаются (команда, @имя бота, ответ на его сообщение,
        # слово «бот» в начале), остальное — разговор людей, его бот молча пишет в журнал chat.csv.
        self.group_id = os.getenv("TELEGRAM_GROUP_CHAT_ID", "").strip() if group_id is None else str(group_id)
        try:                                     # группа стала супергруппой — новый номер запомнили сами
            moved = (eng.cfg.state_dir / "group_id.txt").read_text().strip()
            if moved and self.group_id and moved != self.group_id:
                self.old_group_id, self.group_id = self.group_id, moved
        except OSError:
            pass
        self.username = ""                       # @имя бота, узнаём через getMe
        self.offset = 0
        self.state: dict = {}
        self.requests: dict[int, dict] = {}     # заявки партнёров, ждут /approve или /reject
        self.next_req = 1
        self.ai_used: dict[str, tuple[str, int]] = {}   # чат -> (день, сколько вопросов)
        self.ask_fn = assistant.ask
        self.transcribe_fn = assistant.transcribe
        self.awaiting_feedback: dict[str, float] = {}   # партнёр -> когда спросили о выводах дня
        self.names: dict[str, str] = {}                  # чат -> имя из Telegram (для вечернего вопроса)
        self.awaiting_survey: set[str] = set()           # партнёр, которому задали вопросы об усреднении
        self.feedback_second = _utc_second(FEEDBACK_TIME_UTC, 18 * 3600)
        self.on_question = None                          # вопрос без ответа ИИ: (В-N, кто, текст, почему) → ветка inbox
        self.on_decided = None                           # вызов после решения владельца кнопкой (быстрая выгрузка)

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
        if not r.ok:
            # точная причина от Телеграма (401 — токен отозван, 400 chat not found — человек не нажал /start).
            # Токен в лог не попадает: печатаем только метод, код и описание ошибки.
            try:
                why = str(r.json().get("description", ""))[:150]
            except ValueError:
                why = ""
            print(f"telegram {method} -> {r.status_code} {why} (чат {params.get('chat_id', '-')})", flush=True)
        r.raise_for_status()
        return r.json()

    def send_to(self, chat_id: str, text: str, reply_to: int | str | None = None, retry: bool = False) -> bool:
        """True, если Телеграм принял все части сообщения.
        retry=True — важное сообщение (отчёт Центра): на 429 «подождите N с» ждём и повторяем, до 3 раз.
        01.12 23:18: отчёты Центра в группу терялись — в это время арена слала сотни сделок и Телеграм отвечал 429."""
        if not self.enabled:
            print(text, flush=True)
            return True
        ok = True
        for i in range(0, len(text), 3900):
            extra = {}
            if reply_to and i == 0:              # ответом на исходное сообщение (если оно удалено — просто сообщением)
                extra["reply_parameters"] = {"message_id": int(reply_to), "allow_sending_without_reply": True}
            for attempt in range(4 if retry else 1):
                try:
                    r = self._call("sendMessage", chat_id=chat_id, text=text[i:i + 3900], **extra)
                    self.last_message_id = (r.get("result") or {}).get("message_id") if isinstance(r, dict) else None
                    if retry:
                        print(f"telegram: отчёт доставлен, message_id "
                              f"{(r.get('result') or {}).get('message_id')} (чат {chat_id})", flush=True)
                    break
                except requests.RequestException as e:   # токен в лог не пишем
                    resp = getattr(e, "response", None)
                    code = getattr(resp, "status_code", "?")
                    if retry and code == 429 and attempt < 3:
                        try:
                            wait = int((resp.json().get("parameters") or {}).get("retry_after", 5))
                        except ValueError:
                            wait = 5
                        time.sleep(min(max(wait, 1), 60) + 1)
                        continue
                    print(f"telegram send failed: {type(e).__name__} {code} (чат {chat_id})", flush=True)
                    ok = False
                    break
        return ok

    def send(self, text: str) -> None:
        """Отчёты и тревоги: в общую группу (или владельцу и партнёрам лично) и зрителям.
        01.12: каждая тревога получает номер Т-N и отдел в очереди Центра (alertq.py) — ни одна не остаётся без ответа."""
        if getattr(self.eng, "persist", False) and dup_blocked(self.eng.cfg.state_dir, text):
            return                               # 03.12: одно и то же сообщение не чаще DUP_MAX раз в час (звоночек Центру)
        if getattr(self.eng, "persist", False):
            try:
                from . import alertq
                text = alertq.capture(self.eng.cfg.state_dir, text)
            except Exception as e:  # noqa: BLE001 — очередь не должна мешать отправке
                print(f"alert queue error: {type(e).__name__}: {e}", flush=True)
        if not self.enabled:
            print(text, flush=True)
            return
        team = [self.group_id] if self.group_id else [self.chat_id, *sorted(self.partners)]
        for cid in [*team, *sorted(self.viewers)]:
            self.send_to(cid, text)

    def send_to_team(self, text: str) -> bool:
        """Отчёт о работе механизма в группу без очереди тревог (действия Центра — не новая тревога).
        True — группа (или владелец) приняла сообщение; номер — в self.last_message_id."""
        if not self.enabled:
            print(text, flush=True)
            return False
        team = [self.group_id] if self.group_id else [self.chat_id, *sorted(self.partners)]
        ok, mid = True, None
        for n, cid in enumerate([*team, *sorted(self.viewers)]):
            sent = self.send_to(cid, text, retry=True)
            if n == 0:
                ok, mid = sent, getattr(self, "last_message_id", None)
        self.last_message_id = mid
        return ok

    def digest(self, text: str, kind: str = "отчёт") -> None:
        """Подробный отчёт отдела (02.12, новый формат группы): в архив дня, а не в группу. Самое важное из архива
        уходит в вечерний «Разбор дня» и в план Claude. GROUP_FEED=off — по-старому, в группу."""
        from . import feed
        if not feed.on():
            self.send(text)
            return
        if getattr(self.eng, "persist", False):
            feed.archive(self.eng.cfg.state_dir, text, kind)
        print(f"[архив дня · {kind}] {str(text)[:200]}", flush=True)

    def news(self, text: str, hours: float = 6.0) -> None:
        """Новость модели в ленту группы (обновление, смена режима, изменение правил); одна и та же — не чаще hours."""
        from . import feed
        if feed.on() and getattr(self.eng, "persist", False) and not feed.fresh(self.eng.cfg.state_dir, text, hours):
            return
        self.alert(text)

    def find_reply(self, arg: str, chat: str, reply_to=None) -> str:
        """/find — сделки по меткам (tags.py); больше 12 найденных — CSV-файлом следом."""
        from . import tags
        sd = self.eng.cfg.state_dir
        q = (arg or "").strip()
        if not q or q.lower() in ("метки", "список", "tags", "help", "помощь"):
            return tags.catalog(sd, time.time())
        res = tags.search(sd, q, time.time())
        out = tags.text(res)
        if len(res["rows"]) > 12:
            name = "mercury-find-" + time.strftime("%Y%m%d-%H%M", time.gmtime()) + ".csv"
            self.send_document(chat, name, tags.csv_bytes(res["rows"]), f"Поиск «{q[:200]}»: {len(res['rows'])} сделок с метками",
                               reply_to)
        return out

    def alert(self, text: str, whole: bool = False, rest: str = "group") -> None:
        """Тревоги — мозгу и Центру, не в группу (Станислав, 01.12: «в группе мы смотрим за работой механизма и
        получаем отчёты; все тревоги должны приходить мозгу и тебе»). Тревожный абзац получает номер Т-N в очереди
        Центра (alertq), ложится в center_feed.log (раз в час в отчёты, вызовы — сразу через надзор и линию Центра).
        whole=True — всё сообщение тревожное (надзор, дежурный, риск-офис). В группу уходит только остальное:
        сделки и отчёты. ALERTS_TO_GROUP=on — по-старому, всё в группу."""
        if os.getenv("ALERTS_TO_GROUP", "off").lower() in ("on", "1", "yes", "true"):
            self.send(text)
            return
        from . import alertq
        keep, center = [], []
        for p in text.split("\n\n"):
            (center if whole or alertq.classify(p) or p.lstrip().startswith(("📞", "🛑", "🆘", "⚠️", "🧠")) else keep).append(p)
        if center:
            body = "\n\n".join(center)
            if getattr(self.eng, "persist", False):
                try:
                    body = alertq.capture(self.eng.cfg.state_dir, body)
                    f = Path(self.eng.cfg.state_dir) / "center_feed.log"
                    old = f.read_text().split("\n§ ")[-299:] if f.exists() else []
                    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
                    f.write_text("\n§ ".join([x for x in old if x.strip()] + [f"{stamp}\n{body}"]))
                except Exception as e:  # noqa: BLE001 — очередь не должна мешать торговле
                    print(f"center feed error: {type(e).__name__}: {e}", flush=True)
            print("→ Центру и мозгу:\n" + body, flush=True)
        if keep:
            if rest == "archive":               # 02.12: нетревожное, но подробное (размышления мозга) — в архив дня
                self.digest("\n\n".join(keep), "размышления мозга")
            else:
                self.send("\n\n".join(keep))

    def send_document(self, chat_id: str, name: str, data: bytes, caption: str = "", reply_to=None,
                      mime: str = "text/csv") -> bool:
        """Файл (CSV дневника) в чат. Токен в лог не пишем."""
        if not self.enabled:
            print(f"[файл {name}, {len(data)} байт] {caption}", flush=True)
            return True
        body = {"chat_id": chat_id, "caption": caption[:1000]}
        if reply_to:
            body["reply_parameters"] = json.dumps({"message_id": int(reply_to), "allow_sending_without_reply": True})
        try:
            r = requests.post(API.format(token=self.token, method="sendDocument"), data=body,
                              files={"document": (name, data, mime)}, timeout=60)
        except requests.RequestException as e:
            print(f"telegram sendDocument failed: {type(e).__name__} (чат {chat_id})", flush=True)
            return False
        if r.status_code != 200:
            print(f"telegram sendDocument -> {r.status_code} (чат {chat_id})", flush=True)
        return r.status_code == 200

    def send_photo_to(self, chat_id: str, png: bytes, caption: str, reply_to=None) -> bool:
        if not self.enabled:
            print(caption, flush=True)
            return True
        body = {"chat_id": chat_id, "caption": caption[:1000]}
        if reply_to:
            body["reply_parameters"] = json.dumps({"message_id": int(reply_to), "allow_sending_without_reply": True})
        try:
            r = requests.post(API.format(token=self.token, method="sendPhoto"), data=body,
                              files={"photo": ("diary.png", png, "image/png")}, timeout=60)
        except requests.RequestException as e:
            print(f"telegram sendPhoto failed: {type(e).__name__} (чат {chat_id})", flush=True)
            return False
        return r.status_code == 200

    def team_chats(self) -> list:
        team = [self.group_id] if self.group_id else [self.chat_id, *sorted(self.partners)]
        return [c for c in [*team, *sorted(self.viewers)] if c]

    def diary_reply(self, text: str, chat: str, reply_to=None) -> str:
        """/diary — запись дневника за сутки с кривой прибыли и страницей в виде TradersDiaries."""
        from . import diary
        body, rows, _st = diary.build(self.eng)
        week = diary.trades_since(self.eng.cfg.state_dir, datetime.now(timezone.utc) - timedelta(days=30))
        png = diary.curve_png(week, "Mercury · основной крипто-счёт · закрытые сделки за 30 дней",
                              getattr(self.eng.cfg, "paper_capital", 10000))
        if png is not None:
            self.send_photo_to(chat, png, "📔 Дневник трейдера: кривая прибыли за 30 дней", reply_to)
        page = diary_page(self.eng)
        if page:
            self.send_document(chat, "mercury-diary.html", page, DIARY_PAGE_CAPTION, reply_to, "text/html")
        return body

    def send_photo(self, png: bytes, caption: str) -> bool:
        """Картинка (график сделки) туда же, куда отчёты: в группу (или владельцу и партнёрам) и зрителям."""
        if not self.enabled:
            print(caption, flush=True)
            return True
        team = [self.group_id] if self.group_id else [self.chat_id, *sorted(self.partners)]
        ok = True
        for cid in [*team, *sorted(self.viewers)]:
            for attempt in range(3):            # 429 — Телеграм просит подождать retry_after секунд; ждём и повторяем
                try:
                    r = requests.post(API.format(token=self.token, method="sendPhoto"),
                                      data={"chat_id": cid, "caption": caption[:1024]},
                                      files={"photo": ("trade.png", png, "image/png")}, timeout=60)
                except requests.RequestException as e:
                    print(f"telegram sendPhoto failed: {type(e).__name__} (чат {cid})", flush=True)
                    ok = False
                    break
                if r.ok:
                    break
                print(f"telegram sendPhoto -> {r.status_code} (чат {cid})", flush=True)
                if r.status_code != 429 or attempt == 2:
                    ok = False
                    break
                try:
                    wait = int((r.json().get("parameters") or {}).get("retry_after", 5))
                except (ValueError, AttributeError):
                    wait = 5
                time.sleep(min(max(wait, 1), 40) + 1)
        return ok

    def send_export(self, arg: str, chat: str, reply_to=None) -> str:
        """/export [дни] [арена]: все сделки за N дней (по умолчанию 5, до 30) одним CSV с обоснованием входа и
        решением мозга. Ключей и счетов в файле нет — только журнал сделок (02.12, вопрос Сергея В-14)."""
        parts = (arg or "").lower().split()
        days = next((int(x) for x in parts if x.isdigit()), 5)
        days = max(1, min(days, 30))
        ar = getattr(self.eng, "arena", None)
        arena = any(x.startswith("арен") or x == "arena" for x in parts) and ar is not None
        name, data = export_trades_csv((ar if arena else self.eng).cfg.state_dir, days, time.time())
        if not data:
            return f"За {days} дн. сделок нет."
        cap = (f"Сделки {'арены' if arena else 'основного счёта'} за {days} дн.: время, бот, монета, сторона, сумма, "
               "цена, итог, комиссия, обоснование бота и решение мозга. Открывается в Excel/Google Sheets.")
        if not self.enabled:
            print(cap, flush=True)
            return ""
        try:
            d = {"chat_id": chat, "caption": cap[:1024]}
            if reply_to:
                d["reply_parameters"] = json.dumps({"message_id": int(reply_to), "allow_sending_without_reply": True})
            r = requests.post(API.format(token=self.token, method="sendDocument"), data=d,
                              files={"document": (name, data, "text/csv")}, timeout=120)
            if r.ok:
                return ""
            print(f"telegram sendDocument -> {r.status_code} (чат {chat})", flush=True)
        except requests.RequestException as e:
            print(f"telegram sendDocument failed: {type(e).__name__}", flush=True)
        return "Не получилось отправить файл, попробуй позже."

    def send_trade_chart(self, tid: str, chat: str, reply_to=None) -> str:
        """Картинка любой сделки по номеру (основной портфель или арена А-N) в тот чат, где спросили."""
        from . import charts
        tid = tid.replace("a-", "а-").replace("A-", "А-").replace("а-", "А-")
        ar = getattr(self.eng, "arena", None)
        eng = ar if (tid.startswith("А-") and ar is not None) else self.eng
        fills = charts.trade_fills(eng.cfg.state_dir / "trades.csv", tid)
        if not fills:
            return f"Сделки №{tid} нет в базе. Номер есть в каждом сообщении о сделке."
        if not charts.available():
            return assistant.trade_card(eng.cfg.state_dir, tid) or ""
        coin = fills[0]["coin"]
        bars = list(eng.hist.get(coin, []))
        if len(bars) < 5:
            return (assistant.trade_card(eng.cfg.state_dir, tid) or "") + "\n(свечей по монете пока мало для картинки)"
        side = fills[0].get("side", "лонг")
        title = f"№{tid} · {assistant.NAMES.get(fills[0]['bot'], fills[0]['bot'])} · {coin} {side}"
        try:
            png = charts.render(bars, coin, title, fills, side, review=charts.load_review(eng.cfg.state_dir, tid))
        except Exception as e:  # noqa: BLE001
            print(f"chart error: {type(e).__name__}: {e}", flush=True)
            return assistant.trade_card(eng.cfg.state_dir, tid) or ""
        cap = charts.caption(assistant.trade_card(eng.cfg.state_dir, tid) or title, fills)
        if not self.enabled:
            print(cap, flush=True)
            return ""
        try:
            data = {"chat_id": chat, "caption": cap[:1024]}
            if reply_to:
                data["reply_parameters"] = json.dumps({"message_id": int(reply_to), "allow_sending_without_reply": True})
            r = requests.post(API.format(token=self.token, method="sendPhoto"), data=data,
                              files={"photo": ("trade.png", png, "image/png")}, timeout=60)
            if r.ok:
                return ""
            print(f"telegram sendPhoto -> {r.status_code} (чат {chat})", flush=True)
        except requests.RequestException as e:
            print(f"telegram sendPhoto failed: {type(e).__name__}", flush=True)
        return cap

    def report_card(self, chat: str, reply_to=None, cmd: str = "/report") -> str:
        """/report и /model: карточка с цифрами и графиками в тот чат, где спросили, текст — ответом как раньше."""
        from . import cards, progress
        eng = self.eng
        text = eng.report(daily=False) if cmd == "/report" else progress.daily(eng.cfg.state_dir, eng.now or None)
        if not (cards.CARDS and cards.available() and self.enabled):
            return text
        try:
            if cmd == "/report":
                with eng.lock:
                    d = cards.snapshot(eng, "📊 Состояние", "day")
                png, cap = cards.render(d), cards.caption(d)
            else:
                png, cap = progress.card(eng.cfg.state_dir, eng.now or None), "📐 Строим универсального солдата"
            data = {"chat_id": chat, "caption": cap[:1024]}
            if reply_to:
                data["reply_parameters"] = json.dumps({"message_id": int(reply_to), "allow_sending_without_reply": True})
            requests.post(API.format(token=self.token, method="sendPhoto"), data=data,
                          files={"photo": ("report.png", png, "image/png")}, timeout=60)
        except Exception as e:  # noqa: BLE001 — текст уйдёт в любом случае
            print(f"report card error: {type(e).__name__}: {e}", flush=True)
        return text

    def insight_reply(self, text: str, chat: str, reply_to=None) -> str:
        """/market — сводка рынка, /ta SOL — разбор монеты с картинкой (аналитика, а не сигналы)."""
        ins = getattr(self.eng, "insight", None)
        if ins is None:
            return "Аналитика рынка выключена (INSIGHT=off)."
        cmd, arg = _cmd(text)
        if cmd == "/market":
            return ins.market()
        if not arg:
            return "Укажи монету: /ta SOL"
        txt, png = ins.detail(arg)
        if png and self.enabled:
            try:
                data = {"chat_id": chat, "caption": txt[:1024]}
                if reply_to:
                    data["reply_parameters"] = json.dumps({"message_id": int(reply_to), "allow_sending_without_reply": True})
                r = requests.post(API.format(token=self.token, method="sendPhoto"), data=data,
                                  files={"photo": ("ta.png", png, "image/png")}, timeout=60)
                if r.ok:
                    return "" if len(txt) <= 1024 else txt[1024:]
            except requests.RequestException as e:
                print(f"telegram sendPhoto failed: {type(e).__name__}", flush=True)
        return txt

    def _notify_owner(self, text: str, origin_chat: str = "") -> None:
        """Сообщение владельцу. Если оно родилось в общей группе, владелец его уже видит."""
        if self.group_id and origin_chat == self.group_id:
            return
        self.send_to(self.group_id or self.chat_id, text)

    # ---------- журналы чата (уходят в выгрузку отчётов, их читает Claude) ----------
    def _append_csv(self, name: str, header: list[str], row: list) -> None:
        if not self.eng.persist:
            return
        f = self.eng.cfg.state_dir / name
        f.parent.mkdir(parents=True, exist_ok=True)
        new = not f.exists()
        with f.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(header)
            w.writerow(row)

    def _log_chat(self, role: str, who: str, kind: str, text: str, answer: str) -> None:
        self._append_csv("chat.csv", ["time_utc", "role", "from", "kind", "text", "answer"],
                         [datetime.now(timezone.utc).isoformat(timespec="seconds"), role, who, kind,
                          text, (answer or "")[:1500]])

    def _save_feedback(self, who: str, text: str) -> None:
        self._append_csv("feedback.csv", ["time_utc", "from", "text"],
                         [datetime.now(timezone.utc).isoformat(timespec="seconds"), who, text])

    # ---------- меню и вечерний вопрос ----------
    def set_menu(self) -> None:
        """Кнопка «Меню» в Telegram: свой список команд для владельца, партнёров и зрителей."""
        if not self.enabled:
            return
        try:
            self.username = (self._call("getMe").get("result") or {}).get("username", "") or self.username
        except requests.RequestException:
            pass
        plan = [(self.chat_id, MENU_OWNER)] + [(c, MENU_PARTNER) for c in self.partners] + \
               [(c, MENU_VIEW) for c in self.viewers] + ([(self.group_id, MENU_GROUP)] if self.group_id else [])
        for cid, menu in plan:
            try:
                self._call("setMyCommands", commands=[{"command": c, "description": d} for c, d in menu],
                           scope={"type": "chat", "chat_id": int(cid) if cid.lstrip("-").isdigit() else cid})
            except requests.RequestException as e:
                print(f"set menu failed: {type(e).__name__}", flush=True)

    def _survey_file(self):
        return self.eng.cfg.state_dir / "survey_asked.txt"

    def _survey_asked(self, cid: str) -> bool:
        if cid in getattr(self, "_survey_mem", set()):
            return True
        try:
            f = self._survey_file()
            return f.exists() and cid in f.read_text().split()
        except OSError:
            return False

    def _mark_survey(self, cid: str) -> None:
        self._survey_mem = getattr(self, "_survey_mem", set()) | {cid}
        if self.eng.persist:
            try:
                f = self._survey_file()
                f.parent.mkdir(parents=True, exist_ok=True)
                with f.open("a") as fh:
                    fh.write(cid + "\n")
            except OSError:
                pass

    def _save_survey(self, who: str, text: str) -> None:
        self._append_csv("survey.csv", ["time_utc", "from", "topic", "text"],
                         [datetime.now(timezone.utc).isoformat(timespec="seconds"), who,
                          "боковое усреднение на акциях", text])

    def _asked_file(self):
        return self.eng.cfg.state_dir / "feedback_asked.txt"

    def tick(self, now: float) -> None:
        """Раз в минуту из главного цикла: в FEEDBACK_TIME_UTC спросить партнёров о выводах дня (раз в сутки)."""
        if not self.partners or now % 86400 < self.feedback_second:
            return
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        f = self._asked_file()
        try:
            if f.exists() and f.read_text().strip() == day:
                return
        except OSError:
            pass
        if getattr(self, "_asked_day", None) == day:
            return
        self._asked_day = day
        if self.eng.persist:
            try:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(day)
            except OSError:
                pass
        since = datetime.fromtimestamp(now - 86400, timezone.utc).isoformat(timespec="seconds")
        day_text = self.eng.report(daily=False).split("\n\n")[0] + "\n\n" + \
            assistant.day_trades_text(self.eng.cfg.state_dir, since)
        for cid in sorted(self.partners):
            self.awaiting_feedback[cid] = now
            name = nick() if PARTNER_JOKES else self.names.get(cid, "Привет")
            self.send_to(self.group_id or cid,
                         FEEDBACK_ASK.format(name=name, day=day_text) + (FUNNY_QUESTION if PARTNER_JOKES else ""))

    # ---------- решения кнопками (v1.14) ----------
    # Claude кладёт предложение в ветку journal файлом outbox/…-vote-rN.md. Бот присылает его в группу
    # с кнопками ✅ / ❌. Решает нажатие владельца, голос партнёра записывается как мнение.
    # Кнопки только для изменений на БУМАГЕ: живые деньги, плечо на живом счёте и вывод средств решаются в проекте.
    VOTE_HEADER = ["time_utc", "id", "from", "role", "vote", "status"]

    def post_vote(self, rid: str, text: str) -> None:
        # в кнопке полный номер (Р-N или С-N): раньше шёл только N, и голос по С-1 записывался как Р-1
        n = rid.split("-")[-1] if rid.startswith("Р-") else rid
        kb = {"inline_keyboard": [[{"text": "✅ Да", "callback_data": f"v:{n}:y"},
                                   {"text": "❌ Нет", "callback_data": f"v:{n}:n"}]]}
        body = (f"{text}\n\n🗳 Решение {rid}. Только для бумажного счёта. "
                f"Решение принимает Центр принятия решений, мнение каждого записываем.")
        targets = [self.group_id] if self.group_id else [self.chat_id, *sorted(self.partners)]
        for cid in targets:
            if not self.enabled:
                print(body, flush=True)
                continue
            try:
                self._call("sendMessage", chat_id=cid, text=body[:3900], reply_markup=kb)
            except requests.RequestException as e:
                print(f"telegram vote failed: {type(e).__name__}", flush=True)
        self._append_csv("votes.csv", self.VOTE_HEADER,
                         [datetime.now(timezone.utc).isoformat(timespec="seconds"), rid, "Claude", "", "", "ждёт"])

    def _vote_decided(self, rid: str) -> str | None:
        f = self.eng.cfg.state_dir / "votes.csv"
        if not f.exists():
            return None
        with f.open() as fh:
            for r in csv.DictReader(fh):
                if r["id"] == rid and r["status"] in ("одобрено", "отклонено"):
                    return r["status"]
        return None

    def on_callback(self, cq: dict) -> None:
        """Нажатие кнопки под решением."""
        data = cq.get("data", "") or ""
        uid = str((cq.get("from") or {}).get("id", ""))
        who = (cq.get("from") or {}).get("first_name", "") or uid
        msg = cq.get("message") or {}
        role = self.role(uid)
        note = ""
        try:
            kind, n, v = data.split(":")
        except ValueError:
            kind = ""
        if kind != "v" or role not in ("owner", "partner"):
            note = "Голос записан, решение примет Центр принятия решений."
        else:
            rid, yes = (n if "-" in n else f"Р-{n}"), v == "y"
            done = self._vote_decided(rid)
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if done:
                note = f"По {rid} уже решено: {done}."
            elif role == "partner":
                self._append_csv("votes.csv", self.VOTE_HEADER, [now, rid, who, "partner", "да" if yes else "нет", "мнение"])
                note = "Голос записан, решение примет Центр принятия решений."
                self.send_to(str(msg.get("chat", {}).get("id", self.group_id or self.chat_id)),
                             f"🗳 {who} по {rid}: {'✅ за' if yes else '❌ против'}")
            else:
                status = "одобрено" if yes else "отклонено"
                self._append_csv("votes.csv", self.VOTE_HEADER, [now, rid, who, "owner", "да" if yes else "нет", status])
                note = "Принято."
                chat = str(msg.get("chat", {}).get("id", ""))
                try:
                    if chat and msg.get("message_id"):
                        self._call("editMessageReplyMarkup", chat_id=chat, message_id=msg["message_id"],
                                   reply_markup={"inline_keyboard": []})
                except requests.RequestException:
                    pass
                self.send(f"{'✅' if yes else '❌'} {rid} {status} Центром принятия решений. "
                          + ("Claude внесёт изменение в ботов, сообщение «боты обновлены» придёт сюда." if yes
                             else "Оставляем как есть."))
                if self.on_decided:
                    self.on_decided()
        if self.enabled and cq.get("id"):
            try:
                self._call("answerCallbackQuery", callback_query_id=cq["id"], text=note[:190])
            except requests.RequestException:
                pass

    # ---------- ввод в курс дела (v1.13) ----------
    def intro_text(self, name: str = "") -> str:
        parts = [INTRO_ABOUT.format(name=name or "Привет"),
                 "📊 Счёт сейчас:\n" + self.eng.report(daily=False),
                 "📂 Открытые позиции:\n" + self.eng.positions_text(),
                 assistant.trades_text(self.eng.cfg.state_dir, 8)]
        ar = getattr(self.eng, "arena", None)
        if ar is not None:
            parts.append("🏟 Арена:\n" + ar.table())
        notes = self.eng.cfg.state_dir / "journal_last.md"
        if notes.exists() and notes.read_text().strip():
            parts.append("🧠 Последние выводы и работа Claude:\n" + notes.read_text().strip()[-2500:])
        if self.requests:
            parts.append(self._requests_text())
        parts.append(self.questions_text())
        return "\n\n".join(parts)

    def release_text(self, version: str) -> str:
        """04.12: письмо о выпуске из docs/RELEASE_RU.md + живые цифры счёта; без файла — вводное письмо, как раньше."""
        try:
            doc = RELEASE_DOC.read_text().strip()
        except OSError:
            doc = ""
        if not doc:
            return (f"🆕 Система обновлена до {version}. Ниже — вводное письмо, которое получает новый участник.\n\n"
                    + self.intro_text("Команда"))
        live = ["━━━ ЦИФРЫ СЕЙЧАС ━━━", self.eng.report(daily=False)]
        try:
            from . import utilization
            live.append(utilization.line(self.eng.cfg.state_dir, "основной"))
        except Exception as e:  # noqa: BLE001 — письмо уходит и без строки загрузки
            print(f"release: utilization line: {type(e).__name__}: {e}", flush=True)
        return doc + "\n\n" + "\n".join(x for x in live if x)

    def release_intro(self, version: str) -> bool:
        """Один раз на версию: письмо о выпуске всей команде (04.12: частями по разделам, без очереди тревог)."""
        if not self._intro_once(f"release-{version}"):
            return False
        parts = split_parts(self.release_text(version))
        if self.group_id:
            for part in parts:
                self.send_to_team(part)
            return True
        for cid in [self.chat_id, *sorted(self.viewers)]:
            for part in parts:
                self.send_to(cid, part)
        for c in sorted(self.partners):             # партнёру — лично; если дошло, при первом сообщении не повторяем
            if all([self.send_to(c, part) for part in parts]):
                self._intro_once(c)
        return True

    def remember_note(self, text: str) -> None:
        """Последние 3 заметки журнала Claude — для ввода в курс дела нового участника."""
        if not self.eng.persist:
            return
        f = self.eng.cfg.state_dir / "journal_last.md"
        old = f.read_text().split("\n\n———\n\n") if f.exists() else []
        keep = [x for x in old if x.strip()][-2:] + [text[:1200]]
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("\n\n———\n\n".join(keep))

    def _intro_file(self):
        return self.eng.cfg.state_dir / "intro_sent.txt"

    def _intro_once(self, cid: str) -> bool:
        """True, если вводный рассказ этому человеку ещё не отправляли (и отмечает отправку)."""
        mem = getattr(self, "_intro_mem", set())
        f = self._intro_file()
        if cid in mem or (f.exists() and cid in f.read_text().split()):
            return False
        self._intro_mem = mem | {cid}
        if self.eng.persist:
            f.parent.mkdir(parents=True, exist_ok=True)
            with f.open("a") as fh:
                fh.write(cid + "\n")
        return True

    # ---------- журнал вопросов партнёра (v1.13) ----------
    # Каждый вопрос, идея или отзыв партнёра получает номер В-N (questions.csv уходит в выгрузку отчётов).
    # Владелец обсуждает его с Claude в проекте, а вывод Claude кладёт в ветку journal файлом
    # outbox/…-answer-qN.md. Бот присылает его ответом на исходное сообщение, чтобы партнёр видел,
    # чем кончился его вопрос, без пересказа владельцем.
    def _questions(self) -> list[dict]:
        f = self.eng.cfg.state_dir / "questions.csv"
        if not f.exists():
            return []
        with f.open() as fh:
            return list(csv.DictReader(fh))

    def _new_question(self, who: str, chat: str, msg_id, kind: str, text: str) -> str:
        rows = self._questions()
        n = max([int(r["id"].split("-")[-1]) for r in rows if r.get("id", "").split("-")[-1].isdigit()] + [0]) + 1
        qid = f"В-{n}"
        self._append_csv("questions.csv", ["time_utc", "id", "from", "chat", "message_id", "kind", "text", "status"],
                         [datetime.now(timezone.utc).isoformat(timespec="seconds"), qid, who, chat, msg_id or "",
                          kind, " ".join(text.split())[:1000], "открыт"])
        return qid

    def _question_status(self) -> dict[str, dict]:
        """Последняя запись по каждому вопросу (статус меняется дописыванием строки)."""
        out: dict[str, dict] = {}
        first: dict[str, dict] = {}
        for r in self._questions():
            first.setdefault(r["id"], r)
            out[r["id"]] = dict(first[r["id"]], status=r["status"])
        return out

    def questions_text(self) -> str:
        qs = [q for q in self._question_status().values() if q["status"] == "открыт"]
        if not qs:
            return "Открытых вопросов нет. Ответы приходят сюда же, ответом на исходное сообщение."
        return "❓ Ждут вывода:\n" + "\n".join(f"{q['id']} {q['time_utc'][5:10]} {q['from']}: {q['text'][:120]}" for q in qs)

    def answer_question(self, qid: str, body: str) -> bool:
        """Вывод по вопросу из журнала Claude: ответом на сообщение партнёра. False — такого вопроса нет."""
        qid = qid.upper().replace("B", "В")
        if not qid.startswith("В-"):
            qid = "В-" + qid.lstrip("-")
        q = self._question_status().get(qid)
        if not q:
            return False
        text = f"{body}\n\n↩️ Это ответ на вопрос {qid} от {q['from']} ({q['time_utc'][8:10]}.{q['time_utc'][5:7]}): «{q['text'][:200]}»"
        self.send_to(q["chat"], text, reply_to=q.get("message_id") or None)
        if self.group_id and q["chat"] != self.group_id:     # спрашивал лично: копия в общую группу
            self.send_to(self.group_id, text)
        self._append_csv("questions.csv", ["time_utc", "id", "from", "chat", "message_id", "kind", "text", "status"],
                         [datetime.now(timezone.utc).isoformat(timespec="seconds"), qid, q["from"], q["chat"],
                          q.get("message_id", ""), q["kind"], "", "отвечен"])
        return True

    def _react(self, chat: str, msg_id, emoji: str = "👀") -> None:
        if not (self.enabled and msg_id):
            return
        try:
            self._call("setMessageReaction", chat_id=chat, message_id=int(msg_id),
                       reaction=[{"type": "emoji", "emoji": emoji}])
        except requests.RequestException:
            pass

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
        msg = f"📝 Заявка №{n} от {who}: {what}\n{tail}"
        if self.group_id and chat == self.group_id:
            self.send_to(self.group_id, msg)       # в группе владелец видит заявку там же
        else:
            self.send_to(self.chat_id, msg)
        return n

    def _requests_text(self) -> str:
        if not self.requests:
            return "Заявок нет."
        return "📝 Ждут решения:\n" + "\n".join(
            f"№{r['id']} от {r['who']}: {r['kind']} {r['text']}" for r in self.requests.values())

    def _decide(self, arg: str, approve: bool, here: str = "") -> str:
        if not arg.isdigit() or int(arg) not in self.requests:
            return "Нет такой заявки. /requests — список."
        r = self.requests.pop(int(arg))
        if not approve:
            self._log_request(r, "отклонено")
            res = f"❌ Заявка №{r['id']} отклонена Центром принятия решений."
        elif r["kind"] == "команда":
            out = handle(self.eng, r["text"], self.state)   # /kill и тут попросит /kill_confirm у владельца
            self._log_request(r, "выполнено")
            res = f"✅ Заявка №{r['id']} ({r['text']}) одобрена Центром принятия решений.\n{out}"
        else:
            self._log_request(r, "в разбор")
            res = (f"✅ Идея №{r['id']} взята в разбор. Сначала проверим её на истории, "
                   f"на ботов она попадёт только после проверки на истории и решения Центра принятия решений.")
        if r["chat"] != here:                  # в том же чате ответ и так придёт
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

    def _is_group(self, msg: dict) -> bool:
        return (msg.get("chat") or {}).get("type") in ("group", "supergroup")

    def _slow_notice(self, chat: str, msg_id) -> threading.Timer:
        """Если ответ готовится дольше SLOW_REPLY_SEC, одна строка «готовлю ответ». Быстрые ответы — без шума."""
        def note():
            if chat and (chat == self.group_id or self.role(chat) is not None):
                self.send_to(chat, "⏳ Принял, собираю данные, ответ будет через минуту-другую.", reply_to=msg_id)
        t = threading.Timer(SLOW_REPLY_SEC, note)
        t.daemon = True
        t.start()
        return t

    def _addressed(self, msg: dict, text: str) -> bool:
        """В группе: обращаются ли к боту."""
        t = text.strip().lower()
        if t.startswith("/"):
            return True
        if self.username and f"@{self.username.lower()}" in t:
            return True
        if t.startswith(("бот", "меркурий", "mercury")):
            return True
        rt = (msg.get("reply_to_message") or {}).get("from") or {}
        if rt.get("is_bot"):
            return True
        if GROUP_REPLY == "mention":
            return looks_like_request(t)
        # По умолчанию (решение владельца 29.11) всё в группе — к боту. Кроме: сообщение начинается с имени
        # человека («Стас, …», «Серёг, …»), ответ на сообщение человека, короткое «ок», «спасибо», «👍».
        if rt and not rt.get("is_bot"):
            return False
        return not (t.lstrip("«\"'.,!- ").startswith(PEOPLE_STARTS) or is_small_talk(t))

    def reply(self, msg: dict) -> str | None:
        """Ответ на одно входящее сообщение (None = молчим). Всё пишется в chat.csv."""
        chat = msg.get("chat", {}) or {}
        cid = str(chat.get("id"))
        sender = msg.get("from") or {}
        uid = str(sender.get("id", cid))
        text0 = msg.get("text", "") or ""
        in_group = chat.get("type") in ("group", "supergroup")
        if text0.strip().lower().split("@")[0] == "/chatid" and uid == self.chat_id:
            return f"Id этого чата: {cid}" + (
                f"\nДля общей группы перешли Claude в чат проекта строку TELEGRAM_GROUP_CHAT_ID={cid}: он сам впишет её "
                "в настройки (config/settings.env), сервер подхватит в течение 10 минут." if in_group else "")
        new_id = msg.get("migrate_to_chat_id")
        if new_id and self.group_id and cid in (self.group_id, getattr(self, "old_group_id", "")):
            self.group_id = str(new_id)          # Телеграм перевёл группу в супергруппу с новым номером
            if self.eng.persist:
                f = self.eng.cfg.state_dir / "group_id.txt"
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(self.group_id + "\n")
            print(f"group migrated to {self.group_id}", flush=True)
            return None
        if in_group and msg.get("new_chat_members") and self.group_id and cid == self.group_id:
            outs = []
            for mbr in msg["new_chat_members"]:
                mid = str(mbr.get("id"))
                if mid in self.partners and self._intro_once(mid):
                    outs.append(self.intro_text(mbr.get("first_name", "")))
            return "\n\n".join(outs) or None
        if in_group:
            if not self.group_id or cid != self.group_id:
                return None                          # чужие группы игнорируем
            role = self.role(uid)
            if role not in ("owner", "partner"):
                return None
            who = sender.get("first_name") or ("Станислав" if role == "owner" else "партнёр")
            self.names[uid] = who
            voice = bool(msg.get("voice") or msg.get("audio"))
            waiting = uid in self.awaiting_survey or time.time() - self.awaiting_feedback.get(uid, 0) < FEEDBACK_WAIT_H * 3600
            if not voice and not self._addressed(msg, text0) and not (role == "partner" and waiting):
                self._log_chat(role, who, "группа", text0, "")      # разговор людей: только в журнал
                if role == "partner" and "?" in text0:              # вопрос команде: номер и 👀, вывод придёт ответом
                    self._new_question(who, cid, msg.get("message_id"), "вопрос команде", text0)
                    self._react(cid, msg.get("message_id"))
                return None
            if self.username:
                msg = dict(msg, text=text0.replace(f"@{self.username}", "").strip())
        else:
            role = self.role(cid)
            if role is None:
                return None
            uid = cid
            who = sender.get("first_name") or ("Станислав" if role == "owner" else "партнёр")
            self.names[uid] = who
        ctx: dict = {"chat": cid}
        answer = self._reply(msg, uid, role, who, ctx)
        cid_person = uid
        if role == "partner" and _cmd(ctx.get("text", ""))[0] != "/intro" and self._intro_once(cid_person):
            self.send_to(ctx.get("chat", cid), self.intro_text(who))     # первый контакт: сначала ввод в курс дела
        if role == "partner" and not self._survey_asked(cid_person):   # первый раз в чате: вопросы о его стратегии
            self._mark_survey(cid_person)
            self.awaiting_survey.add(cid_person)
            answer = (answer + "\n\n" if answer else "") + SURVEY_ASK.format(name=nick() if PARTNER_JOKES else who)
        cmd0 = _cmd(ctx.get("text", msg.get("text", "") or ""))[0]
        if role == "partner" and answer and not ctx.get("qid") and cmd0 not in VIEW_CMDS | {"/questions", "/requests"}:
            qid = self._new_question(who, ctx.get("chat", cid), msg.get("message_id"), ctx.get("kind", "вопрос"),
                                     ctx.get("text", msg.get("text", "") or ""))
            if QUESTION_TAGS:
                answer += f"\n\n🔖 {qid}: если по нему примем решение, вывод придёт ответом на это сообщение."
        if role == "partner" and PARTNER_JOKES and answer:
            answer = joke_prefix() + answer
        voice = bool(msg.get("voice") or msg.get("audio"))
        self._log_chat(role, who, "голос" if voice else "текст", ctx.get("text", msg.get("text", "") or ""), answer)
        return answer

    def _reply(self, msg: dict, cid: str, role: str, who: str, ctx: dict) -> str:
        text = msg.get("text", "") or ""
        heard = ""
        if not text and (msg.get("voice") or msg.get("audio")):
            if role == "viewer":
                return VIEW_DENIED
            text = self._voice_text(msg)
            if not text:
                return ("🎙 Не смог разобрать голосовое. Если голос ещё не подключён, на сервере нужно вписать "
                        "OPENAI_API_KEY в .env. Можно написать текстом.")
            heard = f"🎙 Услышал: «{text}»\n\n"
        ctx["text"] = text
        if _cmd(text)[0] == "/questions":
            return self.questions_text()
        if _cmd(text)[0] == "/intro":
            return self.intro_text(who)
        if _cmd(text)[0] == "/diary":   # 02.12 дневник трейдера — всем ролям, только чтение (/export — ниже, #165)
            return heard + self.diary_reply(text, ctx.get("chat", cid), msg.get("message_id"))
        if _cmd(text)[0] in ("/find", "/tags"):   # 02.12 метки сделок: поиск всем ролям, только чтение
            return heard + self.find_reply(_cmd(text)[1], ctx.get("chat", cid), msg.get("message_id"))
        if _cmd(text)[0] in ("/market", "/ta"):
            return heard + self.insight_reply(text, ctx.get("chat", cid), msg.get("message_id"))
        if _cmd(text)[0] in ("/report", "/model") and role != "viewer":
            return heard + self.report_card(ctx.get("chat", cid), msg.get("message_id"), _cmd(text)[0])
        if _cmd(text)[0] == "/export" and role != "viewer":   # 02.12 В-14: сделки за N дней файлом CSV
            return heard + self.send_export(_cmd(text)[1], ctx.get("chat", cid), msg.get("message_id"))
        tid = chart_request(text)
        if tid:                                  # «пришли скрин/график сделки 15» или /chart А-3
            return heard + self.send_trade_chart(tid, ctx.get("chat", cid), msg.get("message_id"))
        if role == "viewer":
            return handle(self.eng, text, self.state, viewer=True)
        cmd, arg = _cmd(text)
        ctx["kind"] = {"/idea": "идея", "/feedback": "отзыв", "/survey": "опрос"}.get(cmd, "команда" if cmd else "вопрос")
        if role == "owner":
            if cmd == "/requests":
                return self._requests_text()
            if cmd in ("/approve", "/reject"):
                return self._decide(arg, cmd == "/approve", ctx.get("chat", cid))
            if cmd == "/idea":
                return "Свои идеи пиши прямо в чат проекта с Claude, там их и проверим на истории."
            if cmd in ops.OWNER_OPS:
                return ops.handle(cmd, self.eng)
        if role == "partner":
            if cmd in ("/start", "/help"):
                return PARTNER_HELP
            if cmd == "/idea":
                idea = text.strip()[len("/idea"):].strip()
                if not idea:
                    return IDEA_TEMPLATE
                n = self._new_request(who, ctx.get("chat", cid), "идея", idea)
                miss = idea_missing(idea)
                tail = (f"\nЧтобы проверить на истории точно, допиши: {', '.join(miss)} (новой /idea со ссылкой на №{n})."
                        if miss else "\nВсе части есть, проверим на истории с комиссиями за сутки.")
                return heard + f"📝 Идея №{n} записана в журнал заявок.{tail} Результат придёт ответом на твоё сообщение."
            if cmd == "/kill_confirm":
                return "Твоё обращение /kill передано: его рассмотрит Центр принятия решений."
            if cmd in CONTROL_CMDS:
                n = self._new_request(who, ctx.get("chat", cid), "команда", " ".join(text.split()[:2]))
                return heard + f"📝 Обращение №{n} принято, его рассмотрит Центр принятия решений. Сообщу о решении."
            if cmd in ("/requests", "/approve", "/reject"):
                return "Заявки рассматривает Центр принятия решений."
            if cmd in ops.OWNER_OPS:
                return "Сервер (/version, /update, /restart, /settings): обращение рассмотрит Центр принятия решений."
            sv = None
            if cmd == "/survey":
                sv = text.strip()[len("/survey"):].strip() or None
                if not sv:
                    return "Напиши ответ после команды: /survey в боковике считаю, когда…"
            elif not cmd and cid in self.awaiting_survey:
                sv = text.strip()
                ctx["kind"] = "опрос"
            if sv:
                self.awaiting_survey.discard(cid)
                self._save_survey(who, sv)
                self._notify_owner(f"📋 {who} ответил про боковое усреднение: {sv}", ctx.get("chat", ""))
                return heard + "🙏 Спасибо! Записал, проверим твою стратегию на истории и пришлём результат. Дописать: /survey текст"
            fb = None
            if cmd == "/feedback":
                fb = text.strip()[len("/feedback"):].strip()
                if not fb:
                    return "Напиши выводы после команды, например: /feedback грид рано выходит, PEPE лучше не трогать"
            elif not cmd and time.time() - self.awaiting_feedback.get(cid, 0) < FEEDBACK_WAIT_H * 3600:
                fb = text.strip()      # первый ответ после вечернего вопроса = отзыв дня
                ctx["kind"] = "отзыв"
            if fb:
                self.awaiting_feedback.pop(cid, None)
                self._save_feedback(who, fb)
                self._notify_owner(f"🗣 Отзыв дня от {who}: {fb}", ctx.get("chat", ""))
                return heard + "🙏 Спасибо, записал в журнал отзывов и передал в Центр принятия решений. Разберём при улучшении ботов."
        if cmd:
            return heard + handle(self.eng, text, self.state)
        # простой текст или голос → ИИ (только объясняет, ничего не меняет)
        if not self._ai_allowed(cid):
            return heard + self._escalate(msg, ctx, who, text, f"лимит {AI_DAILY_LIMIT} вопросов ИИ в сутки исчерпан")
        hist = assistant.history_text(self.eng.cfg.state_dir, who)
        quoted = reply_quote(msg)                  # «эта сделка» = карточка, на которую ответили (В-4)
        q = f"{text}\n\n(Это ответ на сообщение бота: «{quoted}»)" if quoted else text
        cases = assistant.cases_text(self.eng.cfg.state_dir, q)   # «сделка 11441» → её дело (В-5)
        from . import tags                         # 02.12 вопросы по меткам: «сетка минус вчера», «похожие на 705»
        found = tags.maybe(self.eng.cfg.state_dir, text, time.time())
        extra = "".join("\n\n" + x for x in (found, cases, hist) if x)
        ans = self.ask_fn(q, assistant.context_text(self.eng) + extra, who)
        if assistant.CURATOR_MARK in ans:          # ИИ не нашёл ответа в данных или нужно решение
            why = ans.split(assistant.CURATOR_MARK, 1)[1].strip(" :.\n") or "нужно уточнить"
            return heard + self._escalate(msg, ctx, who, q, why)
        if ans.startswith(assistant.FAIL_PREFIXES):  # ИИ недоступен — вопрос не теряем
            return heard + self._escalate(msg, ctx, who, q, "ИИ сейчас недоступен")
        return heard + ans

    def _escalate(self, msg: dict, ctx: dict, who: str, text: str, why: str) -> str:
        """Вопрос без ответа: номер В-N, куратор (Claude в проекте) разберёт и ответит на это сообщение."""
        qid = self._new_question(who, ctx.get("chat", ""), msg.get("message_id"), "к куратору", text)
        ctx["qid"] = qid
        if self.on_question:                     # постучаться в Центр принятия решений (ветка inbox → PR → Claude)
            try:
                self.on_question(qid, who, text, why)
            except Exception as e:  # noqa: BLE001
                print(f"inbox failed: {type(e).__name__}", flush=True)
        if self.on_decided:                      # сразу выгрузить отчёты: Центр принятия решений увидит вопрос без ожидания часа
            try:
                self.on_decided()
            except Exception as e:  # noqa: BLE001
                print(f"quick export failed: {type(e).__name__}", flush=True)
        self.hot_until = time.time() + HOT_S       # 02.12: пока ждём Claude — ответы из журнала забираем каждые 20 с
        return (f"⏳ Секунду, {who}: тут нужен Claude, Центр принятия решений ({why}). Передал ему вопрос {qid} срочно — "
                f"он ответит здесь развёрнуто, ответом на твоё сообщение, обычно за 3–7 минут.")

    def poll_forever(self) -> None:
        if not self.enabled:
            return
        while True:
            try:
                upd = self._call("getUpdates", offset=self.offset, timeout=30)
                for u in upd.get("result", []):
                    self.offset = u["update_id"] + 1
                    if u.get("callback_query"):
                        try:
                            self.on_callback(u["callback_query"])
                        except Exception as e:   # noqa: BLE001
                            print(f"panel callback error: {type(e).__name__}: {e}", flush=True)
                        continue
                    msg = u.get("message") or {}
                    chat = str((msg.get("chat") or {}).get("id", ""))
                    slow = self._slow_notice(chat, msg.get("message_id"))
                    try:
                        answer = self.reply(msg)
                    except Exception as e:   # одна кривая команда не должна ронять пульт
                        print(f"panel error: {type(e).__name__}: {e}", flush=True)
                        answer = "Что-то пошло не так с этой командой, посмотри журнал сервера."
                    finally:
                        slow.cancel()
                    if answer is None:
                        continue  # чужие чаты игнорируем
                    self.send_to(chat, answer, reply_to=msg.get("message_id") if self._is_group(msg) else None)
            except requests.RequestException:
                time.sleep(5)


def desks_text(eng) -> str:
    """Отделы-аналитики, база знаний и карта «режим → боты» по основному портфелю и арене (desks.py, virtual.py)."""
    from . import desks, virtual
    parts = []
    ar = getattr(eng, "arena", None)
    for e, label in ((eng, " · основной"), (ar, " · арена")):
        if e is None:
            continue
        tdir = e.cfg.state_dir / "tradedb"
        pipe = e.desks or desks.Pipeline(tdir)
        parts.append(desks.status_text(pipe, desks.knowledge(desks.load_reviews(tdir)), label))
        parts.append(virtual.text(virtual.load(e.cfg.state_dir), label))
    src = ar or eng
    with src.lock:
        now_rg = desks.current_regime({"BTC": list(src.hist.get("BTC", []))}, int(src.now or 0))
    kb = desks.knowledge(desks.load_reviews(src.cfg.state_dir / "tradedb"), desks.load_history(src.cfg.state_dir))
    parts.append(desks.playbook_text(desks.playbook(kb), now_rg))
    return "\n\n".join(parts)


def coins_text(eng) -> str:
    """База поведения монет арены (coinbook.py)."""
    from . import coinbook
    src = getattr(eng, "arena", None) or eng
    with src.lock:
        hist = {c: list(b) for c, b in src.hist.items()}
    return coinbook.text(coinbook.write(src.cfg.state_dir, hist))


DUP_MAX = int(os.getenv("TG_DUP_MAX", "3"))     # одинаковых сообщений в группу за час, дальше — гасим


def _dup_key(text: str) -> str:
    import hashlib
    import re as _re
    return hashlib.sha1(_re.sub(r"[\d.,:+\-−$%]+", "#", str(text)).strip().encode()).hexdigest()[:16]


def dup_blocked(state_dir, text: str, now: float | None = None) -> bool:
    """03.12 (Станислав нашёл в группе): «Арена: монеты без свечей…» каждые 1,5 мин — служба падала по памяти и при
    каждом запуске слала одно и то же. Одинаковое (с точностью до чисел) сообщение — не чаще DUP_MAX раз в час, даже
    через перезапуски (файл tg_dupes.json). На первом погашенном — звоночек Центру в очередь тревог (не в группу)."""
    import json
    import time as _t
    from pathlib import Path
    try:
        now = now or _t.time()
        path = Path(state_dir) / "tg_dupes.json"
        try:
            mem = json.loads(path.read_text())
        except (OSError, ValueError):
            mem = {}
        mem = {k: [t for t in v if now - t < 3600] for k, v in mem.items() if isinstance(v, list)}
        mem = {k: v for k, v in mem.items() if v}
        k = _dup_key(text)
        seen = mem.setdefault(k, [])
        seen.append(now)
        path.write_text(json.dumps(mem))
        if len(seen) <= DUP_MAX:
            return False
        if len(seen) == DUP_MAX + 1:
            from . import alertq
            alertq.capture(state_dir, f"🔁 сбой: одно и то же сообщение в группу {len(seen)} раз за час — повторы гашу, "
                                      f"Центр, найди причину: «{str(text)[:160]}»", now)
            print(f"telegram: повтор гашу ({len(seen)} за час): {str(text)[:120]}", flush=True)
        return True
    except Exception as e:  # noqa: BLE001 — защита от спама не должна мешать отправке
        print(f"dup guard error: {type(e).__name__}: {e}", flush=True)
        return False
