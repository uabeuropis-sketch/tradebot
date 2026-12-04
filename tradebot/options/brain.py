"""Мозг отдела опционов — клон привратника основного: номер решения (ОП-Р-N) и обоснование по пунктам на каждый вход.

Состояние рынка по базовому: цена, тренд (SMA20/SMA50, 7 дней), реализованная волатильность RV7/RV30,
подразумеваемая волатильность у денег (IV ~14 дн.), структура сроков (ближний и дальний IV), перекос (пут 25Δ − колл 25Δ).
Режим: up / down / range / shock.

Законы (те же, что у всего Mercury; ослаблять — только Станислав):
  • риск конструкции (наибольший убыток) ≤ 1% счёта отдела; серия 3 убытков у бота — размер вдвое;
  • день отдела −3% → новых входов до завтра (UTC); просадка от пика −20% (демо) → всё закрыть, пауза до ручного снятия;
  • все открытые риски ≤ 30% счёта, одна стратегия ≤ 50% этого потолка, один базовый ≤ 50%;
  • чистая дельта отдела ≤ 25% счёта (позиции почти нейтральны к направлению — мы торгуем волатильность, а не цену);
  • продажа волатильности — только если IV ≥ RV и рынок не в шоке; покупка — только если волатильность дешёвая;
  • после стопа по (бот, базовый) — остывание 12 ч; после фиксации прибыли перекат сразу.
Выходы мозг не трогает никогда.
"""
from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import chain as C
from .strategies import CATALOG, SHORT_VOL, Plan

RISK_TRADE = 0.01
DAY_STOP = 0.03
DD_STOP = 0.20
OPEN_RISK = 0.30
SHARE = 0.50
NET_DELTA = 0.25
CLEAN_MIN = float(__import__("os").getenv("OPT_CLEAN_MIN", "0.7"))
COOL_S = __import__("tradebot.crypto.pauses", fromlist=["x"]).after_stop_s()   # 04.12: было 12 ч
HEAD = ["time_utc", "id", "bot", "under", "verdict", "units", "risk", "mult", "regime", "iv", "rv", "reasons", "plan"]


@dataclass
class Market:
    under: str
    venue: str
    px: float = 0.0
    rv7: float | None = None
    rv30: float | None = None
    iv: float | None = None
    iv_front: float | None = None
    iv_back: float | None = None
    skew: float | None = None
    trend: int = 0
    ret1: float = 0.0
    ret7: float = 0.0
    regime: str = "range"
    clean: float = 1.0                 # доля чистых котировок у рабочих опционов (bid>0, ask≥bid, спред ≤ ½ цены)
    why: list = field(default_factory=list)

    def ivrv(self) -> float | None:
        if self.iv and self.rv30:
            return self.iv / max(self.rv30, 1e-6)
        return None

    def row(self) -> dict:
        r = lambda x, n=3: None if x is None else round(x, n)  # noqa: E731
        return {"under": self.under, "venue": self.venue, "px": r(self.px, 2), "regime": self.regime, "trend": self.trend,
                "rv7": r(self.rv7), "rv30": r(self.rv30), "iv": r(self.iv), "iv_rv": r(self.ivrv(), 2),
                "iv_front": r(self.iv_front), "iv_back": r(self.iv_back), "skew": r(self.skew), "ret1": r(self.ret1, 4),
                "ret7": r(self.ret7, 4), "why": "; ".join(self.why)}


def _rv(closes: list[float], n: int, year: int) -> float | None:
    if len(closes) <= n:
        return None
    r = [math.log(b / a) for a, b in zip(closes[-n - 1:-1], closes[-n:]) if a > 0 and b > 0]
    if len(r) < 2:
        return None
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(year)


