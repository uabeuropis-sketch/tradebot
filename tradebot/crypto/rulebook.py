"""Живой свод правил: каждое правило «дышит» по своим теням (04.12, Станислав: «не должно быть тупых строгих правил,
которые сдерживают и не дают пользы; всё динамично, как один живой организм»).

Как у фондов: риск-офис считает «цену ограничений» (constraint attribution) — сколько прибыли отрезал каждый лимит —
и раз в квартал пересматривает лимиты. Наша скорость: тени отказов (virtual.py) закрываются через 24 ч, и правило
пересматривается каждые 10 мин, кодом, без комитета. Наш гибрид:
  * законы риска (стоп, −3% в день, ≤1% на сделку, VaR, бета, −20% от пика, сбой данных) не дышат никогда;
  * законы уровня LAW из owners.HARD_GATES (в т.ч. «конфликт» Д-66) тоже не дышат: по ним свод только считает тени и пишет довод для карточки в вечерний разбор;
  * дышат только советники и мандаты (директивы Центра; «против рынка» и «добор против рынка» — с 04.12 19:45 NY,
    Станислав: «это было наблюдение, а не правило»): если их тени (≥ RULE_MIN_N закрытых после эпохи) в среднем в плюсе после
    издержек и выигрывают ≥ половины, ворота становятся мягкими — учебная ставка ×FAST_SIZE вместо отказа (на демо);
  * тени в минусе или их мало — ворота жёсткие (пессимист: правило бережёт деньги, пока не доказано обратное).
Живые деньги — всегда жёстко (fastmode.applies). Владелец — этот модуль; правило в коде ворот только спрашивает mode().
Отчёт — rulebook.json рядом с состоянием и строка в вечернем разборе.
"""
from __future__ import annotations

import csv
import json
import os
import time
from pathlib import Path

FILE = "rulebook.json"
REFRESH_S = 600
# Ворота, которым разрешено дышать (начало причины отказа → имя правила): только советники и мандаты.
# Законы (owners.HARD_GATES уровня LAW) сюда не входят никогда — сторож tests/test_rulebook.py.
ADAPTIVE = {
    "директива Центра": "директивы Центра (отсев по ожиданию)",
    "против рынка": "против рынка (фильтр по данным)",
    "добор против рынка": "добор против рынка (фильтр по данным)",
}
# Правило 8 (Станислав 04.12, утверждение единой модели): «пауз нет — вместо паузы размер ×0,5 и возврат, когда
# тень полного размера в плюсе». Ворота HALF по умолчанию мягкие: вход идёт с размером ×HALF_SIZE, а за ним пишется
# тень полного размера (virtual.csv, та же причина). ≥RULE_MIN_N теней после эпохи в среднем в минусе — ворота жёсткие
# (отказ, тени отказов пишутся как обычно); тени снова в плюсе — сами назад в ×0,5. Один механизм, один хозяин.
# Владелец ключей HALF — голова единой модели; добавить ворота — строка здесь и вызов brain._gate(..., coin=, q=, price=).
HALF: dict = {
    "пауза после серии": "пауза после серии убытков → ×0,5",
    "пауза Центра": "пауза Центра на демо → ×0,5 (05.12, аудитор п. 9: sch_cta15)",
    "серия убытков": "серия убытков подряд → ×0,5",
    "сторона выключена": "выключенная сторона бота → ×0,5",
    "мозг выключил бота": "бот выключен мозгом → ×0,5",
    "закон С-5": "С-5 отрицательное ожидание → ×0,5",
    "закон П-1": "П-1 без мести → ×0,5",
    "план мозга: сторона": "сторона из плана мозга (основной) → ×0,5",
    "кошелёк: режим": "учебный рукав не для этого режима → ×0,5 (05.12 09:55 NY Станислав: «шок — тоже рынок»)",
    "кошелёк: сторона": "мандат стороны учебного рукава → ×0,5 (05.12 контролёр, №654: sch_flush без входов 6 ч)",
    "кошелёк: та же идея": "кошелёк и ядро на одной монете той же идеей → ×0,5 (05.12 09:45 NY Станислав: «всё ради прибыли»)",
    "кошелёк: другая идея": "кошелёк и ядро на одной монете разными идеями → ×0,5 (05.12 аудитор: 1729 отказов «не дублирует»)",
}
HALF_SIZE = 0.5
# 05.12 опись правил из реплик (docs/RULES_FROM_PHRASES_RU.md, №10, «да» Станислава 01:38 UTC): пауза после серии на
# ОСНОВНОМ спасает деньги (75 теней, −1,32%, 31% в плюс) — там данные главнее: жёстко, пока ≥30 теней после эпохи
# не докажут плюс, тогда ×0,5. На арене (2587 теней, −0,17%, 47%) и в прогоне истории арены — правило 8 (×0,5).
from . import learning  # noqa: E402
DATA_FIRST_MAIN = ("пауза после серии", "серия убытков")

