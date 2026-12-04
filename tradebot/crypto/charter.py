"""Устав пула ботов (04.12, просьба Станислава «пересобрать ботов: у каждого базовые правила, доля самостоятельности,
мозг задаёт вход и выход под рынок, при прибыли скользим и снимаем максимум»). docs/BOT_POOL_RU.md.

Как у фондов-платформ (Millennium, Citadel, Balyasny): у каждого исполнителя МАНДАТ — рынок, стиль, режим, лимит
риска и стоп по просадке; распределитель сверху двигает только капитал и назначение, в сделку не лезет. У нас:
  * мандат = карточка семьи (FAMILIES): режимы, монеты, вход, стоп, тейк, трейлинг, ручки мозга с коридором;
  * общий устав (RULES) — одинаков для всех ботов, у каждого правила есть модуль, который его исполняет;
  * здоровье (health) — честная проверка математики по живым сделкам: доля плюсовых против нужной при своём
    соотношении прибыль/убыток. «Копейки перед катком» (много мелких плюсов, редкий крупный минус) видно сразу.

Модуль только описывает и считает: торговлю не меняет. Правила ботов — по docs/STRATEGY_PROCESS_RU.md.
"""
from __future__ import annotations

import csv
from pathlib import Path

# Общий устав: одно правило — один исполнитель в коде. Тест test_charter проверяет, что модули существуют.
RULES: list[tuple[str, str, str]] = [
    ("У1 стоп", "ни одной позиции без стопа: свой стоп бота или золотой (≤2% капитала бота)", "pilot"),
    ("У2 риск сделки", "риск на сделку ≤1% корзины (законы), размер — от расстояния до стопа", "brain"),
    ("У3 день", "дневной убыток −3% — пауза входов; стоп-кран капсулы −5% вдвое / −7,5% выкл", "crane"),
    ("У4 одна монета — одна сторона", "мозг не открывает сторону против позиции другого бота по той же монете",
     "brain"),
    ("У5 режим", "бот входит только в режимах своей семьи (книга режимов); выходы мозг не блокирует никогда",
     "regime_book"),
    ("У6 прибыль скользит", "при прибыли: безубыток → частичная фиксация → скользящий стоп за пиком; замок прибыли "
     "закрывает, когда цена начала отдавать (разворот по теханализу)", "pilot"),
    ("У7 риск-офис", "сценарии риск-офиса могут закрыть или урезать позицию против движения раньше стопа", "scenarios"),
    ("У8 честная мерка", "бота судят по закрытым + переоценке открытых, ≥30 сделок, в своём режиме", "honest"),
    ("У9 нет плохих ботов", "запрет — по инструменту, а не по всему рынку: заблокированный бот ищет монету или рынок, "
     "где его мандат выполняется (свой режим монеты, некрипто); нет такой — простаивает с причиной «нет места под "
     "мандат», а его доля уходит работающим (перелив)", "regime_book"),
]

