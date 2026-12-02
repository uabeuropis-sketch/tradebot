"""Мозг-привратник для любого рынка: каждый вход получает номер решения и обоснование по пунктам.

Те же правила, что выросли на крипте (01.12), — в виде, не зависящем от рынка:
  • бот потерял за день ≥ 2% своего счёта → новых входов до завтра (цель «бот за сутки ≤ 2%»);
  • серия из 3 убыточных сделок подряд → размер вдвое;
  • счёт бота ниже −4% от пика → размер вдвое (как на основном крипто-счёте);
  • и рынок («вожак»: BTC/SPY), и сама бумага против входа → размер вдвое (входы по направлению рынка);
плюс специфика рынка из MarketSpec:
  • отчётность компании через ≤ 2 торговых дня, а позицию держим через ночь → отказ: гэп отчётности стоп не ловит;
  • первые минуты сессии (гэп открытия, рваный рынок) → позиционным ботам отказ;
  • правило дневных сделок исчерпано → внутридневному боту отказ.
Выходы привратник не трогает НИКОГДА: он вызывается только на вход. Решения — <state>/decisions.csv.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .spec import MarketSpec

DAY_LOSS = 0.02
STREAK = 3
HALF_DD = 0.04
BENCH_AGAINST = 0.015
EARNINGS_DAYS = 2
HEAD = ["time_utc", "id", "book", "bot", "symbol", "side", "price", "stop", "verdict", "mult", "reasons", "critic"]


@dataclass
class Ask:
    """Заявка бота на вход: всё, что мозгу нужно знать, без привязки к бирже."""
    bot: str
    symbol: str
    side: int                     # +1 лонг, −1 шорт
    price: float
    stop: float
    now: float
    overnight: bool               # позицию держим через ночь (позиционный бот)
    equity: float                 # счёт бота сейчас
    peak: float                   # пик счёта бота
    day_pnl: float = 0.0          # итог бота за сегодня, $
    recent: list = field(default_factory=list)   # итоги последних закрытых сделок бота, $ (старые → новые)
    bench_day: float | None = None               # вожак рынка за сегодня, доля
    trend: int = 0                # тренд самой бумаги: +1/−1/0
    min_from_open: int | None = None
    earnings_days: int | None = None             # торговых дней до отчётности (None — неизвестно/нет)
    daytrades_left: int | None = None            # None — без ограничения
    target: float | None = None                  # цель бота, если есть (для «прибыль ≥ риска»)


@dataclass
class Decision:
    id: str
    verdict: str                  # одобрено / урезано / отказ
    mult: float
    reasons: list
    critic: list

    @property
    def ok(self) -> bool:
        return self.mult > 0

    def text(self) -> str:
        head = f"🧠 Решение {self.id}: {self.verdict}" + (f" (размер ×{self.mult:g})" if 0 < self.mult < 1 else "")
        lines = [head] + [f"  • {r}" for r in self.reasons]
        if self.critic:
            lines.append("  ⚖️ против входа: " + "; ".join(self.critic))
        return "\n".join(lines)


class Gatekeeper:
    def __init__(self, spec: MarketSpec, state_dir: Path | None, prefix: str):
        self.spec, self.dir, self.prefix = spec, Path(state_dir) if state_dir else None, prefix
        self.seq = 0
        if self.dir and (self.dir / "gate.json").exists():
            try:
                self.seq = int(json.loads((self.dir / "gate.json").read_text()).get("seq", 0))
            except (OSError, ValueError):
                pass

    def decide(self, a: Ask) -> Decision:
        s = self.spec
        reasons, critic, mult, stop = [], [], 1.0, ""
        risk = abs(a.price - a.stop) / a.price if a.price else 0
        reasons.append(f"план: вход ${a.price:,.2f}, стоп ${a.stop:,.2f} ({risk:.1%} от цены)"
                       + (", держим через ночь" if a.overnight else ", внутри дня"))
        if a.equity > 0 and a.day_pnl <= -DAY_LOSS * a.equity:
            stop = f"бот потерял за день {a.day_pnl:+,.2f}$ ({a.day_pnl / a.equity:.1%}) — лимит −{DAY_LOSS:.0%}, входов до завтра нет"
        if not stop and s.earnings and a.overnight and a.earnings_days is not None and a.earnings_days <= EARNINGS_DAYS:
            stop = f"отчётность {a.symbol} через {a.earnings_days} торг. дн.: гэп отчётности стоп не ловит"
        if not stop and s.open_calm_min and a.overnight and a.min_from_open is not None and 0 <= a.min_from_open < s.open_calm_min:
            stop = f"первые {s.open_calm_min} мин сессии — гэп и рваный рынок, позиционный вход ждёт"
        if not stop and s.pdt and not a.overnight and a.daytrades_left is not None and a.daytrades_left <= 0:
            stop = "правило дневных сделок: лимит исчерпан"
        if stop:
            return self._save(a, Decision(self._id(), "отказ", 0.0, reasons + [stop], critic))
        if len(a.recent) >= STREAK and all(x < 0 for x in a.recent[-STREAK:]):
            mult *= 0.5
            reasons.append(f"{STREAK} убыточные сделки подряд — размер вдвое")
        if a.peak > 0 and a.equity <= a.peak * (1 - HALF_DD):
            mult *= 0.5
            reasons.append(f"счёт бота {a.equity / a.peak - 1:.1%} от пика — размер вдвое")
        if a.target and a.price != a.stop:
            rr = (a.target - a.price) * a.side / abs(a.price - a.stop)
            if rr < 1:
                mult *= 0.5
                reasons.append(f"цель даёт {rr:.1f} риска (меньше 1:1) — размер вдвое")
            else:
                reasons.append(f"прибыль к риску {rr:.1f}:1")
        try:                                   # 01.12 досье стратегии бота: главное правило и признаки поломки
            from . import dossier
            d = dossier.find(a.bot) if dossier.on() else None
            if d:
                n, w, net = len(a.recent), sum(1 for x in a.recent if x > 0), sum(a.recent)
                bad = dossier.broken(d, n, w, net)
                if bad:
                    mult *= 0.5
                    reasons.append(f"досье {d['id']} ({d['title']}): {bad} — размер вдвое")
                else:
                    reasons.append(f"досье {d['id']} ({d['title']}): {d['rule']}")
        except Exception:  # noqa: BLE001 — справка не должна мешать торговле
            pass
        against = 0
        if a.bench_day is not None and a.bench_day * a.side <= -BENCH_AGAINST:
            critic.append(f"{s.bench} сегодня {a.bench_day:+.1%} — рынок против")
            against += 1
        if a.trend == -a.side:
            critic.append(f"тренд {a.symbol} против входа")
            against += 1
        if against >= 2:
            mult *= 0.5
            reasons.append("и рынок, и бумага против — размер вдвое")
        if s.earnings and a.earnings_days is None and a.overnight:
            critic.append("дата отчётности неизвестна")
        verdict = "одобрено" if mult >= 1 else "урезано"
        if mult >= 1:
            reasons.append("ограничений нет")
        return self._save(a, Decision(self._id(), verdict, mult, reasons, critic))

    def _id(self) -> str:
        self.seq += 1
        return f"{self.prefix}-{self.seq}"

    def _save(self, a: Ask, d: Decision) -> Decision:
        if not self.dir:
            return d
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            (self.dir / "gate.json").write_text(json.dumps({"seq": self.seq}))
            p = self.dir / "decisions.csv"
            new = not p.exists()
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(HEAD)
                w.writerow([datetime.fromtimestamp(a.now, timezone.utc).isoformat(timespec="seconds"), d.id,
                            self.spec.key, a.bot, a.symbol, "лонг" if a.side > 0 else "шорт", f"{a.price:.4f}",
                            f"{a.stop:.4f}", d.verdict, d.mult, " | ".join(d.reasons), " | ".join(d.critic)])
        except OSError as e:
            print(f"gate write failed: {e}", flush=True)
        return d
