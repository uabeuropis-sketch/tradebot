"""Книга режимов (02.12.2026, просьба Станислава: «стратегия торговли должна соответствовать состоянию рынка;
мозг оперирует стратегиями, инструментами и ботами по ходу рынка»).

Как у профессионалов. Мультистратегийные фонды и CTA (Bridgewater «книга режимов», Man AHL, Millennium) заранее знают,
что держать в каждом состоянии рынка: трендовые стратегии зарабатывают в тренде и теряют в боковике (пила), возврат к
среднему (сетка, лесенка) — наоборот, а в шоке никто не ловит падающий нож. Рыночно-нейтральные книги (пары, керри,
базис) работают всегда. Живые цифры арены за 29.11–01.12 (рынок в боковике) это подтверждают: все трендовые и
пробойные копии в минусе, сетки и лесенки в плюсе.

Что делает модуль:
  1. РЕЖИМ — из отдела режима рынка основного счёта (арена слушает тот же): рост / падение / боковик и поверх — шок
     (BTC за 4 ч прошёл больше 6 средних часовых диапазонов, флаг на сутки).
  2. СЕМЬЯ каждого бота по устройству стратегии: сетка, возврат к среднему, тренд, пробой, импульс, нейтральная,
     скальпинг, контроль.
  3. КНИГА: режим → какие семьи входят. Бот, чья семья не подходит режиму, НОВЫХ входов и доборов не делает
     (мозг отклоняет «не тот режим»); выходы и стопы не трогаем никогда.
  4. ДОЛИ ОСНОВНОГО СЧЁТА по режиму: свободный капитал (без открытых позиций) раз в час переезжает к стратегиям,
     которые в этом режиме работают. Сразу при смене режима — то же самое.
  5. ПЛАН МОЗГА (02.12, Станислав: «главный трейдер — мозг, он нажимает на кнопки, боты — исполнители»): раз в
     PLAN_MIN минут (10) и сразу при смене режима мозг сам составляет план — для каждого бота: включён или нет,
     какие стороны (лонг/шорт), какие монеты и почему. Бот без плана не входит: его сигнал — предложение, мозг
     пускает его только если бот, монета и сторона есть в плане. План виден в /book и в статусе.
Контроли сравнения (v1_*, orig_*, монетка) книге не подчиняются: они мерило, а не стратегия.
Выключатель: REGIME_BOOK=off (возврат к v2 без книги).
"""
from __future__ import annotations

import os

FAMILY_BY_CLASS = {
    "GridBot": "grid", "LadderBot": "meanrev", "DCABot": "meanrev", "FlushBot": "meanrev",
    "TrendBot": "trend", "BreakoutBot": "breakout", "FastBreakoutBot": "breakout", "SqueezeBot": "breakout",
    "PyramidBot": "breakout", "RotationBot": "momentum",
    "PairsBot": "neutral", "RelValBot": "neutral", "CarryBot": "neutral", "BasisBot": "neutral", "HedgeBot": "neutral",
    "ScalpBot": "scalp", "CoinFlipBot": "control", "EnsembleBot": "control", "BearBot": "bear",
}
FAMILY_NAMES = {"grid": "сетка", "meanrev": "возврат к среднему (лесенка, DCA, выкуп пролива)", "trend": "тренд",
                "breakout": "пробой", "momentum": "импульс/ротация", "neutral": "рыночно-нейтральные (пары, керри, базис)",
                "scalp": "скальпинг", "bear": "медвежьи (шорт отскока и ретеста, сила/слабость, отскок капитуляции)",
                "control": "контроль"}
REGIME_NAMES = {"up": "рост", "down": "падение", "range": "боковик", "shock": "шок"}

# режим → семьи, которым можно входить (профессиональная раскладка, см. docstring)
BOOK: dict[str, set] = {
    "up": {"trend", "breakout", "momentum", "grid", "meanrev", "neutral", "scalp"},
    "down": {"trend", "breakout", "grid", "meanrev", "neutral", "scalp", "bear"},
    "range": {"grid", "meanrev", "neutral", "scalp", "bear"},
    "shock": {"trend", "breakout", "neutral", "bear"},
}
WHY_OFF = {
    ("range", "trend"): "в боковике тренд ловит пилу: на арене все трендовые копии в минусе",
    ("range", "breakout"): "в боковике пробои ложные: цена возвращается в диапазон",
    ("range", "momentum"): "в боковике нет устойчивой силы для ротации",
    ("down", "momentum"): "ротация только в лонг — в падении не работает",
    ("up", "bear"): "медвежьи боты в растущем рынке молчат: шортить рост — против рынка",
    ("shock", "grid"): "в шоке сетка ловит падающий нож",
    ("shock", "meanrev"): "в шоке не усредняемся и не ловим нож",
    ("shock", "scalp"): "в шоке спреды широкие и проскальзывание съедает скальпинг",
}
# доли основного счёта по режиму (шок не двигает доли: он длится сутки, хватает запрета входов)
MAIN_W: dict[str, dict] = {
    "up": {"grid": 0.40, "trend": 0.35, "breakout": 0.25, "ladder": 0.0},
    "down": {"grid": 0.40, "trend": 0.35, "breakout": 0.25, "ladder": 0.0},
    "range": {"grid": 0.60, "trend": 0.0, "breakout": 0.0, "ladder": 0.40},
}


def on() -> bool:
    return os.getenv("REGIME_BOOK", "on").lower() not in ("off", "no", "0")


def family(bot) -> str:
    if getattr(bot, "family", ""):          # 03.12: рукав CTA в ядре — семья «тренд» (в кошельке тот же класс — «bear»)
        return bot.family
    for cls in type(bot).__mro__:
        f = FAMILY_BY_CLASS.get(cls.__name__)
        if f:
            return f
    return ""


def is_control(name: str, fam: str = "") -> bool:
    return name.startswith(("v1_", "orig_")) or fam == "control"


def desk_of(e):
    """Отдел режима: на арене — тот же, что у основного счёта (если основной запущен в v2)."""
    main = getattr(e, "main", None)
    d = getattr(main, "desk", None) if main is not None and getattr(main, "v2", False) else None
    if d is None or d.t is None:
        d = getattr(e, "desk", None)
    return d


def regime(e) -> str:
    d = desk_of(e)
    if d is None or d.t is None:
        return ""
    if d.shock_until and d.shock_until > (getattr(e, "now", 0) or d.t):
        return "shock"
    return {1: "up", -1: "down"}.get(d.state, "range")


def regime_for(e, coin: str | None = None, hist=None) -> str:
    """Режим для решения по конкретной монете (04.12): у TradFi — свой рынок (tradfi.own_key по её цене),
    у крипты — отдел режима, как regime(e). Новые проверки «по режиму» по монете — только через эту функцию."""
    if coin and not _is_main(e):
        # на основном счёте TradFi — только запасные сетки на время шока крипты (shock_extra_coins): их допуск
        # задаёт режим крипты, а сторону бот всё равно берёт по своему рынку (Engine._own_market)
        from . import tradfi
        if tradfi.is_tradfi(coin):
            h = hist if hist is not None else (getattr(e, "hist", None) or {}).get(coin) or []
            return tradfi.own_key(coin, h)
    return regime(e)


