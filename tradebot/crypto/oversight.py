"""Надзор Центра принятия решений (просьба Станислава 01.12.2026).

Зачем. Центр (Claude) не может сидеть в процессе ботов, а раз в день — слишком редко: рынок каждый день разный.
Этот модуль — «диспетчер» на сервере: раз в 5 минут он дёшево (без ИИ) смотрит на оба счёта, основной и арену,
и раскладывает увиденное на три уровня:
  * норма — ничего не делаем, Центр не будим;
  * «наблюдать» (watch) — отклонение, которое Центр посмотрит на ближайшем ежечасном обходе;
  * «вызов» (call) — Центр нужен сейчас: в группу уходит «📞 Вызов Центра №N», а GitHub
    (.github/workflows/heartbeat.yml) пишет комментарий в линию связи, и это будит Claude за 5–15 минут.

Что ловим:
  1. серия убыточных сделок подряд у бота;
  2. позиция застряла: долго открыта и цена ушла против неё;
  3. все боты в одну сторону, а BTC за сутки идёт против этой стороны;
  4. мозг упирается в лимиты (много отказов «нет места» за час), дневной лимит убытка;
  5. пауза портфеля, автопауза мозга, сбой кода бота, нет свежих цен;
  6. проблемы дежурного (/health) и предупреждения риск-офиса (/risk).

Права мозга (сам, без ожидания Центра), docs/OVERSIGHT_RU.md:
  * арена: после COOLDOWN_STREAK убытков подряд новые входы бота на паузе COOLDOWN_H часов. Позиции и стопы
    работают как обычно, выходы не трогаем. Пропущенные входы мозг записывает виртуальными сделками —
    так через пару недель будет видно, помогает ли эта пауза (её право остаётся только если помогает);
  * основной портфель: с 01.12 то же правило работает вживую (заморозка Р-5 снята, «дай мозгу все права»);
    OVERSIGHT_COOLDOWN_MAIN=off вернёт режим «в тени» (только пишет, что сделал бы).
Всё остальное — вызов Центру. Центр сам правит арену, обучение и защиту; основной портфель — предложением Р-N.

Файлы: <state_dir>/oversight.json (текущая сводка, её же сторож кладёт в ветку heartbeat раз в 5 минут),
oversight_state.json (память: открытые вызовы, паузы, время открытия позиций), oversight.csv (журнал смен).
"""
from __future__ import annotations

import csv
import json
import os
import re
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path

EVERY_S = 300
REACT_S = 60                                            # 01.12: на событии (сделка, беда дозора) — каждую минуту
# пороги: (наблюдать, вызов); None — не бывает
STREAK = {"основной": (2, 3), "арена": (4, None)}
STUCK_H = {"основной": 12, "арена": 24}                 # позиция открыта дольше…
STUCK_MOVE = {"основной": 0.02, "арена": 0.04}          # …и цена ушла против неё больше этой доли
STUCK_CALL_H = 24                                        # основной: застряла на сутки — вызов
ONE_SIDE_SHARE, ONE_SIDE_MIN, ONE_SIDE_BTC = 0.8, 4, 0.02
LIMIT_HITS = 5                                           # разных заявок (бот×монета×сторона), упёршихся в лимит за час
LIMIT_WORDS = ("нет места", "перекос", "лимит на одну монету", "общий лимит", "размер одной сделки")
BTC_CRASH = float(os.getenv("OVERSIGHT_BTC_CRASH", "0.08"))    # 04.12: BTC за час ±8% — красный вызов
DD_CALL = float(os.getenv("OVERSIGHT_DD_CALL", "0.10"))         # 04.12: просадка от пика 10% — красный вызов
DAY_CALL = -0.02                                         # основной: −2% за день — вызов (бот сам встаёт на −3%)
CALL_REPEAT_H = 12                                       # та же беда в течение 12 ч — без нового звонка
COOLDOWN_STREAK = int(os.getenv("OVERSIGHT_COOLDOWN_STREAK", "5"))
COOLDOWN_H = float(os.getenv("OVERSIGHT_COOLDOWN_H", "4"))
STREAK_CALL_FRESH_H = float(os.getenv("OVERSIGHT_STREAK_CALL_FRESH_H", "2"))   # короткая серия без новых убытков дольше — наблюдение
STREAK_CALL_MIN_PCT = float(os.getenv("OVERSIGHT_STREAK_CALL_MIN_PCT", "0.001"))   # серия дешевле 0,1% счёта — наблюдение (№573)
# 01.12 (тень dca24: 9 шортов подряд в убыток на растущем рынке): если сторона бота против рынка за неделю дала не
# меньше SIDE_N закрытых сделок, в сумме минус и убыточных ≥ SIDE_LOSS_SHARE, мозг выключает эту сторону, пока рынок
# против неё (проверка раз в 5 мин, срок SIDE_BAN_H, продлевается). Только арена: на основном v2 и так не входит против рынка.
SIDE_N = int(os.getenv("OVERSIGHT_SIDE_N", "6"))
SIDE_LOSS_SHARE = 0.6
SIDE_DAYS = 7
SIDE_BAN_H = float(os.getenv("OVERSIGHT_SIDE_BAN_H", "12"))
# 01.12 (Станислав): на обучении весь депозит должен работать — простой тоже беда, а не норма
IDLE_H = {"основной": 12, "арена": 24}                     # бот без позиций и сделок дольше — простой
USE_MIN = {"основной": 0.30, "арена": 0.70}               # доля депозита в позициях ниже — недогрузка
# 01.12 (Станислав: «основной 13 часов молча не торговал — суть не в ответе бота, а в том, что так произошло»):
# тишина считается по КНИГЕ, какой бы ни была причина (паузы мозга, дневной стоп, старая версия на сервере).
SILENCE_H = {"основной": float(os.getenv("OVERSIGHT_SILENCE_H", "4")), "арена": 6.0}   # нет ни одного входа дольше
REJECT_SHARE, REJECT_MIN = 0.9, int(os.getenv("OVERSIGHT_REJECT_MIN", "8"))   # отказов мозга за час — доля и минимум
AUTOPAUSE_H = float(os.getenv("BRAIN_AUTOPAUSE_H", "12"))   # срок автопаузы мозга: потом снимается сама
# 05.12 аудитор (правило №8, sch_cta15 7/0 стоял на паузе Центра с 04.12 22:18 UTC): пауза Центра снималась только
# командой resume — Центр забывал, бот стоял. Теперь потолок CENTER_PAUSE_MAX_H (24 ч) или resume; новая версия кода
# паузу Центра НЕ снимает (критик 510: выкладки идут каждые 10 мин, «любая версия» ≠ исправление). На демо бот на
# паузе Центра и так торгует ×0,5 с тенью (pauses.center_half, PR 496). Срок и версия помнят причину паузы: смена
# причины у того же бота начинает отсчёт заново (pause_why).
TIMED_PAUSES = ("автопауза мозга",)
VERSION_PAUSES = ("сбой кода", "Центр:")        # ветка снятия: «сбой кода» — версия, «Центр:» — потолок
CENTER_PAUSE_MAX_H = float(os.getenv("CENTER_PAUSE_MAX_H", "24"))


def _deployed() -> str:
    """Версия кода, которую поставило самообновление (ops.MARK); нет файла — пусто (условие не срабатывает)."""
    try:
        from .ops import MARK
        return MARK.read_text().strip() if MARK.exists() else ""
    except Exception:  # noqa: BLE001 — нет версии — остаётся потолок 12 ч
        return ""


LAG_MIN = float(os.getenv("OVERSIGHT_DEPLOY_LAG_MIN", "45"))   # 04.12: проверка обновлений каждые 10 мин + тесты до 20 мин + запас


def deploy_lag(now: float, path: Path | None = None) -> list[tuple]:
    """Версия на сервере отстаёт от main дольше LAG_MIN минут или самообновление давно не проверяло main —
    вызов Центру (01.12: сервер 13 ч не ставил Mercury 2.0, а основной стоял с паузами прошлой версии)."""
    f = path or Path.home() / ".tradebot_update_state.json"
    try:
        d = json.loads(f.read_text())
    except (OSError, ValueError):
        return []
    out = []
    if now - d.get("checked", now) > 2 * LAG_MIN * 60:
        out.append(("call", "модель", f"самообновление не проверяло main {(now - d['checked']) / 60:.0f} мин "
                                      f"(таймер обновления стоит?)"))
    main, dep, ts = d.get("main", ""), d.get("deployed", ""), d.get("main_ts", 0)
    if main and main != dep and ts and now - ts > LAG_MIN * 60:
        out.append(("call", "модель", f"версия на сервере отстаёт от main {(now - ts) / 60:.0f} мин: стоит "
                                      f"{dep[:8] or '?'}, в main {main[:8]} (причина — latest/update_log.txt)"))
    return out


def _on(name: str, default: str) -> bool:
    return os.getenv(name, default).lower() not in ("off", "no", "0", "false")


