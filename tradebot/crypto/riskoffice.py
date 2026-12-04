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
Тренировка (просьба Станислава 29.11: «риск-офис надо тренировать»): каждая тревога пишется в risk_alerts.csv,
через сутки дописывается, что стало со счётом; track_record сравнивает это с обычными сутками. Когда тревог
наберётся 20+ и после них счёт заметно хуже обычного — это довод дать риск-офису право урезать входы (сначала арена).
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
    beta_usd = sum((q * prices[c]) * betas.get(c, 1.0) for _b, c, q, _a in pos if prices.get(c))
    return {"book": book, "equity": round(eq, 2), "long_usd": round(long_usd, 2), "short_usd": round(short_usd, 2),
            "net_pct": round((long_usd - short_usd) / eq, 4), "gross_x": round((long_usd + short_usd) / eq, 3),
            "n_long": n_long, "n_short": n_short, "stress_down_pct": round(down / eq, 4),
            "stress_up_pct": round(up / eq, 4), "worst_coin": f"{worst[0]} {worst[1] / eq:+.1%}" if worst[0] else "",
            # 04.12 «одна ставка» (factor.py): какая доля денег в сделках — чистая ставка на BTC
            "beta_share": round(abs(beta_usd) / (long_usd + short_usd), 3) if long_usd + short_usd else 0.0,
            "beta_usd": round(beta_usd, 2)}