def main_key(e) -> str:
    d = desk_of(e)
    if d is None or d.t is None:
        return ""
    return {1: "up", -1: "down"}.get(d.state, "range")


def core_cta(key: str = "") -> float:
    """Доля рукава тренда CTA в ядре основного (CORE_CTA_SHARE, 0 — выключен; не больше 0,2). Своя доля режима —
    CORE_CTA_SHARE_UP / CORE_CTA_SHARE_DOWN (03.12 карточка «CTA 15%, осторожно»: в падении 15%)."""
    v = os.getenv(f"CORE_CTA_SHARE_{key.upper()}") if key else None
    try:
        return max(0.0, min(0.2, float((v if v not in (None, "") else os.getenv("CORE_CTA_SHARE", "0")) or 0)))
    except ValueError:
        return 0.0


def core_pyramid(key: str = "") -> float:
    """05.12 фирменная модель Mercury («исторический тренд» — обвал BTC 02–05.12, Станислав: «надо было разгонять
    прибыль»): рукав «пирамида» в ядре — пробой 10-дневного края по режиму монеты, добор на каждом +1 ATR в плюсе (до 4
    частей), у каждого добора свой риск, общий стоп подтягивается к последнему добору (как «черепахи» и CTA: Dennis,
    Man AHL). Доля CORE_PYRAMID_SHARE (_UP/_DOWN), только в росте и падении; 0 — выключен; не больше 0,3."""
    v = os.getenv(f"CORE_PYRAMID_SHARE_{key.upper()}") if key else None
    try:
        return max(0.0, min(0.3, float((v if v not in (None, "") else os.getenv("CORE_PYRAMID_SHARE", "0")) or 0)))
    except ValueError:
        return 0.0


def core_neutral(key: str = "") -> float:
    """04.12 (полномочие Станислава 23:40 NY, шкала «рыночно-нейтральный источник в ядре»): доля рукава
    «относительная стоимость» (relval: лонг сильных к BTC + шорт слабых, ставка на рынок ≈ 0) в ядре основного.
    CORE_NEUTRAL_SHARE, своя доля режима — CORE_NEUTRAL_SHARE_UP/_DOWN/_RANGE; 0 — выключен; не больше 0,5
    (05.12 фирменная модель Mercury: нейтральная корзина — основа загрузки; потолок — закон «≤50% на стратегию»)."""
    v = os.getenv(f"CORE_NEUTRAL_SHARE_{key.upper()}") if key else None
    try:
        return max(0.0, min(0.5, float((v if v not in (None, "") else os.getenv("CORE_NEUTRAL_SHARE", "0")) or 0)))
    except ValueError:
        return 0.0


def core_neutral_any() -> float:
    return max(core_neutral(k) for k in ("", "up", "down", "range", "shock"))


def main_weights(key: str, e=None) -> dict:
    w = dict(MAIN_W.get(key) or MAIN_W["up"])
    for b in w:
        v = os.getenv(f"BOOK_W_{key.upper()}_{b.upper()}")
        if v is not None:
            w[b] = float(v)
    tot = sum(w.values()) or 1.0
    out = {b: v / tot for b, v in w.items()}
    C = core_cta(key) if core_cta() > 0 else 0.0
    if C > 0:
        # 03.12 карточка Станислава «Рукав 10% в ядро»: тренд CTA по всем монетам (лонг и шорт, гипотеза) — доля C
        # в росте и падении за счёт остальных пропорционально; в боковике тренду не место — капитал у сетки/лесенки
        # 05.12 07:40 NY: и в шоке — CTA по всем монетам в обе стороны и есть источник сигналов в обвале (как у CTA-фондов
        # в 2008/2020: кризис — их лучший период); семья тренда в шоке входит. Откат: CORE_CTA_SHARE_SHOCK=0.
        c = core_cta(key) if key in ("up", "down", "shock") else 0.0
        out = {b: v * (1 - c) for b, v in out.items()}
        out["cta"] = c
    P = max(core_pyramid(k) for k in ("", "up", "down", "shock"))
    if P > 0:
        # 05.12 07:40 NY (координатор, «по умолчанию агрессивно»): пирамида и в шоке — обвал BTC 04.12 и есть
        # «исторический тренд», где книга взяла 30% хода; семья тренда в шоке входит (BOOK «shock»)
        pp = core_pyramid(key) if key in ("up", "down", "shock") else 0.0
        out = {b: v * (1 - pp) for b, v in out.items()}
        out["pyramid"] = pp
    if core_neutral_any() > 0:
        # 04.12 рыночно-нейтральный рукав ядра: доля N режима за счёт остальных пропорционально (во всех режимах,
        # семья «neutral» входит и в шоке; 0 в режиме — деньги у остальных)
        # доноры — CORE_NEUTRAL_FROM (по умолчанию все, кроме тренда: просьба ветки диверсификации 04.12 — нейтральный
        # рукав не отбирает долю у тренда ядра, на истории это стоило −1,6%/мес); донора нет — пропорционально всем
        n = core_neutral(key)
        don = [b.strip() for b in os.getenv("CORE_NEUTRAL_FROM", "grid,ladder,breakout,cta").split(",") if b.strip()]
        pool = sum(out.get(b, 0.0) for b in don)
        if pool > n:
            out = {b: (v - n * v / pool if b in don else v) for b, v in out.items()}
        else:
            out = {b: v * (1 - n) for b, v in out.items()}
        out["relval"] = n
    from . import betahedge
    if e is not None and getattr(e, "arena_names", None) is None and betahedge.share() > 0:
        # 04.12 бета-хедж книги (betahedge.py): своя доля во всех режимах за счёт остальных пропорционально
        h = betahedge.share()
        out = {b: v * (1 - h) for b, v in out.items()}
        out["hedge"] = h
    base = dict(out)                         # 04.12 единая модель: доли книги до наклонов — точка отсчёта общего предела
    if e is not None and getattr(e, "arena_names", None) is None:
        from . import booktilt               # Б-2: доли по свежей результативности (BOOK_PERF=on только по карточке)
        out = booktilt.apply(out)
    # Г-3 после booktilt (порядок согласован с веткой капитала): книга → CTA → результативность → уверенность → перелив
    if e is not None and key in ("up", "down"):
        out = confidence(out, e)
    if e is not None and getattr(e, "arena_names", None) is None:
        from . import rights                 # 04.12 право мозга «share»: доли ×0,5…×2, рамки 5–50%
        if rights.enabled():
            out = rights.get(e).tilt(out, getattr(e, "now", 0) or 0)
        from ..kb import select as kbselect  # 04.12 отборщик по полкам базы — ядро только KB_SELECT_MAIN=on («да»)
        if kbselect.main_enabled():
            core = {b: v for b, v in out.items() if not b.startswith("sch_")}
            out = {**out, **kbselect.main_tilt(e, core)}
    if e is not None and getattr(e, "arena_names", None) is None:
        # 04.12 единая модель (docs/TRADING_MODEL_RU.md): наклоны долей — результативность (booktilt), уверенность
        # режима, право мозга, отборщик базы — это голоса ОДНОГО распределителя, а не цепочка: вместе не больше
        # ×TILT_MIN…×TILT_MAX от доли книги режимов (как риск-бюджет пода у мультистратов: ×0,5…×1,5 за пересмотр).
        out = clamp_tilt(base, out)
        if reflow_on():
            # перелив — мандат (стратегию не пускают или она простаивает): после наклонов, чтобы наклон не вернул
            # капитал заблокированной стратегии
            br = getattr(e, "brain", None)
            try:
                bl = br.blocked() if br is not None else {}
            except Exception as ex:  # noqa: BLE001 — перелив не должен ломать книгу
                print(f"reflow error: {type(ex).__name__}: {ex}", flush=True)
                bl = {}
            idl = {b: v for b, v in idle(out, e).items() if b not in bl}
            out = reflow(out, {**idl, **bl}, keep={b: IDLE_KEEP for b in idl})
    if e is not None:
        # 03.12 учебный кошелёк (toolkit.py): мозг выбрал стратегии под рынок — им доля SCHOOL_SHARE, ядру остальное.
        # Ни одна не подходит — вся доля у ядра (депозит не стоит). Рукава кошелька вне выбора — 0 (доводят позиции).
        from . import toolkit
        names = [b.name for b in getattr(e, "bots", []) if toolkit.is_school(b.name)]
        if names:
            sw = toolkit.weights(e) if not toolkit.guard(e) else {}
            km = toolkit.dd_mult(e)               # 05.12 правило 8: просадка кошелька — доля ×0,5, а не пауза
            if km < 1:
                sw = {b: v * km for b, v in sw.items()}
            S = sum(sw.values())
            out = {b: v * (1 - S) for b, v in out.items()}
            for n in names:
                out[n] = sw.get(n, 0.0)
    return out


