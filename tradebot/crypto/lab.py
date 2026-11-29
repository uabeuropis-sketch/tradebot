"""Отдел развития: сам ищет улучшения на истории (отдел из «Целевой структуры модели», 29.11.2026).

Каждую ночь, отдельным процессом с низким приоритетом (scripts/lab.py), чтобы не мешать торговле:
  1. Берёт год часовых свечей Coinbase (те, что копятся в отчётах: market/1h/*.csv).
  2. Для каждого бота арены с правилами выхода (пирамида, быстрый пробой, пролив, монетка) прогоняет базу и
     варианты параметров выхода из белого списка совета (трейлинг, выход при остановке, фиксация прибыли).
  3. Честная проверка: история делится на «обучение» (первые 2/3) и «проверку» (последняя 1/3, вариант её не видел).
     Кандидат — только если вариант лучше базы и на обучении, и на проверке, на проверке минимум на MIN_GAIN в месяц
     и сам в плюсе (улучшать убыточного бота до меньшего убытка — не цель),
     и просадка не хуже базы больше чем на DD_SLACK. Число испробованных вариантов пишется в журнал: чем больше
     попыток, тем выше шанс случайной удачи, поэтому берём не больше одного кандидата на бота.
     Принцип Станислава (29.11): историю не предсказываем, а учим на ней реакции. Поэтому вариант должен быть
     не хуже базы в КАЖДОМ из трёх кусков истории (разный рынок: рост, падение, боковик — подписан ход BTC),
     а польза на проверке считается с запасом на неопределённость ×0.5 (бумага против реальности).
  4. Кандидаты → <arena>/lab/candidates.json (их читает совет и может завести копию на арене в рамках белого списка)
     и в реестр гипотез центра обучения; журнал → <arena>/lab/ГГГГ-ММ-ДД.md.
Основной портфель отдел не трогает; ставок и риска не меняет — только параметры выхода копий на арене.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

MIN_GAIN = 0.003       # +0.3% в месяц на проверке — меньше считаем шумом
DD_SLACK = 0.05        # просадка варианта может быть хуже базы не больше чем на 5 п.п.
TRAIN = 2 / 3
HAIRCUT = 0.5          # запас на неопределённость: бумага и история против реального рынка — делим пользу пополам
WARMUP_H = 1400
BASES = ("pyramid", "fastbo", "flush", "coin")
GRID = [{"trail_r": 0.75}, {"trail_r": 1.5}, {"trail_r": 2.5}, {"stall_h": 6.0, "stall_min_r": 0.5},
        {"stall_h": 24.0, "stall_min_r": 1.0}, {"take_r": 2.0}, {"take_r": 3.0}]


def lab_dir(arena_dir: Path) -> Path:
    return Path(arena_dir) / "lab"


def _monthly(a: float, b: float, days: float) -> float:
    return (max(b, 1.0) / max(a, 1.0)) ** (30.4 / max(days, 1.0)) - 1


def run_base(folder: str, base: str, grid: list[dict]) -> dict:
    """Один прогон: база и все её варианты рядом (свои счета, те же цены). Окружение и реестр ботов возвращает как было."""
    from .arena import ARENA_BOTS, ARENA_NAMES, SHADOW_BASE
    saved = {k: os.environ.get(k) for k in ("ARENA_EXTRA_COINS", "ARENA_SHADOWS")}
    before = set(ARENA_BOTS)
    os.environ["ARENA_EXTRA_COINS"] = ""          # монеты — только те, чьи свечи есть в папке
    os.environ["ARENA_SHADOWS"] = "off"
    try:
        return _run_base(folder, base, grid)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for k in set(ARENA_BOTS) - before:
            ARENA_BOTS.pop(k, None)
            ARENA_NAMES.pop(k, None)
            SHADOW_BASE.pop(k, None)


def _run_base(folder: str, base: str, grid: list[dict]) -> dict:
    from . import council
    from .arena import ArenaEngine, register_shadow
    from .replay import load_csv_dir, load_plain_csv
    names = {}
    for p in grid:
        nm = "lab_" + council.copy_name(base, p)[2:]
        register_shadow(nm, base, f"лаборатория {p}", dict(p))
        names[nm] = p
    eng = ArenaEngine(persist=False, bots=[base] + list(names))
    plain = (Path(folder) / f"{eng.all_coins[0]}.csv").exists()
    data = {c: (load_plain_csv if plain else load_csv_dir)(folder, c) for c in eng.all_coins}
    times = sorted(set.intersection(*[{b.t for b in v} for v in data.values()]))
    idx = {c: {b.t: b for b in v} for c, v in data.items()}
    for c in eng.all_coins:
        eng.seed_history(c, [idx[c][t] for t in times[:WARMUP_H]])
    run_t = times[WARMUP_H:]
    split = run_t[int(len(run_t) * TRAIN)]
    third = run_t[len(run_t) // 3]
    bots = [base] + list(names)
    eq0 = {b: eng.capital_each for b in bots}
    eq_split, eq_third, peak, dd = {}, {}, dict(eq0), {b: 0.0 for b in bots}
    btc = {t: idx["BTC"][t].close for t in (run_t[0], third, split, run_t[-1])} if "BTC" in idx else {}
    for t in run_t:
        for c in eng.all_coins:
            eng.on_bar(c, idx[c][t], 3600)
        eng.end_of_slice(1.0)
        eng.events.clear()
        eng.charts.clear()
        for b in bots:
            eq = eng.account.sleeves[b].equity(eng.prices)
            peak[b] = max(peak[b], eq)
            dd[b] = min(dd[b], eq / peak[b] - 1)
        if t == split:
            eq_split = {b: eng.account.sleeves[b].equity(eng.prices) for b in bots}
        if t == third:
            eq_third = {b: eng.account.sleeves[b].equity(eng.prices) for b in bots}
    d_train = (split - run_t[0]) / 86400
    d_test = (run_t[-1] - split) / 86400
    out = {}
    for b in bots:
        s = eng.account.sleeves[b]
        end = s.equity(eng.prices)
        out[b] = {"params": names.get(b, {}), "train_m": round(_monthly(eq0[b], eq_split[b], d_train), 4),
                  "test_m": round(_monthly(eq_split[b], end, d_test), 4), "dd": round(dd[b], 4),
                  "trades": s.wins + s.losses, "fees": round(s.fees, 2),
                  "parts_m": [round(_monthly(a, z, d), 4) for a, z, d in (
                      (eq0[b], eq_third[b], (third - run_t[0]) / 86400), (eq_third[b], eq_split[b], (split - third) / 86400),
                      (eq_split[b], end, d_test))]}
    marks = (run_t[0], third, split, run_t[-1])
    parts_btc = [round(btc[z] / btc[a] - 1, 3) for a, z in zip(marks, marks[1:])] if btc else []
    return {"base": base, "days_train": round(d_train), "days_test": round(d_test), "bots": out, "base_name": base,
            "parts_btc": parts_btc}


def pick(res: dict) -> dict | None:
    """Лучший честный кандидат для базы или None."""
    b = res["bots"][res["base"]]
    best = None
    for name, v in res["bots"].items():
        if name == res["base"]:
            continue
        g_tr, g_te = v["train_m"] - b["train_m"], v["test_m"] - b["test_m"]
        every = all(x >= y for x, y in zip(v.get("parts_m", []), b.get("parts_m", [])))   # во всех трёх кусках рынка
        if (g_tr > 0 and g_te * HAIRCUT >= MIN_GAIN and v["test_m"] * HAIRCUT > 0 and every
                and v["dd"] >= b["dd"] - DD_SLACK and v["trades"] >= 30):
            if best is None or g_te > best["test_gain"]:
                best = {"base": res["base"], "params": v["params"], "train_gain": round(g_tr, 4),
                        "test_gain": round(g_te, 4), "test_m": v["test_m"], "base_test_m": b["test_m"],
                        "dd": v["dd"], "base_dd": b["dd"], "trades": v["trades"]}
    return best


def nightly(market_dir: str, arena_dir: Path, bases=BASES, grid=None, now: float | None = None) -> str:
    grid = grid or GRID
    today = datetime.fromtimestamp(now or datetime.now(timezone.utc).timestamp(), timezone.utc).strftime("%Y-%m-%d")
    results, cands, tried = [], [], 0
    for base in bases:
        try:
            r = run_base(market_dir, base, grid)
        except Exception as e:  # noqa: BLE001 — один бот не должен ломать ночь
            results.append({"base": base, "error": f"{type(e).__name__}: {e}"})
            continue
        tried += len(grid)
        results.append(r)
        c = pick(r)
        if c:
            cands.append(c)
    d = lab_dir(arena_dir)
    d.mkdir(parents=True, exist_ok=True)
    (d / "candidates.json").write_text(json.dumps({"day": today, "tried": tried, "candidates": cands},
                                                  ensure_ascii=False, indent=1))
    lines = [f"🔬 Отдел развития, ночь {today}: испробовано вариантов {tried}, честных кандидатов {len(cands)}."]
    for c in cands:
        lines.append(f"• {c['base']} {c['params']}: на проверке {c['test_m']:+.1%}/мес против {c['base_test_m']:+.1%} "
                     f"(обучение тоже лучше на {c['train_gain']:+.1%}), просадка {c['dd']:.0%} против {c['base_dd']:.0%}")
    if not cands:
        lines.append("Ни один вариант не прошёл обе проверки — правила выхода оставляем как есть.")
    md = [f"# Отдел развития {today}\n", "\n".join(lines), "\n## Все прогоны\n"]
    for r in results:
        if "error" in r:
            md.append(f"- {r['base']}: ошибка {r['error']}")
            continue
        md.append(f"### {r['base']} (обучение {r['days_train']} дн., проверка {r['days_test']} дн.; "
                  f"BTC по третям: {', '.join(f'{x:+.0%}' for x in r.get('parts_btc', []))})\n")
        md.append("| вариант | обучение, %/мес | проверка, %/мес | по третям, %/мес | просадка | сделок |\n"
                  "|---|---|---|---|---|---|")
        for name, v in r["bots"].items():
            parts = " / ".join(f"{x:+.1%}" for x in v.get("parts_m", []))
            md.append(f"| {v['params'] or 'база'} | {v['train_m']:+.2%} | {v['test_m']:+.2%} | {parts} | {v['dd']:.0%} "
                      f"| {v['trades']} |")
        md.append("")
    (d / f"{today}.md").write_text("\n".join(md))
    return "\n".join(lines)


def candidates(arena_dir: Path, max_age_days: int = 3) -> list[dict]:
    """Свежие кандидаты для совета."""
    try:
        d = json.loads((lab_dir(arena_dir) / "candidates.json").read_text())
    except (OSError, ValueError):
        return []
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(d["day"]).replace(tzinfo=timezone.utc)).days
    except (KeyError, ValueError):
        return []
    return d.get("candidates", []) if age <= max_age_days else []
