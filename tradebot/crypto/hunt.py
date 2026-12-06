"""Разведка сильных трендов + охотники лонг/шорт (04.12.2026, просьба Станислава, пункт 2 сообщения 04:18 UTC).

Станислав: «отдел разведки должен находить на рынке монеты, которые сейчас показывают по теханализу хороший тренд —
хорошее падение, хороший лонг или хороший разворот, 5–6 свечей подряд… Мы быстрые ребята: залетели, посмотрели,
какая монета падает, заходим, заработали, пошли в другую. Боты по лонгу работают всегда, боты по шорту — всегда.
Это и есть решение зависимости от биткоина». Дополнение координатора: только Bybit, оборот ≥ $5 млн в сутки, без
свежих мемкоинов (правило 7), вход мейкером, книга лонгов и книга шортов всегда в работе, у каждой своя доля;
начинаем на арене, дальше — конвейер (≥30 сделок) → учебный кошелёк → ядро.

Как это делают лучшие (сверка с tradebot/kb: momentum/breakout/«scanner» трейдеров, базы стратегий фондов):
  * проп-скальперы (SMB Capital, «in play»): каждое утро и весь день сканер «монет в игре» — объём к норме ×2+,
    пробой уровня, серия свечей; торгуют только их, а не весь список;
  * CTA / Man AHL: тренд — знак движения, размер — от волатильности (стоп в ATR, риск сделки фиксирован);
  * Jump / Wintermute: вход пассивной заявкой (мейкер) — комиссия ниже, но заявка может не исполниться;
  * Turtle / Минервини: пробой N-дневного (у нас N-свечного) уровня на объёме, стоп за свечой пробоя,
    «не догонять» — далеко от средней не входим;
  * Freqtrade/Jesse-скальперы: трейлинг после +X%, стоп по времени, если идея не пошла.
Наш ускоритель (мы ИИ и код): сканер смотрит ВСЕ перпы Bybit раз в 5 минут (человек — 10–20 графиков), вход
за секунды после закрытия свечи, у каждой позиции стоп с первой секунды, решение и причина пишутся в журнал.

Пессимист (что сломает): 1) мелкие монеты — шире спред и проскальзывание, на демо Bybit цена исполнения у них
завышена → считаем вход мейкером только если цена сама дошла до заявки, выход по стопу — тейкер + проскальзывание
не меньше полуспреда и 0,05%; 2) сильная серия часто выдыхается (догоняем «на хаях») → фильтр растяжения от EMA20
и запрет на свечу-выброс; 3) малые монеты всё равно связаны с BTC в обвал → книга шортов отдельно, лимит на книгу;
4) ложные пробои → вход только по закрытой свече и с объёмом. Мерило — живая статистика ≥30 сделок, не бэктест.

Законы риска не ослабляются: стоп у каждой позиции (ставится вместе со входом), риск сделки 0,5% книги (1% × 0,5 —
новая стратегия), не больше 6 позиций на книгу и одна позиция на монету, суммарная позиция книги ≤ 2× её капитала,
день книги −3% → новых входов нет до конца суток (UTC), стоп-кран: −5% от пика → риск вдвое, −7,5% → всё закрыть
и пауза до ручного /resume.

Где работает: служба арены (scripts/run_arena.py) — отдельный поток, свой счёт у каждой книги ($10 000, как у бота
арены), основной счёт не трогает. Файлы — в папке арены: hunt.json (кандидаты, книги, позиции — его читает мозг и
отчёты), hunt_trades.csv (закрытые сделки). HUNT=off — выключить. Мозгу: brief() — короткая справка «кто в игре».
"""
from __future__ import annotations

import csv
import json
import math
import os
import re
import statistics
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import pauses

API = "https://api.bybit.com"
TF_MIN = int(os.getenv("HUNT_TF", "15"))                  # свеча сканера, минуты
TF_FAST = int(os.getenv("HUNT_TF_FAST", "5"))             # 04.12: второй таймфрейм — быстрые тренды (0 — выкл)
SCAN_S = float(os.getenv("HUNT_SCAN_S", "300"))           # сканер раз в 5 минут
MANAGE_S = float(os.getenv("HUNT_MANAGE_S", "20"))        # ведение позиций и заявок
MIN_TURNOVER = float(os.getenv("HUNT_MIN_TURNOVER", "5e6"))   # оборот за 24 ч, $
MAX_SPREAD = float(os.getenv("HUNT_MAX_SPREAD", "0.0015"))    # спред ≤ 0,15%
MIN_AGE_D = 30                                            # правило 7: монета на бирже не меньше 30 дней
DEEP_N = int(os.getenv("HUNT_DEEP_N", "40"))              # сколько монет смотрим по свечам за проход
CAPITAL = float(os.getenv("HUNT_CAPITAL", "10000"))       # счёт каждой книги
RISK = float(os.getenv("HUNT_RISK", "0.005"))             # риск сделки: 1% × 0,5 (новая стратегия)
MAX_OPEN = int(os.getenv("HUNT_MAX_OPEN", "6"))
MAX_GROSS = 2.0                                           # позиции книги ≤ 2× её капитала
DAY_STOP = 0.03                                           # закон: день −3% — новых входов нет
CRANE_HALF, CRANE_STOP = 0.05, 0.075                      # стоп-кран капсулы (crane.py)
FEE_MAKER, FEE_TAKER = 0.0002, 0.00055                    # Bybit перпы, обычный уровень
SLIP_MIN = 0.0005
ORDER_TTL_S = int(os.getenv("HUNT_ORDER_TTL_S", "900"))   # 04.12: заявка на откате живёт 15 минут (было 3 мин у цены)
PULLBACK_ATR = float(os.getenv("HUNT_PULLBACK_ATR", "0.25"))  # 04.12: вход на откате, а не на выдохе серии (×ATR от цены)
CHAND_ATR = float(os.getenv("HUNT_CHAND_ATR", "3") or 0)   # 05.12: люстра сильного пробоя, ATR 15 мин; 0 — как было
CHAND_HOLD_S = 48 * 3600                                      # люстра держит ход до двух суток (время — не выход)
COOL_S = pauses.after_stop_s()                            # после стопа ≤ 1 мин (04.12, было 2 ч; закон «паузы недопустимы»)
TIME_STOP_S, MAX_HOLD_S = 4 * 3600, 12 * 3600
STREAK = 5
SCORE_MIN = float(os.getenv("HUNT_SCORE_MIN", "2.5"))
# 04.12 уровни силы сигнала (как у проп-скальперов «A+/A/B setup»): сильный — полный размер, средний — ×0,5,
# слабый — разведка ×0,25. Законы риска те же: риск сделки ≤ RISK, стоп у каждой позиции.
TIERS = ((4.0, "сильный", 1.0), (3.0, "средний", 0.5), (SCORE_MIN, "слабый", 0.25))


