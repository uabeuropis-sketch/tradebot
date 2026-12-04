"""Капсула прогнозных рынков: контракты на события Kalshi на бумажном счёте Alpaca (04.12.2026).

Станислав 04.12 11:07 UTC: «все источники дополнительного дохода применяем, в том числе ситуативные — ставки, где ты
хорошо предсказываешь… но чтобы это не было шумом и не убило нашу модель: параллельно, кодом, аккуратно».

Как у лучших (маркет-мейкеры и квант-фонды на Kalshi/Polymarket — Susquehanna, Jump; исследование Bürgi, Deng, Whelan
2025 «Makers and Takers» по 300 тыс. рынков Kalshi):
  1. Ставка только там, где у нас есть МОДЕЛЬ вероятности, а не мнение. Наша сильная сторона — волатильность крипты:
     рынки «BTC/ETH выше K к сроку» — это бинарные опционы. Вероятность = логнормальная модель от реальной
     часовой волатильности за 7 дней (×1,15 на толстые хвосты — пессимист). Вход, если модель расходится с ценой
     ≥ 6 центов ПОСЛЕ комиссии $0,02 за контракт.
  2. Ловушка «дешёвых лотерей» (favorite–longshot bias): контракты дешевле 10 центов в среднем теряют больше 60%
     — их не покупаем никогда (цена входа 0,10–0,90).
  3. Размер — четверть Келли, не больше 1% капсулы на сделку, одно событие — одна позиция (страйки одного события
     связаны), не больше 3 событий на монету. Риск ограничен уплаченной премией — это и есть стоп (как спред опционов).
  4. Выход: держим до исхода; продаём раньше, если рынок переплачивает (bid ≥ модель + 3 цента) или модель
     ушла против нас на 25 центов (модельный стоп).
  5. Калибровка — главное мерило: каждая ставка пишет прогноз и исход → Brier и log-loss (как у прогнозистов
     Metaculus/Good Judgment). Плохо откалиброванная модель — капсула сама ставит себя на паузу.

Изоляция (Станислав: «не шуметь и не убить модель»): своя служба tradebot-events (scripts/run_events.py, MemoryMax),
свой бумажный счёт (прежний Alpaca ~$10k, не счёт акций), свой капитал капсулы EVENTS_CAPITAL, свой стоп капсулы
−20% и дневной −$EVENTS_DAY_STOP, никаких вызовов из торгового цикла ядра, никаких тревог — только итог в вечернем
разборе (events.json). Падение службы ядро не задевает.
"""
from __future__ import annotations

import csv
import json
import math
import os
import time
from pathlib import Path

from .feeds import price, ts

FEE = 0.02                      # $ за контракт за сторону (Alpaca/Kalshi)
EDGE_MIN = 0.06                 # модель против цены после комиссии
TP_EDGE = 0.03                  # рынок переплачивает — фиксируем
MODEL_STOP = 0.25               # модель ушла против нас на 25 центов — выходим
PX_MIN, PX_MAX = 0.10, 0.90     # без «лотерей» и без «почти наверняка»
TAIL = 1.15                     # толстые хвосты крипты: σ × 1,15
T_MIN_H, T_MAX_H = 1.0, 48.0


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def p_above(spot: float, k: float, sigma_y: float, t_y: float) -> float:
    """P(S_T > K) — логнормаль без сноса."""
    if spot <= 0 or k <= 0:
        return 0.5
    if t_y <= 0 or sigma_y <= 0:
        return 1.0 if spot > k else 0.0
    s = sigma_y * math.sqrt(t_y)
    return ncdf((math.log(spot / k) - 0.5 * s * s) / s)


def model_p(m: dict, spot: float, sigma_y: float, now: float) -> float | None:
    """Вероятность «да» по типу страйка рынка Kalshi."""
    t_y = (ts(m.get("close_time") or m.get("expiration_time")) - now) / (365 * 24 * 3600)
    st = str(m.get("strike_type") or "").lower()
    lo, hi = m.get("floor_strike"), m.get("cap_strike")
    sg = sigma_y * TAIL
    if st in ("greater", "greater_or_equal") and lo is not None:
        return p_above(spot, _f(lo), sg, t_y)
    if st in ("less", "less_or_equal") and hi is not None:
        return 1 - p_above(spot, _f(hi), sg, t_y)
    if st == "between" and lo is not None and hi is not None:
        return max(0.0, p_above(spot, _f(lo), sg, t_y) - p_above(spot, _f(hi), sg, t_y))
    return None


