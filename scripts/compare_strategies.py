"""Сравнение стратегий основного портфеля на годе часовых свечей (01.12.2026, пересборка v2).

Тот же код движка и мозга, что на сервере (twins.replay), полные комиссии, проскальзывание и фандинг, NET_CAP 0.25.
Окна: подбор (IS) 28.01–01.08, проверка на свежих данных (OOS) 01.08–конец, и 4 скользящих окна по ~2,5 месяца.

    python scripts/compare_strategies.py --data <папка market/1h из ветки reports> [--out reports/strategy_v2.md]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

VARIANTS = {
    "v1": ("v1 как было до 01.12", {"MAIN_STRATEGY": "v1", "MAIN_ADAPT": "off"}),
    "v1a": ("v1 + быстрый поворот (утро 01.12)", {"MAIN_STRATEGY": "v1", "MAIN_ADAPT": "on", "ADAPT_CONFIRM_H": "2"}),
    "v2": ("v2 (новая)", {"MAIN_STRATEGY": "v2"}),
    "v2c14": ("v2, сетка 14 монет (+LTC, DOT, BCH, XLM)", {"MAIN_STRATEGY": "v2", "CRYPTO_GRID_COINS": "SOL,DOGE,PEPE,ETH,BNB,XRP,ADA,LINK,AVAX,SUI,LTC,DOT,BCH,XLM"}),
    "v2c18": ("v2, сетка 18 монет (+LTC, DOT, BCH, XLM, ATOM, NEAR, UNI, HBAR)", {"MAIN_STRATEGY": "v2", "CRYPTO_GRID_COINS": "SOL,DOGE,PEPE,ETH,BNB,XRP,ADA,LINK,AVAX,SUI,LTC,DOT,BCH,XLM,ATOM,NEAR,UNI,HBAR"}),
    "v2s8": ("v2 + стоп сетки 8%", {"MAIN_STRATEGY": "v2", "GRID_STOP": "0.08"}),
    "v2s12": ("v2 + стоп сетки 12%", {"MAIN_STRATEGY": "v2", "GRID_STOP": "0.12"}),
    "v2c48": ("v2, подтверждение 48 ч", {"MAIN_STRATEGY": "v2", "DESK_CONFIRM_H": "48"}),
    "v2c12": ("v2, подтверждение 12 ч", {"MAIN_STRATEGY": "v2", "DESK_CONFIRM_H": "12"}),
    "v2f0": ("v2 без быстрой ступени", {"MAIN_STRATEGY": "v2", "FAST_GUARD_H": "0"}),
    "v2f2": ("v2 + быстрая ступень 2 ч", {"MAIN_STRATEGY": "v2", "FAST_GUARD_H": "2"}),
    "v2f4": ("v2 + быстрая ступень 4 ч", {"MAIN_STRATEGY": "v2", "FAST_GUARD_H": "4"}),
    "v2f6": ("v2 + быстрая ступень 6 ч", {"MAIN_STRATEGY": "v2", "FAST_GUARD_H": "6"}),
    "v2b2": ("v2 + быстрая ступень 2 ч, только без новых входов", {"MAIN_STRATEGY": "v2", "FAST_GUARD_H": "2", "FAST_GUARD_CUT": "off"}),
    "v2b6": ("v2 + быстрая ступень 6 ч, только без новых входов", {"MAIN_STRATEGY": "v2", "FAST_GUARD_H": "6", "FAST_GUARD_CUT": "off"}),
    "v2b12": ("v2 + быстрая ступень 12 ч, только без новых входов", {"MAIN_STRATEGY": "v2", "FAST_GUARD_H": "12", "FAST_GUARD_CUT": "off"}),
    "v2gs": ("v2, сетка в боковике по 50-дневному режиму монеты (до 01.12)", {"MAIN_STRATEGY": "v2", "GRID_RANGE": "slow"}),
    "v2gn": ("v2, сетка в боковике нейтральная: сильная половина лонг, слабая шорт", {"MAIN_STRATEGY": "v2", "GRID_RANGE": "neutral"}),
    "v2tro": ("v2, тренд в боковике без новых входов", {"MAIN_STRATEGY": "v2", "TREND_RANGE": "off"}),
    "v2trh": ("v2, тренд в боковике вполовину", {"MAIN_STRATEGY": "v2", "TREND_RANGE": "half"}),
    "v2trm": ("v2, тренд в боковике только по ходу рынка (3 дня)", {"MAIN_STRATEGY": "v2", "TREND_RANGE": "market"}),
    "v2gf": ("v2, сетка в боковике по EMA 3 дня монеты", {"MAIN_STRATEGY": "v2", "GRID_RANGE": "fast"}),
    "v2s1": ("v2, шаг сетки 1%", {"MAIN_STRATEGY": "v2", "GRID_STEP": "0.01"}),
    "v2s15": ("v2, шаг сетки 1,5%", {"MAIN_STRATEGY": "v2", "GRID_STEP": "0.015"}),
    "v2f12": ("v2 + быстрая ступень 12 ч", {"MAIN_STRATEGY": "v2", "FAST_GUARD_H": "12"}),
    "v2t3": ("v2 + подтягивающийся стоп 3 ATR (утро 01.12)", {"MAIN_STRATEGY": "v2", "MAIN_TRAIL_ATR": "3"}),
    "v2h": ("v2 + половина размера ниже −4% от пика", {"MAIN_STRATEGY": "v2", "MAIN_HALF_DD": "on"}),
    "v2th": ("v2 + стоп 3 ATR + половина ниже −4%", {"MAIN_STRATEGY": "v2", "MAIN_TRAIL_ATR": "3", "MAIN_HALF_DD": "on"}),
    "v2g20": ("v2, сетка 20 монет (02.12)", {"MAIN_STRATEGY": "v2", "CRYPTO_GRID_COINS": "SOL,DOGE,PEPE,ETH,BNB,XRP,ADA,LINK,AVAX,SUI,SKY,ZEC,SEI,INJ,ICP,FET,NEAR,OP,TIA,ARB"}),
    "v2bf": ("v2, сетка 20 монет + шорт падающих при слабой ширине (03.12)", {"MAIN_STRATEGY": "v2", "CRYPTO_GRID_COINS": "SOL,DOGE,PEPE,ETH,BNB,XRP,ADA,LINK,AVAX,SUI,SKY,ZEC,SEI,INJ,ICP,FET,NEAR,OP,TIA,ARB", "GRID_BREADTH_FLIP": "on"}),
    "v2be": ("v2 + безубыток тренда 2", {"MAIN_STRATEGY": "v2", "MAIN_GUARD_BE_TREND": "2"}),
    "v2nb": ("v2, без фильтра ширины рынка в боковике", {"MAIN_STRATEGY": "v2", "BREADTH_GATE": "1"}),
}


def _ts(s: str) -> int:
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp())


def windows(end: int) -> dict:
    return {"IS": (_ts("2026-01-28"), _ts("2026-08-01")), "OOS": (_ts("2026-08-01"), end),
            "W1": (_ts("2026-01-28"), _ts("2026-04-15")), "W2": (_ts("2026-04-15"), _ts("2026-07-01")),
            "W3": (_ts("2026-07-01"), _ts("2026-09-15")), "W4": (_ts("2026-09-15"), end),
            "LIVE": (_ts("2026-11-27"), end), "D1": (end - 86400, end)}


def _job(a):
    folder, var, w, s, e = a
    strict = var.endswith("@strict")
    var = var.removesuffix("@strict")
    for k in ("FILL_MODE", "FILL_PEN", "MAIN_STRATEGY", "MAIN_ADAPT", "ADAPT_CONFIRM_H", "GRID_STOP", "DESK_CONFIRM_H", "FAST_GUARD_H", "FAST_GUARD_CUT", "GRID_RANGE", "GRID_STEP", "MAIN_TRAIL_ATR", "MAIN_HALF_DD", "MAIN_GUARD_BE_TREND", "GRID_LEVELS", "CRYPTO_GRID_COINS", "BREADTH_GATE", "CRYPTO_COINS", "GRID_BREADTH_FLIP"):
        os.environ.pop(k, None)
    os.environ.update(VARIANTS[var][1])
    if strict:                        # 01.12: строгое исполнение — лимитка исполняется, только если цена прошла уровень на 0,1%
        os.environ.update({"FILL_MODE": "strict", "FILL_PEN": "0.001"})
    os.environ.setdefault("BRAIN_NET_CAP", "0.25")
    os.environ["BRAKE_HALF_DD"] = os.environ.get("CMP_BRAKE_HALF", "0.15") if var.startswith("v2") else "0.30"
    os.environ["BRAKE_STOP_DD"] = os.environ.get("CMP_BRAKE_STOP", "0.30") if var.startswith("v2") else "0.50"
    os.environ["CRYPTO_NO_CONFLICT"] = "off" if var.startswith("v2") else "on"
    from tradebot.crypto import brain, twins
    brain.NET_CAP = 0.25
    from tradebot.crypto.engine import Engine
    if "ADAPT_CONFIRM_H" in os.environ and hasattr(Engine, "ADAPT_CONFIRM_H"):
        Engine.ADAPT_CONFIRM_H = int(os.environ["ADAPT_CONFIRM_H"])
    return var + ("@strict" if strict else ""), w, twins.replay(folder, s, {}, end_ts=e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--vars", default="v1,v1a,v2")
    ap.add_argument("--base", default="v2", help="с чем сравнивать (вердикт validate.verdict)")
    ap.add_argument("--strict", action="store_true", help="каждый вариант ещё и при строгом исполнении (шум допущений)")
    ap.add_argument("--windows", default="", help="только эти окна через запятую, напр. D1 (последние 24 ч) — "
                                                  "быстрый пункт «живое против истории за 24 ч» ежечасного чекапа")
    a = ap.parse_args()
    from tradebot.crypto.twins import _load
    end = max(_load(Path(a.data), "BTC")) + 3600
    ws = windows(end)
    if a.windows:
        ws = {k: v for k, v in ws.items() if k in a.windows.split(",")}
    else:
        ws.pop("D1")
    names = a.vars.split(",")
    if a.strict:
        names = names + [v + "@strict" for v in names if v + "@strict" not in names]
    jobs = [(a.data, v, w, s, e) for v in names for w, (s, e) in ws.items()]
    res: dict = {}
    with Pool(min(4, os.cpu_count() or 1), maxtasksperchild=1) as p:   # чистое окружение на каждый прогон
        for v, w, r in p.imap_unordered(_job, jobs):
            res.setdefault(v, {})[w] = r
            if "ret" in r:
                print(f"{v:4s} {w:4s} {r['month']:+6.1%}/мес  итог {r['ret']:+6.1%}  просадка {r['dd']:+6.1%}  сделок {r['trades']}",
                      flush=True)
    lines = ["| окно | " + " | ".join(VARIANTS[v][0] for v in a.vars.split(",")) + " |",
             "|---" * (len(a.vars.split(",")) + 1) + "|"]
    for w in ws:
        cells = []
        for v in a.vars.split(","):
            r = res.get(v, {}).get(w, {})
            cells.append(f"{r['month']:+.1%}/мес, просадка {r['dd']:.0%}" if "month" in r else "—")
        lines.append(f"| {w} | " + " | ".join(cells) + " |")
    md = "\n".join(lines) + "\n\n" + _verdicts(res, ws, end, a.base, a.vars.split(","))
    print(md)
    if a.out:
        Path(a.out).write_text(md + "\n\n```json\n" + json.dumps(res, ensure_ascii=False, indent=1) + "\n```\n")


def _verdicts(res: dict, ws: dict, end: int, base: str, names: list) -> str:
    """01.12: порядок проверки — вес свежести, порог шума, строгое исполнение, катастрофа в любом окне (validate.py).
    История здесь только страховка: окончательно решают двойник/арена на живых данных и проверка вперёд."""
    from tradebot.crypto import validate
    hist = {k: v for k, v in ws.items() if k not in ("IS", "OOS", "LIVE")}     # непересекающиеся окна
    w = validate.weights(hist, end)
    out = ["Вердикт (вес свежести, полураспад %d дн.: %s)" % (validate.HALF_LIFE_D,
           ", ".join(f"{k} {x:.0%}" for k, x in w.items()))]
    b = res.get(base, {})
    for v in names:
        if v == base or v not in res:
            continue
        r = validate.verdict(res[v], b, hist, end, res.get(v + "@strict"), res.get(base + "@strict"),
                             n_trials=validate.trials() or None)
        out.append(f"- {VARIANTS[v][0]}: {'ПРОХОДИТ на арену/двойника' if r['ok'] else 'не проходит'} — "
                   + "; ".join(r["reasons"]))
    note = validate.deflate_note(validate.trials() + len(names))
    return "\n".join(out + ([f"\n{note}"] if note else []))


if __name__ == "__main__":
    main()
