"""Эффективность каждой сделки: сколько взяли из того, что реально можно было взять (Станислав 01.12:
«мозг должен драться за каждую сделку… сколько максимальной прибыли можно было выжать и сколько достали — разницу
в обучение, мозг на этом учится»).

Мерило — не идеальная вершина (её не взять никому, равнение на неё учит пересиживать), а РЕАЛИСТИЧНЫЙ выход:
вести позицию скользящим стопом TRAIL диапазонов от лучшей точки. Окно — сама сделка плюс 6 и 24 ч после выхода.
  взяли      — ход цены от средней входа до выхода, % (без комиссий, чтобы сравнивать с ходом рынка);
  лучшее     — лучший ход внутри сделки (MFE);
  достижимо  — max(взяли, лучшее в окне − TRAIL диапазонов);
  недобрали  — достижимо − взяли, в % и $ (это и есть «упущенная прибыль», которую можно было взять);
  захват     — взяли / лучшее внутри сделки.
Вердикт (один, главный):
  «не надо было входить» — цена почти не ходила в нашу сторону (< 0.5 диап.) и сделка в минусе: проблема входа;
  «отдали прибыль»       — была в плюсе ≥ 1 диап. и отдали больше, чем отдал бы скользящий стоп: ведение;
  «вышли рано»           — после выхода цена ушла ещё ≥ 1 диап. в нашу сторону (виден через 6/24 ч): выход;
  «выход спас»           — закрыли в минусе, а через сутки было бы ещё хуже ≥ 1 диап.: стоп сработал по делу;
  «взяли хорошо»         — недобрали < 0.5 диап. или захват ≥ 60%;
  «нормально»            — всё остальное.
Три шага: при закрытии (то, что видно сразу), через 6 ч и через 24 ч (куда пошёл рынок). Каждый шаг — строка в
<state>/efficiency.csv, опыт в журнал «ситуация → действие → исход», а книга (Book) показывает его мозгу перед
похожим решением: в плане сделки, в размышлении через Claude и в ширине скользящего стопа ведущего (pilot.py).
"""
from __future__ import annotations

import csv
import json
import os
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

TRAIL = 1.5                     # реалистичный выход: скользящий стоп 1.5 диапазона от лучшей точки (как у ведущего)
STAGES = ((6, "через 6 ч"), (24, "через 24 ч"))
LESSON = {
    "не надо было входить": "цена не пошла в нашу сторону ни на полдиапазона — ошибка входа, а не ведения: "
                            "ждать подтверждения или пропускать такие входы",
    "отдали прибыль": "были в хорошем плюсе и отдали больше, чем отдал бы скользящий стоп: на +2 диап. фиксировать "
                      "половину, остаток вести скользящим — мозг ужимает скользящий стоп этому боту",
    "вышли рано": "после выхода рынок ушёл дальше в нашу сторону: остаток надо было вести скользящим стопом, "
                  "а не закрывать целиком — мозг расширяет скользящий стоп этому боту",
    "выход спас": "выход в минус оказался верным: дальше было бы хуже — правило выхода работает, менять не нужно",
    "взяли хорошо": "взяли почти всё, что реально можно было взять — так и вести",
    "нормально": "разница с достижимым небольшая — копим статистику",
}
FIX = {"не надо было входить": "вход", "отдали прибыль": "ведение", "вышли рано": "выход",
       "выход спас": "никто", "взяли хорошо": "никто", "нормально": "никто"}


def _f(x, d=0.0) -> float:
    try:
        return float(x) if x not in (None, "") else d
    except (TypeError, ValueError):
        return d


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t or 0, timezone.utc).isoformat(timespec="minutes")


def _ts(s) -> float:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def is_dust(g: dict) -> bool:
    """Сделка меньше минимальной заявки — пыль (paper.MIN_OPEN_USD): не оценка стратегии."""
    from .paper import MIN_OPEN_USD
    usd = _f(g.get("usd") if "usd" in g else g.get("usd_max"))
    return 0 < usd < MIN_OPEN_USD


