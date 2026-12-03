"""Проверка полок базы трейдера на истории (03.12, Станислав: «перед тем как мозг будет торговать по базе, проверь,
что на этих данных можно строить стратегию»).

Для каждой полки, которую мозг узнаёт сам по свечам, — прогон распознавателя по часовым свечам (market/1h из отчётов):
сколько раз включалась (эпизоды), что рынок делал после начала эпизода, и подтверждается ли ожидание полки.
Ожидание полки (BIAS): +1 — рынок дальше растёт или отскакивает, −1 — падает, «range» — движение меньше обычного,
«vol» — движение больше обычного, «calm» — ближайшие часы тише обычного, «alts±» — альты сильнее/слабее BTC.
Сравниваем с обычным часом того же года. Эпизодов меньше MIN_EP — «мало случаев», вывод не делаем.
Полки, которым нужны данные без истории (фандинг, календарь, стакан), — «нет истории данных», проверка вживую.
"""
from __future__ import annotations

import csv
import statistics as st
import types
from pathlib import Path

from . import DETECT, SHELF, detect_features, features
from ..crypto.market import Bar

BIAS = {
    "up_strong": 1, "up_slow": 1, "pullback_in_up": 1, "down_strong": -1, "down_slow": -1, "bear_rally": -1,
    "trend_exhaustion": "range", "range_tight": "range", "range_wide": "range", "range_after_rally": "range",
    "range_after_drop": "range", "high_vol_range": "range", "chop_whipsaw": "range", "quiet_compression": "range",
    "squeeze_ready": "vol", "vol_expansion": "vol", "vol_crush": "calm", "breakout_real": 1, "breakout_fake": -1,
    "flash_crash": 1, "liq_cascade_long": "vol", "short_squeeze": 1, "euphoria_retail": -1, "fear_extreme": 1,
    "capitulation": 1, "regime_turn_down": -1, "regime_turn_up": 1, "btc_dom_up": "alts-", "alt_season": "alts+",
    "correlation_one": "vol", "weekend_thin": "calm", "night_thin": "calm", "asia_session": "calm", "us_open": "vol",
    "holiday": "calm",
}
NO_HISTORY = {"funding_high": "фандинг", "funding_negative_down": "фандинг", "events_macro": "календарь событий",
              "news_whipsaw": "календарь событий", "mm_retreat": "глубина стакана", "options_expiry": "экспирации",
              "decoupled_coin": "монета, а не рынок", "no_shelf": "запасная полка"}
MIN_EP = 5
H = 24


def load(folder: Path, max_coins: int = 30) -> dict[str, list[Bar]]:
    out = {}
    files = sorted(Path(folder).glob("*.csv"))
    files = [f for f in files if f.stem == "BTC"] + [f for f in files if f.stem != "BTC"][:max_coins]
    for f in files:
        with f.open(newline="") as fh:
            out[f.stem] = [Bar(int(float(r["t"])), float(r["open"]), float(r["high"]), float(r["low"]),
                               float(r["close"])) for r in csv.DictReader(fh)]
    return out


def run(folder: Path, step: int = 1, warm: int = 800) -> dict:
    hist = load(folder)
    btc = hist["BTC"]
    idx = {c: {b.t: i for i, b in enumerate(h)} for c, h in hist.items()}
    active: dict[str, list[int]] = {}
    n = len(btc)
    for i in range(warm, n - H, step):
        t = btc[i].t
        sl = {}
        for c, h in hist.items():
            j = idx[c].get(t)
            if j is not None and j >= 250:
                sl[c] = h[max(0, j - 799):j + 1]
        e = types.SimpleNamespace(hist=sl, now=t + 3599)
        for hit in detect_features(features(e), n=20):
            active.setdefault(hit["id"], []).append(i)
    return {"hist": hist, "active": active, "range": (warm, n - H)}


def _fwd(btc, i):
    c0 = btc[i].close
    w = btc[i + 1:i + 1 + H]
    return w[-1].close / c0 - 1, (max(b.high for b in w) - min(b.low for b in w)) / c0, \
        (max(b.high for b in w[:6]) - min(b.low for b in w[:6])) / c0