def _ts(s: str) -> float:
    try:
        return datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _tail(path: Path, n: int = 4000) -> list[dict]:
    try:
        with path.open(newline="") as fh:
            return list(deque(csv.DictReader(fh), maxlen=n))
    except OSError:
        return []


def _key(text: str) -> str:
    """Ключ без чисел: та же беда с новыми цифрами — не новая беда.
    03.12 (вызовы №238–247: простой депозита звонил каждые 3 мин): список причин отказов и «мозг снял директивы»
    меняются каждую минуту — это подробности той же беды, в ключ они не входят."""
    text = re.split(r"\. (?:Отказы за|Главные причины отказов|Мозг снял)| — причины: ", text)[0]   # №653/№655: порядок причин — подробность
    # 05.12 (вызовы №650 → №651): «чаще всего «шок у BTC: SOL — …»» — пример причины меняется с монетой, и та же беда
    # звонила новым номером. В ключ идёт только КЛАСС главной причины (reason_class), пример — подробность.
    m = re.search(r"чаще всего «", text)
    if m:
        text = text[:m.end()] + re.split(r"[:»]", text[m.end():], maxsplit=1)[0].strip() + "»"
    return re.sub(r"[\d.,%+−$-]+", "N", text)


# ---------- три уровня тревог (04.12, решение Станислава) ----------
# «Приходит только срочная тревога — деньги, убытки, риски, стопы, обвал; остальное — в папку для чекапа, Центр
# разбирает её каждые 30 минут.» Уровни (docs/OVERSIGHT_RU.md):
#   КРАСНЫЙ — вызов сразу: дневной лимит, просадка от пика, позиция без стопа, дорогая сделка или бот за сутки,
#             обвал BTC, сервер/служба/торговля стоит (тишина книги), бот остановлен, свежая серия убытков,
#             портфель против рынка.
#   ОРАНЖЕВЫЙ — вызов, если держится ORANGE_RUN проверок подряд или появляется ORANGE_N раз за ORANGE_S:
#             ошибки биржи и заявок, сверка, нет свежих цен, отставание версии, застрявшая позиция,
#             все в одну сторону, пробой коридора, бот на паузе, −2% за день; простой депозита — если ниже плана дня (UTIL_PLAN) дольше UTIL_PLAN_H.
#   ТИХО — строка в checkup_inbox.csv (ветка reports, latest/), Центр разбирает на чекапе; если вспыхивает
#             ESCALATE_N раз за ESCALATE_S — становится вызовом с пометкой ⏫.
RED_RE = re.compile(
    r"исчерпан дневной лимит|дневн\S* лимит убытка|портфель на паузе|от пика|без стоп|стоила|потерял|обвал|"
    r"BTC [^.]{0,30}за час|сервер не|служба|не отвечает|завис|упал|бот остановлен|торговля стоит|тишина|"
    r"убыточных сделок подряд|против рынка|против него|против нас", re.I)
ORANGE_RE = re.compile(
    r"ошибк|отклон|биржа|ордер|сверка не сходится|нет свежих цен|устарел|отстаёт|самообновление|застрял|"
    r"одну сторону|пробой коридора|на паузе|за день|депозит простаивает", re.I)
QUIET_PREFIX = ("чекап:", "очередь тревог:", "разбор причин:", "мозг отклонил", "простой:")
ORANGE_RUN = int(os.getenv("OVERSIGHT_ORANGE_RUN", "3"))
ORANGE_N = int(os.getenv("OVERSIGHT_ORANGE_N", "5"))
ORANGE_S = float(os.getenv("OVERSIGHT_ORANGE_S", "1800"))
ESCALATE_N = int(os.getenv("OVERSIGHT_ESCALATE_N", "20"))
ESCALATE_S = float(os.getenv("OVERSIGHT_ESCALATE_S", "1800"))
INBOX = "checkup_inbox.csv"


def severity(text: str) -> str:
    """'red' / 'orange' / 'quiet' по тексту пункта надзора."""
    t = text.split("дозор: ", 1)[-1] if text.startswith("дозор: ") else text
    if t.startswith(QUIET_PREFIX):
        return "quiet"
    if t.startswith("🚀 сторож запуска"):          # 04.12: первый час после запуска модели — любое отклонение будит Центра
        return "red"
    if t.startswith("контролёр:"):                 # 05.12 контролёр модели: служба режет стратегию / минимум фондов ✗
        return "red"
    if RED_RE.search(t):
        return "red"
    if ORANGE_RE.search(t):
        return "orange"
    return "quiet"


def urgent(text: str) -> bool:
    """Срочно (красный или оранжевый) — то, что касается денег, риска и того, что торговля встала."""
    return severity(text) != "quiet"


def _util_below_plan(text: str) -> bool:
    """Простой депозита: «в работе N%» ниже плана дня UTIL_PLAN (по умолчанию — норма UTIL_MIN)."""
    m = re.search(r"в работе (\d+(?:[.,]\d+)?)%", text)
    if not m:
        return True
    plan = float(os.getenv("UTIL_PLAN", os.getenv("UTIL_MIN", "0.5")))
    return float(m.group(1).replace(",", ".")) / 100 < plan


def idle_lawful(text: str) -> bool:
    """05.12 (вызов №656, правка аудитора): «депозит простаивает» не зовёт, только если ≥67% отказов за час держат
    БАЗОВЫЕ ЗАКОНЫ (уровень LAW реестра owners.HARD_GATES: стоп, ≤1%, −3%, −20%, 50%, плечо). Стопоры и мандаты
    («шок у BTC», «кошелёк не дублирует ядро», «нет места», сторона) — не законы: простой из-за них и есть недогрузка
    модели, вызов остаётся (их цену в $ меряет и контролёр срезов служб)."""
    tail = text.split("Отказы за час:", 1)[1] if "Отказы за час:" in text else ""
    parts = []
    for p in (x.strip() for x in tail.split(". Мозг снял")[0].split(";") if x.strip()):
        w, _, k = p.rpartition(" ×")
        w = w.split(": ", 1)[1] if ": " in w else w            # «бот: причина» → причина
        parts.append((w, int(k)) if k.isdigit() else (p, 1))
    if not parts:
        return False
    from .owners import HARD_GATES, LAW
    laws = tuple(g for g, (lvl, _, _) in HARD_GATES.items() if lvl == LAW and "{" not in g and g.strip())
    loud = sum(k for w, k in parts if not any(w.startswith(g) for g in laws))
    return loud < REJECT_LOUD_SHARE * sum(k for _, k in parts)


# ---------- проверки (чистые функции, тестируются по отдельности) ----------
STARVE_H = float(os.getenv("OVERSIGHT_STARVE_H", "3"))
STARVE_MIN = 3
# 05.12 (вызов №647): причины со своим сроком не застревают — право мозга bot_off живёт до rights.until и само
# снимается (автооткат); вызов по ним висел открытым до конца срока, хотя Центр уже проверил (Е1 красный).
DATED = ("мозг выключил бота",)
ESCALATE_H = float(os.getenv("OVERSIGHT_ESCALATE_H", "6"))   # законный отказ дольше — вызов (методичка тревог)


def starve_level(why: str) -> str:
    """04.12 №570: бот без входов из-за «нет капитала» (распределитель дал рукаву 0) — не сбой, тихо.
    04.12 №438/№571: «закон С-5: ожидание отрицательное» — закон держит убыточную стратегию, как задумано; снимает её
    конвейер на комитете, Центру звонить не о чем — тихо. Иначе вызов."""
    # 04.12 №572: «N убытков подряд — мозг перекрыл входы» — закон П-4 сработал как задумано, тоже тихо.
    # 04.12 №607/№609 (чекап 05:30 NY): мандат стороны или режима — «рукав открывает только шорт», «не для режима»,
    # «книга режимов» — отказ по устройству, а не сбой; вызов висел 3+ ч без действия. Тихо в папку чекапа.
    # 04.12 №623/№627: «встречную позицию не открываю» — закон Д-66 (лонг и шорт по одной монете не держим), бот
    # капитуляционного лонга в падении упирается в шорт ядра по устройству; вызов дважды без действия. Тихо.
    # №630: «нет места для риска» уже был в REJECT_QUIET (вызов «мозг отклонил N из N»), но не здесь — два списка
    # одного смысла расходились. Теперь простой бота проверяется по обоим, список один по смыслу.
    # №642: «нога нейтральной пары $0 < $200» (край — гэп-стресс уровня C, риск-офис) — закон из реестра owners.HARD_GATES,
    # а надзор его не знал: списки законных отказов вели руками в двух местах. Теперь законы и мандаты реестра входят сами.
    return "watch" if any(q in why for q in quiet_reasons()) else "call"


# Законный жёсткий отказ, который всё же зовёт Центра при простое 3 ч: за ним может стоять сбой, а не закон, или закон,
# чью правоту Центр проверяет (свод «закон …» и «против рынка» — тихие только поимённо в BY_DESIGN, напр. С-5).
CALL_ANYWAY = ("нельзя поставить стоп", "счёт ≤ 0", "портфель на паузе", "дневной лимит убытка",
               "закон ", "против рынка", "добор против рынка")