def htf_agrees(bars15: list[dict], p: dict) -> bool:
    """Старший таймфрейм (15 мин) согласен с быстрым сигналом: EMA20 за EMA50 в ту же сторону и RSI не в крайности.
    Разворот проверку тренда не проходит по смыслу — для него только RSI. 04.12: 3 из 4 стопов — 5-мин пробои против 15 мин."""
    if len(bars15) < 60:
        return False
    cl = [x["c"] for x in bars15]
    r = rsi(cl)
    if (p["d"] < 0 and r < RSI_LO) or (p["d"] > 0 and r > RSI_HI):
        return False
    if "разворот" in p.get("kind", ""):
        return True
    return (ema(cl, 20) - ema(cl, 50)) * p["d"] > 0


def tier(score: float) -> tuple[str, float]:
    for lo, name, k in TIERS:
        if score >= lo:
            return name, k
    return "", 0.0
BOOKS = {"hunt_long": 1, "hunt_short": -1, "hunt_listing": -1, "hunt_long_tp": 1, "hunt_short_tp": -1,
         "hunt_long_be": 1, "hunt_short_be": -1, "hunt_long_down": 1}
# 05.12 (аудитор): тень лонга в падении для мандата кошелька «лонг только в росте/боковике». Входит только когда отдел
# режима основного говорит «падение», только по сильным сигналам и размером ×0,25. 30 сделок в плюсе (мерка honest) —
# основание пустить sch_hunt_long в падении ×0,25; строка в config/experiments.csv.
DOWN_ONLY = {"hunt_long_down": 0.25}
# 04.12 двойники с частичной фиксацией (разбор 39 сделок: 19 дошли до +1R, 15 из них закрыты около 0 — безубыток
# отдавал прибыль). 05.12 живое за сутки: двойник лучше основной с обеих сторон (шорт +$76 против +$39, лонг −$21
# против −$28) — поменяли местами (правило №8, аудитор): основные книги берут половину на +1R, старый выход
# (только безубыток на +1R) — двойники *_be для сверки. Книги *_tp доводят открытые позиции и новых не берут.
PARTIAL = {"hunt_long", "hunt_short", "hunt_long_tp", "hunt_short_tp", "hunt_long_down"}
RETIRED = {"hunt_long_tp", "hunt_short_tp"}
PARTIAL_FRAC = 0.5
NAMES = {"hunt_long_tp": "Охотник-двойник: лонг, половина на +1R (доводит открытые)",
         "hunt_short_tp": "Охотник-двойник: шорт, половина на +1R (доводит открытые)",
         "hunt_long_be": "Охотник-двойник: лонг, старый выход (безубыток на +1R)",
         "hunt_long_down": "Охотник-тень: лонг в падении рынка, только сильные ×0,25",
         "hunt_short_be": "Охотник-двойник: шорт, старый выход (безубыток на +1R)",
         "hunt_long": "Охотник: лонг сильных трендов", "hunt_short": "Охотник: шорт сильных падений",
         "hunt_listing": "Наша: шорт выдоха после листинга"}
# 04.12 kb/ours.py listing_fade_fast: новые перпы Bybit (launchTime из instruments-info, без ленты объявлений) —
# от 15 минут до 7 дней на бирже, оборот ≥ $10 млн, спред ≤ 0,3%, не мемкоин (правило 7). Вход — первая нижняя вершина
# на 15-мин свечах после пика листинга, стоп над пиком (≤ 15%), риск 0,25% книги, цель −30% от пика, 4 ч.
LISTING_MIN_S, LISTING_MAX_S = 15 * 60, 7 * 86400
LISTING_MIN_TURN = float(os.getenv("HUNT_LISTING_MIN_TURNOVER", "1e7"))
LISTING_MAX_SPREAD, LISTING_MAX_STOP, LISTING_RISK, LISTING_HOLD_S = 0.003, 0.15, 0.5, 4 * 3600
LISTING_DENY = {x.strip().upper() for x in os.getenv("HUNT_LISTING_DENY", "").split(",") if x.strip()}
MEME = re.compile(r"(?:^|\d)(?:PEPE|SHIB|FLOKI|BONK|DOGE|WIF|TRUMP|MELANIE|FARTCOIN|PNUT|GOAT|MOODENG|POPCAT|BRETT|MEW|"
                  r"TURBO|NEIRO|CHILLGUY|BOME|MYRO|SLERF|PUMP|MOG|BABY|DOOD|FWOG|VINE|JELLY)")
TRADFI = {"commodity", "forex", "stock", "etf", "index"}


def on() -> bool:
    return os.getenv("HUNT", "on").lower() not in ("off", "no", "0")


# ---------------- индикаторы (свечи: dict t,o,h,l,c,v — старые первыми) ----------------
def ema(xs: list[float], n: int) -> float:
    if not xs:
        return 0.0
    k, e = 2 / (n + 1), xs[0]
    for x in xs[1:]:
        e += k * (x - e)
    return e


def atr(bars: list[dict], n: int = 14) -> float:
    if len(bars) < n + 1:
        return 0.0
    tr = [max(b["h"], a["c"]) - min(b["l"], a["c"]) for a, b in zip(bars[-n - 1:-1], bars[-n:])]
    return sum(tr) / n


def rsi(closes: list[float], n: int = 14) -> float:
    if len(closes) < n + 1:
        return 50.0
    up = dn = 0.0
    for p, c in zip(closes[-n - 1:-1], closes[-n:]):
        up += max(c - p, 0.0)
        dn += max(p - c, 0.0)
    return 100.0 if dn == 0 else 100 - 100 / (1 + up / dn)


# 04.12 разбор 4 стопов шорта кошелька (01:01 NY: ENA, ETH, GRASS, HYPE — все пробои вниз на 5 мин в один проход,
# все выбиты одним отскоком за 12–17 мин, стоп 0,7–0,9%): 1) стоп считался от ATR 5-мин свечи — для скальпинга
# в рынке −9% за сутки это шум; теперь ATR не меньше 15-мин (размер по риску сам становится меньше);
# 2) пробой вниз при перепроданности (RSI < 25) — продаём дно, как и лонг при RSI > 75 — не входим (кроме разворота);
# 3) один проход сканера даёт сигналы по связанным монетам — это одна ставка: входить можно только в MAX_NEW
# лучших на сторону за проход (entry_ok), остальные — справка.
RSI_LO, RSI_HI = 25.0, 75.0
MAX_NEW = int(os.getenv("HUNT_MAX_NEW", "2"))


