"""Справка мозгу перед каждым входом: два отчёта — риск-офиса и Центра обучения (просьба Станислава 01.12.2026).

Поток данных, как договорились:
  бот присылает заявку с обоснованием → мозг проверяет правила (brain._check_open) →
  мозг запрашивает два отчёта:
    • риск-офис: какая сейчас ситуация на рынке (книга ситуаций) и не против ли она заявки; во что обойдётся эта
      позиция в худших 5% из 2000 сценариев на сутки, в % счёта;
    • Центр обучения: чем кончались ПОХОЖИЕ сделки этого бота — та же сторона, тот же режим рынка
      (волатильность × направление BTC) и тот же тип входа (по тренду / против / без тренда). Источники: закрытые
      сделки бумаги (основной портфель и арена, база tradedb) и тренажёр на году истории (с запасом ×0.5 —
      история не прогноз). Бумага главнее истории, когда по бумаге уже 20+ похожих сделок.
  → мозг решает с их учётом → решение и оба отчёта пишутся в dossiers.csv (оттуда в brain.db), а после закрытия
    сделка снова попадает в базу — круг замыкается: каждая новая сделка становится опытом для следующей.

Права (принцип: обучение может только осторожничать, никогда не раздувать ставку):
  • арена, копии *_kb и *_brain: «против» → размер ×0.5, «сильно против» → отказ;
  • основной портфель: с 01.12 мозг применяет оба отчёта (урезать ×0.5 или отказать), BRAIN_MAIN_GATES=off — только запись.
Отчёты строятся из кэша (база перечитывается раз в час), заявку не задерживают.
"""
from __future__ import annotations

import csv
import math
import os
from datetime import datetime, timezone
from pathlib import Path

MIN_SIMILAR = 20          # похожих сделок, чтобы говорить «за» / «против»
T_AGAINST = -1.5          # t-статистика среднего итога: ниже — «против»
T_STRONG = -3.0           # и при MIN_STRONG+ сделках — «сильно против» (отказ)
MIN_STRONG = 40
T_FOR = 1.5
HIST_W = 0.5              # вес сделки тренажёра на истории
RELOAD_S = 3600
DOSSIER_HEAD = ["time_utc", "bot", "coin", "side", "asked_usd", "approved_usd", "verdict", "why",
                "learn_verdict", "learn_n", "learn_src", "learn_win", "learn_mean_pct", "learn_t",
                "situation", "situation_reaction", "situation_against", "scen_worst5_pct", "scen_worst5_usd", "applied",
                "decision_id", "reasoning"]


def _f(x) -> float | None:
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def bucket(side: str, regime: int | None, atr: float | None, btc_24h: float | None) -> tuple[str, str, str]:
    from .desks import entry_kind, regime_bucket
    return side, regime_bucket(atr, btc_24h), entry_kind(side, regime)


