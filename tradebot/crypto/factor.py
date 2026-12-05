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
# 04.12 карта конфликтов аудитора: числа потолка беты живут только в riskdial (beta_caps/beta_cap); здесь — чтение.
BETA_STRONG_SCORE = 3      # из 4 базовых голосов отдела режима (EMA 3 дня, EMA 10 дней, 50 дней, ширина рынка)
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


def _btc(eng) -> tuple[str, int]:
    """Сила рынка BTC: (strong/neutral/weak, направление). Один источник с отборщиком мозга — kb.select.btc_state
    (PR 345: ход за 72 ч ≥5% и EMA24/EMA72 в одну сторону — сильный, <2% или средние спорят — слабый). Пока его
    нет в main — по отделу режима: боковик слабый, рост/падение — средний, ≥ BETA_STRONG_SCORE голосов или шок — сильный."""
    try:
        from tradebot.kb.select import btc_state
    except ImportError:
        btc_state = None
    if btc_state is not None:
        try:
            st = btc_state(eng)
            r = st.get("r72")
            if r is not None:                     # без свечей BTC (мало истории) — отдел режима
                return st.get("state", "neutral"), (1 if r > 0 else -1 if r < 0 else 0)
        except Exception:  # noqa: BLE001 — замер не должен ломать торговлю
            pass
    d = getattr(eng, "desk", None)
    st = int(getattr(d, "state", 0) or 0)
    if not st:
        return "weak", 0
    sc = abs(int(getattr(d, "score", 0) or 0))
    shock = float(getattr(d, "shock_until", 0) or 0) > float(getattr(eng, "now", 0) or 0)
    return ("strong" if sc >= _f("BETA_STRONG_SCORE", BETA_STRONG_SCORE) or shock else "neutral"), st


def strong(eng) -> int:
    """+1 сильный рост BTC, −1 сильное падение, 0 — не сильный рынок."""
    k, d = _btc(eng)
    return d if k == "strong" else 0


def cap_now(eng, x: dict | None = None, side: int = 0) -> float:
    """Потолок чистой беты (доля счёта) для входа в сторону side. Владелец чисел — riskdial.beta_cap."""
    from . import riskdial
    return riskdial.beta_cap(eng, side)


def room(eng, coin: str, side: int, usd: float) -> tuple[str, float] | None:
    """Потолок зависимости основного счёта от BTC (04.12): чистая бета всей книги (Σ доллары × бета монеты, лонги минус
    шорты, все рукава) не больше cap_now (числа — riskdial.beta_caps); выше BETA_TARGET_EQ вход в ту же сторону — вдвое. Вход, который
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
    c = cap_now(eng, x, side)
    cap = c * eq
    from . import riskdial
    tgt = riskdial.beta_target(c) * eq            # зона «вдвое» перед потолком (владелец — riskdial)
    left = max((cap - cur) / b, 0.0)
    if cur + usd * b <= tgt:
        return None
    where = f"чистая бета книги {x['beta_pct']:+.0%} счёта, с заявкой {(x['beta_usd'] + side * usd * b) / eq:+.0%}"
    if left < usd:
        from . import riskdial
        mode = ("сильный тренд BTC — торгуем его как тренд" if strong(eng) == side else
                "направленный режим BTC" if c > riskdial.beta_caps()["weak"] + 1e-9 else "слабый рынок BTC или против режима")
        return f"зависимость от BTC: {where} — потолок {c:.0%} счёта ({mode})", left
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
    try:
        # 05.12 аудитор, опись лимитов 2b (В5): голую ногу у фондов не закрывают сразу, а хеджируют индексом, пока
        # пересмотр не найдёт пару. Бета-хедж книги (betahedge) считает и эти ноги → при включённом хедже льгота
        # NEUTRAL_ORPHAN_HEDGED_MIN (240 мин); у каждой ноги свой стоп, как всегда.
        from . import betahedge
        if betahedge.on():
            grace = max(grace, _f("NEUTRAL_ORPHAN_HEDGED_MIN", 240.0) * 60)
    except Exception:  # noqa: BLE001
        pass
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


def dust(eng) -> list[str]:
    """04.12 аудитор (правило №11): позиции дешевле минимальной заявки (MIN_OPEN_USD, $5) — остатки «пылевых» входов
    до PR 475 (ноги $0,00–0,14, qty 1e−18). Биржа такую позицию не держит, а у нас она считалась живой ногой: держала
    пересмотр книги пар сутки, занятость и место монеты. Закрываем сразу, у всех рукавов, причина — «пыль»."""
    if os.getenv("DUST_SWEEP", "on").lower() in ("off", "no", "0"):
        return []
    # Порог сметания ниже минимальной заявки: остаток $1–5 после частичного закрытия биржа держит (сетка, лесенка
    # закрывают его сами), на истории его сметание резало ядро (history-gate PR 478: IS −0,24%/мес). Пыль на сервере
    # была $0,00–0,14. Пересмотр пар считает живой ногой только ≥ MIN_OPEN_USD (paper.is_live) — это отдельно.
    floor = float(os.getenv("DUST_SWEEP_USD", "1") or 0)
    prices = getattr(eng, "prices", None) or {}
    out = []
    for b, sl in list(eng.account.sleeves.items()):
        for c, p in list(sl.positions.items()):
            q = getattr(p, "qty", 0) or 0
            px = prices.get(c)
            if q and px and abs(q) * px < floor:
                eng.account.close(b, c, px, f"пыль: позиция ${abs(q) * px:.2f} меньше минимальной заявки — не нога")
                out.append(f"{b}:{c}")
    return out