DIRECTED = ("trend", "breakout", "cta")
NO_TILT = ("hedge",)    # страховка книги (бета-хедж) — не капитал для идей: наклонам и коридору не подлежит
TILT_MIN = float(os.getenv("TILT_MIN", "0.5"))
TILT_MAX = float(os.getenv("TILT_MAX", "1.5"))


def clamp_tilt(base: dict, out: dict) -> dict:
    """Общий предел наклонов долей ядра: каждая стратегия — в ×TILT_MIN…×TILT_MAX от доли книги режимов, сумма ядра та
    же, ни одна не больше 50% (закон #282). Стратегия, которой книга дала 0 или наклон дал 0 (мандат), остаётся с 0.
    Рукава кошелька не трогаем (их доли — toolkit)."""
    core = [b for b in out if not b.startswith("sch_") and b not in NO_TILT and base.get(b, 0) > 0 and out.get(b, 0) > 0]
    if len(core) < 2:
        return out
    lo = {b: base[b] * TILT_MIN for b in core}
    hi = {b: max(min(base[b] * TILT_MAX, CAP), base[b]) for b in core}   # долю самой книги предел не режет
    if all(lo[b] - 1e-12 <= out[b] <= hi[b] + 1e-12 for b in core):
        return out                           # наклоны в коридоре — ничего не меняем
    tot = sum(out[b] for b in core)
    w = {b: min(max(out[b], lo[b]), hi[b]) for b in core}
    for _ in range(20):                      # сумма ядра прежняя: недостающее/лишнее — тем, у кого есть место в коридоре
        gap = tot - sum(w.values())
        if abs(gap) <= 1e-12:
            break
        free = [b for b in core if (hi[b] - w[b] > 1e-12 if gap > 0 else w[b] - lo[b] > 1e-12)]
        if not free:
            break
        fs = sum(w[b] for b in free) or 1.0
        for b in free:
            w[b] = min(max(w[b] + gap * w[b] / fs, lo[b]), hi[b])
    res = dict(out)
    res.update(w)
    return res


def conf_mode() -> str:
    """Г-3 (03.12): REGIME_CONF=on — урезка работает; shadow — только считается и пишется; off — выключено."""
    v = os.getenv("REGIME_CONF", "shadow").lower()
    return v if v in ("on", "shadow", "off") else "shadow"


def conf_shift(w: dict, m: float) -> dict:
    """Направленные стратегии ×m, освобождённое — сетке и лесенке (возврат к среднему) до потолка 50%;
    не влезло — назад направленным пропорционально. Учебный кошелёк не трогаем."""
    out = dict(w)
    dirs = [b for b in DIRECTED if out.get(b, 0) > 0]
    recv = [b for b in ("grid", "ladder") if out.get(b, 0) > 0]
    if m >= 1 or not dirs or not recv:
        return out
    free = 0.0
    for b in dirs:
        free += out[b] * (1 - m)
        out[b] *= m
    for _ in range(3):
        room = {b: CAP - out[b] for b in recv if CAP - out[b] > 1e-9}
        if free <= 1e-9 or not room:
            break
        tot = sum(out[b] for b in room)
        given = 0.0
        for b in room:
            g = min(free * out[b] / tot, room[b])
            out[b] += g
            given += g
        free -= given
    if free > 1e-9:
        tot = sum(out[b] for b in dirs)
        for b in dirs:
            out[b] += free * out[b] / tot
    return out


def confidence(w: dict, e) -> dict:
    """Г-3: у режима за 7 дней нет преимущества (ход BTC в его сторону ≤ 0) → направленные вдвое, доля — сетке.
    Как у фондов: размер от уверенности в прогнозе. Только основной счёт (арена — свои доли)."""
    if getattr(e, "arena_names", None) is not None or conf_mode() == "off":
        return w
    d = desk_of(e)
    try:
        m = d.conf_mult() if d is not None and hasattr(d, "conf_mult") else 1.0
    except Exception as ex:  # noqa: BLE001
        print(f"confidence error: {type(ex).__name__}: {ex}", flush=True)
        return w
    e.conf_would = m                      # для отчёта: что сделала бы урезка в режиме shadow
    return conf_shift(w, m) if conf_mode() == "on" else w


REFLOW_KEEP = 0.2       # заблокированной стратегии остаётся 20% её доли: она продолжает подавать заявки и «стучаться»
CAP = 0.5               # #282: ни одна стратегия ядра не больше 50%


def reflow_on() -> bool:
    return os.getenv("BOOK_REFLOW", "on").lower() not in ("off", "no", "0")


IDLE_H = float(os.getenv("REFLOW_IDLE_H", "0"))   # 04.12: выкл — на истории 2–12 ч хуже main на свежем окне (−1,2…−2,0%/мес)
IDLE_KEEP = float(os.getenv("REFLOW_IDLE_KEEP", "0.2"))
_SEEN: dict = {}


def idle(w: dict, e) -> dict:
    """04.12 (полный чекап: загрузка 4%, тренд и пробой держат 72% ядра и за час ни одной заявки): доля стратегии ядра,
    у которой нет позиций и ни одного одобренного входа за REFLOW_IDLE_H часов, считается простаивающей и переливается
    (reflow) тем, кто входит, — как у фондов капитал уходит от менеджера без идей. Первый же вход или позиция — доля
    возвращается в следующую минуту. Первые IDLE_H часов после запуска процесса никого не считаем простаивающим.
    REFLOW_IDLE_H=0 (по умолчанию) — выключено: на истории тренд терял первый, самый доходный вход движения
    (входил с 20–50% доли). {бот: причина}."""
    if IDLE_H <= 0 or e is None:
        return {}
    now = getattr(e, "now", 0) or 0
    start = _SEEN.setdefault(id(e), now)
    if now - start < IDLE_H * 3600:
        return {}
    acc = getattr(e, "account", None)
    opens = getattr(getattr(e, "brain", None), "opens", None) or {}
    out = {}
    for b, v in w.items():
        if v <= 0 or b.startswith("sch_") or acc is None or b not in acc.sleeves:
            continue
        if any(getattr(p, "qty", 0) for p in acc.sleeves[b].positions.values()):
            continue
        last = opens.get(b)
        if last and last[-1] > now - IDLE_H * 3600:
            continue
        out[b] = f"простой: нет позиций и входов {IDLE_H:g} ч"
    return out