# ---------- память Центра обучения ----------
class Memory:
    """Закрытые сделки, разложенные по корзинам «база бота × сторона × режим рынка × тип входа»."""

    def __init__(self):
        self.groups: dict[tuple, dict[str, list[float]]] = {}
        self.last: dict[tuple, list[dict]] = {}     # последние закрытые сделки бумаги в корзине — для напоминания
        self.loaded = -1e18

    def add(self, base: str, side: str, rg: str, kind: str, pnl_pct: float, src: str) -> None:
        g = self.groups.setdefault((base, side, rg, kind), {"бумага": [], "история": []})
        g[src].append(pnl_pct)

    def add_rec(self, rec: dict) -> None:
        """Закрытая сделка из tradedb.build — в память сразу при закрытии (01.12: мозг учится в моменте)."""
        pct, ctx = _f(rec.get("pnl_pct")), rec.get("context") or {}
        if pct is None or not rec.get("base"):
            return
        reg = _f(ctx.get("regime"))
        side, rg, kind = bucket(rec.get("side", "лонг"), int(reg) if reg is not None else None,
                                _f(ctx.get("atr_pct")), _f(ctx.get("btc_24h")))
        self.add(rec["base"], side, rg, kind, pct, "бумага")
        self.remember(rec["base"], side, rg, kind, {**rec, "brain_in": rec.get("brain_in", "")})
        self.fresh = getattr(self, "fresh", 0) + 1

    def remember(self, base: str, side: str, rg: str, kind: str, r: dict) -> None:
        lst = self.last.setdefault((base, side, rg, kind), [])
        lst.append({"id": r.get("id", ""), "close_utc": r.get("close_utc", ""), "coin": r.get("coin", ""),
                    "pnl_pct": _f(r.get("pnl_pct")), "brain_in": (r.get("brain_in") or "")[:300]})
        lst.sort(key=lambda x: x["close_utc"])
        del lst[:-3]

    def load(self, paper_dirs: list[Path], history_csv: Path | None) -> "Memory":
        self.groups, self.last = {}, {}
        for d in paper_dirs:
            try:
                with (Path(d) / "index.csv").open(newline="") as fh:
                    rows = list(csv.DictReader(fh))
            except OSError:
                continue
            main = Path(d).parent.name != "arena"          # Mercury 2.0: сделки основного до v2 — не память v2
            if main:
                from . import epoch
                e0 = epoch.main_since_iso()
            for r in rows:
                pct = _f(r.get("pnl_pct"))
                if pct is None or not r.get("base"):
                    continue
                if main and (r.get("close_utc") or "") <= e0:   # закрытия в саму минуту перехода — позиции v1
                    continue
                reg = _f(r.get("regime"))
                side, rg, kind = bucket(r.get("side", "лонг"), int(reg) if reg is not None else None,
                                        _f(r.get("atr_pct")), _f(r.get("btc_24h")))
                self.add(r["base"], side, rg, kind, pct, "бумага")
                self.remember(r["base"], side, rg, kind, r)
        if history_csv is not None:
            try:
                with Path(history_csv).open(newline="") as fh:
                    for r in csv.DictReader(fh):
                        pct = _f(r.get("pnl_pct"))
                        if pct is not None and r.get("base") and r.get("regime") and r.get("entry_kind"):
                            self.add(r["base"], r.get("side", "лонг"), r["regime"], r["entry_kind"], pct, "история")
            except OSError:
                pass
        return self


def _stats(xs: list[float]) -> dict:
    n = len(xs)
    if not n:
        return {"n": 0, "win": 0.0, "mean": 0.0, "t": 0.0, "losses": 0}
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1)) if n > 1 else 0.0
    t = m / (sd / math.sqrt(n)) if sd > 0 else 0.0
    return {"n": n, "win": sum(1 for x in xs if x > 0) / n, "mean": m, "t": t,
            "losses": sum(1 for x in xs if x < 0)}


def learning_report(mem: Memory | None, base: str, side: str, rg: str, kind: str) -> dict:
    """Отчёт Центра обучения по похожим сделкам. verdict: за / против / сильно против / неясно / мало опыта."""
    g = (mem.groups.get((base, side, rg, kind)) if mem else None) or {"бумага": [], "история": []}
    p, h = _stats(g["бумага"]), _stats(g["история"])
    prev = (mem.last.get((base, side, rg, kind)) or []) if mem else []
    out = {"bucket": f"{side}, {rg}, {kind.split(' ', 1)[-1]}", "paper": p, "history": h,
           "reminder": prev[-1] if prev else None}
    if p["n"] >= MIN_SIMILAR:
        s, src = p, "бумага"
    elif h["n"] * HIST_W >= MIN_SIMILAR:
        # история с запасом: средний итог вдвое меньше, уверенность как у вдвое меньшей выборки
        s = dict(h, mean=h["mean"] * HIST_W, t=h["t"] * math.sqrt(HIST_W), n=h["n"])
        src = "история"
    else:
        out.update(verdict="мало опыта", src="—", n=p["n"] + h["n"], win=None, mean=None, t=None)
        return out
    verdict = "неясно"
    if s["t"] <= T_STRONG and s["n"] >= MIN_STRONG:
        verdict = "сильно против"
    elif s["t"] <= T_AGAINST and s["mean"] < 0:
        verdict = "против"
    elif s["t"] >= T_FOR and s["mean"] > 0:
        verdict = "за" if s["losses"] else "неясно: убытков ещё не было"
    out.update(verdict=verdict, src=src, n=s["n"], win=s["win"], mean=s["mean"], t=s["t"])
    return out


