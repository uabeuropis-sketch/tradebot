"""«Ученик» мозга: каждый день учится на базе закрытых сделок (tradedb), просьба Станислава 29.11.2026.

Что делает (раз в сутки, вместе с ежедневным разбором; файлы в <state_dir>/learn/):
  1. stats.csv — разрез по боту и обстановке на входе: режим монеты, BTC за сутки, волатильность, сторона.
     По каждой ячейке: сделок, доля прибыльных, средний итог в % от позиции, t-статистика.
  2. rules.json — выученные правила «урезать»: ячейка с ≥ MIN_N сделок и t ≤ T_CUT.
     Правило только уменьшает размер (×0.5), никогда не увеличивает. Дата рождения правила хранится,
     чтобы проверять его ТОЛЬКО на сделках после неё (честная проверка вне выборки, без подгонки).
  3. Проверка правил вне выборки: сколько дало бы правило на сделках после своего рождения.
  4. Диагностика выходов: сколько прибыли отдаём от лучшей точки, уходит ли цена дальше после выхода.
  5. hypotheses.csv — гипотезы для проверки на истории и копиями на арене (их берёт вечерний разбор).
  6. notes.md — конспект: что выучили за день (дописывается, не стирается).
Боевые правила мозга ученик сам не меняет: правила работают «в тени», пока проверка вне выборки
не покажет пользу; включение — по docs/STRATEGY_PROCESS_RU.md.
"""
from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

MIN_N = 30          # меньше сделок в ячейке — выводов не делаем
T_CUT = -2.5        # строже обычного −2: ячеек сотни, иначе случайные «уроки»
CUT_MULT = 0.5
RECENCY_HALF_LIFE_D = 30   # 01.12 (Станислав: «учиться на сегодняшнем рынке»): вес дня = 0.5^(возраст/30 дн.)
GIVEBACK_WARN = 0.5  # отдаём больше половины лучшего хода — выход поздний
AFTER_WARN = 0.01    # после выхода цена в среднем ушла в нашу сторону ещё на 1%+ — выход ранний


def _f(x) -> float | None:
    try:
        return float(x) if x not in ("", None, "None") else None
    except ValueError:
        return None


def load_index(db_dir: Path) -> list[dict]:
    p = Path(db_dir) / "index.csv"
    if not p.exists():
        return []
    with p.open(newline="") as fh:
        return list(csv.DictReader(fh))


def load_after(db_dir: Path) -> dict[str, dict]:
    """№сделки -> after_exit (лучший ход и итог за 24 ч после выхода), где уже дописано."""
    out = {}
    for p in Path(db_dir).glob("*/*.json"):
        try:
            r = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if r.get("after_exit"):
            out[r["id"]] = r["after_exit"]
    return out


def buckets(r: dict) -> list[tuple[str, str]]:
    """Признаки обстановки на входе. Каждый признак отдельно: комбинации дали бы слишком много ячеек."""
    out = [("сторона", r.get("side", ""))]
    reg = r.get("regime", "")
    out.append(("режим", {"1": "рост", "-1": "падение", "0": "неясно"}.get(str(reg), "?")))
    b = _f(r.get("btc_24h"))
    if b is not None:
        out.append(("BTC за сутки", "падал >2%" if b < -0.02 else "рос >2%" if b > 0.02 else "±2%"))
    a = _f(r.get("atr_pct"))
    if a is not None:
        out.append(("волатильность", "низкая <0.5%/ч" if a < 0.005 else "высокая >1.2%/ч" if a > 0.012 else "средняя"))
    return out


