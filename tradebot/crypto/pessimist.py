"""Пессимист мозга (04.12, Станислав: «мнение пессимиста очень часто канает, расширил бы его компетенции»).

Кто может остановить мозг, по старшинству:
  1. законы риска в коде (стоп, −3% за день, риск сделки, 50% на стратегию) — абсолютное вето, brain._check_open;
  2. риск-офис — режет размер (лимиты, стоп-кран);
  3. пессимист — быстрая встречная проверка в коде на КАЖДЫЙ вход: «почему это не сработает?».
     Режет размер или пропускает ОДИН вход, но никого не блокирует надолго и не стоит на пути выхода.
История в путь сделки не входит: повторы живых итогов становятся правилами памятки (kb/wisdom.py), законы — только
от Станислава.

Возражения (каждое — доля секунды, только то, что уже в памяти движка):
  * поздно — вход в последних 15% суточного хода в сторону сделки (замер 04.12: тренд входил на 89% хода);
  * против рынка — ширина рынка и BTC в другую сторону;
  * толпа — фандинг сильно в сторону сделки (crowd.verdict);
  * событие — важная новость (ФРС, CPI…) в ближайшие 4 ч;
  * доливка в минус — добор к позиции, которая в убытке (кроме сетки/лесенки/DCA, рождённых для этого), весит 2;
  * серия — у бота 2+ убытка подряд.
Размер: 0 возражений ×1, 1 — ×0,75, 2 — ×0,5, 3 и больше — пропуск этого входа.

Каждое вето — строка в pessimist.csv; через 4 ч оценка: сэкономил вето деньги или стоил (ход цены × снятая сумма,
ход ограничен ±5% — грубая замена стопа и цели). Итог — pessimist.json, в пульсе и на чекапе Центра.
Отец учится сам: довод, который на ≥20 оценённых вето стоил денег, он перестаёт повторять (muted в pessimist.json).
Флаг PESSIMIST: auto (по умолчанию: тень, пока вето не доказали деньгами на ≥20 случаях) / on / shadow / off.
"""
from __future__ import annotations

import csv
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

LOG, SUM = "pessimist.csv", "pessimist.json"
HEADER = ["t", "bot", "coin", "side", "price", "usd_req", "k", "usd_cut", "n", "why", "mode"]
K_BY_N = {0: 1.0, 1: 0.75, 2: 0.5}
LATE_POS, LATE_MIN_RANGE = 0.85, 0.015
EVENT_H, HOLD_H, CLAMP = 4, 4, 0.05
AVG_OK = re.compile(r"grid|ladder|dca", re.I)


def mode(eng=None) -> str:
    """on / shadow / off / auto (по умолчанию): отец режет размер, только когда его вето на живом рынке
    доказали деньгами (≥AUTO_N оценённых, итог в плюс); до этого — тень: пишет и оценивает, сделку не меняет.
    Замер на истории 04.12 (v2, окна IS/OOS, %/мес): без отца 2,36/3,55; с отцом 1,69/3,72 (просадка OOS −5,9→−4,9%);
    без довода «поздно» 2,29/3,48 — итог смешанный, поэтому судья — живой рынок."""
    m = os.getenv("PESSIMIST", "auto").strip().lower()
    if m not in ("on", "shadow", "off", "auto"):
        m = "auto"
    if m == "auto":
        sc = ((getattr(eng, "__dict__", None) or {}).get("_pess_score") or {}) if eng is not None else {}
        return "on" if sc.get("n", 0) >= AUTO_N and sc.get("net_usd", 0) > 0 else "shadow"
    return m


def objections(eng, brain, bot: str, coin: str, sign: int, price: float, pos) -> list[tuple[str, int]]:
    """[(довод, вес)]. Пустой — возражений нет."""
    out: list[tuple[str, int]] = []
    now = float(getattr(eng, "now", 0) or 0)
    h = list((getattr(eng, "hist", None) or {}).get(coin) or [])[-24:]
    if len(h) >= 12 and price:
        hi, lo = max(b.high for b in h), min(b.low for b in h)
        if hi > lo and (hi - lo) / price >= LATE_MIN_RANGE:
            at = (price - lo) / (hi - lo) if sign > 0 else (hi - price) / (hi - lo)
            if at >= LATE_POS:
                out.append((f"поздно: вход на {at:.0%} суточного хода — лучшая точка уже прошла", 1))
    c = getattr(brain, "_breadth_cache", None)       # только готовый кэш мозга за этот час: сами не считаем и не кэшируем
    if c and c[0] == int(now) // 3600 and c[1] and c[1] * sign < 0:
        out.append((f"против рынка: {c[2]}", 1))
    try:
        from . import crowd
        m, why = crowd.verdict(coin, sign, now)
        if m < 1:
            out.append((why, 1))
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import events
        ev = [x for x in events.load() if x.get("impact", "high") == "high" and 0 <= x["t"] - now <= EVENT_H * 3600]
        if ev:
            out.append((f"событие через {(ev[0]['t'] - now) / 3600:.1f} ч: {ev[0]['name']}", 1))
    except Exception:  # noqa: BLE001
        pass
    if pos is not None and pos.qty * sign > 0 and pos.avg and (price - pos.avg) * sign < 0 and not AVG_OK.search(bot):
        out.append((f"доливка в минус: позиция в убытке {abs(price / pos.avg - 1):.1%} — доливаем только в плюс", 2))
    sh = one_bet(eng, sign)
    if sh >= ONE_BET_SHARE:
        out.append((f"одна ставка: {sh:.0%} открытого риска счёта уже в эту сторону — новый вход делает книгу одной ставкой", 1))
    lr = (getattr(eng, "loss_run", None) or {}).get(bot, 0)
    if lr >= 2:
        out.append((f"серия: {lr} убытка подряд у бота", 1))
    return out