def realized_sigma(closes: list[float]) -> float | None:
    """Годовая волатильность из часовых закрытий."""
    r = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes)) if closes[i - 1] > 0 and closes[i] > 0]
    if len(r) < 48:
        return None
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(24 * 365)


def pick(markets: list[dict], spot: float, sigma_y: float, now: float) -> list[dict]:
    """Лучшая ставка на каждое событие: сторона, цена, модель, перевес."""
    best: dict[str, dict] = {}
    for m in markets:
        if str(m.get("status", "")).lower() not in ("open", "active"):
            continue
        hrs = (ts(m.get("close_time")) - now) / 3600
        if not (T_MIN_H <= hrs <= T_MAX_H):
            continue
        p = model_p(m, spot, sigma_y, now)
        if p is None:
            continue
        for side, ask, pm in (("yes", price(m, "yes_ask"), p), ("no", price(m, "no_ask"), 1 - p)):
            if ask is None or not (PX_MIN <= ask <= PX_MAX):
                continue
            edge = pm - ask - FEE
            if edge < EDGE_MIN:
                continue
            ev = str(m.get("event_ticker") or m.get("ticker"))
            if ev not in best or edge > best[ev]["edge"]:
                best[ev] = {"ticker": m["ticker"], "event": ev, "side": side, "ask": ask, "p": pm, "edge": edge,
                            "close": ts(m.get("close_time")), "title": str(m.get("title") or "")[:120]}
    return sorted(best.values(), key=lambda x: -x["edge"])


