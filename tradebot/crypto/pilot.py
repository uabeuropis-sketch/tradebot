"""Ведущий позиции и критик — специалисты мозга (просьба Станислава 01.12.2026: «не просто открыли сделку, потом
ничего не происходит, она закрывается ботом, и мы такие — хоп, минус; мозг должен вести сделку в процессе»).

1. План сделки при открытии. Каждая новая позиция получает план, как у трейдера фонда в тикете сделки:
   почему вошли (тезис бота), на что смотрим, что говорит критик (что может пойти не так), и заранее
   «если X — делаем Y» в ценах:
     • ход в нашу сторону ≥ BE_ATR диапазонов → стоп в безубыток (вход + комиссии);
     • ход против нас ≥ CUT_ATR диапазона И рынок против (ширина рынка или режим) → тезис отменён, закрыть;
     • STALL_H часов без хода хотя бы на 0,5 диапазона и позиция в минусе → застой, закрыть;
     • была в плюсе ≥ GIVE_ATR диапазонов и вернулась к +0,5 → отдаёт прибыль, закрыть.
   Диапазон — средний часовой ход монеты за 14 часов (ATR) на момент входа.
2. Ведение по плану каждую минуту. Сработавшее условие записывается с ценой («сработало X → делаю Y»).
   • Копии арены с флагом pilot (`*_pilot`) ДЕЙСТВУЮТ: закрывают позицию по плану.
   • Основной счёт и остальные боты — В ТЕНИ: мозг пишет, что сделал бы, а когда бот сам закроет позицию,
     считает, помогло бы действие или навредило (в $). Так за дни, а не недели, видно, стоит ли давать
     мозгу это право на основном. Включение на основном — `PILOT_MAIN=on` по «да» Станислава (это правило выхода).
   Стоп бота, лимиты мозга и дневной стоп — последний рубеж, они работают как раньше. Мозг только снижает риск:
   закрывает раньше бота, никогда не отодвигает стоп и не добирает.
3. Критик (скептик) ищет доводы ПРОТИВ входа: отделы против, догоняем уже прошедшее движение, высокая
   волатильность (стоп выбьет шумом), рынок не в нашу сторону. Его возражения входят в план, а сам он — седьмой
   голос в споре отделов, правоту которого мозг потом проверяет.

Журналы: <state>/pilot_log.csv (события и итог каждого «сделал бы»), plans.json (открытые планы).
"""
from __future__ import annotations

import csv
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

BE_ATR = 1.5
CUT_ATR = 1.0
STALL_H = 12
STALL_MIN_ATR = 0.5
GIVE_ATR, GIVE_BACK_TO = 2.0, 0.5
CHASE_ATR, CHASE_H = 2.0, 6
HIGH_VOL = 0.012
# 01.12 (Станислав: «торговать только со стопами — золотое правило; мозг — голова, боты — руки»)
GOLD_RISK = min(float(os.getenv("GOLDEN_RISK", "0.02")), 0.02)   # потолок CLAUDE.md: сделка ≤ 2% капитала бота
GOLD_PAUSE_H = float(os.getenv("GOLDEN_PAUSE_H", "24"))           # после золотого стопа монета у бота на паузе
# 03.12 решение Станислава (карточка «Шире, меньше позиций»): бюджет бота делился на число его позиций, и поздние
# входы получали стоп в 0,7–1,1% от цены — ближе часового колебания монеты (NEAR 2,3%/ч, INJ 1,6%/ч). Позиции выбивало
# шумом, монета уходила на сутки в паузу, депозит простаивал. Теперь стоп не ближе GOLDEN_MIN_ATR часовых диапазонов,
# а общий риск бота держит не теснота стопов, а лимит GOLDEN_BOOK_RISK на новые входы (меньше позиций).
GOLD_MIN_ATR = float(os.getenv("GOLDEN_MIN_ATR", "1.5"))
# 03.12 («да» Станислава 09:57 UTC с таблицей истории): у мелкой позиции сетки бюджет/размер давал стоп на −52…−100%
# от входа (у PEPE — ниже нуля), то есть стопа по сути не было. Золотой стоп не дальше GOLDEN_MAX_DIST от входа.
GOLD_MAX_DIST = float(os.getenv("GOLDEN_MAX_DIST", "0.15"))
GOLD_SLOTS = int(os.getenv("GOLDEN_SLOTS", "1"))   # минимум мест для деления риска бота (1 = по числу позиций; 6 на истории хуже)


def gold_risk(eng, bot: str) -> float:
    """Потолок убытка позиции в долях капитала бота: GOLDEN_RISK_<ОСНОВА> (например GOLDEN_RISK_GRID=0.01),
    иначе GOLDEN_RISK; выше 2% нельзя никогда."""
    base = (getattr(eng, "desk_base", {}).get(bot) or getattr(eng, "bot_base", {}).get(bot, bot)).split("·")[0]
    v = os.getenv(f"GOLDEN_RISK_{base.upper()}")
    try:
        return min(float(v), 0.02) if v else GOLD_RISK
    except ValueError:
        return GOLD_RISK


def book_risk(eng, bot: str) -> float:
    """Потолок общего открытого риска бота до золотых стопов, доля его капитала (GOLDEN_BOOK_RISK, по умолчанию 2% —
    карточка Станислава 03.12 «2%, как сейчас»). Выше 2% нельзя: это линия паузы бота (Р-9)."""
    fam = (bot or "").split("_")[0].upper()
    try:
        own = float(os.getenv(f"GOLDEN_BOOK_RISK_{fam}", "0") or 0) if fam else 0.0
    except ValueError:
        own = 0.0
    # 05.12 режим обучения (демо, «да» Станислава 08:29 UTC: не-базовые лимиты ×2): книга риска бота ×2, не выше
    # BOOK_RISK_MAX (4%). Сервер 07:00 NY: бюджет дня $1 045, а книги ботов 2% держали $392 — деньги стояли.
    from . import learning
    k = learning.nonbase_k()
    if own > 0:
        # 04.12 (PR 335 закрыл обход лимита в всплесках): бот может получить свой потолок открыто, по истории,
        # не выше BOOK_RISK_MAX (4% капитала бота). Сделка всё равно ≤1% счёта (Р-9), день счёта −3% (Р-7).
        return min(own * k, BOOK_RISK_MAX)
    try:
        v = float(os.getenv("GOLDEN_BOOK_RISK", "0") or 0)
    except ValueError:
        v = 0.0
    return min((min(v, 0.02) if v > 0 else 0.02) * k, BOOK_RISK_MAX)


BOOK_RISK_MAX = 0.04


PART_ATR, PART_SHARE, TRAIL_ATR = 2.0, 0.5, 1.5   # +2 диап. → зафиксировать половину, остаток — скользящий стоп
NO_PART = ("grid", "ladder", "dca")                # у сетки и лесенки лоты: частичное закрытие ломает учёт лотов
# 02.12 Станислав: «пока прибыль растёт — ждём; как только начинает уменьшаться или разворот — сразу фиксация,
# потом переоткрытие или усреднение; комиссии не должны съедать прибыль; не жёсткое правило — в совокупности».
# Замок прибыли: каждая минута, без ИИ. Мозг (ИИ) задаёт порог отдачи директивой lock=… на бота/монету.
LOCK_FEE_X = float(os.getenv("LOCK_FEE_X", "2.0"))      # включается, когда прибыль на пике ≥ 2 комиссий туда-обратно
LOCK_MIN_ATR = float(os.getenv("LOCK_MIN_ATR", "0.6"))  # и ход ≥ 0,6 диапазона: меньше — шум, не прибыль
LOCK_GIVE = float(os.getenv("LOCK_GIVE", "0.35"))       # отдали 35% чистой пиковой прибыли → фиксируем
LOCK_NOISE_ATR = 0.3                                     # откат меньше 0,3 диапазона — минутный шум, держим
LOCK_TURN = 3                                            # 3 минуты подряд против нас — разворот: фиксируем с половины порога
LOCK_SKIP = ("grid",)
# 05.12 фирменная модель Mercury (разбор упущенной прибыли 04–05.12: тренд ядра фиксировал половину на +2 часовых
# диапазона ≈ +1–2%, а ход шёл 17–20%). У CTA/«черепах» трендовую позицию ведут по дневной волатильности, а не по
# часовой: безубыток, частичная фиксация, «отдаёт прибыль» и скользящий стоп у трендовых рукавов — ×TREND_MGMT_K
# (дневной ATR ≈ 5 часовых). 1 — как было. Сетка/лесенка/пары не трогаются.
TREND_FAMILY = ("trend", "breakout", "pyramid", "ahl_trend", "cta", "sch_cta", "sch_cta15", "hunt_long", "hunt_short")


