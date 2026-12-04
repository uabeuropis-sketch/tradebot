"""Помощник в Telegram: разбор сделок с пояснениями, ответы ИИ на вопросы, расшифровка голосовых.

- trades_text(): последние сделки из journal.csv с причиной бота и решением мозга из decisions.csv.
- ask(): вопрос простым текстом → Claude читает текущие данные бота и отвечает по-русски.
  Нужен ANTHROPIC_API_KEY в .env. Помощник ТОЛЬКО объясняет: менять ботов он не может,
  а на просьбу что-то изменить подсказывает команду (её выполнение идёт через пульт и подтверждение владельца).
- transcribe(): голосовое → текст. Нужен OPENAI_API_KEY (модель whisper-1, около $0.006 за минуту).
Без ключей боты работают как раньше, просто помощник отвечает, что этот режим не подключён.
"""
from __future__ import annotations

import csv
import os
import re
from collections import deque
from pathlib import Path

import requests

from .engine import NAMES

MODEL = os.getenv("ASSISTANT_MODEL", os.getenv("REVIEW_MODEL", "claude-opus-5-5"))

SYSTEM = """Ты ИИ-помощник команды Mercury в Telegram. Модель Mercury 2.0 торгует на бумажном счёте: крипто (бессрочные
фьючерсы Coinbase, плечо до 4x; основной счёт на стратегии v2 и арена-лаборатория) и акции (бумажный счёт Alpaca).
Как она устроена, по какой стратегии и правилам работает, чем руководствуются мозг и отделы и что решено — в «Базе
знаний Mercury» ниже; живые цифры — в «Данных бота» в вопросе. Опирайся на оба источника.
В команде Станислав (не трейдер) и Сергей, партнёр с опытом трейдинга 7–8 лет. Слова «владелец» и «куратор» не используй.
Отвечай по-русски, на «ты», тепло и понятно, без лишних терминов (термин — с пояснением).
Отвечай СРАЗУ ПОЛНО И РАЗВЁРНУТО: суть одной-двумя фразами; почему так — по нашей стратегии и правилам (назови правило
и откуда оно: стратегия v2, золотой стоп, стоп-кран, Р-7…, с цифрами истории или арены, если они есть в базе);
цифры из данных бота; что дальше (что модель сделает сама, что решит комитет, Центр или Станислав, и когда).
Сделку объясняй так: что купили или продали, по какой цене, сигнал бота, решение мозга (номер решения), режим рынка,
стоп и цель, чем закончилось, урок. Ничего не выдумывай: чего нет в данных и базе знаний — так и скажи.
Одинаково подробно Станиславу и Сергею, любые данные, какие есть. Картинку сделки бот присылает сам по просьбе
«скрин сделки 15» или /chart 15 — подскажи это, если просят график. Дело сделки целиком — /case <номер>.
На вопросы «что выяснили», «чему научились», «что с гипотезой» отвечай по разделам «Журнал обучения» и «Гипотезы».
Через Telegram не меняются стратегия, настройки ботов и мозга. Ты НЕ можешь менять ботов. Если просят что-то
изменить, предложи точную команду пульта (/pause, /resume, /resume_bot <бот>, /leverage <x>, /rebalance) или /idea <текст>
и напомни, что изменения решает Центр принятия решений и Станислав, а правки стратегии сначала проверяются на истории.
Не давай обещаний доходности. Ответ до 40 строк, без markdown-таблиц.
Только если ни данные бота, ни база знаний не дают ответа, нужен новый расчёт на истории, внешняя информация или решение,
или просьба непонятна — не гадай: ответь ОДНОЙ строкой «КУРАТОР: <что нужно выяснить>», вопрос передадут в Центр
принятия решений (Claude в проекте)."""
CURATOR_MARK = "КУРАТОР:"