# Мандаты семей. regimes — где семья работает (сверено с regime_book.BOOK), knobs — что мозг может крутить и в
# каком коридоре (rights.py/директивы), autonomy — что бот решает сам. min_payoff — нижняя граница соотношения
# средней прибыли к среднему убытку, ниже которой стиль ломается при своей обычной доле плюсовых.
FAMILIES: dict[str, dict] = {
    "trend": {
        "name": "Тренд (CTA)", "regimes": ("up", "down", "shock"), "coins": "ликвидные, ATR ≥ 2%/сутки",
        "entry": "сторона по режиму + пересечение средних / пробой N свечей", "stop": "2–3 ATR от входа",
        "take": "нет фиксированного: прибыль ведёт трейлинг", "trail": "частичная +2 ATR, остаток −1,5…3 ATR от пика",
        "knobs": {"trail_atr": (1.0, 4.0), "stop_atr": (1.5, 3.0)}, "autonomy": "время входа и трейлинг",
        "wr": 0.35, "min_payoff": 1.8, "tags": ("тренд", "cta", "по ходу рынка"),
        "top": "AHL, Winton, «черепахи»: стоп 2N, выход трейлингом 2–3 ATR, безубыток на +1R не ставят"},
    "breakout": {
        "name": "Пробой", "regimes": ("up", "down", "shock"), "coins": "ликвидные, после сжатия",
        "entry": "выход из диапазона N свечей с объёмом", "stop": "за край диапазона / 2 ATR",
        "take": "нет фиксированного", "trail": "как у тренда",
        "knobs": {"trail_atr": (1.0, 4.0), "n_in": (24, 240)}, "autonomy": "уровень пробоя и вход",
        "wr": 0.40, "min_payoff": 1.5, "tags": ("пробой", "импульс"),
        "top": "Donchian-пробой у CTA, Opening Range у prop: ложный пробой режется быстро, хвост ведётся трейлингом"},
    "momentum": {
        "name": "Импульс / ротация", "regimes": ("up",), "coins": "корзина сильнейших к BTC",
        "entry": "лидеры по силе за неделю", "stop": "3 ATR / выпадение из лидеров", "take": "ребаланс",
        "trail": "выпал из топа — выход", "knobs": {"top_n": (2, 6)}, "autonomy": "состав корзины",
        "wr": 0.45, "min_payoff": 1.3, "tags": ("импульс", "ротация"),
        "top": "кросс-секционный моментум (AQR): ребаланс по расписанию, без усреднения"},
    "grid": {
        "name": "Сетка", "regimes": ("up", "down", "range"), "coins": "боковик, спред ≤ 0,1%",
        "entry": "лоты на уровнях через шаг", "stop": "золотой стоп ≤0,5–1% счёта на монету, коридор ≤15%",
        "take": "шаг сетки (лот)", "trail": "тейк лота → трейлинг (двойник арены), иначе тейк",
        "knobs": {"step": (0.005, 0.03), "levels": (5, 25)}, "autonomy": "лоты внутри коридора",
        "wr": 0.70, "min_payoff": 0.6, "tags": ("сетка", "боковик", "мейкер"),
        "top": "маркетмейкеры (Wintermute, Jump): лимит запаса позиции и сброс при перекосе, без мартингейла"},
    "meanrev": {
        "name": "Возврат к среднему (лесенка, DCA, выкуп пролива)", "regimes": ("up", "down", "range"),
        "coins": "ликвидные, не в шоке", "entry": "отклонение от средней / пролив", "stop": "6% от последнего добора, "
        "предохранитель 0,5% счёта", "take": "0,8% от средней", "trail": "тейк → трейлинг (двойник арены)",
        "knobs": {"step": (0.01, 0.04), "nmax": (1, 5), "tp": (0.005, 0.02)}, "autonomy": "доборы внутри лимита",
        "wr": 0.80, "min_payoff": 0.35, "tags": ("лесенка", "возврат", "боковик"),
        "top": "stat-arb/RSI(2) у prop: один добор максимум, стоп по времени; мартингейл ×1,3 у топов не встречается"},
    "neutral": {
        "name": "Рыночно-нейтральные (пары, керри, базис)", "regimes": ("up", "down", "range", "shock"),
        "coins": "пары одной группы", "entry": "спред / фандинг / базис", "stop": "3 ATR каждой ноги, 72 ч",
        "take": "схождение спреда", "trail": "по спреду", "knobs": {"z_in": (1.5, 3.0)},
        "autonomy": "выбор пары", "wr": 0.55, "min_payoff": 0.9, "tags": ("нейтраль", "пары", "керри"),
        "top": "stat-arb фондов (Two Sigma, DE Shaw): бета ≈ 0, лимит на ногу"},
    "scalp": {
        "name": "Скальпинг", "regimes": ("up", "down", "range"), "coins": "BTC/ETH/SOL, спред ≤ 0,02%",
        "entry": "лимитка мейкером у края диапазона по ходу 4 ч", "stop": "0,3% / время 30 мин",
        "take": "0,4% мейкером", "trail": "после +0,3% стоп в плюс, дальше 0,15% от пика",
        "knobs": {"take": (0.002, 0.008), "stop": (0.0015, 0.005)}, "autonomy": "вход и выход внутри минут",
        "wr": 0.55, "min_payoff": 1.0, "tags": ("скальп", "мейкер", "минуты"),
        "top": "HFT/prop (Jump, Optiver): мейкер, комиссия ≤0,02%, отбор по прибыли после комиссий"},
    "bear": {
        "name": "Медвежьи (шорт отскока и ретеста)", "regimes": ("down", "range", "shock"), "coins": "слабые к BTC",
        "entry": "отскок к средней / ретест пробитого уровня", "stop": "за уровень / 2 ATR",
        "take": "1,5–2R", "trail": "после +1R трейлинг 1R", "knobs": {"risk": (0.0025, 0.01)},
        "autonomy": "выбор отскока", "wr": 0.45, "min_payoff": 1.3, "tags": ("шорт", "падение"),
        "top": "шорт силы в падающем рынке у CTA и prop: только по ходу рынка, короткий стоп"},
    "control": {
        "name": "Контроль", "regimes": ("up", "down", "range", "shock"), "coins": "все", "entry": "монетка/ансамбль",
        "stop": "как у всех", "take": "как у всех", "trail": "как у всех", "knobs": {}, "autonomy": "нет",
        "wr": 0.5, "min_payoff": 1.0, "tags": ("контроль",), "top": "контрольная группа"},
}

