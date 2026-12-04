"""Отдел опционов: цепочки → состояние рынка → ведение позиций (выходы каждую минуту) → новые входы через мозг.

Свой виртуальный счёт (OPT_CAPITAL, по умолчанию $100 000 — как бумажный счёт Alpaca), только демо/бумага.
Котировки живые: крипта — Deribit (запасной Bybit), фонды США — Alpaca. Судья — живой рынок, история — техосмотр.
Файлы (папка state/crypto/options, уходят в отчёты): state.json, status.json, market.json, decisions.csv, trades.csv,
events.log, PAUSED (пауза до ручного снятия — удалить файл или /options_resume).
"""
from __future__ import annotations

import csv
import json
import os
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import brain as B
from . import chain as C
from .book import Book, stamp
from .strategies import CATALOG, build, exit_reason

NY = ZoneInfo("America/New_York")
TRADE_HEAD = ["closed_utc", "id", "bot", "strategy", "venue", "under", "hours", "entry_cf", "exit_cf", "fees", "pnl",
              "risk", "r", "und0", "und", "reason", "decision", "legs"]


def _list(name: str, default: str) -> list[str]:
    return [x.strip().upper() for x in os.getenv(name, default).split(",") if x.strip()]


def us_open(now: float) -> bool:
    t = datetime.fromtimestamp(now, NY)
    m = t.hour * 60 + t.minute
    return t.weekday() < 5 and 9 * 60 + 45 <= m <= 15 * 60 + 50