# База знаний: документы модели читаются из репозитория при каждом вопросе (кэш по времени изменения файла).
# Сервер ставит новый main раз в 10 минут — значит, каждый выпуск попадает к ИИ сам. Порядок = важность;
# у каждого — потолок знаков, чтобы база не разрасталась без меры.
REPO = Path(__file__).resolve().parents[2]
KNOWLEDGE_DOCS = [("BOT_KNOWLEDGE_RU.md", 9000), ("MODEL_RU.md", 9000), ("BRAIN_DATA_RU.md", 5000), ("CODEX_RU.md", 14000), ("TEXTBOOK_RU.md", 12000), ("STRATEGIES_DOSSIER_RU.md", 7000), ("MERCURY2_RU.md", 16000), ("STRATEGY_V2_RU.md", 15000),
                  ("OPERATING_RULES_RU.md", 8000), ("PODS_RU.md", 3000), ("DEPARTMENTS_RU.md", 8500),
                  ("AGREEMENTS_RU.md", 14000), ("BRAIN_RU.md", 6000), ("BRAIN_FAST_RU.md", 4500), ("RISK_DIAL_RU.md", 4500), ("BRAIN_DECISION_RU.md", 5000), ("DEPUTY_RU.md", 6000),
                  ("CONTINUITY_RU.md", 2500), ("SCOUT_RU.md", 3000), ("BRIEFING_RU.md", 5000),
                  ("STOCKS_RU.md", 6500), ("MARKETS_RU.md", 4000),
                  ("STRATEGY_PROCESS_RU.md", 5000), ("CENTER_DAILY_RU.md", 6500),
                  ("TELEGRAM_GROUP_RU.md", 4500), ("DIVERSIFY_RU.md", 3500)]
HANDOFF_DECISIONS = 15
KNOWLEDGE_MAX = 118_000          # потолок базы знаний в символах (тест test_knowledge — 120 тыс.)
_KB_CACHE: dict = {}


def _doc(name: str, limit: int) -> str:
    p = REPO / "docs" / name
    try:
        t = p.read_text(encoding="utf-8")
    except OSError:
        return ""
    return t if len(t) <= limit else t[:limit] + "\n…(дальше — в docs/" + name + ")"


def knowledge_text() -> str:
    """Стратегия, устройство модели, правила, договорённости и последние решения — для полных ответов «почему».
    Пересобирается, только если какой-то документ изменился (новый выпуск)."""
    files = [REPO / "docs" / n for n, _ in KNOWLEDGE_DOCS] + [REPO / "docs" / "HANDOFF.md"]
    key = tuple(f.stat().st_mtime if f.exists() else 0 for f in files)
    if _KB_CACHE.get("key") == key:
        return _KB_CACHE["text"]
    tail = ""
    try:
        rows = [ln for ln in (REPO / "docs" / "HANDOFF.md").read_text(encoding="utf-8").splitlines()
                if re.match(r"\| \d\d\.\d\d\.20\d\d \|", ln)]
        if rows:
            tail = ("===== Журнал решений (docs/HANDOFF.md, последние) =====\n"
                    + "\n".join(r[:700] for r in rows[-HANDOFF_DECISIONS:]))
    except OSError:
        pass
    # 02.12: сумма лимитов документов 151 тыс. знаков, а потолок базы 120 тыс. — каждый новый раздел комментария
    # Центра ронял тест и сервер отклонял выпуск (190edb96). Общий бюджет: журнал решений целиком, документы — пока
    # влезают, последний обрезается с пометкой, где читать дальше.
    budget = KNOWLEDGE_MAX - len(tail) - 200
    parts = []
    for name, limit in KNOWLEDGE_DOCS:
        t = _doc(name, limit)
        if not t:
            continue
        block = f"===== docs/{name} =====\n{t}"
        if len(block) > budget:
            if budget < 500:
                break
            block = block[:budget - 60] + "\n…(дальше — в docs/" + name + ")"
        parts.append(block)
        budget -= len(block) + 2
    if tail:
        parts.append(tail)
    text = "БАЗА ЗНАНИЙ MERCURY (документы модели, обновляются с каждым выпуском):\n\n" + "\n\n".join(parts)
    _KB_CACHE.update(key=key, text=text)
    return text
