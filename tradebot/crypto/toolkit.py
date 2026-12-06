"""Инструментарий мозга и учебный кошелёк (03.12.2026, решение Станислава 06:32–06:34 UTC).

Станислав: «мозг знает все модели, все варианты; выбираем одну из них по состоянию рынка. Торговать мы в любом случае
будем — время простоя депозита — это время, потраченное не на обучение. Откатал, настроил, внедрил». Бэктест больше
не ворота для включения на демо (короткий прогон истории — только техосмотр кода). Заморозка правил основного (Р-16)
на учебный кошелёк не распространяется.

Как у мультистратегийных фондов: у фонда есть каталог стратегий с паспортом каждой (когда работает, вход, выход, стоп,
когда выключать) и отдельный «учебный»/инкубаторный капитал, где новые стратегии торгуют малым размером рядом с ядром,
не мешая ему. Так и здесь:

  1. КАТАЛОГ (CATALOG): все стратегии, которые знает мозг, — ядро основного счёта и учебные. Для каждой: режимы,
     в которых она включается, условия входа и выхода, стоп, когда выключать, риск. Это знание мозга: /toolkit,
     docs/TOOLKIT_RU.md, база знаний помощника в Telegram.
  2. УЧЕБНЫЙ КОШЕЛЁК: доля SCHOOL_SHARE (20%) капитала основного демо-счёта. В нём свои рукава `sch_*`. Раз в час
     (и сразу при смене режима) мозг выбирает (choose), какие учебные стратегии подходят рынку, и книга режимов
     (regime_book.main_weights) отдаёт им долю. Нет ни одной подходящей — вся доля возвращается ядру: депозит не стоит.
  3. РИСК — код, не мозг: стоп у каждой позиции (свой или золотой), сделка ≤1% кошелька (SCHOOL_RISK), лимиты
     размера и перекоса считаются от своего рукава (не съедают место ядра), стоп-кран риск-офиса по рукаву,
     дневной стоп счёта, общий предохранитель кошелька: −SCHOOL_DD (10%) от пика → новые входы кошелька на паузу
     SCHOOL_DD_PAUSE_H (24 ч), позиции доводятся своими стопами.
  4. Ядро (сетка, лесенка, тренд, пробой) не меняется. Включатель: SCHOOL=on в config/settings.env (в коде по умолчанию off).

Стратегии против рынка (лонг после капитуляции) мозг пускает только в учебном кошельке, малым размером и с пометкой
«против рынка» в причине сделки. На живых деньгах кошелёк не включается без отдельного «да» (правило 6 CLAUDE.md).
"""
from __future__ import annotations

import importlib
import os

REGIMES = ("up", "down", "range", "shock")
RN = {"up": "рост", "down": "падение", "range": "боковик", "shock": "шок"}