def kelly_qty(bank: float, p: float, ask: float, cap_usd: float) -> int:
    """Четверть Келли для бинарного контракта по цене ask (выигрыш 1−ask, проигрыш ask), не больше cap_usd."""
    cost = ask + FEE
    if cost >= 1 or p <= cost:
        return 0
    f = (p - cost) / (1 - cost) * 0.25
    usd = min(bank * f, cap_usd)
    return max(int(usd // cost), 0)


class EventsDesk:
    def __init__(self, state_dir: Path, kalshi, alpaca, spot_fn, notify=None):
        self.sd = Path(state_dir)
        self.sd.mkdir(parents=True, exist_ok=True)
        self.k, self.a, self.spot_fn = kalshi, alpaca, spot_fn
        self.capital = _f(os.getenv("EVENTS_CAPITAL", "2000"), 2000)
        self.per_trade = _f(os.getenv("EVENTS_PER_TRADE", "0.01"), 0.01)
        self.day_stop = _f(os.getenv("EVENTS_DAY_STOP", "100"), 100)
        self.max_open = _f(os.getenv("EVENTS_MAX_OPEN", "0.5"), 0.5)
        self.series = [x.split(":") for x in os.getenv(
            "EVENTS_SERIES", "KXBTCD:BTC,KXETHD:ETH,KXBTC:BTC,KXETH:ETH").split(",") if ":" in x]
        self.st = {"realized": 0.0, "fees": 0.0, "pos": {}, "paused": "", "day": "", "day_pnl": 0.0, "errors": 0,
                   "last_error": "", "scans": 0, "seen": 0}
        self._load()

    # ---------- состояние ----------
    def _load(self) -> None:
        try:
            self.st.update(json.loads((self.sd / "state.json").read_text()))
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        tmp = self.sd / "state.tmp"
        tmp.write_text(json.dumps(self.st, ensure_ascii=False))
        tmp.replace(self.sd / "state.json")
        (self.sd / "events.json").write_text(json.dumps(self.summary(), ensure_ascii=False))

    def _csv(self, name: str, row: dict) -> None:
        p = self.sd / name
        new = not p.exists()
        with p.open("a", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)

    def open_cost(self) -> float:
        return sum(x["qty"] * (x["px"] + FEE) for x in self.st["pos"].values())

    def equity(self) -> float:
        return self.capital + self.st["realized"]

    # ---------- калибровка ----------
    def calibration(self) -> dict:
        rows = []
        try:
            with (self.sd / "calib.csv").open() as fh:
                rows = [(_f(r["p"]), int(r["won"]), _f(r["px"])) for r in csv.DictReader(fh)]
        except (OSError, KeyError, ValueError):
            rows = []
        n = len(rows)
        if not n:
            return {"n": 0}
        brier = sum((p - y) ** 2 for p, y, _ in rows) / n
        mkt = sum((px - y) ** 2 for _, y, px in rows) / n
        ll = -sum(math.log(min(max(p if y else 1 - p, 1e-6), 1)) for p, y, _ in rows) / n
        return {"n": n, "brier": round(brier, 4), "brier_market": round(mkt, 4), "logloss": round(ll, 4),
                "hit": round(sum(y for _, y, _ in rows) / n, 3), "p_avg": round(sum(p for p, _, _ in rows) / n, 3)}

    # ---------- шаг ----------
    def step(self, now: float | None = None) -> None:
        now = now or time.time()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if self.st["day"] != day:
            self.st.update(day=day, day_pnl=0.0)
        self.settle(now)
        self.manage(now)
        if not self.st["paused"] and self.equity() <= self.capital * 0.8:
            self.st["paused"] = f"капсула −20% (${self.equity() - self.capital:+,.0f})"
        cal = self.calibration()
        if not self.st["paused"] and cal.get("n", 0) >= 30 and cal["brier"] > cal["brier_market"] + 0.02:
            self.st["paused"] = f"модель хуже рынка: Brier {cal['brier']} против {cal['brier_market']} на {cal['n']}"
        if not self.st["paused"] and self.st["day_pnl"] > -self.day_stop:
            self.enter(now)
        self.st["scans"] += 1
        self.save()

    def _spot_sigma(self, coin: str) -> tuple[float, float] | None:
        try:
            closes = self.spot_fn(coin)
        except Exception as e:  # noqa: BLE001
            self._err(f"цены {coin}: {e}")
            return None
        sg = realized_sigma(closes) if closes else None
        return (closes[-1], sg) if sg else None

    def _err(self, msg: str) -> None:
        self.st["errors"] += 1
        self.st["last_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {msg}"[:300]

    def enter(self, now: float) -> None:
        bank = self.equity()
        room = bank * self.max_open - self.open_cost()
        held_ev = {x["event"] for x in self.st["pos"].values()}
        for series, coin in self.series:
            ss = self._spot_sigma(coin)
            if not ss:
                continue
            try:
                mk = self.k.markets(series)
            except Exception as e:  # noqa: BLE001
                self._err(f"Kalshi {series}: {e}")
                continue
            self.st["seen"] += len(mk)
            n_coin = sum(1 for x in self.st["pos"].values() if x["coin"] == coin)
            for c in pick(mk, ss[0], ss[1], now):
                if n_coin >= 3 or room <= 0:
                    break
                if c["event"] in held_ev:
                    continue
                q = kelly_qty(bank, c["p"], c["ask"], min(bank * self.per_trade, room))
                if q < 1:
                    continue
                try:
                    lst = self.a.listed(c["event"])
                    if lst and c["ticker"] not in lst:
                        continue                            # у Alpaca нет этого контракта
                    done, px = self.a.order(c["ticker"], c["side"], "buy", q, c["ask"])
                except Exception as e:  # noqa: BLE001
                    self._err(f"заявка {c['ticker']}: {e}")
                    continue
                if done < 1:
                    continue
                px = px or c["ask"]
                self.st["pos"][c["ticker"]] = {"event": c["event"], "coin": coin, "side": c["side"], "qty": done,
                                               "px": px, "p": c["p"], "t": now, "close": c["close"], "title": c["title"]}
                self.st["fees"] += done * FEE
                held_ev.add(c["event"])
                n_coin += 1
                room -= done * (px + FEE)
                self._csv("trades.csv", {"time": int(now), "ticker": c["ticker"], "side": c["side"], "action": "buy",
                                         "qty": done, "px": round(px, 2), "p_model": round(c["p"], 3),
                                         "edge": round(c["edge"], 3), "pnl": "", "why": c["title"]})

    def manage(self, now: float) -> None:
        """Ранний выход: рынок переплачивает или модель ушла против нас."""
        for tk, x in list(self.st["pos"].items()):
            if x["close"] - now < 600:
                continue                                  # перед исходом не дёргаем — ждём расчёта
            try:
                m = self.k.market(tk)
            except Exception as e:  # noqa: BLE001
                self._err(f"Kalshi {tk}: {e}")
                continue
            bid = price(m, f"{x['side']}_bid")
            ss = self._spot_sigma(x["coin"])
            if bid is None or not ss:
                continue
            p = model_p(m, ss[0], ss[1], now)
            if p is None:
                continue
            pm = p if x["side"] == "yes" else 1 - p
            why = ("рынок переплачивает" if bid >= pm + TP_EDGE else
                   "модельный стоп" if pm <= x["p"] - MODEL_STOP else "")
            if not why or bid < 0.01:
                continue
            try:
                done, px = self.a.order(tk, x["side"], "sell", x["qty"], bid)
            except Exception as e:  # noqa: BLE001
                self._err(f"продажа {tk}: {e}")
                continue
            if done >= 1:
                self._close(tk, done, px or bid, now, why, pm)

    def settle(self, now: float) -> None:
        """Исход рынка: $1 за угаданный контракт, 0 — за неугаданный (расчёт не сделка, комиссии нет)."""
        for tk, x in list(self.st["pos"].items()):
            if now < x["close"]:
                continue
            try:
                m = self.k.market(tk)
            except Exception as e:  # noqa: BLE001
                self._err(f"исход {tk}: {e}")
                continue
            res = str(m.get("result") or "").lower()
            if res not in ("yes", "no"):
                continue
            won = res == x["side"]
            self._close(tk, x["qty"], 1.0 if won else 0.0, now, "исход: " + ("угадали" if won else "не угадали"),
                        None, settled=True, won=won)

    def _close(self, tk: str, qty: int, px: float, now: float, why: str, p_now, settled: bool = False,
               won: bool | None = None) -> None:
        x = self.st["pos"][tk]
        fee = 0.0 if settled else qty * FEE
        pnl = qty * (px - x["px"]) - qty * FEE - fee          # комиссия входа (учтена в fees при покупке) и выхода
        self.st["fees"] += fee
        self.st["realized"] += pnl
        self.st["day_pnl"] += pnl
        x["qty"] -= qty
        if x["qty"] <= 0:
            del self.st["pos"][tk]
        self._csv("trades.csv", {"time": int(now), "ticker": tk, "side": x["side"], "action": "settle" if settled else "sell",
                                 "qty": qty, "px": round(px, 2), "p_model": round(p_now, 3) if p_now is not None else "",
                                 "edge": "", "pnl": round(pnl, 2), "why": why})
        if settled:
            self._csv("calib.csv", {"time": int(now), "ticker": tk, "p": round(x["p"], 4), "px": round(x["px"], 4),
                                    "won": int(bool(won))})

    # ---------- итог ----------
    def summary(self) -> dict:
        return {"t": int(time.time()), "capital": self.capital, "equity": round(self.equity(), 2),
                "realized": round(self.st["realized"], 2), "fees": round(self.st["fees"], 2),
                "open": len(self.st["pos"]), "open_cost": round(self.open_cost(), 2), "paused": self.st["paused"],
                "day_pnl": round(self.st["day_pnl"], 2), "calibration": self.calibration(),
                "errors": self.st["errors"], "last_error": self.st["last_error"], "scans": self.st["scans"],
                "markets_seen": self.st["seen"]}


def evening_text(state_dir) -> str:
    """Строка для вечернего разбора (читает только файл — службу не трогает)."""
    try:
        d = json.loads((Path(state_dir) / "events" / "events.json").read_text())
    except (OSError, ValueError):
        return ""
    c = d.get("calibration") or {}
    cal = (f", калибровка на {c['n']}: Brier {c['brier']} (рынок {c['brier_market']}), попадание {c['hit']:.0%}"
           if c.get("n") else ", исходов ещё нет")
    return (f"🎲 Капсула событий (Kalshi на бумаге Alpaca): ${d.get('equity', 0):,.0f} из ${d.get('capital', 0):,.0f} "
            f"({d.get('realized', 0):+,.2f}$, комиссии {d.get('fees', 0):.2f}$), открыто {d.get('open', 0)} на "
            f"${d.get('open_cost', 0):,.0f}{cal}" + (f". ПАУЗА: {d['paused']}" if d.get("paused") else ""))
