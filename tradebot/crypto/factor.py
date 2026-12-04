"""Риск одного фактора: «не идём ли мы одной ставкой» (04.12.2026, Станислав: «мы идём одной ставкой… у фондов по-другому,
стратегия должна быть многогранной»).

Замер 04.12 01:50 UTC (основной демо-счёт): 12 позиций, все шорты, $749; бета к BTC −$720 = 96% денег в сделках —
одна ставка «BTC упадёт». 87% колебаний книги объясняет один фактор BTC. Монеты арены за 30 дней: связь с BTC
0,33 (PAXG)…0,93 (BNB), первая главная компонента объясняет 72% часовых движений 47 монет, в часы падения BTC > 1%
вместе с ним падают 86% монет. Значит, «много монет» — не диверсификация: диверсификация — это разные ИДЕИ (тренд,
относительная стоимость, кэрри, другой рынок — акции), а не разные тикеры.

Как у фондов (мультистратегийные Millennium / Citadel / Balyasny; риск-паритет Bridgewater): каждый «под» мерят по
чистой бете к рынку, центральная книга держит общий фактор в рамке, а капитал идёт в потоки дохода со слабой связью.
Здесь — то же, малым кодом:

  * exposure(eng)     — деньги в лонгах/шортах, чистая бета к BTC в $ и в долях счёта, доля беты в деньгах сделок,
                        бета каждого рукава, доля нейтральных книг;
  * one_bet(eng)      — флаг «одна ставка»: в сделках ≥ ONE_BET_MIN_GROSS счёта и |бета| ≥ ONE_BET_SHARE денег сделок;
                        по флагу риск-офис (вес нейтральных в кошельке ×DIVERSIFY_BOOST, по умолчанию 1 — история 04.12), риск-офис
                        пишет предупреждение (riskoffice.warnings), справка мозгу — text();
  * orphans(eng)      — нейтральная книга без второй стороны дольше NEUTRAL_ORPHAN_MIN минут закрывает оставшиеся ноги:
                        как у фондов пар — нога стопнулась, вторую не держат «голой» (02.12 пары арены: лонги выбило
                        золотым стопом, книга сутки жила одними шортами).

Это защита и измерение: торговлю основного ядра модуль не меняет (доли ядра — только карточкой Станислава).
"""
from __future__ import annotations

import os

ONE_BET_SHARE = 0.8        # |бета| ≥ 80% денег в сделках — одна ставка на BTC
ONE_BET_MIN_GROSS = 0.03   # и в сделках хотя бы 3% счёта (иначе это пыль, а не ставка)
BETA_CAP_EQ = 0.3          # 04.12 04:00 UTC Станислав: «снизить долю биткоина до 30%, 30% максимум» — чистая бета книги ≤ 30% счёта
BETA_CAP_FROM = 0.5        # 04.12 04:05 UTC «запускай всё, зарабатывать всем»: потолок входит плавно — с 50% до 30%
BETA_CAP_START = 1_796_357_400   # 2026-12-04 04:10 UTC — старт сжатия
BETA_CAP_DAYS = 7.0        # через 7 дней 30% при любом раскладе; раньше — по мере роста нейтральных книг
SKIP_ORPHAN = ("hedge", "carry", "basis")     # страховка и кэрри однобоки по устройству (вторая нога виртуальная/на BTC)


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)) or default)
    except ValueError:
        return default


def _betas(eng) -> dict:
    """Бета монет к BTC по часовым свечам 30 дней (riskoffice.beta), кэш на час."""
    h = int(getattr(eng, "now", 0) or 0) // 3600
    c = getattr(eng, "_factor_beta", None)
    if c and c[0] == h:
        return c[1]
    from .riskoffice import beta
    hist = getattr(eng, "hist", None) or {}
    btc = list(hist.get("BTC") or [])
    out = {}
    for coin, bars in hist.items():
        out[coin] = 1.0 if coin == "BTC" or not btc else beta(list(bars), btc)
    try:
        eng._factor_beta = (h, out)
    except AttributeError:
        pass
    return out


def exposure(eng) -> dict:
    from .codex import is_neutral
    prices = getattr(eng, "prices", None) or {}
    acc = eng.account
    eq = acc.equity(prices) or 1.0
    bt = _betas(eng)
    long_usd = short_usd = beta_usd = neutral_gross = 0.0
    by_bot: dict = {}
    for b, sl in acc.sleeves.items():
        for c, p in sl.positions.items():
            q = getattr(p, "qty", 0) or 0
            px = prices.get(c) or getattr(p, "avg", 0) or 0
            if not q or not px:
                continue
            usd = q * px
            bu = usd * bt.get(c, 1.0)
            if usd > 0:
                long_usd += usd
            else:
                short_usd -= usd
            beta_usd += bu
            by_bot[b] = by_bot.get(b, 0.0) + bu
            if is_neutral(b):
                neutral_gross += abs(usd)
    gross = long_usd + short_usd
    return {"equity": round(eq, 2), "long_usd": round(long_usd, 2), "short_usd": round(short_usd, 2),
            "gross_pct": round(gross / eq, 4), "beta_usd": round(beta_usd, 2), "beta_pct": round(beta_usd / eq, 4),
            "beta_share": round(abs(beta_usd) / gross, 3) if gross else 0.0,
            "neutral_share": round(neutral_gross / gross, 3) if gross else 0.0,
            "by_bot": {k: round(v, 2) for k, v in sorted(by_bot.items(), key=lambda kv: -abs(kv[1]))}}