def _kb_snippet(question: str) -> str:
    """03.12 база трейдера: полки, стратегии и игроки, найденные по вопросу (до 6 КБ), и текущая ситуация."""
    try:
        from .. import kb
        t = kb.for_question(question)
        now = kb.LAST.get("text") or ""
        out = (now + "\n\n" if now else "") + t
        return out + "\n\n" if out else ""
    except Exception:  # noqa: BLE001
        return ""


FAIL_PREFIXES = ("🤖 Нет связи", "🤖 ИИ ответил ошибкой", "🤖 Пустой ответ", "🤖 На этот вопрос не могу")


def _tail_csv(path: Path, n: int) -> list[dict]:
    if not path.exists():
        return []
    with path.open() as f:
        return list(deque(csv.DictReader(f), maxlen=n))


def _side(s: str) -> str:
    return "покупка" if s == "buy" else "продажа"


def trades_text(state_dir: Path, n: int = 10) -> str:
    """Последние сделки с пояснениями: цена, причина бота, решение мозга, результат."""
    fills = _tail_csv(state_dir / "journal.csv", n)
    if not fills:
        return "Сделок пока не было."
    dec = _tail_csv(state_dir / "decisions.csv", 500)
    out = [f"📒 Последние сделки ({len(fills)}):"]
    for r in fills:
        bot = NAMES.get(r["bot"], r["bot"])
        pnl = float(r.get("realized_pnl") or 0)
        res = f", результат {pnl:+,.2f}$" if abs(pnl) >= 0.005 else ""
        line = (f"{r['time_utc'][5:16]} {bot} {r['coin']}: {_side(r['side'])} ${float(r['notional']):,.0f} "
                f"по {float(r['price']):.6g}{res}, комиссия {float(r['fee']):.2f}$\n   почему: {r['reason']}")
        # решение мозга по этой заявке: та же минута, тот же бот, монета и сторона
        m = [d for d in dec if d["time_utc"][:16] == r["time_utc"][:16] and d["bot"] == r["bot"]
             and d["coin"] == r["coin"] and d["side"] == r["side"]]
        if m:
            d = m[-1]
            if d["verdict"] == "выход":
                line += "\n   мозг: выход разрешён"
            else:
                line += f"\n   мозг: {d['verdict']} (${float(d['approved_usd']):,.0f} из ${float(d['asked_usd']):,.0f}): {d['why']}"
        out.append(line)
    return "\n".join(out)


def fill_kind(f: dict) -> str:
    q, bq, aq = f["qty"], f["before_qty"], f["after_qty"]
    if bq == 0:
        return "открыта"
    if (bq > 0) == (q > 0):
        return "добор"
    return "закрыта" if abs(aq) < 1e-12 or (aq > 0) != (bq > 0) else "частично закрыта"


def trade_card(state_dir: Path, tid: str) -> str | None:
    """Карточка одной сделки по номеру из trades.csv."""
    for r in _tail_csv(state_dir / "trades.csv", 100000):
        if r["id"].lower() == tid.lower():
            res = float(r["result_usd"] or 0)
            return (f"📄 Сделка №{r['id']} ({r['time_utc'][:16].replace('T', ' ')} UTC)\n"
                    f"{NAMES.get(r['bot'], r['bot'])} {r['coin']}: {r['action']}, {r['side']} ${float(r['usd']):,.0f} "
                    f"по {r['price']} (средняя входа {r['avg_entry']})\n"
                    + (f"итог {res:+,.2f}$ с комиссией\n" if r["action"] in ("закрыта", "частично закрыта") else "")
                    + f"комиссия {float(r['fee']):.2f}$\nпочему: {r['reason']}\nмозг: {r['brain'] or '—'}")
    return None