# ---------------------------------------------------------------------------------------------------------------
# Каталог. status: core — ядро основного счёта; school — учебный кошелёк; know — знание без автоматической торговли.
# bot: (модуль, класс, параметры) — откуда брать бота для учебного кошелька. Нет модуля/класса — стратегия в каталоге,
# мозг её знает, но в кошельке её место пусто, пока бот не подключён (ничего не ломается).
# ---------------------------------------------------------------------------------------------------------------
CATALOG: list[dict] = [
    # ---------------- ядро основного счёта (для полноты знаний мозга; управляет ими книга режимов) ----------------
    {"id": "grid", "name": "Сетка", "status": "core", "regimes": {"up", "down", "range"},
     "entry": "лот у рынка и дальше каждые 2% против хода (10 уровней), сторона — по отделу режима; в боковике обе стороны",
     "exit": "каждый лот на +2% от своего входа", "stop": "золотой стоп ≤2% капитала бота, не ближе 1,5 часового диапазона",
     "off": "шок (ловит нож); сильный ход монеты за сутки ≥6 часовых диапазонов", "risk": "≤1% на сделку, бот ≤2%"},
    {"id": "ladder", "name": "Лесенка", "status": "core", "regimes": {"range"},
     "entry": "в боковике: сильные монеты — лонг от нижнего края, слабые — шорт от верхнего, шаг 1,5%",
     "exit": "возврат к середине диапазона", "stop": "золотой стоп", "off": "рост, падение, шок", "risk": "≤1% на сделку"},
    {"id": "trend", "name": "Тренд", "status": "core", "regimes": {"up", "down", "shock"},
     "entry": "по направлению отдела режима, монета в собственном тренде (цена к EMA 72 ч)",
     "exit": "подтягивающийся стоп, разворот режима", "stop": "ATR-стоп + золотой", "off": "боковик (пила)",
     "risk": "≤1% на сделку"},
    {"id": "breakout", "name": "Пробой", "status": "core", "regimes": {"up", "down", "shock"},
     "entry": "пробой канала Дончиана по направлению режима (в падении — пробой вниз)",
     "exit": "противоположный край короткого канала", "stop": "за серединой канала + золотой",
     "off": "боковик (ложные пробои)", "risk": "≤1% на сделку"},
    # ---------------- учебный кошелёк: стратегии для падающего и неясного рынка ----------------
    {"id": "rally_short", "name": "Шорт отскока к средней", "status": "school", "regimes": {"down", "range"},
     "entry": "BTC ниже EMA 72 ч и ниже, чем сутки назад; монета ниже EMA 200 ч и та снижается; отскок дотянулся до "
              "EMA 50 ч (high ≥ EMA50×0,998), а свеча закрылась под ней",
     "exit": "цель 2R, безубыток после 1R, выход через 72 ч", "stop": "максимум 24 ч + 0,3 ATR, не ближе 0,4%",
     "off": "BTC вернулся выше EMA 72 ч; рост", "risk": "0,5% кошелька на сделку, не больше 4 шортов",
     "note": "история: ветка фондов +0,62 / +0,89 %/мес в обоих окнах; арена 308 дней +5,1%, 369 сделок, просадка −8% (лучший из шести)",
     "bot": ("bear", "BEAR_BOTS:rally_short50", {})},
    {"id": "trend_down", "name": "Тренд и пробой вниз", "status": "core", "regimes": {"down", "shock"},
     "entry": "ядро: тренд и пробой в режиме «падение» берут только шорты (книга режимов, план мозга)",
     "exit": "как у тренда и пробоя", "stop": "как у тренда и пробоя", "off": "рост, боковик",
     "risk": "доли основного 35% тренд / 25% пробой в падении",
     "note": "отдельного бота нет: это тренд и пробой ядра в падении; ветка фондов проверяет признание падения за 12 ч (#233)"},
    {"id": "grid_short", "name": "Зеркальная сетка в шорт", "status": "school", "regimes": {"down", "shock"},
     "entry": "только шорт: лот у рынка и дальше каждые +2% вверх (продаём отскоки)",
     "exit": "каждый лот на −2% от своего входа", "stop": "золотой стоп рукава",
     "off": "рост и боковик (в боковике сетка ядра уже работает в обе стороны)",
     "risk": "золотой стоп ≤2% рукава", "note": "история (ветка фондов 03.12): при падающем BTC +0,83 / +0,07 %/мес, просадка −3%. "
             "04.12 чекап 06:30 NY: в шоке тоже — продаёт отскоки по рынку (нож ловят лонги, не шорты); стоп тот же",
     "bot": ("strategies", "GridBot", {"side": -1, "levels": 10, "first_step": 0.0})},
    {"id": "strong_weak", "name": "Сила против слабости", "status": "school", "regimes": {"down", "range"},
     "entry": "BTC ниже средней за неделю: шорт 3 самых слабых монет к BTC, лонг 1 самой сильной",
     "exit": "монета выпала из краёв рейтинга; раз в сутки пересчёт", "stop": "у каждой ноги свой стоп",
     "off": "рост рынка", "risk": "0,5% на ногу", "neutral": True,
     "note": "Станислав: «слабая, ставку не делать» — малая доля",
     "bot": ("bear", "StrongWeakBot", {})},
    {"id": "relval", "name": "Относительная стоимость (D. E. Shaw)", "status": "school",
     "regimes": {"range", "down", "shock"}, "neutral": True,
     "entry": "раз в сутки рейтинг монет по ходу за 7 дней к BTC: лонг 2 сильнейших, шорт 2 слабейших; монету, которую "
              "ядро держит во встречную сторону, пропускаем — берём следующую",
     "exit": "монета выпала из краёв рейтинга или 72 ч", "stop": "3 ATR у каждой ноги; нога без пары дольше часа — закрыть",
     "off": "рост. В ЯДРЕ проверка на истории 04.12 — во всех режимах книга теряла и забирала долю у тренда "
            "(свежее окно −0,62%/мес к main), в ядре только боковик; в кошельке с 04.12 (аудитор) ещё падение и шок — "
            "книга в шорт нужна вторая нога, кошелёк без ворот истории, конвейер снимет при минусе",
     "risk": "0,5% кошелька на ногу; лимит кошелька — по чистому риску пары",
     "note": "04.12 диверсификация («одна ставка», Станислав): всегда в рынке, связь с BTC близка к нулю. ГИПОТЕЗА: арена "
             "03–04.12 13 сделок −$117 — мало для вывода; живое решит, конвейер снимет при минусе",
     "bot": ("arena", "RelValBot", {})},
    {"id": "pairs_rev", "name": "Пары на возврат к среднему", "status": "school",
     "regimes": {"range", "down", "shock"}, "neutral": True,
     "entry": "раз в сутки: 3 отставшие за 7 дней монеты в лонг, 3 ушедшие вперёд — в шорт на равные доллары",
     "exit": "пересмотр раз в 24 ч", "stop": "6% у ноги; нога без пары дольше часа — закрыть",
     "off": "рост (как relval: в кошельке с 04.12 ещё падение и шок)", "risk": "равные доллары ног",
     "note": "04.12 диверсификация: лучшая из нейтральных книг арены (+$86 на 7 сделок 02.12) — ГИПОТЕЗА, мало сделок",
     "bot": ("arena", "PairsBot", {"mode": -1})},
    {"id": "retest_short", "name": "Шорт пробоя с ретестом", "status": "school", "regimes": {"down", "shock"},
     "entry": "монета пробила поддержку вниз, вернулась к ней снизу (ретест) и закрылась под ней",
     "exit": "цель 2R или следующая поддержка", "stop": "над уровнем ретеста + 0,3 ATR",
     "off": "цена закрепилась над уровнем; рост", "risk": "0,5% на сделку",
     "bot": ("bear", "RetestShortBot", {})},
    {"id": "alts_btc", "name": "Альты против BTC", "status": "school", "regimes": {"down", "range"},
     "entry": "доминация BTC растёт: шорт корзины слабых альтов против лонга BTC на ту же сумму",
     "exit": "доминация развернулась; раз в сутки пересчёт", "stop": "по корзине: −1% кошелька",
     "off": "альтсезон (доминация падает)", "risk": "0,5% на корзину", "neutral": True,
     "bot": ("bear", "AltsBtcBot", {})},
    {"id": "capit_bounce", "name": "Короткий лонг после капитуляции", "status": "school",
     "regimes": {"down", "range", "shock"}, "against": True,
     "entry": "капитуляция: RSI(2) < 5 после резкого пролива, объём выше обычного",
     "exit": "цель — отскок к EMA 20 ч или 8 часов", "stop": "тесный: под минимумом пролива",
     "off": "второй пролив подряд в тот же день", "risk": "0,25% кошелька — ПРОТИВ РЫНКА, только учебный кошелёк",
     "bot": ("bear", "CapitulationBounceBot", {})},
    {"id": "cta_trend", "name": "Тренд CTA по всем монетам (шорт)", "status": "school",
     "regimes": {"down", "shock"},
     "entry": "как у фондов управляемых фьючерсов (AQR, Man AHL): ансамбль знаков доходности монеты за 7/20/50 дней; "
              "шорт, когда 2 из 3 горизонтов вниз; размер по волатильности (риск сделки фиксирован, стоп за 3 дневными "
              "диапазонами)",
     "exit": "ансамбль развернулся (≥ 0) или скользящий стоп 3 дневных диапазона за лучшей ценой",
     "stop": "3 дневных диапазона от входа, дальше скользящий", "off": "рост рынка",
     "risk": "0,5% кошелька на сделку, не больше 6 шортов",
     "note": "ГИПОТЕЗА до живой статистики (03.12, «берём у лучших», Станислав). Техосмотр на истории Binance 2020–2026 "
             "(scripts/cta_proof.py, дневки, 20 монет): в днях падения +1,33%/мес, Шарп 0,65, обе половины в плюсе; "
             "в росте теряет (весь период −0,26%/мес) — поэтому только режимы падения",
     "bot": ("bear", "BEAR_BOTS:cta_trend", {})},
    {"id": "cta15", "name": "Тренд CTA 12/24/48 ч на 15-мин свечах (лонг и шорт)", "status": "school",
     "regimes": {"up", "down", "shock"},
     "entry": "ансамбль знаков доходности монеты за 12, 24 и 48 ч; решение на закрытии каждой 15-мин свечи; лонг, когда "
              "2 из 3 горизонтов вверх, шорт — 2 из 3 вниз; размер по волатильности (риск сделки фиксирован)",
     "exit": "ансамбль развернулся или скользящий стоп 3 диапазона за лучшей ценой",
     "stop": "3 диапазона от входа (поминутно), дальше скользящий; золотой стоп мозга", "off": "боковик (пила)",
     "risk": "0,5% кошелька на сделку, не больше 6 позиций на сторону",
     "note": "04.12 аудитор, п. 3 плана загрузки: дополняющий рукав, когда у ядра нет сигналов (ветка загрузки). "
             "ГИПОТЕЗА до живых ≥30 сделок; конвейер снимет при минусе с открытыми",
     "bot": ("bear", "BEAR_BOTS:cta15", {})},
    {"id": "hunt_long", "name": "Охотник разведки: лонг сильных трендов", "status": "school", "regimes": {"up", "range"},
     "side": 1, "own_trend": {"down", "shock"},
     "entry": "разведка трендов (hunt.py, все перпы Bybit раз в 5 мин): монета основного в игре вверх — серия ≥5 свечей "
              "15 мин, пробой 48 свечей на объёме ×1,8 или разворот после −8% за сутки; не догоняем дальше 4 ATR от EMA20",
     "exit": "цель 3R, безубыток +1R, трейлинг 1,5R, выход через 12 ч", "stop": "1,5 ATR(15 мин), 0,6…4% от входа",
     "off": "падение и шок (закон «без сделок против рынка»)", "risk": "0,25% кошелька на сделку, не больше 4 лонгов",
     "note": "04.12: Станислав — «боты по лонгу и шорту работают всегда, это решение зависимости от биткоина»; "
             "ГИПОТЕЗА до живых ≥30 сделок, учебная ставка ×0,5; конвейер снимет при минусе с открытыми",
     "bot": ("hunt_wallet", "HuntWalletBot", {"side": 1})},
    {"id": "hunt_short", "name": "Охотник разведки: шорт сильных падений", "status": "school",
     "regimes": {"down", "range", "shock"}, "side": -1,
     "entry": "разведка трендов: монета основного в игре вниз — серия ≥5 свечей 15 мин, пробой вниз на объёме или "
              "разворот после +8% за сутки",
     "exit": "цель 3R, безубыток +1R, трейлинг 1,5R, выход через 12 ч", "stop": "1,5 ATR(15 мин), 0,6…4% от входа",
     "off": "рост (закон «без сделок против рынка»)", "risk": "0,25% кошелька на сделку, не больше 4 шортов",
     "note": "04.12, пара к охотнику на лонг; ГИПОТЕЗА до живых ≥30 сделок",
     "bot": ("hunt_wallet", "HuntWalletBot", {"side": -1})},
    {"id": "news", "name": "Торговля на новостях (CPI, ФРС, разблокировки)", "status": "know", "regimes": set(),
     "entry": "не торгуем саму новость. Календарь (events.py): в окне события входы половиной размера",
     "exit": "—", "stop": "—", "off": "всегда выключена как отдельная стратегия",
     "risk": "—", "note": "Станислав: «такая себе, сильную ставку не делать»; разблокировки токенов — кандидат в календарь"},
]
BY_ID = {s["id"]: s for s in CATALOG}
PREFIX = "sch_"
_SD: list = [None]      # папка состояния основного (для конвейера pipeline.py): ставят coins_default(cfg) и tick(e)