class OptionsDesk:
    def __init__(self, state_dir: Path, capital: float | None = None, crypto=None, us=None, notify=None, mirror=None):
        self.sd = Path(state_dir)
        self.sd.mkdir(parents=True, exist_ok=True)
        self.capital = capital or float(os.getenv("OPT_CAPITAL", "100000"))
        self.crypto, self.us = crypto, us
        self.notify = notify or (lambda text: None)
        self.mirror = mirror                     # повтор крипто-сделок на демо Bybit (bybit_exec.py), None — выключен
        self.coins = _list("OPT_COINS", "BTC,ETH,SOL")
        self.funds = _list("OPT_US", "SPY,QQQ,IWM")
        self.bots = [b.lower() for b in _list("OPT_BOTS", ",".join(CATALOG))]
        self.entry_s = float(os.getenv("OPT_ENTRY_S", "300"))
        self.book = Book(self.capital, self.sd)
        self.gate = B.Gate(self.sd)
        self.closes: dict[str, tuple[float, list[float]]] = {}
        self.chains: dict[str, list] = {}
        self.markets: dict[str, B.Market] = {}
        self.last_entry = 0.0
        self.events: list[str] = []
        self.load()

    # ---------- хранение ----------
    def load(self) -> None:
        f = self.sd / "state.json"
        if f.exists():
            try:
                d = json.loads(f.read_text())
                self.book = Book.from_dict(d.get("book") or {}, self.sd)
                # остывание после стопа не дольше общей минуты (pauses.py): старые 12-часовые записи режем при загрузке
                lim = time.time() + B.COOL_S
                self.gate.cool = {k: min(float(v), lim) for k, v in (d.get("cool") or {}).items()}
            except (OSError, ValueError, TypeError) as e:
                print(f"options: state.json не прочитан ({type(e).__name__}) — начинаю заново", flush=True)

    def save(self) -> None:
        tmp = self.sd / "state.tmp"
        tmp.write_text(json.dumps({"book": self.book.to_dict(), "cool": self.gate.cool, "saved": stamp()},
                                  ensure_ascii=False))
        tmp.replace(self.sd / "state.json")

    @property
    def paused(self) -> str:
        f = self.sd / "PAUSED"
        if os.getenv("OPT_PAUSE", "").lower() in ("on", "yes", "1"):
            return "OPT_PAUSE=on"
        return f.read_text().strip()[:200] if f.exists() else ""

    def _event(self, text: str) -> None:
        self.events.append(text)
        with (self.sd / "events.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp()} {text}\n")

    # ---------- данные ----------
    def _closes(self, under: str, src, now: float) -> list[float]:
        t, c = self.closes.get(under, (0.0, []))
        if now - t > 3600 or not c:
            try:
                c = src.daily_closes(under)
                self.closes[under] = (now, c)
            except Exception as e:  # noqa: BLE001
                print(f"options: свечи {under}: {type(e).__name__}", flush=True)
        return c

    def refresh(self, now: float) -> None:
        unders = []
        if self.crypto:
            unders += [(u, self.crypto) for u in self.coins]
        if self.us and (us_open(now) or any(p.venue == "alpaca" for p in self.book.pos.values())):
            unders += [(u, self.us) for u in self.funds]
        for u, src in unders:
            if src is self.us and not us_open(now) and self.chains.get(u):
                continue                                         # вне часов биржи котировки США не обновляем
            ch = src.get(u, now)
            if ch:
                self.chains[u] = ch
                self.markets[u] = B.market(u, ch, self._closes(u, src, now), now)

    # ---------- шаг ----------
    def step(self, now: float | None = None) -> None:
        now = now or time.time()
        self.refresh(now)
        b = self.book
        b.roll_day(time.strftime("%Y-%m-%d", time.gmtime(now)))
        b.mark({u: {o.sym: o for o in ch} for u, ch in self.chains.items()},
               {u: m.px for u, m in self.markets.items() if m.px})
        rolls = self.manage(now)
        E = b.equity()
        b.peak = max(b.peak, E)
        if not self.paused and E <= b.peak * (1 - B.DD_STOP):
            for pid in list(b.pos):
                self._close(pid, now, f"просадка отдела {E / b.peak - 1:.1%} от пика — всё закрываю")
            (self.sd / "PAUSED").write_text(f"просадка −20% от пика {stamp(now)}")
            self._event(f"🛑 Опционы: просадка −20% от пика, всё закрыто, отдел на паузе до ручного снятия")
        for bot, u in rolls:
            self.try_entry(bot, u, now, roll=True)
        if now - self.last_entry >= self.entry_s:
            self.last_entry = now
            for u in self.markets:
                for bot in self.bots:
                    self.try_entry(bot, u, now)
        self.adopt(now)
        self.write_status(now)
        self.save()
        if self.events:
            self.notify("\n".join(self.events))
            self.events = []

    def adopt(self, now: float) -> None:
        """Повтор на демо Bybit позиций, открытых до включения моста или пропущенных из-за сбоя: раз в час на позицию,
        только если до экспирации больше 2 суток (короткую гамму в последние дни не догоняем)."""
        if not self.mirror or now < float(os.getenv("OPT_ADOPT_FROM", "0") or 0):
            return
        tried = self.__dict__.setdefault("_adopt_tried", {})
        for pid, p in list(self.book.pos.items()):
            if p.venue == "alpaca" or pid in self.mirror.legs or now - tried.get(pid, 0) < 3600:
                continue
            if p.exp - now < 2 * 86400:
                continue
            tried[pid] = now
            try:
                note = self.mirror.open(p)
            except Exception as e:  # noqa: BLE001 — мост не должен ронять отдел
                note = f"демо Bybit: сбой {type(e).__name__}: {str(e)[:80]}"
            if note and ("нет опциона" in note or "меньше лота" in note) and hasattr(self.mirror, "save"):
                self.mirror.legs[pid] = []                       # на Bybit такой ноги нет — больше не пробуем
                self.mirror.save()
            if note:
                self._event(f"🔁 Опционы · {pid} {p.under}: догоняю на демо Bybit — {note}")

    def manage(self, now: float) -> list[tuple[str, str]]:
        rolls = []
        for pid, p in list(self.book.pos.items()):
            if p.exp <= now:
                rec = self._close(pid, now, "экспирация: расчёт по внутренней стоимости", settle=True)
                continue
            if p.venue == "alpaca" and not us_open(now):
                continue
            r = exit_reason(p, now)
            if not r:
                continue
            why, roll = r
            # рваная котировка: цена закрытия дальше половины риска от маркировки биржи — ждём до QUOTE_DEFER минут
            gap = abs(p.pnl_liq() - p.pnl_mark()) if hasattr(p, "pnl_mark") else 0.0
            if gap > 0.5 * max(p.risk, 1.0) and p.defer < int(os.getenv("OPT_QUOTE_DEFER", "3")):
                p.defer += 1
                self._event(f"⏸ Опционы · {p.id} {p.under}: «{why}», но котировка рваная (разрыв с маркировкой ${gap:,.0f}) — "
                            f"жду минуту ({p.defer}/{os.getenv('OPT_QUOTE_DEFER', '3')})")
                continue
            rec = self._close(pid, now, why)
            if why.startswith("стоп"):
                self.gate.stopped(p.bot, p.under, now)
            if roll and rec["pnl"] > 0:
                rolls.append((p.bot, p.under))
        return rolls

    def _close(self, pid: str, now: float, why: str, settle: bool = False) -> dict:
        rec = self.book.close(pid, now, why, settle)
        f = self.sd / "trades.csv"
        new = not f.exists()
        with f.open("a", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(TRADE_HEAD)
            w.writerow([stamp(now)] + [rec.get(k, "") for k in TRADE_HEAD[1:]])
        if self.mirror:
            try:
                note = self.mirror.close(pid)
                if note:
                    why = f"{why}; {note}"
            except Exception as e:  # noqa: BLE001 — сбой биржи не мешает учёту отдела
                why = f"{why}; демо Bybit: сбой {type(e).__name__}"
        icon = "✅" if rec["pnl"] > 0 else "🔴"
        self._event(f"{icon} Опционы · {CATALOG[rec['strategy']]['name']} {rec['under']} закрыт {rec['pnl']:+,.0f}$ "
                    f"({rec['r']:+.2f}R, {rec['hours']} ч): {why}")
        return rec

    def try_entry(self, bot: str, under: str, now: float, roll: bool = False):
        ch, m = self.chains.get(under), self.markets.get(under)
        if not ch or not m or bot not in CATALOG:
            return None
        if ch[0].venue == "alpaca" and not us_open(now):
            return None
        if any(p.bot == bot and p.under == under for p in self.book.pos.values()):
            return None                                       # одна позиция бота на базовый: не тратим мозг и журнал
        plan = build(bot, ch, now, m)
        if not plan:
            return None
        recent = [r["pnl"] for r in self.book.closed if r["bot"] == bot][-5:]
        v = self.gate.decide(plan, m, self.book, now, recent, self.paused)
        if not v.ok:
            return None
        p = self.book.open(bot, bot, [(o, s * v.units) for o, s in plan.legs], plan.risk_unit * v.units, now,
                           v.id, plan.note, plan.width_unit * v.units)
        mirror = ""
        if self.mirror and p.venue != "alpaca":
            try:
                mirror = self.mirror.open(p)
            except Exception as e:  # noqa: BLE001
                mirror = f"демо Bybit: сбой {type(e).__name__}: {str(e)[:80]}"
        side = "премия" if p.entry_cf > 0 else "дебет"
        self._event(f"{'🔁' if roll else '🎯'} Опционы · {CATALOG[bot]['name']} {under} ×{v.units:g}: {plan.note}. "
                    f"{side} ${abs(p.entry_cf):,.0f}, риск ${p.risk:,.0f} ({p.risk / self.book.equity():.2%}), "
                    f"решение {v.id}, режим {m.regime}" + (f". {mirror}" if mirror else ""))
        return p

    # ---------- отчёт ----------
    def status(self, now: float | None = None) -> dict:
        now = now or time.time()
        b = self.book
        E = b.equity()
        by = {}
        for r in b.closed:
            s = by.setdefault(r["strategy"], {"n": 0, "pnl": 0.0, "wins": 0})
            s["n"] += 1
            s["pnl"] = round(s["pnl"] + r["pnl"], 2)
            s["wins"] += r["pnl"] > 0
        return {"time_utc": stamp(now), "capital": b.capital, "equity": round(E, 2), "pnl": round(E - b.capital, 2),
                "pnl_pct": round(E / b.capital - 1, 4), "peak": round(b.peak, 2), "day_pnl": round(b.day_pnl(), 2),
                "open_risk": round(b.open_risk(), 2), "net_delta": round(b.net_delta(), 2), "paused": self.paused,
                "open": [{"id": p.id, "bot": p.bot, "under": p.under, "venue": p.venue, "kind": p.kind,
                          "entry_cf": round(p.entry_cf, 2), "pnl": round(p.pnl_mid(), 2), "risk": round(p.risk, 2),
                          "days_left": round((p.exp - now) / 86400, 1), "why": p.why, "decision": p.decision}
                         for p in b.pos.values()],
                "closed": len(b.closed), "by_strategy": by,
                "sources": {u: m.venue for u, m in self.markets.items()},
                "bybit_demo": dict(self.mirror.stat, open=sum(1 for v in self.mirror.legs.values() if v)) if self.mirror else "выключен",
                "errors": {**getattr(self.crypto, "errors", {}), **getattr(self.us, "errors", {})}}

    def write_status(self, now: float) -> None:
        (self.sd / "status.json").write_text(json.dumps(self.status(now), ensure_ascii=False, indent=1))
        (self.sd / "market.json").write_text(json.dumps({u: m.row() for u, m in self.markets.items()},
                                                        ensure_ascii=False, indent=1))

    def text(self) -> str:
        s = self.status()
        lines = [f"🎯 Отдел опционов (демо): счёт ${s['equity']:,.0f} ({s['pnl_pct']:+.2%}), день {s['day_pnl']:+,.0f}$, "
                 f"открыто {len(s['open'])}, риск ${s['open_risk']:,.0f}, дельта {s['net_delta']:+,.0f}$"
                 + (f"\n⏸ пауза: {s['paused']}" if s["paused"] else "")]
        for p in s["open"]:
            lines.append(f"• {p['id']} {CATALOG[p['bot']]['name']} {p['under']}: {p['pnl']:+,.0f}$, "
                         f"{p['days_left']} дн. — {p['why']}")
        for k, v in s["by_strategy"].items():
            lines.append(f"  {CATALOG[k]['name']}: {v['n']} сделок, {v['wins']} в плюс, {v['pnl']:+,.0f}$")
        for u, m in self.markets.items():
            r = m.row()
            lines.append(f"  {u}: режим {r['regime']}, IV {r['iv'] or 0:.0%}, RV30 {r['rv30'] or 0:.0%}, IV/RV {r['iv_rv'] or 0}")
        return "\n".join(lines)