def reflow(w: dict, blocked: dict, keep: dict | None = None) -> dict:
    """03.12 Станислав («доля стоит без дела — почему мозг не распределил? почини срочно»): динамический риск-бюджет,
    как у фондов (капитал уходит от менеджера, который сейчас не может торговать, к тем, кто может). Стратегия ядра,
    которую мозг не пускает (законы С-5, Т-2 и др., brain.blocked), держит REFLOW_KEEP своей доли; остальное —
    работающим стратегиям этого режима пропорционально их весам, не выше 50% каждой. Лишнее сверх 50% — рукаву
    CTA, если он работает; не влезло — остаётся у прежней. Блок снят — доля возвращается в следующую минуту.
    Учебный кошелёк не трогаем (у него своя доля)."""
    core = {b: v for b, v in w.items() if not b.startswith("sch_") and b != "hedge"}   # хедж — не капитал для идей
    stuck = [b for b in core if b in blocked and core[b] > 0]
    live = [b for b in core if b not in blocked and core[b] > 0]
    if not stuck or not live:
        return dict(w)
    out = dict(w)
    free = 0.0
    for b in stuck:
        k = (keep or {}).get(b, REFLOW_KEEP)
        free += out[b] * (1 - k)
        out[b] = out[b] * k
    for _ in range(4):                       # раздаём по весам, упираясь в потолок 50%, пока есть кому
        room = {b: CAP - out[b] for b in live if CAP - out[b] > 1e-9}
        if free <= 1e-9 or not room:
            break
        tot = sum(core[b] for b in room)
        given = 0.0
        for b in room:
            g = min(free * core[b] / tot, room[b])
            out[b] += g
            given += g
        free -= given
    if free > 1e-9:                          # никому не влезло — назад заблокированным поровну их весам
        tot = sum(core[b] for b in stuck)
        for b in stuck:
            out[b] += free * core[b] / tot
    return out


PLAN_MIN = int(os.getenv("BRAIN_PLAN_MIN", "10"))
DIRECTIONAL = {"trend", "breakout", "momentum", "scalp"}
MEANREV = {"grid", "meanrev"}
RUN_MAX = float(os.getenv("BRAIN_PLAN_RUN_MAX", "6"))     # монета за сутки прошла ≥ 6 часовых диапазонов — не ловим


def _ema(xs, n):
    k = 2 / (n + 1)
    v = xs[0]
    for x in xs[1:]:
        v = x * k + v * (1 - k)
    return v


def _coin_view(e, coin) -> tuple[int, float | None]:
    """Собственный тренд монеты (цена к EMA 72 ч) и ход за сутки в часовых диапазонах."""
    h = (getattr(e, "hist", {}) or {}).get(coin) or []
    if len(h) < 80:
        return 0, None
    cl = [b.close for b in h[-216:]]
    tr = 1 if cl[-1] > _ema(cl, 72) else -1
    br = getattr(e, "brain", None)
    run = br._run_atr(coin) if br is not None else None
    return tr, run


def grid_shock_on() -> bool:
    """04.12 (Станислав: «нет плохих ботов — есть плохое назначение»; аудитор: в шоке сетка 51 отказ в час и доля
    сутки пустая). GRID_SHOCK_COIN=on: шок у BTC не закрывает сетку целиком — она работает на монетах, которые сами
    в своём боковике (режим по монете, как у маркетмейкеров: котировку снимают там, где поток токсичен, а не везде)."""
    return os.getenv("GRID_SHOCK_COIN", "on").lower() not in ("off", "no", "0")  # noqa: E501 (флаг)


def shock_fuse(e) -> str:
    """Предохранитель режима (аудитор 04.12): сетка/возврат к среднему в шоке за этот шок дали минус больше
    GRID_SHOCK_FUSE (0,3%) счёта — работа на спокойных монетах выключается до конца шока. Мерка — прибыль/убыток
    рукавов семьи (закрытые + открытые, без перекладки капитала) от начала шока; старые лоты тоже в мерке — строже."""
    d = desk_of(e)
    until = getattr(d, "shock_until", 0) or 0
    if not until or regime(e) != "shock":
        return ""
    acc, p = getattr(e, "account", None), getattr(e, "prices", None) or {}
    if acc is None:
        return ""
    fam_bots = [b.name for b in getattr(e, "bots", []) if family(b) in MEANREV]
    pnl = sum(acc.sleeves[n].equity(p) - acc.sleeves[n].capital for n in fam_bots if n in acc.sleeves)
    st = e.__dict__.setdefault("grid_shock_fuse", {})
    now = getattr(e, "now", 0) or 0
    if st.get("until") != until:
        # 04.12 (PR 439: шок снимается раньше 24 ч, когда рынок успокоился): «дребезг» — шок снят, через пару часов
        # новый. Это тот же обвал: память о минусе сетки и «выключено» сохраняются, если новый шок начался в течение
        # GRID_SHOCK_FUSE_MEM_H (12 ч) после последнего часа прошлого, иначе предохранитель обнулялся бы лазейкой.
        mem = float(os.getenv("GRID_SHOCK_FUSE_MEM_H", "12")) * 3600
        if st.get("seen") is not None and 0 <= now - st["seen"] <= mem:
            st["until"] = until
        else:
            st.clear()
            st.update(until=until, pnl0=pnl, eq0=max(acc.equity(p), 1e-9), off="")
    st["seen"] = now
    if st.get("off"):
        return st["off"]
    lim = float(os.getenv("GRID_SHOCK_FUSE", "0.003"))
    if lim > 0 and pnl - st["pnl0"] < -lim * st["eq0"]:
        st["off"] = (f"предохранитель режима: сетка в шоке −{(st['pnl0'] - pnl) / st['eq0']:.2%} счёта "
                     f"(порог {lim:.1%}) — отставшая монета догоняет, до конца шока сетка не входит")
    return st["off"]


def grid_shock_ok(e) -> bool:
    return grid_shock_on() and not shock_fuse(e)