def _tstat(xs: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m / (sd / math.sqrt(n)) if sd > 0 else 0.0     # одинаковые итоги — это не доказательство (01.12)


def _wt(xs: list[float], ws: list[float]) -> tuple[float, float]:
    """Взвешенные среднее и t (эффективное число дней — Киш: (Σw)²/Σw²). Свежие дни весят больше старых."""
    sw = sum(ws)
    if len(xs) < 2 or sw <= 0:
        return (xs[0] if xs else 0.0), 0.0
    m = sum(w * x for w, x in zip(ws, xs)) / sw
    n_eff = sw * sw / sum(w * w for w in ws)
    var = sum(w * (x - m) ** 2 for w, x in zip(ws, xs)) / sw * n_eff / max(n_eff - 1, 1e-9)
    sd = math.sqrt(var)
    return m, (m / (sd / math.sqrt(n_eff)) if sd > 0 and n_eff > 1 else 0.0)


def _age_w(day: str, newest: str) -> float:
    try:
        a = (datetime.fromisoformat(newest) - datetime.fromisoformat(day)).days
    except ValueError:
        return 1.0
    return 0.5 ** (max(a, 0) / RECENCY_HALF_LIFE_D)


def stats(rows: list[dict]) -> list[dict]:
    """Разрез итогов по обстановке. t считаем по дневным средним, а не по сделкам (аудит 01.12): сделки одного дня
    почти одинаковы (лесенка закрывает пачку по +0.78%), и t по сделкам выходил в тысячи — ложная уверенность."""
    cell = defaultdict(list)
    for r in rows:
        x = _f(r.get("pnl_pct"))
        if x is None:
            continue
        day = str(r.get("close_utc") or "")[:10]
        bot = r.get("bot", "")
        cell[(bot, "все", "все")].append((day, x))
        for feat, val in buckets(r):
            cell[(bot, feat, val)].append((day, x))
    newest = max((d for dx in cell.values() for d, _ in dx if d), default="")
    out = []
    for (bot, feat, val), dx in sorted(cell.items()):
        xs = [x for _, x in dx]
        days = defaultdict(list)
        for d, x in dx:
            days[d].append(x)
        daily = [sum(v) / len(v) for v in days.values()]
        # 01.12: t по дням с весом свежести (полураспад RECENCY_HALF_LIFE_D) — правило рождается из того, как бот
        # торгует сейчас, а не месяц назад. avg_pct — как было (без весов), avg_recent_pct — со свежестью.
        m_w, t_w = _wt(daily, [_age_w(d, newest) for d in days])
        out.append({"bot": bot, "feature": feat, "value": val, "n": len(xs),
                    "win": round(sum(1 for x in xs if x > 0) / len(xs), 3),
                    "avg_pct": round(sum(xs) / len(xs), 5), "avg_recent_pct": round(m_w, 5),
                    "t": round(t_w if len(daily) > 1 else _tstat(daily), 2), "days": len(daily),
                    "worst_pct": round(min(xs), 5)})
    return out


FDR_Q = 0.2           # доля ложных правил, которую терпим среди найденных (Бенджамини—Хохберг)


def _p_low(t: float) -> float:
    """Односторонняя вероятность получить такое t случайно (нормальное приближение)."""
    import math
    return 0.5 * (1 + math.erf(t / math.sqrt(2)))


def find_rules(st: list[dict], today: str) -> list[dict]:
    """Ячейка должна ОТЛИЧАТЬ плохие входы от хороших: если в неё попадает больше 80% сделок бота,
    это уже «бот плохой целиком» — за это отвечает тормоз бота, а не правило.
    01.12 (метод квантов): ячеек сотни, и при переборе часть из них «плохая» случайно. Поэтому кроме t ≤ T_CUT
    правило проходит поправку Бенджамини—Хохберга по всем проверенным ячейкам: среди найденных правил ложных
    в среднем не больше FDR_Q. (Аудит 01.12: 13 правил «урезать» не имели ни одной сделки вне выборки.)"""
    total = {s["bot"]: s["n"] for s in st if s["feature"] == "все"}
    cand = [s for s in st if s["feature"] != "все" and s["n"] >= MIN_N and s["n"] <= 0.8 * total.get(s["bot"], s["n"])]
    m = len(cand)
    ranked = sorted(cand, key=lambda s: _p_low(s["t"]))
    k = 0
    for i, s in enumerate(ranked, 1):
        if _p_low(s["t"]) <= FDR_Q * i / m:
            k = i
    keep = {id(s) for s in ranked[:k]}
    return [{"bot": s["bot"], "feature": s["feature"], "value": s["value"], "mult": CUT_MULT,
             "born": today, "n": s["n"], "avg_pct": s["avg_pct"], "t": s["t"]}
            for s in cand if s["t"] <= T_CUT and id(s) in keep]


def merge_rules(old: list[dict], new: list[dict]) -> list[dict]:
    """Правило, которое уже было, сохраняет дату рождения (иначе проверка вне выборки обнулялась бы каждый день)."""
    key = lambda r: (r["bot"], r["feature"], r["value"])  # noqa: E731
    born = {key(r): r["born"] for r in old}
    out = []
    for r in new:
        r = dict(r)
        r["born"] = born.get(key(r), r["born"])
        out.append(r)
    return out


def evaluate(rules: list[dict], rows: list[dict]) -> list[dict]:
    """Вне выборки: сделки после рождения правила, попавшие в его ячейку. Польза = −(1−mult)·их итог."""
    res = []
    for ru in rules:
        hit = [r for r in rows if r.get("bot") == ru["bot"] and r.get("close_utc", "")[:10] > ru["born"]
               and (ru["feature"], ru["value"]) in buckets(r)]
        pnl = sum(_f(r.get("pnl")) or 0 for r in hit)
        res.append({**ru, "oos_n": len(hit), "oos_pnl": round(pnl, 2), "oos_gain": round(-(1 - ru["mult"]) * pnl, 2)})
    return res


def exits(rows: list[dict], after: dict) -> list[dict]:
    """Диагностика выходов по ботам: отдача от пика и ход цены после выхода."""
    by = defaultdict(lambda: {"n": 0, "mfe": [], "give": [], "after": []})
    for r in rows:
        b = by[r.get("bot", "")]
        b["n"] += 1
        m, g = _f(r.get("mfe_pct")), _f(r.get("giveback_pct"))
        if m is not None and g is not None and m > 0:
            b["mfe"].append(m)
            b["give"].append(g / m)
        a = after.get(r.get("id"))
        if a and a.get("best_pct") is not None:
            b["after"].append(a["close_24h_pct"])
    out = []
    for bot, b in sorted(by.items()):
        avg = lambda xs: round(sum(xs) / len(xs), 4) if xs else None  # noqa: E731
        out.append({"bot": bot, "n": b["n"], "mfe_avg": avg(b["mfe"]), "give_share": avg(b["give"]),
                    "after_24h": avg(b["after"]), "after_n": len(b["after"])})
    return out


def hypotheses(st: list[dict], ex: list[dict], today: str) -> list[dict]:
    hs = []
    for s in st:
        if s["feature"] != "все" and s["n"] >= MIN_N and s["t"] <= -2.0:
            hs.append({"born": today, "bot": s["bot"], "kind": "фильтр",
                       "text": f"{s['bot']}: убыточен при «{s['feature']}: {s['value']}» ({s['n']} сделок, "
                               f"в среднем {s['avg_pct']:+.2%}, t={s['t']}). Проверить копию без входов в этой обстановке."})
        if s["feature"] != "все" and s["n"] >= MIN_N and s["t"] >= 2.5:
            hs.append({"born": today, "bot": s["bot"], "kind": "усиление",
                       "text": f"{s['bot']}: силён при «{s['feature']}: {s['value']}» ({s['n']} сделок, "
                               f"{s['avg_pct']:+.2%}, t={s['t']}). Проверить копию, торгующую только в этой обстановке."})
    for e in ex:
        if e["n"] >= MIN_N and e["give_share"] is not None and e["give_share"] > GIVEBACK_WARN:
            hs.append({"born": today, "bot": e["bot"], "kind": "выход",
                       "text": f"{e['bot']}: отдаёт {e['give_share']:.0%} лучшего хода. Проверить копию с трейлингом 1R."})
        if e["after_n"] >= MIN_N and e["after_24h"] is not None and e["after_24h"] > AFTER_WARN:
            hs.append({"born": today, "bot": e["bot"], "kind": "выход",
                       "text": f"{e['bot']}: после выхода цена за сутки ещё {e['after_24h']:+.1%} в нашу сторону. "
                               f"Проверить копию с более поздним выходом."})
    return hs


def _write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        if not rows:
            return
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def daily(state_dir: Path, label: str = "", now: float | None = None) -> str:
    """Один проход ученика. Пишет файлы в <state_dir>/learn/ и возвращает короткий текст для Telegram."""
    state_dir = Path(state_dir)
    today = datetime.fromtimestamp(now or datetime.now(timezone.utc).timestamp(), timezone.utc).strftime("%Y-%m-%d")
    db = state_dir / "tradedb"
    rows = load_index(db)
    out = state_dir / "learn"
    out.mkdir(parents=True, exist_ok=True)
    if not rows:
        return f"🎓 Ученик{label}: в базе сделок пока пусто, учиться не на чем."
    st = stats(rows)
    _write_csv(out / "stats.csv", st)
    rp = out / "rules.json"
    try:
        old = json.loads(rp.read_text()) if rp.exists() else []
    except ValueError:
        old = []
    rules = evaluate(merge_rules(old, find_rules(st, today)), rows)
    rp.write_text(json.dumps(rules, ensure_ascii=False, indent=1))
    ex = exits(rows, load_after(db))
    _write_csv(out / "exits.csv", ex)
    hs = hypotheses(st, ex, today)
    hp = out / "hypotheses.csv"
    seen = set()
    if hp.exists():
        with hp.open(newline="") as fh:
            seen = {r["text"].split(" (")[0] for r in csv.DictReader(fh)}
    fresh = [h for h in hs if h["text"].split(" (")[0] not in seen]
    if fresh:
        new = not hp.exists()
        with hp.open("a", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["born", "bot", "kind", "text", "status"])
            if new:
                w.writeheader()
            for h in fresh:
                w.writerow({**h, "status": "новая"})
    lines = [f"🎓 Ученик{label}, {today}: в базе {len(rows)} закрытых сделок."]
    ready = [s for s in st if s["feature"] == "все" and s["n"] >= MIN_N]
    lines.append(f"Ботов с выборкой ≥{MIN_N} сделок: {len(ready)} из {len({s['bot'] for s in st})}.")
    if rules:
        lines.append(f"Правил «урезать» в тени: {len(rules)}. Вне выборки:")
        for r in sorted(rules, key=lambda r: -abs(r["oos_gain"]))[:5]:
            lines.append(f"  {r['bot']} при «{r['feature']}: {r['value']}»: после {r['born']} сделок {r['oos_n']}, "
                         f"дало бы {r['oos_gain']:+.2f}$")
    late = [e for e in ex if e["n"] >= MIN_N and e["give_share"] and e["give_share"] > GIVEBACK_WARN]
    if late:
        lines.append("Отдают больше половины лучшего хода: " + ", ".join(f"{e['bot']} {e['give_share']:.0%}" for e in late[:6]))
    lines.append(f"Новых гипотез: {len(fresh)}" + (" (вечерний разбор проверит их на истории)." if fresh else "."))
    text = "\n".join(lines)
    with (out / "notes.md").open("a") as fh:
        fh.write(f"\n## {today}\n{text}\n" + "".join(f"- {h['text']}\n" for h in fresh))
    return text


CRITIC_PROMPT = """Ты независимый скептичный эксперт по системной торговле. Тебе дают недельную сводку
бумажных торговых ботов (крипто-фьючерсы до 4x): итоги по ботам, разрез по обстановке на входе,
диагностику выходов, правила «урезать», выученные автоматически, и их проверку вне выборки, список гипотез.
Ответь по-русски, до 25 строк, для человека, который не трейдер:
1) где вывод держится на малой выборке или похож на подгонку под историю;
2) какие 3 гипотезы самые перспективные и как проверить их честно;
3) какие риски мы не видим (комиссии, проскальзывание, связанность монет, смена режима рынка);
4) что бы ты выключил. Ничего не выдумывай сверх данных; если данных мало, так и скажи."""


def weekly_pack(state_dirs: list[tuple[str, Path]]) -> str:
    """Сводка для недельного критика: только агрегаты, без ключей и без личных данных."""
    parts = []
    for name, sd in state_dirs:
        lp = Path(sd) / "learn"
        parts.append(f"### {name}")
        for f in ("stats.csv", "exits.csv", "rules.json", "hypotheses.csv"):
            p = lp / f
            if p.exists():
                body = p.read_text()
                if f == "stats.csv":   # только ячейки с выборкой, иначе шум
                    keep = [ln for i, ln in enumerate(body.splitlines()) if i == 0 or (ln.split(",")[3].isdigit()
                                                                                    and int(ln.split(",")[3]) >= 10)]
                    body = "\n".join(keep)
                parts.append(f"{f}:\n{body[-12000:]}")
    return "\n\n".join(parts)


def critic(text: str) -> str | None:
    """Недельный разбор второй моделью (OpenAI) как независимым критиком. Выключен, пока нет CRITIC=on.
    None — выключен, нет ключа или запрос не удался (торговля от этого не зависит)."""
    import os
    if os.getenv("CRITIC", "off").lower() not in ("on", "yes", "1"):
        return None
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return None
    try:
        import requests
        r = requests.post("https://api.openai.com/v1/chat/completions", timeout=180,
                          headers={"Authorization": f"Bearer {key}"},
                          json={"model": os.getenv("CRITIC_MODEL", "gpt-4o"),
                                "messages": [{"role": "system", "content": CRITIC_PROMPT},
                                             {"role": "user", "content": text[:60000]}]})
        if r.status_code != 200:
            print(f"critic: ошибка API {r.status_code}", flush=True)
            return None
        return r.json()["choices"][0]["message"]["content"].strip() or None
    except Exception as e:  # noqa: BLE001
        print(f"critic: {type(e).__name__}", flush=True)
        return None