def grade(rec: dict, post: dict | None = None, stage: str = "при закрытии") -> dict:
    """Оценка сделки по записи tradedb. post — что цена сделала после выхода, доли от цены выхода в нашу сторону:
    {"best": лучший ход, "last": где сейчас (конец окна)}; None — рынок после выхода ещё не видели."""
    sgn = 1 if rec.get("side") == "лонг" else -1
    avg, ex = _f(rec.get("avg_entry")), _f(rec.get("exit_price"))
    atr = _f((rec.get("context") or {}).get("atr_pct")) or 0.01
    ins = rec.get("inside") or {}
    got = sgn * (ex / avg - 1) if avg and ex else _f(rec.get("pnl_pct"))
    mfe = max(_f(ins.get("mfe_pct")), got, 0.0)
    mae = min(_f(ins.get("mae_pct")), got, 0.0)
    best_win = mfe
    post_best = post_last = None
    if post:
        post_best, post_last = _f(post.get("best")), _f(post.get("last"))
        best_win = max(mfe, got + post_best)
    reach = max(got, best_win - TRAIL * atr)
    left = max(reach - got, 0.0)
    cap = got / mfe if mfe >= 0.25 * atr else None
    size = _f(rec.get("usd_max"))
    if mfe < 0.5 * atr and got < 0:
        v = "не надо было входить"
    elif mfe >= atr and mfe - got > (TRAIL + 0.25) * atr:
        v = "отдали прибыль"
    elif post is not None and post_best >= atr and got > -0.25 * atr:
        v = "вышли рано"
    elif post is not None and got < 0 and post_last is not None and post_last <= -atr:
        v = "выход спас"
    elif left < 0.5 * atr or (cap is not None and cap >= 0.6):
        v = "взяли хорошо"
    elif post is not None and post_best >= atr:
        v = "вышли рано"                        # стоп выбил перед ходом в нашу сторону
    else:
        v = "нормально"
    return {"id": str(rec.get("id")), "bot": rec.get("bot"), "base": (rec.get("base") or rec.get("bot") or "").split("·")[0],
            "coin": rec.get("coin"), "side": rec.get("side"), "stage": stage, "atr": round(atr, 5),
            "got": round(got, 5), "mfe": round(mfe, 5), "mae": round(mae, 5), "reach": round(reach, 5),
            "left": round(left, 5), "left_atr": round(left / atr, 2), "capture": None if cap is None else round(cap, 3),
            "left_usd": round(left * size, 2), "pnl": _f(rec.get("pnl")), "usd": size,
            "post_best": None if post_best is None else round(post_best, 5),
            "post_last": None if post_last is None else round(post_last, 5),
            "verdict": v, "fix": FIX[v], "lesson": LESSON[v], "hold_h": _f(rec.get("hold_h"))}


def _pct(x) -> str:
    return "—" if x is None else f"{x:+.2%}"


def _usd(x: float) -> str:
    return f"{x:+,.2f}$"