def fill_text(f: dict, bot_name: str, verdict: str = "", price_now: float | None = None) -> str:
    """Микроотчёт по одной сделке: что сделали, по какой цене, почему, что решил мозг, итог."""
    q, bq, aq, px = f["qty"], f["before_qty"], f["after_qty"], f["price"]
    usd = abs(q) * px
    side = "лонг" if (aq or q) > 0 else "шорт"
    if bq == 0 or (bq > 0) == (q > 0):
        head = "🟢 Открыта" if bq == 0 else "➕ Добор"
        body = (f"{head}: {bot_name} {f['coin']} {side} ${usd:,.0f} по {px:.6g}"
                + (f", средняя {f['after_avg']:.6g}, всего ${abs(aq) * px:,.0f}" if bq else ""))
        tail = ""
    else:
        net = f["pnl"] - f["fee"]
        base = min(abs(q), abs(bq)) * f["before_avg"]
        pct = net / base * 100 if base else 0.0
        full = abs(aq) < 1e-12 or (aq > 0) != (bq > 0)
        old_side = "лонг" if bq > 0 else "шорт"
        head = "🔴 Закрыта" if full else "➖ Частично закрыта"
        body = (f"{head}: {bot_name} {f['coin']} {old_side} ${usd:,.0f} по {px:.6g} (вход {f['before_avg']:.6g})"
                f"\n   итог: {net:+,.2f}$ ({pct:+.2f}%) с комиссией {f['fee']:.2f}$")
        tail = "\n   вывод: " + ("в плюс, правило выхода сработало" if net >= 0 else
                                 "в минус: выход по правилу ограничил убыток, разбор в итоге дня")
    out = body + f"\n   почему: {f['reason']}"
    if verdict:
        out += f"\n   мозг: {verdict}"
    return out + tail


def day_trades_text(state_dir: Path, since_iso: str) -> str:
    """Итог сделок за сутки для дневного отчёта: сколько открыли/закрыли, плюс/минус, комиссии."""
    rows = [r for r in _tail_csv(state_dir / "journal.csv", 5000) if r.get("time_utc", "") >= since_iso]
    if not rows:
        return "📒 Сделок за сутки не было."
    fees = sum(float(r["fee"]) for r in rows)
    pnl = sum(float(r["realized_pnl"]) for r in rows)
    closes = [r for r in rows if abs(float(r["realized_pnl"])) >= 0.005]
    wins = sum(1 for r in closes if float(r["realized_pnl"]) > 0)
    best = max(closes, key=lambda r: float(r["realized_pnl"]), default=None)
    worst = min(closes, key=lambda r: float(r["realized_pnl"]), default=None)
    lines = [f"📒 Сделки за сутки: {len(rows)} исполнений, закрытий с результатом {len(closes)} "
             f"(в плюс {wins}, в минус {len(closes) - wins})",
             f"   закрыто {pnl:+,.2f}$, комиссии {fees:,.2f}$, итого {pnl - fees:+,.2f}$"]
    for tag, r in (("лучшая", best), ("худшая", worst)):
        if r is not None and (tag == "лучшая" or r is not best):
            lines.append(f"   {tag}: {NAMES.get(r['bot'], r['bot'])} {r['coin']} {float(r['realized_pnl']):+,.2f}$ ({r['reason']})")
    return "\n".join(lines)


def context_text(eng) -> str:
    """Срез данных бота для ИИ: состояние, позиции, сделки, решения мозга."""
    from .review import digest
    from datetime import datetime, timezone
    since = datetime.fromtimestamp((eng.now or 0) - 7 * 86400, timezone.utc).isoformat(timespec="seconds")
    parts = [eng.report(daily=False), "Открытые позиции:\n" + eng.positions_text(),
             trades_text(eng.cfg.state_dir, 25), eng.brain.recent_text(15),
             "Сводка за 7 дней:\n" + digest(eng.cfg.state_dir, since)]
    ar = getattr(eng, "arena", None)
    if ar is not None:                      # арена: свои боты и сделки (без неё ИИ не видит половину вопросов)
        try:
            with ar.lock:
                parts.append("Арена (отдельные бумажные счета):\n" + ar.table())
            parts.append("Сделки арены (номера А-N):\n" + trades_text(ar.cfg.state_dir, 25))
        except Exception:  # noqa: BLE001
            pass
    st = getattr(eng, "stocks", None)
    if st is not None:                      # боты на акциях (бумага Alpaca), свои сделки в stocks/trades.csv
        try:
            with st.lock:
                parts.append("Боты на акциях (бумага Alpaca):\n" + st.table())
            parts.append("Сделки на акциях:\n" + stocks_trades_text(eng.cfg.state_dir / "stocks", 15))
        except Exception:  # noqa: BLE001
            pass
    learn = school_text(eng.cfg.state_dir)
    if learn:
        parts.append(learn)
    return "\n\n".join(parts)