# ---------------------------------------------------------------------------------------------------------------
# Конвейер арена → кошелёк → ядро (А-1, pipeline.py): к каталогу добавляются боты, пришедшие с арены, а снятые
# конвейером рукава больше не входят (позиции доводятся своими стопами).
# ---------------------------------------------------------------------------------------------------------------
def promoted() -> dict:
    out: dict = {}
    try:                                     # 04.12 отборщик по полкам базы добавляет ботов арены рукавами
        from ..kb import select
        out.update(select.added_specs(_SD[0]))
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import pipeline
        out.update(pipeline.promoted_specs(_SD[0]))
    except Exception:  # noqa: BLE001 — конвейер не должен ломать кошелёк
        pass
    return out


def dropped() -> set:
    try:
        from . import pipeline
        return pipeline.dropped(_SD[0])
    except Exception:  # noqa: BLE001
        return set()


def all_specs() -> dict:
    """Каталог кошелька + пришедшие с арены: {id: паспорт}."""
    return {**promoted(), **BY_ID}


def on() -> bool:
    return os.getenv("SCHOOL", "off").lower() not in ("off", "no", "0")


def share() -> float:
    try:
        return max(0.0, min(0.5, float(os.getenv("SCHOOL_SHARE", "0.20"))))
    except ValueError:
        return 0.20


def wallet(account, prices) -> float:
    """Капитал учебного кошелька целиком: SCHOOL_SHARE × счёт основного. 03.12 (загрузка 0,36%): размер сделки и лимиты
    риска учебных рукавов считались от капитала РУКАВА ($133–266 — кошелёк делится на 6 рукавов и ещё урезается по
    занятости), поэтому лот сетки был $10, сделка шорта — $14–53, а лимит риска рукава $5 отказывал уже со второй
    позиции. Паспорт кошелька — «сделка ≤1% КОШЕЛЬКА»: база размера теперь кошелёк, а общий риск всех рукавов
    держит wallet_room (SCHOOL_BOOK_RISK)."""
    try:
        return share() * max(account.equity(prices), 0.0)
    except Exception:  # noqa: BLE001
        return 0.0


def slots() -> int:
    """На сколько монет одновременно рассчитан размер учебного рукава (SCHOOL_SLOTS, по умолчанию 10)."""
    try:
        return max(1, int(float(os.getenv("SCHOOL_SLOTS", "10"))))
    except ValueError:
        return 10


