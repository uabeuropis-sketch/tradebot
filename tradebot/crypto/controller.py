"""Контролёр модели: три уровня соответствия каждые 5 минут (05.12, Станислав, свод docs/CONTROLLER_RU.md).

Минимум — «как у фондов»: чек-лист практик, которые есть у фондов (стоп у каждой позиции, риск сделки, дневной риск,
бета, ни одна капсула больше половины риска, нейтральная доля, пауз нет, у выхода один владелец).
Средний — «наш гибрид»: модель пользуется своими преимуществами (загрузка риска, участие в сильнейших трендах, скорость,
службы не режут прибыль).
Максимум — «идеал»: какую долю хода сильнейших трендов суток книга взяла деньгами (взято ÷ идеал).

Предохранитель «служба режет стратегию» (правила №1 и №2): каждый отказ/урезание мозга и каждое закрытие не самой
стратегией записываются с ценой; через час (предварительно) и через CONTROLLER_H часов (окончательно) считается,
сколько денег оно упустило (срезанный объём × ход цены в сторону сделки). Класс причины, упустивший ≥ CONTROLLER_CUT_USD
или срезавший ≥ CONTROLLER_CUT_N сделок в плюс, — красный пункт надзора «контролёр» (будит Центр и аудитора).
Базовые законы (стоп, ≤1%, −3%/день, −20%, 50%, плечо) — строкой «закон, справочно», не красным.
Контролёр ничего не меняет в торговле сам: он видит и зовёт владельца; чинят ветки (свод: кто и в какой срок).
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

FILE = "controller.json"
PREFIX = "контролёр"


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def on() -> bool:
    return os.getenv("CONTROLLER", "on").lower() not in ("off", "no", "0")


EVERY_S = _f("CONTROLLER_EVERY_S", 300)
FAST_H = 1.0                                     # предварительная оценка среза — через час («снять в тот же час»)
DEDUP_S = 1800                                   # одинаковый отказ (бот, монета, класс) — одна запись на 30 мин

# Базовые законы фондов: их срезы видим, но не красим (правило №8: жёсткие — только они)
LAW_MARKS = ("золотой стоп", "стоп бота", "дневной стоп", "−3%", "-3%", "риск сделки", "от пика", "потолок 50",
             "плечо", "ликвидац", "пыль", "живые деньги", "Т-1:")

CUTS: deque = deque(maxlen=6000)                 # [t, kind, bot, coin, dir, usd, price, cls, law, fast$, final$]
_SEEN: dict = {}


def cls_of(why: str) -> str:
    """Класс причины без чисел: «гэп-стресс DOGE: обвал −40% ≤ 2%…» → «гэп-стресс DOGE: обвал #…»; монеты оставляем —
    в сводке они сливаются по первым словам до двоеточия."""
    s = re.sub(r"[+−\-]?\$?\d[\d.,]*%?", "#", str(why or "")).strip()
    head = ":".join(s.split(":")[:2]).split("(")[0].split("→")[0]              # «нет места для риска: дневной риск кошелька» — два уровня причины
    head = re.sub(r"\b[A-Z][A-Z0-9]{1,9}\b", "", head)   # монеты: один класс на все монеты
    return re.sub(r"\s+", " ", head).strip(" :—-")[:60] or "без причины"


def is_law(why: str) -> bool:
    w = str(why or "")
    return any(m in w for m in LAW_MARKS)


def _push(t: float, kind: str, bot: str, coin: str, d: int, usd: float, price: float, why: str) -> None:
    if usd <= 0 or price <= 0 or not d:
        return
    c = cls_of(why)
    k = (kind, bot, coin, c.split(":")[0])         # повтор того же отказа с другими числами — тот же срез
    if t - _SEEN.get(k, -1e18) < DEDUP_S:
        return
    _SEEN[k] = t
    if len(_SEEN) > 20000:
        _SEEN.clear()
    CUTS.append([float(t), kind, bot, coin, int(d), round(float(usd), 2), float(price), c, is_law(why), None, None])


def note_decision(eng, bot: str, coin: str, q: float, price: float, approved_q: float, verdict: str, why: str) -> None:
    """Из Brain._log: отказ или урезание входа основного счёта (арена — свой процесс и свои правила)."""
    try:
        if verdict not in ("отклонено", "урезано") or getattr(eng, "arena_names", None) is not None:
            return
        cut = (abs(q) - abs(approved_q)) * price
        _push(float(eng.now or time.time()), "отказ" if verdict == "отклонено" else "урезано", bot, coin,
              1 if q > 0 else -1, cut, price, why)
    except Exception:  # noqa: BLE001 — контролёр не мешает мозгу
        pass


def note_exit(acc, bot: str, coin: str, qty: float, price: float, cls: str, reason: str) -> None:
    """Из exits.note: закрытие не самой стратегией (закон или право). qty — закрывающая часть заявки со знаком."""
    try:
        if cls in ("strategy", "test") or not qty:
            return
        clock = getattr(acc, "clock", None)
        t = clock() if callable(clock) else datetime.now(timezone.utc)
        ts = t.timestamp() if hasattr(t, "timestamp") else float(t)
        _push(ts, "закрыл", bot, coin, -1 if qty > 0 else 1, abs(qty) * price, price, reason)
    except Exception:  # noqa: BLE001
        pass


def _missed(row: list, px: float) -> float:
    _t, _k, _b, _c, d, usd, p0 = row[:7]
    return usd * d * (px - p0) / p0


def evaluate(prices: dict, now: float, hours: float | None = None) -> None:
    """Через час — предварительная цена среза, через CONTROLLER_H часов — окончательная (по текущей цене монеты)."""
    h = hours if hours is not None else _f("CONTROLLER_H", 6)
    for r in CUTS:
        px = prices.get(r[3])
        if not px:
            continue
        age = now - r[0]
        if r[9] is None and age >= FAST_H * 3600:
            r[9] = round(_missed(r, px), 2)
        if r[10] is None and age >= h * 3600:
            r[10] = round(_missed(r, px), 2)


def cut_table(now: float, window_h: float = 24) -> list[dict]:
    """Классы срезов за окно: упущено $ (окончательная, иначе предварительная), сколько срезов ушло в плюс."""
    agg: dict = {}
    for r in CUTS:
        if now - r[0] > window_h * 3600:
            continue
        v = r[10] if r[10] is not None else r[9]
        if v is None:
            continue
        a = agg.setdefault((r[7], r[8]), {"cls": r[7], "law": r[8], "n": 0, "plus": 0, "missed": 0.0, "bots": set(),
                                         "kinds": set()})
        a["n"] += 1
        a["plus"] += v > 0
        a["missed"] += v
        a["bots"].add(r[2])
        a["kinds"].add(r[1])
    out = []
    for a in agg.values():
        a["missed"] = round(a["missed"], 2)
        a["bots"], a["kinds"] = sorted(a["bots"])[:6], sorted(a["kinds"])
        out.append(a)
    return sorted(out, key=lambda a: -a["missed"])


def red_cuts(table: list[dict]) -> list[dict]:
    """Красный класс: упущено ≥ CONTROLLER_CUT_USD, или ≥ CONTROLLER_CUT_N срезов в плюс, когда это не монетка
    (доля в плюс ≥ CONTROLLER_CUT_SHARE, 60%) и деньги заметны (≥ четверти порога в $).
    05.12 вызов №660: «кошелёк не дублирует ядро» — 9 из 17 в плюс на $0,3: шум звал как беду."""
    usd, n = _f("CONTROLLER_CUT_USD", 20), int(_f("CONTROLLER_CUT_N", 5))
    share = _f("CONTROLLER_CUT_SHARE", 0.6)
    return [a for a in table if not a["law"] and a["missed"] > 0 and (
        a["missed"] >= usd or (a["plus"] >= n and a["plus"] >= share * a["n"] and a["missed"] >= usd / 4))]


# ---------- три уровня ----------

def _chk(cid: str, name: str, ok: bool | None, value: str, owner: str) -> dict:
    return {"id": cid, "name": name, "ok": ok, "value": value, "owner": owner}


def minimum(eng, u: dict, pos: list[dict]) -> list[dict]:
    """Уровень 1 — «как у фондов»: практика есть и соблюдается вживую."""
    out = []
    no_stop = [f"{p['bot']} {p['coin']}" for p in pos if p.get("stop") is None]
    out.append(_chk("M1", "стоп у каждой позиции", not no_stop, ", ".join(no_stop[:3]) or "все со стопом", "законы"))
    # 05.12 вызов №664: мерило — действующий закон, а не буква «как у фондов». В режиме обучения (только демо,
    # «да» Станислава 08:29/10:00 UTC) сделка ≤1%×learning.trade_k (1,5%), день ≤ learning.day_law (10%).
    from . import learning
    trade_cap = 1.0 * learning.trade_k()
    day_cap = learning.day_law(0.03)
    big = [f"{p['bot']} {p['coin']} {p['risk_pct']}%" for p in pos if (p.get("risk_pct") or 0) > trade_cap]
    out.append(_chk("M2", f"риск позиции до стопа ≤{trade_cap:g}% счёта", not big, ", ".join(big[:3]) or f"≤{trade_cap:g}%",
                    "законы"))
    core = ((u.get("dial") or {}).get("core") or {})
    eq = float(eng.account.equity(eng.prices or {}) or 0) or 1.0
    dr = core.get("day_risk")
    out.append(_chk("M3", f"дневной риск книги (VaR99) ≤{day_cap:.0%} счёта", None if dr is None else dr / eq <= day_cap,
                    "нет данных" if dr is None else f"{dr / eq:.1%}", "лимиты/VaR"))
    bt = u.get("beta") or {}
    bp, cap = bt.get("beta_pct"), bt.get("cap") or 0.3
    out.append(_chk("M4", "бета книги к BTC в потолке", None if bp is None else abs(bp) <= cap + 1e-9,
                    "нет данных" if bp is None else f"{bp:+.0%} из ±{cap:.0%}", "Торговая модель"))
    caps = core.get("capsules") or {}
    # 05.12 п.19: закон «≤50% на стратегию» меряется к дневному риск-бюджету книги (как capsule_var_room), а не к сумме
    # капсул: 93% у тренда при пустых соседях — недогруз остальных (H6), а не нарушение закона
    law = {k: v for k, v in caps.items() if v.get("budget_share") is not None}
    if law:
        top = max(law.items(), key=lambda kv: kv[1]["budget_share"] - kv[1].get("cap", 0.5))
        bad = [k for k, v in law.items() if v["budget_share"] > v.get("cap", 0.5) + 1e-9]
        out.append(_chk("M5", "ни одна капсула сверх закона доли в риск-бюджете (≤50%; обучение — незащищённый, "
                              "сильный тренд до 90%)", not bad,
                        f"{top[0]} {top[1]['budget_share']:.0%} бюджета из ≤{top[1].get('cap', 0.5):.0%}"
                        + (f"; {top[1].get('share_var', 0):.0%} риска книги" if top[1].get("share_var") else ""),
                        "пул ботов"))
    else:
        top = max(caps.items(), key=lambda kv: kv[1].get("share_var", 0), default=None)
        out.append(_chk("M5", "ни одна капсула >50% риска (risk-parity)",
                        None if top is None else top[1].get("share_var", 0) <= 0.5,
                        "нет данных" if top is None else f"{top[0]} {top[1].get('share_var', 0):.0%} риска",
                        "пул ботов"))
    ns = bt.get("neutral_share")
    out.append(_chk("M6", "рыночно-нейтральная доля книги >0", None if ns is None else ns > 0,
                    "нет данных" if ns is None else f"{ns:.0%}", "Торговая модель"))
    # 05.12 (11:30 NY): пауза Центра на демо — не блок, а ×0,5 с тенью (pauses.center_half); паузой считаем только то,
    # что реально не пускает бота (pauses.blocks), иначе M7 краснел на уже переведённой в ×0,5 паузе
    from . import pauses as _pz
    paused = {b: w for b, w in (getattr(eng, "bot_paused", None) or {}).items()
              if w and not is_law(str(w)) and _pz.blocks(eng, b)}
    out.append(_chk("M7", "пауз нет — только условия и ×0,5 (правило №8)", not paused,
                    "; ".join(f"{b}: {str(w)[:40]}" for b, w in list(paused.items())[:3]) or "пауз нет", "мозг/надзор"))
    try:
        from .exits import STATS
        un = sum(v for k, v in STATS.items() if k.startswith("unowned:"))
    except Exception:  # noqa: BLE001
        un = 0
    out.append(_chk("M8", "у выхода один владелец", un == 0, f"закрытий без владельца {un}", "Свести правила"))
    return out


def _moves(eng, now: float, hours: int = 24) -> list[tuple[str, float]]:
    """Ход монет за сутки по часовым свечам и живой цене: [(монета, ход)], сильнейшие первыми."""
    out = []
    for c, bars in (getattr(eng, "hist", None) or {}).items():
        px = (eng.prices or {}).get(c)
        old = [b for b in bars if b.t <= now - hours * 3600]
        if px and old and old[-1].close > 0:
            out.append((c, px / old[-1].close - 1))
    return sorted(out, key=lambda x: -abs(x[1]))


def hybrid(eng, u: dict, pos: list[dict], reds: list[dict], moves: list[tuple[str, float]], now: float) -> list[dict]:
    """Уровень 2 — «наш гибрид»: скорость, загрузка, участие в сильных трендах, службы не режут прибыль."""
    out = []
    ru = u.get("risk_use")
    need = _f("CONTROLLER_RISK_USE", 0.6)
    out.append(_chk("H1", f"риск-бюджет в работе ≥{need:.0%}", None if ru is None else ru >= need,
                    "нет данных" if ru is None else f"{ru:.0%}", "загрузка капитала"))
    g1, gmin = u.get("gross1"), _f("CONTROLLER_GROSS_MIN", 1.0)
    out.append(_chk("H2", f"валовая загрузка ≥{gmin:.0%} (ступень)", None if g1 is None else g1 >= gmin,
                    "нет данных" if g1 is None else f"{g1:.0%}", "загрузка капитала"))
    strong = [(c, m) for c, m in moves[:5] if abs(m) >= _f("CONTROLLER_TREND_MIN", 0.03)]
    held = {(p["coin"], 1 if p["side"] == "лонг" else -1) for p in pos}
    rode = [c for c, m in strong if (c, 1 if m > 0 else -1) in held]
    out.append(_chk("H3", "книга едет в сильнейших трендах суток (≥2 из топ-5)",
                    None if not strong else len(rode) >= min(2, len(strong)),
                    "сильных трендов нет" if not strong else
                    f"в {len(rode)} из {len(strong)}: " + ", ".join(f"{c} {m:+.0%}" for c, m in strong), "Торговая модель"))
    # 05.12 чекапы (В12): по brain.recent H4 видел 0 заявок, а надзор — 15–24. Источник — поминутный след заявок мозга
    # (brain.trail: время, отказ, причина) — тот же, что у перелива; «шевелится» = есть заявки И хоть одна прошла за час.
    asked = passed = 0
    for _b, tr in ((getattr(getattr(eng, "brain", None), "trail", None) or {}).items()):
        for t, rej, _w in list(tr):
            if now - t <= 3600:
                passed += not rej
                asked += now - t <= 1800
    out.append(_chk("H4", "модель торгует: заявки за 30 мин и хоть одна прошла за час", asked > 0 and passed > 0,
                    f"заявок за 30 мин {asked}, прошли за час {passed}", "скорость / мозг"))
    out.append(_chk("H5", "службы не режут прибыль (правила №1, №2)", not reds,
                    "; ".join(f"{a['cls']} ${a['missed']:.0f}/{a['plus']}" for a in reds[:3]) or "срезов в плюс нет",
                    "аудитор (владелец снятия)"))
    # 05.12 п.19, паритет риска как у фондов (AQR/Bridgewater): диверсификацию дают не урезанием сильной капсулы, а
    # загрузкой остальных — ≥ CONTROLLER_RP_N (3) капсул несут ≥ CONTROLLER_RP_MIN (10%) риска книги
    caps = ((u.get("dial") or {}).get("core") or {}).get("capsules") or {}
    n_rp, mn = int(_f("CONTROLLER_RP_N", 3)), _f("CONTROLLER_RP_MIN", 0.10)
    live = sorted(((k, v.get("share_var", 0)) for k, v in caps.items() if k != "?"), key=lambda kv: -kv[1])
    out.append(_chk("H6", f"паритет риска: ≥{n_rp} капсул несут ≥{mn:.0%} риска книги",
                    None if not live else sum(1 for _k, sv in live if sv >= mn) >= n_rp,
                    "нет данных" if not live else ", ".join(f"{k} {sv:.0%}" for k, sv in live[:5]),
                    "загрузка капитала"))
    return out


def ideal(eng, moves: list[tuple[str, float]], eq_hist: list[tuple[float, float]], now: float) -> dict:
    """Уровень 3 — «идеал»: взято книгой за сутки ÷ что дали бы сильнейшие 5 трендов при целевой загрузке."""
    eq = float(eng.account.equity(eng.prices or {}) or 0)
    old = [e for t, e in eq_hist if t <= now - 24 * 3600]
    hours = 24.0
    if not old:
        # 05.12 чекапы: после перезапуска окна нет (hours 0, «0% хода») — база — капитал на начало дня движка
        d0 = float(getattr(eng, "day_start_equity", 0) or 0)
        old = [d0] if d0 > 0 else [e for _t, e in eq_hist[:1]]
        hours = (now % 86400) / 3600 if d0 > 0 else (round((now - eq_hist[0][0]) / 3600, 1) if eq_hist else 0.0)
    took = eq - old[-1] if old else 0.0
    top = [abs(m) for _c, m in moves[:5]]
    ideal_usd = eq * _f("CONTROLLER_IDEAL_GROSS", 2.5) / 5 * sum(top) if top else 0.0
    ideal_usd *= min(1.0, max(hours, 1.0) / 24)        # окно короче суток — идеал за ту же часть суток
    return {"took_usd": round(took, 2), "ideal_usd": round(ideal_usd, 2),
            "capture": round(took / ideal_usd, 4) if ideal_usd > 0 else None,
            "top": [(c, round(m, 4)) for c, m in moves[:5]],
            "hours": round(hours, 1)}


TREND_CORE = ("trend", "breakout", "cta", "pyramid")


def _trend_target_usd(eng, coin: str, eq: float) -> float | None:
    """Размер позиции «как у фондов» для трендовой семьи: риск сделки (1% счёта × learning.trade_k) ÷ дистанция
    стопа тренда (2 ATR 4ч). None — нет истории монеты."""
    from . import learning
    from .arena import atr4
    hist = list((getattr(eng, "hist", None) or {}).get(coin) or [])
    px = (eng.prices or {}).get(coin) or (hist[-1].close if hist else 0)
    a = atr4(hist) if hist else 0.0
    if not px or a <= 0 or eq <= 0:
        return None
    dist = 2.0 * a / px
    return eq * 0.01 * learning.trade_k() / dist if dist > 0 else None


def trend_checks(eng, pos: list[dict], moves: list[tuple[str, float]]) -> list[dict]:
    """05.12 (Станислав 18:36 UTC: «тренд торговал копейками, повторно не входит, доливок не было»): то, чего
    контролёр не мерил весь день. H7 — размер трендовых позиций ядра к цели фондов (риск 1,5% ÷ стоп), H8 — доливка
    в сильном тренде (позиция дошла до цели, пирамида в деле), H9 — книга стоит в сильнейших трендах своей вселенной
    (повторный вход после стопа/ухода цены). Мерило — рынок, не процедура."""
    out = []
    try:
        eq = float(eng.account.equity(eng.prices or {}) or 0)
    except Exception:  # noqa: BLE001
        eq = 0.0
    by: dict = {}
    for p in pos:
        if p.get("bot") in TREND_CORE:
            d = 1 if p.get("side") == "лонг" else -1
            by[(p["coin"], d)] = by.get((p["coin"], d), 0.0) + float(p.get("usd") or 0)
    ratio = {}
    for (c, d), usd in by.items():
        t = _trend_target_usd(eng, c, eq)
        if t:
            ratio[(c, d)] = usd / t
    vals = sorted(ratio.values())
    med = vals[len(vals) // 2] if vals else None
    need = _f("CONTROLLER_TREND_SIZE_MIN", 0.5)
    worst = sorted(ratio.items(), key=lambda kv: kv[1])[:4]
    out.append(_chk("H7", f"размер тренда у цели фондов (риск {learning_k():g}% ÷ стоп 2 ATR), медиана ≥{need:.0%}",
                    None if med is None else med >= need,
                    "трендовых позиций ядра нет" if med is None else f"медиана {med:.0%} цели; " + ", ".join(
                        f"{c} {r:.0%}" for (c, _d), r in worst), "Торговая модель (размер = риск ÷ стоп)"))
    uni = set()
    for b in getattr(eng, "bots", []) or []:
        if getattr(b, "name", "") in TREND_CORE:
            uni |= set(getattr(b, "coins", []) or [])
    strong = [(c, m) for c, m in moves if c in uni and abs(m) >= _f("CONTROLLER_TREND_MIN", 0.03)][:5]
    held = [(c, m) for c, m in strong if (c, 1 if m > 0 else -1) in by]
    share = _f("CONTROLLER_REENTRY_SHARE", 0.6)
    miss = [f"{c} {m:+.0%}" for c, m in strong if (c, 1 if m > 0 else -1) not in by]
    out.append(_chk("H9", f"тренд стоит в сильнейших трендах своей вселенной (≥{share:.0%}, повторный вход)",
                    None if not strong else len(held) >= share * len(strong),
                    "сильных трендов нет" if not strong else f"в {len(held)} из {len(strong)}"
                    + (f"; нет позиции: {', '.join(miss)}" if miss else ""), "Торговая модель (повторный вход)"))
    pyr = 0
    try:
        pyr = sum(1 for q in eng.account.sleeves["pyramid"].positions.values() if q.qty)
    except Exception:  # noqa: BLE001
        pass
    lag = [f"{c} {ratio.get((c, 1 if m > 0 else -1), 0):.0%}" for c, m in held
           if ratio.get((c, 1 if m > 0 else -1), 0) < 1.0]
    bad = bool(lag) or (bool(strong) and not pyr)
    out.append(_chk("H8", "доливка в сильном тренде: позиция дошла до цели, пирамида в деле",
                    None if not strong else not bad,
                    "сильных трендов нет" if not strong else
                    (f"без доливки: {', '.join(lag[:4])}" if lag else "позиции у цели")
                    + f"; пирамида: {pyr} поз.", "Торговая модель (доливка + подтягивающий стоп)"))
    return out


def learning_k() -> float:
    from . import learning
    return round(learning.trade_k(), 2)


def line(rep: dict) -> str:
    """Строка для получасового чекапа: «минимум ✓/✗ · гибрид ✓/✗ · идеал X% хода»."""
    def lv(xs):
        bad = [x["id"] for x in xs if x["ok"] is False]
        return "✓" if not bad else "✗ " + ",".join(bad)
    cap = (rep.get("ideal") or {}).get("capture")
    return (f"минимум {lv(rep.get('minimum', []))} · гибрид {lv(rep.get('hybrid', []))} · идеал "
            + ("—" if cap is None else f"{cap:.0%} хода"))


class Controller:
    def __init__(self, state_dir: Path | None):
        self.dir = Path(state_dir) if state_dir else None
        self.last = 0.0
        self.calls: list[tuple] = []
        self.eq_hist: list[tuple[float, float]] = []
        self.bad_since: dict[str, float] = {}
        self._load()

    def _load(self) -> None:
        if self.dir is None:
            return
        try:
            d = json.loads((self.dir / FILE).read_text())
            if not CUTS:
                CUTS.extend(d.get("cuts", [])[-CUTS.maxlen:])
            self.eq_hist = [tuple(x) for x in d.get("eq_hist", [])]
            self.bad_since = {k: float(v) for k, v in (d.get("bad_since") or {}).items()}
        except (OSError, ValueError, TypeError):
            pass

    def step(self, eng, now: float | None = None) -> list[tuple]:
        """Раз в CONTROLLER_EVERY_S. Пункты надзора [(уровень, книга, текст)] держатся, пока беда есть."""
        now = now or time.time()
        if not on() or now - self.last < EVERY_S:
            return self.calls
        self.last = now
        try:
            eq = float(eng.account.equity(eng.prices or {}) or 0)
            if eq > 0:
                self.eq_hist.append((now, eq))
                self.eq_hist = [x for x in self.eq_hist if now - x[0] <= 26 * 3600]
        except Exception:  # noqa: BLE001
            pass
        evaluate(eng.prices or {}, now)
        table = cut_table(now)
        reds = red_cuts(table)
        try:
            from . import utilization
            u = utilization.snapshot(eng, None)
        except Exception:  # noqa: BLE001
            u = {}
        try:
            from . import center_pack
            pos = center_pack.positions(eng)
        except Exception:  # noqa: BLE001
            pos = []
        moves = _moves(eng, now)
        rep = {"time_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
               "minimum": minimum(eng, u, pos), "hybrid": hybrid(eng, u, pos, reds, moves, now) + trend_checks(eng, pos, moves),
               "ideal": ideal(eng, moves, self.eq_hist, now), "cuts": table[:15]}
        rep["line"] = line(rep)
        calls = []
        if reds:
            # 05.12 (класс №650→№651, совет ветки чекапов): один вызов на все горячие классы, ключ устойчив — подробности
            # (суммы, классы, боты) после «. Главные причины отказов», их oversight._key не читает
            calls.append(("call", "основной", f"{PREFIX}: служба режет стратегию — срезы ушли в плюс, снять или сделать "
                          f"динамичным в этот час (владелец аудитор). Главные причины отказов: " + "; ".join(
                              f"{a['cls']} ${a['missed']:.0f}, в плюс {a['plus']} из {a['n']} ({', '.join(a['bots'][:3])})"
                              for a in reds[:4])))
        calls += [("call", "основной", f"{PREFIX}: минимум фондов ✗ {c['id']} {c['name']}: {c['value']} — {c['owner']}")
                  for c in rep["minimum"] if c["ok"] is False and c["id"] in ("M1", "M2", "M3")]
        # 05.12 (Станислав: «аудитор и контролёр весь день позволяли тренду торговать копейками»): гибрид ✗ раньше
        # жил только строкой чекапа и никого не звал. Теперь ✗ дольше CONTROLLER_HYB_CALL_MIN (30 мин) — вызов
        # владельцам в этот час; ключ устойчив, подробности — после «. Главные причины отказов».
        hold = _f("CONTROLLER_HYB_CALL_MIN", 30) * 60
        bad_now = {c["id"]: c for c in rep["hybrid"] if c["ok"] is False}
        self.bad_since = {k: v for k, v in self.bad_since.items() if k in bad_now}
        for k in bad_now:
            self.bad_since.setdefault(k, now)
        long_bad = [bad_now[k] for k in sorted(bad_now) if now - self.bad_since[k] >= hold]
        if long_bad:
            calls.append(("call", "основной", f"{PREFIX}: гибрид ✗ дольше 30 мин — чинить владельцам в этот час, "
                          f"аудитор проверяет. Главные причины отказов: " + "; ".join(
                              f"{c['id']} {c['name']}: {c['value']} — {c['owner']}" for c in long_bad[:5])))
        self.calls = calls
        if self.dir is not None:
            try:
                (self.dir / FILE).write_text(json.dumps(
                    dict(rep, cuts_raw_n=len(CUTS), cuts=[list(r) for r in CUTS][-2000:], eq_hist=self.eq_hist[-400:], bad_since=self.bad_since,
                         table=table[:15]), ensure_ascii=False, default=str))
            except OSError:
                pass
        return calls
