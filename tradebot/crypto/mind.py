"""Мышление мозга о рынке целиком (05.12, Станислав: «что делал целый день мозг… он мозгом своим думал, или только
разбирал заявки?»).

Корень: мозг (brain.py) — диспетчер заявок: каждую проверяет по лимитам, урезает, отказывает. Ни один код не задавал
вопрос «идёт сильный ход — сколько мы берём и почему так мало». В обвал BTC 04–05.12 (−14% за сутки) книга взяла +4,2%
(30% хода), тренд и CTA стояли на $8–122 на монету.

Как у фондов: CTA и мультистраты распределяют риск по режиму — в подтверждённом тренде трендовая корзина получает
больше риска (risk budgeting по режиму, AHL/Man, Winton), позицию ведут по дневной волатильности. Наш гибрид — скорость:
мысль раз в час на каждом закрытии (на сервере — каждую минуту по последней цене), сразу действие в рамках законов.

Что делает think(eng) раз в час (только основной счёт):
  1) сила тренда по каждой монете книги: ход за 72 ч и средние EMA24/EMA72 в одну сторону, в единицах дневной
     волатильности → список «сильных» (для разведки и чекапа — mind.json);
  2) «сильный тренд → разгон»: при сильном рынке BTC (factor.strong) трендовые рукава получают mind_k (размер ×k, до
     MIND_K_MAX), каждая сделка — дальше через все проверки мозга и законы (VaR −3%, ≤1%, бета, плечо);
  3) самопроверка упущенной прибыли: книга за 24 ч взяла < MIND_CAPTURE (30%) хода BTC при сильном рынке → k растёт на
     шаг и мозг пишет почему; тренд ослаб — k возвращается к 1;
  4) табель дня: сколько заявок разобрано и сколько раз мозг думал о рынке (mind.json → отчёты).
MIND=off — выключить (mind_k = 1 у всех).
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

from . import ddbasis


def _f(k: str, d: float) -> float:
    try:
        return float(os.getenv(k, str(d)) or d)
    except ValueError:
        return d


def on() -> bool:
    return os.getenv("MIND", "on").strip().lower() not in ("off", "no", "0")


def _ema(xs, n):
    k = 2 / (n + 1)
    e = xs[0]
    for x in xs[1:]:
        e = x * k + e * (1 - k)
    return e


def strength(hist) -> tuple[int, float]:
    """(+1/−1/0, сила): ход за 72 ч в дневных сигмах; направление — только если EMA24/EMA72 согласны с ходом."""
    if not hist or len(hist) < 96:
        return 0, 0.0
    cl = [b.close for b in hist[-24 * 14:]]
    r72 = cl[-1] / cl[-73] - 1
    rets = [cl[i] / cl[i - 1] - 1 for i in range(1, len(cl))]
    mu = sum(rets) / len(rets)
    sd = math.sqrt(sum((x - mu) ** 2 for x in rets) / len(rets)) * math.sqrt(24) or 1e-9
    s = r72 / (sd * math.sqrt(3))
    e24, e72 = _ema(cl[-150:], 24), _ema(cl[-150:], 72)
    d = 1 if r72 > 0 and e24 > e72 else (-1 if r72 < 0 and e24 < e72 else 0)
    return d, s


def think(eng) -> str:
    """Раз в час из движка основного. Возвращает событие для ленты или ''."""
    if not on() or hasattr(eng, "arena_names"):
        return ""
    st = eng.__dict__.setdefault("mind_st", {"k": 1.0, "thoughts": 0, "eq": []})
    st["thoughts"] += 1
    hist = getattr(eng, "hist", {}) or {}
    strong = {}
    for c, h in hist.items():
        d, s = strength(h)
        if d and abs(s) >= _f("MIND_STRONG_SIGMA", 1.5) and abs(h[-1].close / h[-73].close - 1) >= 0.05:
            strong[c] = round(s, 2)
    st["strong"] = dict(sorted(strong.items(), key=lambda x: -abs(x[1]))[:15])
    eq = eng.account.equity(eng.prices or {})
    st["eq"] = (st.get("eq") or [])[-23:] + [eq]
    from . import factor
    d = factor.strong(eng)
    btc = hist.get("BTC") or []
    k0 = st["k"]
    why = ""
    # 05.12 Станислав 08:34 UTC: «геометрия… ступенькой: 7, 10, 15, 20… если туда идёт тренд — разгоняем». Лестница:
    # каждый час подтверждённого сильного рынка трендовым +шаг (×2 шага, если книга берёт < MIND_CAPTURE хода), до
    # потолка kmax; тренд ослаб — сразу ×1. Каждая ступень проходит все проверки мозга и законы.
    kmax = kmax_now()
    sh = st.get("sh") or {}
    if sh.get("bad", 0) >= int(_f("MIND_SHADOW_N", 6)) and sh.get("with", 0) < sh.get("at1", 0):
        kmax = 1.0
        why = f"тень: разгон {sh['with']:+.0f}$ против {sh['at1']:+.0f}$ на ×1 — лестница стоит, разбираю корень"
    step = _f("MIND_K_STEP", 0.25)
    if d:
        n = 1
        cap = None
        if len(btc) >= 25 and len(st["eq"]) >= 24:
            move = abs(btc[-1].close / btc[-25].close - 1)
            got = st["eq"][-1] / st["eq"][0] - 1
            cap = got / move if move > 1e-9 else 1.0
            st["capture"] = round(cap, 3)
            if move >= 0.04 and cap < _f("MIND_CAPTURE", 0.30):
                n = 2
                why = (f"BTC {'+' if d > 0 else '−'}{move:.1%} за сутки, книга взяла {got:+.1%} ({cap:.0%} хода < "
                       f"{_f('MIND_CAPTURE', 0.30):.0%})")
        st["k"] = min(st["k"] + n * step, kmax)
        why = why or (f"сильный {'рост' if d > 0 else 'спад'} BTC" + (f", книга берёт {cap:.0%} хода" if cap is not None else "")
                      + f" — ступень разгона ×{st['k']:g}")
    else:
        st["k"] = 1.0
    # 05.12 Станислав 08:15 UTC: «в неопределённости работают все боты, а по ходу дня капитал перетекает к разгону».
    # Как у мультистрат-фондов (risk budgeting по режиму): в подтверждённом тренде сетки и лесенки (ставка на возврат к
    # средней) получают ×MIND_RANGE_K (0,5) — без пауз, правило 8; в неопределённости все ×1. История LIVE 04–05.12:
    # сетка −$176 в обвал BTC — главный минус окна.
    kr = _f("MIND_RANGE_K", 0.5) if d else 1.0
    st["k_range"] = kr
    for b in getattr(eng, "bots", []):
        b.mind_k = st["k"] if (ddbasis.is_trend(b.name, b) or (d < 0 and is_storm(b.name))) \
            else (kr if is_range(b.name) else 1.0)
    _shadow(eng, st, k0)
    try:
        st["reviews_day"] = int(sum(getattr(eng.brain, "day", {}).values()))
    except Exception:  # noqa: BLE001
        st["reviews_day"] = 0
    st["why"] = why
    if st["k"] != k0:
        st["event_t"] = getattr(eng, "now", 0) or 0     # think.py: событие → план ИИ раньше часа (через ≥ 10 мин)
        _log_row(eng, st, k0)
    _save(eng, st)
    if st["k"] != k0:
        return (f"🧠 Мозг думает о рынке: {why or 'тренд ослаб'} — трендовым рукавам размер ×{st['k']:g} "
                f"(было ×{k0:g}); законы и все проверки — как всегда. Сильные монеты: "
                + (", ".join(f"{c} {s:+.1f}σ" for c, s in list(st['strong'].items())[:6]) or "нет"))
    return ""


STORM = ("rally_short", "retest_short", "strong_weak", "alts_btc")


def is_storm(name: str) -> bool:
    """Шорт-рукава падающего рынка (bear.py): в подтверждённом спаде разгоняются вместе с трендом (протокол «шторм»).
    capit_bounce (лонг отскока) не разгоняем — он против хода."""
    return any(x in name for x in STORM)


def is_range(name: str) -> bool:
    """Рукава «возврат к средней», которые в подтверждённом тренде уступают риск трендовым (не нейтральные пары)."""
    return any(x in name for x in ("grid", "ladder"))


def _trend_pnl(eng) -> float:
    try:
        p = eng.prices or {}
        return float(sum(sl.equity(p) - getattr(sl, "capital", 0.0) for n, sl in eng.account.sleeves.items()
                         if ddbasis.is_trend(n, next((b for b in eng.bots if b.name == n), None))))
    except Exception:  # noqa: BLE001
        return 0.0


def _shadow(eng, st: dict, k0: float) -> None:
    """Тень решения > ×1 (Станислав 08:20 UTC: «каждое решение мозга больше ×1 — с тенью»): с начала разгона копим
    итог трендовых рукавов с разгоном и оценку «как было бы на ×1» (итог часа ÷ k). Минус разгона против ×1 на
    ≥ MIND_SHADOW_N (6) ступенях подряд → потолок лестницы на сутки ×1 (не наказание, а сигнал разобрать корень)."""
    pnl = _trend_pnl(eng)
    last = st.get("tp")
    st["tp"] = pnl
    if last is None or k0 <= 1.0:
        if st["k"] <= 1.0:
            st.pop("sh", None)
        return
    dh = pnl - last
    sh = st.setdefault("sh", {"with": 0.0, "at1": 0.0, "n": 0, "bad": 0})
    sh["with"] = round(sh["with"] + dh, 2)
    sh["at1"] = round(sh["at1"] + dh / k0, 2)
    sh["n"] += 1
    sh["bad"] = sh["bad"] + 1 if dh < 0 else 0


def _log_row(eng, st: dict, k0: float) -> None:
    if not getattr(eng, "persist", False):
        return
    try:
        p = Path(eng.cfg.state_dir) / "mind_log.csv"
        new = not p.exists()
        with p.open("a", encoding="utf-8") as f:
            if new:
                f.write("t,k0,k,k_range,capture,with,at1,why\n")
            sh = st.get("sh") or {}
            why = str(st.get("why", "")).replace(",", ";")
            f.write(f"{eng.now},{k0},{st['k']},{st.get('k_range', 1)},{st.get('capture', '')},"
                    f"{sh.get('with', '')},{sh.get('at1', '')},{why}\n")
    except Exception:  # noqa: BLE001
        pass


def text(eng) -> str:
    """Одна строка для плана ИИ (think.plan_case) и чекапа."""
    st = getattr(eng, "mind_st", None) or {}
    if not st:
        return ""
    sh = st.get("sh") or {}
    return (f"мышление мозга: разгон трендовых ×{st.get('k', 1):g}, сетки ×{st.get('k_range', 1):g}"
            + (f", книга взяла {st['capture']:.0%} хода BTC за сутки" if st.get("capture") is not None else "")
            + (f"; тень разгона: с разгоном {sh['with']:+.0f}$, на ×1 было бы {sh['at1']:+.0f}$" if sh else "")
            + "; сильные: " + (", ".join(f"{c} {s:+.1f}σ" for c, s in list((st.get('strong') or {}).items())[:6]) or "нет")
            + (f". Почему: {st['why']}" if st.get("why") else ""))


def _save(eng, st: dict) -> None:
    if not getattr(eng, "persist", False):
        return
    try:
        p = Path(eng.cfg.state_dir) / "mind.json"
        p.write_text(json.dumps({"t": eng.now, "k": st["k"], "why": st.get("why", ""), "capture": st.get("capture"),
                                 "strong": st.get("strong", {}), "thoughts": st["thoughts"],
                                 "reviews_day": st.get("reviews_day", 0), "k_range": st.get("k_range", 1.0),
                                 "shadow": st.get("sh")}, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def kmax_now() -> float:
    """Потолок лестницы разгона: MIND_K_MAX (1,5); в режиме обучения на демо — LEARN_MIND_K_MAX (3)."""
    from . import learning
    return _f("LEARN_MIND_K_MAX", 3.0) if learning.on() else _f("MIND_K_MAX", 1.5)


def k_of(bot) -> float:
    try:
        return min(max(float(getattr(bot, "mind_k", 1.0) or 1.0), _f("MIND_RANGE_K", 0.5)), kmax_now())
    except (TypeError, ValueError):
        return 1.0