def learning_text(rep: dict) -> str:
    if rep["verdict"] == "мало опыта":
        return f"обучение: похожих сделок {rep['n']} ({rep['bucket']}) — мало опыта"
    return (f"обучение: «{rep['verdict']}» — похожих {rep['n']} ({rep['src']}; {rep['bucket']}), "
            f"в плюс {rep['win']:.0%}, в среднем {rep['mean']:+.2%}")


def _decision_id(brain_in: str) -> str:
    import re
    m = re.search(r"(А?М-[0-9]{4}-[0-9]{4}-[^ :]+)", brain_in or "")
    return m.group(1) if m else ""


def reminder_text(rep: dict) -> str:
    """Напоминание Центра обучения мозгу: что было в прошлый раз в такой же ситуации."""
    prev = rep.get("reminder")
    if not prev or prev.get("pnl_pct") is None:
        return ""
    did = _decision_id(prev.get("brain_in", ""))
    return (f"в прошлый раз в такой же ситуации ({rep['bucket']}) — сделка №{prev['id']} {prev['coin']}"
            + (f", моё решение {did}" if did else "") + f" — итог {prev['pnl_pct']:+.2%}")


def answer(rep: dict, verdict: str, applied: bool, may_apply: bool) -> str:
    """Ответ мозга на напоминание и на отчёт обучения: почему всё равно вхожу, урезаю или отказываюсь."""
    prev = rep.get("reminder")
    v = rep["verdict"]
    if verdict == "отклонено" and not applied:
        return "вход не состоялся по правилам — опыт всё равно пишу в базу (виртуальная сделка)"
    if applied:
        return "учёл: похожие сделки в среднем убыточны — поэтому " + (
            "отказываюсь" if verdict == "отклонено" else "размер урезан вдвое")
    if v in ("против", "сильно против") and not may_apply:
        return ("вижу, что похожие сделки в среднем убыточны, но право урезать по обучению у этого бота выключено "
                "(BRAIN_MAIN_GATES=off) — вхожу по правилам бота и отмечаю это в разборе")
    if prev and prev.get("pnl_pct") is not None and prev["pnl_pct"] < 0:
        if v == "за":
            return (f"прошлый раз был минус, но по всем {rep['n']} похожим итог в плюс ({rep['mean']:+.2%}) — "
                    f"один случай не закономерность, вхожу")
        return ("прошлый раз был минус, закономерности пока нет (" + v + ") — вхожу обычным размером, "
                "итог этой сделки решит, урезать ли такие входы")
    if v == "за":
        return f"похожие сделки в среднем в плюс ({rep['mean']:+.2%} на {rep['n']}) — вхожу уверенно, но размер не раздуваю"
    if v == "мало опыта":
        return "похожих сделок почти нет — это новый опыт, вхожу по правилам бота и запишу итог"
    return "закономерности пока нет — вхожу по правилам бота"


def explain(did: str, verdict: str, why: str, learn: dict, risk: dict | None, applied: bool,
            may_apply: bool) -> tuple[str, str]:
    """Обоснование решения мозга: полное (в паспорт сделки, одной строкой) и для Telegram (по пунктам).
    Мозг рассуждает вслух: что проверил по правилам, что сказал Центр обучения, что сказал риск-офис,
    что было в прошлый раз в такой же ситуации — и почему, взвесив всё это, решил именно так."""
    rem = reminder_text(learn)
    ans = answer(learn, verdict, applied, may_apply)
    learn_line = learning_text(learn)
    parts = [("⚖️ правила", why), ("📚 " + learn_line.split(":", 1)[0], learn_line.split(":", 1)[1].strip())]
    if risk:
        parts.append(("🛡 риск", risk_text(risk).split(":", 1)[1].strip()))
    if rem:
        parts.append(("💭 помню", rem))
    parts.append(("✅ вывод", ans))
    full = f"решение {did}: {verdict}. " + ". ".join(f"{k.split(' ', 1)[1]}: {v}" for k, v in parts)
    short = f"{did} — {verdict}" + "".join(f"\n      {k}: {v}" for k, v in parts)
    return full, short