def calm_why(e, coin: str, views: dict | None = None) -> str:
    """Почему монета НЕ спокойна в общем шоке (пусто — спокойна): ход за сутки ≥ GRID_SHOCK_RUN часовых диапазонов (3),
    ход за 12 ч ≥ GRID_SHOCK_MOVE (3%), связь с BTC за 24 ч ≥ GRID_SHOCK_CORR (0,6). Некрипто (золото, нефть, FX) —
    свой режим: суточный ход < RUN_MAX и та же проверка связи с BTC (в панике всё связанное продают вместе).
    04.12 (аудитор): причина по монете идёт в отказ мозга и в план, а не общая «книга режимов: рынок — шок»."""
    views = views if views is not None else {}
    if coin not in views:
        views[coin] = _coin_view(e, coin)
    _, run = views[coin]
    if run is None:
        return "мало свечей для оценки"
    from . import tradfi
    corr_max = float(os.getenv("GRID_SHOCK_CORR", "0.6"))
    if tradfi.market_of(coin) != "crypto":
        # 04.12 аудитор: в выходные свечи плоские («спокойно»), а на открытии гэп — входим, только пока базовый рынок
        # открыт на всю жизнь лота (GRID_SHOCK_LIFE_MIN)
        w = tradfi.lot_window(coin, getattr(e, "now", 0) or 0, float(os.getenv("GRID_SHOCK_LIFE_MIN", "60")) * 60)
        if w:
            return w
        if abs(run) >= RUN_MAX:
            return f"свой сильный ход {abs(run):.1f} диапазона за сутки"
    else:
        if abs(run) >= float(os.getenv("GRID_SHOCK_RUN", "3")):
            return f"свой ход {abs(run):.1f} диапазона за сутки"
        h = (getattr(e, "hist", {}) or {}).get(coin) or []
        if len(h) < 13 or not h[-13].close:
            return "мало свечей для оценки"
        mv = abs(h[-1].close / h[-13].close - 1)
        if mv >= float(os.getenv("GRID_SHOCK_MOVE", "0.03")):
            return f"ход за 12 ч {mv:.1%}"
    # как у маркетмейкеров: в общем шоке котируем только то, что не ходит вместе с BTC (связь за 24 ч < 0,6)
    c = btc_corr(e, coin)
    if c >= corr_max:
        return f"связь с BTC {c:.2f}"
    return ""


def coin_calm(e, coin: str, views: dict | None = None) -> bool:
    """Монета сама не в шоке (см. calm_why)."""
    return not calm_why(e, coin, views)


def shock_extra_coins() -> list[str]:
    """04.12 (аудитор, закон №2 «нет плохих ботов»): запасные инструменты сетки ОСНОВНОГО счёта на время шока —
    все её 20 альтов в шоке связаны с BTC ≥ 0,6, и сетка молчала (отказов ×201 за 2 ч). Не-крипто перпы Bybit
    (металлы, валюта, нефть) обычно в шоке крипты живут своей жизнью. В обычном режиме сетка их не берёт.
    GRID_SHOCK_EXTRA — свой список (пусто — выключить); индексы QQQ/SPY не берём: в панике падают вместе с BTC."""
    from . import tradfi
    allowed = set(tradfi.coins())
    raw = os.getenv("GRID_SHOCK_EXTRA", "XAU,XAG,EURUSD,GBPUSD,USDJPY,CL")
    return [c.strip().upper() for c in raw.split(",") if c.strip() and c.strip().upper() in allowed]


def _is_main(e) -> bool:
    return getattr(e, "arena_names", None) is None and bool(getattr(e, "v2", False))


def _tf_own_market(e, bot_name: str) -> bool:
    """TradFi-заявка судится по своему рынку (режим инструмента, часы базовой биржи, без плана крипты): на арене —
    всегда; на основном — всем, кроме запасной сетки шока (её допуск задаёт режим крипты, shock_pool)."""
    if not _is_main(e):
        return True
    b = next((x for x in getattr(e, "bots", []) if x.name == bot_name), None)
    return b is None or family(b) not in MEANREV


def shock_pool(e, b) -> list[str]:
    """Монеты, из которых мозг выбирает спокойные для сетки в шоке: свои + (основной счёт, семья «сетка») запасные."""
    own = list(getattr(b, "coins", []) or [])
    if not _is_main(e) or family(b) != "grid":
        return own
    hs = getattr(e, "hist", {}) or {}
    return own + [c for c in shock_extra_coins() if c not in own and len(hs.get(c) or []) >= 25]


def sync_extra(e) -> list[str]:
    """Раз в минуту (shock_keeper): запасные инструменты, которые мозг взял в план сетки в шоке, получают свечи бота
    (входят в b.coins) и свой шаг — GRID_SHOCK_STEP_ATR (2) часовых ATR, не меньше 0,3% (у валюты 2% — ни одной сделки).
    Вне шока запасной без позиции и лотов уходит из списка бота; с позицией — остаётся, пока сетка её не доведёт."""
    if not _is_main(e):
        return []
    extra = set(shock_extra_coins())
    if not extra:
        return []
    shock = regime(e) == "shock"
    plan = plan_of(e).get("bots", {}) if shock else {}
    acc = getattr(e, "account", None)
    out = []
    for b in getattr(e, "bots", []):
        if family(b) != "grid":
            continue
        sl = acc.sleeves.get(b.name) if acc is not None else None
        want = set(plan.get(b.name, {}).get("coins", [])) & extra if shock else set()
        steps = b.__dict__.setdefault("coin_step", {})
        k = float(os.getenv("GRID_SHOCK_STEP_ATR", "2") or 0)
        for c in sorted(want):
            if c not in b.coins:
                b.coins = list(b.coins) + [c]
                out.append(f"+{c}")
            if isinstance(getattr(b, "st", None), dict):
                b.st.setdefault(c, {})
            steps[c] = max(k * _atr_pct(e, c), 0.003)
        from . import tradfi
        for c in [c for c in b.coins if c in extra]:
            # к закрытию базового рынка (пятница 16:00 NY, пауза 17:00) лоты запасных — в ноль: гэп стоп не закроет
            q = sl.pos(c).qty if sl is not None else 0
            if q and not tradfi.base_open(c, (getattr(e, "now", 0) or 0) + 300):
                px = (getattr(e, "prices", {}) or {}).get(c)
                if px:
                    acc.close(b.name, c, px, f"сетка: {c} — базовый рынок закрывается через ≤5 мин, лоты в ноль "
                                             f"(гэп на открытии стоп не закроет)")
                    if isinstance(getattr(b, "st", None), dict):
                        b.st[c] = {}
                    out.append(f"0{c}")
        for c in [c for c in b.coins if c in extra and c not in want]:
            held = sl is not None and sl.pos(c).qty
            if held or (b.st.get(c) or {}).get("lots"):
                continue
            b.coins = [x for x in b.coins if x != c]
            steps.pop(c, None)
            out.append(f"-{c}")
    return out


def btc_corr(e, coin: str, n: int = 24) -> float:
    """Связь часовых доходностей монеты с BTC за n часов (Пирсон). Мало данных — 1 (считаем связанной)."""
    hs = getattr(e, "hist", {}) or {}
    a, b = hs.get(coin) or [], hs.get("BTC") or []
    if coin == "BTC":
        return 1.0
    if len(a) < n + 1 or len(b) < n + 1:
        return 1.0
    ra = [a[i].close / a[i - 1].close - 1 for i in range(-n, 0) if a[i - 1].close]
    rb = [b[i].close / b[i - 1].close - 1 for i in range(-n, 0) if b[i - 1].close]
    k = min(len(ra), len(rb))
    ra, rb = ra[-k:], rb[-k:]
    if k < 6:
        return 1.0
    ma, mb = sum(ra) / k, sum(rb) / k
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    va = sum((x - ma) ** 2 for x in ra) ** 0.5
    vb = sum((y - mb) ** 2 for y in rb) ** 0.5
    return cov / (va * vb) if va > 0 and vb > 0 else 0.0