LEARN_N = 20
AUTO_N = 20
# 04.12 (Станислав: «динамичные лимиты — где всплывёт худшее?»). Худший сценарий — все сигналы в одну сторону и книга
# становится одной ставкой. Довод «одна ставка»: доля открытого риска (до золотых стопов) в сторону входа ≥60%.
ONE_BET_SHARE = float(os.getenv("PESSIMIST_ONE_BET", "0.6"))
ONE_BET_MIN_POS = 4


def one_bet(eng, sign: int) -> float:
    """Доля открытого риска счёта в сторону sign (0…1); 0 — позиций меньше ONE_BET_MIN_POS. Кэш на минуту."""
    now = int(float(getattr(eng, "now", 0) or 0)) // 60
    c = (getattr(eng, "__dict__", {}) or {}).get("_pess_bet")
    if not c or c[0] != now:
        r = {1: 0.0, -1: 0.0}
        n = 0
        try:
            from . import pilot
            for name, sl in eng.account.sleeves.items():
                for cn, p in sl.positions.items():
                    q = getattr(p, "qty", 0) or 0
                    if abs(q) <= 1e-12:
                        continue
                    n += 1
                    try:
                        g = pilot.golden_stop(eng, name, q, p.avg, pilot.plan_budget(eng, name, cn), cn)
                    except Exception:  # noqa: BLE001 — нет стопа в расчёте: берём 2% цены
                        g = None
                    r[1 if q > 0 else -1] += abs(q) * abs(p.avg - g) if g is not None else abs(q) * p.avg * 0.02
        except Exception:  # noqa: BLE001
            r, n = {1: 0.0, -1: 0.0}, 0
        tot = r[1] + r[-1]
        c = (now, {s: (r[s] / tot if tot > 0 and n >= ONE_BET_MIN_POS else 0.0) for s in (1, -1)})
        try:
            eng._pess_bet = c
        except Exception:  # noqa: BLE001
            pass
    return c[1].get(1 if sign > 0 else -1, 0.0)


def muted(eng) -> set:
    """Доводы, которые на ≥LEARN_N оценённых вето стоили денег: отец учится и перестаёт их повторять сам.
    Это не закон риска (те в коде и не трогаются), а его собственная привычка — ослабить её можно без Станислава."""
    by = ((getattr(eng, "__dict__", {}) or {}).get("_pess_score") or {}).get("by") or {}
    return {k for k, v in by.items() if v.get("n", 0) >= LEARN_N and v.get("net_usd", 0) < 0}


def factor(obj: list[tuple[str, int]]) -> float:
    return K_BY_N.get(sum(w for _, w in obj), 0.0)


def check(eng, brain, bot: str, coin: str, q: float, price: float, pos) -> tuple[float, str]:
    """(новое количество, довод). Выходы сюда не попадают (вызывается только для открывающей части)."""
    m = mode(eng)
    if m == "off" or not q:
        return q, ""
    sign = 1 if q > 0 else -1
    obj = objections(eng, brain, bot, coin, sign, price, pos)
    if not obj:
        return q, ""
    mute = muted(eng) | {x.strip() for x in os.getenv("PESSIMIST_SKIP", "").split(",") if x.strip()}
    obj = [(w, n) for w, n in obj if w.split(":")[0].strip() not in mute]
    if not obj:
        return q, ""
    k = factor(obj)
    why = "; ".join(w for w, _ in obj)
    _log(eng, bot, coin, sign, price, abs(q) * price, k, why, m)
    if m == "shadow":
        return q, ""
    tag = "пропуск входа" if k == 0 else f"размер ×{k:g}"
    return q * k, f"пессимист ({tag}): {why}"


def _dir(eng) -> Path | None:
    sd = getattr(getattr(eng, "cfg", None), "state_dir", None)
    return Path(sd) if sd and getattr(eng, "persist", False) else None


