"""Проверка стратегий базы трейдера на истории (03.12, Станислав: «мозгу — не 500 непроверенных, а сильные
проверенные; остальное — гипотезы»).

Каждую стратегию, которую можно описать по часовым свечам, прогоняем одинаково и строго:
- 30 монет арены + BTC, часовые свечи из отчётов (market/1h), вход по открытию СЛЕДУЮЩЕЙ свечи (без заглядывания);
- стоп у каждой сделки (k × ATR 24 ч), выход по своему правилу или по времени; стоп проверяется по максимуму/минимуму
  свечи раньше цели (худший случай);
- издержки 0,12% за круг (комиссия тейкера Bybit 0,055% × 2 + проскальзывание);
- итог в R (риск сделки = стоп) и в % цены; год делится на две половины — стратегия должна держаться в обеих;
- разбивка по ситуации на входе (рост / падение / боковик по BTC: EMA 240 ч и ход за 7 дней).

Вердикт: «проверено» — ≥ 60 сделок, профит-фактор ≥ 1,15 и ожидание > 0 в ОБЕИХ половинах; «работает в ситуации X» —
то же, но только внутри одной ситуации; «слабо» — плюс в целом, но одна половина в минусе; «не подтверждено» — иначе.
Не подтверждено ≠ плохо: год 12.2025–12.2026 почти весь падающий, лонговые стратегии он недооценивает. Такие остаются
гипотезами, мозг видит их как знание, а не как сигнал.
"""
from __future__ import annotations

import math
import statistics as st
from dataclasses import dataclass, field

FEE = 0.0012


# ------------------------------------------------------------------ индикаторы (по спискам)
def ema(x, n):
    k, out, e = 2 / (n + 1), [], x[0]
    for v in x:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def sma(x, n):
    out, s = [], 0.0
    for i, v in enumerate(x):
        s += v
        if i >= n:
            s -= x[i - n]
        out.append(s / min(i + 1, n))
    return out


def stdev(x, n):
    out = []
    for i in range(len(x)):
        w = x[max(0, i - n + 1):i + 1]
        m = sum(w) / len(w)
        out.append(math.sqrt(sum((a - m) ** 2 for a in w) / len(w)))
    return out


def atr(h, l, c, n=24):
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    return sma(tr, n)