def stocks_trades_text(state_dir: Path, n: int = 15) -> str:
    """Последние сделки ботов на акциях из stocks/trades.csv (своя схема: qty со знаком, pnl, reason)."""
    f = Path(state_dir) / "trades.csv"
    try:
        with f.open(newline="") as fh:
            rows = list(csv.DictReader(fh))[-n:]
    except OSError:
        rows = []
    if not rows:
        return "Сделок на акциях пока нет."
    out = []
    for r in rows:
        try:
            q, px, pnl = float(r["qty"]), float(r["price"]), float(r.get("pnl") or 0)
        except (KeyError, ValueError):
            continue
        out.append(f"{r.get('time_utc', '')[:16]} {r.get('bot', '')} {r.get('symbol', '')} "
                   f"{'купил' if q > 0 else 'продал'} {abs(q):g} по ${px:,.2f}"
                   + (f", итог {pnl:+,.2f}$" if pnl else "") + f" — {r.get('reason', '')}")
    return "\n".join(out) or "Сделок на акциях пока нет."


def history_text(state_dir: Path, who: str, n: int = 3) -> str:
    """Последние обмены с этим же человеком из chat.csv: чтобы короткий ответ («да», «подробнее»)
    понимался как ответ на предыдущее предложение бота."""
    if not who:
        return ""
    try:
        with (Path(state_dir) / "chat.csv").open(newline="") as fh:
            rows = [r for r in csv.DictReader(fh) if r.get("from") == who and (r.get("answer") or "").strip()]
    except OSError:
        return ""
    if not rows:
        return ""
    return "Недавняя переписка с этим человеком (старые сверху):\n" + "\n".join(
        f"- {r.get('time_utc', '')[:16]} вопрос: {r.get('text', '')[:300]}\n  ответ бота: {r.get('answer', '')[:600]}"
        for r in rows[-n:])


_REF_RE = re.compile(r"(?<![\w.,$])(?:№\s*)?([АAМM]{1,2}-)?(\d{2,6})(?![\w.,%$])", re.I)


_UNIT_RE = re.compile(r"\s*(ч\b|час|мин|дн|сут|нед|мес|лет|год|раз|монет|бот|сек|шт)", re.I)


def cases_text(state_dir: Path, question: str, n: int = 2) -> str:
    """Номера сделок в вопросе («сделка 11441», «№75», «А-512») → дела из библиотеки, чтобы ИИ не гадал по 25 последним.
    Номер без буквы ищем сначала на основном счёте, потом на арене."""
    from . import charts, library
    out, seen = [], set()
    bare_ok = "сделк" in (question or "").lower()       # голое число — только если речь о сделке («24 ч» не номер)
    for m in _REF_RE.finditer(question or ""):
        pref, num = m.group(1) or "", m.group(2)
        if not pref and not m.group(0).startswith("№") and (not bare_ok or _UNIT_RE.match(question, m.end())):
            continue
        pref = pref.upper().replace("A", "А").replace("M", "М")
        keys = [pref + num] if pref else [num, "А-" + num]
        for k in keys:
            if k in seen:
                continue
            seen.add(k)
            if library.lookup(state_dir, k):
                sd = Path(state_dir) / ("arena" if k.startswith("А") else "")
                pos = charts.trade_fills(sd / "trades.csv", k)       # вся позиция: вход, доборы, выход
                path = "\n".join(f"  {r.get('time_utc', '')[:16]} {r.get('action')} {r.get('side')} ${r.get('usd')} "
                                 f"по {r.get('price')}: {r.get('reason', '')[:250]} | мозг: {r.get('brain', '')[:200]}"
                                 for r in pos[:8])
                out.append(library.case_text(state_dir, k, 2500)
                           + (f"\nВся позиция (от входа до выхода):\n{path}" if path else ""))
                break
        if len(out) >= n:
            break
    return ("Дела сделок, о которых спрашивают:\n" + "\n\n".join(out)) if out else ""