def trend_k(base: str) -> float:
    if not (base in TREND_FAMILY or base.startswith(("sch_cta", "cta"))):
        return 1.0
    try:
        return min(max(float(os.getenv("TREND_MGMT_K", "1") or 1), 1.0), 8.0)
    except ValueError:
        return 1.0
# тренд выигрывает редко, но крупно (досье Д-4: «прибыль не резать») — ему отдача шире, чтобы замок не срезал хвост
LOCK_GIVE_BASE = {"trend": 0.5, "breakout": 0.5, "ahl_trend": 0.5}                                    # у сетки каждый лот сам берёт прибыль на шаге
PROMO_N, PROMO_WIN = 30, 0.55
SCHOOL_MIN = 10                                    # 10+ живых проверок против — мозг перестаёт делать это сам                      # правило ведения переходит на основной сам: 30+ проверок на арене
# 01.12 год истории (scripts/exit_variants.py, 7 668 сделок тренажёра, проверка на последней трети): насколько правило
# ведения меняет средний итог сделки против выхода бота, п.п. Минус — правило этому боту вредит, мозг его не применяет,
# пока живые тени арены не покажут обратное. Нет строки — правило не проверено на истории, решают живые тени.
HISTORY_PRIOR = {
    "coin": {"стоп в безубыток": 0.45, "тезис отменён": 0.40, "застой": 0.07, "отдаёт прибыль": 0.08, "частичная фиксация": 0.05},
    "dca": {"стоп в безубыток": -0.03, "тезис отменён": -0.37, "застой": -0.15, "отдаёт прибыль": -0.02, "частичная фиксация": 0.09},
    "fastbo": {"стоп в безубыток": 0.05, "тезис отменён": -0.09, "застой": -0.01, "отдаёт прибыль": 0.01, "частичная фиксация": 0.07},
    "flush": {"стоп в безубыток": -0.03, "тезис отменён": -0.17, "застой": 0.0, "отдаёт прибыль": -0.03, "частичная фиксация": 0.03},
}


def sit_names(p: dict) -> str:
    from .actions import SITUATIONS
    return ", ".join(SITUATIONS[x][0] for x in p.get("sit", []) if x in SITUATIONS) or "обычная"


def prior(base: str, rule: str) -> float | None:
    r = "частичная фиксация" if rule == "скользящий стоп" else rule
    return HISTORY_PRIOR.get(base.split("·")[0].split("_")[0], {}).get(r)


RULES = ("стоп в безубыток", "тезис отменён", "застой", "отдаёт прибыль", "частичная фиксация", "скользящий стоп",
         "замок прибыли")


def lock_check(p: dict, qty: float, avg: float, bar, taker: float, give: float | None = None) -> tuple[str, str] | None:
    """Замок прибыли (чистая математика, тест без движка). Возвращает («замок прибыли», почему) или None.
    Пока прибыль растёт — держим. Пик чистой прибыли (после комиссий входа и выхода) ≥ LOCK_FEE_X комиссий и ход
    ≥ LOCK_MIN_ATR диапазона — замок взведён. Отдали ≥ give пиковой чистой прибыли (и откат больше минутного шума)
    — фиксируем; три минуты подряд против нас (разворот) — фиксируем уже с половины порога. Выход только в плюс
    после комиссий: если плюс съеден, защищают безубыток и стоп, а не замок."""
    s, a = p["side"], p["atr"] or 1e-12
    q = abs(qty)
    if not q or not avg:
        return None
    if q > p.get("lk_q", 0) * 1.001:              # долили (лесенка) — средняя другая, пик считаем заново
        p["lk_q"], p["lk_pk"], p["lk_c"] = q, bar.close, []
    hi = bar.high if s > 0 else bar.low
    pk = p.get("lk_pk", avg)
    pk = max(pk, hi) if s > 0 else min(pk, hi)
    p["lk_pk"] = pk
    c = (p.get("lk_c") or [])[-LOCK_TURN:] + [bar.close]
    p["lk_c"] = c
    fee = q * avg * taker + q * bar.close * taker
    peak_g = (pk - avg) * s * q
    now_g = (bar.close - avg) * s * q
    if peak_g < LOCK_FEE_X * fee or (pk - avg) * s < LOCK_MIN_ATR * a:
        return None
    p["lk_armed"] = True
    net_pk, net = peak_g - fee, now_g - fee
    if net <= 0:
        return None
    gb = (net_pk - net) / net_pk if net_pk > 0 else 0.0
    if (pk - bar.close) * s < LOCK_NOISE_ATR * a:
        return None
    g = give or LOCK_GIVE
    turn = len(c) > LOCK_TURN and all((c[i + 1] - c[i]) * s < 0 for i in range(len(c) - LOCK_TURN - 1, len(c) - 1))
    if gb >= g:
        return ("замок прибыли", f"пик +{net_pk:.2f}$ чистыми, отдали {gb:.0%} (порог {g:.0%}), фиксирую +{net:.2f}$ после комиссий")
    if turn and gb >= g / 2:
        return ("замок прибыли", f"разворот: {LOCK_TURN} мин подряд против, пик +{net_pk:.2f}$, отдали {gb:.0%}, "
                                 f"фиксирую +{net:.2f}$ после комиссий")
    return None
LOG_HEAD = ["time_utc", "plan", "bot", "coin", "side", "event", "price", "acted", "value_usd", "note"]


def _on(name: str, default: str) -> bool:
    return os.getenv(name, default).lower() not in ("off", "no", "0", "false")


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t or 0, timezone.utc).isoformat(timespec="minutes")


def atr_of(eng, coin: str) -> float:
    h = list(eng.hist.get(coin) or [])[-14:]
    return sum(b.high - b.low for b in h) / len(h) if len(h) >= 5 else 0.0


def gold_budget(eng, bot: str) -> float | None:
    """Бюджет убытка новой позиции в $: GOLD_RISK капитала бота, поделённый на его открытые позиции."""
    sl = eng.account.sleeves.get(bot)
    if not sl:
        return None
    eq = sl.equity(eng.prices)
    from . import toolkit                      # 03.12 учебный рукав: бюджет стопа — от кошелька (как и размер сделки)
    eq = toolkit.base(bot, eng.account, eng.prices) or eq
    if eq <= 0:
        return None
    # 01.12 23:34 (обход Центра, «здравый смысл трейдера»): бюджет считался на КАЖДУЮ позицию — у сетки основного
    # 4 лонга по $108 получили стоп ~−63% от цены и вместе 2.8% счёта риска, больше лимита бота 2%. Теперь бюджет
    # бота делится на его открытые позиции: все стопы вместе — не больше GOLD_RISK капитала бота.
    # 03.12 (карточка «Шире, меньше позиций»): первая позиция получала весь бюджет бота (стоп за 10–18% от цены),
    # поздние — крохи (стоп в 0,7% — ближе часового шума). Теперь бюджет — доля GOLDEN_SLOTS мест, не меньше:
    # стопы ровнее, а больше GOLDEN_SLOTS полных позиций лимит риска (risk_room) не пустит.
    n = sum(1 for p in sl.positions.values() if abs(getattr(p, "qty", 0) or 0) > 1e-12)
    from .codex import is_neutral
    if is_neutral(bot):
        # 04.12 А-3: ноги нейтральной книги гасят друг друга (лонг сильных + шорт слабых), риск книги — по парам.
        # Делили на все ноги: у pairs 6 ног по $1650 получали стоп −$17…−20 (1,2% цены, ближе часового шума),
        # лонг-ноги выбивало, книга оставалась одними шортами (02.12 FET, HYPE). Теперь — на число пар.
        n = (n + 1) // 2
    base = gold_risk(eng, bot) * eq / max(n, GOLD_SLOTS, 1)
    return max(base, trade_law_budget(eng, bot))


def trade_law_budget(eng, bot: str) -> float:
    """05.12 «да» Станислава (карточка 13:40 NY «Поднять бюджет золотого стопа тренда до закона сделки 1,5% счёта на
    позицию»): у трендовой семьи ядра (GOLDEN_TRADE_LAW, по умолчанию trend,breakout) в режиме обучения на демо бюджет
    золотого стопа позиции — закон сделки: 1% × learning.trade_k СЧЁТА, а не 2% рукава, поделённые на все позиции
    (тренд $4,8k → $24–48 на позицию, позиции $7–116). Только основной, только демо (learning.on). 0 — не применяется."""
    from . import learning
    names = {x.strip() for x in os.getenv("GOLDEN_TRADE_LAW", "trend,breakout").split(",") if x.strip()}
    if bot not in names or not learning.on() or hasattr(eng, "arena_names"):
        return 0.0
    try:
        eq = float(eng.account.equity(eng.prices) or 0.0)
    except Exception:  # noqa: BLE001
        return 0.0
    return 0.01 * learning.trade_k() * max(eq, 0.0)