def pattern(bars: list[dict], chg24: float = 0.0) -> dict | None:
    """Сильный паттерн на закрытых свечах → {'d': ±1, 'score', 'kind', 'why', 'atr'} или None.
    Серия: ≥5 свечей подряд одного цвета и ход ≥ 1,5 ATR. Пробой: закрытие за экстремумом 48 свечей.
    Объём: средний за 5 свечей ≥ 1,8× медианы 48. Разворот: за сутки ±8% и три свечи против с выходом за EMA20.
    Не догоняем: цена дальше 4 ATR от EMA20 или последняя свеча шире 3 ATR (выброс) — нет сигнала."""
    if len(bars) < 60:
        return None
    a = atr(bars)
    if a <= 0:
        return None
    cl = [b["c"] for b in bars]
    last = bars[-1]
    e20, e50 = ema(cl[-120:], 20), ema(cl[-120:], 50)
    vol_ratio = (sum(b["v"] for b in bars[-5:]) / 5) / max(statistics.median(b["v"] for b in bars[-53:-5]), 1e-12)
    out = []
    for d in (1, -1):
        score, kinds = 0.0, []
        run = 0
        for b in reversed(bars):
            if (b["c"] - b["o"]) * d > 0:
                run += 1
            else:
                break
        move = (last["c"] - bars[-1 - run]["c"]) * d if run else 0.0
        if run >= STREAK and move >= 1.5 * a:
            score += 1.5 + 0.25 * min(run - STREAK, 4)
            kinds.append(f"серия {run} свечей")
        prior = bars[-49:-1]
        lvl = max(b["h"] for b in prior) if d > 0 else min(b["l"] for b in prior)
        if (last["c"] - lvl) * d > 0:
            score += 1.5
            kinds.append("пробой 48 свечей")
        if (chg24 * d) <= -0.08 and all((b["c"] - b["o"]) * d > 0 for b in bars[-3:]) and (last["c"] - e20) * d > 0 \
                and (last["c"] - max(b["h"] for b in bars[-9:-3]) if d > 0 else min(b["l"] for b in bars[-9:-3]) - last["c"]) > 0:
            score += 2.0
            kinds.append(f"разворот после {chg24:+.0%} за сутки")
        if not kinds:
            continue
        if vol_ratio >= 1.8:
            score += 1.0
            kinds.append(f"объём ×{vol_ratio:.1f}")
        if (e20 - e50) * d > 0 and (last["c"] - e20) * d > 0:
            score += 0.5
            kinds.append("EMA20 за EMA50")
        if abs(last["c"] - e20) > 4 * a or (last["h"] - last["l"]) > 3 * a:
            continue                                   # растянуто или выброс — не догоняем
        if vol_ratio < 1.2:
            continue                                   # движение без объёма — ложное
        r = rsi(cl)
        if "разворот" not in kinds[0] and ((d < 0 and r < RSI_LO) or (d > 0 and r > RSI_HI)):
            continue                                   # пробой в перепроданность/перекупленность — не продаём дно
        out.append({"d": d, "score": round(score, 2), "kind": kinds[0], "why": ", ".join(kinds), "atr": a,
                    "close": last["c"], "vol_x": round(vol_ratio, 2)})
    if not out:
        return None
    return max(out, key=lambda x: x["score"])


# 06.12 (Станислав: «закрыть прежнее слабое место»; сторож топ-5: CKB +92%, STRK +86% за сутки, книга взяла 0,2% хода).
# pattern() ловит начало хода: серия/пробой с объёмом, «не догоняем дальше 4 ATR от EMA20», RSI ≤ 75. Тренд, идущий
# сутки, через этот фильтр не проходит никогда — у него каждый час RSI > 75 и цена далеко от средней. Фонды (CTA,
# свинг-трейдеры уровня Минервини/Дарваса) входят в такой тренд не вдогонку, а на ОТКАТЕ к средней или на новом
# пробое после паузы. own_trend() — это состояние «у монеты свой сильный ход» (за сутки ≥ OWN_CHG в сторону, EMA20 за
# EMA50 на 15 мин, цена за EMA50) и вход: откат к EMA20 (минимум последних 4 свечей у средней, последняя свеча в нашу
# сторону и закрылась за EMA20) или новый пробой 48 свечей без вертикальной свечи. Не входим после вертикальной свечи
# (диапазон > 2 ATR) и дальше 2,5 ATR от EMA20. Стоп — за свингом 6 свечей. Скам-флаг и уровень размера — как у всех.
OWN_CHG = float(os.getenv("HUNT_OWN_CHG", "0.08"))
OWN_MAX_NEW = int(os.getenv("HUNT_OWN_MAX_NEW", "3"))
OWN_WATCH = int(os.getenv("HUNT_OWN_WATCH", "10"))
OWN_SCORE = 3.0                                    # уровень «средний»: размер ×0,5 (половина на раннем сигнале)


def own_state(bars: list[dict], chg24: float) -> int:
    """±1 — у монеты свой сильный ход в эту сторону (по сути, без условия входа), 0 — нет."""
    if len(bars) < 60:
        return 0
    cl = [b["c"] for b in bars]
    e20, e50 = ema(cl[-120:], 20), ema(cl[-120:], 50)
    for d in (1, -1):
        if chg24 * d >= OWN_CHG and (e20 - e50) * d > 0 and (cl[-1] - e50) * d > 0:
            return d
    return 0


def own_trend(bars: list[dict], chg24: float) -> dict | None:
    """Вход в уже идущий свой тренд монеты: откат к EMA20 или новый пробой 48 свечей, не после вертикальной свечи."""
    d = own_state(bars, chg24)
    if not d:
        return None
    a = atr(bars)
    if a <= 0:
        return None
    cl = [b["c"] for b in bars]
    last = bars[-1]
    e20 = ema(cl[-120:], 20)
    if (last["h"] - last["l"]) > 2 * a or abs(last["c"] - e20) > 2.5 * a:
        return None                                   # вертикальная свеча или растянуто — ждём отката
    if (last["c"] - last["o"]) * d <= 0 or (last["c"] - e20) * d <= 0:
        return None                                   # последняя свеча не в нашу сторону или закрылась за средней
    w4 = bars[-4:]
    touch = (min(b["l"] for b in w4) - e20 <= 0.5 * a) if d > 0 else (e20 - max(b["h"] for b in w4) <= 0.5 * a)
    prior = bars[-49:-1]
    lvl = max(b["h"] for b in prior) if d > 0 else min(b["l"] for b in prior)
    brk = (last["c"] - lvl) * d > 0
    if not (touch or brk):
        return None
    kind = "свой тренд: откат к EMA20" if touch else "свой тренд: новый пробой 48 свечей"
    w = bars[-6:]
    return {"d": d, "score": OWN_SCORE, "kind": kind, "own": True, "atr": a, "close": last["c"], "vol_x": 0.0,
            "swing": min(x["l"] for x in w) if d > 0 else max(x["h"] for x in w),
            "why": f"{kind}, за сутки {chg24:+.0%}"}