def one_bet(eng, x: dict | None = None) -> bool:
    if os.getenv("ONE_BET_GUARD", "on").lower() in ("off", "no", "0"):
        return False
    try:
        x = x or exposure(eng)
    except Exception:  # noqa: BLE001 — замер не должен ломать торговлю
        return False
    return (x["gross_pct"] >= _f("ONE_BET_MIN_GROSS", ONE_BET_MIN_GROSS)
            and x["beta_share"] >= _f("ONE_BET_SHARE", ONE_BET_SHARE))


def cap_now(eng, x: dict | None = None) -> float:
    """Потолок беты сейчас (доля счёта): с BETA_CAP_FROM (50%) линейно до BETA_CAP_EQ (30%) за BETA_CAP_DAYS дней от
    BETA_CAP_START; раньше — по мере роста нейтральных книг: каждый % счёта в нейтральных книгах снимает % потолка."""
    lo, hi = _f("BETA_CAP_EQ", BETA_CAP_EQ), max(_f("BETA_CAP_FROM", BETA_CAP_FROM), _f("BETA_CAP_EQ", BETA_CAP_EQ))
    days = _f("BETA_CAP_DAYS", BETA_CAP_DAYS)
    t = (float(getattr(eng, "now", 0) or 0) - _f("BETA_CAP_START", BETA_CAP_START)) / 86400
    by_time = hi - (hi - lo) * min(max(t / days, 0.0), 1.0) if days > 0 else lo
    try:
        x = x or exposure(eng)
        by_neutral = hi - x["neutral_share"] * x["gross_pct"]
    except Exception:  # noqa: BLE001
        by_neutral = hi
    return round(max(lo, min(by_time, by_neutral)), 4)


def room(eng, coin: str, side: int, usd: float) -> tuple[str, float] | None:
    """Потолок зависимости основного счёта от BTC (04.12): чистая бета всей книги (Σ доллары × бета монеты, лонги минус
    шорты, все рукава) не больше BETA_CAP_EQ счёта; выше BETA_TARGET_EQ вход в ту же сторону — вдвое. Вход, который
    бету уменьшает, и монеты почти без связи с BTC (бета < 0,1) потолок не трогает. Возвращает (причина, сколько $
    ещё можно) или None. Это ужесточение риска: выходы и стопы не трогает."""
    if os.getenv("BETA_CAP", "on").lower() in ("off", "no", "0") or usd <= 0:
        return None
    try:
        b = _betas(eng).get(coin, 1.0)
        x = exposure(eng)
    except Exception:  # noqa: BLE001 — замер не должен ломать торговлю
        return None
    if b is None or b < 0.1:
        return None
    eq = x["equity"]
    cur = side * x["beta_usd"]                    # бета книги в сторону заявки
    c = cap_now(eng, x)
    cap = c * eq
    tgt = min(_f("BETA_TARGET_EQ", c), c) * eq    # BETA_TARGET_EQ < потолка — зона «вдвое» перед потолком
    left = max((cap - cur) / b, 0.0)
    if cur + usd * b <= tgt:
        return None
    where = f"чистая бета книги {x['beta_pct']:+.0%} счёта, с заявкой {(x['beta_usd'] + side * usd * b) / eq:+.0%}"
    if left < usd:
        return f"зависимость от BTC: {where} — потолок {c:.0%} счёта (к 11.12 — {_f('BETA_CAP_EQ', BETA_CAP_EQ):.0%})", left
    return f"зависимость от BTC: {where} — выше цели {tgt / eq:.0%}, размер вдвое", min(left, usd * 0.5)


def text(eng) -> str:
    x = exposure(eng)
    side = "на рост BTC" if x["beta_usd"] > 0 else "на падение BTC"
    s = (f"Фактор BTC: в сделках {x['gross_pct']:.0%} счёта (лонги ${x['long_usd']:,.0f}, шорты ${x['short_usd']:,.0f}); "
         f"чистая бета ${x['beta_usd']:+,.0f} ({x['beta_pct']:+.1%} счёта) — {x['beta_share']:.0%} денег в сделках — "
         f"ставка {side}; нейтральные книги {x['neutral_share']:.0%}.")
    if one_bet(eng, x):
        s += (" ⚠️ ОДНА СТАВКА: почти всё держится на одном движении BTC — нейтральные книги (пары, сила против "
              "слабости, альты против BTC) должны держать обе ноги; новые направленные входы — только по сильному сигналу.")
    return s


def orphans(eng) -> list[str]:
    """Закрыть ноги нейтральной книги, оставшейся однобокой дольше NEUTRAL_ORPHAN_MIN минут. Возвращает закрытое."""
    if os.getenv("NEUTRAL_ORPHAN", "on").lower() in ("off", "no", "0"):
        return []
    from .codex import family, is_neutral
    now = float(getattr(eng, "now", 0) or 0)
    grace = _f("NEUTRAL_ORPHAN_MIN", 60.0) * 60
    st = eng.__dict__.setdefault("_orphan_since", {})
    prices = getattr(eng, "prices", None) or {}
    out = []
    for b, sl in list(eng.account.sleeves.items()):
        base = b[4:] if b.startswith("sch_") else b
        if not is_neutral(b) or family(base) in SKIP_ORPHAN:
            continue
        legs = {c: p.qty for c, p in sl.positions.items() if getattr(p, "qty", 0)}
        if not legs or len({1 if q > 0 else -1 for q in legs.values()}) == 2:
            st.pop(b, None)
            continue
        t0 = st.setdefault(b, now)
        if now - t0 < grace:
            continue
        side = "лонги" if next(iter(legs.values())) > 0 else "шорты"
        for c in legs:
            if prices.get(c):
                eng.account.close(b, c, prices[c], f"нейтральная книга без второй стороны {int((now - t0) // 60)} мин "
                                                   f"(одни {side}) — голую ногу не держим, это ставка на рынок")
                out.append(f"{b}:{c}")
        st.pop(b, None)
    return out