def book_risk() -> float:
    """Потолок общего открытого риска ВСЕХ учебных рукавов до золотых стопов, доля кошелька (SCHOOL_BOOK_RISK, 2%
    кошелька ≈ 0,4% счёта основного при доле 20%). Выше 5% нельзя."""
    try:
        v = float(os.getenv("SCHOOL_BOOK_RISK", "0.02"))
    except ValueError:
        v = 0.02
    from . import learning                 # 05.12 обучение на демо: не-базовые лимиты ×2, потолок 5% кошелька
    return max(0.0, min(v * learning.nonbase_k(), 0.05))


def base(name: str, account, prices) -> float | None:
    """ЕДИНАЯ база рукава учебного кошелька — и для размера, и для мерок (04.12 аудитор, класс «база размера ≠ база
    мерки»): кошелёк для учебного (при SCHOOL=on), None — у остальных своя (капитал рукава).
    Размер: strategies.Bot.alloc, arena RiskBot/PairsBot, brain (лимиты), pilot.gold_budget (золотой стоп).
    Мерки: codex П-2 (−2% за сутки), engine._bot_month_check (−X% за 30 дней), crane._den (стоп-кран: доля
    SCHOOL_CRANE_SHARE этой базы — выбор Станислава 04.12). Бухгалтерский капитал рукава ($16) мерой не служит.
    booktilt рукава кошелька не считает (только ядро), honest — в долларах. Новая мерка рукава — только от этой базы
    (сторож tests/test_arm_base.py)."""
    if not (is_school(name) and on()):
        return None
    w = wallet(account, prices)
    return w if w > 0 else None


def is_school(name: str) -> bool:
    return bool(name) and name.startswith(PREFIX)


def sid(name: str) -> str:
    return name[len(PREFIX):] if is_school(name) else name


def spec(name: str) -> dict | None:
    s = BY_ID.get(sid(name)) or (promoted().get(sid(name)) if is_school(name) else None)
    if s is not None and is_school(name) and name in dropped():
        s = {**s, "regimes": set(), "dropped": True}     # снят конвейером: ни в одном режиме новых входов нет
    return s


def against(name: str) -> bool:
    """Стратегия, которой можно входить против рынка (только учебный кошелёк, малый размер)."""
    s = spec(name)
    return bool(is_school(name) and s and (s.get("against") or s.get("neutral")))


def enabled_ids() -> list[str]:
    """Учебные стратегии, включённые настройкой (SCHOOL_BOTS — список через запятую; пусто — все учебные)."""
    want = [x.strip() for x in os.getenv("SCHOOL_BOTS", "").split(",") if x.strip()]
    ids = [s["id"] for s in CATALOG if s["status"] == "school"]
    ids = [i for i in ids if not want or i in want]
    return ids + [k for k in promoted() if k not in ids]      # пришедшие с арены — всегда (их выбрал конвейер)


def coins_default(cfg) -> list:
    """Монеты учебного кошелька: монеты основного + BTC (фильтры падения и пары «альты против BTC» смотрят на BTC)."""
    if getattr(cfg, "state_dir", None) is not None:
        _SD[0] = cfg.state_dir                  # движок зовёт coins_default(cfg) прямо перед make_bots
    cs = [x.strip() for x in os.getenv("SCHOOL_COINS", "").split(",") if x.strip()]
    if not cs:
        cs = list(getattr(cfg, "coins", []) or [])
    if "BTC" not in cs:
        cs.append("BTC")
    return cs


def make_bots(coins: list, only: set | None = None) -> list:
    """Боты учебного кошелька. Класс не найден (бот ещё не подключён) — стратегия пропускается, торговля не ломается.
    only — собрать только эти id (конвейер добавляет пришедших с арены на ходу)."""
    out = []
    rm = float(os.getenv("SCHOOL_RISK_MULT", "1") or 1)   # 03.12: база — кошелёк, 0,5% кошелька на сделку
    specs = all_specs()
    for i in enabled_ids():
        if only is not None and i not in only:
            continue
        mod, cls, kw = specs[i]["bot"]
        try:
            importlib.import_module(f"{__package__}.arena")   # bear.py и arena.py импортируют друг друга: arena первой
            m = importlib.import_module(f"{__package__}.{mod}")
            if ":" in cls:                                   # фабрика из словаря модуля, например BEAR_BOTS:rally_short50
                d, k = cls.split(":", 1)
                b = getattr(m, d)[k](list(coins))
            else:
                C = getattr(m, cls)
                try:
                    b = C(list(coins), **kw)
                except TypeError:
                    b = C(list(coins))
        except (ImportError, AttributeError, KeyError, TypeError, ValueError):
            continue
        b.name = PREFIX + i
        b.school = True
        if hasattr(b, "risk"):
            b.risk_mult = rm                                 # риск сделки — доля рукава × SCHOOL_RISK_MULT (0,5% кошелька)
        try:                                                 # причины стопов/тейков у ботов арены берутся по имени
            from .arena import ARENA_NAMES
            ARENA_NAMES.setdefault(b.name, "Учебный: " + specs[i]["name"])
        except ImportError:
            pass
        out.append(b)
    return out


def names() -> dict:
    return {PREFIX + s["id"]: "🎓 " + s["name"] for s in all_specs().values() if s["status"] == "school"}


def sync(e) -> list[str]:
    """Раз в час (из tick): рукава, которые конвейер поднял с арены после запуска, — сразу в работу, без перезапуска.
    Капитал рукава 0: долю ему даёт книга режимов из свободных денег в ту же минуту."""
    if not on() or getattr(e, "arena_names", None) is not None or not getattr(e, "v2", True):
        return []
    have = {b.name for b in getattr(e, "bots", [])}
    want = {k for k in promoted() if PREFIX + k not in have}
    if not want:
        return []
    sb = make_bots(coins_default(e.cfg), only=want)
    if not sb:
        return []
    from .paper import Sleeve
    out = []
    for b in sb:
        if b.name not in e.account.sleeves:
            e.account.sleeves[b.name] = Sleeve(0.0)
        tw = getattr(e, "target_w", None)
        if isinstance(tw, dict):
            tw.setdefault(b.name, 0.0)
        e.bots.append(b)
        out.append(b.name)
    e.names = {**getattr(e, "names", {}), **names()}
    return [f"🏭 Конвейер: с арены в учебный кошелёк — {', '.join(out)} (стоп у каждой позиции, 0,5% кошелька на сделку)"]