def listing_pattern(bars: list[dict], launch: float) -> dict | None:
    """Первая нижняя вершина после пика листинга (закрытые 15-мин свечи с момента старта торгов) → шорт."""
    bs = [b for b in bars if b["t"] >= launch - TF_MIN * 60]
    if len(bs) < 4:
        return None
    k = max(range(len(bs)), key=lambda i: bs[i]["h"])
    peak, last, prev = bs[k]["h"], bs[-1], bs[-2]
    if k > len(bs) - 3:                                # пик слишком свежий — вершины ниже ещё нет
        return None
    if not (last["h"] < peak * 0.98 and last["c"] < last["o"] and last["c"] < prev["l"] and last["c"] >= peak * 0.75):
        return None
    stop = peak * 1.002
    if (stop - last["c"]) / last["c"] > LISTING_MAX_STOP:
        return None
    return {"d": -1, "atr": atr(bs), "score": 5.0, "close": last["c"], "stop": stop, "take": peak * 0.7,
            "book": "hunt_listing", "why": f"листинг: первая нижняя вершина, {last['c'] / peak - 1:+.0%} от пика {peak:g}"}


def listings(tickers: list[dict], inst: dict, now: float) -> list[dict]:
    """Новые USDT-перпы Bybit (15 мин – 7 дней), ликвидные, не мемкоины и не TradFi."""
    tk = {t.get("symbol"): t for t in tickers}
    out = []
    for sym, i in inst.items():
        try:
            launch = float(i.get("launchTime") or 0) / 1000
        except ValueError:
            continue
        if not sym.endswith("USDT") or not launch or not (LISTING_MIN_S <= now - launch <= LISTING_MAX_S):
            continue
        if i.get("status", "Trading") != "Trading" or i.get("contractType", "LinearPerpetual") != "LinearPerpetual" \
                or str(i.get("symbolType", "")).lower() in TRADFI:
            continue
        base = sym[:-4]
        if MEME.search(base) or base in LISTING_DENY:
            continue
        t = tk.get(sym) or {}
        try:
            turn, bid, ask = float(t.get("turnover24h") or 0), float(t.get("bid1Price") or 0), float(t.get("ask1Price") or 0)
        except ValueError:
            continue
        if turn < LISTING_MIN_TURN or bid <= 0 or ask <= bid or (ask - bid) / ((ask + bid) / 2) > LISTING_MAX_SPREAD:
            continue
        out.append({"symbol": sym, "coin": base, "turnover": turn, "bid": bid, "ask": ask,
                    "spread": (ask - bid) / ((ask + bid) / 2), "chg24": float(t.get("price24hPcnt") or 0),
                    "last": float(t.get("lastPrice") or 0), "launch": launch})
    return out


# ---------------- биржа (публичные данные Bybit) ----------------
class Bybit:
    def __init__(self, session=None):
        import requests
        self.s = session or requests.Session()
        self._inst: tuple[float, dict] = (0.0, {})

    def _get(self, path: str, **params) -> dict:
        r = self.s.get(API + path, params=params, timeout=10)
        r.raise_for_status()
        j = r.json()
        if j.get("retCode") not in (0, None):
            raise RuntimeError(f"bybit {path}: {j.get('retMsg')}")
        return j.get("result") or {}

    def instruments(self, now: float) -> dict:
        if now - self._inst[0] < 6 * 3600 and self._inst[1]:
            return self._inst[1]
        out, cur = {}, ""
        for _ in range(5):
            res = self._get("/v5/market/instruments-info", category="linear", limit=1000, **({"cursor": cur} if cur else {}))
            for x in res.get("list", []):
                out[x["symbol"]] = x
            cur = res.get("nextPageCursor") or ""
            if not cur:
                break
        self._inst = (now, out)
        return out

    def tickers(self) -> list[dict]:
        return self._get("/v5/market/tickers", category="linear").get("list", [])

    def klines(self, symbol: str, minutes: int, limit: int = 200) -> list[dict]:
        rows = self._get("/v5/market/kline", category="linear", symbol=symbol, interval=str(minutes), limit=limit).get("list", [])
        bars = [{"t": int(r[0]) // 1000, "o": float(r[1]), "h": float(r[2]), "l": float(r[3]), "c": float(r[4]),
                 "v": float(r[6])} for r in rows]
        return sorted(bars, key=lambda b: b["t"])

    def depth(self, symbol: str) -> tuple[float, float]:
        """Глубина стакана в $ в пределах 0,5% от середины: (покупатели, продавцы)."""
        ob = self._get("/v5/market/orderbook", category="linear", symbol=symbol, limit=50)
        b = [(float(p), float(q)) for p, q in ob.get("b", [])]
        a = [(float(p), float(q)) for p, q in ob.get("a", [])]
        if not b or not a:
            return 0.0, 0.0
        mid = (b[0][0] + a[0][0]) / 2
        return (sum(p * q for p, q in b if p >= mid * 0.995), sum(p * q for p, q in a if p <= mid * 1.005))


def universe(tickers: list[dict], inst: dict, now: float) -> list[dict]:
    """Фильтр мусора: USDT-перп в торговле, не TradFi, оборот ≥ $5 млн, спред ≤ 0,15%, на бирже ≥ 30 дней,
    не мемкоин из списка правила 7."""
    out = []
    for t in tickers:
        sym = t.get("symbol", "")
        i = inst.get(sym) or {}
        if not sym.endswith("USDT") or i.get("status", "Trading") != "Trading" \
                or i.get("contractType", "LinearPerpetual") != "LinearPerpetual":
            continue
        if str(i.get("symbolType", "")).lower() in TRADFI:
            continue
        base = sym[:-4]
        if MEME.search(base) or base in ("BTC", "USDC", "USDE", "FDUSD"):
            continue                                   # BTC — фактор, от которого уходим; стейблы не торгуем
        try:
            turn = float(t.get("turnover24h") or 0)
            bid, ask = float(t.get("bid1Price") or 0), float(t.get("ask1Price") or 0)
            chg = float(t.get("price24hPcnt") or 0)
            launch = float(i.get("launchTime") or 0) / 1000
        except ValueError:
            continue
        if turn < MIN_TURNOVER or bid <= 0 or ask <= bid:
            continue
        spread = (ask - bid) / ((ask + bid) / 2)
        if spread > MAX_SPREAD:
            continue
        if launch and now - launch < MIN_AGE_D * 86400:
            continue
        out.append({"symbol": sym, "coin": base, "turnover": turn, "bid": bid, "ask": ask, "spread": spread,
                    "chg24": chg, "last": float(t.get("lastPrice") or (bid + ask) / 2),
                    "age_d": round((now - launch) / 86400, 1) if launch else None})
    return out


