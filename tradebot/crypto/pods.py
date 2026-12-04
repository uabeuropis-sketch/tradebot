"""Многостратегийная платформа «как у Millennium» (01.12.2026, решение Станислава в чате).

Станислав, 01.12: «под каждое движение рынка, под каждую ситуацию у нас есть своя стратегия, свой пул ботов… мозг всё
видит и включает нужные стратегии. Выстрои систему, как у крупных фондов».

Как устроены мульти-менеджеры (Millennium, Citadel, Balyasny): капитал разбит на «капсулы» (pods) — независимые
команды-стратегии. Над ними — распределитель капитала и риск-офис. Капсула получает деньги по живому результату,
у каждой жёсткий стоп: −5% от своего пика — капитал вдвое, −7,5% — капсула выключена. Связь капсул между собой
контролирует центр. Bridgewater добавляет «книгу режимов»: на каждое состояние рынка заранее известно, что держать.

У нас (этот модуль):
  * КАПСУЛЫ — боты арены (у каждого свои $10 000 бумаги и контрольная копия);
  * КНИГА РЕЖИМОВ (BOOK) — на каждый режим рынка заранее известный набор капсул и их роль;
  * МОЗГ ПЛАТФОРМЫ — свой отдел режима (тот же RegimeDesk, что у основного счёта: 4 голоса, 24 ч подтверждения)
    раз в час определяет режим и включает капсулы из книги;
  * РАСПРЕДЕЛИТЕЛЬ — веса включённых капсул по живым результатам (allocator.allocate: сжатый Шарп / волатильность,
    5–35%, поправка на результат капсулы именно в этом режиме), а пока данных мало — поровну;
  * СТОП КАПСУЛЫ — −5% от пика капсулы → вес вдвое, −7,5% → выключена, пока двойник не вернётся в плюс (потолок 7 дней, 04.12);
  * СЧЁТ ПЛАТФОРМЫ — виртуальный: каждый час результат = Σ вес × доходность капсулы за час. Это честная тень:
    деньги основного счёта не двигаются (Р-7 до 8.12), а через неделю видно, лучше ли платформа, чем v2 и чем
    «все капсулы поровну».
Файлы: <arena>/pods.json (состояние), <arena>/pods.csv (строка в час), /platform в Telegram.
"""
from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from . import allocator
from .regime_desk import NAMES, RegimeDesk