# ---------------------------------------------------------------------------------------------------------------
# Выбор мозга
# ---------------------------------------------------------------------------------------------------------------
def _ema(xs, n):
    k = 2 / (n + 1)
    v = xs[0]
    for x in xs[1:]:
        v = x * k + v * (1 - k)
    return v


def fast_down(e) -> bool:
    """Быстрый взгляд на падение (ветка фондов 03.12: отдел режима признаёт падение только через сутки): BTC ниже
    EMA 72 ч и ниже, чем 24 ч назад. Только для учебного кошелька — ядро слушает отдел режима как раньше."""
    h = (getattr(e, "hist", {}) or {}).get("BTC") or []
    if len(h) < 100:
        return False
    cl = [b.close for b in h[-300:]]
    return cl[-1] < _ema(cl, 72) and cl[-1] < cl[-25]


def regime(e) -> str:
    """Режим для учебного кошелька: отдел режима; боковик при быстром падении BTC считаем падением."""
    from . import regime_book
    key = regime_book.regime(e)
    if key == "range" and fast_down(e):
        return "down"
    return key


def choose(e, key: str | None = None) -> dict:
    """Мозг выбирает учебные стратегии под рынок: {рукав: причина}. Пусто — ни одна не подходит, доля у ядра."""
    key = key if key is not None else regime(e)
    if not key or not on():
        return {}
    have = {b.name for b in getattr(e, "bots", []) if is_school(b.name)}
    out = {}
    off = dropped()
    specs = all_specs()
    for i in enabled_ids():
        s = specs[i]
        n = PREFIX + i
        if n not in have or n in off:
            continue
        sel = _sel(e, n)
        if sel is not None:                  # 04.12 отборщик: полки рынка советуют стратегию
            out[n] = f"{s['name']}: отборщик по полкам рынка"
        elif s.get("neutral") and os.getenv("NEUTRAL_ALWAYS", "on").lower() not in ("off", "no", "0"):
            # 05.12 фирменная модель Mercury (аудитор: пары кошелька закрыты отборщиком «без доли» в обвале, бета 1,03,
            # нейтральных 0): рыночно-нейтральная книга работает в ЛЮБОМ режиме — её смысл как раз в обвале (как у
            # market-neutral книг мультистратов). Размер — по доказательству (вес книги), закон «без встречных» тот же.
            out[n] = f"{s['name']}: нейтральная книга работает в любом режиме"
        elif s.get("selected") and getattr(e, "_kb_select", None):
            continue                         # рукав отборщика без совета полок в этот час — без новых входов
        elif key in s["regimes"]:
            out[n] = f"{s['name']}: рынок — {RN[key]}, стратегия для него"
        elif key in (s.get("own_trend") or ()) and own_trend_on() and own_trend_coins(e, s.get("side", 1)):
            # 05.12 (чекапы и Станислав: CKB +90%, STRK, ALGO росли на падающем BTC — их не взял никто; рукав охотника
            # стоял с капиталом 0 «не для режима»). Как у CTA: свой сильный тренд монеты — свой рынок. В падении и шоке
            # лонг-охотник работает только по монетам со своим сильным трендом вверх, размер ×0,5 с тенью (brain).
            out[n] = (f"{s['name']}: рынок — {RN[key]}, но у монет свой сильный тренд вверх "
                      f"({', '.join(own_trend_coins(e, s.get('side', 1))[:4])}) — только они, ×0,5")
    return out


def own_trend_on() -> bool:
    return os.getenv("HUNT_OWN_TREND", "on").lower() not in ("off", "no", "0")


def own_trend_coins(e, side: int = 1) -> list[str]:
    """Монеты со своим сильным ходом в сторону side, которые сейчас видит сканер разведки (hunt.own_state: за сутки
    ≥ 8% в сторону, EMA20 за EMA50, цена за EMA50; список обновляется каждые 5 мин), плюс монеты основного с сильным
    трендом trendstrength, если сканер их тоже видит.
    06.12 (сторож топ-5: CKB +92%, STRK +86%, рукав с капиталом 0 с 04.12): раньше доля давалась только при СВЕЖЕМ
    сигнале входа, а сигнал — только при доле: курица и яйцо, доли не было ни разу. Теперь доля — по состоянию «свой
    ход есть», вход — по своему сигналу (откат к EMA20 / новый пробой). На истории сканера нет (hunt.json пуст) — доля
    пустая, как у main (history-gate 567: пустая доля без сделок стоила −0,29%/мес)."""
    try:
        from . import hunt_wallet
        now = float(getattr(e, "now", 0) or 0)
        return hunt_wallet.own_coins(side, now)
    except Exception:  # noqa: BLE001 — справка не ломает выбор рукавов
        return []


def own_trend_mode(e, name: str) -> bool:
    """Рукав сейчас работает в режиме «свой тренд монеты» (режим рынка не его, но own_trend разрешает)."""
    s = spec(name) or {}
    key = regime(e)
    return bool(key) and key not in s.get("regimes", ()) and key in (s.get("own_trend") or ()) and own_trend_on()


def _sel(e, n: str):
    try:
        from ..kb import select
        return select.weight(e, n)
    except Exception:  # noqa: BLE001
        return None


def busy(e, name: str) -> float:
    """Доля последних 24 часов, когда у рукава была позиция (tick пишет раз в час). Нет истории — 0,5."""
    h = ((getattr(e, "school_st", None) or {}).get("busy") or {}).get(name) or []
    return sum(h) / len(h) if h else 0.5