# ---------- риск-офис ----------
def risk_report(eng, bot: str, coin: str, sign: int, qty: float, price: float, kind: str | None = None,
                scen: bool = True) -> dict:
    """Ситуация на рынке и худшие 5% сценариев для позиции после заявки, в % счёта бота (арена) или портфеля."""
    out = {"situation": "", "reaction": "", "against": False, "worst5": None}
    try:
        from . import situations
        book = getattr(eng, "situ_book", None)
        if book is None and eng.persist:
            book = eng.situ_book = situations.load(eng.cfg.state_dir)
        row = (book or {}).get(kind or "")
        if kind:
            out["situation"] = row["title"] if row else situations.NAMES.get(kind, (kind, 0))[0]
            # 01.12 (обход Центра 22:04): направление ситуации знаем и без строки книги — по названию. Раньше шорт BNB
            # при «ширина рынка повернула вверх» шёл с голосом «вход не против движения», потому что книга советовала
            # не «закрыть», а «держать». Факт «против движения» — отдельно от совета книги.
            d = (row or {}).get("dir") or situations.NAMES.get(kind, ("", 0))[1]
            out["dir"] = d
            out["contra"] = bool(d) and d * sign < 0
        if row and row.get("dir"):
            # заявка против движения рынка, а книга по опыту советует такие позиции закрывать или разворачивать
            out["against"] = row["dir"] * sign < 0 and row.get("best") in ("закрыть", "развернуть")
            out["reaction"] = row.get("best") or ""
    except Exception as e:  # noqa: BLE001
        print(f"advisor situation error: {type(e).__name__}: {e}", flush=True)
    try:
        from . import scenarios
        sc = scenarios.get(eng) if scen else None
        if sc is not None:
            acc = eng.account
            sl = acc.sleeves[bot]
            base = sl.equity(eng.prices) if getattr(eng, "loss_cap_sleeve", False) else acc.equity(eng.prices)
            pnl = scenarios.hold_pnl(sc, coin, sl.pos(coin).qty + qty, price)
            if pnl is not None and base > 0:
                out["worst5"] = scenarios._tail(pnl) / base
                out["worst5_usd"] = scenarios._tail(pnl)
    except Exception as e:  # noqa: BLE001
        print(f"advisor scenarios error: {type(e).__name__}: {e}", flush=True)
    try:
        # 04.12 риск-офис (stopcheck.py): где встанет золотой стоп этой позиции и сколько риска съедят издержки
        from . import pilot, stopcheck
        q1 = eng.account.sleeves[bot].pos(coin).qty + qty
        g = pilot.golden_stop(eng, bot, q1, price, None, coin) if q1 and price else None
        if g is not None and price:
            d = abs(price - g) / price
            if d > 0:
                dr = stopcheck.day_range((getattr(eng, "hist", None) or {}).get(coin))
                out["stop_dist"] = d
                out["stop_in_day"] = d / dr if dr else None
                out["cost_share"] = stopcheck.COST_RT / d
    except Exception as e:  # noqa: BLE001
        print(f"advisor stopcheck error: {type(e).__name__}: {e}", flush=True)
    return out


def risk_text(rep: dict) -> str:
    parts = []
    if rep["situation"]:
        parts.append(f"рынок: {rep['situation']}" + (f" (по книге «{rep['reaction']}»)" if rep["reaction"] else ""))
    if rep["against"]:
        parts.append("заявка против движения")
    if rep["worst5"] is not None:
        parts.append(f"худшие 5% за сутки {rep['worst5']:+.2%} счёта")
    if rep.get("stop_dist"):
        di = rep.get("stop_in_day")
        parts.append(f"стоп {rep['stop_dist']:.1%} от входа" + (f" ({di:.2f} суточного размаха)" if di else "")
                     + f", издержки {rep['cost_share']:.0%} риска")
    return "риск: " + ("; ".join(parts) if parts else "данных нет")


# ---------- мозг учится на итогах своих решений ----------
TRUST_MIN = 50            # проверок, после которых мозг судит, можно ли доверять отделу
SOURCES = ("обучение", "книга ситуаций", "сценарии", "решения мозга")