def warnings(s: dict) -> list[str]:
    out = []
    worst = min(s["stress_down_pct"], s["stress_up_pct"])
    if worst <= -DAY_LIMIT:
        side = "вниз" if s["stress_down_pct"] <= s["stress_up_pct"] else "вверх"
        out.append(f"{s['book']}: если BTC за час уйдёт на {SHOCK:.0%} {side}, счёт потеряет {-worst:.1%} — "
                   f"больше дневного лимита {DAY_LIMIT:.0%}")
    from .factor import ONE_BET_SHARE, ONE_BET_MIN_GROSS
    if s.get("book") == "основной" and s.get("gross_x", 0) >= ONE_BET_MIN_GROSS and s.get("beta_share", 0) >= ONE_BET_SHARE:
        out.append(f"{s['book']}: одна ставка — {s['beta_share']:.0%} денег в сделках держится на одном движении BTC "
                   f"(бета ${s['beta_usd']:+,.0f}); нужны вторые ноги нейтральных книг, а не новые шорты")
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
        self.scen: dict = {}                           # книга → сценарии (scenarios.book_report)
        self.situation = ""                            # подсказка книги ситуаций (situations.advice)
        self.stops: dict = {}                          # 04.12 ширина стопов и издержки в риске (stopcheck.py)

    def tick(self, books: list[tuple], now: float, every: float = 3600) -> str | None:
        """books: [(движок, "основной"), (арена, "арена")]. Раз в час: журнал, тревога при новом предупреждении."""
        if now - self.last < every:
            return None
        self.last = now
        self.snaps = [snapshot(e, name) for e, name in books if e is not None]
        self._scenarios(books)
        self._stops(books)
        self._log(now)
        self._train(now)
        cur = {re.sub(r"[\d.,%+−-]+", "N", x) for s in self.snaps for x in warnings(s)}   # без чисел: та же беда не новая
        cur |= {re.sub(r"[\d.,%+−-]+", "N", x) for x in self.scen_warnings()}
        new = cur - self.open
        self.open = cur
        if not new:
            return None
        return text(self.snaps) + self.scen_text()

    def _scenarios(self, books) -> None:
        """Второе направление риск-офиса (1.12): сценарии на сутки по каждой книге, файл scenarios.json."""
        from . import scenarios
        out = {}
        for e, name in books:
            if e is None:
                continue
            try:
                with e.lock:
                    rep = scenarios.book_report(e, name)
            except Exception as ex:  # noqa: BLE001 — сценарии не должны ломать риск-офис
                print(f"scenarios {name} error: {type(ex).__name__}: {ex}", flush=True)
                rep = None
            if rep:
                out[name] = rep
        self.scen = out
        for e, name in books:                          # книга ситуаций: какая ситуация сейчас, живые случаи — в книгу
            if e is None or name != "основной":
                continue
            try:
                from . import situations
                with e.lock:
                    kind = situations.note_live(self.state_dir, e.hist, e.now or 0)
                book = situations.load(self.state_dir)
                self.situation = situations.advice(book, kind)
                out.setdefault(name, {})["situation"] = {"kind": kind, "text": self.situation}
            except Exception as ex:  # noqa: BLE001
                print(f"situations error: {type(ex).__name__}: {ex}", flush=True)
        try:
            import json
            (self.state_dir / "scenarios.json").write_text(json.dumps(out, ensure_ascii=False, default=float))
        except OSError:
            pass

    def _stops(self, books) -> None:
        """04.12 (Станислав: «этим должен был заниматься отдел рисков»): ширина стопов основного в суточных размахах
        монеты, доля издержек в риске, стопы выбитые шумом. Файл stopcheck.json — мозгу и отделу обучения.
        Без тревог и вызовов (Станислав 04.12, «дебюрократизация»: журналы — фоновые данные, а не волокита)."""
        from . import stopcheck
        for e, name in books:
            if e is None or name != "основной":
                continue
            try:
                with e.lock:
                    self.stops = stopcheck.report(e, self.state_dir)
            except Exception as ex:  # noqa: BLE001 — мерка не должна ломать риск-офис
                print(f"stopcheck error: {type(ex).__name__}: {ex}", flush=True)
                self.stops = {}
            try:
                import json
                (self.state_dir / "stopcheck.json").write_text(
                    json.dumps({**self.stops, "warnings": self.stop_warnings()}, ensure_ascii=False, default=float))
            except OSError:
                pass

    def stop_warnings(self) -> list[str]:
        from . import stopcheck
        return stopcheck.warnings(self.stops) if self.stops else []

    def scen_warnings(self) -> list[str]:
        out = []
        for name, rep in self.scen.items():
            p = rep.get("portfolio") or {}
            if not p.get("n"):
                continue
            if p.get("one_bet"):
                out.append(f"{name}: все позиции — одна ставка на BTC (сценарии, связь {p['corr_btc']:+.2f})")
            if p.get("worst", 0) < -0.05:
                out.append(f"{name}: худшие 5% сценариев на сутки {p['worst']:+.1%} счёта — дороже 5%")
        return out

    def scen_text(self) -> str:
        from . import scenarios
        if not self.scen and not self.stops:
            return ""
        parts = [scenarios.text(self.scen["основной"])] if "основной" in self.scen else []
        for name, rep in self.scen.items():
            if name != "основной":
                p = rep.get("portfolio") or {}
                if p.get("n"):
                    parts.append(f"🎲 {name}: худшие 5% путей за сутки {p['worst']:+.2%}, потерять больше 2% — {p['p_loss2']:.0%}")
        if self.situation:
            parts.append(self.situation)
        if self.stops:
            from . import stopcheck
            b = stopcheck.brief(self.stops)
            if b:
                parts.append(b)
        return "\n" + "\n".join(parts) if parts else ""

    def status(self) -> str:
        base = (text(self.snaps) + self.scen_text()) if self.snaps else "🛡 Риск-офис: первый снимок будет в течение часа."
        tr = track_record(self.state_dir)
        if tr:
            base += "\nПроверка своих тревог задним числом: " + "; ".join(
                f"{b}: {d['n']} тревог, через сутки счёт {d['after_alert']:+.2%} против {d['normal']:+.2%} обычно"
                for b, d in tr.items())
        return base

    def _train(self, now: float) -> None:
        """Тренировка риск-офиса: каждую тревогу записываем, через 24 ч дописываем, что стало со счётом.
        Так копится доказательство, полезны ли тревоги, — права урезать входы дадим только по нему."""
        p = self.state_dir / "risk_alerts.csv"
        try:
            rows = list(csv.DictReader(p.open(newline=""))) if p.exists() else []
            eq_now = {s["book"]: s["equity"] for s in self.snaps}
            t = datetime.fromtimestamp(now, timezone.utc)
            for r in rows:
                if not r.get("eq_24h") and r["book"] in eq_now:
                    if (t - datetime.fromisoformat(r["time_utc"])).total_seconds() >= 24 * 3600:
                        r["eq_24h"] = f"{eq_now[r['book']]:.2f}"
                        r["change"] = f"{eq_now[r['book']] / float(r['equity']) - 1:.5f}"
            seen = {(r["book"], re.sub(r"[\d.,%+−-]+", "N", r["warning"])) for r in rows if not r.get("eq_24h")}
            for snap in self.snaps:
                for w in warnings(snap):
                    if (snap["book"], re.sub(r"[\d.,%+−-]+", "N", w)) not in seen:
                        rows.append({"time_utc": t.isoformat(timespec="seconds"), "book": snap["book"],
                                     "equity": f"{snap['equity']:.2f}", "warning": w, "eq_24h": "", "change": ""})
            with p.open("w", newline="") as fh:
                wr = csv.DictWriter(fh, fieldnames=["time_utc", "book", "equity", "warning", "eq_24h", "change"])
                wr.writeheader()
                wr.writerows(rows[-5000:])
        except (OSError, ValueError, KeyError) as e:
            print(f"risk_alerts failed: {type(e).__name__}: {e}", flush=True)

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


def track_record(state_dir: Path) -> dict:
    """Что было со счётом за сутки после тревог против обычных суток (по risk.csv). Пусто, пока проверенных тревог нет."""
    try:
        alerts = [r for r in csv.DictReader((Path(state_dir) / "risk_alerts.csv").open(newline="")) if r.get("change")]
        snaps = list(csv.DictReader((Path(state_dir) / "risk.csv").open(newline="")))
    except OSError:
        return {}
    out = {}
    for book in sorted({r["book"] for r in alerts}):
        a = [float(r["change"]) for r in alerts if r["book"] == book]
        eq = [float(r["equity"]) for r in snaps if r["book"] == book]
        normal = [eq[i + 24] / eq[i] - 1 for i in range(0, len(eq) - 24, 24) if eq[i] > 0]
        out[book] = {"n": len(a), "after_alert": round(sum(a) / len(a), 5),
                     "normal": round(sum(normal) / len(normal), 5) if normal else 0.0}
    return out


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
    for b, tr in track_record(state_dir).items():
        out.setdefault(b, {})["проверка тревог"] = tr
    return out