# Законы, по теням которых свод только пишет отчёт — довод для карточки Станиславу, режим не меняет.
REPORT = {
    "конфликт": "без встречных позиций (Д-66, закон)",
}
NEVER = ("нет места", "дневной лимит", "нельзя поставить стоп", "после золотого стопа", "портфель на паузе",
         "счёт", "нет свежих цен", "цена заявки")


def _f(k: str, d: float) -> float:
    try:
        return float(os.getenv(k, str(d)))
    except ValueError:
        return d


def _match(why: str, table: dict) -> str:
    w = (why or "").strip()
    if any(w.startswith(x) for x in NEVER):
        return ""
    for k in sorted(table, key=len, reverse=True):
        if w.startswith(k):
            return k
    return ""


def key_of(why: str) -> str:
    """Имя ДЫШАЩИХ ворот по причине отказа ('' — закон или прочее: всегда жёстко)."""
    if _match(why, REPORT):        # закон, даже если начало похоже на ворота
        return ""
    return _match(why, {**ADAPTIVE, **HALF})


def judge_half(c: dict | None) -> str:
    """Режим ворот HALF: мягко ×0,5, пока тени полного размера не доказали минус (≥RULE_MIN_N, среднее < 0)."""
    if c and c.get("n", 0) >= int(_f("RULE_MIN_N", 30)) and c["avg"] < 0:
        return "hard"
    return "half"


def size_of(why: str) -> float:
    """Множитель размера для мягких ворот: HALF — ×HALF_SIZE (0,5), остальные — учебная ставка (fastmode.size)."""
    from . import fastmode
    return _f("HALF_SIZE", HALF_SIZE) if _match(why, HALF) and not _match(why, REPORT) else fastmode.size()


def report_key(why: str) -> str:
    """Имя закона, по теням которого свод пишет только отчёт."""
    return _match(why, REPORT)


def stats(state_dir, since: float) -> dict:
    """{ворота: {n, avg, win}} по закрытым теням отказов после since (virtual.csv: result_pct уже за вычетом издержек)."""
    out: dict = {}
    try:
        with (Path(state_dir) / "virtual.csv").open(newline="") as fh:
            rows = list(csv.DictReader(fh))
    except OSError:
        return {}
    from datetime import datetime
    for r in rows:
        if r.get("status") != "закрыта":
            continue
        k = key_of(r.get("reason", "")) or report_key(r.get("reason", ""))
        if not k:
            continue
        try:
            t = datetime.fromisoformat(r["time_utc"]).timestamp()
            x = float(r["result_pct"])
        except (KeyError, ValueError, TypeError):
            continue
        if t < since:
            continue
        c = out.setdefault(k, {"n": 0, "sum": 0.0, "win": 0})
        c["n"] += 1
        c["sum"] += x
        c["win"] += x > 0
    for c in out.values():
        c["avg"] = c["sum"] / c["n"] if c["n"] else 0.0
        c["win"] = c["win"] / c["n"] if c["n"] else 0.0
    return out


def judge(c: dict | None) -> str:
    """hard / soft по теням: мягко — только если тени доказали, что правило режет здоровые сделки."""
    if not c or c.get("n", 0) < int(_f("RULE_MIN_N", 30)):
        return "hard"
    if c["avg"] > _f("RULE_EDGE", 0.0) and c["win"] >= _f("RULE_WIN", 0.5):
        return "soft"
    return "hard"