def story(rec: dict, g: dict, plan: dict | None = None, hint: str = "") -> str:
    """Полное обоснование мозга по закрытой сделке, по плоскостям и отрезкам времени (Станислав 01.12: «каждый отдел
    даёт своё обоснование, мозг — своё; как сражался и почему прибыль такая, а не другая»)."""
    side = "лонг" if rec.get("side") == "лонг" else "шорт"
    ctx = rec.get("context") or {}
    br = rec.get("brain_review") or {}
    les = rec.get("lesson") or {}
    iq = rec.get("inquest") or {}
    fills = rec.get("fills") or []
    adds = [f for f in fills if f.get("action") == "добор"]
    rg = {1: "рост", -1: "падение", 0: "без направления"}.get(ctx.get("regime"), "?")
    L = [f"🧠 Сделка №{rec.get('id')} · {rec.get('bot')} · {side} {rec.get('coin')} · итог {_usd(_f(rec.get('pnl')))} "
         f"({_pct(rec.get('pnl_pct'))} к вложенным {_f(rec.get('usd_max')):,.0f}$), держали {_f(rec.get('hold_h')):.1f} ч",
         "",
         "1) До входа — что видели:",
         f"   монета {_pct(ctx.get('coin_24h'))} за сутки и {_pct(ctx.get('coin_7d'))} за неделю, BTC {_pct(ctx.get('btc_24h'))} "
         f"и {_pct(ctx.get('btc_7d'))}; режим монеты — {rg}; волатильность {_f(ctx.get('atr_pct')):.2%} в час (1 диапазон)",
         f"   бот вошёл, потому что: {(rec.get('reason_in') or 'сигнал бота')[:180]}",
         f"   слово мозга на входе: {(rec.get('brain_in') or 'без записи')[:320]}"]
    if plan:
        L.append(f"   план {plan.get('id')}: критик — {'; '.join(plan.get('critic') or []) or 'без возражений'}")
    if hint:
        L.append(f"   опыт, который мозг видел: {hint}")
    L += ["", "2) Внутри сделки — как вели:",
          f"   лучшая точка {_pct(g['mfe'])}, худшая {_pct(g['mae'])} от средней входа"
          + (f"; доборов {len(adds)}: " + ", ".join(f"{(f.get('time_utc') or '')[5:16]} по {f.get('price')}" for f in adds[:5])
             if adds else "; без доборов")]
    if plan:
        acted = [f"{k} — {'сделал' if f.get('acted') or plan.get('act') else 'в тени (записал, что сделал бы)'}"
                 for k, f in plan.get("fired", {}).items()]
        L.append(f"   ситуации: {', '.join(plan.get('sit_seen', {})) or 'обычная'}; решения мозга по ходу: "
                 + ("; ".join(acted) if acted else "держал — правила ведения не срабатывали"))
    L.append(f"   вышли, потому что: {(rec.get('reason_out') or '—')[:180]}")
    cap = f" (захват {g['capture']:.0%} лучшего хода)" if g.get("capture") is not None and g["got"] > 0 else ""
    L += ["", "3) Почему прибыль именно такая:",
          f"   взяли {_pct(g['got'])} хода цены{cap}; реально достижимо было {_pct(g['reach'])} — если вести скользящим стопом "
          f"{TRAIL:g} диап. от лучшей точки; недобрали {g['left']:.2%} ≈ {g['left_usd']:,.2f}$ ({g['left_atr']:.1f} диап.)",
          f"   вердикт: «{g['verdict']}», звено: {g['fix']}"]
    if br.get("desks"):
        L += ["", "4) Что сказал каждый отдел:"]
        for name, d in br["desks"].items():
            sc = _f(d.get("score"))
            L.append(f"   {name}: {'за' if sc > 0.1 else 'против' if sc < -0.1 else 'нейтрально'} ({sc:+.1f}) — {d.get('note', '')}")
        if br.get("verdict"):
            L.append(f"   сводка отделов: {br['verdict']} (итог {_f(br.get('total')):+.2f}, режим: {br.get('regime', '?')})")
    if iq.get("lesson") and _f(iq.get("pnl")) < 0:
        L.append(f"   разбор причин: {iq['lesson']}" + (f"; надо было: {iq['todo']}" if iq.get("todo") else ""))
    L += ["", "5) Вывод мозга:",
          f"   {g['lesson'][:1].upper()}{g['lesson'][1:]}."]
    if g["verdict"] == "отдали прибыль" and g["base"] in ("grid", "ladder", "dca"):
        L.append("   у этого бота лоты, половину не закрыть: защищать плюс переносом стопа в безубыток и не доливать "
                 "против хода, когда позиция уже отдала лучшую точку")
    bad = g["verdict"] in ("не надо было входить", "отдали прибыль", "вышли рано")
    if les.get("lesson") and les["lesson"] != iq.get("lesson"):
        if bad and "шибки нет" in les["lesson"]:
            L.append(f"   разбор правил считает: «{les['lesson']}» — мозг не согласен: правила соблюдены, но реально "
                     f"достижимо было {_pct(g['reach'])}, а взяли {_pct(g['got'])}; правило, которое так ведёт, и есть ошибка")
        else:
            L.append(f"   разбор правил: {les['lesson']}")
    L.append("   Через 6 и 24 ч сверю, куда пошёл рынок после выхода, и допишу в обучение.")
    return "\n".join(L)