# ---- флаг скам-риска (04.12, Станислав: «фильтр скам-монет — юрисдикция разведки»). Вход НЕ запрещает: режет размер,
# плечо и общий лимит решает риск-офис по тем же полям. Только из того, что сканер и так знает (без новых запросов),
# плюс кэш токеномики scamguard (state_dir/kb/scam_cache.json: {"t", "coins": {монета: {level, why, t}}}), читается по mtime.
SCAM_MULT = {0: 1.0, 1: 0.5, 2: 0.25}
SCAM_YOUNG_D = 90
SCAM_THIN_TURN = 20e6
SCAM_PUMP, SCAM_PUMP_HI = 0.25, 0.5
SCAM_JUMP_1H = 0.30
SCAM_WIDE = 0.001
_SCAM_CACHE: dict = {"p": None, "mt": 0.0, "v": {}}


def scam_cache(path: Path | None) -> dict:
    if path is None:
        return {}
    try:
        mt = path.stat().st_mtime
    except OSError:
        return {}
    if _SCAM_CACHE["p"] != path or _SCAM_CACHE["mt"] != mt:
        try:
            v = json.loads(path.read_text()) or {}
            _SCAM_CACHE.update(p=path, mt=mt, v=v.get("coins", v) if isinstance(v.get("coins"), dict) else v)
        except (OSError, ValueError):
            return {}
    return _SCAM_CACHE["v"]


def scam_risk(u: dict, bars15: list[dict] | None = None, ext: dict | None = None) -> tuple[int, list[str]]:
    """Уровень скам-риска монеты: 0 нет, 1 внимание (размер ×0,5), 2 высокий (×0,25) и причины."""
    why, lvl = [], 0
    age = u.get("age_d")
    if age is not None and age < SCAM_YOUNG_D:
        why.append(f"на бирже {age:.0f} дн.")
    if u.get("turnover", 0) < SCAM_THIN_TURN:
        why.append(f"оборот ${u.get('turnover', 0) / 1e6:.0f} млн")
    ch = abs(u.get("chg24") or 0)
    if ch >= SCAM_PUMP:
        why.append(f"{(u.get('chg24') or 0):+.0%} за сутки")
        if ch >= SCAM_PUMP_HI:
            lvl = 2
    if u.get("spread", 0) > SCAM_WIDE:
        why.append(f"спред {u['spread']:.2%}")
    for i in range(4, len(bars15 or [])):
        a, b = bars15[i - 4]["c"], bars15[i]["c"]
        if a > 0 and abs(b / a - 1) >= SCAM_JUMP_1H:
            why.append(f"скачок {b / a - 1:+.0%} за час")
            lvl = 2
            break
    if why:
        lvl = max(lvl, 2 if len(why) >= 3 else 1)
    x = (ext or {}).get(u.get("coin", ""))
    if isinstance(x, dict) and x.get("level"):
        lvl = max(lvl, min(2, int(x.get("level") or 0)))
        w = x.get("why")
        why += list(w) if isinstance(w, list) else ([str(w)] if w else [])
    return lvl, why


# ---------------- книги ----------------
@dataclass
class Book:
    name: str
    side: int
    cash_pnl: float = 0.0
    peak: float = CAPITAL
    day: str = ""
    day_start: float = CAPITAL
    paused: str = ""
    pos: dict = field(default_factory=dict)        # symbol -> позиция
    orders: dict = field(default_factory=dict)     # symbol -> мейкер-заявка
    cool: dict = field(default_factory=dict)       # symbol -> до какого времени не входить
    wins: int = 0
    losses: int = 0

    def equity(self, px: dict) -> float:
        return CAPITAL + self.cash_pnl + sum(p["qty"] * (px.get(s, p["entry"]) - p["entry"]) * p["d"] for s, p in self.pos.items())

    def gross(self, px: dict) -> float:
        return sum(p["qty"] * px.get(s, p["entry"]) for s, p in self.pos.items())


