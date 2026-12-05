"""Динамичные лимиты риска (04.12, Станислав: «больше доверия мозгу и ботам, лимиты двигать, когда сходятся факторы,
но с безопасным пределом и защитой от обвала»). Три слоя, как у фондов, пересчёт на каждой заявке (у фондов — раз в
день или месяц). Документ: docs/RISK_DIAL_RU.md.

Слой 1. Общий пул риска счёта (как риск-бюджет мульти-менеджера: незанятый бюджет одной команды работает у другой).
  Было: у каждого бота свой сундук риска (GOLDEN_BOOK_RISK его капитала). Сетка упиралась в свои $24 и получала
  «нет места для риска», пока у тренда и пробоя простаивала половина бюджета (04.12 06:00–06:30 UTC: 61 отказ,
  занято 57% бюджета счёта). Теперь бот, упёршийся в свой лимит, берёт взаймы из простаивающего бюджета счёта.
  Пределы (все одновременно):
   · заём — только из свободного бюджета ядра сверх резерва RISK_POOL_RESERVE (10%) для хозяев;
   · бот берёт не больше своего лимита ещё раз (×RISK_POOL_MULT = 2 к своему), не выше BOOK_RISK_MAX (4%) его капитала
     и не больше половины бюджета ядра (закон «≤50% на стратегию»);
   · ВСЕ лимиты ботов + займы ×1,5 (запас на гэп через стоп) ≤ остаток дневного закона: 3% счёта минус сегодняшний
     убыток. То есть даже если хозяева потом займут свои лимиты целиком и все стопы сработают разом с проскальзыванием,
     счёт не теряет больше дневного стопа −3%;
   · займа нет, когда риск-офис режет входы вдвое (Р-17), сработал стоп-кран, тормоз счёта или день уже −1,5%;
   · займ только у бота с неотрицательным результатом за окно наклона долей (booktilt, переоценка 72 ч), без данных —
     половина займа.
  Законы не меняются: сделка ≤1% счёта (Р-9), позиция ≤2% капитала бота до золотого стопа, день −3%, 50%, плечо.

Слой 2. Размер от уверенности (conviction scaling, как у CTA и дискреционных фондов): факторы сходятся — до ×2 к базе,
  расходятся — ×0,5. Факторы: свой тренд монеты (trendstrength), сторона BTC, точность режима за 7 дней (Г-3),
  сигнал разведки трендов по монете (hunt.json). Режим RISK_CONV: off / down (только урезает — сразу на основном,
  это ужесточение) / on (и увеличивает). Увеличение — сначала у двойников арены *_dial, на основной по живым цифрам.
  Сетки, лесенки и DCA ведут лоты сами — им размер не поднимаем (как у права boost).

Слой 3. Защита от просадки (drawdown de-risking, как у CTA и prop-фирм): риск новых входов плавно уменьшается
  с глубиной просадки счёта от пика (−5% → ×1, −10% → ×0,5, ниже −15% → ×0,25; на −20% тормоз закрывает всё) и с
  использованным дневным лимитом (день −1,5% → ×0,5, как «половина дневного лимита» у prop-фирм). Только ужесточение.
"""
from __future__ import annotations

import math
import os
from collections import Counter, deque

DAY_LAW = 0.03            # закон Р-7: день −3% — потолок кода, настройкой не поднимается
DAY_STOP_BORROW = -0.015


def _day_law() -> float:
    from . import learning
    return learning.day_law(DAY_LAW)  # день хуже −1,5% — займов нет
BOOK_SHARE_MAX = 0.5      # закон: ≤50% бюджета на одну стратегию

STATS: dict = {"pool": Counter(), "pool_usd": 0.0, "conv": Counter(), "dd": Counter(), "core": Counter(),
               "last": deque(maxlen=20)}