def quiet_reasons() -> tuple:
    """ОДИН список законных отказов надзора — для простоя бота И для «мозг отклонил N из N» (№643: второй вызов
    проверял только REJECT_QUIET и звал Центра по «кошелёк не дублирует ядро», «шок у BTC», «учебный кошелёк»)."""
    return BY_DESIGN + REJECT_QUIET + MANDATE_KEYS + _owner_quiet()


# Короткие ключи мандатов распределителя, как они приходят в сводку «мозг отклонил N из N» (начало причины до «:»):
# «шок у BTC» — книга режимов (regime_book.grid_shock, VAR_GATES rb), «учебный кошелёк» — мандат рукава кошелька
# (сторона, режим, снят конвейером: toolkit), всё это решения распределителя, а не сбой.
MANDATE_KEYS = ("шок у BTC", "учебный кошелёк")


def _owner_quiet() -> tuple:
    """Начала причин жёстких отказов уровня «закон» и «мандат» из реестра owners.HARD_GATES (один источник);
    уровень «данные» (сбой цен, заявки) — всегда вызов."""
    from .owners import HARD_GATES, LAW, MANDATE
    return tuple(k for k, (lvl, _, _) in HARD_GATES.items()
                 if lvl in (LAW, MANDATE) and "{" not in k and k.strip() and k not in CALL_ANYWAY)


# Отказы ПО УСТРОЙСТВУ (закон или распределитель работают как задумано) — один список для простоя бота и для
# «мозг отклонил N из N». Новый законный отказ, который зовёт Центра без действия, — строка здесь (сторож test_starve).
BY_DESIGN = ("нет капитала", "без доли", "кошелёк на паузе", "закон С-5", "убытков подряд",
             "открывает только", "не для режима", "книга режимов", "встречную позицию не открываю",
             "мозг выключил бота")   # №629: право мозга bot_off со сроком (rights.py), выходы и стопы работают
REJECT_QUIET = ("нет места", "книга режимов", "учебный рукав без доли", "у бота нет капитала")


def reject_level(rej: str, lvl: str) -> str:
    """04.12 №576/№611: «мозг отклонил N из N» — если ВСЕ главные причины по устройству (полный риск-бюджет, книга режимов
    не включает семью в этом режиме, распределитель не дал рукаву доли), отказы законны — наблюдение, а не вызов Центра.
    Хоть одна другая причина (законы, директивы, данные) — прежний уровень."""
    tail = rej.split("причины:", 1)[1] if "причины:" in rej else ""
    parts = []
    for p in (x.strip() for x in tail.split(", ") if x.strip()):
        w, _, k = p.rpartition(" ×")
        parts.append((w, int(k)) if w and k.isdigit() else (p, 1))
    if parts and all(starve_level(w) == "watch" for w, _ in parts):     # одна мерка с простоем бота (№643)
        return "watch"
    # 05.12 (вызовы №653, №655): «26 из 26 — шок у BTC ×16, кошелёк не дублирует ядро ×9, против рынка ×1» звал Центра
    # из-за ОДНОГО отказа меньшинства. Вызов — если не-законные причины держат хотя бы REJECT_LOUD_SHARE отказов.
    loud = sum(k for w, k in parts if starve_level(w) != "watch")
    if parts and loud < REJECT_LOUD_SHARE * sum(k for _, k in parts):
        return "watch"
    return lvl


REJECT_LOUD_SHARE = float(os.getenv("OVERSIGHT_REJECT_LOUD_SHARE", "0.33"))


def starved(path: Path, now: float, hours: float) -> dict:
    """Боты основного, у которых за последние hours часов ≥STARVE_MIN заявок на вход и ни одной одобренной:
    {бот: (число отказов, самая частая причина)}."""
    from collections import Counter
    asked, ok, why = Counter(), Counter(), {}
    try:
        with Path(path).open(newline="") as fh:
            for r in csv.DictReader(fh):
                t = _ts(r.get("time_utc") or "")
                if not t or t < now - hours * 3600 or t > now:
                    continue
                v, bot = r.get("verdict", ""), r.get("bot", "")
                if v == "выход":
                    continue
                asked[bot] += 1
                if v in ("одобрено", "урезано"):
                    ok[bot] += 1
                else:
                    why.setdefault(bot, Counter())[(r.get("why") or "")[:80]] += 1
    except OSError:
        return {}
    return {b: (n, top_reason(why[b])) for b, n in asked.items()
            if n >= STARVE_MIN and not ok[b] and b in why}


def reason_class(why: str) -> str:
    """Класс причины отказа — текст до первого двоеточия: «шок у BTC: SOL — ход 5.7…» и «шок у BTC: XRP …» — один класс."""
    return (why or "").split(":", 1)[0].strip()


def top_reason(c) -> str:
    """05.12 (вызов №649): «чаще всего» — по КЛАССУ причины, а не по полному тексту. Отказ «шок у BTC: <монета> — ход N»
    дробился по монетам (×1040 в сумме, ≤7 на текст), а постоянный текст «пауза после серии убытков» (×24) выходил
    в главные — и надзор судил простой по меньшинству. Возвращает самый частый полный текст внутри главного класса."""
    from collections import Counter
    cls: Counter = Counter()
    for w, n in c.items():
        cls[reason_class(w)] += n
    best = cls.most_common(1)[0][0]
    return max((w for w in c if reason_class(w) == best), key=lambda w: c[w])


def loss_streaks(rows: list[dict], since: dict | None = None) -> dict[str, tuple[int, float, str]]:
    """Серия убытков подряд у каждого бота по закрытым сделкам: бот → (сколько, сумма $, время последней).
    since: бот → время, раньше которого сделки не считаем (после паузы мозга серия начинается заново)."""
    since = since or {}
    by_bot: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("action") == "закрыта":
            by_bot.setdefault(r["bot"], []).append(r)
    out = {}
    for bot, rs in by_bot.items():
        n, s, last = 0, 0.0, ""
        for r in reversed(rs):
            if _ts(r["time_utc"]) <= since.get(bot, 0):
                break
            try:
                res = float(r["result_usd"] or 0)
            except ValueError:
                break
            if res >= 0:
                break
            n += 1
            s += res
            last = last or r["time_utc"]
        if n:
            out[bot] = (n, round(s, 2), last)
    return out


def late_opens(rows: list[dict], bot: str, lim: int, since: float = 0.0) -> int:
    """Сколько новых входов бот открыл ПОСЛЕ lim-го убытка текущей серии (должно быть 0: мозг перекрывает сразу)."""
    closes = [r for r in rows if r.get("bot") == bot and r.get("action") == "закрыта" and _ts(r["time_utc"]) > since]
    streak = []
    for r in reversed(closes):
        try:
            if float(r["result_usd"] or 0) >= 0:
                break
        except ValueError:
            break
        streak.append(r)
    if len(streak) < lim:
        return 0
    t_lim = _ts(streak[::-1][lim - 1]["time_utc"])
    return sum(1 for r in rows if r.get("bot") == bot and r.get("action") == "открыта" and _ts(r["time_utc"]) > t_lim)


def open_times(rows: list[dict]) -> dict[tuple[str, str], float]:
    """Когда открыта текущая позиция бота по монете (последняя строка «открыта» в trades.csv)."""
    out = {}
    for r in rows:
        if r.get("action") == "открыта":
            out[(r["bot"], r["coin"])] = _ts(r["time_utc"])
    return out


def btc_24h(eng) -> float | None:
    h = eng.hist.get("BTC") or []
    px = eng.prices.get("BTC") or (h[-1].close if h else None)
    if len(h) < 25 or not px:
        return None
    base = h[-25].close
    return px / base - 1 if base else None


