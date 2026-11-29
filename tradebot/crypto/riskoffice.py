"""Риск-офис: взгляд на весь портфель сразу (отдел из «Целевой структуры модели», 29.11.2026).

Быстрый мозг проверяет каждую заявку по отдельности; риск-офис раз в час смотрит, что получилось вместе:
  * сколько денег в лонгах и шортах, чистый перекос и общее плечо (в долях капитала);
  * сколько позиций в одну сторону сразу (боты пробоя любят шортить все монеты разом и вместе ловить стоп);
  * бета каждой монеты к BTC по часовым свечам за 30 дней и стресс-тест: что будет со счётом, если BTC
    за час уйдёт на 10% вниз или вверх (монеты двигаются на свою бету);
  * сравнение стресса с дневным лимитом −3%: если одно такое движение съест больше лимита — тревога.
Пока это только отчёт и тревога: на истории урезание входов по перекосу ухудшило арену (+0.5% против +2.4%/мес,
29.11), поэтому права урезать входы риск-офис получит только после проверки на истории (арена) и «да» (основной).
Журнал: <state_dir>/risk.csv (строка в час), в brain.db таблица risk, доклад совету и /risk.
"""
from __future__ import annotations

import csv
import math
import re
from datetime import datetime, timezone
from pathlib import Path

HEADER = ["time_utc", "book", "equity", "long_usd", "short_usd", "net_pct", "gross_x", "n_long", "n_short",
          "stress_down_pct", "stress_up_pct", "worst_coin"]
SHOCK = 0.10           # BTC ±10% за час
BETA_H = 30 * 24
DAY_LIMIT = 0.03       # дневной стоп всего бота
SAME_SIDE_WARN = {"основной": 6, "арена": 20}   # столько позиций в одну сторону — повод сказать (на арене 25 ботов)


def beta(coin_bars: list, btc_bars: list, hours: int = BETA_H) -> float:
    if coin_bars is btc_bars:
        return 1.0
    a = {b.t: b.close for b in coin_bars[-hours - 1:]}
    b = {x.t: x.close for x in btc_bars[-hours - 1:]}
    ts = sorted(set(a) & set(b))
    rc, rb = [], []
    for t0, t1 in zip(ts, ts[1:]):
        if t1 - t0 == 3600 and a[t0] > 0 and b[t0] > 0:
            rc.append(a[t1] / a[t0] - 1)
            rb.append(b[t1] / b[t0] - 1)
    if len(rb) < 48:
        return 1.0
    mc, mb = sum(rc) / len(rc), sum(rb) / len(rb)
    var = sum((x - mb) ** 2 for x in rb)
    if var <= 0:
        return 1.0
    cov = sum((x - mb) * (y - mc) for x, y in zip(rb, rc))
    bt = cov / var
    return round(bt, 2) if math.isfinite(bt) else 1.0


def snapshot(eng, book: str) -> dict:
    """Снимок портфеля движка (под его замком)."""
    with eng.lock:
        prices = dict(eng.prices)
        hist = {c: list(v) for c, v in eng.hist.items()}
        pos = [(b, c, p.qty, p.avg) for b, s in eng.account.sleeves.items() for c, p in s.positions.items() if p.qty]
        eq = eng.account.equity(prices)
    btc = hist.get("BTC", [])
    betas: dict[str, float] = {}
    long_usd = short_usd = down = up = 0.0
    n_long = n_short = 0
    by_coin: dict[str, float] = {}
    for _b, c, q, _avg in pos:
        px = prices.get(c)
        if not px:
            continue
        usd = q * px
        if c not in betas:
            betas[c] = beta(hist.get(c, []), btc) if btc else 1.0
        if q > 0:
            long_usd += usd
            n_long += 1
        else:
            short_usd += -usd
            n_short += 1
        down += usd * betas[c] * -SHOCK
        up += usd * betas[c] * SHOCK
        by_coin[c] = by_coin.get(c, 0.0) + usd * betas[c] * -SHOCK
    worst = min(by_coin.items(), key=lambda kv: kv[1], default=("", 0.0))
    eq = eq or 1.0
    return {"book": book, "equity": round(eq, 2), "long_usd": round(long_usd, 2), "short_usd": round(short_usd, 2),
            "net_pct": round((long_usd - short_usd) / eq, 4), "gross_x": round((long_usd + short_usd) / eq, 3),
            "n_long": n_long, "n_short": n_short, "stress_down_pct": round(down / eq, 4),
            "stress_up_pct": round(up / eq, 4), "worst_coin": f"{worst[0]} {worst[1] / eq:+.1%}" if worst[0] else ""}