class Trust:
    """Доверие мозга к каждому источнику (01.12, принцип Станислава «мозг учится больше всех»).
    Каждая закрытая сделка — проверка: что говорил каждый отчёт на входе и что вышло.
      • обучение: «против» → сделка в минусе, «за» → в плюсе — попал; «неясно / мало опыта» не проверяется;
      • книга ситуаций: «вход против движения» → сделка в минусе — попала;
      • сценарии: убыток сделки не хуже худших 5% сценариев — не пробиты (норма ≤ 10% пробоев);
      • решения мозга: одобренный вход закрылся в плюс.
    Точность = (попал + 1) / (проверок + 2) — это экзамен источника, а не его вес: голос у каждого отдела свой
    и равный (Станислав 01.12). Если после TRUST_MIN проверок источник угадывает хуже монетки или его точность
    не растёт, табель роста (growth.py) зовёт Центр: правила этого отдела пересмотреть."""

    def __init__(self, state_dir: Path | None):
        self.path = Path(state_dir) / "brain_trust.json" if state_dir else None
        self.st = {k: {"hit": 0, "miss": 0} for k in SOURCES}
        if self.path:
            try:
                import json
                self.st.update(json.loads(self.path.read_text()))
            except (OSError, ValueError):
                pass

    def p(self, src: str) -> float:
        a = self.st.get(src) or {"hit": 0, "miss": 0}
        return (a["hit"] + 1) / (a["hit"] + a["miss"] + 2)

    def n(self, src: str) -> int:
        a = self.st.get(src) or {"hit": 0, "miss": 0}
        return a["hit"] + a["miss"]

    def trusted(self, src: str) -> bool:
        return self.n(src) < TRUST_MIN or self.p(src) >= 0.5

    def mark(self, src: str, hit: bool) -> None:
        self.st.setdefault(src, {"hit": 0, "miss": 0})["hit" if hit else "miss"] += 1

    def save(self) -> None:
        if not self.path:
            return
        try:
            import json
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.st, ensure_ascii=False))
            tmp.replace(self.path)
        except OSError as e:
            print(f"brain_trust write failed: {e}", flush=True)

    def text(self) -> str:
        return "точность отчётов: " + ", ".join(
            f"{s} {self.p(s):.0%}/{self.n(s)}" + ("" if self.trusted(s) else " ⚠️ хуже монетки — к Центру") for s in SOURCES)


CUT_MIN = int(os.getenv("BRAIN_CUT_MIN", "20"))   # урезанных сделок, после которых судим об источнике урезания


def cut_useful(trust: Trust, src: str) -> tuple[bool, str]:
    """02.12 (аудит): урезание полезно, если урезанные им сделки выигрывают реже, чем все решения мозга.
    На арене «ученик» урезал сделки, которые выиграли в 94% случаев, «решение мозга» — в 81%, при обычных 61%:
    они резали победителей. «Сценарии» (31%) и «волатильность» (20%) резали правильно."""
    k = f"урезания: {src}"
    n = trust.n(k)
    if n < CUT_MIN:
        return True, f"{n} урезанных сделок, судить рано"
    a = trust.st[k]
    cut_win = a["miss"] / n                       # mark(hit = сделка в минусе) → miss = урезанная сделка выиграла
    b = trust.st.get("решения мозга") or {"hit": 0, "miss": 0}
    nb = b["hit"] + b["miss"]
    base = b["hit"] / nb if nb else 0.5
    line = f"урезанные сделки выигрывают {cut_win:.0%} из {n}, обычные {base:.0%}"
    return cut_win < base, line


