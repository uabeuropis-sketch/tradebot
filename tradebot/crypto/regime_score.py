"""Точность отдела режима: прогноз → факт каждый час (03.12, «да» Станислава на ускорение сроков).

Раньше режим сверялся с фактом раз в день словами в вечернем разборе — числа не было (П-012 реестра проблем).
Теперь каждый пересчёт режима пишет строку в <state_dir>/regime_log.csv (час, режим, счёт голосов, цена BTC),
а через HORIZON_H часов строка получает факт: куда реально сходил BTC.
  рост    — верно, если BTC за HORIZON_H часов вырос больше MOVE;
  падение — верно, если упал больше MOVE;
  боковик — верно, если |движение| ≤ MOVE.
Итог — regime_accuracy.json: попадание за 24 ч и за 7 дней, отдельно по режимам. Только отчёт: торговлю не меняет.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

HORIZON_H = 6
MOVE = 0.01           # 1% за 6 часов — граница «сходил в сторону / стоял»
LOG = "regime_log.csv"
OUT = "regime_accuracy.json"
FIELDS = ["t", "state", "score", "btc"]


def _rows(sd: Path) -> list[dict]:
    try:
        with (Path(sd) / LOG).open(newline="") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


def record(sd: Path, t: float, state: int, score: int, btc: float) -> None:
    """Одна строка на закрытый час (повтор того же часа не пишется)."""
    if not t or not btc:
        return
    p = Path(sd) / LOG
    rows = _rows(sd)
    if rows and float(rows[-1]["t"]) >= float(t):
        return
    new = not p.exists()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow({"t": int(t), "state": int(state), "score": int(score), "btc": f"{btc:.2f}"})


def hit(state: int, move: float) -> bool:
    if state > 0:
        return move > MOVE
    if state < 0:
        return move < -MOVE
    return abs(move) <= MOVE


def score(rows: list[dict], now: float) -> dict:
    """{'24h': (верно, всего), '7d': (…), 'by_state': {режим: (верно, всего)}} по строкам с наступившим фактом."""
    pts = [(float(r["t"]), int(r["state"]), float(r["btc"])) for r in rows if r.get("btc")]
    idx = {int(t): p for t, _, p in pts}
    res = {"24h": [0, 0], "7d": [0, 0], "by_state": {}}
    for t, st, p in pts:
        fut = idx.get(int(t + HORIZON_H * 3600))
        if fut is None or not p:
            continue
        ok = hit(st, fut / p - 1)
        age = now - t
        for key, lim in (("24h", 86400 + HORIZON_H * 3600), ("7d", 7 * 86400)):
            if age <= lim:
                res[key][0] += ok
                res[key][1] += 1
        if age <= 7 * 86400:
            b = res["by_state"].setdefault(str(st), [0, 0])
            b[0] += ok
            b[1] += 1
    return res


def save(sd: Path, now: float, desk=None) -> dict:
    r = score(_rows(sd), now)
    out = {"t": int(now), "horizon_h": HORIZON_H, "move": MOVE, **r}
    if desk is not None:   # 03.12 Г-2/Г-3: чемпион (базовый) против претендента (широкий) и множитель уверенности
        try:
            from .regime_desk import votes_mode
            out["desk"] = {"mode": votes_mode(), "base_7d_24h": list(desk.accuracy("base")),
                           "ext_7d_24h": list(desk.accuracy("ext")),
                           "edge_base": list(desk.edge("base")), "edge_ext": list(desk.edge("ext")), "conf_mult": desk.conf_mult(),
                           "votes_ext": desk.votes_ext, "score_ext": desk.score_ext, "n_ext": desk.n_ext,
                           "text": desk.conf_text()}
        except Exception as e:  # noqa: BLE001 — отчёт не должен ломать час
            out["desk"] = {"error": f"{type(e).__name__}: {e}"}
    try:
        (Path(sd) / OUT).write_text(json.dumps(out, ensure_ascii=False))
    except OSError:
        pass
    return out


def text(r: dict) -> str:
    names = {"1": "рост", "-1": "падение", "0": "боковик"}

    def pct(a):
        return f"{a[0]}/{a[1]} ({a[0] / a[1]:.0%})" if a[1] else "фактов ещё нет"
    by = ", ".join(f"{names.get(k, k)} {pct(v)}" for k, v in r.get("by_state", {}).items())
    return (f"🧭 Точность режима (прогноз → факт через {r.get('horizon_h', HORIZON_H)} ч): за сутки {pct(r['24h'])}, "
            f"за 7 дней {pct(r['7d'])}" + (f"; {by}" if by else ""))