def _book(e) -> dict:
    now = time.time()
    b = e.__dict__.get("_rulebook")
    if b and now - b.get("_t", 0) < REFRESH_S:
        return b
    sd = getattr(getattr(e, "cfg", None), "state_dir", None)
    b = {"_t": now, "rules": {}}
    if sd and getattr(e, "persist", False):
        from . import epoch
        st = stats(sd, epoch.cut(sd, main=not hasattr(e, "arena_names")))
        for k, name in ADAPTIVE.items():
            c = st.get(k)
            b["rules"][k] = {"name": name, "mode": judge(c), "n": (c or {}).get("n", 0),
                             "avg_pct": round((c or {}).get("avg", 0.0) * 100, 2),
                             "win": round((c or {}).get("win", 0.0), 2)}
        main = not hasattr(e, "arena_names")
        for k, name in HALF.items():
            c = st.get(k)
            m_ = ("half" if judge(c) == "soft" or learning.on() else "hard") if main and k in DATA_FIRST_MAIN \
                else judge_half(c)
            b["rules"][k] = {"name": name, "mode": m_, "n": (c or {}).get("n", 0),
                             "avg_pct": round((c or {}).get("avg", 0.0) * 100, 2),
                             "win": round((c or {}).get("win", 0.0), 2)}
        for k, name in REPORT.items():   # законы: режим всегда жёсткий, тени — довод для карточки
            c = st.get(k)
            b["rules"][k] = {"name": name, "mode": "law", "card": judge(c) == "soft", "n": (c or {}).get("n", 0),
                             "avg_pct": round((c or {}).get("avg", 0.0) * 100, 2),
                             "win": round((c or {}).get("win", 0.0), 2)}
        try:
            (Path(sd) / FILE).write_text(json.dumps(b["rules"], ensure_ascii=False, indent=1))
        except OSError:
            pass
    e.__dict__["_rulebook"] = b
    return b


def mode(e, why: str) -> str:
    """Режим ворот для этой причины отказа: 'soft' — учебная ставка вместо отказа; 'half' — размер ×0,5 и тень полного
    размера; 'hard' — отказ; '' — не ворота. Без живого состояния (прогон на истории) HALF — тоже 'half'."""
    if os.getenv("RULEBOOK", "on").lower() in ("off", "0", "no"):
        return ""
    k = key_of(why)
    if not k:
        return ""
    dflt = "half" if k in HALF else "hard"
    if k in DATA_FIRST_MAIN and not hasattr(e, "arena_names"):
        dflt = "hard"                      # основной: серия — по данным (опись №10), без состояния — жёстко
        # 05.12 аудитор + режим обучения («да» Станислава 08:29 UTC: «быстрее и больше сделок, в реальном бою»):
        # на демо в учебном режиме серия на основном — ×0,5 с тенью (правило 8), вне режима — как было
        from . import learning
        if learning.on():
            return "half"
    try:
        m = (_book(e)["rules"].get(k) or {}).get("mode", dflt)
        return m if m in ("soft", "hard", "half") else "hard"
    except Exception:  # noqa: BLE001 — свод не должен мешать торговле
        return dflt


def text(state_dir) -> str:
    try:
        d = json.loads((Path(state_dir) / FILE).read_text())
    except (OSError, ValueError):
        return ""
    parts = []
    for v in d.values():
        if v.get("mode") == "half":
            parts.append(f"{v['name']}: размер ×0,5 + тень (тени {v['n']}, {v['avg_pct']:+.2f}%)")
            continue
        if v.get("mode") == "law":
            tail = " — тени в плюсе: довод для карточки Станиславу" if v.get("card") else ""
            parts.append(f"{v['name']}: закон, жёстко (тени {v['n']}, {v['avg_pct']:+.2f}%){tail}")
        else:
            parts.append(f"{v['name']}: {'мягко' if v['mode'] == 'soft' else 'жёстко'} (тени {v['n']}, {v['avg_pct']:+.2f}%)")
    return "📜 Живой свод правил: " + "; ".join(parts) if parts else ""