class Hunt:
    def __init__(self, folder: Path, api: Bybit | None = None):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.api = api
        self.books = {n: Book(n, d) for n, d in BOOKS.items()}
        self.cands: list[dict] = []
        self.list_cands: list[dict] = []           # листинги — отдельно: в hunt.json «candidates» их не кладём
        self.watch: list[str] = []
        self.own: list[dict] = []
        self.scan_info: dict = {}
        self.px: dict[str, float] = {}
        self.quote: dict[str, dict] = {}
        self.last_scan = 0.0
        self.events: list[str] = []
        self.lock = threading.Lock()
        self.load()

    # ---- хранение ----
    def load(self) -> None:
        try:
            st = json.loads((self.dir / "hunt_state.json").read_text())
        except (OSError, ValueError):
            return
        for n, b in st.get("books", {}).items():
            if n in self.books:
                self.books[n] = Book(**{**b, "name": n, "side": BOOKS[n]})

    def save(self, now: float) -> None:
        st = {"books": {n: b.__dict__ for n, b in self.books.items()}}
        tmp = self.dir / "hunt_state.json.tmp"
        tmp.write_text(json.dumps(st, ensure_ascii=False))
        tmp.replace(self.dir / "hunt_state.json")
        view = {"t": now, "tf_min": TF_MIN, "scan": self.scan_info, "candidates": self.cands[:20], "watch": self.watch,
                "own_trend": getattr(self, "own", [])[:30],
                "books": {n: {"name": NAMES[n], "equity": round(b.equity(self.px), 2), "paused": b.paused,
                              "open": [{"symbol": s, "d": p["d"], "entry": p["entry"], "stop": p["stop"],
                                        "why": p["why"]} for s, p in b.pos.items()],
                              "orders": list(b.orders), "wins": b.wins, "losses": b.losses} for n, b in self.books.items()}}
        (self.dir / "hunt.json").write_text(json.dumps(view, ensure_ascii=False, indent=1))

    def _log(self, row: dict) -> None:
        p = self.dir / "hunt_trades.csv"
        new = not p.exists()
        with p.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)

    # ---- сканер ----
    def scan(self, now: float) -> list[dict]:
        inst = self.api.instruments(now)
        tick = self.api.tickers()
        uni = universe(tick, inst, now)
        self.quote = {u["symbol"]: u for u in uni}
        for t in tick:
            try:
                self.px[t["symbol"]] = float(t.get("lastPrice") or 0) or self.px.get(t["symbol"], 0)
            except (KeyError, ValueError):
                pass
        # глубже смотрим самых подвижных за сутки (в обе стороны) и самых оборотистых — там «монеты в игре»
        movers = sorted(uni, key=lambda u: -abs(u["chg24"]))[:DEEP_N * 3 // 4]
        liquid = sorted(uni, key=lambda u: -u["turnover"])[:DEEP_N]
        deep = list({u["symbol"]: u for u in movers + liquid}.values())[:DEEP_N]
        cands, own_now = [], []
        for u in deep:
            best, a15, b15 = None, 0.0, []
            for tf in [x for x in (TF_MIN, TF_FAST) if x]:
                try:
                    bars = self.api.klines(u["symbol"], tf, 200)
                except Exception:  # noqa: BLE001 — одна монета не мешает остальным
                    continue
                if bars and bars[-1]["t"] + tf * 60 > now:
                    bars = bars[:-1]                   # только закрытые свечи
                if tf == TF_MIN:
                    a15, b15 = atr(bars), bars
                p = pattern(bars, u["chg24"])
                if p and tf != TF_MIN and not htf_agrees(b15, p):
                    p = None                           # 04.12: 5-мин сигнал против 15-мин тренда — шум, не берём
                if p and (best is None or p["score"] > best["score"]):
                    best = {**p, "tf": tf}
                    w = bars[-6:]                      # 04.12 структура: экстремум 6 последних свечей — за ним стоп
                    best["swing"] = max(x["h"] for x in w) if p["d"] < 0 else min(x["l"] for x in w)
            if b15 and own_state(b15, u["chg24"]):
                own_now.append({"coin": u["coin"], "d": own_state(b15, u["chg24"]), "chg24": u["chg24"], "t": now})
                if best is None:
                    o = own_trend(b15, u["chg24"])     # 06.12: свой тренд на откате, когда начало хода уже позади
                    if o:
                        best = {**o, "tf": TF_MIN}
            if best:
                best["atr"] = max(best["atr"], a15)    # стоп не уже 15-мин волатильности
            p = best
            if p and p["score"] >= SCORE_MIN:
                tn, k = tier(p["score"])
                sl, sw = scam_risk(u, b15, scam_cache(self.dir.parent / "kb" / "scam_cache.json"))
                cands.append({**p, "symbol": u["symbol"], "coin": u["coin"], "turnover": round(u["turnover"]),
                              "spread": round(u["spread"], 5), "chg24": u["chg24"], "t": now, "tier": tn,
                              "size": k * SCAM_MULT[sl], "scam": sl, "scam_why": sw,
                              "why": f"{p['why']} [{p['tf']} мин, {tn}]" + (f" ⚠ скам-риск {sl}: {', '.join(sw)}" if sl else "")})
        cands.sort(key=lambda c: -c["score"])
        per, per_own = {1: 0, -1: 0}, {1: 0, -1: 0}
        for c in cands:
            if c.get("own"):                           # 06.12: свой тренд — своя квота, не спорит с началом хода
                c["entry_ok"] = per_own[c["d"]] < OWN_MAX_NEW
                per_own[c["d"]] += 1
                continue
            c["entry_ok"] = per[c["d"]] < MAX_NEW
            per[c["d"]] += 1
        own_now.sort(key=lambda o: -abs(o["chg24"]))
        self.own = own_now
        self.cands = cands
        lc = []
        for u in listings(tick, inst, now):
            self.quote[u["symbol"]] = u
            try:
                bars = self.api.klines(u["symbol"], TF_MIN, 200)
            except Exception:  # noqa: BLE001
                continue
            if bars and bars[-1]["t"] + TF_MIN * 60 > now:
                bars = bars[:-1]
            p = listing_pattern(bars, u["launch"])
            if p:
                lc.append({**p, "symbol": u["symbol"], "coin": u["coin"], "turnover": round(u["turnover"]),
                           "spread": round(u["spread"], 5), "chg24": u["chg24"], "t": now})
        self.list_cands = lc
        # 06.12: монеты со своим ходом — первыми в списке рукавов кошелька (иначе у них нет цен: CKB не в топ-20 оборота)
        self.watch = list(dict.fromkeys([o["coin"] for o in own_now if o["coin"].isalpha()][:OWN_WATCH]
                                        + [u["coin"] for u in liquid if u["coin"].isalpha()]))[:SCHOOL_N + OWN_WATCH]
        self.scan_info = {"t": now, "all": len(tick), "passed_filter": len(uni), "looked": len(deep),
                          "candidates": len(cands), "long": sum(c["d"] > 0 for c in cands),
                          "short": sum(c["d"] < 0 for c in cands), "listing": len(lc)}
        self.last_scan = now
        return cands

    # ---- входы ----
    def _risk_mult(self, b: Book) -> float:
        eq = b.equity(self.px)
        b.peak = max(b.peak, self._peak_val(b, eq))
        return 0.5 if eq <= b.peak * (1 - CRANE_HALF) else 1.0

    def main_regime(self) -> int:
        """Режим отдела основного (последняя строка <state_dir>/regime_log.csv): −1 падение, 0 боковик, +1 рост; 0 — нет данных."""
        p = self.dir.parent / "regime_log.csv"
        try:
            mt = p.stat().st_mtime
            if getattr(self, "_reg", None) and self._reg[0] == mt:
                return self._reg[1]
            last = p.read_text(encoding="utf-8").strip().splitlines()[-1].split(",")
            v = int(float(last[1]))
        except (OSError, ValueError, IndexError):
            return 0
        self._reg = (mt, v)
        return v

    def place(self, now: float) -> None:
        for b in self.books.values():
            day = time.strftime("%Y-%m-%d", time.gmtime(now))
            if b.day != day:
                b.day, b.day_start = day, b.equity(self.px)
            if b.paused or b.name in RETIRED:
                continue
            eq = b.equity(self.px)
            if eq <= b.day_start * (1 - DAY_STOP):
                continue                               # закон −3% в день: только ведём открытые
            down_k = DOWN_ONLY.get(b.name)
            if down_k is not None and self.main_regime() != -1:
                continue                               # тень лонга в падении: только когда рынок падает
            for c in self.cands + self.list_cands:
                if down_k is not None and c.get("tier") != "сильный":
                    continue
                if c["d"] != b.side or c["symbol"] in b.pos or c["symbol"] in b.orders or not c.get("entry_ok", True):
                    continue
                if c.get("book", "") != ("hunt_listing" if b.name == "hunt_listing" else ""):
                    continue                           # листинги — только своей книге, и только они
                if len(b.pos) + len(b.orders) >= MAX_OPEN or now < b.cool.get(c["symbol"], 0):
                    continue
                q = self.quote.get(c["symbol"])
                if not q:
                    continue
                entry = q["bid"] if b.side > 0 else q["ask"]          # пассивная заявка мейкера
                if b.name != "hunt_listing" and PULLBACK_ATR > 0:
                    entry -= b.side * PULLBACK_ATR * c["atr"]          # 04.12: ждём отката, не догоняем выдох
                    if entry <= 0:
                        continue
                stop_d = min(max(1.5 * c["atr"], entry * 0.006), entry * 0.04)
                lst = b.name == "hunt_listing"
                if lst:                                # стоп над пиком листинга, риск вдвое меньше
                    stop_d = (c["stop"] - entry) * -b.side
                    if stop_d <= 0 or stop_d > entry * LISTING_MAX_STOP:
                        continue
                risk_usd = eq * RISK * self._risk_mult(b) * (LISTING_RISK if lst else float(c.get("size", 1.0)))
                if down_k is not None:
                    risk_usd *= down_k
                rev_k = float(os.getenv("HUNT_REV_DOWN_K", "0.25") or 0.25)
                if (b.side > 0 and down_k is None and "разворот" in c.get("kind", "") and rev_k < 1
                        and self.main_regime() == -1):
                    # 05.12 разбор 04–05.12 (чекапы): лонги «разворот после −22%» в обвале ловили ножи (hunt_long −$200,
                    # hunt_long_be −$184 за 29 ч) — в падении такой лонг идёт ×0,25 (правило 8: размер, а не запрет)
                    risk_usd *= rev_k
                qty = risk_usd / stop_d
                notional = qty * entry
                cap = min(eq * 0.25, (eq * MAX_GROSS - b.gross(self.px)), q["turnover"] * 0.0005)
                try:
                    bid_d, ask_d = self.api.depth(c["symbol"])
                    cap = min(cap, 0.25 * (bid_d if b.side > 0 else ask_d))   # не больше четверти глубины ±0,5%
                except Exception:  # noqa: BLE001 — без стакана не входим вовсе
                    cap = 0.0
                if cap < 50:
                    continue
                if notional > cap:
                    qty = cap / entry
                chand = (CHAND_ATR > 0 and b.name in ("hunt_long", "hunt_short") and c.get("tier") == "сильный"
                         and "пробой" in c.get("why", ""))      # двойники *_be/_tp — старый выход для сверки
                b.orders[c["symbol"]] = {"px": entry, "qty": qty, "stop": entry - b.side * stop_d, "atr": c["atr"],
                                         "t": now, "why": c["why"], "score": c["score"], "coin": c["coin"],
                                         **({"chand": True, "hold": CHAND_HOLD_S} if chand else {}),
                                         **({"take": c["take"], "hold": LISTING_HOLD_S} if lst else {})}
                self.events.append(f"🎯 {NAMES[b.name]}: заявка {c['coin']} {'лонг' if b.side > 0 else 'шорт'} "
                                   f"по {entry:g}, стоп {b.orders[c['symbol']]['stop']:g} — {c['why']}")

    # ---- ведение ----
    def manage(self, now: float, bars_1m: dict[str, list[dict]]) -> None:
        """bars_1m: закрытые минутные свечи по монетам с заявками и позициями (с последнего прохода)."""
        for b in self.books.values():
            for sym, o in list(b.orders.items()):
                bars = [x for x in bars_1m.get(sym, []) if x["t"] >= o["t"]]      # свечи после заявки
                hit = any((x["l"] < o["px"]) if b.side > 0 else (x["h"] > o["px"]) for x in bars)   # цена прошла сквозь

                if hit:
                    del b.orders[sym]
                    b.cash_pnl -= o["qty"] * o["px"] * FEE_MAKER
                    b.pos[sym] = {"d": b.side, "entry": o["px"], "qty": o["qty"], "stop": o["stop"], "stop0": o["stop"],
                                  "atr": o["atr"], "best": o["px"], "t": now, "why": o["why"], "coin": o["coin"],
                                  **{k: o[k] for k in ("take", "hold", "chand") if k in o}}
                elif now - o["t"] > ORDER_TTL_S:
                    del b.orders[sym]                  # мейкер не исполнился — честно не вошли
            for sym, p in list(b.pos.items()):
                for x in bars_1m.get(sym, []):
                    if x["t"] + 60 <= p["t"] or sym not in b.pos:
                        continue
                    d = p["d"]
                    if (x["l"] <= p["stop"]) if d > 0 else (x["h"] >= p["stop"]):
                        self._close(b, sym, p["stop"], "СТОП" if p["stop"] == p["stop0"] else "трейлинг", now)
                        break
                    if p.get("take") and ((x["h"] >= p["take"]) if d > 0 else (x["l"] <= p["take"])):
                        self._close(b, sym, p["take"], "цель", now)
                        break
                    p["best"] = max(p["best"], x["h"]) if d > 0 else min(p["best"], x["l"])
                    r = abs(p["entry"] - p["stop0"])
                    gain = (p["best"] - p["entry"]) * d
                    if p.get("chand"):
                        # 05.12 разбор: топ-тренды (CKB +101%, STRK, O) найдены, но вышли через +1R/трейлинг 1,5R с
                        # +$3…10. Сильный пробой ведём люстрой CHAND_ATR ATR за лучшей ценой, без раннего безубытка
                        if gain >= r:
                            tr = p["best"] - d * CHAND_ATR * p["atr"]
                            p["stop"] = max(p["stop"], tr) if d > 0 else min(p["stop"], tr)
                        continue
                    if gain >= r and b.name in PARTIAL and not p.get("part"):
                        self._partial(b, sym, p["entry"] + d * r)     # +1R — половину в карман (двойник)
                    if gain >= r:                       # +1R — безубыток с комиссиями
                        be = p["entry"] * (1 + d * (FEE_MAKER + FEE_TAKER + SLIP_MIN))
                        p["stop"] = max(p["stop"], be) if d > 0 else min(p["stop"], be)
                    if gain >= 1.5 * r:                 # +1,5R — трейлинг 1,2 ATR за лучшей ценой
                        tr = p["best"] - d * 1.2 * p["atr"]
                        p["stop"] = max(p["stop"], tr) if d > 0 else min(p["stop"], tr)
                if sym not in b.pos:
                    continue
                px = self.px.get(sym, p["entry"])
                age = now - p["t"]
                r = abs(p["entry"] - p["stop0"])
                if age > p.get("hold", MAX_HOLD_S) or (age > TIME_STOP_S and (px - p["entry"]) * p["d"] < 0.5 * r):
                    self._close(b, sym, px, "стоп по времени", now)
            self._crane(b, now)

    def _partial(self, b: Book, sym: str, px: float) -> None:
        """Двойник: закрыть PARTIAL_FRAC позиции лимиткой на +1R (мейкер), итог копится в позиции до полного выхода."""
        p = b.pos[sym]
        q_ = p["qty"] * PARTIAL_FRAC
        pnl = q_ * (px - p["entry"]) * p["d"] - q_ * px * FEE_MAKER
        b.cash_pnl += pnl
        p.update(qty0=p.get("qty0", p["qty"]), qty=p["qty"] - q_, part=round(p.get("part", 0.0) + pnl, 6))

    def _close(self, b: Book, sym: str, px: float, why: str, now: float) -> None:
        p = b.pos.pop(sym)
        q = self.quote.get(sym) or {}
        slip = max(SLIP_MIN, q.get("spread", 0) / 2)
        fill = px * (1 - p["d"] * slip)                 # выход тейкером: хуже на проскальзывание
        pnl = p["qty"] * (fill - p["entry"]) * p["d"] - p["qty"] * fill * FEE_TAKER
        b.cash_pnl += pnl
        pnl += p.get("part", 0.0)                       # двойник: половина, взятая на +1R, входит в итог сделки
        risk0 = p.get("qty0", p["qty"]) * abs(p["entry"] - p["stop0"])
        if pnl > 0:
            b.wins += 1
        else:
            b.losses += 1
            if why == "СТОП":
                b.cool[sym] = now + COOL_S
        self._log({"time": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now)), "book": b.name, "coin": p["coin"],
                   "symbol": sym, "side": "long" if p["d"] > 0 else "short", "entry": p["entry"], "exit": round(fill, 8),
                   "qty": p.get("qty0", p["qty"]), "pnl": round(pnl, 2), "r": round(pnl / risk0, 2) if risk0 else 0,
                   "hold_min": round((now - p["t"]) / 60), "exit_why": why, "entry_why": p["why"]})
        self.events.append(f"{'✅' if pnl > 0 else '❌'} {NAMES[b.name]}: {p['coin']} {why}, {pnl:+.2f}$")

    @staticmethod
    def _peak_val(b: Book, eq: float) -> float:
        """05.12 ddbasis: охотники — трендовые книги; пик — закрытый капитал (CAPITAL + cash_pnl), открытая прибыль
        его не поднимает, её защищает трейлинг позиции."""
        from . import ddbasis
        return min(eq, CAPITAL + b.cash_pnl) if ddbasis.on() else eq

    def _crane(self, b: Book, now: float) -> None:
        eq = b.equity(self.px)
        b.peak = max(b.peak, self._peak_val(b, eq))
        if not b.paused and eq <= b.peak * (1 - CRANE_STOP):
            for sym in list(b.pos):
                self._close(b, sym, self.px.get(sym, b.pos[sym]["entry"]), "стоп-кран −7,5%", now)
            b.orders.clear()
            b.paused = time.strftime("%Y-%m-%d %H:%M", time.gmtime(now))
            self.events.append(f"🛑 {NAMES[b.name]}: стоп-кран −7,5% от пика, книга на паузе")

    # ---- цикл ----
    def tick(self, now: float) -> None:
        with self.lock:
            if now - self.last_scan >= SCAN_S:
                self.scan(now)
                self.place(now)
            held = {s for b in self.books.values() for s in (*b.pos, *b.orders)}
            bars = {}
            for s in held:
                try:
                    bars[s] = [x for x in self.api.klines(s, 1, 5) if x["t"] + 60 <= now]
                    if bars[s]:
                        self.px[s] = bars[s][-1]["c"]
                except Exception:  # noqa: BLE001
                    continue
            self.manage(now, bars)
            self.save(now)

    def run_forever(self, stop: dict | None = None) -> None:
        while not (stop or {}).get("sig"):
            t0 = time.time()
            try:
                self.tick(t0)
            except Exception as e:  # noqa: BLE001 — сеть/биржа: не падаем
                print(f"hunt error: {type(e).__name__}: {e}", flush=True)
            time.sleep(max(1.0, MANAGE_S - (time.time() - t0)))