def shock_lot(e, bot_name: str) -> float:
    """Множитель лота сетки в общем шоке (GRID_SHOCK_LOT, 0,5): работаем, но вдвое меньше — как мейкеры в волатильность."""
    if not grid_shock_ok(e) or regime(e) != "shock":
        return 1.0
    b = next((x for x in getattr(e, "bots", []) if x.name == bot_name), None)
    if b is None or family(b) not in MEANREV or family(b) in BOOK["shock"]:
        return 1.0
    try:
        return max(0.0, min(1.0, float(os.getenv("GRID_SHOCK_LOT", "0.5"))))
    except ValueError:
        return 0.5


def _shock_side(e) -> int:
    h = (getattr(e, "hist", {}) or {}).get("BTC") or []
    if len(h) < 6:
        return 0
    return 1 if h[-1].close > h[-5].close else -1


def make_plan(e) -> dict:
    """План мозга: бот → {on, sides, coins, why}. Мозг смотрит на рынок и решает, кто и как сейчас торгует."""
    key = regime(e)
    plan = {"t": getattr(e, "now", 0) or 0, "regime": key, "bots": {}}
    if not key:
        return plan
    side_by = {"up": {1}, "down": {-1}, "range": {1, -1}}
    views = {}
    from . import toolkit
    school_key = toolkit.regime(e)
    for b in getattr(e, "bots", []):
        if toolkit.is_school(b.name):
            # 03.12 учебный кошелёк: мозг включает стратегию по каталогу (toolkit.CATALOG), стороны — по её паспорту
            sp = toolkit.spec(b.name) or {}
            ok = school_key in sp.get("regimes", set()) and not toolkit.guard(e)
            plan["bots"][b.name] = {"on": ok, "sides": toolkit.sides(b.name, school_key) if ok else [],
                                    "coins": list(getattr(b, "coins", [])) if ok else [], "fam": "school",
                                    "why": (f"учебный кошелёк: {sp.get('name', b.name)} — для режима «{REGIME_NAMES.get(school_key, school_key)}»"
                                            + (" (ПРОТИВ РЫНКА, малый размер)" if sp.get("against") else ""))
                                    if ok else (toolkit.guard(e) or f"учебный кошелёк: {sp.get('name', b.name)} не для режима «{REGIME_NAMES.get(school_key, school_key)}»")}
            continue
        fam = family(b)
        if not fam or is_control(b.name, fam):
            continue
        if fam not in BOOK[key]:
            calm, why_not = [], {}
            if key == "shock" and fam in MEANREV and grid_shock_ok(e):
                for c in shock_pool(e, b):
                    w = calm_why(e, c, views)
                    if w:
                        why_not[c] = w
                    else:
                        calm.append(c)
            if calm:
                plan["bots"][b.name] = {"on": True, "sides": [-1, 1], "coins": calm, "fam": fam,
                                        "why": "шок у BTC, но эти монеты в своём боковике: сетка работает на них "
                                               "(режим по монете), монеты в ходе не трогает"}
                continue
            plan["bots"][b.name] = {"on": False, "sides": [], "coins": [], "fam": fam,
                                    "why": (shock_fuse(e) or ("нет места под мандат: все монеты в своём ходе или связаны с BTC"
                                                              + (" (" + "; ".join(f"{c} — {w}" for c, w in list(why_not.items())[:4])
                                                                 + (f"; ещё {len(why_not) - 4}" if len(why_not) > 4 else "") + ")"
                                                                 if why_not else ""))
                                            if key == "shock" and fam in MEANREV and grid_shock_on() else
                                            WHY_OFF.get((key, fam), f"{FAMILY_NAMES[fam]} не для режима «{REGIME_NAMES[key]}»"))}
            continue
        if getattr(e, "arena_names", None) is None and getattr(e, "v2", False):
            mk = main_key(e)
            if mk and main_weights(mk).get(b.name, 1.0) <= 0:
                plan["bots"][b.name] = {"on": False, "sides": [], "coins": [], "fam": fam,
                                        "why": f"доля 0 в режиме «{REGIME_NAMES[mk]}»"}
                continue
        if fam == "neutral":
            sides = {1, -1}
        elif key == "shock":
            sides = {_shock_side(e)} - {0}
        else:
            sides = set(side_by[key])
        coins = []
        for c in getattr(b, "coins", []) or []:
            if fam == "neutral":
                coins.append(c)
                continue
            if c not in views:
                views[c] = _coin_view(e, c)
            tr, run = views[c]
            if fam in DIRECTIONAL and key != "range":
                if tr and tr not in sides:
                    continue                              # монета идёт против плана — направленные её не берут
            if fam in MEANREV and run is not None and abs(run) >= RUN_MAX:
                continue                                  # сильный ход за сутки — не ловим нож и не шортим ракету
            coins.append(c)
        why = {"up": "рынок растёт: только лонги, монеты в собственном росте",
               "down": "рынок падает: только шорты, монеты в собственном падении",
               "range": "боковик: работаем от краёв диапазона в обе стороны, без монет в сильном ходе",
               "shock": "шок: только по ходу резкого движения BTC"}[key]
        if fam == "neutral":
            why = "рыночно-нейтральная книга: работает в любом режиме"
        plan["bots"][b.name] = {"on": bool(coins and sides), "sides": sorted(sides), "coins": coins, "fam": fam,
                                "why": why if coins else "нет подходящих монет"}
    return plan


def plan_of(e) -> dict:
    """Действующий план мозга; пересчёт раз в PLAN_MIN минут и сразу при смене режима."""
    pl = getattr(e, "brain_plan", None)
    now = getattr(e, "now", 0) or 0
    if pl is None or pl.get("regime") != regime(e) or now - pl.get("t", 0) >= PLAN_MIN * 60 or now < pl.get("t", 0):
        old = pl.get("regime") if pl else None
        pl = make_plan(e)
        e.brain_plan = pl
        if old is not None and old != pl["regime"] and pl["regime"] and hasattr(e, "events") \
                and getattr(e, "arena_names", None) is None:
            e.events.append("🧠 План мозга обновлён: " + plan_text(e, short=True))
    return pl


def _tf_crypto(coin: str) -> bool:
    from . import tradfi
    return tradfi.market_of(coin) == "crypto"


def shock_half(e, bobj) -> bool:
    """05.12 Р-26: сетка в шоке у BTC на неспокойной монете — не запрет, а размер ×0,5 (мозг, brain._check_open).
    Арена — копия grid_shock50. Основной счёт — с 05.12 09:45 NY (Станислав: «шок — тоже рынок, всё ради прибыли»;
    правило №8 «пауз нет»): GRID_SHOCK_HALF_MAIN=on. Предохранитель режима (−0,3% счёта) и стоп сетки ≤15% — в силе."""
    if not getattr(bobj, "shock_half", False):
        return False
    if _is_main(e):
        return os.getenv("GRID_SHOCK_HALF_MAIN", "on").lower() not in ("off", "no", "0")
    return True