def weights(e, key: str | None = None) -> dict:
    """Доли рукавов: выбранные под рынок (_weights) + «дежурная» доля невыбранным (05.12 09:45 NY, Станислав: «всё ради
    прибыли»; закон перелива и правило №8 «пауз нет»). Аудитор 09:30 NY: «sch_flush: учебный рукав без доли» ×405 —
    рукав с сигналом стоял с капиталом 0. Невыбранный рукав получает SCHOOL_UNPICKED_K (0,25) равного слота — размер
    меньше, а не запрет; сумма кошелька ≤ SCHOOL_SHARE (выбранные ужимаются пропорционально)."""
    w = _weights(e, key)
    if not on():
        return w
    k = float(os.getenv("SCHOOL_UNPICKED_K", "0.25") or 0)
    if k <= 0:
        return w
    have = {b.name for b in getattr(e, "bots", []) if is_school(b.name)}
    off = dropped()
    rest = [PREFIX + i for i in enabled_ids() if PREFIX + i in have and PREFIX + i not in off and PREFIX + i not in w]
    # 05.12 11:45 NY (аудитор: sch_flush «без доли» — 11 из 12 срезов в плюс, упущено $246; история: дежурная доля всем
    # невыбранным стоила OOS −0,55%/мес через sch_grid_short и sch_capit_bounce): доля — только рукавам из списка
    # SCHOOL_UNPICKED_ONLY (живое доказательство), пусто — всем невыбранным.
    only = {x.strip() for x in os.getenv("SCHOOL_UNPICKED_ONLY", "").split(",") if x.strip()}
    if only:
        rest = [n for n in rest if n in only]
    if not rest:
        return w
    S = share()
    slot = S / max(len(rest) + len(w), 1)
    out = dict(w)
    for n in rest:
        out[n] = k * slot * (0.25 + 0.75 * busy(e, n))
    tot = sum(out.values())
    if tot > S > 0:
        out = {n: v * S / tot for n, v in out.items()}
    return out


def _weights(e, key: str | None = None) -> dict:
    """Доли рукавов кошелька В ДОЛЯХ ВСЕГО СЧЁТА (сумма ≤ SCHOOL_SHARE) или {} — кошелёк ничего не торгует.
    Депозит не должен стоять: стратегия, которая сутки без позиций, держит только четверть своей доли, остальное —
    ядру; занятая стратегия получает долю целиком (прогон на истории 03.12: при полной доле редкие медвежьи сигналы
    держали 20% счёта без дела, и ядро на свежем окне теряло 1,2%/мес)."""
    ch = choose(e, key)
    if not ch:
        return {}
    # 04.12 (Станислав: «мы идём одной ставкой»): при флаге «одна ставка» (factor.one_bet) нейтральным книгам можно дать
    # больший вес — DIVERSIFY_BOOST, по умолчанию 1 (выключено). Проверка на истории 04.12: вес нейтральных 1,0 вместо 0,5
    # забирал долю у ядра и стоил тренду на свежем окне −$680 (−1,6%/мес к main); с весом 0,5 — 0,00. «Против рынка» — 0,5.
    boost, one = 1.0, False
    try:
        from . import factor
        if factor.one_bet(e):
            one = True
            boost = float(os.getenv("DIVERSIFY_BOOST", "1") or 1)
    except Exception:  # noqa: BLE001 — замер не мешает кошельку
        pass
    w = {n: (0.5 * boost if (spec(n) or {}).get("neutral") else 0.5 if (spec(n) or {}).get("against") else 1.0) for n in ch}
    sel_on = bool(getattr(e, "_kb_select", None))
    for n in w:                              # этап 2 (03.12): база трейдера — полки ситуации и опыт по ним
        m = _sel(e, n)
        if m is not None:                    # 04.12 отборщик: вес в книге × размер по живому доказательству
            w[n] *= m
        elif sel_on:
            w[n] *= 0.5                      # режим подходит, но полки сейчас советуют другое
        else:
            w[n] *= kb_fit(e, n)[0]
    S = share()
    if sel_on:
        # 04.12 размер по доказательству — абсолютный: рукав книги получает S × вес × размер (×0,25 / ×0,5 / ×1 /
        # ×1,25), без растяжки до полной доли; неиспользованное уходит ядру. Сумма ≤ S.
        k = len(getattr(e, "_kb_select", {}).get("picks") or []) or 1
        # 04.12 аудитор (neutral_share 0, бета 91% от валовой): при флаге «одна ставка» нейтральные книги кошелька
        # (пары, relval) получают долю как выбранные полками, даже если полки их не советуют. Без этого отборщик
        # давал им 5% веса — $1,5 капитала, can_open закрыт, книга оставалась одним шортом. Сумма кошелька ≤ S.
        # 05.12 аудитор (сервер после 519: бета 0,87 < порога «одной ставки» → пары снова $1,5, нейтраль 0): как у фондов,
        # нейтральная книга — постоянная доля, не зависит от «одной ставки»; one_bet только добавляет boost (выше).
        raw = {n: S * (v / k if (_sel(e, n) is not None or (spec(n) or {}).get("neutral")) else 0.05 * v)
               for n, v in w.items()}
        cut = min(1.0, S / (sum(raw.values()) or 1.0))
        return {n: v * cut * (0.25 + 0.75 * busy(e, n)) for n, v in raw.items()}
    tot = sum(w.values())
    return {n: S * v / tot * (0.25 + 0.75 * busy(e, n)) for n, v in w.items()}


def kb_fit(e, name: str) -> tuple[float, str]:
    """Поправка доли учебной стратегии по базе трейдера (kb.learn.fit): советуют ли её действующие полки и как она
    торговала в этой ситуации вживую. Делёж внутри доли кошелька — общий риск не растёт."""
    hits = getattr(e, "_kb_hits", None)
    # 03.12 07:25 Станислав: торговать по базе — только после её проверки; до того KB_FIT=off, данные копятся
    if not hits or os.getenv("KB_FIT", "off").lower() in ("off", "no", "0"):
        return 1.0, ""
    try:
        if getattr(e, "_kb_decision", None):   # механизм решения: проверка на истории × полки × живой итог × уверенность
            from ..kb import decide
            return decide.fit(e, name)
        from ..kb import learn
        return learn.fit(name[len(PREFIX):] if name.startswith(PREFIX) else name, name, hits,
                         getattr(e, "_kb_table", None))
    except Exception:  # noqa: BLE001 — база знаний не должна мешать торговле
        return 1.0, ""


