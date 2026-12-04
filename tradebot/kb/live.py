"""Живой статус стратегий базы (А-7 плана «до фондов», 03.12.2026, Станислав: «набор стратегий под режим привести
в соответствие с фондами… закачать полную базу данных для мозга»).

Как у исследовательского конвейера квант-фонда: у каждой из 132 стратегий базы (kb/strategies.py) — не только
проверка на истории (kb/proven.py), но и живой итог по режимам рынка: сколько сделок, итог $, профит-фактор,
вердикт «работает / не работает / на нуле / мало сделок» в росте, падении и боковике.

Источники живых сделок: журналы арены (`arena/journal.csv`, 130+ ботов и копий) и основного счёта (`journal.csv`).
Режим часа входа — тот же отдел режима, что у основного (`RegimeDesk`, подтверждение сутки), прогнанный по часовым
свечам выгрузки (`market/1h`); результат по часам кэшируется в `kb_regimes.json`, новые часы досчитываются.
Бот → стратегия базы: `strategy_of()` (копии `*_a5`, `orig_*`, `v1_*`, `sch_*` — к своей стратегии).

Итог — `kb_live.json` (в отчёты). Читают: решение часа по базе (`decide.py`: живой множитель доли внутри уровня),
размышления мозга (`brief`), /kb. Правило иерархии (priority.py) не меняется: живое двигает вес только ВНУТРИ уровня,
подняться в «проверено» стратегия может только через docs/STRATEGY_PROCESS_RU.md.
Ограничение: считаются закрытые сделки (открытые позиции — пункт А-5 плана).
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

OUT, REG = "kb_live.json", "kb_regimes.json"
MIN_N = 20                     # как закон С-5: меньше 20 закрытий — судить рано
DAYS = 30
EVERY_S = int(os.getenv("KB_LIVE_EVERY_S", "300"))      # пересчёт раз в 5 минут (правило «минута» — данные свежие)
KEYS = ("up", "down", "range")
RN = {"up": "рост", "down": "падение", "range": "боковик"}
PREFIXES = ("orig_", "v1_", "sch_", "c_")
ALIAS = {"trend": "trend_core", "breakout": "breakout_core", "grid1": "grid", "flush": "flush_buy",
         "flush3": "flush_buy", "flush6": "flush_buy", "edge": "edge_range", "carry": "funding_carry",
         "ahl_trend": "tsmom", "cta": "tsmom", "cta_trend": "tsmom", "pyramid120": "pyramid",
         "rally_short50": "rally_short", "dca24": "dca"}
CONTROL = {"coin"}
DUTY = "дежурство"             # вход «дежурства» (бот без позиций N часов) — не сигнал стратегии, в её итог не идёт             # монетка — контроль, не стратегия


def _ids() -> set:
    from .strategies import STRATEGIES
    return {s["id"] for s in STRATEGIES}


def strategy_of(bot: str, ids: set | None = None) -> str:
    """Имя бота арены/основного → id стратегии базы; '' — контроль или неизвестный бот."""
    ids = ids if ids is not None else _ids()
    b = bot.split("·")[0]
    for p in PREFIXES:
        if b.startswith(p):
            b = b[len(p):]
    parts = b.split("_")
    for k in range(len(parts), 0, -1):
        s = "_".join(parts[:k])
        if s in CONTROL:
            return ""
        if s in ALIAS:
            return ALIAS[s]
        if s in ids:
            return s
    return ""


# ------------------------------------------------------------------ режим каждого часа (тот же отдел режима)
def regimes(folder, sd, coins: list[str] | None = None, hours: int = DAYS * 24 + 48) -> dict[int, str]:
    """{час: up|down|range} за последние hours часов по свечам market/1h; досчитывает только новые часы."""
    from ..crypto.regime_desk import RegimeDesk
    from ..crypto.replay import load_plain_csv
    folder = Path(folder)
    if coins is None:
        from ..crypto.config import CryptoConfig
        coins = list(CryptoConfig().coins)
    try:
        cache = json.loads((Path(sd) / REG).read_text())
    except (OSError, ValueError, TypeError):
        cache = {}
    got = {int(k): v for k, v in (cache.get("h") or {}).items()}
    hist = {}
    for c in set(coins) | {"BTC"}:
        try:
            hist[c] = load_plain_csv(str(folder), c)
        except OSError:
            continue
    h = hist.get("BTC") or []
    if len(h) < 1400:
        return got
    desk = RegimeDesk(confirm=24)
    last = int(cache.get("t") or 0)
    if last and cache.get("desk"):
        desk.load(cache["desk"])
    start_t = max(last + 3600 if last else 0, h[-1].t - hours * 3600)
    if not last:
        start_t -= 48 * 3600                        # разгон подтверждения режима (сутки) до окна
    idx = {c: {b.t: i for i, b in enumerate(v)} for c, v in hist.items()}
    for i in range(1400, len(h)):
        t = h[i].t
        if t < start_t:
            continue
        win = {}
        for c, v in hist.items():
            j = idx[c].get(t)
            if j is not None and j >= 250:
                win[c] = v[max(0, j - 1399): j + 1]
        desk.update(win, coins)
        got[t] = {1: "up", -1: "down"}.get(desk.state, "range")
        last = t
    keep = h[-1].t - (hours + 48) * 3600
    got = {k: v for k, v in got.items() if k >= keep}
    try:
        (Path(sd) / REG).write_text(json.dumps({"t": last, "desk": desk.to_dict(),
                                                 "h": {str(k): v for k, v in sorted(got.items())}}))
    except OSError:
        pass
    return got


# ------------------------------------------------------------------ живые сделки → стратегия × режим
def _scan(path: Path, book: str, regs: dict, since: int, ids: set, acc: dict) -> int:
    """Читает журнал исполнений построчно (не целиком в память): закрытие с итогом → режим часа ВХОДА."""
    import calendar
    import csv
    n = 0
    pos: dict = {}
    opened: dict = {}
    duty: dict = {}
    try:
        f = path.open(newline="")
    except OSError:
        return 0
    with f:
        for r in csv.DictReader(f):
            try:
                ts = calendar.timegm(time.strptime(r["time_utc"][:19], "%Y-%m-%dT%H:%M:%S"))
                q = float(r["qty"]) * (1 if r["side"] == "buy" else -1)
                pnl = float(r.get("realized_pnl") or 0)
            except (KeyError, ValueError, TypeError):
                continue
            k = (r["bot"], r["coin"])
            before = pos.get(k, 0.0)
            if abs(before) < 1e-12:
                opened[k] = ts
                duty[k] = (r.get("reason") or "").startswith(DUTY)
            pos[k] = before + q
            if not pnl or ts < since or duty.get(k) or abs(before) < 1e-12 or before * q > 0:
                continue                # дежурство, повтор закрытия (позиции уже нет) или добор — не итог стратегии
            sid = strategy_of(r["bot"], ids)
            if not sid:
                continue
            key = regs.get(opened.get(k, ts) // 3600 * 3600)
            if key not in KEYS:
                continue
            s = acc.setdefault(sid, {})
            for kk in (key, "all"):
                c = s.setdefault(kk, {"n": 0, "wins": 0, "pnl": 0.0, "gw": 0.0, "gl": 0.0, "bots": {}})
                c["n"] += 1
                c["wins"] += pnl > 0
                c["pnl"] += pnl
                c["gw" if pnl > 0 else "gl"] += abs(pnl)
                bk = f"{book}:{r['bot']}"
                c["bots"][bk] = round(c["bots"].get(bk, 0.0) + pnl, 2)
            n += 1
    return n


def verdict(c: dict | None) -> str:
    if not c or c["n"] < MIN_N:
        return "мало сделок"
    pf = c["gw"] / c["gl"] if c["gl"] else 9.99
    if c["pnl"] > 0 and pf >= 1.1:
        return "работает"
    if c["pnl"] < 0 and pf <= 0.9:
        return "не работает"
    return "на нуле"


def status(by: dict, has_bot: bool) -> str:
    if not has_bot:
        return "гипотеза: бота нет, живых цифр нет"
    v = {k: verdict(by.get(k)) for k in KEYS}
    ok = [RN[k] for k in KEYS if v[k] == "работает"]
    bad = [RN[k] for k in KEYS if v[k] == "не работает"]
    if ok and not bad:
        return "проверено вживую: " + ", ".join(ok)
    if ok and bad:
        return f"работает: {', '.join(ok)}; не работает: {', '.join(bad)}"
    if bad and not any(v[k] == "на нуле" for k in KEYS):
        return "опровергнуто вживую: " + ", ".join(bad)
    if bad:
        return "не работает: " + ", ".join(bad)
    if any(v[k] == "на нуле" for k in KEYS):
        return "на нуле вживую"
    n = (by.get("all") or {}).get("n", 0)
    return f"гипотеза: мало живых сделок ({n})"


def build(sd, folder, now: float | None = None, days: int = DAYS) -> dict:
    """Пересчёт: режимы часов → живые закрытия арены и основного → kb_live.json. Возвращает итог."""
    from .strategies import STRATEGIES
    sd = Path(sd)
    now = now or time.time()
    ids = {s["id"] for s in STRATEGIES}
    regs = regimes(folder, sd)
    since = int(now - days * 86400)
    acc: dict = {}
    n = _scan(sd / "arena" / "journal.csv", "арена", regs, since, ids, acc)
    n += _scan(sd / "journal.csv", "основной", regs, since, ids, acc)
    # 04.12 эпоха (Станислав: «новая версия — новые данные»): «работает» доказывают все 30 дней, а приговор
    # «не работает» (урезает уверенность и выводит из книги) — только сделки после сброса счёта / эпохи основного.
    from tradebot.crypto import epoch
    t_cut = int(epoch.cut(sd, main=True))
    acc_new: dict = {}
    if t_cut > since:
        _scan(sd / "arena" / "journal.csv", "арена", regs, t_cut, ids, acc_new)
        _scan(sd / "journal.csv", "основной", regs, t_cut, ids, acc_new)
    bots = _bots(sd, ids)
    out = {}
    for s in STRATEGIES:
        sid = s["id"]
        by = {}
        for k, c in (acc.get(sid) or {}).items():
            top = sorted(c["bots"].items(), key=lambda x: -x[1])
            v = verdict(c)
            ev = c                                 # доказательство — из той же выборки, что и вердикт
            if v == "не работает" and t_cut > since:
                cn = (acc_new.get(sid) or {}).get(k)
                v = verdict(cn) if cn else "мало сделок"
                # 04.12 сверка с правилами: вердикт брался по сделкам после эпохи, а цифры (n, плюсовые, $) — за 30
                # дней. trend_core: −$8 864, PF 0,19 за 30 дней, несколько плюсовых сделок после эпохи → «работает»
                # и 164 «плюсовых» → отборщик дал ×1,25 и первое место в книге, ядро тренда — наклон вверх.
                # Класс: вердикт по одной выборке, цифры по другой. Теперь цифры — той выборки, что судила.
                ev = cn or {"n": 0, "wins": 0, "pnl": 0.0, "gw": 0.0, "gl": 0.0}
            by[k] = {"n": ev["n"], "wins": ev["wins"], "pnl": round(ev["pnl"], 2),
                     "pf": round(ev["gw"] / ev["gl"], 2) if ev["gl"] else None, "verdict": v,
                     "best": top[:2], "worst": top[-2:] if len(top) > 2 else []}
            if ev is not c:
                by[k]["n30"], by[k]["pnl30"] = c["n"], round(c["pnl"], 2)   # прошлое — знание, не приговор
        has = sid in bots or sid in acc
        out[sid] = {"name": s["name"], "cat": s["cat"], "status": status(acc.get(sid) or {}, has),
                    "by": by, "bots": sorted(bots.get(sid, []))[:30]}
    with_bot = sum(1 for v in out.values() if not v["status"].startswith("гипотеза: бота нет"))
    judged = sum(1 for v in out.values() if any(v["by"].get(k, {}).get("verdict", "мало сделок") != "мало сделок"
                                                  for k in KEYS))
    cur = {}
    for k in KEYS:
        cur[k] = {"works": sorted(i for i, v in out.items() if v["by"].get(k, {}).get("verdict") == "работает"),
                  "fails": sorted(i for i, v in out.items() if v["by"].get(k, {}).get("verdict") == "не работает")}
    hrs = {k: sum(1 for t, v in regs.items() if v == k and t >= since) for k in KEYS}
    res = {"t": int(now), "days": days, "min_n": MIN_N, "trades": n, "hours": hrs,
           "cover": {"total": len(out), "with_bot": with_bot, "judged": judged,
                     "share_judged": round(judged / len(out), 3) if out else 0.0},
           "by_regime": cur, "strategies": out}
    tmp = sd / (OUT + ".tmp")
    try:
        tmp.write_text(json.dumps(res, ensure_ascii=False, indent=1))
        tmp.replace(sd / OUT)
    except OSError:
        pass
    _CACHE.clear()
    return res


def _bots(sd: Path, ids: set) -> dict[str, list[str]]:
    """Какие боты сейчас стоят на арене и основном (по состоянию) — у стратегии есть бот, даже без сделок."""
    out: dict = {}
    for p, book in ((sd / "arena" / "state.json", "арена"), (sd / "state.json", "основной")):
        try:
            names = list((json.loads(p.read_text()).get("account") or {}).keys())
        except (OSError, ValueError, AttributeError):
            continue
        for b in names:
            sid = strategy_of(b, ids)
            if sid:
                out.setdefault(sid, []).append(f"{book}:{b}")
    return out


# ------------------------------------------------------------------ чтение для мозга
_CACHE: dict = {}


def load(sd) -> dict:
    if not sd:
        return {}
    p = Path(sd) / OUT
    try:
        m = p.stat().st_mtime
    except OSError:
        return {}
    if _CACHE.get("key") != (str(p), m):
        try:
            _CACHE.update(key=(str(p), m), d=json.loads(p.read_text()))
        except (OSError, ValueError):
            _CACHE.update(key=(str(p), m), d={})
    return _CACHE["d"]


def factor(d: dict, sid: str, key: str) -> tuple[float, str]:
    """Живой множитель доли ВНУТРИ уровня доверия: работает в этом режиме ×1,25, не работает ×0,5."""
    c = (((d or {}).get("strategies") or {}).get(sid) or {}).get("by", {}).get(key)
    v = verdict_of(c)
    if v == "работает":
        return 1.25, f"вживую в «{RN.get(key, key)}» {c['pnl']:+.0f}$ за {c['n']} сделок (PF {c['pf']})"
    if v == "не работает":
        return 0.5, f"вживую в «{RN.get(key, key)}» {c['pnl']:+.0f}$ за {c['n']} сделок — доля урезана"
    return 1.0, ""


def verdict_of(c: dict | None) -> str:
    return (c or {}).get("verdict", "мало сделок")


def brief(sd, key: str | None = None, limit: int = 1500) -> str:
    """Для мозга: что работает и что нет вживую в каждом режиме (текущий — первым), ≤ limit байт."""
    d = load(sd)
    if not d:
        return "ЖИВОЙ СТАТУС СТРАТЕГИЙ БАЗЫ: ещё не посчитан (kb_live.json)."
    cv = d["cover"]
    lines = [f"ЖИВОЙ СТАТУС СТРАТЕГИЙ БАЗЫ (арена + основной, {d['days']} дн, ≥{d['min_n']} сделок): "
             f"с живым вердиктом {cv['judged']} из {cv['total']}, с ботом {cv['with_bot']}."]
    order = ([key] if key in KEYS else []) + [k for k in KEYS if k != key]
    for k in order:
        r = d["by_regime"].get(k) or {}
        lines.append(f"{RN[k]}{' (сейчас)' if k == key else ''}: работает — {', '.join(r.get('works', [])) or '—'}; "
                     f"не работает — {', '.join(r.get('fails', [])) or '—'}")
    lines.append("Живое двигает вес только внутри уровня доверия; в «проверено» — только через паспорт стратегии.")
    out = "\n".join(lines)
    return out if len(out.encode()) <= limit else out.encode()[:limit].decode(errors="ignore")


def text(sd, n: int = 25) -> str:
    d = load(sd)
    if not d:
        return "📡 Живой статус стратегий базы ещё не посчитан."
    rows = sorted(d["strategies"].items(), key=lambda x: -max((c.get("n", 0) for c in x[1]["by"].values()), default=0))
    out = [brief(sd)]
    for sid, v in rows[:n]:
        if not v["by"]:
            continue
        reg = "; ".join(f"{RN[k]} {c['pnl']:+.0f}$/{c['n']} {c['verdict']}" for k, c in v["by"].items() if k in KEYS)
        out.append(f"  {sid}: {v['status']} ({reg})")
    return "\n".join(out)


# ------------------------------------------------------------------ запуск из мозг-процесса
_TH: dict = {}


def step(sd, folder=None, now: float | None = None) -> bool:
    """Раз в EVERY_S в своём потоке (мозг-процесс): торговлю и проход мозга не держит. True — запущен пересчёт."""
    now = now or time.time()
    folder = Path(folder or Path(os.getenv("REPORTS_DIR", Path.home() / "tradebot-reports")) / "market" / "1h")
    if not (folder / "BTC.csv").exists():
        return False
    th = _TH.get("th")
    if th is not None and th.is_alive():
        return False
    if now - _TH.get("t", 0) < EVERY_S:
        return False
    _TH["t"] = now

    def run():
        try:
            build(sd, folder)
        except Exception as e:  # noqa: BLE001 — живой статус не мешает мозгу
            print(f"kb.live error: {type(e).__name__}: {e}", flush=True)
    _TH["th"] = threading.Thread(target=run, daemon=True, name="kb-live")
    _TH["th"].start()
    return True