def refuse(e, bot_name: str, coin: str | None = None, q: float = 0.0) -> str:
    """Причина отказа в новом входе/доборе или пустая строка. Выходы сюда не попадают."""
    if not on():
        return ""
    key = regime_for(e, coin)
    from . import tradfi
    tf_own = bool(coin) and tradfi.is_tradfi(coin) and _tf_own_market(e, bot_name)
    if tf_own and _is_main(e):
        # 05.12 (PR 542: TradFi в CTA ядра основного) — на основном TradFi вне запасных сеток шока судится по СВОЕМУ
        # рынку, как на арене: режим инструмента, а не режим крипты (корень — проверки «not _is_main» писались, когда
        # TradFi на основном был только запасной сеткой шока). Сторож — tests/test_tradfi_regime.py.
        h = (getattr(e, "hist", None) or {}).get(coin) or []
        key = tradfi.own_key(coin, h) or key
    if not key:
        return ""
    if coin and q and tf_own:
        # 04.12: вход в TradFi только пока базовый рынок открыт на всю жизнь лота (гэп на открытии стоп не
        # закроет; раньше это проверялось лишь у сетки основного в шоке). Строже по риску, выходы не трогает.
        # 05.12: и на основном (CTA ядра) — в субботу 15:13 UTC CTA открыл USDJPY при закрытом межбанке.
        w = tradfi.lot_window(coin, getattr(e, "now", 0) or 0, float(os.getenv("TRADFI_LOT_MIN", "60")) * 60)
        if w:
            return w
    from . import toolkit
    if toolkit.is_school(bot_name):
        return toolkit.refuse(e, bot_name, q) if q else ""     # 03.12 учебный кошелёк: свой паспорт, свои режимы
    bobj = next((b for b in getattr(e, "bots", []) if b.name == bot_name), None)
    fam = family(bobj) if bobj is not None else ""
    if not fam or is_control(bot_name, fam):
        return ""
    if fam not in BOOK[key] and key == "shock" and fam in MEANREV and grid_shock_on():
        # 04.12 (аудитор): в шоке сетка работает на спокойных монетах — отказ называет причину по монете
        fuse = shock_fuse(e)
        if fuse:
            return fuse
        w = calm_why(e, coin) if coin else ""
        if w and shock_half(e, bobj) and coin and not w.startswith("мало свечей") and _tf_crypto(coin):
            # только крипта и только «неспокойна/связана с BTC»: закрытый базовый рынок TradFi (гэп на открытии) и
            # нехватка данных остаются отказом — это реальный риск, а не размер
            return ""            # 05.12 Р-26: сетка в шоке торгует и неспокойную монету — размером ×0,5 (мозг)
        if w:
            return (f"шок у BTC: {coin} — {w}; сетка в шоке работает только на монетах в своём боковике "
                    f"и без связи с BTC")
    elif fam not in BOOK[key]:
        why = WHY_OFF.get((key, fam), "")
        return (f"книга режимов: рынок — {REGIME_NAMES[key]}, {FAMILY_NAMES[fam]} сейчас не входит"
                + (f" ({why})" if why else ""))
    if getattr(e, "arena_names", None) is None and getattr(e, "v2", False):
        mk = main_key(e)
        if mk and main_weights(mk).get(bot_name, 1.0) <= 0:
            return f"книга режимов: в режиме «{REGIME_NAMES[mk]}» доля бота 0, капитал у подходящих стратегий"
    if coin is None or not q or os.getenv("BRAIN_PLAN", "on").lower() in ("off", "no", "0"):
        return ""
    if tf_own:
        return ""                # 04.12: план мозга «в падении только шорт» — про крипту; у TradFi своя сторона (и на основном)
    bp = plan_of(e).get("bots", {}).get(bot_name)
    if bp is None:
        return ""
    from .codex import is_neutral
    if is_neutral(bot_name):
        # 04.12 (Станислав: «мы идём одной ставкой»): план мозга «в падении только шорт» резал лонг-ноги книг
        # «сила против слабости» и пар — нейтральная книга становилась ещё одним шортом рынка. Её стороны и монеты —
        # её собственный рейтинг; семья книги в этом режиме уже проверена выше.
        return ""
    side = 1 if q > 0 else -1
    from . import trendstrength
    if trendstrength.decouple(e, coin, side, bot_name):
        return ""                # 04.12 TREND_DECOUPLE: инструмент в сильном собственном тренде — сторона его, не BTC
    if side not in bp["sides"]:
        return (f"план мозга: {bot_name} сейчас только {'/'.join('лонг' if x > 0 else 'шорт' for x in bp['sides']) or '—'}"
                f" ({bp['why']})")
    if coin not in bp["coins"]:
        return f"план мозга: {coin} не в плане {bot_name} ({bp['why']})"
    return ""


def spread(e) -> dict:
    """Разброс: сколько ботов и капитала в позициях сейчас торгуют не в своём режиме."""
    key = regime(e)
    acc, p = e.account, e.prices or {}
    out = {"regime": key, "bots": 0, "bots_off": 0, "usd": 0.0, "usd_off": 0.0, "off": []}
    if not key:
        return out
    for b in getattr(e, "bots", []):
        fam = family(b)
        if not fam or is_control(b.name, fam) or b.name.startswith("sch_"):
            continue
        s = acc.sleeves.get(b.name)
        n = s.notional(p) if s is not None else 0.0
        if n < 1:
            continue
        out["bots"] += 1
        out["usd"] += n
        if fam not in BOOK[key]:
            out["bots_off"] += 1
            out["usd_off"] += n
            out["off"].append((b.name, round(n)))
    return out


def _dossier_ref(name: str) -> str:
    """Ссылка на досье стратегии бота (docs/STRATEGIES_DOSSIER_RU.md): мозг ведёт бота по его досье."""
    try:
        from ..desk import dossier
        r = dossier.ref(name.split("_m15")[0].split("_m5")[0])
        return f" · досье {r}" if r else ""
    except Exception:  # noqa: BLE001
        return ""


def plan_text(e, short: bool = False) -> str:
    pl = plan_of(e)
    if not pl.get("regime"):
        return "мозг ещё не составил план: нет режима рынка."
    on = [(n, b) for n, b in pl["bots"].items() if b["on"]]
    off = [(n, b) for n, b in pl["bots"].items() if not b["on"]]
    sd = lambda b: "/".join("лонг" if x > 0 else "шорт" for x in b["sides"])  # noqa: E731
    if short:
        return (f"режим «{REGIME_NAMES[pl['regime']]}», включены: " + (", ".join(f"{n} ({sd(b)})" for n, b in on) or "—")
                + "; выключены: " + (", ".join(n for n, _ in off) or "—") + ".")
    lines = [f"🧠 План мозга (главный трейдер), режим «{REGIME_NAMES[pl['regime']]}»:"]
    for n, b in on[:25]:
        lines.append(f"  ✅ {n}: {sd(b)}, монет {len(b['coins'])} — {b['why']}" + _dossier_ref(n))
    if len(on) > 25:
        lines.append(f"  … и ещё {len(on) - 25} включённых")
    if off:
        lines.append("  ⛔ выключены: " + ", ".join(f"{n} ({b['why']})" for n, b in off[:12])
                     + (f" и ещё {len(off) - 12}" if len(off) > 12 else ""))
    lines.append("Бот без плана не входит: его сигнал — предложение, решает мозг. Выходы и стопы работают всегда.")
    try:
        from .. import kb                        # 03.12: ситуация по базе трейдера — полка, с которой мозг начинает
        pl_ = kb.plan_line(e)
        if pl_:
            lines.append(pl_)
    except Exception:  # noqa: BLE001
        pass
    return "\n".join(lines)


