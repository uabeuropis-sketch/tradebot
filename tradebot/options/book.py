"""Бумажный счёт отдела опционов: позиции — целые конструкции (спред, кондор, стрэддл, календарь), а не ноги.

Честное исполнение (как FILL_MODE=strict основного): продаём по bid, покупаем по ask, комиссия биржи на каждую ногу
(Deribit/Bybit: 0,03% базового, не больше 12,5% цены опциона; США: $0,05 за контракт). Переоценка — по середине
спреда, а «сколько получим, если закрыть сейчас» — по худшей стороне. Экспирация — по внутренней стоимости.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .chain import Opt


def fee(o_venue: str, und: float, px: float, units: float) -> float:
    if o_venue == "alpaca":
        return 0.0005 * abs(units)                     # $0,05 за контракт из 100
    return min(0.0003 * und, 0.125 * max(px, 0.0)) * abs(units)


@dataclass
class Leg:
    sym: str
    kind: str
    strike: float
    exp: float
    qty: float                 # единицы базового: + куплено, − продано
    entry: float               # цена входа за единицу
    bid: float = 0.0
    ask: float = 0.0
    mark: float = 0.0
    delta: float = 0.0
    iv: float = 0.0

    def mid(self) -> float:
        """Середина bid/ask; при пустой или рваной стороне (спред шире половины цены) — цена маркировки биржи."""
        if self.bid > 0 and self.ask > 0 and self.ask >= self.bid:
            m = (self.bid + self.ask) / 2
            if self.mark <= 0 or self.ask - self.bid <= 0.5 * m:
                return m
        return self.mark or (self.bid + self.ask) / 2

    def value_mark(self) -> float:
        return self.mark or self.mid()


@dataclass
class Position:
    id: str
    bot: str
    strategy: str
    venue: str
    under: str
    legs: list
    opened: float
    entry_cf: float            # деньги при входе: + получили премию (кредит), − заплатили (дебет)
    risk: float                # наибольший возможный убыток конструкции, $ (для дебета — вся премия)
    width: float = 0.0         # ширина спреда ($ на позицию), для кредитных
    fees: float = 0.0
    und0: float = 0.0
    und: float = 0.0
    peak: float = 0.0          # лучший результат по переоценке, $ (для подтягивания стопа прибыли)
    decision: str = ""
    why: str = ""
    kind: str = "credit"       # credit / debit
    prev: float | None = None  # переоценка на прошлой минуте: выход и «лучший результат» — только по двум минутам подряд
    prev_liq: float | None = None
    defer: int = 0             # сколько раз отложили закрытие из-за рваной котировки (не больше QUOTE_DEFER)

    @property
    def exp(self) -> float:
        return min(lg.exp for lg in self.legs)

    def legs_obj(self) -> list[Leg]:
        return [lg if isinstance(lg, Leg) else Leg(**lg) for lg in self.legs]

    def value_mid(self) -> float:
        return sum(lg.qty * lg.mid() for lg in self.legs_obj())

    def value_liq(self) -> float:
        """Сколько получим, закрыв сейчас: проданное откупаем по ask, купленное продаём по bid."""
        v = 0.0
        for lg in self.legs_obj():
            px = (lg.bid if lg.qty > 0 else lg.ask) or lg.mark
            v += lg.qty * px
        return v

    def pnl_mid(self) -> float:
        return self.entry_cf + self.value_mid() - self.fees

    def pnl_liq(self) -> float:
        return self.entry_cf + self.value_liq() - self.fees

    def pnl_mark(self) -> float:
        return self.entry_cf + sum(lg.qty * lg.value_mark() for lg in self.legs_obj()) - self.fees

    def loss_pnl(self) -> float:
        """Переоценка для стопов: убыток должен держаться две минуты подряд (одна рваная котировка — не повод)."""
        cur = self.pnl_mid()
        return cur if self.prev is None else max(cur, self.prev)

    def gain_liq(self) -> float:
        """Сколько реально заберём при закрытии — подтверждено двумя минутами подряд."""
        cur = self.pnl_liq()
        return cur if self.prev_liq is None else min(cur, self.prev_liq)

    def net_delta_usd(self) -> float:
        return sum(lg.qty * lg.delta for lg in self.legs_obj()) * (self.und or self.und0)

    def short_delta(self) -> float:
        xs = [abs(lg.delta) for lg in self.legs_obj() if lg.qty < 0]
        return max(xs) if xs else 0.0


class Book:
    def __init__(self, capital: float, state_dir: Path | None = None):
        self.capital = capital
        self.cash = capital
        self.pos: dict[str, Position] = {}
        self.closed: list[dict] = []
        self.peak = capital
        self.day = ""
        self.day_start = capital
        self.n = 0
        self.sd = Path(state_dir) if state_dir else None

    # ---------- счёт ----------
    def equity(self) -> float:
        return self.cash + sum(p.value_mid() for p in self.pos.values())

    def open_risk(self, pred=None) -> float:
        return sum(p.risk for p in self.pos.values() if pred is None or pred(p))

    def net_delta(self) -> float:
        return sum(p.net_delta_usd() for p in self.pos.values())

    # ---------- сделки ----------
    def open(self, bot: str, strategy: str, legs: list[tuple[Opt, float]], risk: float, now: float,
             decision: str = "", why: str = "", width: float = 0.0) -> Position:
        """legs: (опцион, единицы со знаком). Продажа по bid, покупка по ask."""
        self.n += 1
        pid = f"ОП{self.n}"
        cf, fees, out = 0.0, 0.0, []
        for o, q in legs:
            px = o.ask if q > 0 else o.bid
            cf -= q * px
            fees += fee(o.venue, o.und, px, q)
            out.append(Leg(o.sym, o.kind, o.strike, o.exp, q, px, o.bid, o.ask, o.mark, o.delta, o.iv))
        o0 = legs[0][0]
        p = Position(pid, bot, strategy, o0.venue, o0.under, out, now, cf, risk, width, fees, o0.und, o0.und,
                     0.0, decision, why, "credit" if cf > 0 else "debit")
        self.cash += cf - fees
        self.pos[pid] = p
        return p

    def mark(self, chains: dict[str, dict[str, Opt]], und: dict[str, float]) -> None:
        """Обновить котировки ног. chains: базовый → {символ: Opt}."""
        for p in self.pos.values():
            ch = chains.get(p.under) or {}
            if und.get(p.under):
                p.und = und[p.under]
            legs = p.legs_obj()
            for lg in legs:
                o = ch.get(lg.sym)
                if o:
                    lg.bid, lg.ask, lg.mark, lg.delta, lg.iv = o.bid, o.ask, o.mark, o.delta, o.iv
            p.legs = legs
            cur, liq = p.pnl_mid(), p.pnl_liq()
            # лучший результат — только если держался две минуты подряд (04.12: всплеск котировки ETH дал «+13 624$»)
            if p.prev is not None:
                p.peak = max(p.peak, min(cur, p.prev))
            p.prev, p.prev_liq = cur, liq

    def close(self, pid: str, now: float, reason: str, settle: bool = False) -> dict:
        p = self.pos.pop(pid)
        legs = p.legs_obj()
        cf, fees = 0.0, 0.0
        for lg in legs:
            if settle:
                px = max(0.0, p.und - lg.strike) if lg.kind == "C" else max(0.0, lg.strike - p.und)
                f = min(0.00015 * p.und, 0.125 * px) * abs(lg.qty) if p.venue != "alpaca" else 0.0
            else:
                px = (lg.bid if lg.qty > 0 else lg.ask) or lg.mark
                f = fee(p.venue, p.und, px, lg.qty)
            cf += lg.qty * px
            fees += f
        self.cash += cf - fees
        pnl = p.entry_cf + cf - p.fees - fees
        rec = {"id": p.id, "bot": p.bot, "strategy": p.strategy, "venue": p.venue, "under": p.under,
               "opened": p.opened, "closed": now, "hours": round((now - p.opened) / 3600, 1),
               "entry_cf": round(p.entry_cf, 2), "exit_cf": round(cf, 2), "fees": round(p.fees + fees, 2),
               "pnl": round(pnl, 2), "risk": round(p.risk, 2), "r": round(pnl / p.risk, 2) if p.risk else 0.0,
               "und0": p.und0, "und": p.und, "reason": reason, "decision": p.decision,
               "legs": " ".join(f"{'+' if lg.qty > 0 else ''}{lg.qty:g}×{lg.sym}" for lg in legs)}
        self.closed.append(rec)
        self.closed = self.closed[-500:]
        return rec

    # ---------- день и пик ----------
    def roll_day(self, day: str) -> None:
        if day != self.day:
            self.day, self.day_start = day, self.equity()

    def day_pnl(self) -> float:
        return self.equity() - self.day_start

    # ---------- хранение ----------
    def to_dict(self) -> dict:
        return {"capital": self.capital, "cash": self.cash, "peak": self.peak, "day": self.day,
                "day_start": self.day_start, "n": self.n, "closed": self.closed[-200:],
                "pos": {k: {**asdict(v), "legs": [asdict(lg) if isinstance(lg, Leg) else lg for lg in v.legs]}
                        for k, v in self.pos.items()}}

    @classmethod
    def from_dict(cls, d: dict, state_dir: Path | None = None) -> "Book":
        b = cls(d.get("capital", 100000.0), state_dir)
        b.cash, b.peak, b.day = d.get("cash", b.capital), d.get("peak", b.capital), d.get("day", "")
        b.day_start, b.n, b.closed = d.get("day_start", b.capital), d.get("n", 0), d.get("closed", [])
        for k, v in (d.get("pos") or {}).items():
            v = dict(v)
            v["legs"] = [Leg(**lg) for lg in v.get("legs", [])]
            b.pos[k] = Position(**v)
        return b

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=1))
        tmp.replace(path)


def stamp(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t or time.time()))