def check(trust: Trust, dec: dict, pnl: float) -> list[str]:
    """Сверка решения с итогом сделки. Возвращает строки «что мозг понял» для паспорта сделки."""
    out = []
    if not pnl:
        return out
    win = pnl > 0
    lv = dec.get("learn") or ""
    if lv in ("против", "сильно против", "за"):
        hit = (lv == "за") == win
        trust.mark("обучение", hit)
        out.append(f"обучение говорило «{lv}» — {'верно' if hit else 'ошиблось'}")
    if dec.get("against"):
        trust.mark("книга ситуаций", not win)
        out.append(f"книга ситуаций считала вход против движения — {'верно' if not win else 'ошиблась'}")
    w5 = dec.get("worst5_usd")
    if w5 is not None:
        ok = pnl >= w5
        trust.mark("сценарии", ok)
        out.append(f"сценарии: худшие 5% {w5:+,.0f}$, факт {pnl:+,.0f}$ — {'в пределах' if ok else 'ПРОБИТО'}")
    if dec.get("verdict") in ("одобрено", "урезано"):
        trust.mark("решения мозга", win)
        out.append(f"моё решение «{dec['verdict']}» — сделка {'в плюс' if win else 'в минус'}")
    if dec.get("verdict") == "урезано":
        # 01.12 (deputy.py): «одобренный вход в плюс» — это больше качество бота, чем мозга. Вклад мозга виден там,
        # где он вмешался: урезал — и сделка ушла в минус (верно) или в плюс (зря недобрал).
        trust.mark("урезания мозга", not win)
    for src in dec.get("cuts") or []:            # 02.12: экзамен каждого источника урезаний, даже пропущенного
        trust.mark(f"урезания: {src}", not win)
    from .deputy import score
    sc = score(trust, dec, pnl)
    if sc:
        out.append("спор отделов: " + "; ".join(sc))
    return out