def rsi(c, n):
    out, g, l_ = [50.0], 0.0, 0.0
    for i in range(1, len(c)):
        d = c[i] - c[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n
        l_ = (l_ * (n - 1) + max(-d, 0)) / n
        out.append(100.0 if l_ == 0 else 100 - 100 / (1 + g / l_))
    return out


def hi(x, n):
    return [max(x[max(0, i - n + 1):i + 1]) for i in range(len(x))]


def lo(x, n):
    return [min(x[max(0, i - n + 1):i + 1]) for i in range(len(x))]


# ------------------------------------------------------------------ симулятор
@dataclass
class Spec:
    id: str
    name: str
    entry: object                 # f(d, i) -> +1 / −1 / 0 по закрытию свечи i
    exit: object = None           # f(d, i, side, i0) -> True выйти по закрытию i
    stop: float = 2.0             # стоп, × ATR
    take: float | None = None     # цель, × риска (R); None — без цели
    hold: int = 48                # максимум часов
    note: str = ""
    coins: str = "all"            # all / btc / alts
    stop_px: object = None        # f(d, i, side) -> цена стопа (как у бота); None — stop × ATR
    take_px: object = None        # f(d, i, side, px, stop) -> цена цели
    be_r: float = 0.0             # безубыток после be_r рисков


@dataclass
class Result:
    id: str
    trades: list = field(default_factory=list)   # (t_in, side, r, pct, sit)


def prep(bars):
    o = [b.open for b in bars]
    h = [b.high for b in bars]
    l_ = [b.low for b in bars]
    c = [b.close for b in bars]
    d = {"t": [b.t for b in bars], "o": o, "h": h, "l": l_, "c": c, "atr": atr(h, l_, c, 24),
         "e20": ema(c, 20), "e50": ema(c, 50), "e72": ema(c, 72), "e200": ema(c, 200), "e240": ema(c, 240),
         "s5": sma(c, 5), "s20": sma(c, 20), "sd20": stdev(c, 20), "r2": rsi(c, 2), "r14": rsi(c, 14),
         "hi20": hi(h, 20), "lo20": lo(l_, 20), "hi72": hi(h, 72), "lo72": lo(l_, 72), "hi10": hi(h, 10),
         "lo10": lo(l_, 10), "hi168": hi(h, 168), "lo168": lo(l_, 168)}
    d["a14"] = atr(h, l_, c, 14)
    rng = [h[i] - l_[i] for i in range(len(c))]
    d["rng"] = rng
    d["nr7"] = [i >= 7 and rng[i] == min(rng[i - 6:i + 1]) for i in range(len(c))]
    return d


def situation(btc_d, t_index: dict, t: int) -> str:
    i = t_index.get(t)
    if i is None or i < 240:
        return "?"
    c = btc_d["c"]
    r7 = c[i] / c[i - 168] - 1
    if c[i] > btc_d["e240"][i] and r7 > 0.02:
        return "рост"
    if c[i] < btc_d["e240"][i] and r7 < -0.02:
        return "падение"
    return "боковик"


def simulate(spec: Spec, data: dict, btc_d, t_index, warm: int = 250) -> Result:
    res = Result(spec.id)
    for coin, d in data.items():
        if spec.coins == "btc" and coin != "BTC" or spec.coins == "alts" and coin == "BTC":
            continue
        c, n = d["c"], len(d["c"])
        i = warm
        while i < n - 2:
            side = spec.entry(d, i)
            if not side or d["atr"][i] <= 0:
                i += 1
                continue
            i0 = i + 1
            px = d["o"][i0]
            if spec.stop_px:
                stop = spec.stop_px(d, i, side)
                risk = (px - stop) * side
                take = spec.take_px(d, i, side, px, stop) if spec.take_px else None
                if risk <= 0 or take is not None and (take - px) * side <= 0:   # цена уже за стопом или целью
                    i += 1
                    continue
            else:
                risk = spec.stop * d["atr"][i]
                stop = px - side * risk
                take = px + side * spec.take * risk if spec.take else None
            out_px, j, be = None, i0, False
            while j < min(n, i0 + spec.hold):
                if spec.be_r and not be and j > i0 and side * ((d["h"][j - 1] if side > 0 else d["l"][j - 1]) - px) \
                        >= spec.be_r * risk:
                    stop, be = px, True              # безубыток со следующей свечи после касания 1R
                if side > 0 and d["l"][j] <= stop or side < 0 and d["h"][j] >= stop:
                    out_px = stop if (side > 0 and d["o"][j] > stop or side < 0 and d["o"][j] < stop) else d["o"][j]
                    break
                if take and (side > 0 and d["h"][j] >= take or side < 0 and d["l"][j] <= take):
                    out_px = take
                    break
                if spec.exit and spec.exit(d, j, side, i0):
                    out_px = c[j]
                    break
                j += 1
            if out_px is None:
                j = min(n - 1, i0 + spec.hold - 1)
                out_px = c[j]
            pct = side * (out_px / px - 1) - FEE
            res.trades.append((d["t"][i0], side, pct * px / risk if risk else 0.0, pct,
                               situation(btc_d, t_index, d["t"][i])))
            i = j + 1
    return res


def stats(trades: list) -> dict:
    if not trades:
        return {"n": 0, "pf": 0.0, "exp": 0.0, "win": 0.0, "sum": 0.0}
    p = [x[3] for x in trades]
    gain, loss = sum(x for x in p if x > 0), -sum(x for x in p if x < 0)
    return {"n": len(p), "pf": round(gain / loss, 2) if loss else 9.99, "exp": round(st.mean(p) * 100, 3),
            "win": round(sum(1 for x in p if x > 0) / len(p), 3), "sum": round(sum(p) * 100, 1),
            "r": round(st.mean(x[2] for x in trades), 3)}


def verdict(trades: list, t_mid: int) -> tuple[str, dict]:
    a = [x for x in trades if x[0] < t_mid]
    b = [x for x in trades if x[0] >= t_mid]
    s, sa, sb = stats(trades), stats(a), stats(b)
    by = {k: stats([x for x in trades if x[4] == k]) for k in ("рост", "падение", "боковик")}
    info = {"all": s, "h1": sa, "h2": sb, "by": by}
    good = lambda x: x["n"] >= 30 and x["pf"] >= 1.15 and x["exp"] > 0  # noqa: E731
    if s["n"] >= 60 and good(sa) and good(sb):
        return "проверено", info
    sits = []
    for k, v in by.items():
        sub = [x for x in trades if x[4] == k]
        if v["n"] >= 40 and v["pf"] >= 1.2 and v["exp"] > 0:
            h1 = stats([x for x in sub if x[0] < t_mid])
            h2 = stats([x for x in sub if x[0] >= t_mid])
            if (h1["n"] < 10 or h1["exp"] > 0) and (h2["n"] < 10 or h2["exp"] > 0):
                sits.append(k)
    if sits:
        return "работает в ситуации: " + ", ".join(sits), info
    if s["n"] >= 30 and s["exp"] > 0:
        return "слабо", info
    return ("мало сделок" if s["n"] < 30 else "не подтверждено"), info


# ------------------------------------------------------------------ стратегии базы, описанные по свечам
def _x(cond):
    return cond


SPECS = [
    # возврат к среднему
    Spec("rsi2_crypto", "Откат в тренде RSI(2)", lambda d, i: 1 if d["c"][i] > d["e200"][i] and d["r2"][i] < 10 else 0,
         lambda d, j, s, i0: d["r2"][j] > 70 or d["c"][j] > d["s5"][j], stop=2.0, hold=48),
    Spec("boll_fade", "Отбой от полос Боллинджера",
         lambda d, i: (1 if d["c"][i - 1] < d["s20"][i - 1] - 2 * d["sd20"][i - 1] and d["c"][i] > d["s20"][i] - 2 * d["sd20"][i]
                       else -1 if d["c"][i - 1] > d["s20"][i - 1] + 2 * d["sd20"][i - 1] and d["c"][i] < d["s20"][i] + 2 * d["sd20"][i]
                       else 0), lambda d, j, s, i0: (d["c"][j] - d["s20"][j]) * s >= 0, stop=1.5, hold=24),
    Spec("zscore", "Z-оценка от средней (−2σ / +2σ)",
         lambda d, i: (1 if (d["c"][i] - d["s20"][i]) / (d["sd20"][i] or 1) < -2.5 else
                       -1 if (d["c"][i] - d["s20"][i]) / (d["sd20"][i] or 1) > 2.5 else 0),
         lambda d, j, s, i0: (d["c"][j] - d["s20"][j]) * s >= 0, stop=2.0, hold=24),
    Spec("flush_buy", "Покупка резкого слива (−3 ATR за 6 ч)",
         lambda d, i: 1 if d["c"][i - 6] - d["c"][i] > 3 * d["atr"][i] and d["c"][i] > d["o"][i] else 0,
         lambda d, j, s, i0: d["c"][j] > d["e20"][j], stop=2.0, hold=24),
    Spec("ibs", "Закрытие у минимума свечи (IBS < 0,1) в тренде",
         lambda d, i: 1 if d["c"][i] > d["e200"][i] and (d["c"][i] - d["l"][i]) / ((d["h"][i] - d["l"][i]) or 1) < 0.1 else 0,
         lambda d, j, s, i0: j - i0 >= 6, stop=2.0, hold=6),
    Spec("short_term_rev", "Краткосрочный разворот (24 ч −5% → лонг, +5% → шорт)",
         lambda d, i: 1 if d["c"][i] / d["c"][i - 24] - 1 < -0.05 else (-1 if d["c"][i] / d["c"][i - 24] - 1 > 0.05 else 0),
         lambda d, j, s, i0: j - i0 >= 24, stop=2.5, hold=24),
    Spec("turtle_soup", "Черепаший суп (ложный пробой 20-часового экстремума)",
         lambda d, i: (1 if d["l"][i] < d["lo20"][i - 1] and d["c"][i] > d["lo20"][i - 1] else
                       -1 if d["h"][i] > d["hi20"][i - 1] and d["c"][i] < d["hi20"][i - 1] else 0),
         None, stop=1.5, take=2.0, hold=24),
    Spec("keltner_fade", "Возврат из-за канала Кельтнера в боковике",
         lambda d, i: (1 if abs(d["e50"][i] / d["e50"][i - 24] - 1) < 0.01 and d["c"][i] < d["e20"][i] - 2 * d["atr"][i] else
                       -1 if abs(d["e50"][i] / d["e50"][i - 24] - 1) < 0.01 and d["c"][i] > d["e20"][i] + 2 * d["atr"][i] else 0),
         lambda d, j, s, i0: (d["c"][j] - d["e20"][j]) * s >= 0, stop=1.5, hold=24),
    # тренд
    Spec("ma_cross", "Пересечение EMA 20/50 (часовые)",
         lambda d, i: (1 if d["e20"][i] > d["e50"][i] and d["e20"][i - 1] <= d["e50"][i - 1] else
                       -1 if d["e20"][i] < d["e50"][i] and d["e20"][i - 1] >= d["e50"][i - 1] else 0),
         lambda d, j, s, i0: (d["e20"][j] - d["e50"][j]) * s < 0, stop=3.0, hold=240),
    Spec("tsmom", "Моментум временного ряда (7 дней, держать 3 дня)",
         lambda d, i: (0 if d["t"][i] % 86400 else (1 if d["c"][i] > d["c"][i - 168] * 1.03 else -1 if d["c"][i] < d["c"][i - 168] * 0.97 else 0)),
         None, stop=4.0, hold=72),
    Spec("turtle", "Черепахи: пробой 20 свечей 4 ч (~80 ч), выход по 10",
         lambda d, i: (1 if d["c"][i] > max(d["h"][i - 80:i]) else -1 if d["c"][i] < min(d["l"][i - 80:i]) else 0),
         lambda d, j, s, i0: (s > 0 and d["c"][j] < min(d["l"][j - 40:j])) or (s < 0 and d["c"][j] > max(d["h"][j - 40:j])),
         stop=2.0, hold=400),
    Spec("trend_core", "Тренд: выше EMA 72 и 240, откат к EMA 20",
         lambda d, i: (1 if d["c"][i] > d["e72"][i] > d["e240"][i] and d["l"][i] <= d["e20"][i] < d["c"][i] else
                       -1 if d["c"][i] < d["e72"][i] < d["e240"][i] and d["h"][i] >= d["e20"][i] > d["c"][i] else 0),
         lambda d, j, s, i0: (d["c"][j] - d["e72"][j]) * s < 0, stop=2.5, hold=168),
    Spec("trend_down", "Тренд вниз: шорт отката к EMA 20 под EMA 72/240",
         lambda d, i: -1 if d["c"][i] < d["e72"][i] < d["e240"][i] and d["h"][i] >= d["e20"][i] > d["c"][i] else 0,
         lambda d, j, s, i0: d["c"][j] > d["e72"][j], stop=2.5, hold=168),
    Spec("chandelier", "Выход-люстра: тренд EMA 50 > 200, стоп 3 ATR от максимума",
         lambda d, i: 1 if d["e50"][i] > d["e200"][i] and d["e50"][i - 1] <= d["e200"][i - 1] else (
             -1 if d["e50"][i] < d["e200"][i] and d["e50"][i - 1] >= d["e200"][i - 1] else 0),
         lambda d, j, s, i0: (s > 0 and d["c"][j] < max(d["h"][i0:j + 1]) - 3 * d["atr"][j]) or
                             (s < 0 and d["c"][j] > min(d["l"][i0:j + 1]) + 3 * d["atr"][j]), stop=3.0, hold=500),
    # пробой
    Spec("breakout_core", "Пробой 72-часового диапазона",
         lambda d, i: 1 if d["c"][i] > d["hi72"][i - 1] else (-1 if d["c"][i] < d["lo72"][i - 1] else 0),
         None, stop=2.0, take=3.0, hold=72),
    Spec("breakout_short", "Пробой 72 ч только вниз (шорт)",
         lambda d, i: -1 if d["c"][i] < d["lo72"][i - 1] else 0, None, stop=2.0, take=3.0, hold=72),
    Spec("range_break_retest", "Пробой с ретестом уровня",
         lambda d, i: (1 if max(d["c"][i - 6:i]) > d["hi72"][i - 7] and d["l"][i] <= d["hi72"][i - 7] < d["c"][i] else
                       -1 if min(d["c"][i - 6:i]) < d["lo72"][i - 7] and d["h"][i] >= d["lo72"][i - 7] > d["c"][i] else 0),
         None, stop=1.5, take=2.5, hold=48),
    Spec("squeeze", "Сжатие (Боллинджер внутри Кельтнера) → пробой",
         lambda d, i: (0 if not (2 * d["sd20"][i - 1] < 1.5 * d["atr"][i - 1]) else
                       1 if d["c"][i] > d["hi20"][i - 1] else -1 if d["c"][i] < d["lo20"][i - 1] else 0),
         None, stop=1.5, take=3.0, hold=48),
    Spec("nr7", "NR7: самая узкая свеча из 7 → пробой её края",
         lambda d, i: (0 if not d["nr7"][i - 1] else 1 if d["c"][i] > d["h"][i - 1] else -1 if d["c"][i] < d["l"][i - 1] else 0),
         None, stop=1.0, take=2.0, hold=12),
    Spec("vol_breakout", "Пробой волатильности (открытие дня ± 0,5 диапазона вчера)",
         lambda d, i: (lambda k: 0 if k < 48 else (
             1 if d["c"][i] > d["o"][k] + 0.5 * (max(d["h"][k - 24:k]) - min(d["l"][k - 24:k])) and d["c"][i - 1] <= d["o"][k] + 0.5 * (max(d["h"][k - 24:k]) - min(d["l"][k - 24:k])) else
             -1 if d["c"][i] < d["o"][k] - 0.5 * (max(d["h"][k - 24:k]) - min(d["l"][k - 24:k])) and d["c"][i - 1] >= d["o"][k] - 0.5 * (max(d["h"][k - 24:k]) - min(d["l"][k - 24:k])) else 0))(
             i - (d["t"][i] % 86400) // 3600),
         lambda d, j, s, i0: d["t"][j] % 86400 == 82800, stop=1.5, hold=24),
    Spec("london_break", "Пробой азиатского диапазона на открытии Европы",
         lambda d, i: (lambda hh: 0 if hh not in (8, 9, 10) else (
             1 if d["c"][i] > max(d["h"][i - hh:i - hh + 8]) else -1 if d["c"][i] < min(d["l"][i - hh:i - hh + 8]) else 0))(
             (d["t"][i] % 86400) // 3600), lambda d, j, s, i0: d["t"][j] % 86400 == 75600, stop=1.5, hold=14),
    # медвежьи
    Spec("rally_short", "Шорт отскока к EMA 50 под EMA 200",
         lambda d, i: -1 if d["c"][i] < d["e200"][i] and d["e50"][i] < d["e200"][i] and d["h"][i] >= d["e50"][i] > d["c"][i] else 0,
         lambda d, j, s, i0: d["c"][j] > d["e200"][j], stop=2.0, take=2.0, hold=72),
    Spec("lower_high_short", "Шорт нижнего максимума (RSI 14 > 60 в падении)",
         lambda d, i: -1 if d["c"][i] < d["e240"][i] and d["r14"][i - 1] > 60 and d["r14"][i] <= 60 else 0,
         None, stop=2.0, take=2.0, hold=48),
    Spec("dead_cat", "Шорт «дохлой кошки» (+5% отскок после −10% за 3 дня)",
         lambda d, i: -1 if d["c"][i - 24] / d["c"][i - 96] - 1 < -0.10 and d["c"][i] / d["lo72"][i] - 1 > 0.05 and d["c"][i] < d["e240"][i] else 0,
         None, stop=2.0, take=2.0, hold=72),
    Spec("capit_bounce", "Лонг после капитуляции (−12% за 3 дня, RSI(2) < 5, свеча вверх)",
         lambda d, i: 1 if d["c"][i] / d["c"][i - 72] - 1 < -0.12 and d["r2"][i - 1] < 5 and d["c"][i] > d["o"][i] else 0,
         None, stop=2.0, take=2.0, hold=48),
    # время
    Spec("weekend_rev", "Разворот выходных (вход в понедельник против хода выходных)",
         lambda d, i: (0 if not (d["t"][i] % 604800 == 345600 + 0) else 0), None, stop=2.0, hold=24, note="заглушка"),
    Spec("asia_fade", "Возврат азиатского движения к Европе",
         lambda d, i: (lambda hh: 0 if hh != 7 else (
             -1 if d["c"][i] / d["c"][i - 8] - 1 > 0.015 else 1 if d["c"][i] / d["c"][i - 8] - 1 < -0.015 else 0))(
             (d["t"][i] % 86400) // 3600), lambda d, j, s, i0: j - i0 >= 8, stop=2.0, hold=8),
]


# ------------------------------------------------------------------ боты учебного кошелька в точных правилах (bear.py)
def _rally50(d, i):
    if i < 230 or not d["bdown"][i]:
        return 0
    c, e50, e200 = d["c"][i], d["e50"][i], d["e200"][i]
    if not (e50 < e200 and c < e200 and e200 < d["e200"][i - 24]):
        return 0
    return -1 if d["h"][i] >= e50 * 0.998 and c < e50 and c < d["o"][i] else 0


def _retest(d, i):
    if i < 70:
        return 0
    for k in range(i - 12, i):                 # пробой поддержки 48 ч закрытием за последние 12 ч, потом ретест снизу
        sup = min(d["l"][k - 51:k - 3])
        if d["c"][k] < sup * 0.997:
            if d["h"][i] >= sup * 0.998 and d["c"][i] < sup and all(d["h"][m] < sup * 0.998 for m in range(k + 1, i)):
                d["_lvl"] = sup
                return -1
            return 0
    return 0


def _capit(d, i):
    if i < 70:
        return 0
    a = d["a14"][i - 6] or d["a14"][i]
    top = max(d["h"][i - 6:i + 1])
    return 1 if a and top - d["c"][i] >= 3 * a and d["r2"][i] < 5 else 0


SPECS += [
    Spec("bot_rally_short50", "Бот: шорт отскока к EMA 50 (фильтр BTC, EMA 200 снижается, стоп за максимумом 24 ч, "
         "безубыток после 1R)", _rally50, None, hold=72, be_r=1.0,
         stop_px=lambda d, i, s: max(max(d["h"][i - 23:i + 1]) + 0.6 * d["a14"][i], d["c"][i] * 1.004),
         take_px=lambda d, i, s, px, st: d["c"][i] - 2.0 * (st - d["c"][i])),
    Spec("bot_retest_short", "Бот: шорт пробоя поддержки 48 ч с ретестом снизу (стоп уровень + ATR, цель 2,5R)",
         _retest, None, hold=48, stop_px=lambda d, i, s: d["_lvl"] + d["a14"][i],
         take_px=lambda d, i, s, px, st: d["c"][i] - 2.5 * (st - d["c"][i])),
    Spec("bot_capit_bounce", "Бот: лонг после капитуляции (−3 ATR за 6 ч, RSI(2) < 5, цель EMA 20, 8 ч)", _capit, None,
         hold=8, stop_px=lambda d, i, s: min(d["l"][i - 2:i + 1]) - 0.3 * d["a14"][i],
         take_px=lambda d, i, s, px, st: max(d["e20"][i], d["c"][i] + (d["c"][i] - st))),
]
BOT_OF = {"bot_rally_short50": "rally_short", "bot_retest_short": "retest_short", "bot_capit_bounce": "capit_bounce"}
SPECS = [s for s in SPECS if s.note != "заглушка"]


def shelf_verdict(trades: list, t_mid: int, times: set) -> dict:
    """Стратегия внутри полки (03.12, «работает только в своей ситуации» — и есть модель): только сделки, вход которых
    пришёлся на час, когда распознаватель видел эту полку. «проверено в полке» = ≥30 сделок, PF ≥1,15, плюс в среднем
    и плюс в обеих половинах истории (в каждой ≥10 сделок)."""
    sub = [x for x in trades if int(x[0]) // 3600 * 3600 in times]
    s = stats(sub)
    a = stats([x for x in sub if x[0] < t_mid])
    b = stats([x for x in sub if x[0] >= t_mid])
    ok = s["n"] >= 30 and s["pf"] >= 1.15 and s["exp"] > 0 and a["n"] >= 10 and b["n"] >= 10 \
        and a["exp"] > 0 and b["exp"] > 0
    v = "проверено в полке" if ok else "мало сделок" if s["n"] < 30 else "не подтверждено в полке"
    return {"verdict": v, "all": s, "h1": a, "h2": b}


def run_all(hist: dict, specs=None, keep: dict | None = None) -> list[dict]:
    data = {c: prep(b) for c, b in hist.items() if len(b) > 400}
    btc_d = data["BTC"]
    t_index = {t: i for i, t in enumerate(btc_d["t"])}
    bc, be72 = btc_d["c"], btc_d["e72"]
    bdown = {t: i >= 25 and bc[i] < be72[i] and bc[i] < bc[i - 24] for i, t in enumerate(btc_d["t"])}
    for d in data.values():                  # фильтр BTC у ботов кошелька: BTC ниже EMA 72 ч и ниже, чем сутки назад
        d["bdown"] = [bdown.get(t, False) for t in d["t"]]
    ts = btc_d["t"]
    t_mid = ts[250] + (ts[-1] - ts[250]) // 2
    out = []
    for sp in specs or SPECS:
        r = simulate(sp, data, btc_d, t_index)
        v, info = verdict(r.trades, t_mid)
        if keep is not None:
            keep[sp.id] = (r.trades, t_mid)
        out.append({"id": sp.id, "name": sp.name, "verdict": v, **info})
    return out


def markdown(rows: list[dict], period: str) -> str:
    L = [f"# Стратегии на истории ({period}, 30 монет, часовые свечи, издержки 0,12% за круг)", "",
         "| стратегия | сделок | профит-фактор | в среднем за сделку | 1-я половина | 2-я половина | рост / падение / боковик | вердикт |",
         "|---|---|---|---|---|---|---|---|"]
    f = lambda s: f"{s['exp']:+.2f}% (PF {s['pf']})" if s["n"] else "—"  # noqa: E731
    for r in rows:
        a = r["all"]
        by = " / ".join(f"{v['exp']:+.2f}% ({v['n']})" for v in r["by"].values())
        L.append(f"| {r['name']} `{r['id']}` | {a['n']} | {a['pf']} | {a['exp']:+.3f}% | {f(r['h1'])} | {f(r['h2'])} | {by} | {r['verdict']} |")
    return "\n".join(L) + "\n"