# Книга режимов: режим → капсулы (имена ботов арены) и зачем они там. Первая версия — по устройству стратегий;
# дальше её правят живые цифры (капсула, которая в этом режиме теряет, получает ×0.5 у распределителя, а
# устойчиво сломавшаяся выключается стопом капсулы и лестницей allocator).
BOOK: dict[int, list[tuple[str, str]]] = {
    1: [("grid_long", "сетка только в лонг: покупает откаты роста"),
        ("orig_trend", "тренд EMA 20/50: едет по движению"),
        ("orig_breakout", "медленный пробой: новые максимумы"),
        ("pyramid120", "пирамида: добор по ходу тренда"),
        ("fastbo", "быстрый пробой"),
        ("dca", "лесенка: откаты внутри роста"),
        ("ahl_trend", "медленный тренд с размером от волатильности (Man AHL)"),
        ("relval", "сильные против слабых без ставки на рынок (D. E. Shaw)"),
        ("pairs", "рыночно-нейтральная книга: сильные в лонг, слабые в шорт (AQR)"),
        ("rotation", "недельная ротация по силе (только в росте)"),
        ("scalp", "скальпинг 5 мин по ходу рынка"),
        ("carry", "арбитраж фандинга: без ставки на цену"),
        ("basis", "базис срочных фьючерсов: без ставки на цену")],
    -1: [("grid_short", "сетка только в шорт: продаёт отскоки падения"),
         ("orig_trend", "тренд EMA 20/50: едет по движению"),
         ("orig_breakout", "медленный пробой: новые минимумы"),
         ("fastbo_btcdown", "быстрый пробой вниз за BTC"),
         ("ahl_trend", "медленный тренд с размером от волатильности (Man AHL)"),
          ("relval", "сильные против слабых без ставки на рынок (D. E. Shaw)"),
         ("pairs", "рыночно-нейтральная книга: сильные в лонг, слабые в шорт (AQR)"),
         ("scalp", "скальпинг 5 мин по ходу рынка"),
         ("carry", "арбитраж фандинга: без ставки на цену"),
         ("basis", "базис срочных фьючерсов: без ставки на цену")],
    0: [("orig_grid", "сетка в обе стороны: зарабатывает на колебаниях"),
        ("grid1", "частая сетка 1%"),
        ("orig_ladder", "лесенка: возврат к среднему"),
        ("dca24", "лесенка с паузой сутки"),
        ("flush3", "выкуп пролива"),
        ("flush_trail", "выкуп пролива с подтягивающимся стопом"),
        ("relval", "сильные против слабых без ставки на рынок (D. E. Shaw)"),
        ("pairs_rev", "рыночно-нейтральная книга на возврат к среднему (AQR)"),
        ("scalp", "скальпинг 5 мин от краёв диапазона"),
        ("carry", "арбитраж фандинга: без ставки на цену"),
        ("basis", "базис срочных фьючерсов: без ставки на цену")],
}
SHOCK_MULT = 0.5           # шок (резкий ход BTC): все веса вдвое — капитал частично в кэше
POD_HALF, POD_STOP, POD_COOL_D = -0.05, -0.075, 7
MIN_DAYS_FOR_ALLOC = 3
LEV_PROVEN = 1.5          # капсула прошла лестницу до «полной» (60 сделок, 28 дней, t ≥ 2) — плечо ×1,5
DUP_CORR = 0.8            # капсулы с дневной связью ≥ 0,8 — одна ставка дважды: слабейшей вес вдвое


def _now_iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