def important(rec: dict, g: dict, book: "Book | None" = None, usd: float = 20.0) -> str:
    """Почему эту сделку стоит показать в чате (пусто — только в журнал): крупная, крупный минус, много недобрали,
    повторяется (тот же бот и тот же вердикт 3+ раз за сутки)."""
    pnl = _f(rec.get("pnl"))
    if pnl <= -usd:
        return f"крупный минус {_usd(pnl)}"
    if g["left_usd"] >= usd:
        return f"недобрали ≈{g['left_usd']:,.0f}$"
    if abs(pnl) >= usd or _f(rec.get("usd_max")) >= 50 * usd:
        return "крупная сделка"
    if book is not None and g["verdict"] not in ("взяли хорошо", "нормально", "выход спас"):
        t = max((x.get("t", 0) for x in book.last.values()), default=0)
        same = [x for x in book.rows(g["base"], since=t - 86400) if x["verdict"] == g["verdict"]]
        if len(same) >= 3:
            return f"повтор: «{g['verdict']}» у {g['base']} {len(same)}-й раз за сутки"
    return ""


def journal(state_dir, now: float, text: str) -> None:
    """Полный журнал обоснований: <state>/journal/ГГГГ-ММ-ДД.md — каждая сделка, каждый пересмотр."""
    if state_dir is None:
        return
    try:
        d = Path(state_dir) / "journal"
        d.mkdir(parents=True, exist_ok=True)
        with (d / f"{_iso(now)[:10]}.md").open("a") as fh:
            fh.write(f"### {_iso(now)}\n\n```\n{text}\n```\n\n")
    except OSError as e:
        print(f"journal write failed: {e}", flush=True)


def review_text(rec: dict, g: dict, prev: str | None) -> str:
    ch = "" if not prev or prev == g["verdict"] else f" (было «{prev}»)"
    return (f"🔁 Пересмотр сделки №{rec.get('id')} {rec.get('bot')} {rec.get('coin')} {g['stage']}: после выхода лучший ход "
            f"в нашу сторону {_pct(g['post_best'])}, сейчас {_pct(g['post_last'])}. Взяли {_pct(g['got'])}, достижимо было "
            f"{_pct(g['reach'])}, недобрали ≈{g['left_usd']:,.2f}$ → «{g['verdict']}»{ch}. {g['lesson'][:1].upper()}{g['lesson'][1:]}. "
            "Записано в обучение.")


def save_min_s() -> float:
    """Минимальный интервал записи больших файлов состояния (efficiency.json, plans.json), секунды."""
    try:
        return float(os.getenv("STATE_SAVE_MIN_S", "20"))
    except ValueError:
        return 20.0


HEAD = ["time_utc", "id", "bot", "base", "coin", "side", "stage", "got", "mfe", "mae", "reach", "left", "left_atr",
        "capture", "left_usd", "pnl", "post_best", "post_last", "verdict", "fix", "lesson"]