def text(e) -> str:
    key = regime(e)
    if not on():
        return "📚 Книга режимов выключена (REGIME_BOOK=off)."
    if not key:
        return "📚 Книга режимов: отдел режима ещё не посчитал рынок."
    lines = [f"📚 Книга режимов: рынок — {REGIME_NAMES[key]}.",
             "Входят: " + ", ".join(FAMILY_NAMES[f] for f in sorted(BOOK[key])) + ".",
             "Не входят: " + (", ".join(FAMILY_NAMES[f] for f in sorted(set(FAMILY_NAMES) - BOOK[key] - {"control"}))
                              or "—") + "."]
    mk = main_key(e)
    if mk:
        w = main_weights(mk)
        lines.append("Доли основного: " + ", ".join(f"{b} {v:.0%}" for b, v in w.items() if v > 0) + ".")
    s = spread(e)
    if s["bots"]:
        lines.append(f"Не в своём режиме сейчас: {s['bots_off']} из {s['bots']} ботов с позициями, "
                     f"${s['usd_off']:,.0f} из ${s['usd']:,.0f} — только выходят, новых входов нет.")
    lines.append(plan_text(e))
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------------------------
# 04.12 (аудитор, правило №12): сетка в шоке ведётся как у маркетмейкера — короткая жизнь лота, выход за минуты
# при ускорении против нас, шаг шире. Только для позиций, открытых в шоке; лоты до шока ведут свои правила.
# ---------------------------------------------------------------------------------------------------------------
def _atr_pct(e, coin: str) -> float:
    h = (getattr(e, "hist", {}) or {}).get(coin) or []
    if len(h) < 16 or not h[-1].close:
        return 0.0
    tr = [max(b.high - b.low, abs(b.high - a.close), abs(b.low - a.close)) for a, b in zip(h[-15:-1], h[-14:])]
    return sum(tr) / len(tr) / h[-1].close


def shock_keeper(e, coin: str, bar, seconds: int) -> list[str]:
    """Каждую свечу из движка. Возвращает события (для журнала/теста):
    — шаг сетки в шоке: не меньше GRID_SHOCK_STEP_ATR (2) часовых ATR, после шока — прежний;
    — жизнь лота, открытого в шоке, ≤ GRID_SHOCK_LIFE_MIN (60) минут — потом закрываем;
    — быстрый выход: две 5-минутные свечи подряд против позиции, каждая с диапазоном ≥ GRID_SHOCK_FAST_K (2) средних
      5-минутных диапазонов за час (объёма в минутных свечах нет — ускорение меряем размахом)."""
    out = []
    if not grid_shock_on():
        return out
    shock = regime(e) == "shock"
    st = e.__dict__.setdefault("grid_shock_keep", {"born": {}, "m5": {}, "stats": {"life": 0, "fast": 0}})
    now_m = int((getattr(e, "now", 0) or 0) // 60)
    if st.get("sync_m") != now_m:
        st["sync_m"] = now_m
        try:
            moved = sync_extra(e)
            if moved:
                st.setdefault("extra_log", []).append([now_m * 60, " ".join(moved)])
                st["extra_log"] = st["extra_log"][-50:]
        except Exception as ex:  # noqa: BLE001 — запасные инструменты не должны ронять ведение лотов
            print(f"sync_extra: {type(ex).__name__}: {ex}", flush=True)
    k_step = float(os.getenv("GRID_SHOCK_STEP_ATR", "2") or 0)
    for b in getattr(e, "bots", []):
        if family(b) not in MEANREV or coin not in (getattr(b, "coins", None) or []):
            continue
        if hasattr(b, "step") and k_step > 0:              # шаг шире в шоке (как мейкеры раздвигают котировку)
            # 05.12 (тревоги Т-944…Т-954, ADA/OP/ARB/LINK): шаг в шоке писался в b.step — ОДИН на все монеты бота, а
            # считался по ATR монеты, свеча которой пришла последней. Следующая монета торговала шагом чужой монеты
            # (сетка ADA ждала −7% PEPE при своих 2 ATR ≈ 4,6%), цель лота уезжала, ход +6,6% прошёл мимо и вернулся.
            # Шаг в шоке — свой у каждой монеты (b.shock_step), общий шаг бота не трогаем.
            if "_base_step" in b.__dict__:              # состояние старого кода в памяти — сначала вернуть общий шаг
                b.step = b.__dict__.pop("_base_step")
            ss = b.__dict__.setdefault("shock_step", {})
            if shock:
                ss[coin] = max(b.step, k_step * _atr_pct(e, coin))
            else:
                ss.pop(coin, None)
    # 5-минутные свечи из минутных (живой режим); на часовых свечах (история) быстрый выход не считается
    m5 = st["m5"].setdefault(coin, [])
    if seconds < 3600:
        t5 = bar.t - bar.t % 300
        if m5 and m5[-1][0] == t5:
            o = m5[-1]
            m5[-1] = (t5, o[1], max(o[2], bar.high), min(o[3], bar.low), bar.close)
        else:
            m5.append((t5, bar.open, bar.high, bar.low, bar.close))
            del m5[:-14]
    acc, now = e.account, getattr(e, "now", 0) or 0
    life = float(os.getenv("GRID_SHOCK_LIFE_MIN", "60")) * 60
    kf = float(os.getenv("GRID_SHOCK_FAST_K", "2"))
    for b in getattr(e, "bots", []):
        if family(b) not in MEANREV or b.name not in acc.sleeves:
            continue
        key = f"{b.name}|{coin}"
        q = acc.sleeves[b.name].pos(coin).qty
        if not q:
            st["born"].pop(key, None)
            continue
        if key not in st["born"]:
            st["born"][key] = (now - seconds, shock)          # первая свеча с позицией: родилась ли она в шоке
        t0, born_shock = st["born"][key]
        if not born_shock:
            continue
        why = ""
        if life > 0 and now - t0 >= life:
            why, kind = f"сетка в шоке: лот живёт не дольше {life / 60:.0f} мин (как у мейкера)", "life"
        elif len(m5) >= 4 and seconds < 3600:
            done = m5[:-1]                                    # последняя 5-мин свеча ещё не закрыта
            rng = [x[2] - x[3] for x in done[:-2]] or [0.0]
            avg = sum(rng) / len(rng)
            a, c = done[-2], done[-1]
            # сигнал — событие, а не состояние: лот судим только свечой, закрывшейся после его рождения.
            # 05.12: шорт BTC открывался и закрывался 4 раза за 4 мин по одной и той же паре свечей (чекап 06:30 NY)
            fresh = c[0] + 300 > t0
            against = fresh and all(((x[4] < x[1]) if q > 0 else (x[4] > x[1])) for x in (a, c))
            if avg > 0 and against and all((x[2] - x[3]) >= kf * avg for x in (a, c)):
                why, kind = "сетка в шоке: две 5-мин свечи против с размахом ×2 — выходим за минуты", "fast"
        if why:
            acc.close(b.name, coin, bar.close, why)
            st["stats"][kind] += 1
            st["born"].pop(key, None)
            if isinstance(getattr(b, "st", None), dict):
                b.st[coin] = {}
            out.append(f"{b.name} {coin}: {why}")
    return out