def start(arena_dir: Path) -> Hunt | None:
    """Запуск из службы арены отдельным потоком (сеть не тормозит арену)."""
    if not on():
        return None
    h = Hunt(Path(arena_dir), Bybit())
    threading.Thread(target=h.run_forever, daemon=True, name="hunt").start()
    print("🎯 разведка трендов и охотники лонг/шорт запущены", flush=True)
    return h


# ---------------- справка мозгу и отчёт ----------------
def brief(arena_dir: Path, n: int = 6) -> str:
    try:
        v = json.loads((Path(arena_dir) / "hunt.json").read_text())
    except (OSError, ValueError):
        return ""
    cs = v.get("candidates", [])[:n]
    if not cs:
        return "Разведка трендов: сильных паттернов сейчас нет."
    return "Разведка трендов (монеты в игре, свеча {} мин): ".format(v.get("tf_min", TF_MIN)) + "; ".join(
        f"{c['coin']} {'↑' if c['d'] > 0 else '↓'} {c['score']:g} ({c['why']})" for c in cs)


def text(arena_dir: Path) -> str:
    try:
        v = json.loads((Path(arena_dir) / "hunt.json").read_text())
    except (OSError, ValueError):
        return "Разведка трендов ещё не запускалась (HUNT=off или служба арены выключена)."
    s = v.get("scan", {})
    lines = [f"🎯 Разведка трендов: перпов {s.get('all', 0)}, прошли фильтр {s.get('passed_filter', 0)}, "
             f"смотрели {s.get('looked', 0)}, кандидатов {s.get('candidates', 0)} (↑{s.get('long', 0)} ↓{s.get('short', 0)})",
             brief(arena_dir)]
    for n, b in v.get("books", {}).items():
        lines.append(f"{b['name']}: счёт ${b['equity']:,.0f}, плюс/минус {b['wins']}/{b['losses']}, открыто "
                     f"{len(b['open'])}" + (f", ПАУЗА с {b['paused']}" if b.get("paused") else ""))
        for p in b["open"]:
            lines.append(f"  · {p['symbol']} вход {p['entry']:g} стоп {p['stop']:g} — {p['why']}")
    return "\n".join(lines)


