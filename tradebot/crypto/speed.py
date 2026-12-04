"""Скорость цикла цен (Станислав 03.12: «цены опрашиваются с задержкой 1,5 минуты, боты видят свечу поздно»).

Каждый цикл run_crypto пишет в <state_dir>/speed.json: сколько секунд шёл проход цен и весь цикл, последние
SPEED_KEEP циклов, медиана и худший за час. Реестр Д-74 краснеет, если медиана прохода цен за час больше
SPEED_PRICE_MAX (10 с) или худший цикл больше SPEED_LOOP_MAX (60 с): значит, свеча доходит до мозга поздно.
Файл в белом списке выгрузки — цифру видно в ветке reports без доступа к серверу.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

KEEP = int(os.getenv("SPEED_KEEP", "120"))
SLOW_S = float(os.getenv("SPEED_SLOW_S", "5"))     # 04.12: цикл дольше — разложить по этапам (куда ушли секунды)
SLOW_KEEP = 20


def note(folder, t0: float, marks: list, main_t: float | None = None) -> dict:
    """marks — [(этап, время конца)], первый этап — «цены». Дописывает цикл и пересчитывает сводку.
    main_t — когда основной счёт закончил свою свечу (03.12: основной идёт первым, арена — после него)."""
    p = Path(folder) / "speed.json"
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        d = {}
    price = marks[0][1] - t0 if marks else 0.0
    loop = marks[-1][1] - t0 if marks else 0.0
    main = (main_t - t0) if main_t else None
    rows = [r for r in (d.get("rows") or []) if r[0] > t0 - 3600][-KEEP + 1:] + [
        [round(t0), round(price, 1), round(loop, 1)] + ([round(main, 2)] if main is not None else [])]
    ps = sorted(r[1] for r in rows)
    out = {"t": round(t0), "price_s": round(price, 1), "loop_s": round(loop, 1),
           "price_med_1h": ps[len(ps) // 2], "price_max_1h": ps[-1],
           "loop_max_1h": max(r[2] for r in rows), "n_1h": len(rows), "rows": rows}
    slow = [x for x in (d.get("slow") or []) if x.get("t", 0) > t0 - 86400][-SLOW_KEEP + 1:]
    if loop > SLOW_S:                                       # 04.12 Станислав: «починить процессами» — видеть виновника
        prev, parts = t0, {}
        for name, t in marks:
            if t - prev >= 0.5:
                parts[name] = round(parts.get(name, 0) + t - prev, 1)
            prev = t
        slow.append({"t": round(t0), "loop_s": round(loop, 1), "parts": parts})
    if slow:
        out["slow"] = slow[-SLOW_KEEP:]
        top = {}
        for x in out["slow"]:
            for k, v in x["parts"].items():
                top[k] = round(top.get(k, 0) + v, 1)
        out["slow_top_24h"] = dict(sorted(top.items(), key=lambda kv: -kv[1])[:5])
    ms = sorted(r[3] for r in rows if len(r) > 3)
    if ms:                                                  # 03.12: свеча → решение основного счёта (без арены)
        out.update(main_s=round(main, 2) if main is not None else None, main_med_1h=ms[len(ms) // 2],
                   main_max_1h=ms[-1])
    try:                                                    # 03.12: WebSocket цен — режим, связь, сверка с REST
        from . import ws_prices
        w = ws_prices.stats()
        if w:
            out["ws"] = w
        from . import ws_bybit                              # 03.12: поток Bybit (будущий основной источник), тень
        wb = ws_bybit.stats()
        if wb:
            out["ws_bybit"] = wb
    except Exception:  # noqa: BLE001
        pass
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(out))
    tmp.replace(p)
    return out


def verdict(d: dict | None, now: float) -> tuple[str, str]:
    if not d or now - d.get("t", 0) > 600:
        return "red", "скорость цикла не пишется (speed.json нет или старше 10 мин)"
    pmax = float(os.getenv("SPEED_PRICE_MAX", "10"))
    lmax = float(os.getenv("SPEED_LOOP_MAX", "60"))
    txt = (f"проход цен: медиана {d['price_med_1h']:.0f} с, худший {d['price_max_1h']:.0f} с; "
           f"худший цикл {d['loop_max_1h']:.0f} с за час ({d['n_1h']} циклов)")
    if d["price_med_1h"] > pmax or d["loop_max_1h"] > lmax:
        return "red", txt + f" — норма: цены ≤ {pmax:.0f} с, цикл ≤ {lmax:.0f} с"
    return "ok", txt
