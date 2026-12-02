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
  5. Тренажёр (29.11, вечер): все базовые боты арены прогоняются по году истории без вариантов, и каждая их сделка
     пишется в <arena>/lab/history_trades.csv с режимом рынка на входе (волатильность × BTC) и типом входа.
     Это тысячи размеченных сделок в разных рынках: из них отделы (desks.knowledge) собирают карту «режим →
     какие боты работают» — с запасом ×0.5 и отдельно от бумаги (история — тренажёр, не прогноз).
Основной портфель отдел не трогает; ставок и риска не меняет — только параметры выхода копий на арене.
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timezone
from pathlib import Path

MIN_GAIN = 0.003       # +0.3% в месяц на проверке — меньше считаем шумом
DD_SLACK = 0.05        # просадка варианта может быть хуже базы не больше чем на 5 п.п.
TRAIN = 2 / 3
HAIRCUT = 0.5          # запас на неопределённость: бумага и история против реального рынка — делим пользу пополам
DSR_MIN = 0.9          # дефлированный Шарп кандидата на проверке (Бейли — Лопес де Прадо): поправка на число испробованных вариантов
WARMUP_H = 1400
BASES = ("pyramid", "fastbo", "flush", "coin")
GRID = [{"trail_r": 0.75}, {"trail_r": 1.5}, {"trail_r": 2.5}, {"stall_h": 6.0, "stall_min_r": 0.5},
        {"stall_h": 24.0, "stall_min_r": 1.0}, {"take_r": 2.0}, {"take_r": 3.0},
        # 29.11 «больше гипотез»: сочетания выходов (проверка 1/3 истории та же, кандидат — только если держится на ней)
        {"trail_r": 1.0, "stall_h": 12.0, "stall_min_r": 0.5}, {"take_r": 3.0, "trail_r": 1.5},
        {"take_r": 1.5}, {"stall_h": 3.0, "stall_min_r": 0.3}]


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
    daily = {b: [] for b in bots}                    # капитал раз в сутки на проверочном куске — для дефлированного Шарпа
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
        if t >= split and (t - split) % 86400 == 0:
            for b in bots:
                daily[b].append(eng.account.sleeves[b].equity(eng.prices))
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
                      (eq_split[b], end, d_test))],
                  "dsr": _dsr(daily[b], len(grid))}
    marks = (run_t[0], third, split, run_t[-1])
    parts_btc = [round(btc[z] / btc[a] - 1, 3) for a, z in zip(marks, marks[1:])] if btc else []
    return {"base": base, "days_train": round(d_train), "days_test": round(d_test), "bots": out, "base_name": base,
            "parts_btc": parts_btc}


def _dsr(eq: list[float], n_trials: int) -> float | None:
    """Дефлированный Шарп (Бейли и Лопес де Прадо) по дневным доходностям проверочного куска: вероятность, что
    результат — не удача лучшего из n_trials перебранных вариантов. Метод квантов против подгонки (01.12)."""
    from ..quant import deflated_sharpe
    r = [b / a - 1 for a, b in zip(eq, eq[1:]) if a > 0]
    if len(r) < 20:
        return None
    return round(float(deflated_sharpe(r, max(n_trials, 1))), 3)


HIST_HEADER = ["source", "close_utc", "bot", "base", "coin", "side", "hold_h", "pnl_pct", "r", "regime", "entry_kind"]


def _collector(eng, out: list, only: set | None = None):
    """Колбэк исполнений: пары «открыта → закрыта» по каждому боту и монете → строки history_trades."""
    from . import desks
    from .strategies import market_regime
    from .tradedb import _atr_pct, _chg
    open_: dict[tuple, dict] = {}
    cost = eng.account.taker + eng.account.slip

    def on_fill(f: dict) -> None:
        if only and f["bot"] not in only:
            return
        k = (f["bot"], f["coin"])
        bq, aq = f["before_qty"], f["after_qty"]
        if bq and (not aq or (aq > 0) != (bq > 0)) and k in open_:
            o = open_.pop(k)
            sgn = 1 if bq > 0 else -1
            pct = sgn * (f["price"] / f["before_avg"] - 1) - 2 * cost if f["before_avg"] else 0.0
            risk = max(2 * (o["atr"] or 0.01), 0.002)
            out.append({"source": "история", "close_utc": datetime.fromtimestamp(eng.now, timezone.utc).isoformat(
                timespec="seconds"), "bot": f["bot"], "base": eng.bot_base.get(f["bot"], f["bot"]), "coin": f["coin"],
                "side": "лонг" if sgn > 0 else "шорт", "hold_h": round((eng.now - o["t"]) / 3600, 1),
                "pnl_pct": round(pct, 5), "r": round(pct / risk, 3), "regime": o["regime"], "entry_kind": o["kind"]})
        if aq and (not bq or (aq > 0) != (bq > 0)):
            bars = list(eng.hist.get(f["coin"], []))[-1400:]
            btc = list(eng.hist.get("BTC", []))[-30:]
            atr = _atr_pct(bars[-30:], int(eng.now))
            side = "лонг" if aq > 0 else "шорт"
            open_[k] = {"t": eng.now, "atr": atr, "regime": desks.regime_bucket(atr, _chg(btc, int(eng.now), 24)),
                        "kind": desks.entry_kind(side, market_regime(bars))}
    return on_fill


def _full_coins(folder: str, share: float = 0.9) -> list[str]:
    """Монеты арены, у которых в папке свечей не меньше 90% от BTC: иначе общее окно истории сожмётся до самой короткой."""
    from .arena import ARENA_EXTRA_DEFAULT

    def rows(c: str) -> int:
        try:
            with (Path(folder) / f"{c}.csv").open() as fh:
                return sum(1 for _ in fh)
        except OSError:
            return 0
    ref = rows("BTC")
    extra = [c.strip().upper() for c in os.getenv("ARENA_EXTRA_COINS", ARENA_EXTRA_DEFAULT).split(",") if c.strip()]
    return [c for c in extra if ref and rows(c) >= share * ref]