# ---------- сама справка ----------
class Advisor:
    def __init__(self, eng):
        self.eng = eng
        self.mem: Memory | None = None
        self.ctx_cache: dict = {}
        self.logged: dict = {}
        self.decisions: dict[str, dict] = {}    # номер решения → что говорили отчёты (для проверки после закрытия)
        self.trust = Trust(eng.cfg.state_dir if eng.persist else None)

    def note(self, did: str, verdict: str, learn: dict, risk: dict | None, votes: list | None = None,
             cuts: list | None = None, advisory: list | None = None) -> None:
        self.decisions[did] = {"verdict": verdict, "learn": learn["verdict"], "cuts": cuts or [],
                               "advisory": advisory or [],
                               "against": bool(risk and risk.get("against")),
                               "worst5_usd": (risk or {}).get("worst5_usd"), "votes": votes or []}
        if len(self.decisions) > 5000:
            for k in list(self.decisions)[:1000]:
                del self.decisions[k]

    def _from_file(self, did: str) -> dict | None:
        """03.12: раньше на КАЖДОЕ закрытие без решения в памяти читался весь dossiers.csv (на арене 100+ МБ).
        Обвал BTC 05:10 UTC закрыл сотни позиций арены за минуту — цикл цен стоял 769 с, стоп-дублёр закрывал
        позиции основного за ботов, новых входов не было. Теперь — индекс по номеру решения, дочитывается хвост."""
        return dossier_index(self.eng.cfg.state_dir).get(did)

    def learn_from(self, rec: dict) -> str:
        """Сделка закрыта: мозг сверяет своё решение и слова отделов с итогом и обновляет доверие к ним."""
        did = rec.get("decision_id") or ""
        dec = self.decisions.pop(did, None) or (self._from_file(did) if did and self.eng.persist else None)
        if not dec:
            return ""
        lines = check(self.trust, dec, float(rec.get("pnl") or 0))
        self.trust.save()
        return f"проверка решения {did}: " + "; ".join(lines) + ". " + self.trust.text() if lines else ""
    def _roots(self) -> tuple[list[Path], Path]:
        sd = Path(self.eng.cfg.state_dir)
        root = sd.parent if sd.name == "arena" else sd
        return [root / "tradedb", root / "arena" / "tradedb"], root / "arena" / "lab" / "history_trades.csv"

    def memory(self) -> Memory | None:
        e = self.eng
        if not e.persist:
            return self.mem                    # тесты и прогоны на истории: только то, что положили руками
        if self.mem is None or (e.now or 0) - self.mem.loaded >= RELOAD_S:
            dirs, hist = self._roots()
            self.mem = Memory().load(dirs, hist)
            self.mem.loaded = e.now or 0
        return self.mem

    def context(self, coin: str) -> tuple:
        """Режим монеты, волатильность и BTC за сутки на последней закрытой часовой свече (кэш на час)."""
        from .tradedb import _atr_pct, _chg, _regime
        e = self.eng
        bars = e.hist.get(coin) or []
        last = bars[-1].t if bars else None
        k = (coin, last)
        if k not in self.ctx_cache:
            if len(self.ctx_cache) > 500:
                self.ctx_cache.clear()
            now = int(e.now or 0)
            b = list(bars)[-1300:]
            btc = list(e.hist.get("BTC") or [])[-40:]
            self.ctx_cache[k] = (_regime(b, now) if b else 0, _atr_pct(b[-40:], now), _chg(btc, now, 24))
        return self.ctx_cache[k]

    def situation(self) -> str | None:
        """Ситуация на рынке (книга ситуаций), пересчёт раз в час по последней свече BTC."""
        from . import situations
        e = self.eng
        if e.persist and (e.now or 0) - getattr(self, "_book_t", -1e18) >= 6 * 3600:
            e.situ_book = situations.load(e.cfg.state_dir)        # книга пересобирается ночью
            self._book_t = e.now or 0
        btc = self.eng.hist.get("BTC") or []
        k = btc[-1].t if btc else None
        if getattr(self, "_situ", (None,))[0] != k:
            try:
                self._situ = (k, situations.current(self.eng.hist))
            except Exception as e:  # noqa: BLE001
                print(f"advisor situation error: {type(e).__name__}: {e}", flush=True)
                self._situ = (k, None)
        return self._situ[1]

    def risk(self, bot: str, coin: str, sign: int, qty: float, price: float, scen: bool = True) -> dict:
        return risk_report(self.eng, bot, coin, sign, qty, price, self.situation(), scen)

    def learning(self, bot: str, coin: str, sign: int) -> dict:
        e = self.eng
        base = (getattr(e, "desk_base", {}).get(bot) or getattr(e, "bot_base", {}).get(bot, bot))
        reg, atr, btc = self.context(coin)
        side, rg, kind = bucket("лонг" if sign > 0 else "шорт", reg, atr, btc)
        return learning_report(self.memory(), base, side, rg, kind)

    def risk_gate(self, rep: dict, q: float, verdict: str, why: str) -> tuple[float, str, str, bool]:
        """Право мозга по отчёту риск-офиса (только копии *_brain): вход против движения рынка, которое по книге
        ситуаций обычно продолжается (реакция «закрыть / развернуть»), — размер ×0.5."""
        if not q or not rep["against"]:
            return q, verdict, why, False
        return q * 0.5, "урезано", (f"риск-офис: {rep['situation']} — вход против движения, по книге такие "
                                    f"позиции «{rep['reaction']}», размер ×0.5") + (f"; {why}" if verdict == "урезано" else ""), True

    def gate(self, rep: dict, q: float, verdict: str, why: str) -> tuple[float, str, str, bool]:
        """Право мозга по отчёту обучения (только копии с learn_gate): только урезать или отклонить."""
        v = rep["verdict"]
        if not q or v not in ("против", "сильно против"):
            return q, verdict, why, False
        note = (f"обучение: похожие сделки ({rep['bucket']}) в плюс {rep['win']:.0%}, "
                f"в среднем {rep['mean']:+.2%} на {rep['n']} сделках ({rep['src']})")
        if v == "сильно против":
            return 0.0, "отклонено", note + " — не вхожу", True
        return q * 0.5, "урезано", note + ", размер ×0.5" + (f"; {why}" if verdict == "урезано" else ""), True

    def record(self, bot, coin, q, price, approved, verdict, why, learn, applied, risk: dict | None = None,
               did: str = "", full: str = "") -> None:
        """Справка с обоими отчётами — в dossiers.csv, раз в час на бот × монету × сторону (сетка повторяет заявки)."""
        e = self.eng
        if not e.persist:
            return
        side = "buy" if q > 0 else "sell"
        k = (bot, coin, side, verdict)
        if (e.now or 0) - self.logged.get(k, -1e18) < 3600:
            return
        self.logged[k] = e.now or 0
        risk = risk or self.risk(bot, coin, 1 if q > 0 else -1, approved or q, price)
        t = datetime.fromtimestamp(e.now or 0, timezone.utc).isoformat(timespec="seconds")
        row = [t, bot, coin, side, f"{abs(q) * price:.2f}", f"{abs(approved) * price:.2f}", verdict, why,
               learn["verdict"], learn["n"], learn["src"],
               "" if learn["win"] is None else f"{learn['win']:.3f}",
               "" if learn["mean"] is None else f"{learn['mean']:.5f}",
               "" if learn["t"] is None else f"{learn['t']:.2f}",
               risk["situation"], risk["reaction"], "да" if risk["against"] else "",
               "" if risk["worst5"] is None else f"{risk['worst5']:.5f}",
               "" if risk.get("worst5_usd") is None else f"{risk['worst5_usd']:.2f}", "да" if applied else "нет", did, full]
        try:
            p = Path(e.cfg.state_dir) / "dossiers.csv"
            p.parent.mkdir(parents=True, exist_ok=True)
            new = not p.exists()
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(DOSSIER_HEAD)
                w.writerow(row)
        except OSError as ex:
            print(f"dossiers.csv write failed: {ex}", flush=True)
        self.last = {"time": t, "bot": bot, "coin": coin, "side": side, "verdict": verdict, "why": why,
                     "learn": learn, "risk": risk, "applied": applied}