class Oversight:
    def __init__(self, state_dir: Path, send=None):
        self.state_dir = Path(state_dir)
        self.send = send or (lambda text: None)
        self.last = 0.0
        self.report: dict = {}
        f = self.state_dir / "oversight_state.json"
        try:
            self.mem = json.loads(f.read_text())
        except (OSError, ValueError):
            self.mem = {}
        self.mem.setdefault("open", {})            # ключ → {"level", "text", "since", "call"}
        self.mem.setdefault("call_no", 0)
        self.mem.setdefault("calls", [])
        self.mem.setdefault("cooldown", {})        # "книга|бот" → до какого времени (эпоха)
        self.mem.setdefault("streak_from", {})     # "книга|бот" → с какого времени считать серию
        self.mem.setdefault("actions", [])         # что мозг сделал сам (и что сделал бы в тени)
        self.mem.setdefault("seen", {})            # "книга|бот|монета|знак" → когда впервые увидели позицию
        self.mem.setdefault("active", {})          # "книга|бот" → когда бот последний раз был в рынке или торговал

    # ---------- главный проход ----------
    def tick(self, books: list[tuple], now: float, every: float = EVERY_S, extra: list[tuple] | None = None) -> str | None:
        """books: [(движок, "основной"), (арена, "арена")]. extra: [(уровень, книга, текст)] от дежурного/риск-офиса.
        Возвращает текст для Telegram (новые вызовы и действия мозга) или None."""
        if now - self.last < every:
            return None
        self.last = now
        items: list[dict] = []
        books_out = {}
        acts: list[str] = []
        for eng, book in books:
            if eng is None:
                continue
            with eng.lock:
                its, summ, a = self._check(eng, book, now)
            items += its
            books_out[book] = summ
            acts += a
        for level, book, text in extra or []:
            items.append({"level": level, "book": book, "text": text})
        msg = self._update(items, books_out, now, acts)
        return msg

    def _check(self, eng, book: str, now: float) -> tuple[list[dict], dict, list[str]]:
        sd = Path(eng.cfg.state_dir)
        rows = _tail(sd / "trades.csv")
        names = getattr(eng, "arena_names", None)
        nm = lambda b: getattr(eng, "names", {}).get(b, b)   # noqa: E731
        items: list[dict] = []
        acts: list[str] = []
        w_lvl, c_lvl = STREAK[book]

        def add(level, text):
            items.append({"level": level, "book": book, "text": f"{book}: {text}"})

        # 1. серии убытков
        since = {k.split("|", 1)[1]: v for k, v in self.mem["streak_from"].items() if k.startswith(book + "|")}
        if book == "основной":                 # Mercury 2.0: убытки v1 не продолжают серию v2 (epoch.py)
            from . import epoch
            e0 = epoch.main_since()
            since = {b: max(v, e0) for b, v in since.items()}
            since.update({b: e0 for b in {r.get("bot") for r in rows} if b and b not in since})
        # 01.12 (вызов №26): закрытия старых позиций во время паузы — хвост прошлой серии. Когда пауза кончилась,
        # новая серия считается с её конца, иначе бот сразу снова на паузе, а его первые входы — «опоздала защита».
        for k, v in self.mem["cooldown"].items():
            if k.startswith(book + "|") and v <= now:
                b = k.split("|", 1)[1]
                since[b] = max(since.get(b, 0.0), v)
        streaks = loss_streaks(rows, since)
        long_ones = []
        for bot, (n, s, last) in sorted(streaks.items(), key=lambda kv: -kv[1][0]):
            if names is not None and bot not in names and bot not in eng.account.sleeves:
                continue
            # 04.12 (вызов №378 висел 11 ч, №463 — 6 ч): серия без новых убытков дольше STREAK_CALL_FRESH_H — наблюдение.
            # Длинная серия тоже: пауза мозга уже стоит (ниже, _cooldown), новых убытков нет — звонить не о чем.
            stale = now - (_ts(last) or now) > STREAK_CALL_FRESH_H * 3600
            # 04.12 (вызов №573: «3 убытка подряд, убыток $0» сразу после сброса): серия на копейках — наблюдение;
            # вызов — когда серия стоит хотя бы STREAK_CALL_MIN_PCT счёта (0,1%).
            try:
                eq_ = float(eng.account.equity(eng.prices or {}))
            except Exception:  # noqa: BLE001
                eq_ = 0.0
            tiny = eq_ > 0 and -s < STREAK_CALL_MIN_PCT * eq_
            if c_lvl and n >= c_lvl and not stale and not tiny:
                add("call", f"«{nm(bot)}» {n} убыточных сделок подряд (убыток ${-s:,.0f})")
            elif n >= w_lvl:
                long_ones.append(f"{nm(bot)} ×{n}")
            if n >= COOLDOWN_STREAK:
                late = late_opens(rows, bot, COOLDOWN_STREAK, since.get(bot, 0))
                acts += self._cooldown(eng, book, bot, n, s, now, _ts(last), late)
        if book != "основной" and _on("OVERSIGHT_SIDE_BAN", "on"):
            acts += self._side_ban(eng, book, rows, now)
        if long_ones:
            add("watch", f"серии убытков подряд: {', '.join(long_ones[:8])}" + (" и др." if len(long_ones) > 8 else ""))

        # 2. застрявшие позиции, 3. перекос против рынка
        opened = open_times(rows)
        prices = eng.prices
        pos_out, stuck = [], []
        n_long = n_short = 0
        upnl_long = upnl_short = 0.0
        seen_now = {}
        for bot, sl in eng.account.sleeves.items():
            for c, p in sl.positions.items():
                if not p.qty or c not in prices or not p.avg:
                    continue
                sign = 1 if p.qty > 0 else -1
                k = f"{book}|{bot}|{c}|{sign}"
                t_open = opened.get((bot, c)) or self.mem["seen"].get(k) or now
                seen_now[k] = self.mem["seen"].get(k, t_open)
                age_h = max(0.0, (now - t_open) / 3600)
                move = sign * (prices[c] / p.avg - 1)
                upnl = p.qty * (prices[c] - p.avg)
                if sign > 0:
                    n_long += 1
                    upnl_long += upnl
                else:
                    n_short += 1
                    upnl_short += upnl
                pos_out.append({"bot": bot, "coin": c, "side": "лонг" if sign > 0 else "шорт",
                                "usd": round(abs(p.qty) * prices[c]), "move_pct": round(move * 100, 2),
                                "age_h": round(age_h, 1), "upnl": round(upnl, 2)})
                if age_h >= STUCK_H[book] and move <= -STUCK_MOVE[book]:
                    stuck.append((age_h, move, bot, c, sign))
        self.mem["seen"] = {k: v for k, v in self.mem["seen"].items() if not k.startswith(book + "|")} | seen_now
        for age_h, move, bot, c, sign in sorted(stuck, key=lambda x: x[1])[:6 if book == "основной" else 1]:
            side = "лонг" if sign > 0 else "шорт"
            if book == "основной":
                add("call" if age_h >= STUCK_CALL_H else "watch",
                    f"«{nm(bot)}» {c} {side} застрял: {age_h:.0f} ч, цена против позиции {move:+.1%}")
        if book != "основной" and stuck:
            worst = min(stuck, key=lambda x: x[1])
            add("watch", f"{len(stuck)} позиций застряли (≥{STUCK_H[book]} ч, против ≥{STUCK_MOVE[book]:.0%}), "
                         f"хуже всех {nm(worst[2])} {worst[3]} {worst[1]:+.1%} за {worst[0]:.0f} ч")
        b24 = btc_24h(eng)
        tot = n_long + n_short
        if tot >= ONE_SIDE_MIN and b24 is not None:
            for side, n, sgn, up in (("лонг", n_long, 1, upnl_long), ("шорт", n_short, -1, upnl_short)):
                if n / tot >= ONE_SIDE_SHARE and sgn * b24 <= -ONE_SIDE_BTC and up < 0:
                    add("call" if book == "основной" else "watch",
                        f"{n} из {tot} позиций — {side}, а BTC за сутки {b24:+.1%}: идём против рынка, "
                        f"по ним ${up:+,.0f}")

        # 4. мозг упирается в лимиты
        hits: dict[str, int] = {}
        uniq = set()           # одна и та же заявка, повторённая каждую минуту, считается один раз
        for r in getattr(eng.brain, "recent", []):
            if r[6] in ("урезано", "отклонено") and _ts(r[0]) >= (eng.now or now) - 3600:
                why = r[7]
                if why.startswith("дневной лимит"):
                    hits["дневной лимит"] = hits.get("дневной лимит", 0) + 1
                for wd in LIMIT_WORDS:
                    if wd in why and (r[1], r[2], r[3], wd) not in uniq:
                        uniq.add((r[1], r[2], r[3], wd))
                        hits[wd] = hits.get(wd, 0) + 1
                        break
        if hits.get("дневной лимит"):
            add("call" if book == "основной" else "watch", "мозг не пускает новые входы: исчерпан дневной лимит убытка")
        lim = {k: v for k, v in hits.items() if k != "дневной лимит" and v >= LIMIT_HITS}
        if lim:
            add("watch", "мозг упирается в лимиты за час: " + ", ".join(f"{k} ×{v}" for k, v in lim.items()))

        # 5. паузы, сбои, свежесть цен, день
        if eng.paused:
            add("call" if book == "основной" else "watch", f"портфель на паузе: {eng.paused}")
        for bot, why in eng.bot_paused.items():
            if why.startswith("автопауза мозга") or why.startswith("сбой кода"):
                add("call" if book == "основной" else "watch", f"«{nm(bot)}» на паузе: {why}")
            elif book == "основной":
                add("watch", f"«{nm(bot)}» на паузе: {why}")
        if eng.stale and book == "основной":
            add("call", "нет свежих цен, новые входы остановлены")
        eq = eng.account.equity(prices) if prices else 0.0
        # у арены число ботов меняется (совет добавляет копии), её «начало дня» не сравнимо — день только у основного
        day = eq / eng.day_start_equity - 1 if eng.day_start_equity and book == "основной" else 0.0
        if book == "основной" and prices and day <= DAY_CALL:
            add("call", f"счёт за день {day:+.1%} (наш дневной лимит −3%)")
        # 04.12 красные датчики: обвал BTC за час и просадка счёта от пика (демо — порог 10%, до паузы −20%)
        if book == "основной" and prices:
            hb = list((getattr(eng, "hist", None) or {}).get("BTC") or [])
            pb = prices.get("BTC")
            if hb and pb and hb[-1].open > 0:
                mv = pb / hb[-1].open - 1
                if abs(mv) >= BTC_CRASH:
                    add("call", f"обвал: BTC за час {mv:+.1%} (порог ±{BTC_CRASH:.0%})")
            pk = getattr(eng, "peak", 0) or 0
            if pk > 0 and eq > 0 and eq / pk - 1 <= -DD_CALL:
                add("call", f"просадка от пика {eq / pk - 1:+.1%} (порог −{DD_CALL:.0%}, пауза счёта на −20%)")
        cds = {k.split("|", 1)[1]: v for k, v in self.mem["cooldown"].items() if k.startswith(book + "|") and v > now}

        # 6. простой: депозит не работает, боты молчат (01.12, Станислав: на обучении работать должен весь депозит)
        gross = sum(abs(x["usd"]) for x in pos_out)
        use = gross / eq if eq > 0 else 0.0
        idle = self._idle(eng, book, rows, now, cds, names)
        resting = bool(eng.paused) or (book == "основной" and len(cds) >= max(1, len(eng.account.sleeves)))
        if not resting and prices:
            if idle:
                lvl = "call" if book == "основной" else "watch"
                add(lvl, f"простой: {len(idle)} ботов без сделок дольше {IDLE_H[book]} ч — "
                         + ", ".join(f"{nm(b)} {h:.0f} ч" for b, h in idle[:8]) + (" и др." if len(idle) > 8 else ""))
            if use < USE_MIN[book]:
                add("watch", f"депозит работает на {use:.0%} (норма на обучении ≥{USE_MIN[book]:.0%}): "
                             f"в позициях ${gross:,.0f} из ${eq:,.0f}")
        # 7. тишина книги, отказы мозга, сроки пауз (01.12): тревога идёт мозгу и Центру, не в группу
        acts += self._pause_terms(eng, book, now, cds)
        sil, rej = self._silence(eng, book, now, cds, nm)
        lvl = "call" if book == "основной" else "watch"
        if rej:
            # 04.12 (вызов №576: 28 из 28, «нет места для риска ×21»): главная причина — полный риск-бюджет,
            # отказы законны, капитал уже в работе по риску — наблюдение
            add(reject_level(rej, lvl), rej)
        if sil and prices:
            add(lvl, sil)
        # 8. все заявки бота отклоняются (01.12 вечер: основной 13 ч без входов — пауза мозга от убытков v1 считалась
        # «отдыхом», а не простоем, и тревоги не было). Причина любая — пауза, данные, ошибка: если бот просит войти,
        # а мозг 3 ч подряд не пускает ни одной заявки, это инцидент для Центра, а не норма.
        if book == "основной":
            for bot, (n_ask, why) in starved(Path(eng.cfg.state_dir) / "decisions.csv", now, STARVE_H).items():
                # 04.12 №570: «у бота нет капитала» — это решение распределителя (кошелёк дал рукаву 0), а не сбой:
                # тихо в папку чекапа, без вызова Центра.
                add(starve_level(why), f"простой: «{nm(bot)}» {STARVE_H:g} ч не получил ни одного входа — отклонено {n_ask} "
                            f"заявок, чаще всего «{why}». Проверить, верна ли причина.")
            # 05.12 методичка тревог (docs/ALERTS_TRIAGE_RU.md, Станислав: «аккуратно, законный отказ тоже может застрять»):
            # законный отказ тих 3 ч, но если держит бота ESCALATE_H часов подряд — вызов: закон мог застрять или
            # ошибиться (кошелёк всегда отказывает, мандат не снимается сменой режима).
            dpath = Path(eng.cfg.state_dir) / "decisions.csv"
            early = starved(dpath, now - (ESCALATE_H - STARVE_H) * 3600, STARVE_H)     # простой был и в начале окна
            for bot, (n_ask, why) in starved(dpath, now, ESCALATE_H).items():
                if bot in early and starve_level(why) == "watch" and not why.startswith(DATED):
                    add("call", f"застрял законный отказ: «{nm(bot)}» {ESCALATE_H:g} ч без входов — отклонено {n_ask} "
                                f"заявок, чаще всего «{why}». Проверить, не застрял ли сам закон или мандат.")
        summ = {"equity": round(eq, 2), "day_pct": round(day * 100, 2), "n_long": n_long, "n_short": n_short,
                "btc_24h_pct": round(b24 * 100, 2) if b24 is not None else None,
                "paused": eng.paused, "bots_paused": dict(eng.bot_paused),
                "cooldown": {b: _iso(v) for b, v in cds.items()},
                "worst_positions": sorted(pos_out, key=lambda x: x["move_pct"])[:8],
                "streaks": {b: v[0] for b, v in streaks.items() if v[0] >= 2},
                "deposit_use_pct": round(use * 100, 1), "idle_bots": {b: round(h, 1) for b, h in idle},
                "pauses": dict(getattr(eng, "pause_info", {}) or {}),
                "last_entry_utc": _iso(self.mem["last_entry"][book]) if self.mem["last_entry"].get(book) else None}
        return items, summ, acts

    def _silence(self, eng, book, now, cds, nm) -> tuple[str, str]:
        """Книга без новых входов дольше SILENCE_H и доля отказов мозга за час. Возвращает (тишина, отказы)."""
        le = self.mem.setdefault("last_entry", {})
        for r in _tail(Path(eng.cfg.state_dir) / "journal.csv", 2000):
            try:
                opening = abs(float(r.get("realized_pnl") or 0)) < 1e-9
            except ValueError:
                continue
            if opening:
                le[book] = max(le.get(book, 0.0), _ts(r.get("time_utc") or ""))
        le.setdefault(book, now)                      # входов ещё не видели — отсчёт с первого прохода
        # отказы мозга за час: одна заявка (бот × монета × сторона) считается один раз, по последнему решению
        last: dict[tuple, tuple[str, str]] = {}
        t_now = eng.now or now
        for r in getattr(getattr(eng, "brain", None), "recent", []) or []:
            if r[6] in ("одобрено", "урезано", "отклонено") and _ts(r[0]) >= t_now - 3600:
                last[(r[1], r[2], r[3])] = (r[6], r[7])
        rej_txt = ""
        n_rej = sum(1 for v, _ in last.values() if v == "отклонено")
        why_top = Counter(w.split(":")[0].split(" (")[0] for v, w in last.values() if v == "отклонено").most_common(3)
        if len(last) >= REJECT_MIN and n_rej / len(last) > REJECT_SHARE:
            rej_txt = (f"мозг отклонил {n_rej} из {len(last)} заявок за час — причины: "
                       + ", ".join(f"{w} ×{k}" for w, k in why_top))
        h = (now - le[book]) / 3600
        if h < SILENCE_H[book]:
            return "", rej_txt
        why = []
        if eng.paused:
            why.append(f"портфель на паузе ({eng.paused})")
        bp = dict(eng.bot_paused)
        if bp:
            why.append("на паузе " + ", ".join(f"{nm(b)} ({w[:50]})" for b, w in list(bp.items())[:6]))
        if cds:
            why.append("без входов " + ", ".join(f"{nm(b)} до {_iso(v)[11:16]} UTC" for b, v in list(cds.items())[:6]))
        if why_top:
            why.append("мозг отклоняет: " + ", ".join(f"{w} ×{k}" for w, k in why_top))
        if not why:
            why.append("паузы нет, мозг не отклоняет — боты не дают сигналов (проверить режим рынка и версию)")
        return f"тишина: нет новых входов {h:.0f} ч (порог {SILENCE_H[book]:g} ч). Почему: " + "; ".join(why), rej_txt

    def _pause_terms(self, eng, book, now, cds) -> list[str]:
        """У каждой паузы мозга есть срок и причина (видно в /status). Автопауза мозга живёт AUTOPAUSE_H часов,
        потом снимается сама. Смена версии стратегии (MAIN_STRATEGY или MAIN_EPOCH_UTC) снимает паузы мозга,
        поставленные прошлой версией: её убытки не должны держать новую (урок 01.12, 13 ч без входов)."""
        out = []
        pu = self.mem.setdefault("pause_until", {})
        nmf = getattr(eng, "names", {})
        if book == "основной":
            from . import epoch
            ver = f"{os.getenv('MAIN_STRATEGY', 'v1')}|{epoch.main_since_iso()}"
            sv = self.mem.setdefault("strategy_ver", {})
            if sv.get(book) and sv[book] != ver:
                lifted = [b for b in list(eng.bot_paused) if eng.bot_paused[b].startswith(TIMED_PAUSES + ("Центр:",))]
                for b in lifted:
                    del eng.bot_paused[b]
                for k in [k for k in self.mem["cooldown"] if k.startswith(book + "|")]:
                    lifted.append(k.split("|", 1)[1])
                    del self.mem["cooldown"][k]
                    self.mem["streak_from"][k] = now
                (getattr(eng, "cooldown", None) or {}).clear()
                cds.clear()
                if lifted:
                    out.append(f"🧠▶️ Мозг (основной): новая версия стратегии {ver.split('|')[0]} — снял паузы прошлой "
                               f"версии: " + ", ".join(nmf.get(b, b) for b in dict.fromkeys(lifted)))
            sv[book] = ver
        info = {}
        pw = self.mem.setdefault("pause_why", {})
        for b, w in list(eng.bot_paused.items()):
            k = f"{book}|{b}"
            cls = w.split(":", 1)[0]                  # класс причины (до «:»), а не текст: счётчики в тексте не
            if pw.get(k) != cls:                      # должны обнулять срок; новый класс — срок и версия с нуля
                pw[k] = cls
                pu.pop(k, None)
                (self.mem.get("autopause_ver") or {}).pop(k, None)
            if w.startswith(TIMED_PAUSES):
                pu.setdefault(k, now + AUTOPAUSE_H * 3600)
                if now >= pu[k]:
                    del eng.bot_paused[b]
                    pu.pop(k, None)
                    out.append(f"🧠▶️ Мозг ({book}): срок автопаузы «{nmf.get(b, b)}» ({AUTOPAUSE_H:g} ч) истёк — бот "
                               f"снова входит. Причина паузы была: {w.split(': ', 1)[-1][:80]}")
                    continue
                info[b] = f"{w} · до {_iso(pu[k])[11:16]} UTC {_iso(pu[k])[:10]}"
            elif w.startswith(VERSION_PAUSES):
                # 04.12 аудитор, карта №8: «сбой кода» (3 исключения подряд) держался до ручного /resume_bot. Тот же
                # класс, что автопауза: подозрение на ошибку кода → снимается новой версией кода (стопы бота ведёт
                # код; без исправления он снова упадёт трижды и снова встанет — сторож сам себя повторяет).
                pv = self.mem.setdefault("autopause_ver", {})
                cur = _deployed()
                pv.setdefault(k, cur)
                center = w.startswith("Центр:")
                if center:
                    pu.setdefault(k, now + CENTER_PAUSE_MAX_H * 3600)
                if (not center and cur and pv[k] and cur != pv[k]) or (center and now >= pu[k]):
                    del eng.bot_paused[b]
                    pv.pop(k, None)
                    pu.pop(k, None)
                    errs = getattr(eng, "bot_errors", None)
                    if isinstance(errs, dict):
                        errs[b] = 0
                    out.append(f"🧠▶️ Мозг ({book}): пауза «{nmf.get(b, b)}» снята по условию (новая версия кода "
                               f"{(cur or '')[:8]} или потолок паузы Центра {CENTER_PAUSE_MAX_H:g} ч). Было: {w[:80]}")
                    continue
                info[b] = (f"{w} · до {_iso(pu[k])[11:16]} UTC {_iso(pu[k])[:10]} или resume" if center
                           else f"{w} · до новой версии кода")
            else:
                info[b] = f"{w} · без срока, снимает владелец правила"
        for k in [k for k in pu if k.startswith(book + "|") and k.split("|", 1)[1] not in eng.bot_paused]:
            pu.pop(k)
        for k in [k for k in pw if k.startswith(book + "|") and k.split("|", 1)[1] not in eng.bot_paused]:
            pw.pop(k)
        pv = self.mem.get("autopause_ver") or {}
        for k in [k for k in pv if k.startswith(book + "|") and k.split("|", 1)[1] not in eng.bot_paused]:
            pv.pop(k)
        why_cd = self.mem.setdefault("cooldown_why", {})
        for b, v in cds.items():
            info.setdefault(b, f"без новых входов до {_iso(v)[11:16]} UTC: "
                               f"{why_cd.get(f'{book}|{b}', 'серия убытков')}")
        eng.pause_info = info
        return out

    def _idle(self, eng, book, rows, now, cds, names) -> list[tuple[str, float]]:
        """Боты без позиций и без сделок дольше IDLE_H. Пауза по решению мозга или Центра — не простой."""
        act = self.mem["active"]
        last = {}
        for r in rows:
            t = _ts(r.get("time_utc") or "")
            if t:
                last[r.get("bot", "")] = max(last.get(r.get("bot", ""), 0.0), t)
        out = []
        live = {getattr(b, "name", b) for b in getattr(eng, "bots", []) or []}
        for bot, sl in eng.account.sleeves.items():
            if (names is not None and bot not in names) or (live and bot not in live):
                continue                                   # выключенный бот (лесенка в v2) — не простой
            k = f"{book}|{bot}"
            busy = any(p.qty for p in sl.positions.values())
            seen = max(act.get(k, 0.0), last.get(bot, 0.0))
            if busy or not seen:
                act[k] = now if busy else (seen or now)
                continue
            act[k] = seen
            h = (now - seen) / 3600
            if h >= IDLE_H[book] and bot not in cds and bot not in eng.bot_paused:
                out.append((bot, h))
        return sorted(out, key=lambda x: -x[1])

    def _cooldown(self, eng, book, bot, n, s, now, last_t: float = 0.0, late: int = 0) -> list[str]:
        """Право мозга: пауза новых входов после серии убытков. Арена — сразу; основной — тень, пока заморожен."""
        k = f"{book}|{bot}"
        shadow = self.mem.setdefault("shadow", {})
        if self.mem["cooldown"].get(k, 0) > now or shadow.get(k, 0) > now:
            return []
        live = book != "основной" or _on("OVERSIGHT_COOLDOWN_MAIN", "on")   # 01.12: заморозка снята, право мозга и на основном
        until = now + COOLDOWN_H * 3600
        nm = getattr(eng, "names", {}).get(bot, bot)
        if not live:
            shadow[k] = until                         # в тени: не повторять запись, серия и вызов остаются
        if live:
            self.mem["streak_from"][k] = last_t or now   # следующая серия считается с нуля (после этой сделки)
            self.mem["cooldown"][k] = until
            self.mem.setdefault("cooldown_why", {})[k] = f"{n} убытков подряд (${-s:,.0f}), мозг, {COOLDOWN_H:g} ч"
            cd = getattr(eng, "cooldown", None)
            if cd is None:
                eng.cooldown = cd = {}
            cd[bot] = until
            lr = getattr(eng, "loss_run", None)
            if isinstance(lr, dict):
                lr[bot] = 0                      # новая серия считается после паузы
            if n > COOLDOWN_STREAK and not late:
                extra = (f" Входы перекрыты сразу на {COOLDOWN_STREAK}-м убытке; ещё {n - COOLDOWN_STREAK} — "
                         f"открытые до паузы позиции, закрытые по своим стопам.")
            elif late:
                extra = (f" ⚠️ После {COOLDOWN_STREAK}-го убытка бот успел открыть ещё {late} — защита опоздала, "
                         f"Центр разбирает.")
            else:
                extra = ""
            text = (f"🧠⏸ Мозг ({book}): «{nm}» {n} убытков подряд (убыток ${-s:,.0f}). Новые входы на паузе "
                    f"{COOLDOWN_H:g} ч, открытые позиции и стопы работают.{extra} Пропущенные входы пишу "
                    f"виртуальными — проверим, помогает ли пауза.")
        else:
            text = (f"🧠👻 Мозг ({book}, в тени): «{nm}» {n} убытков подряд — поставил бы новые входы на паузу "
                    f"{COOLDOWN_H:g} ч. Основной портфель заморожен, только записываю.")
        self.mem["actions"] = (self.mem["actions"] + [{"time_utc": _iso(now), "book": book, "bot": bot,
                                                       "streak": n, "loss_usd": s, "live": live,
                                                       "until": _iso(until)}])[-200:]
        return [text]

    def _side_ban(self, eng, book, rows, now) -> list[str]:
        """Право мозга: выключить у бота сторону, которая доказанно проигрывает против текущего рынка."""
        try:
            mkt, why = eng.market_turn()
        except Exception:  # noqa: BLE001 — нет истории, нет и запрета
            return []
        if not mkt:
            return []
        against = "шорт" if mkt > 0 else "лонг"
        stats: dict[str, list[float]] = {}
        for r in rows:
            if r.get("action") != "закрыта" or r.get("side") != against or _ts(r["time_utc"]) < now - SIDE_DAYS * 86400:
                continue
            try:
                stats.setdefault(r["bot"], []).append(float(r["result_usd"] or 0))
            except ValueError:
                continue
        bans = self.mem.setdefault("side_ban", {})
        cur = getattr(eng, "side_ban", None)
        if cur is None:
            eng.side_ban = cur = {}
        out = []
        sign = 1 if against == "лонг" else -1
        for bot, res in stats.items():
            losses = sum(1 for x in res if x < 0)
            if len(res) < SIDE_N or sum(res) >= 0 or losses < SIDE_LOSS_SHARE * len(res):
                continue
            k = f"{book}|{bot}"
            was = bans.get(k)
            reason = f"{against} против рынка за {SIDE_DAYS} дн: {losses} из {len(res)} в убыток, итог ${sum(res):,.0f}"
            until = now + SIDE_BAN_H * 3600
            bans[k] = [sign, until, reason]
            cur[bot] = (sign, until, reason)
            if was and was[1] > now:
                continue                              # уже выключено — только продлили, без нового сообщения
            nm = getattr(eng, "names", {}).get(bot, bot)
            out.append(f"🧠🚫 Мозг ({book}): у «{nm}» выключил {against}ы, пока рынок против них ({why}). "
                       f"Причина: {reason}. Открытые позиции и стопы работают, вторая сторона торгует.")
            self.mem["actions"] = (self.mem["actions"] + [{"time_utc": _iso(now), "book": book, "bot": bot,
                                                           "side_ban": against, "reason": reason,
                                                           "until": _iso(until)}])[-200:]
        return out

    def restore(self, books: list[tuple], now: float) -> None:
        """После перезапуска вернуть движкам действующие паузы мозга."""
        for eng, book in books:
            if eng is None:
                continue
            eng.cooldown = {k.split("|", 1)[1]: v for k, v in self.mem["cooldown"].items()
                            if k.startswith(book + "|") and v > now}
            eng.side_ban = {k.split("|", 1)[1]: tuple(v) for k, v in self.mem.get("side_ban", {}).items()
                            if k.startswith(book + "|") and v[1] > now}
            # 02.12 (Т-170): счётчик убытков подряд жил только в памяти — после перезапуска он 0, и бот с 7 убытками
            # подряд открыл ещё 8 сделок до тика надзора. Восстанавливаем серию из журнала сделок.
            try:
                sd = getattr(getattr(eng, "cfg", None), "state_dir", None)
                if sd is not None:
                    since = {k.split("|", 1)[1]: v for k, v in self.mem.get("streak_from", {}).items()
                             if k.startswith(book + "|")}
                    if book == "основной":                         # как в _check: убытки v1 не продолжают серию v2
                        from . import epoch
                        e0 = epoch.main_since()
                        since = {b: max(v, e0) for b, v in since.items()}
                        rows0 = _tail(Path(sd) / "trades.csv")
                        since.update({b: e0 for b in {r.get("bot") for r in rows0} if b and b not in since})
                    for k, v in self.mem["cooldown"].items():     # пауза кончилась — серия считается с её конца
                        if k.startswith(book + "|") and v <= now:
                            b = k.split("|", 1)[1]
                            since[b] = max(since.get(b, 0.0), v)
                    lr = eng.__dict__.setdefault("loss_run", {})
                    for bot, (n, _s, _last) in loss_streaks(_tail(Path(sd) / "trades.csv"), since).items():
                        lr[bot] = max(lr.get(bot, 0), n)
            except Exception as e:  # noqa: BLE001 — восстановление не должно ронять запуск
                print(f"restore loss_run error: {type(e).__name__}: {e}", flush=True)

    # ---------- память, вызовы, файлы ----------
    def _triage(self, items: list[dict], now: float) -> list[dict]:
        """04.12: красный — вызов; оранжевый — вызов, если держится или повторяется; тихое — папка чекапа."""
        prev = self.mem.get("open", {})
        flap = self.mem.setdefault("flap", {})
        run = self.mem.setdefault("run", {})
        inbox, seen_now = [], set()
        for it in items:
            if it["level"] != "call":
                continue
            sev = severity(it["text"])
            if sev == "red":
                continue
            k = _key(it["text"])
            seen_now.add(k)
            hits = [t for t in flap.get(k, []) if now - t < max(ORANGE_S, ESCALATE_S)]
            if k not in prev:                          # новое появление (держится — не считаем каждую минуту)
                hits.append(now)
            flap[k] = hits
            r = run.get(k) or [0, now]
            run[k] = [r[0] + 1, r[1]]                  # сколько проверок подряд держится, с какого времени
            if sev == "orange":
                if "депозит простаивает" in it["text"]:
                    hold = float(os.getenv("UTIL_PLAN_H", "1")) * 3600
                    if _util_below_plan(it["text"]) and now - run[k][1] >= hold and not idle_lawful(it["text"]):
                        continue
                elif run[k][0] >= ORANGE_RUN or sum(1 for t in hits if now - t < ORANGE_S) >= ORANGE_N:
                    continue
            elif sum(1 for t in hits if now - t < ESCALATE_S) >= ESCALATE_N:
                it["text"] = f"⏫ несрочное повторилось {len(hits)} раз за {ESCALATE_S / 60:.0f} мин: " + it["text"]
                continue
            it["level"] = "watch"
            it["inbox"] = sev
            if k not in prev:
                inbox.append(it)
        self.mem["run"] = {k: v for k, v in run.items() if k in seen_now}
        self.mem["flap"] = {k: v for k, v in flap.items() if v and now - v[-1] < max(ORANGE_S, ESCALATE_S)}
        if inbox:
            try:
                p = self.state_dir / INBOX
                p.parent.mkdir(parents=True, exist_ok=True)
                new = not p.exists()
                with p.open("a", newline="") as fh:
                    w = csv.writer(fh)
                    if new:
                        w.writerow(["time_utc", "level", "book", "key", "text", "n_30m"])
                    for it in inbox:
                        k = _key(it["text"])
                        w.writerow([_iso(now), it["inbox"], it["book"], k[:120], it["text"], len(flap.get(k, []))])
            except OSError as e:
                print(f"checkup inbox write failed: {e}", flush=True)
        return items

    def _update(self, items: list[dict], books: dict, now: float, acts: list[str]) -> str | None:
        items = self._triage(items, now)
        cur = {}
        for it in items:
            k = _key(it["text"])
            if k not in cur or it["level"] == "call":
                cur[k] = it
        prev = self.mem["open"]
        called = self.mem.setdefault("called", {})     # ключ → [номер, когда звонили]
        new_calls = []
        for k, it in cur.items():
            old = prev.get(k)
            recent = called.get(k)
            if it["level"] == "call" and (not old or old.get("level") != "call") and recent \
                    and now - recent[1] < CALL_REPEAT_H * 3600:
                it["call"] = recent[0]                 # та же беда вернулась быстро: тот же номер, без нового звонка
            elif it["level"] == "call" and (not old or old.get("level") != "call"):
                self.mem["call_no"] += 1
                no = self.mem["call_no"]
                new_calls.append((no, it["text"]))
                self.mem["calls"] = (self.mem["calls"] + [{"no": no, "time_utc": _iso(now), "text": it["text"]}])[-200:]
                it["call"] = no
                called[k] = [no, now]
            elif old and old.get("call") and it["level"] == "call":
                it["call"] = old["call"]
            it["since"] = old["since"] if old else _iso(now)
        gone = [prev[k] for k in prev if k not in cur]
        self.mem["open"] = cur
        self.mem["cooldown"] = {k: v for k, v in self.mem["cooldown"].items() if v > now}
        self.mem["called"] = {k: v for k, v in called.items() if now - v[1] < 7 * 86400}
        self.mem["shadow"] = {k: v for k, v in self.mem.get("shadow", {}).items() if v > now}
        self._log(now, [(it, "новое") for k, it in cur.items() if k not in prev] + [(it, "ушло") for it in gone])
        level = "call" if any(i["level"] == "call" for i in cur.values()) else "watch" if cur else "ok"
        self.report = {"time_utc": _iso(now), "epoch": int(now), "level": level,
                       "items": sorted(cur.values(), key=lambda i: i["level"] != "call"),
                       "call_no": self.mem["call_no"], "calls": self.mem["calls"][-20:],
                       "brain_actions": self.mem["actions"][-20:], "books": books}
        self._save()
        parts = list(acts)
        if new_calls:
            parts.append("\n".join(f"📞 Вызов Центра №{no}: {t}" for no, t in new_calls)
                         + "\nЦентр (Claude) получит его в течение 5–15 минут и ответит здесь, что делаем.")
        closed = [g for g in gone if g.get("call") and now - called.get(_key(g["text"]), [0, 0])[1] >= 3600]
        if closed:
            parts.append("\n".join(f"✅ Вызов №{g['call']} снят: {g['text']}" for g in closed))
        return "\n\n".join(parts) or None

    def _save(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            for name, data in (("oversight_state.json", self.mem), ("oversight.json", self.report)):
                tmp = self.state_dir / (name + ".tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
                tmp.replace(self.state_dir / name)
        except OSError as e:
            print(f"oversight save failed: {e}", flush=True)

    def _log(self, now: float, rows: list) -> None:
        if not rows:
            return
        try:
            p = self.state_dir / "oversight.csv"
            new = not p.exists()
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(["time_utc", "change", "level", "book", "text", "call"])
                for it, ch in rows:
                    w.writerow([_iso(now), ch, it["level"], it["book"], it["text"], it.get("call", "")])
        except OSError as e:
            print(f"oversight.csv write failed: {e}", flush=True)

    def status(self) -> str:
        r = self.report
        if not r:
            return "📡 Надзор Центра: первая сводка через 5 минут после запуска."
        icon = {"ok": "✅ норма", "watch": "👀 есть что посмотреть", "call": "📞 вызов Центра"}[r["level"]]
        out = [f"📡 Надзор Центра ({r['time_utc'][11:16]} UTC): {icon}"]
        for b, s in r["books"].items():
            out.append(f"{b}: капитал ${s['equity']:,.0f}, за день {s['day_pct']:+.2f}%, лонгов {s['n_long']}, "
                       f"шортов {s['n_short']}" + (f", BTC за сутки {s['btc_24h_pct']:+.1f}%"
                                                   if s.get("btc_24h_pct") is not None else "")
                       + (f", депозит в работе {s['deposit_use_pct']:.0f}%" if "deposit_use_pct" in s else "")
                       + (f", простаивают {len(s['idle_bots'])}" if s.get("idle_bots") else ""))
            if s["cooldown"]:
                out.append("   пауза мозга после серии убытков: " + ", ".join(s["cooldown"]))
        for it in r["items"][:12]:
            out.append(("📞 " if it["level"] == "call" else "👀 ") + it["text"]
                       + (f" (вызов №{it['call']})" if it.get("call") else ""))
        if not r["items"]:
            out.append("Отклонений нет. Центр смотрит сводку раз в час, вызовы — сразу.")
        return "\n".join(out)


def extra_from(watchdog_obj, risk_obj, mirrors=None) -> list[tuple]:
    """Открытые проблемы дежурного и предупреждения риск-офиса — как пункты «наблюдать».
    04.12: зеркала бирж — разрыв бумага → биржа ≥ TRACK_GAP_PCT — вызов Центра (tracking.py)."""
    out = []
    from .tracking import alarm_text
    for m in mirrors or []:
        st = getattr(m, "stat", {}) or {}
        tr = st.get("track") or {}
        if tr.get("alarm"):
            out.append(("call", "основной", alarm_text(getattr(m, "name", "?"), tr, st.get("tca"))))
    for x in getattr(watchdog_obj, "open", {}).values() if watchdog_obj else []:
        out.append(("watch", "сервер", f"дежурный: {x}"))
    if risk_obj is not None:
        from .riskoffice import warnings
        for s in getattr(risk_obj, "snaps", []):
            for w in warnings(s):
                out.append(("watch", s["book"], f"риск-офис: {w}"))
    return out


# ---------- быстрые решения Центра (просьба Станислава 01.12: «на бумаге применяй сам, не жди меня») ----------
# Claude кладёт в ветку journal файл outbox/ГГГГ-ММ-ДД-ЧЧММ-act.md: сверху объяснение по-русски, ниже строки-команды.
# Белый список — только операционные действия, правила ботов не меняются (их меняет код через main):
#   !cooldown <книга> <бот> <часы>   — пауза новых входов бота (позиции и стопы работают)
#   !uncooldown <книга> <бот>        — снять такую паузу
#   !pause <книга> <бот>             — бот на паузу (как /pause_bot)
#   !resume <книга> <бот>            — снять паузу бота
#   !close <книга> <бот> <монета>    — закрыть одну позицию по рынку
# книга: «арена» или «основной». В основном портфеле (Р-5, заморозка) действие помечается «вмешательство Центра»,
# чтобы итог заморозки 28.12 считался и с ним, и без него. На живых деньгах команды не исполняются.
ACT_RE = re.compile(r"^!(cooldown|uncooldown|pause|resume|close)\s+(\S+)\s+(\S+)(?:\s+(\S+))?\s*$", re.I)
BOOKS = {"арена": "арена", "arena": "арена", "основной": "основной", "main": "основной"}
MAX_COOLDOWN_H = 72


def parse_actions(text: str) -> list[tuple]:
    out = []
    for line in text.splitlines():
        m = ACT_RE.match(line.strip())
        if m:
            out.append((m.group(1).lower(), BOOKS.get(m.group(2).lower()), m.group(3), m.group(4)))
    return out


def action_why(text: str) -> str:
    """Причина действия Центра — из самой записки, а не из заголовка журнала. 05.12 аудитор: notes.fetch_new
    ставит первой строкой «🧭 Центр вмешался», и у всех действий (пауза, закрытие 6 позиций sch_cta15 по закону
    стоп-крана 04.12 22:14 UTC) причиной писалась эта строка — разбор не видел, почему Центр закрыл позиции.
    Пропускаем заголовки журнала (notes.ICONS) и команды «!», снимаем «#», берём до двух содержательных строк."""
    try:
        from .notes import ICONS
        heads = set(ICONS.values()) | {"🧠 Журнал Claude"}
    except Exception:  # noqa: BLE001
        heads = set()
    lines = [ln.strip().lstrip("#").strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith("!") and ln not in heads]
    return (" · ".join(lines[:2]) or "без причины в записке Центра")[:200]


def apply_actions(ov: Oversight, engines: dict, text: str, now: float) -> list[str]:
    """engines: {"основной": движок, "арена": движок}. Возвращает отчёт по каждой команде."""
    out = []
    why = action_why(text)
    for cmd, book, bot, arg in parse_actions(text):
        eng = engines.get(book) if book else None
        if eng is None:
            out.append(f"❌ {cmd} {bot}: нет такого счёта (арена/основной)")
            continue
        if getattr(eng.cfg, "live", False):
            out.append(f"❌ {cmd} {bot}: живые деньги — только по «да» Станислава")
            continue
        if bot not in eng.account.sleeves:
            out.append(f"❌ {cmd}: бота «{bot}» нет в счёте «{book}»")
            continue
        with eng.lock:
            res = _do(ov, eng, book, cmd, bot, arg, now, why)
        out.append(res)
        if not res.startswith("❌"):
            ov.mem["actions"] = (ov.mem["actions"] + [{
                "time_utc": _iso(now), "book": book, "bot": bot, "by": "Центр", "cmd": cmd, "arg": arg or "",
                "live": True, "freeze_intervention": book == "основной", "why": why}])[-200:]
    try:                                     # директивы мозгу (directives.py): !directive / !undirective
        from . import directives
        out += directives.apply_text(engines, text, now)
    except Exception as ex:  # noqa: BLE001
        out.append(f"❌ директивы: {type(ex).__name__}: {ex}")
    if out:
        ov._save()
    return out


def _do(ov, eng, book, cmd, bot, arg, now, why) -> str:
    nm = getattr(eng, "names", {}).get(bot, bot)
    k = f"{book}|{bot}"
    if cmd == "cooldown":
        try:
            h = min(MAX_COOLDOWN_H, max(0.25, float(arg or COOLDOWN_H)))
        except ValueError:
            return f"❌ cooldown {bot}: часы «{arg}» не число"
        until = now + h * 3600
        ov.mem["cooldown"][k] = until
        ov.mem.setdefault("cooldown_why", {})[k] = f"Центр: {why or 'пауза'}"[:100]
        if getattr(eng, "cooldown", None) is None:
            eng.cooldown = {}
        eng.cooldown[bot] = until
        return f"⏸ {book}: «{nm}» без новых входов {h:g} ч (позиции и стопы работают)"
    if cmd == "uncooldown":
        ov.mem["cooldown"].pop(k, None)
        (getattr(eng, "cooldown", None) or {}).pop(bot, None)
        return f"▶️ {book}: «{nm}» снова может входить"
    if cmd == "pause":
        eng.bot_paused[bot] = f"Центр: {why or 'пауза'}"[:120]
        return f"⏸ {book}: «{nm}» на паузе (решение Центра)"
    if cmd == "resume":
        if bot not in eng.bot_paused:
            return f"ℹ️ {book}: «{nm}» и так работает"
        del eng.bot_paused[bot]
        return f"▶️ {book}: «{nm}» снова работает"
    if cmd == "close":
        coin = (arg or "").upper()
        p = eng.account.sleeves[bot].positions.get(coin)
        px = eng.prices.get(coin)
        if not p or not p.qty or not px:
            return f"ℹ️ {book}: у «{nm}» нет позиции по {coin or '?'}"
        eng.account.close(bot, coin, px, f"Центр: {why or 'закрыть застрявшую позицию'}"[:160])
        b = next((x for x in eng.bots if x.name == bot), None)
        if b is not None and isinstance(getattr(b, "st", None), dict):
            b.st[coin] = {kk: v for kk, v in b.st.get(coin, {}).items() if kk in ("cool_until", "day", "losses")}
        return f"✂️ {book}: «{nm}» {coin} закрыт по {px:.6g} (решение Центра)"
    return f"❌ неизвестная команда {cmd}"