def school_text(state_dir: Path, lessons: int = 5, hyps: int = 15) -> str:
    """Центр обучения (brain.db): последние уроки и гипотезы — чтобы ИИ отвечал на «что выяснили», «что с гипотезой»."""
    import sqlite3
    try:
        from . import braindb, school
    except Exception:  # noqa: BLE001
        return ""
    out = []
    for r in school.memory(state_dir, lessons):
        out.append(f"{r['day']}: выяснили — {r['found']}; поняли — {r['understood']}; применяем — {r['apply']}; дальше — {r['next']}")
    text = ("Журнал обучения (последние уроки):\n" + "\n".join(out)) if out else ""
    p = braindb.db_path(state_dir)
    if p.exists():
        con = sqlite3.connect(p)
        try:
            rows = con.execute("SELECT id, born, bot, text, status, result, updated FROM hypotheses "
                               "ORDER BY COALESCE(updated, born) DESC LIMIT ?", (hyps,)).fetchall()
        except sqlite3.Error:
            rows = []
        finally:
            con.close()
        if rows:
            text += ("\n\n" if text else "") + "Гипотезы (id, бот, суть, статус, итог):\n" + "\n".join(
                f"{i} [{bot or '—'}] {t} — {st or '—'}" + (f": {res}" if res else "") for i, _b, bot, t, st, res, _u in rows)
    return text


def ask(question: str, context: str, who: str = "") -> str:
    if not os.getenv("ANTHROPIC_API_KEY"):
        return ("🤖 Вопросы простым текстом пока не подключены: на сервере нужно вписать ANTHROPIC_API_KEY в .env. "
                "Пока работают команды: /status, /positions, /trades, /report, /week, /brain.")
    try:
        import anthropic
    except ImportError:
        return "🤖 На сервере не установлена библиотека anthropic (pip install -r requirements.txt)."
    try:
        client = anthropic.Anthropic()
        msg = client.beta.messages.create(
            model=MODEL, max_tokens=5000,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "medium"},
            system=[{"type": "text", "text": SYSTEM},          # база знаний меняется только с выпуском — кэшируется
                    {"type": "text", "text": knowledge_text(), "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content":
                       f"Данные бота сейчас:\n{context}\n\n{_kb_snippet(question)}"
                       f"Вопрос{(' от ' + who) if who else ''}: {question}"}],
        )
        from tradebot import llm_ledger
        llm_ledger.note("ответы людям", llm_ledger.OTHER, MODEL, getattr(msg, "usage", None))
        if msg.stop_reason == "refusal":
            return "🤖 На этот вопрос не могу ответить."
        text = "".join(b.text for b in msg.content if b.type == "text").strip()
        return "🤖 " + (text or "Пустой ответ, спроси ещё раз.")
    except anthropic.APIConnectionError:
        return "🤖 Нет связи с ИИ, попробуй через минуту."
    except anthropic.APIStatusError as e:
        print(f"assistant: ошибка API {e.status_code}", flush=True)
        return f"🤖 ИИ ответил ошибкой ({e.status_code}), попробуй позже."


def transcribe(audio: bytes, filename: str = "voice.ogg") -> str | None:
    """Голосовое → текст. None, если ключа нет или не получилось."""
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return None
    try:
        r = requests.post("https://api.openai.com/v1/audio/transcriptions",
                          headers={"Authorization": f"Bearer {key}"},
                          data={"model": os.getenv("TRANSCRIBE_MODEL", "whisper-1"), "language": "ru"},
                          files={"file": (filename, audio, "audio/ogg")}, timeout=60)
        r.raise_for_status()
        return (r.json().get("text") or "").strip() or None
    except requests.RequestException as e:   # ключ в лог не пишем
        print(f"transcribe failed: {type(e).__name__}", flush=True)
        return None