def _f(name: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(os.getenv(name, "") or default)
    except ValueError:
        v = default
    return max(lo, min(hi, v))


def _on(name: str, default: str = "off") -> bool:
    return os.getenv(name, default).strip().lower() in ("on", "yes", "1")


def gap_mult(tier: str = "B") -> float:
    """Запас на гэп через стоп по уровню монеты (Станислав 04.12: «худший гэп редок — расширяем в его пользу»,
    защита по уровням монет, а не одним худшим случаем на всё). 01–04.12 по минутным свечам 11 монет: стоп
    3 часовых диапазона, исполнение по рынку — медиана ×1,00, 99% ×1,06…1,25, худшая минута ×1,45 (BTC 03.12).
    A (мейджоры, TradFi) ×1,25; B (ликвидные альты) ×1,5; C (мелкие, мемы, бешеные) ×3 — обвал или скам (OM 13.04.2025
    −90% за час) стоп не спасает."""
    d = {"A": ("RISK_GAP_A", 1.25), "B": ("RISK_GAP_MULT", 1.5), "C": ("RISK_GAP_C", 3.0)}[tier if tier in "ABC" else "B"]
    return _f(d[0], d[1], 1.2, 5.0)


TIER_A = "BTC,ETH,SOL,BNB,XRP,XAU,XAG,CL,BZ,EURUSD,GBPUSD,USDJPY,QQQ,SPY,PAXG"
TIER_C = "PEPE,SHIB,JASMY,KAS,SKY,FIGHT,INIT,WIF,BONK,FLOKI"
WILD_ATR = 0.03          # часовой диапазон монеты больше 3% цены — уровень C


def tier(eng, coin: str) -> str:
    """Уровень монеты для коридоров: A — широкий коридор, B — обычный, C — узкий (без займов и без увеличения)."""
    c = (coin or "").upper()
    if c in {x.strip() for x in os.getenv("RISK_TIER_A", TIER_A).split(",")}:
        return "A"
    if c in {x.strip() for x in os.getenv("RISK_TIER_C", TIER_C).split(",")}:
        return "C"
    try:
        from . import pilot
        a = pilot.atr_of(eng, coin)
        h = (getattr(eng, "hist", None) or {}).get(coin) or []
        if a and h and h[-1].close and a / h[-1].close > WILD_ATR:
            return "C"
    except Exception:  # noqa: BLE001
        pass
    main = getattr(eng, "all_coins", None)
    if main and c not in {str(x).upper() for x in main}:
        return "C"                                   # не из списка счёта: охота, листинги, новые перпы
    return "B"


def _is_main(eng) -> bool:
    return getattr(eng, "arena_names", None) is None


def _bot_obj(eng, bot: str):
    for b in getattr(eng, "bots", None) or ():
        if getattr(b, "name", None) == bot:
            return b
    return None


def _school(bot: str) -> bool:
    return (bot or "").startswith("sch_")


def tier_cap(eng, coin: str, sign: int) -> tuple[float, str] | None:
    """Защита от скама и обвала мелкой монеты (уровень C): вся позиция счёта в монете долларами — не больше
    RISK_TIER_C_NOTIONAL (10%) счёта. Обвал −90% за час (OM 13.04.2025) стоит не больше −9% счёта, обычный обвал
    мема −40% — не больше −4%; стоп и подтягивающийся стоп работают как обычно. Только основной счёт."""
    if not _is_main(eng) or tier(eng, coin) != "C":
        return None
    p = eng.prices or {}
    acc = eng.account.equity(p)
    lim = _f("RISK_TIER_C_NOTIONAL", 0.10, 0.02, 0.5) * acc
    px = p.get(coin) or 0.0
    have = 0.0
    for sl in eng.account.sleeves.values():
        q = getattr(sl.positions.get(coin), "qty", 0) or 0
        if q * sign > 0:
            have += abs(q) * px
    return max(0.0, lim - have), f"мелкая/новая монета {coin}: вся позиция ≤ {lim / max(acc, 1):.0%} счёта (защита от скама)"


# ---------------- слой 3: защита от просадки ----------------
def dd_curve(dd: float) -> float:
    """Множитель риска по просадке счёта от пика (dd ≤ 0): до −5% ×1, линейно до ×0,5 на −10%, ×0,5 до −15%,
    дальше ×0,25 (на −20% тормоз счёта закрывает всё)."""
    d = -min(dd, 0.0)
    if d <= 0.05:
        return 1.0
    if d <= 0.10:
        return 1.0 - 0.5 * (d - 0.05) / 0.05
    if d <= 0.15:
        return 0.5
    return 0.25


def day_borrow() -> float:
    """Порог «половина дневного лимита»: −1,5% при законе −3%; в режиме обучения — половина его лимита (−10% → −5%,
    совпадает с первой ступенью лесенки дня learning.day_size_k, без двойного урезания раньше неё)."""
    from . import learning
    return DAY_STOP_BORROW * learning.day_law(DAY_LAW) / DAY_LAW


def day_curve(day: float) -> float:
    """Множитель по сегодняшнему результату счёта: хуже половины дневного лимита — ×0,5."""
    return 0.5 if day <= day_borrow() else 1.0


def _day(eng) -> float:
    try:
        eq = eng.account.equity(eng.prices or {})
        d0 = float(getattr(eng, "day_start_equity", 0) or 0)
        return eq / d0 - 1 if d0 > 0 else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def _dd(eng, bot: str) -> float:
    """Просадка от пика: основной — счёт; копия арены — её капсула (пики стоп-крана)."""
    try:
        if _is_main(eng):
            pk = float(getattr(eng, "peak", 0) or 0)
            from . import ddbasis               # 05.12: трендовым — от пика закрытого капитала (откат открытой прибыли)
            if ddbasis.on() and ddbasis.is_trend(bot, _bot_obj(eng, bot)) and getattr(eng, "peak_closed", 0):
                pk = float(eng.peak_closed)
            eq = eng.account.equity(eng.prices or {})
            return eq / pk - 1 if pk > 0 else 0.0
        cr = getattr(eng, "crane", None)
        sl = eng.account.sleeves.get(bot)
        pk = (getattr(cr, "peak", None) or {}).get(bot) if cr is not None else None
        if sl is None or not pk:
            return 0.0
        return sl.equity(eng.prices or {}) / pk - 1
    except Exception:  # noqa: BLE001
        return 0.0


def dd_enabled(eng, bot: str) -> bool:
    if _is_main(eng):
        return _on("RISK_DD", "off")
    return bool(getattr(_bot_obj(eng, bot), "risk_dial", False))


def dd_mult(eng, bot: str) -> tuple[float, str]:
    if not dd_enabled(eng, bot):
        return 1.0, ""
    dd = _dd(eng, bot)
    m1 = dd_curve(dd)
    day = _day(eng) if _is_main(eng) else 0.0
    m2 = day_curve(day)
    m = min(m1, m2)
    if m >= 1:
        return 1.0, ""
    STATS["dd"][f"×{m:g}"] += 1
    why = (f"защита от просадки: от пика {dd:+.1%}" if m1 <= m2 else f"защита от просадки: день {day:+.1%}") \
        + f" — риск новых входов ×{m:g}"
    return m, why


# ---------------- слой 2: размер от уверенности ----------------
def conv_mode(eng, bot: str) -> str:
    if not _is_main(eng):
        return "on" if getattr(_bot_obj(eng, bot), "risk_dial", False) else "off"
    v = os.getenv("RISK_CONV", "off").strip().lower()
    return v if v in ("off", "down", "on") else "off"


def _hunt_vote(eng, coin: str, sign: int) -> tuple[float, str]:
    try:
        from . import hunt
        for c in hunt.view().get("candidates", []):
            if c.get("coin") == coin:
                d = 1 if (c.get("d") or 0) > 0 else -1
                size = float(c.get("size", 1) or 1)
                if d == sign:
                    return (1.0 if size >= 1 else 0.5), f"разведка: {coin} в игре ({c.get('tier', '')})"
                return -1.0, f"разведка: {coin} идёт против"
    except Exception:  # noqa: BLE001
        pass
    return 0.0, ""


def factors(eng, coin: str, sign: int) -> list[tuple[str, float]]:
    """Голоса за размер: +1 — фактор подтверждает сторону, −1 — против, 0 — молчит."""
    out: list[tuple[str, float]] = []
    try:
        from . import trendstrength
        d, t = trendstrength._memo(eng, coin)
        if d and t >= trendstrength._f("TS_T", trendstrength.TS_T):
            out.append(("свой тренд монеты " + ("за" if d == sign else "против"), 1.0 if d == sign else -1.0))
    except Exception:  # noqa: BLE001
        pass
    try:
        br = getattr(eng, "brain", None)
        s, _ = br._btc_side(coin) if br is not None else (0, "")
        if s:
            out.append(("BTC " + ("за" if s == sign else "против"), 1.0 if s == sign else -1.0))
    except Exception:  # noqa: BLE001
        pass
    try:
        desk = getattr(eng, "desk", None)
        if desk is not None and hasattr(desk, "conf_mult") and desk.conf_mult() < 1:
            out.append(("режим ошибался 7 дней", -1.0))
    except Exception:  # noqa: BLE001
        pass
    v, why = _hunt_vote(eng, coin, sign)
    if v:
        out.append((why, v))
    return out


def conv_curve(score: float) -> float:
    """Сумма голосов → множитель: +3 и выше ×2, +2 ×1,7, +1 ×1,35, 0 ×1, −1 ×0,65, −2 и ниже ×0,5."""
    return max(0.5, min(2.0, 1.0 + 0.35 * score))


# 04.12 общий интерфейс с веткой мозга: мозг регистрирует оценку уверенности входа. Функция (eng, bot, coin, sign) →
# {"conf": 0,5…2, "why": str, "objections": доводов «отца» (pessimist), "proven": живое доказательство ≥30 сделок в плюс}.
# Итог = факторы × conf мозга × отец, в рамках 0,5…2; ×>1 запрещено при любом доводе отца и без живого доказательства.
BRAIN_CONF: list = []


def register_conf(fn) -> None:
    BRAIN_CONF[:] = [fn]


def _brain_conf(eng, bot, coin, sign) -> dict | None:
    for fn in BRAIN_CONF:
        try:
            return fn(eng, bot, coin, sign) or None
        except Exception as ex:  # noqa: BLE001 — оценка мозга не должна ломать заявку
            print(f"riskdial brain conf error: {type(ex).__name__}: {ex}", flush=True)
    return None


UP_SHARE_MAX = 1 / 3       # правило мозга 04.12: позиции, увеличенные уверенностью, — не больше трети открытого риска


def mark_up(eng, bot: str, coin: str) -> None:
    eng.__dict__.setdefault("_dial_up", set()).add((bot, coin))


def up_share(eng) -> float:
    """Доля открытого риска основного до стопов в позициях, увеличенных уверенностью."""
    marks = eng.__dict__.get("_dial_up") or set()
    if not marks:
        return 0.0
    from . import pilot
    tot = sum(pilot.open_risk(eng, b) for b in eng.account.sleeves)
    up = 0.0
    for b, c in list(marks):
        sl = eng.account.sleeves.get(b)
        p = sl.positions.get(c) if sl else None
        if not p or abs(getattr(p, "qty", 0) or 0) <= 1e-12:
            marks.discard((b, c))
            continue
        g = pilot.golden_stop(eng, b, p.qty, p.avg, pilot.plan_budget(eng, b, c), c)
        if g is not None:
            up += abs(p.qty) * abs(p.avg - g)
    return up / tot if tot > 0 else 0.0


TWIN_PROOF_N = 30          # 04.12 правило №11: ×>1 на основном — только когда двойник арены <бот>_dial доказал это вживую
_TWIN_CACHE: dict = {"t": 0.0, "rows": {}}


def _twin_rows(eng) -> dict:
    """Честная мерка арены (honest.json основного, раз в час): {бот арены: {n, total, hides}}; кэш 5 мин."""
    import time
    now = time.time()
    if now - _TWIN_CACHE["t"] < 300 and _TWIN_CACHE.get("eng") is id(eng):
        return _TWIN_CACHE["rows"]
    rows = {}
    try:
        import json
        from pathlib import Path
        sd = getattr(getattr(eng, "cfg", None), "state_dir", None)
        if sd is not None:
            rows = (json.loads((Path(sd) / "honest.json").read_text()).get("arena") or {})
    except (OSError, ValueError, AttributeError):
        rows = {}
    _TWIN_CACHE.update(t=now, rows=rows, eng=id(eng))
    return rows


def twin_proof(eng, bot: str) -> tuple[bool, str]:
    """Есть ли живое доказательство увеличения размера для бота основного: двойник <бот>_dial на арене
    ≥ TWIN_PROOF_N сделок, итог С ОТКРЫТЫМИ в плюсе и не хуже базового бота арены, минус не прячет (honest.py).
    Один владелец решения «поднимать ли размер на основном» — эта функция; включается сама, когда двойник докажет."""
    tw = f"{bot}_dial"
    r = _twin_rows(eng).get(tw)
    n_min = int(_f("RISK_CONV_PROOF_N", TWIN_PROOF_N, 30, 1000))
    if not r:
        return False, f"нет живых цифр двойника {tw}"
    n, tot = int(r.get("n", 0) or 0), float(r.get("total", 0.0) or 0.0)
    if n < n_min:
        return False, f"{tw}: {n} сделок из {n_min}"
    if tot <= 0 or r.get("hides"):
        return False, f"{tw}: с открытыми {tot:+.0f}$ {r.get('hides', '')}".strip()
    base = _twin_rows(eng).get(bot)
    if base and int(base.get("n", 0) or 0) >= n_min and tot < float(base.get("total", 0.0) or 0.0):
        return False, f"{tw} {tot:+.0f}$ хуже базового {bot} {float(base.get('total', 0)):+.0f}$"
    return True, f"{tw}: {n} сделок, с открытыми {tot:+.0f}$"


def conviction(eng, bot: str, coin: str, sign: int) -> tuple[float, str]:
    """Множитель размера по уверенности с учётом режима: off — 1; down — только ≤1; on — 0,5…2."""
    md = conv_mode(eng, bot)
    if md == "off" or not sign:
        return 1.0, ""
    fs = factors(eng, coin, sign)
    sc = sum(v for _, v in fs)
    m = conv_curve(sc)
    bc = _brain_conf(eng, bot, coin, sign)
    if bc:
        m = max(0.5, min(2.0, m * float(bc.get("conf", 1.0) or 1.0)))
        fs = fs + [("мозг: " + str(bc.get("why", "")), 0.0)]
        if m > 1 and (int(bc.get("objections", 0) or 0) > 0 or not bc.get("proven", False)):
            m = 1.0                                      # ×>1 только с живым доказательством и без доводов «отца»
    if m > 1:
        try:
            if up_share(eng) >= UP_SHARE_MAX:
                m = 1.0                                  # треть открытого риска уже в увеличенных позициях
        except Exception:  # noqa: BLE001
            pass
    if m > 1 and tier(eng, coin) == "C":
        m = 1.0                                          # мелкие и новые монеты — узкий коридор: размер не поднимаем
    if m > 1 and md == "on" and _is_main(eng) and not twin_proof(eng, bot)[0]:
        md = "proof"                                     # на основном ×>1 — только по живому плюсу двойника *_dial
    if m > 1 and (md != "on" or any(x in bot for x in ("grid", "ladder", "dca"))):
        STATS["conv"]["был бы ×%.2f" % m] += 1          # тень: сколько раз основной поднял бы размер
        m = 1.0
    if m == 1.0:
        return 1.0, ""
    STATS["conv"][f"×{m:.2f}"] += 1
    return m, f"уверенность ×{m:.2f} ({'; '.join(n for n, _ in fs)})"


# ---------------- слой 1: общий пул риска счёта ----------------
def pool_on(eng, bot: str) -> bool:
    return _is_main(eng) and not _school(bot) and _on("RISK_POOL", "off")


def _core_budget(eng) -> tuple[float, float, float, float]:
    """(бюджет ядра, занято ядром, займы ядра сверх своих лимитов, бюджет учебного кошелька) в $."""
    from . import pilot, toolkit
    p = eng.prices or {}
    budget = used = loans = 0.0
    for b, sl in eng.account.sleeves.items():
        if _school(b):
            continue
        cap = pilot.book_risk(eng, b) * max(sl.equity(p), 0.0)
        u = pilot.open_risk(eng, b)
        budget, used, loans = budget + cap, used + u, loans + max(0.0, u - cap)
    try:
        w = toolkit.base("sch_", eng.account, p) or 0.0
        school = toolkit.book_risk() * w if w else 0.0
    except Exception:  # noqa: BLE001
        school = 0.0
    return budget, used, loans, school


def _blocked(eng) -> str:
    br = getattr(eng, "brain", None)
    if br is not None and getattr(br, "_scen_half", False):
        return "риск-офис режет входы вдвое (Р-17)"
    if getattr(eng, "brake_level", 0):
        return "тормоз счёта"
    if getattr(eng, "paused", None):
        return "пауза счёта"
    if _day(eng) <= day_borrow():
        return f"день хуже {day_borrow():.1%}"
    return ""


def _perf_ok(bot: str) -> float:
    """1 — результат бота за окно не минус, 0,5 — данных нет, 0 — минус."""
    try:
        from . import booktilt
        m = (booktilt._STATE.get("mult") or {}).get(bot)
    except Exception:  # noqa: BLE001
        m = None
    if m is None:
        return 0.5
    return 1.0 if m >= 1.0 else 0.0


def pool_extra(eng, bot: str, cap_own: float, eq_bot: float, coin: str = "") -> tuple[float, str]:
    """Сколько $ риска бот может занять у счёта сверх своего лимита. 0 — займа нет (второе — почему)."""
    if not pool_on(eng, bot) or cap_own <= 0:
        return 0.0, ""
    tr = tier(eng, coin) if coin else "B"
    if tr == "C":
        STATS["pool"]["нет: монета уровня C"] += 1
        return 0.0, "мелкая или новая монета — займа нет"
    blk = _blocked(eng)
    if blk:
        STATS["pool"]["нет: " + blk] += 1
        return 0.0, blk
    bc = _brain_conf(eng, bot, coin, 0) if coin else None
    if bc and int(bc.get("objections", 0) or 0) > 0:
        STATS["pool"]["нет: доводы отца"] += 1
        return 0.0, "у пессимиста есть доводы против — займа нет"
    k = _perf_ok(bot)
    if k <= 0:
        STATS["pool"]["нет: минус за окно"] += 1
        return 0.0, "результат бота за окно в минусе"
    from . import pilot
    budget, used, loans, school = _core_budget(eng)
    reserve = _f("RISK_POOL_RESERVE", 0.10, 0.0, 0.5)
    free = budget * (1 - reserve) - used
    mult = _f("RISK_POOL_MULT", 2.0, 1.0, 2.0)
    ceil_bot = min(cap_own * mult, pilot.BOOK_RISK_MAX * max(eq_bot, 0.0), BOOK_SHARE_MAX * budget)
    own_loan = max(0.0, pilot.open_risk(eng, bot) - cap_own)
    room_bot = ceil_bot - cap_own - own_loan
    acc_eq = eng.account.equity(eng.prices or {})
    allowance = _day_law() * acc_eq + min(0.0, _day(eng)) * acc_eq - budget - school - gap_mult("B") * loans
    g = gap_mult(tr)
    extra = max(0.0, min(free, room_bot, allowance / g)) * k
    if extra <= 0:
        STATS["pool"]["нет места в пуле"] += 1
        return 0.0, "нет свободного бюджета счёта"
    STATS["pool"]["заём"] += 1
    STATS["pool_usd"] = round(extra, 2)
    return extra, (f"заём из пула счёта до ${extra:.0f} (свободно ${free:.0f}, потолок дневного закона "
                   f"${allowance / g:.0f} с запасом на гэп ×{g:g}, уровень монеты {tr})")


def _over_bots(eng) -> dict:
    """Кто держит риск сверх своего лимита: {бот: [сверх $, из них выдано займами пула $]}."""
    from . import pilot
    p = eng.prices or {}
    lent = eng.__dict__.get("_dial_lent") or {}
    out = {}
    for b, sl in eng.account.sleeves.items():
        if _school(b):
            continue
        x = pilot.open_risk(eng, b) - pilot.book_risk(eng, b) * max(sl.equity(p), 0.0)
        if x > 0.01:
            out[b] = [round(x, 2), round(min(x, lent.get(b, 0.0)), 2)]
        elif b in lent:
            lent.pop(b, None)                       # бот вернулся в свой лимит — займ погашен
    return out


def note_loan(eng, bot: str, usd: float) -> None:
    """Сколько займа пула бот реально взял (риск входа сверх своего места) — чтобы отличать займ от просадки лимита."""
    d = eng.__dict__.setdefault("_dial_lent", {})
    d[bot] = round(d.get(bot, 0.0) + max(0.0, usd), 2)


def note(eng, bot: str, coin: str, layer: str, text: str) -> None:
    if text:
        STATS["last"].append({"t": getattr(eng, "now", 0), "bot": bot, "coin": coin, "layer": layer, "why": text})


def brief(eng) -> str:
    """Строка для размышлений мозга (think.py): что разрешают динамичные лимиты прямо сейчас."""
    try:
        b, u, l, sc = _core_budget(eng)
        acc = eng.account.equity(eng.prices or {})
        allow = _day_law() * acc + min(0.0, _day(eng)) * acc - b - sc - gap_mult("B") * l
        blk = _blocked(eng)
        return (f"динамичные лимиты (правило №11 «модель — живой организм»): бюджет ядра ${b:.0f}, занято ${u:.0f}, "
                f"займы ${l:.0f}; свободно под займы ${max(allow, 0) / gap_mult('B'):.0f}"
                + (f" — сейчас закрыто: {blk}" if blk else "")
                + f"; уверенность RISK_CONV={os.getenv('RISK_CONV', 'off')}, защита от просадки "
                + f"RISK_DD={os.getenv('RISK_DD', 'off')}. Мелкие и новые монеты (уровень C) — без займов и увеличения")
    except Exception:  # noqa: BLE001
        return ""



# ---------------- общий потолок открытого риска ядра (04.12, плечо 200–300%) ----------------
# Станислав 04.12 «да» на загрузку плечом 200–300% депозита; книга бота может вырасти до BOOK_RISK_MAX. Чтобы сумма
# стопов всех ботов не обходила дневной закон −3%, открытый риск всего основного счёта (ядро и учебный кошелёк, аудитор) ≤ RISK_CORE_CAP счёта минус убыток дня.
# Как у фондов (pod-платформы, prime-брокер): встречные позиции считаются по чистому риску — лонг и шорт одной монеты
# гасят друг друга, хедж разных монет (relval, пары, нейтральные книги) — по σ книги на сутки ×1,65 (VaR 95%), но не
# меньше доли чистой бета-позиции и не меньше RISK_CORE_HEDGE_FLOOR валового риска (корреляции ломаются в шоке).
VAR_Z = 1.65


def core_cap_on(eng) -> bool:
    return _is_main(eng) and os.getenv("RISK_CORE_CAP", "on").lower() not in ("off", "0", "")


def _core_positions(eng, extra: tuple | None = None, bots: set | None = None) -> dict:
    """{монета: [риск лонгов до стопов $, риск шортов $, чистые доллары]} по всем рукавам счёта — ядро и учебный
    кошелёк (аудитор 04.12: закон −3% на весь счёт) — плюс заявка extra."""
    from . import pilot
    px = eng.prices or {}
    out: dict = {}
    for b, sl in eng.account.sleeves.items():
        if bots is not None and b not in bots:
            continue
        bobj = _bot_obj(eng, b) if _school(b) else None       # учебный кошелёк — до ближайшего защитного стопа
        for c, p in sl.positions.items():
            q = getattr(p, "qty", 0) or 0
            if abs(q) <= 1e-12:
                continue
            g = pilot.golden_stop(eng, b, q, p.avg, pilot.plan_budget(eng, b, c), c)
            if bobj is not None and g is not None:
                try:
                    g2, _ = pilot.protective_stop(eng, bobj, c, q, p.avg)
                    if g2 is not None and (g2 - g) * (1 if q > 0 else -1) > 0:
                        g = g2
                except Exception:  # noqa: BLE001
                    pass
            r = abs(q) * abs(p.avg - g) if g is not None else 0.0
            row = out.setdefault(c, [0.0, 0.0, 0.0])
            row[0 if q > 0 else 1] += r
            row[2] += q * (px.get(c) or p.avg or 0)
    for x in (extra if isinstance(extra, list) else [extra] if extra else []):
        c, sign, r, usd = x
        row = out.setdefault(c, [0.0, 0.0, 0.0])
        row[0 if sign > 0 else 1] += r
        row[2] += sign * usd
    return out


def pair_extras(eng, bot: str, order: tuple) -> list:
    """04.12 аудитор (класс «проверка риска по одной ноге у нейтральной книги»): заявка нейтральной книги судится вместе
    с остальными ногами того же пересмотра (bot.plan_legs: {монета: (подписанные $, доля стопа)}). Иначе первая нога
    пары несёт всю бету и упирается в VaR/кошелёк, а гасящая её вторая не доходит до проверки. Остальные боты — одна
    заявка, как раньше."""
    out = [order]
    # 05.12 ИИ-критик PR 496: если вторую ногу потом отклонят, первая остаётся голой сверх потолка VaR (relval
    # открывает ноги на разных свечах — до часа). Пока нет защиты сироты-ноги, суд пары — флагом RISK_PAIR_JOINT
    # (по умолчанию off = каждая нога судится одна, как на main; строже по риску).
    if not _on("RISK_PAIR_JOINT", "off"):
        return out
    from .codex import is_neutral
    if not is_neutral(bot):
        return out
    bobj = _bot_obj(eng, bot)
    # только книги, что подают все ноги одним пересмотром и откатывают пару, если вторая сторона не вошла
    # (PairsBot.plan_legs + _open_legs). relval открывает ноги по одной в разные часы — там первая нога могла бы
    # остаться голой сверх потолка (критик 05.12), поэтому её судим по одной.
    legs = dict(getattr(bobj, "plan_legs", None) or {})
    if not legs:
        return out
    for c, (usd, stop) in legs.items():
        if c == order[0] or not usd:
            continue
        out.append((c, 1 if usd > 0 else -1, abs(usd) * float(stop or 0.02), abs(usd)))
    return out


def _var95(eng, rows: dict) -> float | None:
    """σ книги на сутки ×1,65 по дневной волатильности и связям монет (часовые свечи за 3 дня). None — нет данных."""
    from . import scenarios
    coins = [c for c, r in rows.items() if abs(r[2]) > 1e-9]
    vols = {}
    for c in coins:
        v = scenarios.vol_d(eng, c)
        if not v:
            return None
        vols[c] = v
    var = 0.0
    for a in coins:
        for b in coins:
            var += rows[a][2] * rows[b][2] * vols[a] * vols[b] * (1.0 if a == b else scenarios.corr(eng, a, b))
    return VAR_Z * math.sqrt(max(var, 0.0))


def core_risk(eng, extra: tuple | None = None) -> tuple[float, float, str]:
    """(чистый открытый риск ядра $, валовой $, как посчитан)."""
    from . import scenarios
    rows = _core_positions(eng, extra)
    gross = sum(r[0] + r[1] for r in rows.values())
    net_coin = sum(abs(r[0] - r[1]) for r in rows.values())      # лонг и шорт одной монеты гасят друг друга
    if net_coin <= 0:
        return 0.0, gross, "нет позиций"
    notional = sum(abs(r[2]) for r in rows.values())
    bnet = 0.0
    for c, r in rows.items():
        bnet += r[2] * (scenarios.beta(eng, c) or 1.0)
    dir_share = min(1.0, abs(bnet) / notional) if notional > 0 else 1.0
    floor = net_coin * max(_f("RISK_CORE_HEDGE_FLOOR", 0.5, 0.3, 1.0), dir_share)
    v = _var95(eng, rows)
    eff = min(net_coin, max(floor, v or 0.0)) if v is not None else min(net_coin, max(floor, net_coin * dir_share))
    how = (f"чистый ${eff:.0f} из валового ${gross:.0f}: направленная доля {dir_share:.0%}"
           + (f", σ книги ×1,65 ${v:.0f}" if v is not None else ""))
    return eff, gross, how



# ---------------- режим «VaR + стресс» для общего потолка (04.12, на выбор Станислава) ----------------
# Как у фондов: дневной риск книги = max(VaR 99% на сутки по живой волатильности и связям, стресс BTC ∓10% через бету).
# Плюс гэп −30% по крупнейшей монете уровня B/C (условие аудитора). Станислав выбрал этот способ на карточке 04.12:
# RISK_CORE_MODE=var; stops — сумма стопов с учётом хеджей (остаётся в dial для отчёта). Закон сделки 1% и тормоз дня −3% те же.
VAR99_Z = 2.33


_HR: dict = {}


def _hour_rets(eng, coin: str, n: int) -> tuple:
    """Часовые доходности монеты. 05.12 (аудитор): VaR книги считается на каждую заявку (pilot.risk_room → var_risk),
    ряды пересчитывались каждый раз — прогон истории после PR 564 вырос в 2,7 раза и упёрся в таймаут gate 2 ч.
    Кеш до новой свечи (ключ — длина и последняя свеча), как у worst_day."""
    full = (getattr(eng, "hist", None) or {}).get(coin) or []
    last = full[-1] if full else None
    key = (id(eng), coin, n)
    tag = (len(full), getattr(last, "t", None), getattr(last, "close", None))
    hit = _HR.get(key)
    if hit and hit[0] == tag:
        return hit[1]
    h = list(full)[-(n + 1):]
    out = []
    for a, b in zip(h, h[1:]):
        pa, pb = getattr(a, "close", 0) or 0, getattr(b, "close", 0) or 0
        out.append(pb / pa - 1 if pa > 0 else 0.0)
    out = tuple(out)
    if len(_HR) > 4096:
        _HR.clear()
    _HR[key] = (tag, out)
    return out


def var_risk(eng, extra: tuple | None = None, bots: set | None = None) -> tuple[float, str]:
    """(дневной риск книги $, как посчитан): max(VaR 99% сутки по часовым доходностям за RISK_VAR_DAYS дней, стресс BTC ±10%,
    гэп −30% крупнейшей B/C). bots — только эти рукава (VaR капсулы для ветки загрузки тем же методом); законом остаётся
    core_room по всей книге счёта, а не сумма капсул."""
    from . import scenarios
    rows = _core_positions(eng, extra, bots)
    n = int(_f("RISK_VAR_DAYS", 14, 3, 30) * 24)
    series = {c: _hour_rets(eng, c, n) for c, r in rows.items() if abs(r[2]) > 1e-9}
    m = min((len(v) for v in series.values()), default=0)
    var = None
    if series and m >= 24:
        cols = [(rows[c][2], series[c][-m:]) for c in series]       # срез один раз, не на каждый час (было O(m²))
        pnl = [sum(w * r[t] for w, r in cols) for t in range(m)]
        mu = sum(pnl) / m
        sd = math.sqrt(sum((x - mu) ** 2 for x in pnl) / m)
        var = VAR99_Z * sd * math.sqrt(24)
    bnet = sum(r[2] * (scenarios.beta(eng, c) or 1.0) for c, r in rows.items())
    stress = abs(bnet) * _f("RISK_STRESS_BTC", 0.10, 0.05, 0.30)
    gap = max((abs(r[2]) for c, r in rows.items() if tier(eng, c) in ("B", "C")), default=0.0) \
        * _f("RISK_GAP_SHOCK", 0.30, 0.1, 0.5)                    # аудитор: гэп −30% по крупнейшей монете B/C
    worst = worst_day(eng, rows)
    # 05.12 Станислав (слабое место 4, «стресс корреляции по худшим дням»): как у фондов — исторический стресс-тест
    # (в обвал связи монет → 1, VaR по обычным дням это занижает). Худшие сутки окна RISK_WORST_DAYS (56) на ТЕКУЩЕЙ
    # книге; лимит стресса, как у фондов, шире VaR: худшие сутки ≤ RISK_WORST_K (2) × дневного закона.
    eff = max(var or 0.0, stress, gap, worst / _f("RISK_WORST_K", 2.0, 1.0, 4.0))
    if var is None and bots is None:                 # нет истории — не легче суммы стопов с хеджами
        eff = max(eff, core_risk(eng, extra)[0])
    how = (f"дневной риск книги ${eff:.0f}: VaR 99% " + (f"${var:.0f}" if var is not None else "—")
           + f", стресс BTC ±10% ${stress:.0f}, гэп −30% крупнейшей B/C ${gap:.0f}"
           + (f", худшие сутки истории ${worst:.0f}" if worst else ""))
    return eff, how


_R24: dict = {}


def worst_day(eng, rows: dict) -> float:
    """Убыток текущей книги ($) в худшие сутки последних RISK_WORST_DAYS дней (скользящие 24 ч по факту цен, со
    связями монет как они были в обвал). Ряды 24-часовых ходов кешируются до новой свечи — считается каждую минуту."""
    try:
        import numpy as np
    except ImportError:                                   # pragma: no cover
        return 0.0
    n = int(_f("RISK_WORST_DAYS", 56, 7, 58) * 24)
    hist = getattr(eng, "hist", None) or {}
    vecs, usd = [], []
    for c, r in rows.items():
        if abs(r[2]) < 1e-9:
            continue
        h = hist.get(c) or []
        if len(h) < 48:
            continue
        key = (id(eng), c)
        t_last = (getattr(h[-1], "t", None), h[-1].close, len(h))
        hit = _R24.get(key)
        if not hit or hit[0] != t_last or hit[2] != n:
            if len(_R24) > 4000:
                _R24.clear()
            cl = np.array([b.close for b in h[-(n + 24):]], dtype=float)
            hit = _R24[key] = (t_last, cl[24:] / cl[:-24] - 1.0, n)
        vecs.append(hit[1])
        usd.append(r[2])
    if not vecs:
        return 0.0
    m = min(len(v) for v in vecs)
    pnl = np.array(usd) @ np.vstack([v[-m:] for v in vecs])
    return float(max(0.0, -pnl.min()))


def core_cap_usd(eng) -> float:
    acc = eng.account.equity(eng.prices or {})
    from . import learning                       # 05.12 режим обучения (демо): −3% → −5% по «да» Станислава
    law = learning.day_law(DAY_LAW)
    return max(0.0, _f("RISK_CORE_CAP", DAY_LAW, 0.0, DAY_LAW) / DAY_LAW * law * acc + min(0.0, _day(eng)) * acc)


# 05.12 Станислав («да» через координатора): резерв риск-бюджета под сильные сигналы, как у мультистратов (Millennium,
# Citadel держат часть риск-капитала нераспределённой под возможности). Наш гибрид — скорость: резерв открыт сразу,
# как только сигнал сильный (трендовый рукав по ходу подтверждённого сильного рынка, factor.strong; рукав, который
# мозг разгоняет — mind_k > 1). Обычные заявки видят потолок ×(1 − RISK_RESERVE). Хеджи и нога, снижающая риск, — как
# раньше без ограничений. Закон −3% не меняется: резерв только делит его. 0 — выкл.
def strong_signal(eng, bot: str, sign: int) -> bool:
    """Сильный сигнал: трендовый рукав (ядро или кошелёк) по ходу подтверждённого сильного рынка (factor.strong)."""
    try:
        from . import ddbasis, factor
        return bool(sign) and ddbasis.is_trend(bot, _bot_obj(eng, bot)) and factor.strong(eng) == sign
    except Exception:  # noqa: BLE001
        return False


def reserve_cut(eng, bot: str, sign: int) -> tuple[float, str]:
    r = _f("RISK_RESERVE", 0.0, 0.0, 0.5)
    if not r or not _is_main(eng) or strong_signal(eng, bot, sign):
        return 0.0, ""
    return r, f"; резерв {r:.0%} бюджета держится под сильные сигналы (тренд по ходу сильного рынка)"


def core_room(eng, bot: str, coin: str, sign: int, add_risk: float, usd: float) -> tuple[float, str]:
    """Сколько $ риска до стопов заявке можно добавить под общим потолком ядра. Нога, которая снижает чистый риск
    книги (хедж), не ограничивается: возвращает add_risk."""
    if not core_cap_on(eng) or add_risk <= 0:
        return add_risk, ""
    cap = core_cap_usd(eng)
    if os.getenv("RISK_CORE_MODE", "stops").lower() == "var":
        now, how = var_risk(eng)
        after, _ = var_risk(eng, pair_extras(eng, bot, (coin, sign, add_risk, usd)))
    else:
        now, gross, how = core_risk(eng)
        after, _, _ = core_risk(eng, (coin, sign, add_risk, usd))
    if after <= now + 1e-9:
        STATS["core"]["хедж: не ограничен"] += 1
        return add_risk, ""
    rsv, rwhy = reserve_cut(eng, bot, sign)
    if rsv:
        cap = cap * (1 - rsv)
    free = cap - now
    if free <= 0:
        STATS["core"]["нет места"] += 1
        return 0.0, f"общий риск счёта: {how}, потолок ${cap:.0f} (−3% день минус убыток дня){rwhy}"
    k = min(1.0, free / (after - now))
    if k < 1:
        STATS["core"]["урезано"] += 1
    return add_risk * k, (f"общий риск счёта: {how}, потолок ${cap:.0f}" if k < 1 else "")



# ---------------- потолок учебного кошелька — доля общего VaR счёта (04.12, карта конфликтов аудитора) ----------------
# Было: у кошелька свой потолок SCHOOL_BOOK_RISK (4% кошелька ≈ $80 суммы стопов) поверх VaR счёта — два владельца одного
# решения. 50 отказов «нет места: риск учебного кошелька» при свободном VaR ($220 из $301 в 11:00 NY). Теперь у риска
# кошелька один владелец — общий потолок счёта (core_cap_usd): кошелёк берёт не больше SCHOOL_VAR_SHARE этого потолка,
# один рукав — не больше SCHOOL_SLEEVE_SHARE доли кошелька, всё той же меркой var_risk (пары — по чистому риску сами,
# ноги гасят друг друга в P&L). Закон счёта −3% (core_room) проверяется после — он главнее. Только RISK_CORE_MODE=var
# на основном; в режиме stops и на арене — прежний потолок суммы стопов (pilot.wallet_room).
def school_var_share() -> float:
    # 05.12 режим обучения на демо («да» 08:29 UTC: не-базовые лимиты ×2): доля кошелька в VaR счёта ×2 (≤ 0,6);
    # пары кошелька шли ногами по $34. Закон счёта (core_room) проверяется после, он главнее.
    from . import learning
    v = _f("SCHOOL_VAR_SHARE", 0.15, 0.0, 0.6)
    return min(0.6, v * 2) if learning.on() else v


def wallet_var_on(eng) -> bool:
    return (core_cap_on(eng) and os.getenv("RISK_CORE_MODE", "stops").lower() == "var"
            and school_var_share() > 0)


def school_cap_usd(eng) -> float:
    """Потолок дневного риска учебного кошелька, $: доля общего потолка счёта (−3% минус убыток дня)."""
    return school_var_share() * core_cap_usd(eng)


def _school_borrow(eng, b_now: float | None = None) -> float:
    """05.12 загрузка (диагноз OOS: риск-бюджет счёта занят на 29%, а кошелёк ~1,4 тыс. раз упирался в свои 15%):
    как у мульти-менеджеров (Millennium, Citadel — незанятая ёмкость уходит тем, у кого есть идеи), кошелёк берёт в
    долг SCHOOL_VAR_BORROW (50%) СВОБОДНОГО дневного риска счёта, но всего не больше SCHOOL_VAR_MAX (40%) потолка.
    Ядро не теряет: закон счёта −3% (core_room) проверяется после и главнее, освободилось место — ядро берёт его первым
    на следующем входе. SCHOOL_VAR_BORROW=0 — выключить."""
    bo = _f("SCHOOL_VAR_BORROW", 0.5, 0.0, 1.0)
    if bo <= 0:
        return 0.0
    full = core_cap_usd(eng)
    if b_now is None:
        b_now, _ = var_risk(eng)
    base = school_var_share() * full
    hi = max(base, _f("SCHOOL_VAR_MAX", 0.40, 0.0, 0.6) * full)
    return max(0.0, min(hi - base, bo * max(0.0, full - b_now)))


def wallet_var_room(eng, bot: str, coin: str, sign: int, add_risk: float, usd: float) -> tuple[float, str]:
    """Сколько $ риска до стопов заявке учебного рукава можно добавить под долей кошелька в VaR счёта
    (и рукава — в доле кошелька). Заявка, которая VaR не повышает (нога пары, хедж), не ограничивается."""
    if add_risk <= 0:
        return add_risk, ""
    if strong_signal(eng, bot, sign) and os.getenv("SCHOOL_TREND_FREE", "on").lower() not in ("off", "no", "0"):
        # 05.12 упущенная прибыль (прогон 04.12: 40 отказов CTA/тренда кошелька «нет места… учебного кошелька» на $4,7k в
        # обвале): трендовый рукав кошелька по ходу сильного рынка — сильный сигнал, он берёт из общего бюджета счёта
        # (резерв под сильные сигналы), а не из доли кошелька. Закон −3% счёта (core_room) и ≤1% сделки — как всегда.
        STATS["core"]["кошелёк: сильный сигнал"] += 1
        return add_risk, ""
    try:
        sh = max(0.0, min(1.0, float(os.getenv("SCHOOL_SLEEVE_SHARE", "0.5") or 0.5)))
    except ValueError:
        sh = 0.5
    cap = school_cap_usd(eng)
    school = {b for b in eng.account.sleeves if _school(b)} | {bot}
    b_now = None
    if os.getenv("RISK_BOOK_REDUCER", "on").lower() not in ("off", "no", "0"):
        # 05.12 чекап дня (шок 22:00–01:35 UTC): 31 лонг учебного кошелька при шорт-книге −27% — все отказы. Заявка,
        # которая снижает дневной риск ВСЕГО счёта (бета вниз), — страховка книги, а не ставка кошелька: доля кошелька
        # её не режет. Закон счёта −3% (core_room) и ≤1% сделки остаются; следующий вход кошелька видит свою долю как раньше.
        b_now, _ = var_risk(eng)
        b_after, _ = var_risk(eng, pair_extras(eng, bot, (coin, sign, add_risk, usd)))
        if b_after < b_now - 1e-9:
            STATS["core"]["кошелёк: снижает риск счёта"] += 1
            return add_risk, ""
    cap = cap + _school_borrow(eng, b_now)
    k, why = 1.0, ""
    for bots, lim, name in ((school, cap, "учебного кошелька"), ({bot}, (sh or 1.0) * cap, f"рукава {bot}")):
        now, _ = var_risk(eng, None, bots)
        after, how = var_risk(eng, pair_extras(eng, bot, (coin, sign, add_risk, usd)), bots)
        if after <= now + 1e-9:
            continue
        free = lim - now
        kk = 0.0 if free <= 0 else min(1.0, free / (after - now))
        if kk < k:
            k = kk
            why = (f"дневной риск {name} ${now:.0f} из ${lim:.0f} ({school_var_share():.0%} VaR счёта"
                   + (f", рукав ≤ {sh:.0%} кошелька" if name != "учебного кошелька" else "") + f"): {how}")
    if k < 1:
        STATS["core"]["кошелёк: " + ("нет места" if k <= 0 else "урезано")] += 1
    return add_risk * k, why


# ---------------- потолок капсулы — доля общего VaR счёта (04.12, сверка торговли с правилами, пункт 2) ----------------
# Закон «≤50% на стратегию» считался по ботам: тренд, пробой и CTA — три бота по ≤50% каждый, а вместе семья тренда
# держала ≈65% валовой (одна ставка, одна сторона), пары и кэрри — 0. Как у мульти-менеджеров (Millennium, Citadel):
# предел риска ставится на капсулу (один источник дохода), а не на трейдера внутри неё. Капсула — одна карта
# charter.capsule_of (ядро и учебный кошелёк вместе: sch_cta_trend — та же капсула тренда). Капсула берёт не больше
# CAPSULE_VAR_SHARE (50%) общего потолка счёта той же меркой var_risk; заявка, которая VaR капсулы не повышает (хедж,
# нога пары), не ограничивается. Страховка и контроль — вне. Закон счёта −3% (core_room) проверяется после и главнее.
CAPSULE_FREE = ("insurance", "control")


def capsule_var_share() -> float:
    return _f("CAPSULE_VAR_SHARE", BOOK_SHARE_MAX, 0.0, 1.0)


def capsule_var_on(eng) -> bool:
    return (core_cap_on(eng) and os.getenv("RISK_CORE_MODE", "stops").lower() == "var"
            and 0 < capsule_var_share() < 1)


def capsule_of(eng, bot: str) -> str | None:
    from .charter import capsule_of as _cap
    try:
        return _cap(bot, _bot_obj(eng, bot))
    except Exception:  # noqa: BLE001
        return _cap(bot)


def capsule_bots(eng, cap: str) -> set:
    return {b for b in eng.account.sleeves if capsule_of(eng, b) == cap}


def spread_ok(eng, bots: set) -> bool:
    """Условия 90% (08:31 UTC): идея капсулы на ≥ LEARN_MIN_COINS (4) монетах, ни одна > LEARN_COIN_MAX (30%) денег
    капсулы, бета-хедж включён (≥10% риска против отскока держит хедж/нейтраль)."""
    try:
        from . import betahedge
        from .codex import is_neutral
        if not betahedge.on():
            return False
        px = eng.prices or {}
        # аудитор 05.12: не флаг, а факт — хедж и нейтраль в деньгах ≥ LEARN_BOUNCE_MIN (10%) денег капсулы
        guard = 0.0
        for b, sl in eng.account.sleeves.items():
            if b == betahedge.NAME or is_neutral(b):
                guard += sum(abs(getattr(ps, "qty", 0) or 0) * px.get(c, 0.0) for c, ps in sl.positions.items())
        by: dict = {}
        for b in bots:
            sl = eng.account.sleeves.get(b)
            for c, ps in (sl.positions.items() if sl is not None else ()):
                q = getattr(ps, "qty", 0) or 0
                if q and c in px:
                    by[c] = by.get(c, 0.0) + abs(q) * px[c]
        tot = sum(by.values())
        return len(by) >= int(_f("LEARN_MIN_COINS", 4, 2, 10)) and tot > 0 \
            and max(by.values()) / tot <= _f("LEARN_COIN_MAX", 0.30, 0.1, 0.5) \
            and guard >= _f("LEARN_BOUNCE_MIN", 0.10, 0.05, 0.5) * tot
    except Exception:  # noqa: BLE001
        return False


def protected_share(eng, bots: set) -> float:
    """Доля денег в позициях рукавов bots, у которых защитный стоп в безубытке или в прибыли (0…1)."""
    from .pilot import protective_stop
    px = eng.prices or {}
    tot = prot = 0.0
    for b in bots:
        sl = eng.account.sleeves.get(b)
        bobj = _bot_obj(eng, b)
        if sl is None:
            continue
        for c, ps in sl.positions.items():
            q = getattr(ps, "qty", 0) or 0
            if not q or c not in px:
                continue
            usd = abs(q) * px[c]
            tot += usd
            try:
                st, _ = protective_stop(eng, bobj, c, q, ps.avg) if bobj is not None else (None, "")
            except Exception:  # noqa: BLE001
                st = None
            if st is not None and (st - ps.avg) * (1 if q > 0 else -1) >= 0:
                prot += usd
    return prot / tot if tot > 0 else 0.0


def capsule_var_room(eng, bot: str, coin: str, sign: int, add_risk: float, usd: float) -> tuple[float, str]:
    """Сколько $ риска до стопов заявке можно добавить под долей капсулы в VaR счёта."""
    if add_risk <= 0 or not capsule_var_on(eng):
        return add_risk, ""
    cap = capsule_of(eng, bot)
    if cap is None or cap in CAPSULE_FREE:
        return add_risk, ""
    bots = capsule_bots(eng, cap) | {bot}
    hx = capsule_hedge(eng, bots)
    now, _ = var_risk(eng, hx or None, bots)
    after, how = var_risk(eng, pair_extras(eng, bot, (coin, sign, add_risk, usd)) + hx, bots)
    if after <= now + 1e-9:
        return add_risk, ""
    from . import learning                       # 05.12 обучение: трендовая капсула по ходу сильного рынка — до 90%
    sh = learning.capsule_share(capsule_var_share(), strong_signal(eng, bot, sign), spread_ok(eng, bots))
    d_add = after - now                          # прирост заявки — от исходного риска капсулы (аудитор 05.12)
    if learning.on():
        # 05.12 Станислав 08:31 UTC («если сделка защищена… лимиты убрать»): позиции капсулы со стопом в безубытке
        # или в прибыли (люстра) в долю стратегии не идут — в потолке только незащищённый риск
        now = now * (1 - protected_share(eng, bots))
    lim = sh * core_cap_usd(eng)
    free = lim - now
    k = 0.0 if free <= 0 else min(1.0, free / d_add)
    if k >= 1:
        return add_risk, ""
    STATS["core"]["капсула: " + ("нет места" if k <= 0 else "урезано")] += 1
    return add_risk * k, (f"дневной риск капсулы «{cap}» ${now:.0f} из ${lim:.0f} ({sh:.0%} VaR "
                          f"счёта, закон ≤50% на стратегию — по капсулам): {how}")


def capsule_hedge(eng, bots: set) -> list:
    """04.12 (пачка единой модели): доля бета-хеджа книги, которая закрывает бету этой капсулы, — как её собственная
    нога (точнее мерка, предел капсулы тот же). Хедж делится между капсулами пропорционально их бете в сторону книги;
    капсула против беты книги доли хеджа не получает. [] — хеджа нет."""
    if os.getenv("CAPSULE_NET_HEDGE", "on").lower() in ("off", "no", "0"):
        return []
    sl = eng.account.sleeves.get("hedge")
    p = sl.positions.get("BTC") if sl is not None else None
    hq = getattr(p, "qty", 0) or 0
    px = (eng.prices or {}).get("BTC") or getattr(p, "avg", 0) or 0
    if not hq or not px:
        return []
    from .factor import _betas
    bt = _betas(eng)
    pr = eng.prices or {}
    def beta_of(names):
        return sum((getattr(q, "qty", 0) or 0) * (pr.get(c) or q.avg or 0) * bt.get(c, 1.0)
                   for n in names for c, q in eng.account.sleeves[n].positions.items() if n in eng.account.sleeves)
    book = beta_of([n for n in eng.account.sleeves if n != "hedge"])
    mine = beta_of([n for n in bots if n in eng.account.sleeves and n != "hedge"])
    if not book or mine * book <= 0 or hq * px * book >= 0:
        return []
    usd = abs(hq * px) * min(1.0, mine / book)
    stop = 0.02
    try:
        from . import pilot
        g = pilot.golden_stop(eng, "hedge", hq, p.avg, pilot.plan_budget(eng, "hedge", "BTC"), "BTC")
        if g is not None and p.avg:
            stop = abs(p.avg - g) / p.avg
    except Exception:  # noqa: BLE001
        pass
    return [("BTC", 1 if hq > 0 else -1, usd * stop, usd)]


def capsule_shares(eng) -> dict:
    """{капсула: {var, share_var, gross, share_gross}} — доли капсул в риске и в валовой (для отчёта загрузки)."""
    px = eng.prices or {}
    gross: dict = {}
    for b, sl in eng.account.sleeves.items():
        c = capsule_of(eng, b) or "?"
        for coin, p in sl.positions.items():
            q = getattr(p, "qty", 0) or 0
            if abs(q) > 1e-12:
                gross[c] = gross.get(c, 0.0) + abs(q) * (px.get(coin) or p.avg or 0)
    tot_g = sum(gross.values()) or 1e-9
    out = {}
    for c, g in sorted(gross.items(), key=lambda x: -x[1]):
        v, _ = var_risk(eng, None, capsule_bots(eng, c)) if c != "?" else (0.0, "")
        out[c] = {"var": round(v, 2), "gross": round(g, 2), "share_gross": round(g / tot_g, 3)}
    tot_v = sum(x["var"] for x in out.values()) or 1e-9
    for x in out.values():
        x["share_var"] = round(x["var"] / tot_v, 3)
    _law_shares(eng, out)
    return out


def _law_shares(eng, out: dict) -> None:
    """05.12 п.19 (паритет риска капсул): доля капсулы по ЗАКОНУ — её риск к дневному бюджету книги, как его меряет
    capsule_var_room (≤50% на стратегию; в обучении на демо — только незащищённый риск, сильный разложенный тренд до
    90%, «да» Станислава 08:29/08:31 UTC). share_var (к сумме капсул) — концентрация: 93% у тренда при пустых
    соседях не нарушение закона, а недогруз остальных капсул (чинит загрузка, а не урезание тренда)."""
    try:
        from . import learning, factor
        budget = core_cap_usd(eng)
        base = capsule_var_share() if 0 < capsule_var_share() < 1 else BOOK_SHARE_MAX
        strong = bool(factor.strong(eng))
    except Exception:  # noqa: BLE001
        return
    if not budget or budget <= 0:
        return
    for c, x in out.items():
        if c == "?" or c in CAPSULE_FREE:
            continue
        bots = capsule_bots(eng, c)
        try:
            un = x["var"] * (1 - protected_share(eng, bots)) if learning.on() else x["var"]
            trend = any(_is_trend(eng, b) for b in bots)
            cap = learning.capsule_share(base, strong and trend, spread_ok(eng, bots))
        except Exception:  # noqa: BLE001
            continue
        x.update({"unprot_var": round(un, 2), "budget_share": round(un / budget, 3), "cap": round(cap, 3)})


def _is_trend(eng, bot: str) -> bool:
    try:
        from . import ddbasis
        return bool(ddbasis.is_trend(bot, _bot_obj(eng, bot)))
    except Exception:  # noqa: BLE001
        return False



# ---------------- экспозиция и залог счёта (04.12, рамки демо-крипты, вариант A) ----------------
# Станислав 04.12 (карточка через координатора): валовая до 400–500%, чистая (лонг − шорт) ≤ 100% счёта, залог ≤ 50% счёта,
# плечо до 10x на монетах уровня A и 3–4x на мелких, стоп минимум в 3 раза ближе ликвидации. Законы 1%/−3%/−20% те же.
# Как у prime-брокера: залог позиции = объём / плечо монеты; плечо = min(плечо уровня, 1 / (3 × расстояние до стопа +
# поддержка)) — тогда ликвидация всегда ≥ 3× дальше стопа, а залог честно растёт у широких стопов.
MAINT = 0.005


def lev_of(eng, coin: str, stop_frac: float) -> float:
    t = tier(eng, coin)
    cap = {"A": _f("RISK_LEV_A", 10.0, 1.0, 10.0), "B": _f("RISK_LEV_B", 5.0, 1.0, 10.0),
           "C": _f("RISK_LEV_C", 3.0, 1.0, 4.0)}[t]
    if stop_frac > 0:
        cap = min(cap, 1.0 / (3.0 * stop_frac + MAINT))
    return max(1.0, cap)


def exposure(eng) -> dict:
    """Валовая, чистая экспозиция и залог всего основного счёта (ядро и учебный кошелёк), $ и доли счёта."""
    from . import pilot
    px = eng.prices or {}
    gross = net = margin = 0.0
    for b, sl in eng.account.sleeves.items():
        for c, p in sl.positions.items():
            q = getattr(p, "qty", 0) or 0
            if abs(q) <= 1e-12:
                continue
            n = q * (px.get(c) or p.avg or 0)
            g = pilot.golden_stop(eng, b, q, p.avg, pilot.plan_budget(eng, b, c), c)
            d = abs(p.avg - g) / p.avg if (g is not None and p.avg) else 0.02
            gross, net, margin = gross + abs(n), net + n, margin + abs(n) / lev_of(eng, c, d)
    acc = max(eng.account.equity(px), 1e-9)
    return {"gross": gross, "net": net, "margin": margin, "acc": acc,
            "gross_pct": gross / acc, "net_pct": net / acc, "margin_pct": margin / acc}


def expo_on(eng) -> bool:
    return _is_main(eng) and os.getenv("RISK_EXPO", "on").lower() not in ("off", "0", "")


def exposure_cap(eng, bot: str, coin: str, sign: int, usd: float, price: float) -> tuple[float, str] | None:
    """Потолок объёма заявки в $ по чистой экспозиции и залогу счёта; None — не ограничивает."""
    if not expo_on(eng) or usd <= 0 or not price:
        return None
    from . import pilot
    x = exposure(eng)
    acc = x["acc"]
    net_max, mar_max = _f("RISK_NET_MAX", 1.0, 0.0, 1.0) * acc, _f("RISK_MARGIN_MAX", 0.5, 0.0, 0.5) * acc
    by_net = net_max - sign * x["net"]                          # встречная заявка уменьшает |чистую| — место шире
    fl = pilot.gold_floor(eng, coin, bot)
    d = (fl / price) if fl > 0 else 0.02
    lev = lev_of(eng, coin, d)
    by_mar = (mar_max - x["margin"]) * lev
    out = []
    if by_net < usd:
        out.append((max(0.0, by_net), f"чистая экспозиция счёта {x['net_pct']:+.0%} (потолок ±{net_max / acc:.0%})"))
    if by_mar < usd:
        out.append((max(0.0, by_mar), f"залог счёта {x['margin_pct']:.0%} (потолок {mar_max / acc:.0%}, "
                                      f"плечо {coin} {lev:.1f}x: ликвидация ≥3× дальше стопа)"))
    if not out:
        return None
    cap, why = min(out)
    STATS["core"]["экспозиция: " + why.split(" (")[0].split(" счёта")[0]] += 1
    return cap, why



# ---------------- единый владелец беты к BTC и валовой экспозиции (04.12, карта конфликтов аудитора) ----------------
# Корень: потолки жили в 4 местах с разными числами — factor.py (15/25/50% в коде, 30% в settings.env), kb/select.py
# (15/25/50% в отчёте), арена (бета ≤ 1 у двойников *_beta) и скрытый 1,25 × плечо валовой в engine._ctx и brain.limits.
# Теперь числа живут только здесь, остальные места их читают (тест-контракт tests/test_riskdial.py::test_single_owner_*).
# Числа по умолчанию — прежние из кода (15/25/50%, 1,25 × плечо), на сервере settings.env ставит 30% везде (Станислав
# 04.12 08:18: «зависимость от BTC до 30%»); жёсткий верх 50% и 1,25 × плечо — законы не ослаблены.
BETA_HARD_MAX = 0.50          # Станислав 04.12: «максимум 50%» — выше не поднимается никакой настройкой
BETA_TWIN_MAX = 1.0           # двойники арены *_beta: бета книги рукава ≤ 1 капитала рукава
GROSS_MULT = 1.25             # валовая всех позиций ≤ 1,25 × плечо × счёт (при 4x — 500%, рамка варианта A)


def beta_caps() -> dict:
    """Потолок чистой беты книги основного к BTC (доля счёта) по силе рынка BTC: weak / neutral / strong."""
    lo = _f("BETA_CAP_EQ", 0.15, 0.0, BETA_HARD_MAX)
    return {"weak": lo, "neutral": max(lo, _f("BETA_CAP_MID", 0.25, 0.0, BETA_HARD_MAX)),
            "strong": max(lo, _f("BETA_CAP_TREND", 0.50, 0.0, BETA_HARD_MAX))}


def beta_cap(eng, side: int = 0) -> float:
    """Потолок для входа в сторону side (+1 лонг-бета, −1 шорт-бета, 0 — для отчёта). Против хода BTC — всегда weak."""
    from . import factor
    c = beta_caps()
    k, d = factor._btc(eng)
    if k == "weak" or not d or (side and side != d):
        return round(c["weak"], 4)
    return round(c["strong"] if k == "strong" else c["neutral"], 4)


def beta_target(cap: float) -> float:
    """Цель беты: выше неё вход в ту же сторону — вдвое (BETA_TARGET_EQ, не выше потолка)."""
    return min(_f("BETA_TARGET_EQ", cap, 0.0, BETA_HARD_MAX), cap)


def twin_beta_cap_usd(bobj, base: float) -> float:
    """Потолок беты рукава двойника арены (`beta_cap` в параметрах стратегии), не выше BETA_TWIN_MAX."""
    return min(float(getattr(bobj, "beta_cap", 0) or 0), BETA_TWIN_MAX) * max(base, 0.0)


def gross_cap_usd(eng, eq: float) -> float:
    """Валовая экспозиция всех позиций счёта, $ (бывший скрытый 1,25 × плечо в engine._ctx и brain.limits)."""
    return _f("RISK_GROSS_MULT", GROSS_MULT, 0.0, GROSS_MULT) * float(getattr(eng, "mult", 1.0) or 1.0) * max(eq, 0.0)


def snapshot(eng) -> dict:
    """Для utilization.json / heartbeat: сколько раз сработал каждый слой с запуска процесса."""
    out = {"pool": dict(STATS["pool"]), "conv": dict(STATS["conv"]), "dd": dict(STATS["dd"]),
           "modes": {"RISK_POOL": os.getenv("RISK_POOL", "off"), "RISK_CONV": os.getenv("RISK_CONV", "off"),
                     "RISK_DD": os.getenv("RISK_DD", "off")},
           "last": list(STATS["last"])[-5:]}
    try:
        out["caps"] = {"beta": beta_caps(), "gross_mult": _f("RISK_GROSS_MULT", GROSS_MULT, 0.0, GROSS_MULT)}
        try:
            out["conv_proof"] = {b: twin_proof(eng, b)[1] for b in ("trend", "breakout", "grid")}
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass
    try:
        if _is_main(eng):
            b, u, l, s = _core_budget(eng)
            acc = eng.account.equity(eng.prices or {})
            allow = _day_law() * acc + min(0.0, _day(eng)) * acc - b - s - gap_mult("B") * l
            out["core"] = {"budget": round(b, 2), "used": round(u, 2), "loans": round(l, 2), "school": round(s, 2),
                           # 04.12 аудитор: «займы» = риск сверх своего лимита; он бывает и без займа — лимит бота
                           # падает после входа (убыток рукава, наклон долей). over > 0 — граница превышена: новых
                           # займов нет, боты сверх лимита входят только в пределах своего лимита (pool_extra = 0)
                           "over": round(max(0.0, -allow), 2), "over_bots": _over_bots(eng)}
            if core_cap_on(eng):
                eff, gross, how = core_risk(eng)
                if os.getenv("RISK_CORE_MODE", "stops").lower() == "var":
                    vr, vhow = var_risk(eng)
                    out["core"].update({"day_risk": round(vr, 2), "day_risk_how": vhow})
                if os.getenv("RISK_CORE_MODE", "stops").lower() == "var" and \
                        os.getenv("CAPSULE_REPORT", "on").lower() not in ("off", "no", "0"):
                    # доли капсул в VaR и валовой — всегда (учёт), предел — только при capsule_var_on
                    out["core"].update({"capsules": capsule_shares(eng),
                                        "capsule_cap": (round(capsule_var_share() * core_cap_usd(eng), 2)
                                                        if capsule_var_on(eng) else None)})
                if wallet_var_on(eng):
                    sv, _ = var_risk(eng, None, {b for b in eng.account.sleeves if _school(b)})
                    out["core"].update({"school_var": round(sv, 2), "school_cap": round(school_cap_usd(eng), 2)})
                out["core"].update({"open_net": round(eff, 2), "open_gross": round(gross, 2),
                                    "open_cap": round(core_cap_usd(eng), 2), "open_how": how,
                                    "cap_hits": dict(STATS["core"])})
            if expo_on(eng):
                x = exposure(eng)
                out["core"].update({"gross_pct": round(x["gross_pct"], 3), "net_pct": round(x["net_pct"], 3),
                                    "margin_pct": round(x["margin_pct"], 3)})
    except Exception:  # noqa: BLE001
        pass
    return out