# ---------------- для учебного кошелька основного (04.12, рукава sch_hunt_* — hunt_wallet.py ветки конвейера) ----------------
# Кандидаты в hunt.json: coin, d, atr, score, why, t, close (имена полей не менять — их читает hunt_wallet.py);
# с 04.12 ещё tf (минуты свечи), tier (сильный/средний/слабый) и size (множитель размера 1 / 0,5 / 0,25).
# watch_coins() — «список охоты»: свежие кандидаты + самые оборотистые перпы Bybit, прошедшие фильтр мусора; основной
# добавляет их к монетам рукавов охотников при запуске, чтобы торговать не только 10 монет основного.
SCHOOL_N = int(os.getenv("HUNT_SCHOOL_N", "20"))
FRESH_S = 20 * 60                                         # кандидат свежий 20 минут (свеча 15 мин + запас)


def _arena_dir() -> Path | None:
    try:
        from . import toolkit
        sd = toolkit._SD[0]
    except Exception:  # noqa: BLE001
        sd = None
    return (Path(sd) / "arena") if sd else None


_CACHE: dict = {"m": 0.0, "v": {}}


def view(arena_dir: Path | None = None) -> dict:
    p = (arena_dir or _arena_dir() or Path("/nonexistent")) / "hunt.json"
    try:
        m = p.stat().st_mtime
        if m != _CACHE["m"]:
            _CACHE.update(m=m, v=json.loads(p.read_text()))
    except (OSError, ValueError):
        return {}
    return _CACHE["v"]


def watch_coins(arena_dir: Path | None = None, n: int = SCHOOL_N) -> list[str]:
    v = view(arena_dir)
    out = [c["coin"] for c in v.get("candidates", [])] + list(v.get("watch", []))
    out = [c for c in dict.fromkeys(out) if c.isalpha()]      # без 1000PEPE-подобных множителей
    return out[:n]