def plan_budget(eng, bot: str, coin: str) -> float | None:
    """02.12 (аудит): бюджет золотого стопа ЗАКРЕПЛЯЕТСЯ за позицией при первом расчёте. Раньше он пересчитывался
    каждую минуту: новый вход бота делил бюджет на большее число позиций и молча подтягивал стопы всех старых —
    после выкладки #135 в 23:59–00:01 UTC 1–2.12 на арене так закрылось ~475 позиций на −$12,6 тыс. без движения цены.
    Как у фондов: стоп позиции ставится при входе и сам не сужается; общий риск держат лимиты на новые входы."""
    pl = getattr(eng, "pilot", None)
    plans = getattr(pl, "plans", None) or {}
    p = plans.get(f"{bot}|{coin}")
    if p is None:
        return None
    if not p.get("gold_usd"):
        b = gold_budget(eng, bot)
        if b:
            p["gold_usd"] = b
    return p.get("gold_usd")


def _min_atr(eng, bot: str | None) -> float:
    """Минимальное расстояние стопа в часовых диапазонах: своё у копии арены (атрибут бота gold_min_atr,
    04.12 двойники «стоп 3 / 4,5 шага», П-036), иначе GOLDEN_MIN_ATR."""
    if bot:
        for b in getattr(eng, "bots", None) or ():
            if b.name == bot:
                v = getattr(b, "gold_min_atr", None)
                if v:
                    return float(v)
        # 04.12 общая модель (docs/MODEL_RU.md): своя ширина стопа у каждой семьи — GOLDEN_MIN_ATR_<ОСНОВА>
        # (тренд и пробой держат ход дольше сетки). Нет своей — общая GOLDEN_MIN_ATR.
        base = (getattr(eng, "desk_base", {}).get(bot) or getattr(eng, "bot_base", {}).get(bot, bot)).split("·")[0]
        v = os.getenv(f"GOLDEN_MIN_ATR_{base.upper()}", "")
        try:
            if v and float(v) > 0:
                return float(v)
        except ValueError:
            pass
    return GOLD_MIN_ATR


def gold_floor(eng, coin: str | None, bot: str | None = None) -> float:
    """Минимальное расстояние золотого стопа в $ цены: GOLDEN_MIN_ATR часовых диапазонов монеты (0 — без истории)."""
    k = _min_atr(eng, bot)
    if not coin or k <= 0:
        return 0.0
    try:
        return k * atr_of(eng, coin)
    except Exception:  # noqa: BLE001
        return 0.0


def golden_stop(eng, bot: str, qty: float, avg: float, budget: float | None = None,
                coin: str | None = None) -> float | None:
    """Золотой стоп: цена, на которой убыток позиции = её бюджет (закреплённый за позицией или текущий по боту),
    но не ближе GOLDEN_MIN_ATR часовых диапазонов монеты (03.12). Есть у ЛЮБОЙ позиции.
    None — только если у бота нет капитала (тогда и входить нельзя)."""
    if not qty or not avg:
        return None
    b = budget or gold_budget(eng, bot)
    if not b:
        return None
    d = max(b / abs(qty), gold_floor(eng, coin, bot))
    if GOLD_MAX_DIST > 0:
        d = min(d, avg * GOLD_MAX_DIST)
    return avg - (1 if qty > 0 else -1) * d


def open_risk(eng, bot: str, side: int = 0) -> float:
    """Сколько $ бот потеряет, если все его позиции дойдут до золотых стопов (side ±1 — только позиции этой стороны)."""
    sl = eng.account.sleeves.get(bot)
    if not sl:
        return 0.0
    r = 0.0
    from . import toolkit
    bobj = (next((b for b in getattr(eng, "bots", []) if b.name == bot), None)
            if toolkit.is_school(bot) else None)
    for c, p in sl.positions.items():
        q = getattr(p, "qty", 0) or 0
        if abs(q) <= 1e-12 or (side and q * side < 0):
            continue
        g = golden_stop(eng, bot, q, p.avg, plan_budget(eng, bot, c), c)
        if bobj is not None and g is not None:
            # 03.12 учебный рукав: у шорта отскока и ретеста свой стоп в 2–4% от входа, а риск считался до золотого
            # (до 15%) — четыре позиции съедали весь лимит кошелька. Считаем до ближайшего защитного стопа.
            try:
                g2, _ = protective_stop(eng, bobj, c, q, p.avg)
                if g2 is not None and (g2 - g) * (1 if q > 0 else -1) > 0:
                    g = g2
            except Exception:  # noqa: BLE001
                pass
        if g is not None:
            r += abs(q) * abs(p.avg - g)
    return r


def wallet_room(eng, bot: str, side: int, cap_w: float) -> tuple[float, float]:
    """04.12 аудитор: риск учебного кошелька до стопов. Нейтральная книга (пары, relval, сила против слабости)
    считается по ЧИСТОМУ риску пары — max(риск лонгов, риск шортов), а не сумме ног: ноги гасят друг друга.
    Возвращает (занято $, сколько риска ещё можно добавить заявкой стороны side рукава bot). Лимит кошелька тот же."""
    from . import toolkit
    from .codex import is_neutral
    used, mine = 0.0, None
    try:
        share = max(0.0, min(1.0, float(os.getenv("SCHOOL_SLEEVE_SHARE", "0.5") or 0.5)))
    except ValueError:
        share = 0.5
    for b_ in eng.account.sleeves:
        if not toolkit.is_school(b_):
            continue
        if is_neutral(b_):
            lo, sh = open_risk(eng, b_, 1), open_risk(eng, b_, -1)
            r = max(lo, sh)
            if b_ == bot:
                mine = (r, lo if side > 0 else sh, sh if side > 0 else lo)
        else:
            r = open_risk(eng, b_)
            if b_ == bot:
                mine = (r, r, 0.0)
        used += r
    if mine is None:
        return used, cap_w - used
    r, own, opp = mine
    # 04.12 вызовы №616/617: один рукав (sch_grid_short) занял весь риск кошелька — как в ядре, рукав берёт не больше
    # SCHOOL_SLEEVE_SHARE (50%) риска кошелька, остальное место — рукавам с сигналом. Общий потолок тот же.
    # чистый риск после заявки = max(own + x, opp): нога в сторону меньшей стороны до её выравнивания места не берёт
    lim = min(cap_w - (used - r), share * cap_w if share > 0 else cap_w)
    return used, max(lim - own, opp - own)


def side_cap() -> float:
    """03.12 карточка Станислава «CTA 15%, осторожно»: общий риск ВСЕХ позиций ядра основного одной стороны (все шорты
    или все лонги) до стопов — не больше CORE_SIDE_RISK счёта. В падении монеты ходят вместе, 10 шортов — одна ставка
    (как у «черепах» и CTA-фондов: лимит единиц риска на связанную группу). 0 — выключено."""
    try:
        return max(0.0, float(os.getenv("CORE_SIDE_RISK", "0") or 0))
    except ValueError:
        return 0.0


def side_risk(eng, side: int) -> float:
    """Риск до стопов всех позиций стороны side у рукавов ядра основного (учебный кошелёк — со своим лимитом)."""
    from . import toolkit
    return sum(open_risk(eng, b, side) for b in eng.account.sleeves if not toolkit.is_school(b))


def _balancing_leg(eng, bot: str, sl, q: float, price: float) -> float:
    """04.12 (Станислав: «одна ставка»): нога нейтральной книги, которая ВЫРАВНИВАЕТ книгу (у книги чистый шорт,
    заявка — лонг, и наоборот), риск не добавляет, а снимает: монеты ходят вместе (связь с BTC 0,7–0,9), лонг сильной
    гасит шорты слабых. Её не режем лимитом «нет места для риска» (03.12 sch_strong_weak: шорты BNB/ETH заняли место,
    лонг NEAR отклонён — книга стала одним шортом). Размер — не больше чистого перекоса книги. 0 — не такая нога."""
    from .codex import is_neutral
    if not is_neutral(bot):
        return 0.0
    px = eng.prices or {}
    net = sum((p.qty or 0) * (px.get(c) or p.avg or 0) for c, p in sl.positions.items())
    if net * q >= 0 or not price:
        return 0.0
    return min(1.0, abs(net) / (abs(q) * price))