class Book:
    """Книга эффективности: каждая сделка на трёх шагах, итог по ботам, подсказка мозгу перед похожим решением."""

    def __init__(self, state_dir: Path | None, persist: bool = True):
        self.dir = Path(state_dir) if state_dir else None
        self.persist = persist and self.dir is not None
        self.pending: dict[str, dict] = {}      # id → {rec (сжатая), t_out, done: [часы], verdict}
        self.last: dict[str, dict] = {}          # id → последняя оценка (для статистики), не больше 500
        if self.persist:
            try:
                d = json.loads((self.dir / "efficiency.json").read_text())
                self.pending, self.last = d.get("pending", {}), d.get("last", {})
            except (OSError, ValueError):
                pass

    def save(self, force: bool = False) -> None:
        """03.12: не чаще раза в SAVE_MIN_S секунд. Арена закрывает сотни сделок за минуту, а файл весит ~4 МБ:
        запись на каждое закрытие остановила цикл на 16 минут (12:09 UTC). Остальное дописывает flush()."""
        if not self.persist:
            return
        now = time.monotonic()
        if not force and now - getattr(self, "_saved_at", float("-inf")) < save_min_s():
            self._dirty = True
            return
        self._saved_at, self._dirty = now, False
        for k in list(self.last)[:-500]:
            self.last.pop(k, None)
        try:
            tmp = self.dir / "efficiency.tmp"
            tmp.write_text(json.dumps({"pending": self.pending, "last": self.last}, ensure_ascii=False))
            tmp.replace(self.dir / "efficiency.json")
        except OSError as e:
            print(f"efficiency.json write failed: {e}", flush=True)

    def flush(self) -> None:
        """Отложенная запись: движок зовёт после каждой свечи, пишет, только если есть изменения и прошёл интервал."""
        if getattr(self, "_dirty", False):
            self.save()

    def _row(self, now: float, g: dict) -> None:
        if not self.persist:
            return
        p = self.dir / "efficiency.csv"
        try:
            new = not p.exists()
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(HEAD)
                w.writerow([_iso(now)] + ["" if g.get(k) is None else g.get(k) for k in HEAD[1:]])
        except OSError as e:
            print(f"efficiency.csv write failed: {e}", flush=True)

    def _learn(self, now: float, g: dict, scope: str) -> None:
        self.last[g["id"]] = dict(g, t=now)
        self._row(now, g)
        if self.persist:
            from . import playbook
            playbook.record(self.dir, now, scope, f"{g['base']} {g['side']}: {g['verdict']} ({g['stage']})",
                            "как вели сделку", True, -g["left_usd"], g["lesson"][:120])

    def add(self, rec: dict, now: float, scope: str = "основной") -> dict:
        g = grade(rec)
        if is_dust(g):
            return g                           # пыль не оценивается и не учит (см. rows)
        keep = {k: rec.get(k) for k in ("id", "bot", "base", "coin", "side", "avg_entry", "exit_price", "pnl", "pnl_pct",
                                         "usd_max", "inside", "context", "close_utc", "hold_h")}
        self.pending[str(rec.get("id"))] = {"rec": keep, "t_out": _ts(rec.get("close_utc")) or now, "done": [],
                                            "verdict": g["verdict"], "scope": scope}
        self._learn(now, g, scope)
        self.save()
        return g

    def tick(self, hist: dict, now: float) -> list[tuple[dict, dict, str]]:
        """Раз в час: сделкам, у которых прошло 6 / 24 ч после выхода, — пересмотр по свечам после выхода."""
        out = []
        for k, item in list(self.pending.items()):
            rec, t_out = item["rec"], item["t_out"]
            for h, name in STAGES:
                if h in item["done"] or now < t_out + h * 3600:
                    continue
                bars = [b for b in hist.get(rec["coin"], []) if t_out < b.t <= t_out + h * 3600]
                item["done"].append(h)
                ex = _f(rec.get("exit_price"))
                if not bars or not ex:
                    continue
                sgn = 1 if rec.get("side") == "лонг" else -1
                best = max(b.high for b in bars) if sgn > 0 else min(b.low for b in bars)
                g = grade(rec, {"best": sgn * (best / ex - 1), "last": sgn * (bars[-1].close / ex - 1)}, name)
                prev = item.get("verdict")
                item["verdict"] = g["verdict"]
                self._learn(now, g, item.get("scope", "основной"))
                out.append((rec, g, prev))
            if all(h in item["done"] for h, _ in STAGES):
                del self.pending[k]
        if out:
            self.save()
        return out

    # ---------- что мозг видит перед решением ----------
    def rows(self, base: str | None = None, side: str | None = None, since: float = 0.0) -> list[dict]:
        """04.12 (вызов №629, ветка загрузки): пылевые сделки (вложено меньше минимальной заявки, MIN_OPEN_USD) —
        след сломанного размера (ноги пар по $0,1), а не стратегии: по ним бота не судят. Мозг выключил sch_pairs_rev
        правом П-69 по «9 из 9 не надо было входить» — все девять были пылью. Одна точка для всех, кто читает оценки."""
        return [g for g in self.last.values() if (base is None or g["base"] == base)
                and (side is None or g["side"] == side) and g.get("t", 0) >= since and not is_dust(g)]

    def stats(self, rows: list[dict]) -> dict:
        if not rows:
            return {"n": 0}
        caps = [g["capture"] for g in rows if g.get("capture") is not None]
        c = Counter(g["verdict"] for g in rows)
        got, reach = sum(g["got"] for g in rows), sum(g["reach"] for g in rows)
        return {"n": len(rows), "capture": sum(caps) / len(caps) if caps else None,
                "of_reach": got / reach if reach > 0 else None,
                "left_usd": sum(g["left_usd"] for g in rows), "left_atr": sum(g["left_atr"] for g in rows) / len(rows),
                "verdicts": c, "early": c["вышли рано"] / len(rows), "late": c["отдали прибыль"] / len(rows),
                "wrong": c["не надо было входить"] / len(rows)}

    def hold(self, base: str) -> float | None:
        """Сколько бот обычно держит прибыльную сделку до результата, ч (медиана, нужно 5+)."""
        hs = sorted(g.get("hold_h") or 0 for g in self.rows(base) if g.get("pnl", 0) > 0 and g.get("hold_h"))
        return hs[len(hs) // 2] if len(hs) >= 5 else None

    def trail(self, base: str, default: float = TRAIL) -> float:
        """Ширина скользящего стопа, которой мозг ведёт этого бота: учится на «вышли рано» / «отдали прибыль».
        Нужно 10+ сделок; шаг 0.5 диап.; границы 1.0–2.5."""
        s = self.stats(self.rows(base))
        if s["n"] < 10:
            return default
        d = s["early"] - s["late"]
        if d > 0.2:
            return min(default + 0.5, 2.5)
        if d < -0.2:
            return max(default - 0.5, 1.0)
        return default

    def hint(self, base: str, side: str | None = None) -> str:
        s = self.stats(self.rows(base, side))
        if s["n"] < 3:
            return ""
        top = s["verdicts"].most_common(1)[0]
        of = f"брали {s['of_reach']:.0%} достижимого, " if s.get("of_reach") is not None else ""
        return (f"по прошлым {s['n']} сделкам {base}{' ' + side if side else ''}: {of}"
                f"оставляли в среднем {s['left_atr']:.1f} диап. (всего ≈{s['left_usd']:,.0f}$), чаще всего «{top[0]}» "
                f"({top[1]} из {s['n']}) → {LESSON[top[0]].split(':')[0]}; скользящий стоп веду в {self.trail(base):g} диап.")

    def text(self, label: str = "", now: float | None = None) -> str:
        rows = list(self.last.values())
        if not rows:
            return f"🎯 Эффективность сделок{label}: оценок ещё нет (первая — при закрытии сделки)."
        now = now or max(g.get("t", 0) for g in rows)
        day = 86400
        s_all = self.stats(rows)
        t, y = self.stats(self.rows(since=now - day)), self.stats([g for g in rows if now - 2 * day <= g.get("t", 0) < now - day])

        def of(s):
            return f"{s['of_reach']:.0%}" if s.get("n") and s.get("of_reach") is not None else "—"
        out = [f"🎯 Эффективность сделок{label} (взяли / реально достижимое, оценок {s_all['n']}): всего {of(s_all)}, "
               f"за сутки {of(t)}, сутками раньше {of(y)}; недобрали всего ≈{s_all['left_usd']:,.0f}$"]
        for b in sorted({g["base"] for g in rows}):
            s = self.stats(self.rows(b))
            v = ", ".join(f"{k} {n}" for k, n in s["verdicts"].most_common(3))
            out.append(f"   {b}: {s['n']} оценок, {of(s)} достижимого, недобрали ≈{s['left_usd']:,.0f}$; {v}; "
                       f"скользящий {self.trail(b):g} диап.")
        return "\n".join(out)