def market(under: str, ch: list, closes: list[float], now: float) -> Market:
    venue = ch[0].venue if ch else ""
    year = 252 if venue == "alpaca" else 365
    m = Market(under, venue)
    m.px = ch[0].und if ch else (closes[-1] if closes else 0.0)
    m.rv7, m.rv30 = _rv(closes, 7, year), _rv(closes, 30, year)
    work = [o for o in ch if 0.08 <= abs(o.delta or 0) <= 0.6 and 2 <= o.dte(now) <= 45]
    if work:
        ok = [o for o in work if o.bid > 0 and o.ask >= o.bid and o.ask - o.bid <= 0.5 * (o.bid + o.ask) / 2]
        m.clean = len(ok) / len(work)
    e14 = C.pick_exp(ch, now, 7, 30, 14)
    if e14:
        m.iv = C.atm_iv(ch, e14)
        p25 = C.by_delta(ch, e14, "P", 0.25, "any", 0.18, 0.32)
        c25 = C.by_delta(ch, e14, "C", 0.25, "any", 0.18, 0.32)
        if p25 and c25 and p25.iv and c25.iv:
            m.skew = p25.iv - c25.iv
    ef, eb = C.pick_exp(ch, now, 2.5, 10, 6), C.pick_exp(ch, now, 20, 45, 30)
    if ef and eb:
        m.iv_front, m.iv_back = C.atm_iv(ch, ef), C.atm_iv(ch, eb)
    if len(closes) >= 51 and m.px:
        sma20, sma50 = sum(closes[-20:]) / 20, sum(closes[-50:]) / 50
        sma20_5 = sum(closes[-25:-5]) / 20
        m.ret1 = m.px / closes[-1] - 1
        m.ret7 = m.px / closes[-7] - 1
        thr = 0.015 if venue == "alpaca" else 0.03
        if m.px > sma20 > sma50 and sma20 > sma20_5 and m.ret7 > -thr:
            m.trend = 1
        elif m.px < sma20 < sma50 and sma20 < sma20_5 and m.ret7 < thr:
            m.trend = -1
        day_sd = (m.rv30 or 0.5) / math.sqrt(year)
        if abs(m.ret1) > 3 * day_sd or (m.rv7 and m.rv30 and m.rv7 > 1.8 * m.rv30):
            m.regime = "shock"
            m.why.append(f"шок: день {m.ret1:+.1%}, RV7 {m.rv7 or 0:.0%} против RV30 {m.rv30 or 0:.0%}")
        elif m.trend == 1 and m.ret7 > thr:
            m.regime = "up"
        elif m.trend == -1 and m.ret7 < -thr:
            m.regime = "down"
        else:
            m.regime = "range"
    return m


def vol_ok(bot: str, m: Market) -> tuple[bool, str]:
    k = m.ivrv()
    if bot in SHORT_VOL:
        need = (1.1 if m.regime == "range" else 1.2) if bot == "opt_ic" else 1.0
        if k is None:
            return False, "нет IV/RV — продавать волатильность вслепую не буду"
        return (k >= need, f"IV/RV {k:.2f} {'≥' if k >= need else '<'} {need}")
    if bot == "opt_strad":
        cheap = k is not None and k <= 0.9
        squeeze = bool(m.rv7 and m.rv30 and m.rv7 < 0.6 * m.rv30)
        return (cheap or squeeze, f"IV/RV {k or 0:.2f}{', сжатие RV7/RV30' if squeeze else ''}")
    if bot == "opt_cal":
        if m.iv_front is None or m.iv_back is None:
            return False, "нет ближнего/дальнего IV"
        d = m.iv_front - m.iv_back
        return (d >= 0.05, f"ближний−дальний IV {d * 100:+.1f} п.")
    return False, "неизвестный бот"


@dataclass
class Verdict:
    id: str
    ok: bool
    units: float
    mult: float
    reasons: list