class Platform:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.desk = RegimeDesk()
        self.nav = 1.0              # счёт платформы (виртуальный, от 1.0)
        self.nav_eq = 1.0           # для сравнения: все капсулы книги поровну, без распределителя и стопов
        self.last_eq: dict = {}     # капсула → equity в прошлый час
        self.peak: dict = {}        # капсула → пик equity (стоп капсулы)
        self.cool: dict = {}        # капсула → до какого времени выключена (потолок; раньше — когда снова в плюсе)
        self.cool_eq: dict = {}     # капсула → её капитал в момент стопа (04.12: «двойник снова в плюсе» — возврат)
        self.weights: dict = {}
        self.daily: dict = defaultdict(dict)        # капсула → {день: доходность}
        self.by_regime: dict = defaultdict(lambda: defaultdict(list))   # капсула → режим → [часовые доходности]
        self.t = 0
        self.load()

    # ---------- состояние ----------
    def load(self) -> None:
        p = self.folder / "pods.json"
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            return
        self.desk.load(d.get("desk"))
        self.nav, self.nav_eq = d.get("nav", 1.0), d.get("nav_eq", 1.0)
        self.last_eq, self.peak, self.cool = d.get("last_eq", {}), d.get("peak", {}), d.get("cool", {})
        self.cool_eq = d.get("cool_eq", {})
        self.weights, self.t = d.get("weights", {}), d.get("t", 0)
        for k, v in (d.get("daily") or {}).items():
            self.daily[k] = dict(v)
        for k, v in (d.get("by_regime") or {}).items():
            for r, xs in v.items():
                self.by_regime[k][r] = list(xs)[-24 * 60:]

    def save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        d = {"desk": self.desk.to_dict(), "nav": self.nav, "nav_eq": self.nav_eq, "last_eq": self.last_eq,
             "peak": self.peak, "cool": self.cool, "cool_eq": self.cool_eq, "weights": self.weights, "t": self.t,
             "daily": {k: dict(list(v.items())[-90:]) for k, v in self.daily.items()},
             "by_regime": {k: {r: xs[-24 * 60:] for r, xs in v.items()} for k, v in self.by_regime.items()}}
        (self.folder / "pods.json").write_text(json.dumps(d, ensure_ascii=False))

    # ---------- один час ----------
    def pods_for(self, regime: int, available: set) -> list[str]:
        return [n for n, _ in BOOK.get(regime, []) if n in available]

    def pod_stats(self, name: str, last_day: str) -> dict:
        dm = {d: r * allocator.CAPITAL for d, r in self.daily.get(name, {}).items()}
        return allocator.stats(dm, [], last_day) if dm else {"days": 0}

    def duplicates(self, pods: list) -> list[str]:
        """Конфликт капсул «одна идея дважды» (например, relval и pairs — обе на силе монет за неделю): если дневные
        итоги двух включённых капсул связаны на ≥ DUP_CORR за ≥ 5 общих дней, у той, что слабее по сумме, вес вдвое."""
        out = set()
        for i, a in enumerate(pods):
            for b in pods[i + 1:]:
                da, db = self.daily.get(a, {}), self.daily.get(b, {})
                days = sorted(set(da) & set(db))
                r = allocator.corr([da[d] for d in days], [db[d] for d in days])
                if r is not None and r >= DUP_CORR:
                    out.add(a if sum(da.values()) < sum(db.values()) else b)
        return sorted(out)

    def tick(self, now: float, hist: dict, coins: list, equity: dict, paused: set = frozenset(),
             trades: dict | None = None) -> list[str]:
        """now — время (сек), hist — часовые свечи монет, equity — {капсула: equity сейчас}. Возвращает события."""
        events = []
        if now - self.t < 3600 - 60:
            return events
        self.t = now
        regime_before = self.desk.state
        fresh = self.desk.t is None
        changed = self.desk.update(hist, coins)
        if fresh and self.desk.t is not None:
            d = self.desk
            d.state = 1 if d.score >= d.up_th else (-1 if d.score <= -d.up_th else 0)
            changed = True
        reg = self.desk.state
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        # 1) доходности капсул за прошедший час и счёт платформы по ВЧЕРАШНИМ (уже действовавшим) весам
        rets = {}
        for n, eq in equity.items():
            prev = self.last_eq.get(n)
            if prev and prev > 0:
                rets[n] = eq / prev - 1
                self.daily[n][day] = (1 + self.daily[n].get(day, 0.0)) * (1 + rets[n]) - 1
                self.by_regime[n][str(regime_before)].append(rets[n])
            self.last_eq[n] = eq
            self.peak[n] = max(self.peak.get(n, eq), eq)
        if self.weights:
            self.nav *= 1 + sum(w * rets.get(n, 0.0) for n, w in self.weights.items())
            book = [n for n in self.pods_for(regime_before, set(rets))]
            if book:
                self.nav_eq *= 1 + sum(rets[n] for n in book) / len(book)
        # 04.12 Станислав («да» на замену пауз условиями): капсула, выключенная стопом −7,5%, торгует дальше двойником
        # на арене; как только её капитал снова выше, чем в момент стопа (двойник в плюсе), она возвращается на
        # платформу с новым пиком. 7 дней — только потолок, а не обязательная отсидка.
        for n, t in list(self.cool.items()):
            e0 = self.cool_eq.get(n)
            if t > now and e0 and n in equity and equity[n] > e0:
                self.cool[n] = now
                self.peak[n] = equity[n]
                self.cool_eq.pop(n, None)
                events.append(f"🧩 Платформа: капсула «{n}» снова в плюсе после стопа — вернулась на платформу")
        # 2) мозг платформы: режим → капсулы из книги, минус выключенные стопом и на паузе
        avail = {n for n in equity if n not in paused and self.cool.get(n, 0) <= now}
        pods = self.pods_for(reg, avail)
        cut = {}
        for n in pods:
            dd = equity[n] / self.peak[n] - 1 if self.peak.get(n) else 0.0
            if dd <= POD_STOP:
                self.cool[n] = now + POD_COOL_D * 86400
                self.cool_eq[n] = equity[n]
                events.append(f"🧩 Платформа: капсула «{n}» −{abs(dd):.1%} от своего пика — выключена на {POD_COOL_D} дней")
            elif dd <= POD_HALF:
                cut[n] = 0.5
        pods = [n for n in pods if self.cool.get(n, 0) <= now]
        # 3) распределитель: по живым результатам и результату в этом режиме, пока мало дней — поровну
        st = {n: self.pod_stats(n, day) for n in pods}
        for n in pods:
            st[n]["trades"] = (trades or {}).get(n, 0)
        enough = [n for n in pods if st[n].get("days", 0) >= MIN_DAYS_FOR_ALLOC]
        rp = {n: {str(reg): {"n": len(self.by_regime[n][str(reg)]) // 24,
                             "mean": (sum(self.by_regime[n][str(reg)]) / len(self.by_regime[n][str(reg)]))
                             if self.by_regime[n][str(reg)] else 0.0}} for n in pods}
        w = allocator.allocate({n: st[n] for n in enough}, rp, str(reg)) if len(enough) >= 2 else {}
        if not w and pods:
            w = {n: 1 / len(pods) for n in pods}
        for n in list(w):                                  # умное плечо: только капсулам на полной ступени лестницы
            if st.get(n, {}).get("days", 0) and allocator.stage(st[n], 2)[0] >= 3:
                cut[n] = cut.get(n, 1.0) * LEV_PROVEN
        for n in self.duplicates(list(w)):
            cut[n] = cut.get(n, 1.0) * 0.5
        w = {n: x * cut.get(n, 1.0) * (SHOCK_MULT if self.desk.shock_until > now else 1.0) for n, x in w.items()}
        if changed or set(w) != set(self.weights):
            events.append(f"🧩 Платформа: режим «{NAMES[reg]}» → капсулы: "
                          + (", ".join(f"{n} {x:.0%}" for n, x in sorted(w.items(), key=lambda kv: -kv[1])) or "нет"))
        self.weights = w
        self._log(now, reg)
        self.save()
        return events

    def _log(self, now: float, reg: int) -> None:
        p = self.folder / "pods.csv"
        new = not p.exists()
        with p.open("a", newline="") as f:
            wr = csv.writer(f)
            if new:
                wr.writerow(["time_utc", "regime", "score", "nav", "nav_equal", "weights"])
            wr.writerow([_now_iso(now), NAMES[reg], self.desk.score, round(self.nav, 6), round(self.nav_eq, 6),
                         json.dumps({k: round(v, 3) for k, v in self.weights.items()}, ensure_ascii=False)])

    # ---------- текст ----------
    def text(self) -> str:
        reg = self.desk.state
        lines = ["🧩 Многостратегийная платформа (тень: деньги основного счёта не двигаются до итога v2)",
                 self.desk.text(),
                 f"Счёт платформы {self.nav - 1:+.2%} · все капсулы книги поровну {self.nav_eq - 1:+.2%}",
                 "Включены сейчас:"]
        roles = dict(BOOK.get(reg, []))
        for n, x in sorted(self.weights.items(), key=lambda kv: -kv[1]):
            lines.append(f"  {n} {x:.0%} — {roles.get(n, '')}")
        off = [n for n, t in self.cool.items() if t > self.t]
        if off:
            lines.append("Выключены стопом капсулы: " + ", ".join(off))
        lines.append("Книга режимов: " + "; ".join(f"{NAMES[r]}: {', '.join(n for n, _ in v)}" for r, v in BOOK.items()))
        return "\n".join(lines)


def replay(journal_days: dict, regimes: dict) -> dict:
    """Проверочный расчёт: {капсула: {день: доходность}} + {день: режим} → итог платформы поровну по книге."""
    nav = 1.0
    for day in sorted(regimes):
        pods = [n for n, _ in BOOK.get(regimes[day], []) if day in journal_days.get(n, {})]
        if pods:
            nav *= 1 + sum(journal_days[n][day] for n in pods) / len(pods)
    return {"nav": nav, "ret": nav - 1, "days": len(regimes), "ok": math.isfinite(nav)}
