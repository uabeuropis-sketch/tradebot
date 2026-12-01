"""Тени разворота (01.12.2026, просьба Станислава: «каждый раз, когда рынок меняется, создавай тень»).

Зачем. Сколько ждать, прежде чем реагировать на разворот, и как именно реагировать — главный открытый вопрос модели.
История дала ответ «в среднем» (v2: полный переворот через 24 ч, запрет входов против рынка через 12 ч), но рынок
меняется. Поэтому на каждом живом развороте модель сама ставит эксперимент и копит статистику.

Как.
1. Признаки разворота (каждый час, по закрытым часовым свечам). Направление «против нас» — против чистой позиции
   портфеля (если портфель пустой — против режима отдела режима рынка):
     • BTC: выше (ниже) средней за 72 ч и выше (ниже) цены сутки назад;
     • ширина: ≥ 60% монет так же;
     • рывок BTC: за 4 ч больше 4 средних часовых диапазонов;
     • корзина: средний ход остальных монет за 24 ч больше 2%.
   Совпали хотя бы 2 из 4 — начинается эпизод (не чаще раза в 12 ч в одну сторону).
2. Ветки. Снимок позиций против рынка, и виртуально: держать / урезать вдвое / закрыть / перевернуть, каждая с
   задержкой 0, 2, 4, 6, 12, 24 ч. Итог через 24 и 72 ч в % счёта, с комиссией тейкера и проскальзыванием,
   по фактическим часовым ценам. Стопы ботов не учитываются (одинаково для всех веток).
3. Прогноз «Стрэнджа» (сценарный риск-офис, scenarios.py) записывается ДО итогов: какая реакция лучше на 24 ч
   по 2000 путей. Через 24 ч сверяем с фактически лучшей реакцией без задержки — это его экзамен (табель роста).
4. Подстройка. По закрытым эпизодам (≥ MIN_EPISODES) ищем самую раннюю задержку, на которой «закрыть или урезать»
   в среднем лучше, чем «держать», и выигрывает ≥ 55% раз. Это рекомендация для быстрой ступени v2
   (FAST_GUARD_H, границы 4…24 ч). Движок берёт её сам, если FAST_GUARD_AUTO не off.
Итоги — turn_shadows.json / turn_shadows.csv (в отчётах и brain.db, таблица turn_shadows).
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

REACTIONS = ("держать", "урезать", "закрыть", "перевернуть")
DELAYS = (0, 2, 4, 6, 12, 24)
HORIZONS = (24, 72)
FEE = 0.0005 + 0.0005            # тейкер + проскальзывание за одно действие
COOLDOWN_H = 12
MIN_SIGNALS = 2
MIN_EPISODES = 30
WIN_SHARE = 0.55
AUTO_RANGE = (4, 24)
KEEP = 300


def signals(hist: dict, side: int) -> dict:
    """Признаки движения ПРОТИВ стороны side (+1 портфель в лонге → ищем падение). {признак: bool}."""
    want = -side
    out = {}
    b = hist.get("BTC") or []
    if len(b) < 100:
        return {}
    px, ma, ago = b[-1].close, sum(x.close for x in b[-72:]) / 72, b[-25].close
    btc = 1 if px > ma and px > ago else (-1 if px < ma and px < ago else 0)
    out["BTC повернул"] = btc == want
    n = same = 0
    moves = []
    for c, h in hist.items():
        if len(h) < 100:
            continue
        p, m, a = h[-1].close, sum(x.close for x in h[-72:]) / 72, h[-25].close
        r = 1 if p > m and p > a else (-1 if p < m and p < a else 0)
        n += 1
        same += r == want
        if c != "BTC" and a > 0:
            moves.append(p / a - 1)
    out["ширина рынка"] = bool(n) and same / n >= 0.6
    atr = sum(x.high - x.low for x in b[-24:]) / 24
    out["рывок BTC за 4 ч"] = bool(atr) and (b[-1].close - b[-5].close) * want > 4 * atr
    avg = sum(moves) / len(moves) if moves else 0.0
    out["корзина за сутки"] = avg * want > 0.02
    return out


def _branch(qty: float, path: list[float], d: int, react: str, h: int) -> float | None:
    """Итог ветки в долларах: позиция qty до задержки d, потом реакция; оценка на часе h. path[0] — цена старта."""
    if len(path) <= h or d > h:
        return None
    p0, pd, ph = path[0], path[d], path[h]
    before = qty * (pd - p0)
    fee = abs(qty) * pd * FEE
    if react == "держать":
        return before + qty * (ph - pd)
    if react == "урезать":
        return before + 0.5 * qty * (ph - pd) - 0.5 * fee
    if react == "закрыть":
        return before - fee
    return before - qty * (ph - pd) - 2 * fee          # перевернуть


class TurnShadows:
    def __init__(self, state_dir: Path | None):
        self.path = Path(state_dir) / "turn_shadows.json" if state_dir else None
        self.d = {"episodes": [], "recommend_h": None, "stats": {}}
        if self.path and self.path.exists():
            try:
                self.d.update(json.loads(self.path.read_text()))
            except (OSError, ValueError):
                pass

    # ---------- запуск эпизода ----------
    def tick(self, eng) -> str | None:
        """Раз в час из движка. Возвращает текст события, если начался эпизод или закрылась проверка."""
        hist, prices = eng.hist, eng.prices
        if not prices:
            return None
        now = int(eng.now)
        pos: dict = {}
        for sl in eng.account.sleeves.values():
            for c, p in sl.positions.items():
                if p.qty:
                    pos[c] = pos.get(c, 0.0) + p.qty
        net = sum(q * prices.get(c, 0.0) for c, q in pos.items())
        side = (1 if net > 0 else -1) if abs(net) > 1 else (eng.desk.state if getattr(eng, "desk", None) else 0)
        msgs = []
        done = self._settle(hist, now)
        if done:
            msgs.append(done)
        if side:
            sig = signals(hist, side)
            hit = [k for k, v in sig.items() if v]
            last = max((e["t"] for e in self.d["episodes"] if e["dir"] == -side), default=0)
            if len(hit) >= MIN_SIGNALS and now - last >= COOLDOWN_H * 3600:
                against = {c: q for c, q in pos.items() if (q > 0) == (side > 0) and c in prices}
                eq = eng.account.equity(prices)
                ep = {"t": now, "dir": -side, "signals": hit, "eq": eq,
                      "pos": {c: [q, prices[c]] for c, q in against.items()},
                      "forecast": self._forecast(eng, against, eq), "res": {}, "status": "идёт"}
                self.d["episodes"].append(ep)
                del self.d["episodes"][:-KEEP]
                msgs.append(f"👥 Тень разворота №{len(self.d['episodes'])}: рынок {'вверх' if ep['dir'] > 0 else 'вниз'} "
                            f"({', '.join(hit)}). Запущено {len(REACTIONS) * len(DELAYS)} веток «держать / урезать / "
                            f"закрыть / перевернуть» × задержка {'/'.join(map(str, DELAYS))} ч. Прогноз риск-офиса: "
                            f"{ep['forecast'] or 'нет данных'}. Итог через 24 и 72 ч.")
        self.save()
        return "\n".join(msgs) or None

    def _forecast(self, eng, against: dict, eq: float) -> str | None:
        try:
            from . import scenarios
            sc = scenarios.get(eng)
            if sc is None or not against or eq <= 0:
                return None
            tot = {}
            for c, q in against.items():
                a = scenarios.actions(sc, c, q, eng.prices[c], eq)
                if not a:
                    continue
                for k_sc, k in (("держать", "держать"), ("урезать", "урезать"), ("закрыть", "закрыть"),
                                ("развернуть", "перевернуть")):
                    tot[k] = tot.get(k, 0.0) + a[k_sc]["mean"]
            return max(tot, key=tot.get) if tot else None
        except Exception as e:  # noqa: BLE001 — прогноз не должен мешать торговле
            print(f"turn forecast error: {type(e).__name__}: {e}", flush=True)
            return None

    # ---------- итоги ----------
    def _settle(self, hist: dict, now: int) -> str | None:
        out = []
        for i, ep in enumerate(self.d["episodes"], 1):
            if ep["status"] == "закрыт":
                continue
            for h in HORIZONS:
                if str(h) in ep["res"] or now < ep["t"] + h * 3600:
                    continue
                res = {}
                for c, (q, p0) in ep["pos"].items():
                    bars = [b for b in hist.get(c) or [] if b.t >= ep["t"] - 3600]
                    path = [p0] + [b.close for b in bars[1:]]
                    for r in REACTIONS:
                        for d in DELAYS:
                            v = _branch(q, path, d, r, h)
                            if v is not None:
                                res[f"{r}|{d}"] = res.get(f"{r}|{d}", 0.0) + v
                eq = ep["eq"] or 1.0
                ep["res"][str(h)] = {k: round(v / eq, 5) for k, v in res.items()}
                if h == 24 and res:
                    best0 = max(REACTIONS, key=lambda r: res.get(f"{r}|0", -1e18))
                    ep["best0"] = best0
                    ep["hit"] = ep.get("forecast") == best0 if ep.get("forecast") else None
                    win = max(res, key=res.get)
                    out.append(f"👥 Тень разворота №{i}, итог 24 ч: лучше всего «{win.split('|')[0]}» с задержкой "
                               f"{win.split('|')[1]} ч ({res[win] / eq:+.2%} счёта), «держать» "
                               f"{res.get('держать|0', 0) / eq:+.2%}. Прогноз риск-офиса "
                               f"{'сбылся' if ep['hit'] else ('не сбылся' if ep['hit'] is False else '—')}.")
            if all(str(h) in ep["res"] for h in HORIZONS) or not ep["pos"]:
                ep["status"] = "закрыт"
        self._learn()
        return "\n".join(out) or None

    def _learn(self) -> None:
        """Статистика по закрытым эпизодам и рекомендация для быстрой ступени."""
        eps = [e for e in self.d["episodes"] if (e.get("res") or {}).get("24") and e["pos"]]
        st = {}
        for d in DELAYS:
            adv = []
            for e in eps:
                r = e["res"]["24"]
                if f"держать|{d}" not in r:
                    continue
                best = max(r.get(f"закрыть|{d}", -1), r.get(f"урезать|{d}", -1))
                adv.append(best - r["держать|0"])
            if adv:
                st[str(d)] = {"n": len(adv), "mean": round(sum(adv) / len(adv), 5),
                              "win": round(sum(a > 0 for a in adv) / len(adv), 3)}
        hits = [e["hit"] for e in eps if e.get("hit") is not None]
        self.d["stats"] = {"delays": st, "episodes": len(eps),
                           "forecast_hit": round(sum(hits) / len(hits), 3) if hits else None, "forecast_n": len(hits)}
        rec = None
        for d in DELAYS:
            s = st.get(str(d))
            if s and s["n"] >= MIN_EPISODES and s["mean"] > 0 and s["win"] >= WIN_SHARE:
                rec = min(max(d, AUTO_RANGE[0]), AUTO_RANGE[1])
                break
        self.d["recommend_h"] = rec

    def recommend_h(self) -> int | None:
        return self.d.get("recommend_h")

    def forecast_score(self) -> tuple[float, int] | None:
        s = self.d.get("stats") or {}
        return (s["forecast_hit"], s["forecast_n"]) if s.get("forecast_n") else None

    def text(self) -> str:
        s = self.d.get("stats") or {}
        n = len(self.d["episodes"])
        if not n:
            return "👥 Тени разворота: эпизодов ещё не было."
        fh = s.get("forecast_hit")
        rec = self.d.get("recommend_h")
        acc = "—" if fh is None else f"{fh:.0%} из {s.get('forecast_n')}"
        step = f"{rec} ч" if rec else "мало данных, работает настройка"
        return (f"👥 Тени разворота: эпизодов {n}, с итогом {s.get('episodes', 0)}; прогноз риск-офиса верен {acc}; "
                f"быстрая ступень по статистике: {step}.")

    # ---------- сохранение ----------
    def save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.d, ensure_ascii=False))
            tmp.replace(self.path)
            with (self.path.parent / "turn_shadows.csv").open("w", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["n", "t", "dir", "signals", "forecast", "best0", "hit", "hold24", "best24", "best_branch"])
                for i, e in enumerate(self.d["episodes"], 1):
                    r = (e.get("res") or {}).get("24") or {}
                    bb = max(r, key=r.get) if r else ""
                    w.writerow([i, e["t"], e["dir"], "; ".join(e["signals"]), e.get("forecast") or "",
                                e.get("best0") or "", e.get("hit"), r.get("держать|0", ""), r.get(bb, ""), bb])
        except OSError as ex:
            print(f"turn_shadows save failed: {ex}", flush=True)