# Имя бота основного/арены → семья, если по классу не определить (основные боты и копии по базовому имени).
NAME_FAMILY = {"grid": "grid", "ladder": "meanrev", "dca": "meanrev", "trend": "trend", "breakout": "breakout",
               "cta": "trend", "relval": "neutral", "scalp": "scalp", "flush": "meanrev", "pyramid": "breakout",
               "fastbo": "breakout", "pairs": "neutral", "carry": "neutral", "basis": "neutral", "hedge": "neutral",
               "rotation": "momentum", "squeeze": "breakout", "coin": "control", "ensemble": "control",
               "rally": "bear", "retest": "bear", "strong": "bear", "alts": "bear", "capit": "bear",
               "hunt": "breakout", "orig": None, "c": None, "sch": None}


def family_of(name: str) -> str | None:
    """Семья по имени бота: sch_grid_short → grid, ladder_brain → meanrev, orig_trend → trend."""
    parts = [p for p in name.lower().split("_") if p]
    for p in parts:
        if p in NAME_FAMILY and NAME_FAMILY[p]:
            return NAME_FAMILY[p]
    return None


# 04.12 (решение Станислава: крипта — 6 капсул, экспозиция до 500%; владелец бюджетов — ветка загрузки капитала).
# Одна карта «бот → капсула» для всей модели: бюджеты капсул, связь между капсулами, вклад капсулы в худший день.
# Как у фондов-платформ (Millennium, Citadel, Balyasny): капсула — один источник дохода с одним риск-бюджетом;
# копия стратегии (её _brain/_kb/_chand и т.п.) — та же экспозиция, поэтому живёт в капсуле своей стратегии.
CAPSULES: dict[str, dict] = {
    "trend": {"name": "Тренд / CTA", "in_500": True,
              "what": "тренд, пробой, импульс, CTA обе стороны; шорт на откате по тренду (rally/retest_short)"},
    "grid": {"name": "Сетка и возврат к среднему", "in_500": True,
             "what": "сетка, лесенка, DCA, выкуп пролива, отскок капитуляции"},
    "pairs": {"name": "Пары и относительная сила", "in_500": True,
              "what": "пары, relval, сила/слабость, альты к BTC — лонг сильных и шорт слабых"},
    "hunters": {"name": "Охотники и скальп", "in_500": True,
                "what": "разведка трендов (hunt), скальп, быстрые копии на 15/5 мин"},
    "carry": {"name": "Фандинг и базис", "in_500": True, "what": "керри по фандингу, базис спот/перп"},
    "hybrids": {"name": "Наши ИИ-гибриды", "in_500": True, "what": "свои стратегии из kb/ours.py (скорость и ИИ)"},
    "insurance": {"name": "Страховка", "in_500": False, "what": "хеджи (hedge_*, опционы отдела опционов) — вне 500%"},
    "control": {"name": "Контрольная группа", "in_500": False, "what": "монетка/ансамбль арены — мерка, не экспозиция"},
}
FAMILY_CAPSULE = {"trend": "trend", "breakout": "trend", "momentum": "trend", "bear": "trend",
                  "grid": "grid", "meanrev": "grid", "neutral": "pairs", "scalp": "hunters", "control": "control"}
# Имя (без sch_/orig_/v1_) → капсула, где смысл бота не совпадает с классом (правки ветки капсул 04.12).
NAME_CAPSULE = {"strong_weak": "pairs", "alts_btc": "pairs", "capit_bounce": "grid",
                "carry": "carry", "basis": "carry", "basis_snap": "carry", "funding_clock": "carry",
                "carry_cash": "carry", "carry_disp": "carry",
                "edge": "hybrids"}


def _bare(name: str) -> str:
    n = name.lower()
    for pre in ("sch_", "orig_", "v1_"):
        if n.startswith(pre):
            n = n[len(pre):]
    return n