def risk_room(eng, bot: str, coin: str, q: float, price: float) -> tuple[float, str]:
    """03.12 (карточка «Шире, меньше позиций»): доля заявки, которую можно открыть, чтобы риск всех позиций бота
    до золотых стопов не превысил GOLDEN_BOOK_RISK его капитала. 1.0 — целиком, 0 — отказ; вторым — пояснение."""
    sl = eng.account.sleeves.get(bot)
    if not sl or not q or not price:
        return 1.0, ""
    eq = sl.equity(eng.prices or {coin: price})
    from . import toolkit
    w = toolkit.base(bot, eng.account, eng.prices or {coin: price})
    eq = w or eq                               # 03.12 учебный рукав: лимит риска — от кошелька, не от рукава
    if eq <= 0:
        return 1.0, ""
    cap = book_risk(eng, bot) * eq
    if not w:                                  # 04.12 таргет загрузки: книга рукава ядра — от капитала × load_k
        from . import loadtarget
        cap *= loadtarget.k_of(eng, bot)
    if not w and not hasattr(eng, "arena_names") and os.getenv("BOOK_CEIL_BUDGET", "on").lower() not in ("off", "no", "0"):
        # 05.12 «да» Станислава 13:48 NY (карточка «Мерить потолок риска рукава долей бюджета счёта, а не 4% его
        # капитала»): книга рукава ядра (4% капитала = $193 на весь тренд, 2–3 позиции при свободном бюджете $860) — не
        # потолок; предел — доля капсулы в дневном бюджете книги (закон ≤50%, capsule_var_room), он и VaR капсулы держат
        # риск сверху. Сделка ≤1,5%, день −10%, стопы — без изменений. Откат: BOOK_CEIL_BUDGET=off.
        try:
            from . import riskdial
            cap = max(cap, riskdial.capsule_var_share() * riskdial.core_cap_usd(eng))
        except Exception:  # noqa: BLE001
            pass
    pos = sl.pos(coin)
    q0 = getattr(pos, "qty", 0) or 0
    q0 = q0 if q0 * q > 0 else 0.0                  # встречная заявка закрывает, а не добирает
    fl = gold_floor(eng, coin, bot)
    b = (plan_budget(eng, bot, coin) if q0 else None) or gold_budget(eng, bot) or 0.0
    before = abs(q0) * max(b / abs(q0), fl) if q0 else 0.0
    used = open_risk(eng, bot)
    room = cap - used
    why = (f"риск бота до стопов ${used:.0f} из ${cap:.0f} ({book_risk(eng, bot):.1%} капитала); "
           f"стоп не ближе {GOLD_MIN_ATR:g} часовых диапазонов — позиций меньше")
    need = (fl * (abs(q0) + abs(q)) - before) if fl > 0 else 1e-9 * eq
    if not w and room < need:
        # 04.12 слой 1 динамичных лимитов (riskdial.py): свой лимит бота кончился — заём из простаивающего бюджета
        # счёта, под потолком дневного закона с запасом на гэп; законы сделки и позиции не меняются
        try:
            from . import riskdial
            ex, ewhy = riskdial.pool_extra(eng, bot, cap, eq, coin)
            if ex > 0:
                riskdial.note_loan(eng, bot, max(0.0, min(need, room + ex) - max(room, 0.0)))
                room += ex
                riskdial.note(eng, bot, coin, "пул", ewhy)
        except Exception as e_:  # noqa: BLE001 — пул не должен ломать проверку
            print(f"riskdial pool error: {type(e_).__name__}: {e_}", flush=True)
    from . import riskdial as _rd
    wvar = bool(w) and _rd.wallet_var_on(eng)
    if wvar:
        # 04.12 карта конфликтов аудитора: потолок кошелька — доля общего VaR счёта, владелец один (riskdial)
        try:
            add = (fl * abs(q)) if fl > 0 else (gold_budget(eng, bot) or 0.0)
            ok, wwhy = _rd.wallet_var_room(eng, bot, coin, 1 if q > 0 else -1, add, abs(q) * price)
            if ok < add - 1e-9:
                if fl <= 0:
                    k0 = max(0.0, ok / add) if add > 0 else 1.0
                    if k0 <= 0 and _balancing_leg(eng, bot, sl, q, price) > 0:
                        return _balancing_leg(eng, bot, sl, q, price), ""
                    return k0, wwhy
                if ok < room:
                    room, why = ok, wwhy
        except Exception as e_:  # noqa: BLE001 — потолок не должен ломать проверку
            print(f"riskdial wallet error: {type(e_).__name__}: {e_}", flush=True)
    elif w:                                   # и общий риск всех учебных рукавов — не больше SCHOOL_BOOK_RISK кошелька
        cap_w = toolkit.book_risk() * w
        used_w, room_w = wallet_room(eng, bot, 1 if q > 0 else -1, cap_w)
        if room_w < room:
            room = room_w
            why = (f"риск учебного кошелька до стопов ${used_w:.0f} из ${cap_w:.0f} "
                   f"({toolkit.book_risk():.0%} кошелька, один рукав ≤ половины; пары — по чистому риску)")
    elif side_cap() > 0 and getattr(eng, "arena_names", None) is None:
        sd = 1 if q > 0 else -1
        acc_eq = eng.account.equity(eng.prices or {coin: price})
        cap_s, used_s = side_cap() * acc_eq, side_risk(eng, sd)
        if cap_s - used_s < room:
            room = cap_s - used_s
            why = (f"риск всех {'лонгов' if sd > 0 else 'шортов'} ядра до стопов ${used_s:.0f} из ${cap_s:.0f} "
                   f"({side_cap():.0%} счёта): связанные монеты — одна ставка")
    if room > 1e-9 * eq:
        # 04.12 общий потолок открытого риска ядра (riskdial.core_room): сумма стопов всех ботов ≤ −3% дня минус убыток
        # дня; встречные позиции — по чистому риску / σ книги. Нужен для плеча 200–300% (книга бота до BOOK_RISK_MAX)
        try:
            from . import riskdial
            add = (fl * abs(q)) if fl > 0 else (gold_budget(eng, bot) or 0.0)
            # 04.12 сверка правил, п.2: закон «≤50% на стратегию» — по капсулам (семья тренда — одна ставка)
            ok, cwhy = riskdial.capsule_var_room(eng, bot, coin, 1 if q > 0 else -1, add, abs(q) * price)
            if ok < add - 1e-9:
                if fl <= 0:
                    k0 = max(0.0, ok / add) if add > 0 else 1.0
                    if k0 <= 0 and _balancing_leg(eng, bot, sl, q, price) > 0:
                        return _balancing_leg(eng, bot, sl, q, price), ""
                    return k0, cwhy
                room, why = min(room, ok), cwhy
            ok, cwhy = riskdial.core_room(eng, bot, coin, 1 if q > 0 else -1, add, abs(q) * price)
            if ok < add - 1e-9:
                if fl <= 0:
                    return (max(0.0, ok / add) if add > 0 else 1.0), cwhy
                room, why = min(room, ok), cwhy
        except Exception as e_:  # noqa: BLE001 — потолок не должен ломать проверку
            print(f"riskdial core error: {type(e_).__name__}: {e_}", flush=True)
    if room <= 1e-9 * eq:
        k_bal = _balancing_leg(eng, bot, sl, q, price)
        if k_bal > 0:
            return k_bal, ""
        return 0.0, why
    if fl <= 0:                                      # без истории стоп считается от бюджета — его хватает
        return 1.0, ""
    # риск позиции после входа = max(бюджет, объём × мин. расстояние); бюджет урезается до свободного места,
    # а объём — до того, при котором риск на мин. расстоянии влезает в место
    q_max = (before + room) / fl - abs(q0)
    k = min(1.0, max(0.0, q_max / abs(q)))
    if not w and getattr(eng, "arena_names", None) is None:
        # 04.12 аудитор: множитель загрузки (load_k) не поднимает риск одной сделки выше 1% счёта (Р-9)
        from . import loadtarget
        if loadtarget.k_of(eng, bot) > 1:
            acc_eq = eng.account.equity(eng.prices or {coin: price})
            k_tr = loadtarget.trade_risk_max() * acc_eq / (fl * abs(q))     # учебный режим — learning.trade_k()
            if k_tr < k:
                return max(0.0, k_tr), (f"риск сделки до стопа ≤ {loadtarget.trade_risk_max() * 100:g}% счёта "
                                        f"(множитель загрузки ×{loadtarget.k_of(eng, bot):g})")
    return k, ("" if k >= 1 else why)


def protective_stop(eng, b, coin: str, qty: float, avg: float) -> tuple[float | None, str]:
    """Ближайший к цене защитный уровень: стоп бота или золотой стоп мозга (для стоп-дублёра и плана)."""
    g = golden_stop(eng, b.name, qty, avg, plan_budget(eng, b.name, coin), coin)
    try:
        bs = b.guard_stop(coin, qty)
    except Exception:  # noqa: BLE001
        bs = None
    d = 1 if qty > 0 else -1
    lv, src = (float(bs), "стоп бота") if bs and (g is None or (bs - g) * d >= 0) else (g, "золотой стоп мозга")
    # 05.12 чекап (SOL/INJ: шорт пробоя +9–10%, в плане «безубыток» сработал, а защитный уровень — исходный стоп выше
    # входа). Класс «правило сработало, стоп не сдвинулся»: безубыток пилота жил только в проверке по закрытию часа,
    # сторож и риск до стопа его не видели. Как у фондов: после переноса стоп в безубыток — это и есть стоп позиции.
    # Только когда мозг правило применяет (_acts): в тени уровень не двигаем.
    try:
        pl = getattr(eng, "pilot", None)
        p = pl.plans.get(pl.key(b.name, coin)) if pl is not None else None
        if p and "безубыток" in (p.get("fired") or {}) and p.get("be") and int(p.get("side") or d) == d \
                and pl._acts(eng, p, "стоп в безубыток"):
            be = float(p["be"])
            if lv is None or (be - lv) * d > 0:
                lv, src = be, "безубыток плана мозга"
    except Exception:  # noqa: BLE001 — защитный уровень не должен падать из-за плана
        pass
    return lv, src