def history_trades(folder: str) -> list[dict]:
    """Тренажёр: все базовые боты арены на истории из папки, каждая сделка с режимом на входе."""
    from .arena import ARENA_BOTS, ArenaEngine
    from .replay import load_csv_dir, load_plain_csv
    saved = {k: os.environ.get(k) for k in ("ARENA_EXTRA_COINS", "ARENA_SHADOWS")}
    os.environ["ARENA_EXTRA_COINS"] = ",".join(_full_coins(folder))   # монеты арены с полной историей в папке
    os.environ["ARENA_SHADOWS"] = "off"
    try:
        bases = [n for n, b in ARENA_BOTS.items() if getattr(b, "base", n) == n]
        # 01.12 аудит «сюрпризов»: в тренажёре были только боты арены (dca, fastbo, flush, coin, pyramid) — 7 669 сделок
        # на истории, и НИ ОДНОЙ у сетки, тренда, пробоя и лесенки, которые торгуют основным счётом. Мозг основного
        # видел «похожих сделок 0 — мало опыта». Контрольные копии orig_* — те же правила, что у основного (v2 + отдел
        # режима), их сделки пишутся с базой grid/trend/breakout/ladder.
        bases += [f"orig_{b}" for b in ("grid", "trend", "breakout", "ladder") if f"orig_{b}" in ARENA_BOTS]
        eng = ArenaEngine(persist=False, bots=bases)
        plain = (Path(folder) / f"{eng.all_coins[0]}.csv").exists()
        data = {c: (load_plain_csv if plain else load_csv_dir)(folder, c) for c in eng.all_coins}
        times = sorted(set.intersection(*[{b.t for b in v} for v in data.values()]))
        idx = {c: {b.t: b for b in v} for c, v in data.items()}
        for c in eng.all_coins:
            eng.seed_history(c, [idx[c][t] for t in times[:WARMUP_H]])
        out: list[dict] = []
        eng.account.on_fill = _collector(eng, out)
        for t in times[WARMUP_H:]:
            for c in eng.all_coins:
                eng.on_bar(c, idx[c][t], 3600)
            eng.end_of_slice(1.0)
            eng.events.clear()
            eng.charts.clear()
        for r in out:   # варианты (адаптив и т.п.) — под своим именем, чтобы не мешались в память боевых правил
            if r["base"] != r["bot"] and not r["bot"].startswith("orig_"):
                r["base"] = r["bot"]
        return out
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def write_history(arena_dir: Path, rows: list[dict]) -> None:
    d = lab_dir(arena_dir)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "history_trades.tmp"
    with tmp.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=HIST_HEADER)
        w.writeheader()
        w.writerows(rows)
    tmp.replace(d / "history_trades.csv")


def pick(res: dict) -> dict | None:
    """Лучший честный кандидат для базы или None."""
    b = res["bots"][res["base"]]
    best = None
    for name, v in res["bots"].items():
        if name == res["base"]:
            continue
        g_tr, g_te = v["train_m"] - b["train_m"], v["test_m"] - b["test_m"]
        every = all(x >= y for x, y in zip(v.get("parts_m", []), b.get("parts_m", [])))   # во всех трёх кусках рынка
        dsr = v.get("dsr")
        if (g_tr > 0 and g_te * HAIRCUT >= MIN_GAIN and v["test_m"] * HAIRCUT > 0 and every
                and v["dd"] >= b["dd"] - DD_SLACK and v["trades"] >= 30 and (dsr is None or dsr >= DSR_MIN)):
            if best is None or g_te > best["test_gain"]:
                best = {"base": res["base"], "params": v["params"], "train_gain": round(g_tr, 4),
                        "test_gain": round(g_te, 4), "test_m": v["test_m"], "base_test_m": b["test_m"],
                        "dd": v["dd"], "base_dd": b["dd"], "trades": v["trades"], "dsr": dsr}
    return best


def nightly(market_dir: str, arena_dir: Path, bases=BASES, grid=None, now: float | None = None,
            trainer: bool = True) -> str:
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
    try:                                          # тренажёр: все сделки базовых ботов на истории с режимом рынка
        if not trainer:                           # тесты проверяют тренажёр отдельно (test_desks), здесь — экономим время
            raise RuntimeError("выключен")
        hist = history_trades(market_dir)
        write_history(arena_dir, hist)
        lines.append(f"Тренажёр на истории: {len(hist)} размеченных сделок базовых ботов (режим рынка на входе).")
    except Exception as e:  # noqa: BLE001
        lines.append(f"Тренажёр на истории не прошёл: {type(e).__name__}: {e}")
    md[1] = "\n".join(lines)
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


def news(arena_dir: Path) -> str | None:
    """03.12: ночной прогон идёт своей службой (deploy/tradebot-lab.service), а не потоком внутри ботов: 02.12 в
    общем потолке памяти ботов (MemoryMax) его убивали на каждом запуске, кандидаты не обновлялись 45 ч (Д-26).
    Итог прогона служба пишет в lab/last_run.md; бот один раз пересылает его в Telegram (метка lab/last_run.sent)."""
    d = Path(arena_dir) / "lab"
    f, mark = d / "last_run.md", d / "last_run.sent"
    try:
        t = f.stat().st_mtime
    except OSError:
        return None
    try:
        if float(mark.read_text().strip() or 0) >= t:
            return None
    except (OSError, ValueError):
        pass
    try:
        mark.write_text(str(t))
        return f.read_text().strip() or None
    except OSError:
        return None