def capsule_of(name: str, bot=None) -> str | None:
    """Капсула бота: trend, grid, pairs, hunters, carry, hybrids (в 500%) или insurance, control (вне).
    bot — экземпляр, если есть (семья по классу точнее имени). None — не распознан (тест ловит)."""
    n = _bare(name)
    if n in NAME_CAPSULE:
        return NAME_CAPSULE[n]
    if n.startswith("hedge"):
        return "insurance"
    if n.startswith(("coin", "ensemble")):          # контроль и его быстрые копии (coin_m15) — мерка, не экспозиция
        return "control"
    if n.startswith(("hunt", "scalp")) or n.endswith(("_m5", "_m15")):
        return "hunters"
    try:
        from ..kb import ours
        if n in ours.BOTS:
            return "hybrids"
    except Exception:  # noqa: BLE001
        pass
    fam = None
    if bot is not None:
        from .regime_book import family
        fam = family(bot) or None
    fam = fam or family_of(n)
    return FAMILY_CAPSULE.get(fam) if fam else None


def charter(name: str) -> dict | None:
    f = family_of(name)
    return {"family": f, **FAMILIES[f]} if f else None


def health(rows: list[dict], min_n: int = 20) -> list[dict]:
    """Математика бота по закрытым сделкам: доля плюсовых, соотношение прибыль/убыток, нужная доля для нуля.
    rows — строки trades.csv (bot, result_usd). Вердикт:
      «копейки перед катком» — много мелких плюсов, крупный минус съедает их (payoff < min_payoff семьи и минус);
      «режет прибыль» — у тренда/пробоя прибыль меньше убытка (стиль должен быть наоборот);
      «в норме» — доля плюсовых выше нужной для нуля."""
    by: dict[str, list[float]] = {}
    for r in rows:
        try:
            v = float(r.get("result_usd") or 0)
        except ValueError:
            continue
        if v:
            by.setdefault(r.get("bot") or "?", []).append(v)
    out = []
    for bot, xs in by.items():
        if len(xs) < min_n:
            continue
        w = [x for x in xs if x > 0]
        lo = [x for x in xs if x < 0]
        wr = len(w) / len(xs)
        aw = sum(w) / len(w) if w else 0.0
        al = -sum(lo) / len(lo) if lo else 0.0
        payoff = aw / al if al else float("inf")
        need = 1 / (1 + payoff) if payoff != float("inf") else 0.0
        f = family_of(bot)
        mp = FAMILIES.get(f or "", {}).get("min_payoff", 1.0)
        pnl = sum(xs)
        if pnl < 0 and f in ("grid", "meanrev") and payoff < mp:
            verdict = "копейки перед катком"
        elif pnl < 0 and f in ("trend", "breakout") and payoff < 1:
            verdict = "режет прибыль"
        elif wr >= need:
            verdict = "в норме"
        else:
            verdict = "минус"
        out.append({"bot": bot, "family": f, "n": len(xs), "pnl": round(pnl, 2), "wr": round(wr, 3),
                    "payoff": round(payoff, 2) if payoff != float("inf") else None, "need_wr": round(need, 3),
                    "edge": round(wr - need, 3), "verdict": verdict})
    return sorted(out, key=lambda x: x["pnl"])


def health_file(path: Path, since: str = "", min_n: int = 20) -> list[dict]:
    if not Path(path).exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if (r.get("time_utc") or "") >= since]
    return health(rows, min_n)


def text(rep: list[dict], limit: int = 15) -> str:
    """Короткая сводка для Telegram/разбора: сначала больные, потом здоровые."""
    if not rep:
        return "Пул ботов: мало закрытых сделок для вывода."
    bad = [r for r in rep if r["verdict"] in ("копейки перед катком", "режет прибыль")]
    lines = [f"🧰 Пул ботов: {len(rep)} ботов, больных математикой {len(bad)}"]
    for r in (bad + [r for r in rep if r not in bad])[:limit]:
        po = f"{r['payoff']:.2f}" if r["payoff"] is not None else "∞"
        lines.append(f"• {r['bot']} ({r['family'] or '?'}): {r['n']} сд., {r['pnl']:+.0f}$, плюсовых {r['wr']:.0%} "
                     f"(нужно {r['need_wr']:.0%}), прибыль/убыток {po} — {r['verdict']}")
    return "\n".join(lines)