# ---------------- критик ----------------
def critic(eng, coin: str, sign: int, price: float, votes: list | None = None) -> list[str]:
    """Доводы против входа. Пустой список — возражений нет."""
    out = []
    against = [d for d, v, _ in (votes or []) if v < 0 and d != "критик"]
    if against:
        out.append("против: " + ", ".join(against))
    a = atr_of(eng, coin)
    h = list(eng.hist.get(coin) or [])
    if a and len(h) >= CHASE_H:
        run = (price - h[-CHASE_H].open) * sign
        if run >= CHASE_ATR * a:
            out.append(f"догоняем: монета уже прошла {run / a:.1f} диапазона за {CHASE_H} ч в нашу сторону")
    if a and price and a / price > HIGH_VOL:
        out.append(f"высокая волатильность {a / price:.1%}/ч — стоп может выбить шумом")
    return out


def critic_vote(objections: list[str]) -> tuple[int, str]:
    if not objections:
        return 1, "возражений нет"
    if len(objections) >= 2:
        return -1, "; ".join(objections)
    return 0, objections[0]


# ---------------- план ----------------
def make_plan(eng, did: str, bot: str, coin: str, sign: int, price: float, reason: str,
              objections: list[str], act: bool) -> dict:
    a = atr_of(eng, coin) or price * 0.01
    return {"id": did, "bot": bot, "coin": coin, "side": sign, "entry": price, "atr": a, "opened": eng.now or 0,
            "reason": (reason or "")[:200], "critic": objections, "best": 0.0, "fired": {}, "act": act,
            "be": price * (1 + sign * 0.002)}


def plan_text(p: dict) -> str:
    s, e, a = p["side"], p["entry"], p["atr"]
    side = "лонг" if s > 0 else "шорт"
    lines = [f"📋 План сделки {p['id']}: {p['bot']} {side} {p['coin']} по {e:.6g} "
             f"(1 диапазон = {a / e:.2%})" + ("" if p["act"] else " — веду в тени: пишу, что сделал бы"),
             f"   почему: {p['reason'] or 'сигнал бота'}",
             "   критик: " + ("; ".join(p["critic"]) if p["critic"] else "возражений нет"),
             *([f"   опыт: {p['hint']}"] if p.get("hint") else []),
             *([p["decision"]] if p.get("decision") else []),
             "   цель: взять максимум реально достижимого — каждый шаг ведения сверяю с этим, итог оценю при закрытии",
             "   смотрим: ход в диапазонах, ширину рынка, режим, время в позиции",
             f"   если {e + s * BE_ATR * a:.6g} (+{BE_ATR:g} диап.) — стоп в безубыток {p['be']:.6g}",
             f"   если {e - s * CUT_ATR * a:.6g} (−{CUT_ATR:g} диап.) и рынок против — закрыть",
             f"   если {STALL_H} ч без хода и в минусе — закрыть; если была +{GIVE_ATR:g} и вернулась к +{GIVE_BACK_TO:g} — закрыть",
             f"   +{PART_ATR:g} диап. — зафиксировать половину, остаток вести скользящим стопом (−{TRAIL_ATR:g} диап. от пика)",
             f"   замок прибыли: пока растёт — держу; прибыль ≥ {LOCK_FEE_X:g} комиссий и отдали {LOCK_GIVE:.0%} пика "
             f"(или разворот {LOCK_TURN} мин) — фиксирую в плюс после комиссий, бот может войти снова",
             f"   золотой стоп: убыток не больше {GOLD_RISK:.0%} капитала бота (свой потолок у бота — GOLDEN_RISK_<БОТ>) — действует ВСЕГДА, даже если у бота стопа нет"]
    return "\n".join(lines)