INDEX_KEEP = int(os.getenv("DOSSIER_INDEX_KEEP", "50000"))   # сколько последних решений держать в индексе
INDEX_FIRST_BYTES = 16 << 20                                  # при первом чтении — только последние 16 МБ файла
_INDEX: dict[str, list] = {}                                   # путь → [смещение, {номер решения: справка}]


def dossier_index(state_dir: Path) -> dict:
    """Номер решения → что говорили отчёты; файл дочитывается с прошлого места, без повторного чтения целиком."""
    from collections import OrderedDict
    p = Path(state_dir) / "dossiers.csv"
    ent = _INDEX.setdefault(str(p), [None, OrderedDict()])
    try:
        size = p.stat().st_size
    except OSError:
        return ent[1]
    off, idx = ent[0], ent[1]
    if off is not None and size < off:                         # файл обрезали/пересоздали — заново
        off, idx = None, OrderedDict()
    if off == size:
        return idx
    from .inquest import read_tail                             # 03.12: построчно, без копии хвоста в памяти
    try:
        head, rows, end = read_tail(p, off, ent[2] if len(ent) > 2 else None, INDEX_FIRST_BYTES)
    except OSError:
        return idx
    col = {k: i for i, k in enumerate(head)}
    if not all(k in col for k in ("decision_id", "verdict", "learn_verdict", "situation_against", "scen_worst5_usd")):
        return idx
    for r in rows:
        if len(r) <= col["decision_id"] or r[0] == "time_utc" or not r[col["decision_id"]]:
            continue
        idx[r[col["decision_id"]]] = {"verdict": r[col["verdict"]], "learn": r[col["learn_verdict"]],
                                      "against": r[col["situation_against"]] == "да",
                                      "worst5_usd": _f(r[col["scen_worst5_usd"]])}
    del rows
    while len(idx) > INDEX_KEEP:
        idx.popitem(last=False)
    ent[0], ent[1] = end, idx
    if len(ent) < 3:
        ent.append(head)
    return idx


def load(state_dir: Path) -> list[dict]:
    try:
        with (Path(state_dir) / "dossiers.csv").open(newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def summary(rows: list[dict], label: str = "") -> str:
    """Для /brain и вечернего разбора: что говорило обучение и как часто мозг его послушал."""
    if not rows:
        return f"📚 Справки мозгу{label}: пока нет."
    from collections import Counter
    v = Counter(r.get("learn_verdict") for r in rows)
    ap = sum(1 for r in rows if r.get("applied") == "да")
    ag = sum(1 for r in rows if r.get("situation_against") == "да")
    return (f"📚 Справки мозгу{label}: {len(rows)}; обучение: " + ", ".join(f"{k} ×{n}" for k, n in v.most_common(5))
            + f"; применено к размеру {ap}; заявок против движения рынка по книге ситуаций {ag}")