def sides(name: str, key: str) -> list[int]:
    """Стороны, которые учебная стратегия может открывать в режиме (план мозга)."""
    s = spec(name) or {}
    if s.get("side"):              # 04.12 охотники разведки: у каждой книги своя сторона
        return [s["side"]]
    # 04.12 аудитор (корень, а не заплатка): нейтральность — свойство стратегии из свода законов (codex.is_neutral),
    # а не флаг, который каждый источник рукавов (каталог, конвейер, отборщик) должен не забыть переписать.
    # Отборщик его забыл — лонг-нога пары отклонялась «только шорт». Теперь любая нейтральная книга кошелька
    # получает обе стороны, откуда бы ни пришла её карточка.
    from .codex import MEAN_REV, family, is_neutral
    if s.get("neutral") or is_neutral(name):
        return [-1, 1]
    # 05.12 контролёр №654 (sch_flush «Выкуп пролива» 6 ч без входов: мандат «только шорт» в падении, а его сигнал —
    # лонг на проливе). Корень: проверка семьи жила только в ветке «promoted», рукава каталога и отборщика получали
    # сторону по рынку. Класс «мандат противоречит природе стратегии»: возврат к среднему (codex.MEAN_REV) входит
    # против хода по устройству — обе стороны, какой бы ни была карточка; от сильного хода против бережёт Т-2.
    # Каталожные медвежьи рукава (bear.py: шорт-сетка, лесенка-тормоз) — шорт по устройству, их сторона не меняется.
    if family(name) in MEAN_REV and sid(name) not in BY_ID:
        return [-1, 1]
    if s.get("own_side") is not None and key in s["own_side"]:
        return [-1, 1]              # 04.12 рукав отборщика, доказанный вживую в этом режиме: сторону решает стратегия
    if s.get("against"):
        return [1] if s.get("own_side") is None else [-1]
    if s.get("promoted"):          # пришедшие с арены — по рынку: рост лонг, падение и шок шорт, боковик обе стороны
        # 04.12 (чекап 16:00 NY, sch_flush «Выкуп пролива открывает только шорт» ×39 за час): сторона по рынку годится
        # направленным книгам, а возврат к среднему (codex.MEAN_REV: пролив, сетка, лесенка, DCA) по природе входит
        # ПРОТИВ хода — в падении его сигнал как раз лонг на проливе, и «только шорт» запрещал ему всё. Семья —
        # свойство стратегии из свода законов, как нейтральность выше; от сильного хода против бережёт Т-2 кодекса.
        return {"up": [1], "range": [-1, 1]}.get(key, [-1])
    return [-1]


def refuse(e, name: str, q: float) -> str:
    """Причина отказа учебной стратегии в новом входе (выходы сюда не попадают)."""
    if not on():
        return "учебный кошелёк выключен (SCHOOL=off)"
    key = regime(e)
    s = spec(name)
    if s is None:
        return ""
    if s.get("dropped"):
        return f"учебный кошелёк: {s['name']} снят конвейером (минус с открытыми) — новых входов нет, позиции доводятся стопами"
    if key and key not in s["regimes"] and not (key in (s.get("own_trend") or ()) and own_trend_on()):
        return f"учебный кошелёк: {s['name']} не для режима «{RN.get(key, key)}» — мозг её сейчас не включает"
    side = 1 if q > 0 else -1
    if key and side not in sides(name, key):
        return f"учебный кошелёк: {s['name']} открывает только {'лонг' if sides(name, key) == [1] else 'шорт'}"
    g = guard(e)
    if g:
        return g
    return ""


# ---------------------------------------------------------------------------------------------------------------
# Общий предохранитель кошелька
# ---------------------------------------------------------------------------------------------------------------
def equity(e) -> float:
    p = getattr(e, "prices", {}) or {}
    return sum(s.equity(p) for b, s in e.account.sleeves.items() if is_school(b))


def pnl(e) -> float:
    """Результат кошелька: прибыль/убыток рукавов без выделенного им капитала. 03.12 (вызов №381): предохранитель
    считал просадку по капиталу рукавов, а книга режимов перекладывает капитал между кошельком и ядром — кошелёк
    «упал» с $1 201 до $480 без единого убытка и встал на паузу 24 ч. Перекладка денег — не убыток."""
    p = getattr(e, "prices", {}) or {}
    return sum(s.equity(p) - s.capital for b, s in e.account.sleeves.items() if is_school(b))


def guard(e) -> str:
    """Старая пауза кошелька (until из состояния до 05.12) — гасится по SCHOOL_DD_PAUSE_H. Новые паузы не ставятся:
    просадка кошелька даёт долю ×SCHOOL_DD_MULT по условию (tick, dd_mult), правило 8."""
    now = getattr(e, "now", 0) or 0
    st = e.__dict__.setdefault("school_st", {"peak": 0.0, "until": 0})
    cap = now + int(float(os.getenv("SCHOOL_DD_PAUSE_H", "24")) * 3600)
    if st.get("until", 0) > cap + 60:
        # 03.12 «минута максимум»: пауза по старой длине (24 ч) укорачивается до текущей настройки сразу,
        # а не на часовом шаге отдела режима
        st["until"] = cap
    if st.get("until", 0) > now:
        return (f"учебный кошелёк на паузе до {int((st['until'] - now) // 3600)} ч: просадка кошелька "
                f"−{float(os.getenv('SCHOOL_DD', '0.10')):.0%} от пика; позиции доводятся своими стопами")
    return ""