def _log(eng, bot, coin, sign, price, usd, k, why, m) -> None:
    t = float(getattr(eng, "now", 0) or 0)
    row = [datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds"), bot, coin, sign, f"{price:.8g}",
           f"{usd:.2f}", f"{k:g}", f"{usd * (1 - k):.2f}", len(why.split("; ")), why, m]
    mem = eng.__dict__.setdefault("_pess_rows", [])
    mem.append(dict(zip(HEADER, map(str, row))))
    del mem[:-2000]
    d = _dir(eng)
    if d is None:
        return
    p = d / LOG
    try:
        new = not p.exists()
        with p.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(HEADER)
            w.writerow(row)
    except OSError:
        pass


def _rows(eng) -> list[dict]:
    d = _dir(eng)
    if d is not None and (d / LOG).exists():
        try:
            with (d / LOG).open(encoding="utf-8") as f:
                return list(csv.DictReader(f))[-3000:]
        except OSError:
            pass
    return list(eng.__dict__.get("_pess_rows", []))


def score(eng) -> dict:
    """Оценка вето: ход цены через HOLD_H ч × снятая сумма. saved > 0 — вето сберегло, cost > 0 — вето стоило."""
    now = float(getattr(eng, "now", 0) or 0)
    hist = getattr(eng, "hist", None) or {}
    tot = {"n": 0, "skips": 0, "cuts": 0, "saved_usd": 0.0, "cost_usd": 0.0, "pending": 0, "by": {}}
    for r in _rows(eng):
        try:
            t0 = datetime.fromisoformat(r["t"]).timestamp()
            cut, side, px = float(r["usd_cut"]), int(r["side"]), float(r["price"])
        except (KeyError, ValueError):
            continue
        if cut <= 0:
            continue
        if now - t0 < HOLD_H * 3600:
            tot["pending"] += 1
            continue
        later = next((b.close for b in hist.get(r["coin"], []) if b.t >= t0 + HOLD_H * 3600), None)
        if not later or not px:
            continue
        ret = max(-CLAMP, min(CLAMP, (later / px - 1) * side))
        usd = -ret * cut                       # >0: сделка пошла бы против нас — вето сберегло
        tot["n"] += 1
        tot["skips" if r.get("k") == "0" else "cuts"] += 1
        tot["saved_usd" if usd > 0 else "cost_usd"] += abs(usd)
        for why in (r.get("why") or "").split("; "):
            key = why.split(":")[0].strip() or "?"
            b = tot["by"].setdefault(key, {"n": 0, "net_usd": 0.0})
            b["n"] += 1
            b["net_usd"] = round(b["net_usd"] + usd, 2)
    tot["saved_usd"], tot["cost_usd"] = round(tot["saved_usd"], 2), round(tot["cost_usd"], 2)
    tot["net_usd"] = round(tot["saved_usd"] - tot["cost_usd"], 2)
    tot["mode"] = os.getenv("PESSIMIST", "auto")
    tot["muted"] = sorted(k for k, v in tot["by"].items() if v["n"] >= LEARN_N and v["net_usd"] < 0)
    eng.__dict__["_pess_score"] = tot
    d = _dir(eng)
    if d is not None:
        try:
            tmp = d / (SUM + ".tmp")
            tmp.write_text(json.dumps(tot, ensure_ascii=False))
            tmp.replace(d / SUM)
        except OSError:
            pass
    return tot


def _last(sd) -> dict:
    try:
        return json.loads((Path(sd) / SUM).read_text()) if sd else {}
    except (OSError, ValueError):
        return {}


def text(s: dict) -> str:
    if not s or not s.get("n"):
        return "Пессимист: оценённых вето пока нет" + (f" (ждут 4 ч: {s.get('pending')})" if s and s.get("pending") else "")
    worst = sorted(s["by"].items(), key=lambda kv: kv[1]["net_usd"])
    return (f"Пессимист: {s['n']} вето ({s['skips']} пропусков, {s['cuts']} урезаний), сберёг ${s['saved_usd']:,.0f}, "
            f"стоил ${s['cost_usd']:,.0f}, итог {s['net_usd']:+,.0f}$. Лучший довод: «{worst[-1][0]}» "
            f"{worst[-1][1]['net_usd']:+.0f}$; худший: «{worst[0][0]}» {worst[0][1]['net_usd']:+.0f}$")


LLM_ROLE = """
РОЛЬ ПЕССИМИСТА (04.12, Станислав): в каждом разборе сначала назови самый сильный довод, почему текущая книга
проиграет (поздний вход, против рынка, толпа, событие, доливка в минус, всё в одну сторону). Если довод весомый —
урежь долю права «share» ×0,5 или выключи бота на час; законы не трогай, выходы не блокируй. Итог вето в $ —
в pessimist.json: если пессимист стоит денег, будь мягче, если сберегает — строже."""
