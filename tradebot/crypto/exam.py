"""Воскресный экзамен (просьба Станислава 30.11.2026, пункт 5): все боты проходят через исторические кризисы.

Зачем. За месяц бумаги рынок может ни разу не обвалиться, и мы не узнаем, как боты переживают панику.
Раз в неделю (воскресенье, 7:00 Минск) каждый бот арены и контроль основных ботов «как сейчас» прогоняются
через одни и те же кризисы на часовых свечах Coinbase. Боты, правила и мозг — те же, что торгуют сейчас,
включая копии, которые завёл совет. Поэтому неделя к неделе видно, стали ли боты крепче.

Оценка бота в кризисе: итог за период, худшая просадка от пика, число сделок. Бот «выжил», если просадка
меньше тормоза арены (35%). Сравнение с прошлой неделей: средняя просадка и итог по всем кризисам.
Это проверка, а не правило: менять ботов по экзамену можно только через арену и совет.

Свечи кризисов качаются один раз (≈10 минут при первом запуске) и лежат в <state>/exam_data/; в отчёты не идут.
Результаты: <state>/arena/exam/latest.json и history.json (в отчёты идут).
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timezone
from pathlib import Path

WARMUP_D = 60          # дней истории до кризиса: индикаторам ботов нужно ~58 дней
SURVIVE_DD = 0.35      # тормоз бота на арене
EPISODES = [           # (код, название, начало, конец) — даты UTC
    ("covid2020", "Ковид-обвал, март 2020", "2020-03-01", "2020-04-15"),
    ("may2021", "Обвал мая 2021", "2021-05-05", "2021-06-05"),
    ("luna2022", "Крах LUNA и 3AC, 2022", "2022-05-01", "2022-06-30"),
    ("ftx2022", "Крах FTX, ноябрь 2022", "2022-11-01", "2022-11-30"),
    ("yen2024", "Обвал из-за иены, август 2024", "2024-07-25", "2024-08-15"),
    ("oct2025", "Ликвидации 10 октября 2025", "2025-10-01", "2025-10-25"),
]


def _ts(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def data_dir(state_dir: Path) -> Path:
    return Path(state_dir) / "exam_data"


def candidates() -> list[str]:
    from .arena import ARENA_EXTRA_DEFAULT
    from .config import CryptoConfig
    cfg = CryptoConfig()
    extra = [c.strip().upper() for c in os.getenv("ARENA_EXTRA_COINS", ARENA_EXTRA_DEFAULT).split(",") if c.strip()]
    return list(dict.fromkeys(["BTC"] + list(cfg.coins) + list(cfg.trend_coins) + extra))


def fetch(state_dir: Path, mkt=None, coins: list[str] | None = None) -> str:
    """Скачать часовые свечи кризисов (с запасом на разогрев). Уже скачанное не трогаем: история не меняется.
    Монета, которой тогда не было на бирже, получает пустой файл и пропускается при прогоне."""
    if mkt is None:
        from .market import CoinbaseMarket
        mkt = CoinbaseMarket()
    got, errs = 0, []
    for code, _, a, b in EPISODES:
        d = data_dir(state_dir) / code
        d.mkdir(parents=True, exist_ok=True)
        start, end = _ts(a) - WARMUP_D * 86400, _ts(b) + 86400
        for c in coins or candidates():
            f = d / f"{c}.csv"
            if f.exists():
                continue
            try:
                bars = mkt.candles(c, 3600, start, end)
            except Exception as e:  # noqa: BLE001 — монеты тогда не было или сеть: пустой файл, не ломаем экзамен
                bars = []
                errs.append(f"{code} {c}: {type(e).__name__}")
            tmp = f.with_suffix(".tmp")
            with tmp.open("w", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["t", "open", "high", "low", "close"])
                w.writerows([b.t, b.open, b.high, b.low, b.close] for b in bars)
            tmp.replace(f)
            got += 1
    return f"экзамен: скачано файлов {got}" + (f", без свечей {len(errs)}" if errs else "")


def _coins_for(folder: Path, start: int, end: int) -> list[str]:
    """Монеты с почти полной историей на весь период (разогрев + кризис)."""
    from .replay import load_plain_csv
    need = (end - start) / 3600 * 0.95
    out = []
    for f in sorted(folder.glob("*.csv")):
        try:
            bars = load_plain_csv(str(folder), f.stem)
        except (OSError, ValueError):
            continue
        if sum(1 for b in bars if start <= b.t < end) >= need:
            out.append(f.stem)
    return out


def exam_bots(arena_dir: Path | None) -> list[str]:
    """Все боты арены, контроли основных ботов и копии совета. Быстрые копии (15/5 мин) — нет: свечи часовые."""
    from .arena import ARENA_BOTS, DESK_BASE, SHADOW_BASE
    copies = []
    if arena_dir is not None:
        try:
            from . import council
            copies = council.register_copies(Path(arena_dir))       # действующие копии совета (без снятых)
        except Exception as e:  # noqa: BLE001
            print(f"exam: копии совета не загружены ({type(e).__name__})", flush=True)
    names = [n for n, b in ARENA_BOTS.items() if getattr(b, "base", n) == n]
    for n, base in SHADOW_BASE.items():                         # тени и контроли основных ботов «как сейчас»
        if n in copies or not n.startswith(("c_", "lab_")):
            names += [base, n]
    return [n for n in dict.fromkeys(names) if n in ARENA_BOTS and n not in DESK_BASE]


def run_episode(folder: Path, a: str, b: str, bots: list[str]) -> dict:
    from .arena import ArenaEngine
    from .config import CryptoConfig
    from .replay import load_plain_csv
    start, t_a, t_b = _ts(a) - WARMUP_D * 86400, _ts(a), _ts(b) + 86400
    coins = _coins_for(folder, start, t_b)
    if "BTC" not in coins or len(coins) < 2:
        return {"error": "мало монет с историей", "coins": coins}
    saved = {k: os.environ.get(k) for k in ("ARENA_EXTRA_COINS", "ARENA_SHADOWS")}
    os.environ["ARENA_EXTRA_COINS"], os.environ["ARENA_SHADOWS"] = "", "off"
    try:
        cfg = CryptoConfig(coins=[c for c in coins if c != "BTC"], trend_coins=coins)
        eng = ArenaEngine(cfg, persist=False, bots=bots)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    data = {c: load_plain_csv(str(folder), c) for c in eng.all_coins}
    from .replay import timeline
    idx = {c: {x.t: x for x in v if start <= x.t < t_b} for c, v in data.items()}
    times = timeline(idx)
    warm = [t for t in times if t < t_a]
    run_t = [t for t in times if t >= t_a]
    for c in eng.all_coins:
        eng.seed_history(c, [idx[c][t] for t in warm if t in idx[c]])
    names = eng.arena_names
    eq0 = {n: eng.account.sleeves[n].equity(eng.prices) for n in names}
    peak, dd = dict(eq0), {n: 0.0 for n in names}
    n0 = {n: eng.account.sleeves[n].wins + eng.account.sleeves[n].losses for n in names}
    for t in run_t:
        for c in eng.all_coins:
            if t in idx[c]:
                eng.on_bar(c, idx[c][t], 3600)
        eng.end_of_slice(1.0)
        eng.events.clear()
        eng.charts.clear()
        for n in names:
            eq = eng.account.sleeves[n].equity(eng.prices)
            peak[n] = max(peak[n], eq)
            dd[n] = min(dd[n], eq / peak[n] - 1 if peak[n] > 0 else -1.0)
    btc = [idx["BTC"][t].close for t in run_t]
    out = {}
    for n in names:
        s = eng.account.sleeves[n]
        out[n] = {"ret": round(s.equity(eng.prices) / eq0[n] - 1, 4) if eq0[n] else 0.0, "dd": round(dd[n], 4),
                  "trades": s.wins + s.losses - n0[n], "survived": dd[n] > -SURVIVE_DD}
    return {"coins": coins, "hours": len(run_t), "btc": round(btc[-1] / btc[0] - 1, 4) if btc else None,
            "btc_dd": round(min(x / max(btc[:i + 1]) - 1 for i, x in enumerate(btc)), 4) if btc else None,
            "bots": out}


def run(state_dir: Path, now: float | None = None) -> dict:
    arena_dir = Path(state_dir) / "arena"
    bots = exam_bots(arena_dir)
    day = datetime.fromtimestamp(now or datetime.now(timezone.utc).timestamp(), timezone.utc).strftime("%Y-%m-%d")
    res = {"day": day, "episodes": {}}
    for code, title, a, b in EPISODES:
        try:
            r = run_episode(data_dir(state_dir) / code, a, b, bots)
        except Exception as e:  # noqa: BLE001 — один кризис не ломает экзамен
            r = {"error": f"{type(e).__name__}: {e}"}
        res["episodes"][code] = {"title": title, **r}
    save(arena_dir, res)
    return res


def summary(res: dict) -> dict[str, dict]:
    """По боту: средние итог и просадка по кризисам, сколько пережил."""
    acc: dict[str, dict] = {}
    for ep in res.get("episodes", {}).values():
        for n, v in (ep.get("bots") or {}).items():
            a = acc.setdefault(n, {"ret": [], "dd": [], "ok": 0, "n": 0, "trades": 0})
            a["ret"].append(v["ret"])
            a["dd"].append(v["dd"])
            a["ok"] += bool(v["survived"])
            a["n"] += 1
            a["trades"] += v["trades"]
    return {n: {"ret": sum(a["ret"]) / a["n"], "dd": sum(a["dd"]) / a["n"], "worst_dd": min(a["dd"]),
                "survived": a["ok"], "n": a["n"], "trades": a["trades"]} for n, a in acc.items() if a["n"]}


def save(arena_dir: Path, res: dict) -> None:
    d = Path(arena_dir) / "exam"
    d.mkdir(parents=True, exist_ok=True)
    (d / "latest.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    hist_f = d / "history.json"
    try:
        hist = json.loads(hist_f.read_text())
    except (OSError, ValueError):
        hist = []
    hist = [h for h in hist if h.get("day") != res["day"]]
    hist.append({"day": res["day"], "bots": summary(res)})
    hist_f.write_text(json.dumps(hist[-104:], ensure_ascii=False, indent=1))


def text(res: dict, history: list[dict] | None = None, names: dict | None = None) -> str:
    from .arena import ARENA_NAMES
    names = names or ARENA_NAMES
    cur = summary(res)
    prev = None
    for h in reversed(history or []):
        if h.get("day") != res.get("day"):
            prev = h.get("bots") or {}
            break
    lines = [f"🎓 Воскресный экзамен ботов · {res.get('day', '')}",
             "Все боты, как они торгуют сейчас, прошли через кризисы прошлых лет (часовые свечи Coinbase)."]
    for code, ep in res.get("episodes", {}).items():
        if ep.get("error"):
            lines.append(f"• {ep['title']}: не прогнан ({ep['error']})")
            continue
        bots = ep["bots"]
        ok = sum(1 for v in bots.values() if v["survived"])
        best = max(bots.items(), key=lambda kv: kv[1]["ret"])
        worst = min(bots.items(), key=lambda kv: kv[1]["dd"])
        lines.append(f"• {ep['title']} (BTC {ep['btc']:+.0%}, в худший момент {ep['btc_dd']:.0%}; монет {len(ep['coins'])}): "
                     f"выжили {ok} из {len(bots)}; лучший — {names.get(best[0], best[0])} {best[1]['ret']:+.1%}, "
                     f"тяжелее всех — {names.get(worst[0], worst[0])} (просадка {worst[1]['dd']:.0%})")
    if not cur:
        return "\n".join(lines)
    top = sorted(cur.items(), key=lambda kv: -kv[1]["ret"])
    lines.append("")
    lines.append("Итог по всем кризисам (средний итог / средняя просадка / пережил кризисов):")
    for n, v in top[:5]:
        lines.append(f"  ✅ {names.get(n, n)}: {v['ret']:+.1%} / {v['dd']:.0%} / {v['survived']} из {v['n']}")
    for n, v in top[-3:][::-1]:
        if n not in dict(top[:5]):
            lines.append(f"  ❌ {names.get(n, n)}: {v['ret']:+.1%} / {v['dd']:.0%} / {v['survived']} из {v['n']}")
    if prev:
        common = [n for n in cur if n in prev]
        if common:
            d_dd = sum(cur[n]["dd"] - prev[n]["dd"] for n in common) / len(common)
            d_ret = sum(cur[n]["ret"] - prev[n]["ret"] for n in common) / len(common)
            better = [n for n in common if cur[n]["dd"] - prev[n]["dd"] > 0.02]
            worse = [n for n in common if cur[n]["dd"] - prev[n]["dd"] < -0.02]
            verdict = ("стали крепче" if d_dd > 0.005 else "стали слабее" if d_dd < -0.005 else "без заметных изменений")
            lines.append("")
            lines.append(f"📈 Против прошлой недели: {verdict} (просадка {d_dd * 100:+.1f} п.п., итог {d_ret * 100:+.1f} п.п.)"
                         + (f"; крепче: {', '.join(names.get(n, n) for n in better[:5])}" if better else "")
                         + (f"; слабее: {', '.join(names.get(n, n) for n in worse[:5])}" if worse else ""))
        new = [n for n in cur if n not in prev]
        if new:
            lines.append(f"Новые на экзамене: {', '.join(names.get(n, n) for n in new[:8])}")
    else:
        lines.append("")
        lines.append("Это первый экзамен: с ним будем сравнивать каждое воскресенье.")
    from .council import main_frozen
    frozen = main_frozen()                 # 04.12: заморозка Р-5 снята 01.12 — не писать устаревшее «до 28.12»
    if frozen:
        lines.append(f"Основной портфель заморожен до {frozen}, поэтому меняются только боты арены и копии совета.")
    else:
        lines.append("Основной портфель не заморожен: правки основного — через совет, карточку и проверку на истории.")
    return "\n".join(lines)


def load_history(arena_dir: Path) -> list[dict]:
    try:
        return json.loads((Path(arena_dir) / "exam" / "history.json").read_text())
    except (OSError, ValueError):
        return []


def ran_today(arena_dir: Path, now: float | None = None) -> bool:
    day = datetime.fromtimestamp(now or datetime.now(timezone.utc).timestamp(), timezone.utc).strftime("%Y-%m-%d")
    try:
        return json.loads((Path(arena_dir) / "exam" / "latest.json").read_text()).get("day") == day
    except (OSError, ValueError):
        return False


# ---------- 04.12: экзамен в службе отдела развития (tradebot-lab), а не в процессе ботов ----------
# Т-673: экзамен шёл подпроцессом службы ботов в 4:00 UTC, а самообновление перезапускает её каждые 10 мин —
# прогон убивался на середине, «прогон не удался» уходил в группу 4 раза за час. Служба tradebot-lab
# (таймер 02/08/14/20 UTC, своя память) самообновлением не перезапускается.

def nightly(state_dir: Path) -> str | None:
    """Прогон экзамена раз в сутки (из scripts/lab.py). Отчёт — в arena/exam/report.md; уже был сегодня — None."""
    arena = Path(state_dir) / "arena"
    if ran_today(arena):
        return None
    fetched = fetch(Path(state_dir))
    res = run(Path(state_dir))
    out = text(res, load_history(arena))
    d = arena / "exam"
    d.mkdir(parents=True, exist_ok=True)
    (d / "report.md").write_text(out)
    return f"{fetched}\n{out}"


def news(arena_dir: Path) -> str | None:
    """Новый отчёт экзамена для группы — один раз (метка sent.txt = время отчёта)."""
    d = Path(arena_dir) / "exam"
    try:
        st = str((d / "report.md").stat().st_mtime)
        if (d / "sent.txt").exists() and (d / "sent.txt").read_text() == st:
            return None
        msg = (d / "report.md").read_text()
        (d / "sent.txt").write_text(st)
        return msg
    except OSError:
        return None