def warnings(s: dict) -> list[str]:
    out = []
    worst = min(s["stress_down_pct"], s["stress_up_pct"])
    if worst <= -DAY_LIMIT:
        side = "вниз" if s["stress_down_pct"] <= s["stress_up_pct"] else "вверх"
        out.append(f"{s['book']}: если BTC за час уйдёт на {SHOCK:.0%} {side}, счёт потеряет {-worst:.1%} — "
                   f"больше дневного лимита {DAY_LIMIT:.0%}")
    if max(s["n_long"], s["n_short"]) >= SAME_SIDE_WARN.get(s["book"], 6):
        side, n = ("лонгов", s["n_long"]) if s["n_long"] >= s["n_short"] else ("шортов", s["n_short"])
        out.append(f"{s['book']}: {n} {side} одновременно — позиции ведут себя как одна большая ставка")
    return out


def text(snaps: list[dict]) -> str:
    lines = ["🛡 Риск-офис: весь портфель"]
    for s in snaps:
        lines.append(f"{s['book']}: капитал ${s['equity']:,.0f}; лонги ${s['long_usd']:,.0f} ({s['n_long']}), "
                     f"шорты ${s['short_usd']:,.0f} ({s['n_short']}); перекос {s['net_pct']:+.0%}, плечо {s['gross_x']:.2f}x\n"
                     f"   BTC −{SHOCK:.0%} за час → {s['stress_down_pct']:+.1%} счёта, BTC +{SHOCK:.0%} → "
                     f"{s['stress_up_pct']:+.1%}" + (f"; больше всего теряет {s['worst_coin']}" if s["worst_coin"] else ""))
    w = [x for s in snaps for x in warnings(s)]
    lines += [f"⚠️ {x}" for x in w] or ["Предупреждений нет."]
    return "\n".join(lines)


class RiskOffice:
    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self.open: set[str] = set()
        self.last = 0.0
        self.snaps: list[dict] = []

    def tick(self, books: list[tuple], now: float, every: float = 3600) -> str | None:
        """books: [(движок, "основной"), (арена, "арена")]. Раз в час: журнал, тревога при новом предупреждении."""
        if now - self.last < every:
            return None
        self.last = now
        self.snaps = [snapshot(e, name) for e, name in books if e is not None]
        self._log(now)
        cur = {re.sub(r"[\d.,%+−-]+", "N", x) for s in self.snaps for x in warnings(s)}   # без чисел: та же беда не новая
        new = cur - self.open
        self.open = cur
        if not new:
            return None
        return text(self.snaps)

    def status(self) -> str:
        return text(self.snaps) if self.snaps else "🛡 Риск-офис: первый снимок будет в течение часа."

    def _log(self, now: float) -> None:
        try:
            p = self.state_dir / "risk.csv"
            new = not p.exists()
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(HEADER)
                t = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
                for s in self.snaps:
                    w.writerow([t] + [s[k] for k in HEADER[1:]])
        except OSError as e:
            print(f"risk.csv write failed: {e}", flush=True)


def council_report(state_dir: Path, hours: int = 24) -> dict:
    """Доклад совету: худший стресс и максимум позиций в одну сторону за сутки по каждому счёту."""
    try:
        with (Path(state_dir) / "risk.csv").open(newline="") as fh:
            rows = list(csv.DictReader(fh))[-hours * 2:]
    except OSError:
        return {}
    out: dict[str, dict] = {}
    for r in rows:
        d = out.setdefault(r["book"], {"worst_stress": 0.0, "max_same_side": 0, "max_gross_x": 0.0, "hours": 0})
        d["hours"] += 1
        d["worst_stress"] = min(d["worst_stress"], float(r["stress_down_pct"]), float(r["stress_up_pct"]))
        d["max_same_side"] = max(d["max_same_side"], int(r["n_long"]), int(r["n_short"]))
        d["max_gross_x"] = max(d["max_gross_x"], float(r["gross_x"]))
    return out