def _alts(hist, i_btc, btc):
    t0, t1 = btc[i_btc].t, btc[i_btc + H].t
    r = []
    for c, h in hist.items():
        if c == "BTC":
            continue
        m = {b.t: b.close for b in h}
        if t0 in m and t1 in m:
            r.append(m[t1] / m[t0] - 1)
    return (sum(r) / len(r) - (btc[i_btc + H].close / btc[i_btc].close - 1)) if r else 0.0


def evaluate(res: dict) -> list[dict]:
    hist, btc = res["hist"], res["hist"]["BTC"]
    a, b = res["range"]
    base = [_fwd(btc, i) for i in range(a, b)]
    b_ret = [x[0] for x in base]
    b_abs = st.mean(abs(x) for x in b_ret)
    b_rng = st.mean(x[1] for x in base)
    b_rng6 = st.mean(x[2] for x in base)
    b_up = sum(1 for x in b_ret if x > 0) / len(b_ret)
    out = []
    for sid in SHELF:
        key = SHELF[sid]["detect"]
        if not key:
            continue
        hours = res["active"].get(sid, [])
        starts = [i for k, i in enumerate(hours) if k == 0 or hours[k - 1] != i - 1]
        row = {"id": sid, "name": SHELF[sid]["name"], "hours": len(hours), "episodes": len(starts),
               "share": len(hours) / max(b - a, 1)}
        if sid in NO_HISTORY:
            row.update(verdict="нет истории данных", note=NO_HISTORY[sid])
            out.append(row)
            continue
        bias = BIAS.get(sid)
        if len(starts) < MIN_EP or bias is None:
            row.update(verdict="мало случаев" if bias is not None else "нет ожидания", note="")
            out.append(row)
            continue
        f = [_fwd(btc, i) for i in starts]
        r = [x[0] for x in f]
        if bias in (1, -1):
            hit = sum(1 for x in r if x * bias > 0) / len(r)
            bh = b_up if bias == 1 else 1 - b_up
            ok = hit >= bh + 0.05 and st.mean(r) * bias > 0
            row.update(metric=f"верно {hit:.0%} против {bh:.0%} у обычного часа, средний ход 24 ч {st.mean(r):+.2%}",
                       verdict="подтверждается" if ok else ("слабо" if hit > bh else "не подтверждается"))
        elif bias == "range":
            m = st.mean(abs(x) for x in r)
            row.update(metric=f"ход за 24 ч {m:.2%} против {b_abs:.2%} обычно",
                       verdict="подтверждается" if m < 0.85 * b_abs else ("слабо" if m < b_abs else "не подтверждается"))
        elif bias == "vol":
            m = st.mean(x[1] for x in f)
            row.update(metric=f"размах 24 ч {m:.2%} против {b_rng:.2%} обычно",
                       verdict="подтверждается" if m > 1.15 * b_rng else ("слабо" if m > b_rng else "не подтверждается"))
        elif bias == "calm":
            m = st.mean(x[2] for x in f)
            row.update(metric=f"размах 6 ч {m:.2%} против {b_rng6:.2%} обычно",
                       verdict="подтверждается" if m < 0.9 * b_rng6 else ("слабо" if m < b_rng6 else "не подтверждается"))
        else:
            al = [_alts(hist, i, btc) for i in starts]
            sgn = 1 if bias == "alts+" else -1
            hit = sum(1 for x in al if x * sgn > 0) / len(al)
            row.update(metric=f"альты к BTC за 24 ч {st.mean(al):+.2%}, верно {hit:.0%}",
                       verdict="подтверждается" if hit >= 0.55 and st.mean(al) * sgn > 0 else "не подтверждается")
        out.append(row)
    return out


def markdown(rows: list[dict], period: str) -> str:
    lines = [f"# Проверка полок на истории ({period})", "",
             "| полка | часов | эпизодов | что проверяли | итог |", "|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['name']} `{r['id']}` | {r['hours']} | {r['episodes']} | {r.get('metric') or r.get('note', '')} | "
                     f"{r['verdict']} |")
    return "\n".join(lines) + "\n"