class Gate:
    def __init__(self, state_dir: Path | None):
        self.sd = Path(state_dir) if state_dir else None
        self.n = 0
        self.cool: dict[str, float] = {}      # "бот|базовый" → до какого времени не входим
        self.quiet: dict[str, tuple] = {}     # тот же отказ по тому же поводу — не чаще раза в час (журнал без шума)
        if self.sd and (self.sd / "decisions.csv").exists():
            try:
                self.n = sum(1 for _ in open(self.sd / "decisions.csv", encoding="utf-8")) - 1
            except OSError:
                pass

    def decide(self, plan: Plan, m: Market, book, now: float, recent: list[float], paused: str = "") -> Verdict:
        self.n += 1
        vid = f"ОП-Р-{self.n}"
        rs, mult = [], 1.0
        E = book.equity()

        def no(why):
            rs.append("✖ " + why)
            k = f"{plan.bot}|{m.under}"
            head = re.sub(r"[\d.,$%+−-]+", "", why)[:40]
            last = self.quiet.get(k)
            if last and last[0] == head and now - last[1] < 3600:
                self.n -= 1
                return Verdict("", False, 0.0, 0.0, rs)
            self.quiet[k] = (head, now)
            return self._save(Verdict(vid, False, 0.0, 0.0, rs), plan, m, now)
        if paused:
            return no(f"отдел на паузе: {paused}")
        if book.day_pnl() <= -DAY_STOP * book.day_start:
            return no(f"день отдела {book.day_pnl():+,.0f}$ ≤ −3% — новых входов до завтра")
        if m.regime not in CATALOG[plan.bot]["regimes"]:
            return no(f"режим {m.regime} не для этой стратегии ({'/'.join(CATALOG[plan.bot]['regimes'])})")
        rs.append(f"✔ режим {m.regime}")
        ok, why = vol_ok(plan.bot, m)
        if not ok:
            return no(why)
        rs.append("✔ " + why)
        key = f"{plan.bot}|{m.under}"
        if self.cool.get(key, 0) > now:
            return no(f"остывание после стопа ещё {self.cool[key] - now:.0f} с")
        if m.clean < CLEAN_MIN:
            return no(f"котировки рваные: чистых {m.clean:.0%} < {CLEAN_MIN:.0%} — жду чистую цену")
        rs.append(f"✔ котировки чистые {m.clean:.0%}")
        if plan.bot == "opt_cal" and m.regime in ("down", "up"):
            mult *= 0.5
            rs.append(f"½ календарь в тренде ({m.regime}): цена уходит от страйка — размер вдвое (04.12: SOL −$443 и −$265)")
        if plan.bot == "opt_ic" and m.regime != "range":
            mult *= 0.5
            rs.append(f"½ кондор вне боковика ({m.regime}): IV дорогая, продаём премию малым размером")
        if any(p.bot == plan.bot and p.under == m.under for p in book.pos.values()):
            return no("у бота уже есть позиция на этом базовом")
        if len(recent) >= 3 and all(x < 0 for x in recent[-3:]):
            mult *= 0.5
            rs.append("½ три убытка подряд у бота — размер вдвое")
        if plan.bot in SHORT_VOL and m.skew is not None:
            rich = (plan.bot == "opt_pcs" and m.skew > 0.04) or (plan.bot == "opt_ccs" and m.skew < -0.02)
            if rich:
                rs.append(f"✔ перекос {m.skew * 100:+.1f} п. — продаём дорогую сторону")
        lot = plan.legs[0][0].lot
        budget = RISK_TRADE * E * mult
        units = math.floor(budget / max(plan.risk_unit, 1e-9) / lot + 1e-9) * lot
        cap = OPEN_RISK * E
        used = book.open_risk()
        room = min(cap - used,
                   SHARE * cap - book.open_risk(lambda p: p.strategy == plan.bot),
                   SHARE * cap - book.open_risk(lambda p: p.under == m.under))
        if room < plan.risk_unit * lot:
            return no(f"нет места по рискам: открыто ${used:,.0f} из ${cap:,.0f} (стратегия/базовый ≤ 50%)")
        units = min(units, math.floor(room / plan.risk_unit / lot + 1e-9) * lot)
        if units < lot:
            return no(f"риск одной минимальной позиции ${plan.risk_unit * lot:,.0f} > 1% счёта (${budget:,.0f})")
        d_new = sum(o.delta * s for o, s in plan.legs) * units * m.px
        nd = book.net_delta() + d_new
        if abs(nd) > NET_DELTA * E and abs(nd) > abs(book.net_delta()):
            return no(f"чистая дельта отдела стала бы {nd:+,.0f}$ (> 25% счёта)")
        rs.append(f"✔ риск ${plan.risk_unit * units:,.0f} ({plan.risk_unit * units / E:.2%} счёта), дельта отдела {nd:+,.0f}$")
        return self._save(Verdict(vid, True, round(units, 6), mult, rs), plan, m, now)

    def stopped(self, bot: str, under: str, now: float) -> None:
        self.cool[f"{bot}|{under}"] = now + COOL_S

    def _save(self, v: Verdict, plan: Plan, m: Market, now: float) -> Verdict:
        if self.sd:
            from .book import stamp
            self.sd.mkdir(parents=True, exist_ok=True)
            f = self.sd / "decisions.csv"
            new = not f.exists()
            with f.open("a", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(HEAD)
                w.writerow([stamp(now), v.id, plan.bot, m.under, "вход" if v.ok else "отказ", v.units,
                            round(plan.risk_unit * v.units, 2), v.mult, m.regime,
                            None if m.iv is None else round(m.iv, 3), None if m.rv30 is None else round(m.rv30, 3),
                            " | ".join(v.reasons), plan.note])
        return v
