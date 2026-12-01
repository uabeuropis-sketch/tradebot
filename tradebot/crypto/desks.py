"""Отделы-аналитики и сводка мозга по КАЖДОЙ закрытой сделке (просьба Станислава 29.11.2026, вечер).

Конвейер: сделка закрыта → tradedb (свечи, контекст) → postmortem (урок с метками) → журнал сделки уходит в КАЖДЫЙ
отдел → каждый пишет рапорт по своей компетенции (оценка −1…+1 и пояснение) → мозг сводит рапорты с весами
по точности отделов → строка в <tradedb>/reviews.csv (оттуда в brain.db таблица trade_reviews) и в базу знаний.

Отделы:
  вход      — по тренду или против, после рывка или спокойно; прогноз — по прошлым таким входам бота (с 01.12);
  выход     — какую долю лучшего хода забрали (захват), сколько отдали;
  риск      — итог в R (в долях риска до стопа), не ушла ли худшая точка за стоп;
  режим     — как этому боту в таком рынке (волатильность × направление BTC) по всем его прошлым сделкам;
  издержки  — окупает ли такой тип сделок (по длительности) свою комиссию, по прошлым сделкам (с 01.12);
  кванты    — математика бота: ожидание в R, вероятность что ожидание > 0, доля Келли (¼);
  данные    — полнота данных сделки; неполные сделки идут в базу знаний с меньшим весом.

Самообучение отделов: оценка отдела — это прогноз «следующая такая сделка (в той же корзине отдела) будет в плюсе
или в минусе». Когда следующая сделка из корзины закрывается, прогноз проверяется: попал / не попал. Точность
каждого отдела копится (априори 50/50) — это его постоянный экзамен. Голоса в сводке мозга равные (01.12: у каждого
отдела свой вес и роль). Отдел, который после 50 проверок угадывает хуже монетки или не растёт, попадает в табель
роста (growth.py) с вызовом Центра: правила отдела пересмотреть. Так Claude на разборах правит правила тех, кто
ошибается, а не заглушает их.

База знаний (knowledge): по каждому боту × режиму рынка и боту × типу входа — сколько сделок, вероятность прибыли
(Бета-апостериорная), ожидание в R, вероятность что ожидание > 0, ¼ Келли и статус «работает / вредит / мало данных».
Сделки бумаги считаются полностью, сделки тренажёра на истории (lab: history_trades.csv) — отдельно и с запасом ×0.5
(принцип 29.11: история — тренажёр, не прогноз). Правила ботов база знаний сама не меняет: только через гипотезы и арену.
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path

DESKS = ("вход", "выход", "риск", "режим", "издержки", "кванты")
REVIEW_HEADER = ["id", "close_utc", "bot", "base", "coin", "side", "pnl", "pnl_pct", "r", "regime", "entry_kind",
                 "quality"] + [f"d_{d}" for d in DESKS] + ["total", "verdict", "main"]
WEAK_N = 50            # после стольких проверок отдел хуже монетки — сигнал пересмотреть его правила
KEEP_R = 300           # сколько последних R храним на бота для математики
MIN_KNOW = 20          # сделок в корзине знаний, чтобы говорить «работает / вредит»
HIST_HAIRCUT = 0.5
DESK_VER = 2           # 01.12: переписаны «вход» и «издержки» — их старая точность обнуляется


def _f(x, default=0.0) -> float:
    try:
        v = float(x)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _clip(x: float) -> float:
    return max(-1.0, min(1.0, x))


def _sign(x: float) -> int:
    return 1 if x > 0 else -1 if x < 0 else 0


def norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


# ---------- признаки сделки ----------
def regime_bucket(atr: float | None, btc_24h: float | None) -> str:
    a = _f(atr, 0.0)
    vol = "тихо" if a and a < 0.006 else "бурно" if a >= 0.015 else "средне"
    b = _f(btc_24h, 0.0)
    dr = "BTC растёт" if b > 0.02 else "BTC падает" if b < -0.02 else "BTC боком"
    return f"{vol}, {dr}"


def entry_kind(side: str, regime) -> str:
    sgn = 1 if side == "лонг" else -1
    reg = int(_f(regime))
    return f"{side} " + ("по тренду" if reg == sgn else "против тренда" if reg == -sgn else "без тренда")


def risk_pct(rec: dict) -> float:
    """Риск сделки в долях цены: расстояние до стопа (если стопа нет — 2 ATR)."""
    avg, stop = _f(rec.get("avg_entry")), _f(rec.get("stop"))
    atr = _f((rec.get("context") or {}).get("atr_pct")) or 0.01
    risk = abs(avg - stop) / avg if avg and stop else 2 * atr
    return max(risk, 0.002)


def risk_r(rec: dict) -> float:
    """Итог сделки в R (в долях риска до стопа)."""
    return round(_f(rec.get("pnl_pct")) / risk_pct(rec), 3)


# ---------- рапорты отделов: (оценка, корзина для проверки прогноза, пояснение) ----------
def _mean_forecast(lst: list[float], scale: float, min_n: int = 5) -> float | None:
    """Прогноз отдела по прошлым сделкам корзины: среднее, сжатое к нулю на малой выборке. None — мало данных."""
    if len(lst) < min_n:
        return None
    m = sum(lst) / len(lst)
    return _clip(m / scale * len(lst) / (len(lst) + 10))


def desk_entry(rec, les, st):
    """Отдел входа (переписан 01.12: старый ставил оценку по тому, как прошла ЭТА сделка, и потому угадывал
    следующую не лучше монетки — 49.5% на 1953 проверках). Теперь прогноз — по всем прошлым входам этого бота
    того же типа (по тренду / против / без тренда × сторона) и той же силы рынка: средний итог в R.
    Описание этой сделки (сразу против, ход в нашу сторону) остаётся в пояснении."""
    ins, ctx = rec.get("inside") or {}, rec.get("context") or {}
    atr = _f(ctx.get("atr_pct")) or 0.01
    mfe, mae = _f(ins.get("mfe_pct")), _f(ins.get("mae_pct"))
    kind = entry_kind(rec.get("side", "лонг"), ctx.get("regime"))
    c24 = _f(ctx.get("coin_24h"))
    move = "после рывка" if abs(c24) >= atr * 24 ** 0.5 else "спокойно"
    key = f"{rec.get('base')}|{kind}|{move}"
    note = f"{kind}, {move}"
    if "неудачный_вход" in (les.get("tags") or []):
        note += ", цена сразу пошла против"
    elif mfe >= atr:
        note += f", ход в нашу сторону {mfe:+.1%}"
    elif mae <= -atr:
        note += f", просадка {mae:+.1%}"
    past = st.setdefault("entry_r", {}).get(key, [])
    s = _mean_forecast(past, 0.5)
    if s is None:
        return 0.0, key, note + f"; прошлых таких входов {len(past)} — прогноза нет"
    return s, key, note + f"; такие входы у бота в среднем {sum(past) / len(past):+.2f}R ({len(past)})"


def desk_exit(rec, les, st):
    ins = rec.get("inside") or {}
    atr = _f((rec.get("context") or {}).get("atr_pct")) or 0.01
    mfe, pct = _f(ins.get("mfe_pct")), _f(rec.get("pnl_pct"))
    if mfe < 0.5 * atr:
        return 0.0, f"{rec.get('base')}|выход", "хода в нашу сторону не было — выход не оцениваю"
    cap = pct / mfe
    s = 1.0 if cap >= 0.6 else 0.3 if cap >= 0.3 else -0.3 if cap >= 0 else -1.0
    return s, f"{rec.get('base')}|выход", f"забрали {cap:.0%} лучшего хода {mfe:+.1%}"


def desk_risk(rec, les, st):
    r = risk_r(rec)
    ins = rec.get("inside") or {}
    mae_r = _f(ins.get("mae_pct")) / risk_pct(rec)
    if mae_r < -1.3:
        s, note = -1.0, f"худшая точка {mae_r:+.1f}R — дальше стопа"
    elif r >= 1:
        s, note = 0.8, f"итог {r:+.2f}R"
    elif r <= -1.1:
        s, note = -0.6, f"итог {r:+.2f}R — убыток больше плана"
    else:
        s, note = (0.3 if r > 0 else -0.1), f"итог {r:+.2f}R, в пределах плана"
    return s, f"{rec.get('base')}|{rec.get('coin')}", note


def desk_regime(rec, les, st):
    ctx = rec.get("context") or {}
    rg = regime_bucket(ctx.get("atr_pct"), ctx.get("btc_24h"))
    key = f"{rec.get('base')}|{rg}"
    rs = st.setdefault("regime_r", {}).get(key, [])
    if len(rs) < 5:
        return 0.0, key, f"{rg}: мало прошлых сделок бота ({len(rs)})"
    m = sum(rs) / len(rs)
    return _clip(m), key, f"{rg}: у бота в среднем {m:+.2f}R на сделку ({len(rs)} сделок)"


def _hold_bucket(h: float) -> str:
    return "до 2 ч" if h < 2 else "2–12 ч" if h < 12 else "дольше 12 ч"


def desk_costs(rec, les, st):
    """Отдел издержек (переписан 01.12: старый прогнозировал по доле комиссии в ЭТОЙ сделке — 50% угадываний).
    Теперь: окупает ли такой тип сделок свою комиссию. По прошлым сделкам бота с той же длительностью удержания —
    средний ход до комиссии против средней комиссии (в % от размера). Прогноз «плюс», если ход в среднем больше
    комиссии с запасом, «минус» — если комиссия съедает ход."""
    pnl, fees = _f(rec.get("pnl")), _f(rec.get("fees"))
    h = _f(rec.get("hold_h"))
    key = f"{rec.get('base')}|{_hold_bucket(h)}"
    gross = abs(pnl + fees)
    share = fees / (gross + fees) if gross + fees > 0 else 0.0
    note = f"комиссия {share:.0%} от хода, держали {_hold_bucket(h)}"
    past = st.setdefault("cost_pct", {}).get(key, [])
    if len(past) < 5:
        return 0.0, key, note + f"; прошлых таких сделок {len(past)} — прогноза нет"
    net = sum(x[0] for x in past) / len(past)
    fee = sum(x[1] for x in past) / len(past) or 1e-4
    s = _clip(net / fee / 2 * len(past) / (len(past) + 10))
    return s, key, note + (f"; такие сделки чистыми {net:+.2%} при комиссии {fee:.2%} в среднем ({len(past)})")


def math_of(rs: list[float]) -> dict:
    """Математика по списку итогов в R: вероятность прибыли (Бета 1/1), ожидание, P(ожидание>0), ¼ Келли."""
    n = len(rs)
    if not n:
        return {"n": 0, "p_win": 0.5, "exp_r": 0.0, "p_pos": 0.5, "kelly_q": 0.0, "payoff": 0.0, "losses": 0,
                "worst_r": 0.0}
    w = [x for x in rs if x > 0]
    lo = [x for x in rs if x < 0]
    m = sum(rs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in rs) / (n - 1)) if n > 1 else 0.0
    p_pos = norm_cdf(m / (sd / math.sqrt(n))) if sd > 0 else (1.0 if m > 0 else 0.0 if m < 0 else 0.5)
    p_win = (len(w) + 1) / (n + 2)
    payoff = (sum(w) / len(w)) / (-sum(lo) / len(lo)) if w and lo else 0.0
    kelly = p_win - (1 - p_win) / payoff if payoff > 0 else 0.0
    return {"n": n, "p_win": round(p_win, 3), "exp_r": round(m, 3), "p_pos": round(p_pos, 3),
            "kelly_q": round(max(kelly, 0.0) / 4, 3), "payoff": round(payoff, 2), "losses": len(lo),
            "worst_r": round(min(rs), 3)}


def desk_quant(rec, les, st):
    key = f"{rec.get('base')}"
    rs = st.setdefault("bot_r", {}).get(key, [])
    if len(rs) < 10:
        return 0.0, key, f"мало сделок для математики ({len(rs)})"
    mt = math_of(rs)
    note = (f"ожидание {mt['exp_r']:+.2f}R, прибыльных {mt['p_win']:.0%}, P(ожидание>0) {mt['p_pos']:.0%}, "
            f"¼ Келли {mt['kelly_q']:.1%}")
    return round(2 * mt["p_pos"] - 1, 3), key, note


DESK_FN = {"вход": desk_entry, "выход": desk_exit, "риск": desk_risk, "режим": desk_regime,
           "издержки": desk_costs, "кванты": desk_quant}


def data_quality(rec: dict) -> float:
    """Отдел данных: доля полноты записи (1.0 — всё есть). Неполные сделки весят в знаниях меньше."""
    ctx, ins = rec.get("context") or {}, rec.get("inside") or {}
    need = [ctx.get("atr_pct"), ctx.get("coin_24h"), ctx.get("btc_24h"), ins.get("mfe_pct"), ins.get("mae_pct"),
            rec.get("pnl_pct"), rec.get("avg_entry")]
    return round(sum(1 for x in need if x is not None) / len(need), 2)


# ---------- точность отделов ----------
def accuracy(st: dict, desk: str) -> dict:
    a = st.setdefault("acc", {}).setdefault(desk, {"hit": 0, "miss": 0})
    n = a["hit"] + a["miss"]
    p = (a["hit"] + 1) / (n + 2)
    return {"hit": a["hit"], "miss": a["miss"], "n": n, "p": round(p, 3), "weak": n >= WEAK_N and p < 0.5}


def weight(st: dict, desk: str) -> float:
    """Вес отдела в сводке мозга. 01.12 (Станислав: «каждый имеет вес и свою роль, субъективно к отделам не
    относиться»): веса равные и не зависят от точности. Точность — это экзамен отдела: она идёт в табель роста
    (growth.py), а отдел хуже монетки после WEAK_N проверок — вызов Центра пересмотреть его правила, а не тихое
    урезание голоса."""
    return 1.0


class Pipeline:
    """Состояние отделов: прогнозы, ждущие проверки, точность, R по ботам и режимам. Файл <tradedb>/desks.json."""

    def __init__(self, tradedb_dir: Path, persist: bool = True):
        self.dir = Path(tradedb_dir)
        self.persist = persist
        self.st = {}
        if persist:
            try:
                self.st = json.loads((self.dir / "desks.json").read_text())
            except (OSError, ValueError):
                self.st = {}

    def process(self, rec: dict, les: dict | None) -> dict:
        """Журнал сделки → все отделы → проверка их прошлых прогнозов → сводка мозга. Возвращает сводку."""
        les = les or {}
        st = self.st
        if st.get("ver", 1) < DESK_VER:
            # 01.12 отделы «вход» и «издержки» переписаны: старая точность и прогнозы к новым правилам не относятся
            for d in ("вход", "издержки"):
                st.setdefault("acc", {})[d] = {"hit": 0, "miss": 0}
                st.setdefault("pending", {})[d] = {}
            st["ver"] = DESK_VER
        pnl = _f(rec.get("pnl"))
        reports = {}
        pend = st.setdefault("pending", {})
        for d, fn in DESK_FN.items():
            try:
                s, bucket, note = fn(rec, les, st)
            except Exception as e:  # noqa: BLE001 — один отдел не ломает остальных
                s, bucket, note = 0.0, "", f"сбой отдела: {type(e).__name__}"
            prev = pend.setdefault(d, {}).get(bucket) if bucket else None
            if prev and _sign(pnl):                       # проверка прошлого прогноза отдела по этой корзине
                a = st.setdefault("acc", {}).setdefault(d, {"hit": 0, "miss": 0})
                a["hit" if prev == _sign(pnl) else "miss"] += 1
            if bucket and _sign(s):
                pend[d][bucket] = _sign(s)
            reports[d] = {"score": round(s, 3), "note": note, "w": weight(st, d), "key": bucket}
        r = risk_r(rec)
        ctx = rec.get("context") or {}
        rg = regime_bucket(ctx.get("atr_pct"), ctx.get("btc_24h"))
        base = rec.get("base") or rec.get("bot")
        for k, key in (("bot_r", base), ("regime_r", f"{base}|{rg}"),
                       ("entry_r", (reports["вход"].get("key") or ""))):
            if not key:
                continue
            lst = st.setdefault(k, {}).setdefault(key, [])
            lst.append(r)
            del lst[:-KEEP_R]
        ck = reports["издержки"].get("key")
        if ck:
            pct, fees = _f(rec.get("pnl_pct")), _f(rec.get("fees"))
            fee_pct = abs(pct) * fees / abs(pnl) if pnl else 0.0
            lst = st.setdefault("cost_pct", {}).setdefault(ck, [])
            lst.append([round(pct, 6), round(fee_pct, 6)])
            del lst[:-KEEP_R]
        num = sum(v["w"] * v["score"] for v in reports.values())
        den = sum(v["w"] for v in reports.values() if v["score"]) or 1.0
        total = round(num / den, 3)
        main = max(reports.items(), key=lambda kv: abs(kv[1]["w"] * kv[1]["score"]))
        verdict = ("сильная — такие сделки повторять" if total > 0.3 else
                   "слабая — такие сделки проверить и урезать" if total < -0.3 else "обычная")
        out = {"total": total, "verdict": verdict, "main": f"{main[0]}: {main[1]['note']}", "r": r, "regime": rg,
               "entry_kind": entry_kind(rec.get("side", "лонг"), ctx.get("regime")), "quality": data_quality(rec),
               "desks": reports}
        if self.persist:
            self._save(rec, out)
        return out

    def _save(self, rec: dict, out: dict) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / "desks.json.tmp"
            tmp.write_text(json.dumps(self.st, ensure_ascii=False))
            tmp.replace(self.dir / "desks.json")
            p = self.dir / "reviews.csv"
            new = not p.exists()
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(REVIEW_HEADER)
                w.writerow([rec.get("id"), rec.get("close_utc"), rec.get("bot"), rec.get("base"), rec.get("coin"),
                            rec.get("side"), rec.get("pnl"), rec.get("pnl_pct"), out["r"], out["regime"],
                            out["entry_kind"], out["quality"]] + [out["desks"][d]["score"] for d in DESKS]
                           + [out["total"], out["verdict"], out["main"]])
        except OSError as e:
            print(f"desks write failed: {e}", flush=True)

    def accuracy_table(self) -> dict:
        return {d: accuracy(self.st, d) for d in DESKS}


def caption_line(out: dict) -> str:
    return f"\n   🧠 мозг: {out['verdict']} ({out['total']:+.2f}); главное — {out['main']}"


# ---------- база знаний ----------
def load_reviews(tradedb_dir: Path) -> list[dict]:
    try:
        with (Path(tradedb_dir) / "reviews.csv").open(newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def load_history(arena_dir: Path) -> list[dict]:
    try:
        with (Path(arena_dir) / "lab" / "history_trades.csv").open(newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def knowledge(reviews: list[dict], history: list[dict] = ()) -> list[dict]:
    """Корзины знаний бот × режим и бот × тип входа: математика по бумаге и отдельно по тренажёру на истории."""
    groups: dict[tuple, dict] = {}
    for src, rows in (("бумага", reviews), ("история", history)):
        for r in rows:
            base = r.get("base") or r.get("bot") or "?"
            q = _f(r.get("quality"), 1.0) if src == "бумага" else 1.0
            for dim in ("regime", "entry_kind"):
                g = groups.setdefault((base, dim, r.get(dim) or "?"), {"бумага": [], "история": []})
                if q >= 0.5:
                    g[src].append(_f(r.get("r")))
    out = []
    for (base, dim, val), g in groups.items():
        p, h = math_of(g["бумага"]), math_of(g["история"])
        status = "мало данных"
        if p["n"] >= MIN_KNOW:
            status = "работает" if p["p_pos"] >= 0.8 else "вредит" if p["p_pos"] <= 0.2 else "неясно"
            # Аудит 01.12: лесенка 29 из 29 в плюс, затем два стопа −5R и −3.5R съели всё. Без единого убытка
            # «хвост» стратегии не виден, а частые маленькие плюсы дают ложную уверенность. Не хвалим вслепую,
            # и бумага в одном режиме рынка не перебивает год истории, если история против.
            if status == "работает" and p["losses"] == 0:
                status = "неясно: убытков ещё не было"
            elif status == "работает" and h["n"] >= 5 * MIN_KNOW and h["exp_r"] * HIST_HAIRCUT < 0:
                status = "неясно: история против"
        elif h["n"] >= 5 * MIN_KNOW and h["exp_r"] < 0 and h["p_pos"] <= 0.1:
            status = "вредит на истории"
        elif h["n"] >= 5 * MIN_KNOW and h["exp_r"] * HIST_HAIRCUT > 0.05 and h["p_pos"] >= 0.9:
            status = "работает на истории"
        out.append({"bot": base, "dim": "режим" if dim == "regime" else "вход", "value": val, "status": status,
                    "paper": p, "history": {**h, "exp_r_haircut": round(h["exp_r"] * HIST_HAIRCUT, 3)}})
    out.sort(key=lambda e: (e["status"] == "мало данных", -e["paper"]["n"]))
    return out


def playbook(kb: list[dict]) -> dict[str, dict]:
    """Карта «универсального солдата»: режим рынка → каких ботов включать, каких выключать, по ком данных мало.
    Бумага главнее истории: если по бумаге уже есть вывод, история не учитывается."""
    out: dict[str, dict] = {}
    for e in kb:
        if e["dim"] != "режим":
            continue
        d = out.setdefault(e["value"], {"включать": [], "выключать": [], "неясно": []})
        st = e["status"]
        if st.startswith("работает"):
            d["включать"].append(f"{e['bot']}" + (" (история)" if "истории" in st else ""))
        elif st.startswith("вредит"):
            d["выключать"].append(f"{e['bot']}" + (" (история)" if "истории" in st else ""))
        else:
            d["неясно"].append(e["bot"])
    return dict(sorted(out.items()))


def write_knowledge(tradedb_dir: Path, arena_dir: Path | None = None) -> list[dict]:
    kb = knowledge(load_reviews(tradedb_dir), load_history(arena_dir) if arena_dir else [])
    try:
        (Path(tradedb_dir) / "knowledge.json").write_text(json.dumps(kb, ensure_ascii=False, indent=1))
        (Path(tradedb_dir) / "playbook.json").write_text(json.dumps(playbook(kb), ensure_ascii=False, indent=1))
    except OSError as e:
        print(f"knowledge write failed: {e}", flush=True)
    return kb


def current_regime(hist: dict, now: int) -> str:
    """Режим рынка сейчас по BTC (для карты): волатильность за 14 ч и ход за сутки."""
    from .tradedb import _atr_pct, _chg
    btc = list(hist.get("BTC", []))[-40:]
    return regime_bucket(_atr_pct(btc, now), _chg(btc, now, 24))


def status_text(pipe: Pipeline | None, kb: list[dict], label: str = "") -> str:
    lines = [f"🧠 Отделы и база знаний{label}"]
    if pipe is not None:
        acc = pipe.accuracy_table()
        lines.append("Точность отделов (угадали следующую сделку): " + "; ".join(
            f"{d} {a['p']:.0%} из {a['n']}" + (" ⚠️" if a["weak"] else "") for d, a in acc.items()))
    good = [e for e in kb if e["status"] == "работает"][:4]
    bad = [e for e in kb if e["status"].startswith("вредит")][:4]
    for title, items in (("Работает", good), ("Вредит", bad)):
        if items:
            lines.append(f"{title}: " + "; ".join(
                f"{e['bot']} — {e['value']} ({e['paper']['exp_r']:+.2f}R, {e['paper']['n']} сд.)" for e in items))
    if not good and not bad:
        lines.append(f"Выводов по бумаге пока нет: нужно {MIN_KNOW}+ сделок в корзине бот × режим.")
    return "\n".join(lines)


def playbook_text(pb: dict, now_regime: str = "") -> str:
    if not pb:
        return "Карта «режим → боты» пока пустая: ждём тренажёр на истории (ночью) и сделки бумаги."
    lines = ["🗺 Карта «режим рынка → боты»" + (f" (сейчас: {now_regime})" if now_regime else "")]
    for rg, d in pb.items():
        mark = "▶ " if rg == now_regime else ""
        lines.append(f"{mark}{rg}: включать {', '.join(d['включать']) or '—'}; выключать "
                     f"{', '.join(d['выключать']) or '—'}")
    return "\n".join(lines)