class Pilot:
    def __init__(self, state_dir: Path | None, persist: bool = False):
        self.dir = Path(state_dir) if state_dir else None
        self.persist = persist and self.dir is not None
        self.plans: dict[str, dict] = {}
        self.stats = {"acted": 0, "shadow": 0, "helped": 0, "hurt": 0, "value": 0.0, "golden": 0, "adopted": 0,
                      "rules": {}}
        self.forks: list[dict] = []                     # развилки: решение и его альтернатива, сверка через 1 и 6 ч
        self.pause: dict[str, float] = {}               # бот|монета → до какого времени входы закрыты
        self.peer = None                                  # ведущий арены: его тени решают, что включить на основном
        if self.persist:
            try:
                d = json.loads((self.dir / "plans.json").read_text())
                self.plans, self.stats = d.get("plans", {}), {**self.stats, **d.get("stats", {})}
                self.stats.setdefault("rules", {})
                self.pause = d.get("pause", {})
                self.forks = d.get("forks", [])
            except (OSError, ValueError):
                pass
            # Пустой основной счёт (пауза, нет позиций) не должен выглядеть как «мозг не ведёт позиции»:
            # файлы планов и летописи создаются сразу при запуске, а не только на первой сделке.
            if not (self.dir / "plans.json").exists():
                self.save()
            if not (self.dir / "chronicle.csv").exists():
                from .playbook import note
                note(self.dir, datetime.now(timezone.utc).timestamp(), "мозг", "запуск", "летопись начата")

    @staticmethod
    def key(bot, coin) -> str:
        return f"{bot}|{coin}"

    def save(self, force: bool = False) -> None:
        """03.12: не чаще раза в SAVE_MIN_S секунд (plans.json арены ~6 МБ, план пишется на каждый вход). Остальное — flush()."""
        if not self.persist:
            return
        from .efficiency import save_min_s
        t = time.monotonic()
        if not force and t - getattr(self, "_saved_at", float("-inf")) < save_min_s():
            self._dirty = True
            return
        self._saved_at, self._dirty = t, False
        try:
            tmp = self.dir / "plans.tmp"
            tmp.write_text(json.dumps({"plans": self.plans, "stats": self.stats, "pause": self.pause, "forks": self.forks[-500:]}, ensure_ascii=False))
            tmp.replace(self.dir / "plans.json")
        except OSError as e:
            print(f"plans.json write failed: {e}", flush=True)

    def flush(self) -> None:
        if getattr(self, "_dirty", False):
            self.save()

    def log(self, now, p, event, price, acted, value="", note=""):
        if not self.persist:
            return
        f = self.dir / "pilot_log.csv"
        try:
            new = not f.exists()
            with f.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(LOG_HEAD)
                w.writerow([_iso(now), p["id"], p["bot"], p["coin"], "лонг" if p["side"] > 0 else "шорт", event,
                            f"{price:.6g}", "да" if acted else "тень", value if value == "" else f"{value:.2f}", note])
        except OSError as e:
            print(f"pilot_log write failed: {e}", flush=True)
        from . import playbook                      # летопись: мозг фиксирует каждое своё действие
        playbook.note(self.dir, now, "Мозг (ведущий позиции)", event,
                      f"{p['bot']} {p['coin']} {'лонг' if p['side'] > 0 else 'шорт'} по {price:.6g}, "
                      f"{'сделал' if acted else 'в тени'}{'; ' + note if note else ''}")

    def promoted(self) -> set:
        """Правила ведения, доказавшие пользу в тени на арене (PROMO_N+ проверок, польза > 0, правы ≥ PROMO_WIN).
        Мозг включает их на основном САМ и сам снимает, если тени арены перестали показывать пользу."""
        src = self.peer.stats.get("rules", {}) if self.peer is not None else {}
        return {r for r, x in src.items()
                if x.get("n", 0) >= PROMO_N and x.get("value", 0) > 0 and x.get("helped", 0) / x["n"] >= PROMO_WIN}

    def school(self, base: str, rule: str) -> dict:
        """Запрос в Центр обучения перед каждым решением в сделке: живой опыт «бот × правило» (свой и арены)
        и история. Опыт обновляется в момент закрытия сделки — следующее решение уже его видит."""
        n = helped = 0
        val = 0.0
        for src in (self.stats.get("rules", {}),) + ((self.peer.stats.get("rules", {}),) if self.peer is not None else ()):
            x = src.get(f"{base}|{rule}")
            if x:
                n, helped, val = n + x["n"], helped + x["helped"], val + x["value"]
        return {"n": n, "helped": helped, "value": round(val, 2), "prior": prior(base, rule)}

    def _acts(self, eng, p: dict, rule: str) -> bool:
        """Мозг решает через Центр обучения: доказанное тенями — делать; опыт или история против — не делать."""
        base = self._base(eng, p["bot"]).split("·")[0]
        sc = self.school(base, rule)
        p.setdefault("school", {})[rule] = sc
        if f"{base}|{rule}" in self.promoted():
            return True                                   # живые тени арены доказали пользу — главнее истории
        if sc["n"] >= SCHOOL_MIN and sc["value"] < 0 and sc["helped"] / sc["n"] < 0.5:
            return False                                  # свой живой опыт против — урок применён сразу
        if sc["prior"] is not None and sc["prior"] < 0 and sc["n"] < PROMO_N:
            return False
        from .ddbasis import is_trend as _is_tr
        if rule == "стоп в безубыток" and _is_tr(base) and os.getenv("PILOT_BE_LIVE", "on").lower() not in ("off", "no", "0"):
            # 05.12 сервер (SOL/INJ шорт +$65/+$48 при стопе за входом, правило в тени): после хода +BE_ATR безубыток
            # — защита, а не ставка; живёт у трендовых (тренд, пробой, CTA, пирамида, охотники), кроме случая, когда свой
            # живой опыт или история бота против (выше). Сетка и лесенка — лоты усреднения, им безубыток вредит.
            return True
        return bool(p["act"])

    def _lock_acts(self, eng, p: dict) -> bool:
        """Замок прибыли действует сам: на арене у копий-пилотов, на основном — PROFIT_LOCK_MAIN (по просьбе Станислава 02.12).
        Опыт против (10+ живых проверок, вред и правы меньше половины) — мозг перестаёт его применять этому боту."""
        base = self._base(eng, p["bot"]).split("·")[0]
        sc = self.school(base, "замок прибыли")
        p.setdefault("school", {})["замок прибыли"] = sc
        if sc["n"] >= SCHOOL_MIN and sc["value"] < 0 and sc["helped"] / sc["n"] < 0.5:
            return False
        if hasattr(eng, "arena_names"):
            return bool(p["act"])
        return _on("PROFIT_LOCK_MAIN", "off") or bool(p["act"])

    def lock_give(self, eng, bot: str, coin: str) -> float | None:
        try:                                   # порог отдачи от мозга: директива «lock=0.25» на бота/монету
            from . import directives
            v = directives.get(eng).lock(eng.now or 0, bot, coin) if hasattr(eng, "cfg") else None
        except Exception:  # noqa: BLE001
            v = None
        return v or LOCK_GIVE_BASE.get(self._base(eng, bot).split("·")[0].split("_")[0])

    def _base(self, eng, bot: str) -> str:
        return getattr(eng, "desk_base", {}).get(bot) or getattr(eng, "bot_base", {}).get(bot, bot)

    def _adopt(self, eng, coin: str, price: float) -> bool:
        """Позиция без плана (открыта до запуска, доборами или снаружи) — мозг берёт её под контроль сразу."""
        got = False
        for b in getattr(eng, "bots", []):
            sl = eng.account.sleeves.get(b.name)
            pos = sl.pos(coin) if sl else None
            if not pos or not pos.qty or self.key(b.name, coin) in self.plans:
                continue
            sign = 1 if pos.qty > 0 else -1
            main_act = not hasattr(eng, "arena_names") and _on("PILOT_MAIN", "off")
            p = make_plan(eng, f"П-{b.name}-{coin}", b.name, coin, sign, pos.avg or price,
                          "позиция без плана — мозг взял её под контроль", [], bool(getattr(b, "pilot", False)) or main_act)
            self.plans[self.key(b.name, coin)] = p
            self.stats["adopted"] = self.stats.get("adopted", 0) + 1
            self.log(eng.now, p, "взял под контроль", price, p["act"])
            got = True
        return got

    FORK_H = (1, 6)

    def _fork(self, eng, p: dict, rule: str, price: float, qty: float, acted: bool, kind: str = "выйти") -> None:
        """Развилка: мозг выбрал «выйти» (или выйти в тени). Тень альтернативы «держать» сверяется с ценой
        через 1 и 6 ч: прав ли был выход. Так учится каждое решение, а не только итог сделки."""
        self.forks.append({"plan": p["id"], "bot": p["bot"], "coin": p["coin"], "side": p["side"], "rule": rule,
                           "price": price, "qty": qty, "t": eng.now or 0, "acted": acted, "left": list(self.FORK_H),
                           "kind": kind})

    def _resolve_forks(self, eng, coin: str, px: float) -> bool:
        from . import playbook
        now, changed = eng.now or 0, False
        for f in self.forks:
            if f["coin"] != coin:
                continue
            for h in list(f["left"]):
                if now < f["t"] + h * 3600:
                    continue
                f["left"].remove(h)
                v = (f["price"] - px) * f["qty"]            # + = выйти было правильно (цена ушла против позиции)
                if f.get("kind") == "добрать":
                    v = -v                                  # + = добор был бы прав (цена ушла в сторону позиции)
                r = self.stats.setdefault("forks", {}).setdefault(f"{f['rule']}|{h}", {"n": 0, "right": 0, "usd": 0.0})
                r["n"] += 1
                r["right"] += v > 0
                r["usd"] = round(r["usd"] + v, 2)
                changed = True
                if self.persist:
                    playbook.record(self.dir, now, "арена" if hasattr(eng, "arena_names") else "основной",
                                    f"{self._base(eng, f['bot']).split('·')[0]} {'лонг' if f['side'] > 0 else 'шорт'}: "
                                    f"{f['rule']} (развилка, {h} ч)", f.get("kind", "выйти") + ("" if f["acted"] else " (тень)"),
                                    f["acted"], v, "прав" if v > 0 else "ошибся")
        n0 = len(self.forks)
        self.forks = [f for f in self.forks if f["left"]]
        return changed or len(self.forks) != n0

    def _situations(self, eng, p: dict, pos, bar) -> bool:
        """Мозг сам видит ситуацию позиции (actions.detect) и на каждую новую заводит развилку на рекомендованное
        действие: так копится статистика «ситуация × действие → $», по которой мозг потом выбирает сам."""
        from . import actions
        try:
            sits = actions.detect(eng, p, bar, p.get("last_px"))
        except Exception as ex:  # noqa: BLE001 — распознавание не мешает ведению
            print(f"situations error: {type(ex).__name__}: {ex}", flush=True)
            sits = []
        p["last_px"] = bar.close
        p["sit"] = sits
        seen = p.setdefault("sit_seen", {})
        now, changed = eng.now or 0, False
        for sit in sits:
            if now - seen.get(sit, -1e18) < 3600:
                continue
            seen[sit] = now
            changed = True
            name, _, _, rec, _ = actions.SITUATIONS[sit]
            self.log(now, p, f"ситуация: {name}", bar.close, False, note=actions.advice(sit))
            if rec in ("cut_half", "exit_now"):
                q = pos.qty * (0.5 if rec == "cut_half" else 1.0)
                self._fork(eng, p, f"{name} → {actions.TOOLS[rec][1]}", bar.close, q, False)
            elif sit == "accel_for":                # пирамида: добор 50% копится в тени
                self._fork(eng, p, f"{name} → {actions.TOOLS['add_pyramid'][1]}", bar.close, 0.5 * pos.qty, False,
                           kind="добрать")
        return changed

    def _golden(self, eng, p: dict, pos, bar) -> bool:
        """Золотой стоп: действует всегда, на основном и арене, у всех ботов. True — позиция закрыта."""
        if not p.get("gold_usd"):
            p["gold_usd"] = gold_budget(eng, p["bot"])
        g = golden_stop(eng, p["bot"], pos.qty, pos.avg, p.get("gold_usd"), p["coin"])
        if g is None:
            return False
        p["stop"] = g
        s = 1 if pos.qty > 0 else -1
        hit = bar.low <= g if s > 0 else bar.high >= g
        if not hit:
            return False
        px = min(g, bar.open) if s > 0 else max(g, bar.open)
        r = gold_risk(eng, p["bot"])
        q0 = pos.qty
        eng.account.close(p["bot"], p["coin"], px, f"мозг: золотой стоп {p['id']} — убыток дошёл до {r:.1%} капитала бота")
        self.pause[self.key(p["bot"], p["coin"])] = (eng.now or 0) + GOLD_PAUSE_H * 3600
        bobj = next((b for b in eng.bots if b.name == p["bot"]), None)
        if isinstance(getattr(bobj, "st", None), dict):
            keep = {k: v for k, v in bobj.st.get(p["coin"], {}).items() if k in ("cool_until", "day", "losses")}
            keep["cool_until"] = max(keep.get("cool_until", 0), (eng.now or 0) + GOLD_PAUSE_H * 3600)
            bobj.st[p["coin"]] = keep
        self._fork(eng, p, "золотой стоп", px, q0, True)
        self.report(eng, p, px, "золотой стоп мозга")
        self.stats["golden"] = self.stats.get("golden", 0) + 1
        self.log(eng.now, p, "золотой стоп", px, True, note=f"убыток {r:.1%} капитала бота, пауза {GOLD_PAUSE_H:g} ч")
        if eng.persist and not hasattr(eng, "arena_names"):
            eng.events.append(f"🛑 Мозг: золотой стоп {p['bot']} {p['coin']} по {px:.6g} — убыток дошёл до "
                              f"{r:.1%} капитала бота. Монета у бота на паузе {GOLD_PAUSE_H:g} ч.")
        return True

    # вызывает мозг, когда одобрил вход в новую позицию
    def open(self, eng, did, bot, coin, sign, price, reason, objections, decision: str | None = None) -> dict:
        bobj = next((b for b in getattr(eng, "bots", []) if b.name == bot), None)
        main_act = not hasattr(eng, "arena_names") and _on("PILOT_MAIN", "off")
        act = bool(getattr(bobj, "pilot", False)) or main_act
        p = make_plan(eng, did, bot, coin, sign, price, reason, objections, act)
        if decision:
            p["decision"] = decision
        try:                                   # опыт эффективности этого бота — в план, мозг видит его до входа
            b = self._effbook(eng)
            h = b.hint(self._base(eng, bot).split("·")[0], "лонг" if sign > 0 else "шорт") if b is not None else ""
            if h:
                p["hint"] = h
        except Exception:  # noqa: BLE001
            pass
        self.plans[self.key(bot, coin)] = p
        self.log(eng.now, p, "план", price, act, note="; ".join(objections))
        if eng.persist and not hasattr(eng, "arena_names"):
            eng.events.append(plan_text(p))
        self.save()
        return p

    def _effbook(self, eng):
        """Книга эффективности (efficiency.py): своя, а у основного при малом опыте — арены (там сделок больше)."""
        b = getattr(eng, "effbook", None)
        if b is None and hasattr(eng, "effbook_get"):
            b = eng.effbook_get()
        return b

    def trail_for(self, eng, bot: str, coin: str | None = None) -> float:
        """Ширина скользящего стопа: мозг учится на «вышли рано» / «отдали прибыль» этого бота."""
        base = self._base(eng, bot).split("·")[0]
        try:                                   # директива Центра «trail=…» главнее выученной ширины
            from . import directives
            v = directives.get(eng).trail(eng.now or 0, bot, coin or "*") if hasattr(eng, "cfg") else None
            if v:
                return v
        except Exception:  # noqa: BLE001
            pass
        for e in (eng, getattr(self, "peer_eng", None)):
            b = self._effbook(e) if e is not None else None
            if b is not None and b.stats(b.rows(base))["n"] >= 10:
                return b.trail(base, TRAIL_ATR)
        return TRAIL_ATR

    def _market_against(self, eng, sign) -> str:
        side = 0
        why = ""
        try:
            side, why = eng.brain._breadth()
        except Exception:  # noqa: BLE001
            pass
        if side and side * sign < 0:
            return f"ширина рынка против: {why}"
        desk = getattr(getattr(eng, "desk", None), "state", 0) if getattr(eng, "v2", False) else getattr(eng, "mkt", 0)
        if desk and desk * sign < 0:
            return "режим рынка против"
        return ""

    def on_bar(self, eng, coin: str, bar) -> None:
        """Каждая минута: ведём все планы по этой монете."""
        changed = self._adopt(eng, coin, bar.close)
        if self.forks and self._resolve_forks(eng, coin, bar.close):
            changed = True
        for k, p in list(self.plans.items()):
            if p["coin"] != coin:
                continue
            sl = eng.account.sleeves.get(p["bot"])
            pos = sl.pos(coin) if sl else None
            s, e, a = p["side"], p["entry"], p["atr"] or 1e-12
            if not pos or not pos.qty or (pos.qty > 0) != (s > 0):
                self._finish(eng, p, bar.close)
                del self.plans[k]
                changed = True
                continue
            p["qty"] = pos.qty
            if self._golden(eng, p, pos, bar):
                del self.plans[k]
                changed = True
                continue
            fav = (bar.high - e) * s if s > 0 else (e - bar.low)
            p["best"] = max(p["best"], fav / a)
            now_g = (bar.close - e) * s / a
            age_h = ((eng.now or 0) - p["opened"]) / 3600
            if self._situations(eng, p, pos, bar):
                changed = True
            fire = None
            tk = trend_k(self._base(eng, p["bot"]).split("·")[0])
            # у трендовых рукавов при TREND_MGMT_K>1 замок не работает: хвост ведёт скользящий стоп по дневной шкале (CTA)
            if self._base(eng, p["bot"]).split("·")[0] not in LOCK_SKIP and tk == 1.0:   # замок первым: фиксирует в плюс раньше безубытка
                fire = lock_check(p, pos.qty, pos.avg or e, bar, getattr(eng.account, "taker", 0.0006),
                                  self.lock_give(eng, p["bot"], coin))
            if "безубыток" not in p["fired"] and p["best"] >= BE_ATR * tk:
                p["fired"]["безубыток"] = {"price": bar.close, "t": eng.now}
                self.log(eng.now, p, "безубыток", bar.close, p["act"], note=f"ход +{p['best']:.1f} диап.")
                changed = True
            if fire is not None:
                pass
            elif "безубыток" in p["fired"] and (bar.close - p["be"]) * s <= 0:
                fire = ("стоп в безубыток", f"была в плюсе +{p['best']:.1f} диап., вернулась к входу")
            elif (bar.close - e) * s <= -CUT_ATR * a:
                why = self._market_against(eng, s)
                if why:
                    fire = ("тезис отменён", f"−{CUT_ATR:g} диап. и {why}")
            if fire is None and age_h >= STALL_H and p["best"] < STALL_MIN_ATR and now_g < 0:
                fire = ("застой", f"{age_h:.0f} ч без хода, в минусе")
            if fire is None and p["best"] >= GIVE_ATR * tk and now_g <= GIVE_BACK_TO * tk:
                fire = ("отдаёт прибыль", f"была +{p['best']:.1f} диап., сейчас {now_g:+.1f}")
            # частичная фиксация и скользящий стоп за прибылью (не для сетки и лесенки — у них лоты)
            # 05.12: CTA-фонды у тренда частичную прибыль не берут — только стоп за пиком (люстра стратегии);
            # при TREND_MGMT_K>1 трендовым рукавам частичная фиксация пилота не нужна
            if self._base(eng, p["bot"]).split("·")[0] not in NO_PART and tk == 1.0:
                part = p["fired"].get("частичная фиксация")
                if part:
                    pk = max(p.get("peak", e), bar.high) if s > 0 else min(p.get("peak", e), bar.low)
                    p["peak"] = pk
                    tw = self.trail_for(eng, p["bot"], coin)
                    tw = tw * tk
                    trail = pk - s * tw * a
                    if fire is None and (bar.close - trail) * s <= 0:
                        fire = ("скользящий стоп", f"остаток: −{tw:g} диап. от пика {pk:.6g}")
                elif fire is None and p["best"] >= PART_ATR * tk:
                    half = pos.qty * PART_SHARE
                    p["fired"]["частичная фиксация"] = {"price": bar.close, "t": eng.now, "qty": half}
                    p["peak"] = bar.high if s > 0 else bar.low
                    changed = True
                    fee = abs(half) * bar.close * getattr(eng.account, "taker", 0.0006)
                    acts = self._acts(eng, p, "частичная фиксация")
                    self._fork(eng, p, "частичная фиксация", bar.close, half, acts)
                    if acts:
                        p["fired"]["частичная фиксация"]["acted"] = True
                        eng.account.fill(p["bot"], coin, -half, bar.close, False,
                                         f"мозг по плану {p['id']}: зафиксировал половину на +{p['best']:.1f} диап.")
                        self.stats["acted"] += 1
                        self.log(eng.now, p, "частичная фиксация", bar.close, True, note=f"комиссия ≈{fee:.2f}$")
                        if eng.persist and not hasattr(eng, "arena_names"):
                            eng.events.append(f"💰 Мозг: {p['bot']} {coin} +{p['best']:.1f} диап. — зафиксировал половину "
                                              f"по {bar.close:.6g}, остаток веду скользящим стопом.")
                    else:
                        self.stats["shadow"] += 1
                        self.log(eng.now, p, "частичная фиксация", bar.close, False, note=f"комиссия ≈{fee:.2f}$")
            if fire is None or fire[0] in p["fired"]:
                continue
            q_ev = pos.qty
            part = p["fired"].get("частичная фиксация")
            if fire[0] == "скользящий стоп" and part and not part.get("acted"):
                q_ev = pos.qty - part["qty"]          # в тени половина уже «зафиксирована»
            p["fired"][fire[0]] = {"price": bar.close, "t": eng.now, "qty": q_ev}
            changed = True
            acts = self._lock_acts(eng, p) if fire[0] == "замок прибыли" else self._acts(eng, p, fire[0])
            self._fork(eng, p, fire[0], bar.close, q_ev, acts)
            if acts:
                eng.account.close(p["bot"], coin, bar.close, f"мозг по плану {p['id']}: {fire[0]} — {fire[1]}")
                bobj = next((b for b in eng.bots if b.name == p["bot"]), None)
                if isinstance(getattr(bobj, "st", None), dict):
                    bobj.st[coin] = {}
                self.stats["acted"] += 1
                self.log(eng.now, p, fire[0], bar.close, True, note=fire[1])
                self.report(eng, p, bar.close, f"закрыл мозг: {fire[0]}")
                if eng.persist and not hasattr(eng, "arena_names"):
                    eng.events.append(f"🧭 Мозг закрыл {p['bot']} {coin} по плану {p['id']}: {fire[0]} — {fire[1]}.")
                del self.plans[k]
            else:
                self.stats["shadow"] += 1
                self.log(eng.now, p, fire[0], bar.close, False, note=fire[1])
                if eng.persist and not hasattr(eng, "arena_names"):
                    eng.events.append(f"🧭 План {p['id']} ({p['bot']} {coin}): сработало «{fire[0]}» — {fire[1]}. "
                                      f"Закрыл бы по {bar.close:.6g}; спрашиваю размышление мозга, итог сравню.")
                    th = getattr(eng, "thinker", None)
                    if th is not None:                 # сложный случай: позиция основного против плана → думаем
                        th.ask("позиция против плана", f"{p['id']}:{fire[0]}",
                               f"Открытая позиция основного счёта: {p['bot']} {'лонг' if s > 0 else 'шорт'} {coin}, "
                               f"вход {e:.6g}, сейчас {bar.close:.6g} ({now_g:+.1f} диапазона, 1 диапазон = {a / e:.2%}), "
                               f"лучший ход +{p['best']:.1f}, в позиции {age_h:.1f} ч.\nПлан: {plan_text(p)}\n"
                               f"Ситуации сейчас: {sit_names(p)}.\n"
                               f"Сработало: {fire[0]} — {fire[1]}. Держать или закрыть сейчас?",
                               eng.now or 0, {"bot": p["bot"], "coin": coin, "qty": pos.qty})
        if changed:
            self.save()

    def report(self, eng, p: dict, px: float, how: str, shadow: dict | None = None) -> dict:
        """Отчёт мозга о своих решениях по закрытой сделке → Центр обучения (brain_reports.csv, летопись, журнал опыта).
        Что решил на каждой развилке, что показали тени, что надо было. Опыт уже в учёте — следующее решение его видит."""
        import time as _t
        t0 = _t.perf_counter()
        s, e, a = p["side"], p["entry"], p["atr"] or 1e-12
        res = (px - e) * s / a
        shadow = shadow or {}
        best = max(shadow.items(), key=lambda kv: kv[1]) if shadow else None
        need = (f"надо было: {best[0]} ({best[1]:+.2f}$)" if best and best[1] > 0
                else "решения мозга верны: теневые альтернативы не лучше")
        decided = [f"{ev}: {'сделал' if f.get('acted') or p['act'] else 'в тени'}" for ev, f in p["fired"].items()]
        rep = {"time_utc": _iso(eng.now or 0), "plan": p["id"], "bot": p["bot"], "base": self._base(eng, p["bot"]),
               "coin": p["coin"], "side": "лонг" if s > 0 else "шорт", "entry": f"{e:.6g}", "exit": f"{px:.6g}",
               "result_atr": round(res, 2), "best_atr": round(p.get("best", 0.0), 2),
               "hours": round(((eng.now or 0) - p["opened"]) / 3600, 1), "how": how,
               "critic": "; ".join(p.get("critic") or []) or "нет", "situations": ", ".join(p.get("sit_seen", {})) or "обычная",
               "decisions": "; ".join(decided) or "вёл по плану без срабатываний",
               "shadows": "; ".join(f"{k} {v:+.2f}$" for k, v in shadow.items()) or "нет", "lesson": need}
        if self.persist:
            from . import playbook
            f = self.dir / "brain_reports.csv"
            try:
                new = not f.exists()
                with f.open("a", newline="") as fh:
                    w = csv.DictWriter(fh, fieldnames=list(rep))
                    if new:
                        w.writeheader()
                    w.writerow(rep)
            except OSError as ex:
                print(f"brain_reports write failed: {ex}", flush=True)
            playbook.note(self.dir, eng.now or 0, "Мозг → Центр обучения", f"отчёт по сделке {p['id']}",
                          f"{rep['bot']} {rep['coin']} {rep['side']}: {how}, итог {res:+.1f} диап.; {need}")
            if not hasattr(eng, "arena_names"):
                eng.events.append(f"📝 Отчёт мозга по сделке {p['id']} ({rep['bot']} {rep['coin']} {rep['side']}): {how}, "
                                  f"итог {res:+.1f} диап., лучший ход +{rep['best_atr']:.1f}; решения: {rep['decisions']}; "
                                  f"{need}. Сдано в Центр обучения.")
        lat = self.stats.setdefault("learn_ms", [])
        lat.append(round((_t.perf_counter() - t0) * 1000, 2))
        del lat[:-200]
        self.stats["reports"] = self.stats.get("reports", 0) + 1
        return rep

    def _finish(self, eng, p: dict, px: float) -> None:
        """Бот закрыл позицию сам: считаем, помогли бы теневые действия мозга (в $), и сдаём отчёт."""
        shadow = {}
        for ev, f in p["fired"].items():
            if ev == "безубыток" or "qty" not in f or f.get("acted"):
                continue
            v = (f["price"] - px) * f["qty"]          # закрыть по цене плана вместо цены бота: + = сберегли бы
            self.stats["value"] = round(self.stats["value"] + v, 2)
            self.stats["helped" if v > 0 else "hurt"] += 1
            if self.persist:                         # опыт мозга: ситуация → действие → исход
                from . import playbook
                playbook.record(self.dir, eng.now or 0, "арена" if hasattr(eng, "arena_names") else "основной",
                                f"{self._base(eng, p['bot']).split('·')[0]} {'лонг' if p['side'] > 0 else 'шорт'}: {ev}",
                                "закрыть по плану", False, v)
            r = self.stats.setdefault("rules", {}).setdefault(
                f"{self._base(eng, p['bot']).split('·')[0]}|{ev}", {"n": 0, "helped": 0, "value": 0.0})
            r["n"] += 1
            r["helped"] += v > 0
            r["value"] = round(r["value"] + v, 2)
            self.log(eng.now, p, f"итог: {ev}", px, False, v, "помогло бы" if v > 0 else "навредило бы")
            shadow[ev] = round(v, 2)
        self.report(eng, p, px, "закрыл бот", shadow)

    def text(self, label: str = "") -> str:
        st = self.stats
        n = st["helped"] + st["hurt"]
        return (f"🧭 Ведущий позиции{label}: открытых планов {len(self.plans)}, действовал {st['acted']} раз, "
                f"в тени сработал {st['shadow']} раз" + (f"; проверено {n}: помогло бы {st['helped']}, "
                f"навредило бы {st['hurt']}, итог {st['value']:+,.0f}$" if n else "")
                + f"; золотых стопов {st.get('golden', 0)}, взял под контроль позиций без плана {st.get('adopted', 0)}."
                + (f"\n   отчётов в Центр обучения {st.get('reports', 0)}; урок попадает в учёт за "
                   f"{sorted(st['learn_ms'])[len(st['learn_ms']) // 2]:.1f} мс — следующее решение уже с ним"
                   if st.get("learn_ms") else "")
                + "".join(f"\n   {r}: {x['n']} проверок, правы {x['helped']}, {x['value']:+,.0f}$"
                          for r, x in sorted(st.get("rules", {}).items(), key=lambda kv: -kv[1]["n"]))
                + "".join(f"\n   развилка «{k.split('|')[0]}» через {k.split('|')[1]} ч: {x['n']} раз, выход был прав "
                          f"{x['right']}, {x['usd']:+,.0f}$" for k, x in sorted(st.get("forks", {}).items())
                          if x["n"])
                + (f"\n   на основном мозг сам включил: {', '.join(sorted(self.promoted()))}" if self.promoted() else ""))