def tick(e) -> str:
    """Раз в час из движка: пик кошелька и предохранитель. Возвращает событие для отчёта или ''."""
    if not on():
        return ""
    sd = getattr(getattr(e, "cfg", None), "state_dir", None)
    if sd is not None and getattr(e, "arena_names", None) is None:
        _SD[0] = sd
    evs = []
    try:
        evs = sync(e)                                       # конвейер: пришедшие с арены — в работу сразу
        if sd is not None and getattr(e, "persist", False) and getattr(e, "arena_names", None) is None:
            from . import honest                            # А-5: честная мерка раз в час (honest.json → reports)
            honest.write(sd, getattr(e, "now", None), honest.book(e.account.sleeves, getattr(e, "prices", {}) or {}))
    except Exception as ex:  # noqa: BLE001 — конвейер и мерка не должны мешать кошельку
        print(f"pipeline sync error: {type(ex).__name__}: {ex}", flush=True)
    base = wallet(e.account, getattr(e, "prices", {}) or {})
    if base <= 0:
        return "\n".join(evs)
    pl = pnl(e)
    now = getattr(e, "now", 0) or 0
    st = e.__dict__.setdefault("school_st", {"peak": 0.0, "until": 0})
    if "peak_pnl" not in st:                                # до 03.12 пик считался по капиталу (ложные паузы) — сброс
        st["until"], st["peak_pnl"] = 0, pl
    if st.get("until", 0) and st["until"] <= now:
        st["until"], st["peak_pnl"] = 0, pl                 # пауза кончилась — новый отсчёт пика
    # 05.12 ddbasis: пик кошелька не поднимает незакрытая прибыль трендовых рукавов (CTA, охотники) — её защищает трейлинг
    try:
        from . import ddbasis
        _p = getattr(e, "prices", {}) or {}
        pl_pk = sum(ddbasis.peak_value(b, s, _p) - s.capital for b, s in e.account.sleeves.items() if is_school(b))
    except Exception:  # noqa: BLE001
        pl_pk = pl
    st["peak_pnl"] = max(st.get("peak_pnl", pl_pk), pl_pk)
    st["peak"] = base
    bz = st.setdefault("busy", {})
    for b, sl in e.account.sleeves.items():
        if is_school(b):
            bz[b] = (bz.get(b, []) + [1 if any(x.qty for x in sl.positions.values()) else 0])[-24:]
    dd = float(os.getenv("SCHOOL_DD", "0.10"))
    # 05.12 правило 8 (Станислав 20:38 NY, опись правил из реплик, п. 8): пауз нет. Кошелёк −SCHOOL_DD от пика —
    # доля кошелька ×SCHOOL_DD_MULT (0,5) до УСЛОВИЯ «отыграл половину просадки», а не пауза по таймеру. Как у фондов:
    # под в просадке получает меньше капитала (drawdown-based allocation), а не выключается. Рукава по отдельности
    # судит стоп-кран в R (crane.py), закон −3% в день счёта — как всегда.
    if not st.get("low") and pl <= st["peak_pnl"] - dd * base:
        st["low"] = True
        return "\n".join(evs + [f"🎓 Учебный кошелёк −{dd:.0%} от пика (результат {pl - st['peak_pnl']:+,.0f}$ при кошельке "
                                 f"${base:,.0f}): доля кошелька ×{dd_k():g}, пока не отыграет половину просадки. "
                                 "Не пауза: рукава торгуют меньшим размером, ядро — как раньше."])
    if st.get("low") and pl >= st["peak_pnl"] - dd * base / 2:
        st["low"] = False
        return "\n".join(evs + ["🎓 Учебный кошелёк отыграл половину просадки — доля снова полная."])
    return "\n".join(evs)


def dd_k() -> float:
    try:
        return min(1.0, max(0.0, float(os.getenv("SCHOOL_DD_MULT", "0.5"))))
    except ValueError:
        return 0.5


def dd_mult(e) -> float:
    """Множитель доли кошелька: ×SCHOOL_DD_MULT, пока кошелёк в просадке −SCHOOL_DD и не отыграл половину."""
    return dd_k() if (getattr(e, "school_st", None) or {}).get("low") else 1.0


# ---------------------------------------------------------------------------------------------------------------
# Тексты для мозга и людей
# ---------------------------------------------------------------------------------------------------------------
ST_NAMES = {"core": "ядро", "school": "учебный кошелёк", "know": "знание"}


def catalog_text(full: bool = False) -> str:
    lines = ["🧰 Инструментарий мозга: стратегии по режимам рынка (мозг выбирает, риск — код)."]
    for r in REGIMES:
        ids = [s for s in CATALOG if r in s["regimes"]]
        lines.append(f"  {RN[r]}: " + ", ".join(f"{s['name']} ({ST_NAMES[s['status']]})" for s in ids))
    if full:
        for s in CATALOG:
            lines.append(f"\n• {s['name']} [{ST_NAMES[s['status']]}] — режимы: "
                         + (", ".join(RN[r] for r in REGIMES if r in s["regimes"]) or "нет"))
            lines.append(f"  вход: {s['entry']}")
            lines.append(f"  выход: {s['exit']}; стоп: {s['stop']}")
            lines.append(f"  выключать: {s['off']}; риск: {s['risk']}")
            if s.get("note"):
                lines.append(f"  заметка: {s['note']}")
    return "\n".join(lines)


def text(e) -> str:
    """/toolkit: что мозг сейчас выбрал в учебный кошелёк и почему."""
    if not on():
        return "🎓 Учебный кошелёк выключен (SCHOOL=off).\n" + catalog_text()
    key = regime(e)
    p = getattr(e, "prices", {}) or {}
    lines = [f"🎓 Учебный кошелёк: {share():.0%} основного демо-счёта, сейчас ${equity(e):,.0f}. "
             f"Режим для кошелька — {RN.get(key, 'ещё не посчитан')}"
             + (" (быстрый взгляд: BTC ниже EMA 72 ч и ниже, чем сутки назад)" if key == "down" and fast_down(e) else "")
             + "."]
    w = weights(e, key)
    if w:
        lines.append("Мозг включил (доля счёта): " + ", ".join(f"{(spec(n) or {}).get('name', n)} {v:.1%}" for n, v in w.items()) + ".")
        fits = [(n, kb_fit(e, n)) for n in w]
        fits = [f"{(spec(n) or {}).get('name', n)} ×{f:.2g} ({why})" for n, (f, why) in fits if why]
        if fits:
            lines.append("📖 По базе трейдера: " + "; ".join(fits) + ".")
    else:
        lines.append("Ни одна учебная стратегия не подходит рынку — доля кошелька работает в ядре.")
    have = [b for b in getattr(e, "bots", []) if is_school(b.name)]
    for b in have:
        s = e.account.sleeves.get(b.name)
        if s is None:
            continue
        n = sum(1 for x in s.positions.values() if x.qty)
        lines.append(f"  {(spec(b.name) or {}).get('name', b.name)}: ${s.equity(p):,.0f}, позиций {n}, "
                     f"итог ${s.realized - s.fees:+,.0f}")
    missing = [all_specs()[i]["name"] for i in enabled_ids() if PREFIX + i not in {b.name for b in have}]
    if missing:
        lines.append("Ещё не подключены (мозг знает, бот в работе): " + ", ".join(missing) + ".")
    g = guard(e)
    if g:
        lines.append("⏸ " + g)
    lines.append("")
    lines.append(catalog_text())
    return "\n".join(lines)
