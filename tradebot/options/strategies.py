"""База стратегий отдела опционов: что делают фонды, когда входим, КАК ВЫХОДИМ (главное), чем рискуем.

Все конструкции — с ограниченным риском (у каждой есть купленная «страховка» или это покупка опциона).
Голых продаж нет: убыток каждой позиции известен заранее и не больше 1% счёта отдела (закон риска сделки).

Правила выхода (договорённость со Станиславом 04.12: «главное — когда выходить»; «держим прибыль, а не таймер»):
  • продажа волатильности (спреды, кондор): премия ограничена → на 50% собранной премии фиксируем и ПЕРЕКАТЫВАЕМ
    в новый срок (прибыль продолжает работать, как у tastytrade и индексов Cboe PUT); стоп — убыток 1,5× премии,
    короткая нога дошла до дельты 0,45 или цена пробила короткий страйк; за сутки до экспирации — не держим гамму:
    в плюсе перекат, в минусе — выход;
  • покупка волатильности (стрэддл, календарь): фиксированной цели нет — прибыль ведём подтягивающимся стопом
    (с +30% премии держим не меньше половины лучшего результата), стоп −40% премии; повод кончился (до экспирации
    ≤ 3 сут., опцион тает каждый день) — выходим.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import chain as C


@dataclass
class Exits:
    tp_frac: float = 0.0       # кредит: доля собранной премии для фиксации (и переката)
    stop_x: float = 0.0        # кредит: убыток в премиях; дебет: доля премии
    delta_stop: float = 0.0    # кредит: |дельта| короткой ноги
    breach: bool = False       # кредит: цена за коротким страйком
    exp_hours: float = 0.0     # до ближайшей экспирации осталось ≤ часов → перекат (в плюсе) / выход
    trail_start: float = 0.0   # дебет: с какой прибыли (доля премии) включаем стоп прибыли
    trail_keep: float = 0.0    # дебет: какую долю лучшего результата держим
    roll: bool = False         # после фиксации прибыли сразу новый вход того же бота (перекат)


CREDIT_EXITS = Exits(tp_frac=0.5, stop_x=1.5, delta_stop=0.45, breach=True, exp_hours=24, roll=True)
LONGVOL_EXITS = Exits(stop_x=0.40, exp_hours=72, trail_start=0.30, trail_keep=0.5)
CAL_EXITS = Exits(stop_x=0.35, exp_hours=24, trail_start=0.20, trail_keep=0.5)

# Каталог: что это, кто так делает, когда входим. regimes — в каком режиме рынка бот работает.
CATALOG = {
    "opt_pcs": dict(name="Пут-спред на продажу (бычий)", family="продажа волатильности",
                    regimes=("up", "range"), vol="IV ≥ RV (рынок переплачивает за страх)", exits=CREDIT_EXITS,
                    funds="Cboe PUT-индекс, tastytrade (45→21 дн., 50% премии), вол-фонды; у нас срок короче (крипта)",
                    entry="продаём пут с дельтой ~0,20, покупаем пут дальше (~0,08) — убыток ограничен шириной"),
    "opt_ccs": dict(name="Колл-спред на продажу (медвежий)", family="продажа волатильности",
                    regimes=("down", "range"), vol="IV ≥ RV", exits=CREDIT_EXITS,
                    funds="зеркало пут-спреда; маркетмейкеры продают дорогие коллы после ралли",
                    entry="продаём колл с дельтой ~0,20, покупаем колл дальше (~0,08)"),
    "opt_ic": dict(name="Железный кондор", family="продажа волатильности",
                   regimes=("range", "up", "down"), vol="IV ≥ 1,1×RV (вне боковика — от 1,2×RV и размер ×0,5)", exits=CREDIT_EXITS,
                   funds="классика вол-фондов и проп-деск: боковик + дорогая волатильность",
                   entry="пут-спред + колл-спред одного срока, дельты ~0,16"),
    "opt_strad": dict(name="Покупка стрэддла (под движение)", family="покупка волатильности",
                      regimes=("up", "down", "range", "shock"), vol="IV ≤ 0,9×RV или сжатие (RV7 < 0,6×RV30)",
                      exits=LONGVOL_EXITS, funds="длинная волатильность перед событиями; хвостовые фонды (Universa) — ради выпуклости",
                      entry="покупаем колл и пут у текущей цены, 10–30 дней"),
    "opt_cal": dict(name="Календарь (структура сроков)", family="сроки и перекос",
                    regimes=("range", "up", "down"), vol="ближний IV выше дальнего на ≥ 5 п. (бэквордация)",
                    exits=CAL_EXITS, funds="относительная стоимость волатильности: продаём дорогой ближний, держим дешёвый дальний",
                    entry="продаём ближний колл у цены (3–10 дн.), покупаем тот же страйк на 20–45 дн."),
}
SHORT_VOL = ("opt_pcs", "opt_ccs", "opt_ic")


@dataclass
class Plan:
    """Конструкция на 1 единицу базового (дальше мозг множит на размер)."""
    bot: str
    legs: list                 # [(Opt, знак ±1)]
    risk_unit: float           # наибольший убыток на единицу, $
    credit_unit: float         # + кредит / − дебет на единицу, $
    width_unit: float
    note: str


def _credit_spread(ch, now, kind, d_short, d_long, dmin, dmax, target):
    exp = C.pick_exp(ch, now, dmin, dmax, target)
    if exp is None:
        return None
    s = C.by_delta(ch, exp, kind, d_short, "sell", d_short - 0.08, d_short + 0.08)
    if not s:
        return None
    wing = [o for o in ch if o.exp == exp and o.kind == kind and o.ask > 0
            and (o.strike < s.strike if kind == "P" else o.strike > s.strike) and 0.02 <= abs(o.delta) <= d_long + 0.04]
    if not wing:
        return None
    fee4 = 4 * (0.0005 if s.venue == "alpaca" else min(0.0003 * s.und, 0.125 * s.bid))

    def edge(o):                                               # (премия − комиссии) / (наибольший убыток + комиссии)
        cr, w = s.bid - o.ask, abs(s.strike - o.strike)
        return (cr - fee4) / max(w - cr + fee4, 1e-9) if cr > 0 else -1
    lg = max(wing, key=edge)                                   # крыло с лучшей оплатой риска после комиссий
    credit = s.bid - lg.ask
    width = abs(s.strike - lg.strike)
    if credit <= 0 or width <= 0:
        return None
    return s, lg, credit, width


def build(bot: str, ch: list, now: float, m) -> Plan | None:
    """Предложение бота по цепочке одного базового. m — состояние рынка (brain.Market).
    Риск плана включает комиссии входа, выхода и расчёта всех ног (честная мерка)."""
    p = _build(bot, ch, now, m)
    if p:
        o = p.legs[0][0]
        per_leg = 0.0005 if o.venue == "alpaca" else 0.0003 * o.und
        fees = 2 * per_leg * len(p.legs)
        if p.credit_unit > 0 and fees > 0.35 * p.credit_unit:    # комиссии съедят треть премии — не торгуем
            return None
        p.risk_unit += fees
    return p


def _build(bot: str, ch: list, now: float, m) -> Plan | None:
    us = bool(ch) and ch[0].venue == "alpaca"
    dmin, dmax, tgt = (5, 21, 10) if not us else (7, 30, 14)
    if bot in ("opt_pcs", "opt_ccs"):
        kind = "P" if bot == "opt_pcs" else "C"
        r = _credit_spread(ch, now, kind, 0.20, 0.08, dmin, dmax, tgt)
        if not r:
            return None
        s, lg, cr, w = r
        if cr < 0.10 * w:                      # премия меньше 10% ширины — риск не оплачен (короткие сроки крипты)
            return None
        return Plan(bot, [(s, -1), (lg, +1)], w - cr, cr, w,
                    f"{'пут' if kind == 'P' else 'колл'}-спред {s.strike:g}/{lg.strike:g}, {s.dte(now):.0f} дн., "
                    f"дельта {abs(s.delta):.2f}, премия ${cr:,.2f} из ширины ${w:,.2f}")
    if bot == "opt_ic":
        p = _credit_spread(ch, now, "P", 0.16, 0.06, dmin, dmax, tgt)
        c = _credit_spread(ch, now, "C", 0.16, 0.06, dmin, dmax, tgt)
        if not p or not c or p[0].exp != c[0].exp:
            return None
        cr, w = p[2] + c[2], max(p[3], c[3])
        if cr < 0.18 * w:
            return None
        return Plan(bot, [(p[0], -1), (p[1], +1), (c[0], -1), (c[1], +1)], w - cr, cr, w,
                    f"кондор {p[1].strike:g}/{p[0].strike:g} — {c[0].strike:g}/{c[1].strike:g}, {p[0].dte(now):.0f} дн., "
                    f"премия ${cr:,.2f} из ширины ${w:,.2f}")
    if bot == "opt_strad":
        exp = C.pick_exp(ch, now, 10, 35, 20)
        if exp is None:
            return None
        c, p = C.atm(ch, exp, "C"), C.atm(ch, exp, "P")
        if not c or not p or c.strike != p.strike:
            return None
        debit = c.ask + p.ask
        return Plan(bot, [(c, +1), (p, +1)], debit, -debit, 0.0,
                    f"стрэддл {c.strike:g}, {c.dte(now):.0f} дн., премия ${debit:,.2f} ({debit / c.und:.1%} цены), IV {c.iv:.0%}")
    if bot == "opt_cal":
        fe = C.pick_exp(ch, now, 2.5, 10, 6)
        be = C.pick_exp(ch, now, 20, 45, 30)
        if fe is None or be is None:
            return None
        f = C.atm(ch, fe, "C")
        b = next((o for o in ch if o.exp == be and o.kind == "C" and f and o.strike == f.strike and o.ask > 0), None)
        if not f or not b or f.bid <= 0:
            return None
        debit = b.ask - f.bid
        if debit <= 0:
            return None
        return Plan(bot, [(f, -1), (b, +1)], debit, -debit, 0.0,
                    f"календарь {f.strike:g}: продаём {f.dte(now):.0f} дн. (IV {f.iv:.0%}), покупаем {b.dte(now):.0f} дн. "
                    f"(IV {b.iv:.0%}), дебет ${debit:,.2f}")
    return None


def exit_reason(p, now: float) -> tuple[str, bool] | None:
    """Почему закрываем позицию сейчас (причина, перекат?) или None. Выходы не блокирует никто — ни мозг, ни пауза."""
    ex = CATALOG[p.strategy]["exits"]
    left_h = (p.exp - now) / 3600
    pnl_mid = p.loss_pnl() if hasattr(p, "loss_pnl") else p.pnl_mid()
    pnl_liq = p.gain_liq() if hasattr(p, "gain_liq") else p.pnl_liq()
    if p.kind == "credit":
        credit = max(p.entry_cf, 1e-9)
        if pnl_liq >= ex.tp_frac * credit:
            return f"собрано {pnl_liq / credit:.0%} премии — фиксирую и перекатываю", ex.roll
        if -pnl_mid >= ex.stop_x * credit:
            return f"стоп: убыток {-pnl_mid / credit:.1f}× премии", False
        if p.short_delta() >= ex.delta_stop:
            return f"стоп: короткая нога дошла до дельты {p.short_delta():.2f}", False
        if ex.breach:
            for lg in p.legs_obj():
                if lg.qty < 0 and ((lg.kind == "P" and p.und < lg.strike) or (lg.kind == "C" and p.und > lg.strike)):
                    return f"стоп: цена {p.und:,.2f} за коротким страйком {lg.strike:g}", False
        if left_h <= ex.exp_hours:
            if pnl_liq > 0:
                return f"до экспирации {left_h:.0f} ч, в плюсе {pnl_liq:+,.0f}$ — перекатываю в новый срок (гамма)", True
            return f"до экспирации {left_h:.0f} ч, в минусе — выхожу, не держу гамму", False
        return None
    debit = max(-p.entry_cf, 1e-9)
    if -pnl_mid >= ex.stop_x * debit:
        return f"стоп: −{-pnl_mid / debit:.0%} премии", False
    if p.peak >= ex.trail_start * debit and pnl_mid <= p.peak * ex.trail_keep:
        return f"стоп прибыли: лучший результат {p.peak:+,.0f}$, держу половину — фиксирую {pnl_mid:+,.0f}$", False
    if left_h <= ex.exp_hours:
        return f"до экспирации {left_h / 24:.1f} сут. — опцион тает, повод кончился", False
    return None
