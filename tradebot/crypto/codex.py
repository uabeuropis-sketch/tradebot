"""Свод законов трейдинга (01.12, решение Станислава): азбука — сразу жёстко, тени — только для спорного.

Откуда законы (не один источник, а то, в чём сходятся все школы):
  * классика управления риском и сделкой: Ливермор, Дарвас, Ван Тарп («R», размер позиции), Элдер (правила 2% и 6%,
    «тройной экран»), Швагер «Маги рынка» (Пол Тюдор Джонс: «не усредняй убыток», «защищайся прежде всего»),
    Марк Дуглас («Дисциплинированный трейдер»: без мести и азарта);
  * правила черепах (Деннис/Экхардт): размер от ATR, стоп 2N, вход только по пробою, лимит связанных позиций;
  * правила проп-фирм (FTMO, Topstep, SMB): дневной лимит убытка, общий лимит просадки, «стоп-день»;
  * фонды: Millennium/Citadel (стоп капсулы −5% → вдвое, −7,5% → закрыть), AQR/Man AHL (тренд по сигналу и
    размер от волатильности), Лопес де Прадо (тройной барьер: стоп, цель, время);
  * профессиональные каркасы ботов: Freqtrade (стоп обязателен, трейлинг, таблица ROI, «защиты»: CooldownPeriod,
    StoplossGuard, MaxDrawdown, LowProfitPairs), Hummingbot (тройной барьер у каждой позиции), сетки бирж
    (Pionex/Binance: сетка — только в коридоре), предупреждения о «страховочных ордерах» DCA-ботов 3Commas.

Каждый закон помечен: «азбука» — применяется сразу и жёстко (мозг не пускает вход), «спорно» — проверяется тенью.
Полный текст с пояснениями — docs/CODEX_RU.md (его читают отдел обучения, мозг и ИИ-помощник).
Выключатели: CODEX_HARD=off — все новые законы; CODEX_OFF="Т-2,П-1" — отдельные законы. Выходы законы не трогают.
"""
from __future__ import annotations

import os
from pathlib import Path
from datetime import datetime, timezone

MA_H, BACK_H = 72, 24          # тренд монеты: как у фильтра BTC (выше средней 72 ч и выше, чем сутки назад)
STRONG_ATR = float(os.getenv("CODEX_STRONG_ATR", "3"))       # «сильный ход» — 3 часовых диапазона за сутки
REVENGE_MIN = float(os.getenv("CODEX_REVENGE_MIN", "60"))    # пауза после убытка по той же монете и стороне
BOT_DAY_LOSS = float(os.getenv("CODEX_BOT_DAY_LOSS", "0.02"))  # Р-9: бот −2% за сутки — новые входы до завтра

MARKET_NEUTRAL = ("pairs", "hedge", "relval", "carry", "basis")      # рыночно-нейтральные книги: направление рынка им не закон
# 04.12 (Станислав: «мы идём одной ставкой»): книги «сила против слабости» и «альты против BTC» тоже держат обе
# стороны, но их имена не начинаются с семьи из MARKET_NEUTRAL — мозг резал им лонг-ноги «против рынка» и «план:
# только шорт», и нейтральная книга становилась ещё одним шортом рынка. Проверять только через is_neutral().
NEUTRAL_NAMES = ("strong_weak", "alts_btc")
CONTROL = ("coin",)                      # «монетка» — случайный контроль для сравнения, законы направления не к ней
TREND_FAMILY = ("trend", "pyramid")      # следуют за трендом: входят только по тренду монеты
MEAN_REV = ("grid", "ladder", "dca", "flush")   # возврат к среднему: против слабого тренда можно, против сильного — нет
# 04.12 вызов №613: «flush» (выкуп пролива) — по природе ставка на отскок против хода, как сетка; раньше Т-2 запрещал ему
# любой вход против 72-ч тренда, то есть почти всегда.
# 04.12 аудитор, карта конфликтов №3 (корень: у Т-2 и у стратегии разные часы): тренд CTA считается ансамблем
# 7/20/50 ДНЕЙ, а Т-2 — по 72 ЧАСАМ. Откат на 3 дня внутри месячного тренда Т-2 читал как «монета против заявки»
# и запрещал CTA вход по его собственному тренду (INJ 04.12: CTA шорт −1,00, Т-2 «растёт»). Медленным трендовым
# книгам Т-2 запрещает, как и возврату к среднему, только СИЛЬНЫЙ ход против (≥ STRONG_ATR за сутки) —
# «не ловить нож» остаётся. Горизонт книги — здесь, одно место; тест test_guard_t2_respects_strategy_horizon.
SLOW_TREND = ("cta", "ahl")              # тренд на горизонте недель: окно ≥ 7 дней, у Т-2 — 72 ч


def against_trend(fam: str, cs: int, run: float | None, sign: int) -> bool:
    """Т-2. Направленные боты: любой тренд монеты против заявки — запрет. Боты возврата к среднему (сетка, лесенка,
    DCA) по своей природе продают рост и покупают падение; классика (и сетки бирж) запрещает им только СИЛЬНЫЙ
    тренд — монета против заявки и за сутки прошла ≥ STRONG_ATR часовых диапазонов. Аудит 01.12: на слабом тренде
    они заработали +$550 за сутки, а убытки лесенки (PEPE −$183) — на сильном ходе."""
    if not cs or cs == sign:
        return False
    if fam.startswith(MEAN_REV + SLOW_TREND):
        return run is not None and run * cs >= STRONG_ATR
    return True


LAWS = [
    # id, раздел, закон, вид, где применяется
    ("Т-1", "вход", "Не входить против рынка: BTC растёт — не шортить, падает — не покупать "
                    "(кроме рыночно-нейтральных книг и монет без связи с BTC)", "азбука", "мозг, с 01.12 (PR #121)"),
    ("Т-2", "вход", "Не входить и не доливать против тренда самой монеты: монета выше средней 72 ч и выше, чем сутки "
                    "назад, — не шортим; ниже обеих — не покупаем (это и «не ловить падающий нож»). Сетке, лесенке и "
                    "DCA (возврат к среднему) и медленному тренду CTA (окно недель) запрещён только сильный ход против них: "
                    "≥3 часовых диапазона за сутки («сетка — только в коридоре», «не ловить нож»)", "азбука", "мозг, codex.check"),
    ("С-1", "стратегия", "Трендовый бот входит только по тренду монеты: нет тренда — нет входа", "азбука",
     "мозг, codex.check"),
    ("Т-3", "вход", "Не догонять: после хода ≥3 часовых диапазонов за сутки в сторону сделки не входить", "спорно",
     "тень на арене (no_chase): на годе истории такие входы лучшие, за 29.11–01.12 худшие"),
    ("Р-1", "риск", "Риск сделки ≤1% капитала бота (максимум 2%), у каждой позиции стоп с первой секунды", "азбука",
     "золотой стоп pilot.golden_stop + лимиты мозга"),
    ("Р-2", "риск", "Не усреднять убыток против сильного хода: монета за сутки ушла против позиции на ≥3 часовых "
                    "диапазона — добор запрещён", "азбука", "мозг, codex.check (был только у копий арены)"),
    ("Р-3", "риск", "Лимит связанных позиций и перекоса в одну сторону (черепахи: 4/6/10/12 единиц)", "азбука",
     "мозг: лимит монеты, перекос, бета к BTC"),
    ("В-1", "выход", "Стоп всегда, выходы никто не блокирует", "азбука", "мозг (выходы не трогает), золотой стоп"),
    ("В-2", "выход", "Подтягивать стоп за прибылью (трейлинг, безубыток после 1R) и фиксировать часть", "азбука",
     "pilot: ведение позиции каждую минуту"),
    ("В-3", "выход", "Стоп по времени: сделка не пошла за отведённое время — выйти", "спорно",
     "сроки по ботам подбирает лаборатория на истории"),
    ("П-1", "поведение", "Без мести рынку: после убыточного закрытия по монете — час без нового входа в ту же сторону",
     "азбука", "мозг, codex.check (Freqtrade CooldownPeriod/StoplossGuard)"),
    ("П-2", "поведение", "Стоп-день бота: бот потерял 2% своего капитала за сутки — новых входов до завтра (Р-9)",
     "азбука", "мозг, codex.check (раньше была только тревога дозора)"),
    ("П-3", "поведение", "Дневной стоп портфеля −3% и пауза корзины −15%, перезапуск только вручную", "азбука",
     "мозг и риск-офис, с 29.11"),
    ("П-4", "поведение", "Серия убытков — пауза бота (5 подряд)", "азбука", "мозг, с 01.12"),
    ("С-2", "стратегия", "Убить мёртвую стратегию: капсула −5% от пика — вдвое, −7,5% — закрыть и выключить", "азбука",
     "стоп-кран риск-офиса crane.py"),
    ("С-3", "стратегия", "Комиссии не должны съедать сделку: ожидаемый ход ≥3× стоимости входа и выхода", "азбука",
     "мозг, с v1.8"),
    ("С-5", "стратегия", "Положительное ожидание с учётом комиссий: если за 7 дней 20+ закрытий бота дали минус "
     "(мелкие тейки не покрывают крупные стопы), новых входов нет. Снимается условием: ≥8 свежих закрытий или "
     "теней бота (виртуальные сделки по отказам С-5) после запрета в плюсе — или минус ушёл из окна. На демо — "
     "учебная ставка ×0,25 вместо отказа", "азбука",
     "мозг, все счета, с 02.12 (аудит: средний плюс $0,75–2,9 против минуса $13,7–30)"),
]
NEAR_MA = float(os.getenv("CODEX_NEAR_MA", "0.002"))     # BTC в ±0.2% от средней — рынок ровный: в разборах это шум
EXP_DAYS = float(os.getenv("CODEX_EXP_DAYS", "7"))       # С-5: окно ожидания
EXP_MIN_N = int(os.getenv("CODEX_EXP_MIN_N", "20"))      # С-5: меньше закрытий — судить рано
REGIME_EXP = os.getenv("CODEX_EXP_BY_REGIME", "on").lower() not in ("off", "no", "0")   # 04.12: С-5 по режиму рынка


def _off(law: str) -> bool:
    if os.getenv("CODEX_HARD", "on").lower() in ("off", "no", "0", "false"):
        return True
    return law in {x.strip() for x in os.getenv("CODEX_OFF", "").split(",") if x.strip()}


NO_C5 = "_noc5"    # 04.12: копии арены без С-5 (двойник на 7 дней, сравнение в $ с контролем)


def no_c5(bot: str) -> bool:
    """Копия арены, которой С-5 не применяется. Основной счёт и учебный кошелёк такими не бывают."""
    b = str(bot or "").split("·")[0]
    return b.endswith(NO_C5) and not b.startswith("sch_")


def family(bot: str) -> str:
    # 04.12 вызов №613: рукав учебного кошелька sch_<бот> — та же семья, что и бот (было «sch» для всех рукавов,
    # и шорт-сетка/выкуп пролива кошелька попадали под Т-2 как направленные: ×19 отказов sch_grid_short за 30 мин).
    bot = str(bot or "").split("·")[0]
    if bot.startswith("sch_"):
        bot = bot[4:]
    p = bot.split("_")
    return p[1] if p[0] in ("orig", "v1") and len(p) > 1 else p[0]


def idea(bot: str) -> str:
    """05.12 Идея стратегии для правила «кошелёк не дублирует ядро»: тренд (trend, breakout, pyramid, cta, ahl, hunt),
    возврат к среднему (grid, ladder, dca, flush), остальные — своя семья. Дубль — одна идея дважды на одной монете."""
    f = family(bot)
    if f in TREND_FAMILY or f.startswith(("cta", "breakout", "ahl", "hunt", "fastbo")):
        return "тренд"
    if f in MEAN_REV:
        return "возврат к среднему"
    return f


def is_neutral(bot: str) -> bool:
    """Рыночно-нейтральная книга (лонг сильных + шорт слабых, пары, страховка, кэрри): арена, учебный кошелёк
    (sch_*), копии с суффиксами и метками «·v1»."""
    b = str(bot or "").split("·")[0]
    if b.startswith("sch_"):
        b = b[4:]
    if family(b) in MARKET_NEUTRAL:
        return True
    return any(b == n or b.startswith(n + "_") for n in NEUTRAL_NAMES)


def neutral_min_leg(bot: str) -> float:
    """04.12 (сравнение 11:30 NY): нейтральные пары открывали ноги по $4–40 и отдавали всё комиссиям (−$1,9). Нога
    нейтральной книги не меньше NEUTRAL_MIN_LEG ($200); меньше — рукав не торгует, риск переливается другим. 0 — выкл."""
    if not is_neutral(bot):
        return 0.0
    try:
        return max(0.0, float(os.getenv("NEUTRAL_MIN_LEG", "200") or 0))
    except ValueError:
        return 200.0


def side_of(bars, ma_h: int = MA_H, back: int = BACK_H) -> int:
    """+1 — тренд вверх (выше средней ma_h ч и выше, чем back ч назад), −1 — вниз, 0 — нет тренда."""
    if not bars or len(bars) <= max(ma_h, back):
        return 0
    px = bars[-1].close
    ma = sum(b.close for b in bars[-ma_h:]) / ma_h
    ago = bars[-1 - back].close
    return 1 if px > ma and px > ago else (-1 if px < ma and px < ago else 0)


def run_atr(bars) -> float | None:
    """Ход за сутки в часовых диапазонах ATR(14): +3 — выросла на 3 диапазона."""
    if not bars or len(bars) < 26:
        return None
    tr = [max(b.high - b.low, abs(b.high - a.close), abs(b.low - a.close)) for a, b in zip(bars[-15:-1], bars[-14:])]
    atr = sum(tr) / len(tr)
    return (bars[-1].close - bars[-25].close) / atr if atr > 0 else None


def _day(now: float) -> str:
    return datetime.fromtimestamp(now or 0, timezone.utc).strftime("%Y-%m-%d")


def on_close(eng, f: dict) -> None:
    """Каждое закрытие (полное или частичное): итог дня бота (П-2) и пауза после убытка (П-1)."""
    if f.get("before_qty", 0) == 0 or (f["before_qty"] > 0) == (f["qty"] > 0):
        return                                          # это вход или добор
    pnl = f.get("pnl", 0.0) - f.get("fee", 0.0)
    now = float(getattr(eng, "now", 0) or 0)
    fresh = "codex_exp" not in eng.__dict__
    jr = getattr(getattr(eng, "account", None), "journal", None)
    exp = _exp_book(eng)                       # первое закрытие после перезапуска: сначала история из журнала
    if fresh and jr is not None and Path(jr).exists():
        pass                                   # журнал уже содержит это исполнение — не считаем дважды
    else:
        book = eng.__dict__.setdefault("codex_day", {})
        d, v = book.get(f["bot"], ("", 0.0))
        book[f["bot"]] = (_day(now), (v if d == _day(now) else 0.0) + pnl)
        exp.setdefault(f["bot"], []).append((now, pnl, _key(eng)))
    if pnl < 0 and abs(f.get("after_qty", 0.0)) < 1e-12:
        side = 1 if f["before_qty"] > 0 else -1
        eng.__dict__.setdefault("codex_cool", {})[(f["bot"], f["coin"], side)] = now + REVENGE_MIN * 60


def _key(eng) -> str:
    """Режим рынка сейчас (up/down/range/shock) — метка закрытия для С-5 по режиму. Нет отдела режима — ''."""
    try:
        from . import regime_book
        return regime_book.regime(eng) or ""
    except Exception:  # noqa: BLE001
        return ""


def _regime_hours(eng) -> dict:
    """Час → режим из <state_dir>/regime_log.csv (час, режим −1/0/1, счёт, цена) — метки закрытий после перезапуска."""
    sd = getattr(getattr(eng, "cfg", None), "state_dir", None)
    out = {}
    try:
        import csv
        with open(Path(sd) / "regime_log.csv", encoding="utf-8") as fh:
            for r in csv.reader(fh):
                try:
                    out[int(float(r[0]) // 3600)] = {"1": "up", "-1": "down"}.get(r[1].strip(), "range")
                except (ValueError, IndexError):
                    continue
    except (OSError, TypeError):
        pass
    return out


def _exp_book(eng) -> dict:
    """С-5: итоги закрытий по ботам [(время, итог за вычетом комиссии)]. После перезапуска — из журнала сделок счёта."""
    book = eng.__dict__.get("codex_exp")
    if book is not None:
        return book
    book = eng.__dict__["codex_exp"] = {}
    path = getattr(getattr(eng, "account", None), "journal", None)
    keys = _regime_hours(eng)
    try:
        import csv
        now = float(getattr(eng, "now", 0) or 0) or datetime.now(timezone.utc).timestamp()
        day = eng.__dict__.setdefault("codex_day", {})
        cool = eng.__dict__.setdefault("codex_cool", {})
        seed_day = not day                              # 02.12: после перезапуска П-2 и П-1 не забывают сегодняшнее
        with open(path, encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                pnl = float(r.get("realized_pnl") or 0)
                if not pnl:
                    continue                            # вход или добор: итога нет
                t = datetime.fromisoformat(r["time_utc"]).timestamp()
                net = pnl - float(r.get("fee") or 0)
                if now - t <= EXP_DAYS * 86400:
                    book.setdefault(r["bot"], []).append((t, net, keys.get(int(t // 3600), "")))
                if seed_day and _day(t) == _day(now):
                    d, v = day.get(r["bot"], ("", 0.0))
                    day[r["bot"]] = (_day(now), v + net)
                if net < 0 and now - t < REVENGE_MIN * 60:
                    side = 1 if r.get("side") == "sell" else -1     # закрытие лонга — продажа
                    cool[(r["bot"], r["coin"], side)] = max(cool.get((r["bot"], r["coin"], side), 0), t + REVENGE_MIN * 60)
    except (OSError, TypeError, ValueError, KeyError):
        pass
    return book


def exp_since(eng, bot: str) -> float:
    """С-5 судит бота только по сделкам его ТЕКУЩИХ правил (вызов №202, 02.12: лесенку основного v2, включённую книгой
    режимов 02.12 с шагом 1,5% в обе стороны, отключал минус старой лесенки v1 за 01.12 — −$318 из −$183 за 7 дней).
    CODEX_EXP_SINCE_MAIN=«бот=ГГГГ-ММ-ДДTЧЧ:ММ,…» — только для основного счёта (у арены свои боты с теми же именами)."""
    from . import epoch                                   # 04.12: сделки до сброса счёта и до эпохи (правило №9) С-5 не судит
    sd = getattr(getattr(eng, "cfg", None), "state_dir", None) or "."
    live = bool(getattr(eng, "persist", False))           # прогон на истории — своё время, эпоха не режет
    if hasattr(eng, "arena_names"):
        x = epoch.experiment_since(bot) if live else None
        if x is not None:                                 # контроль эксперимента — его окно до конца эксперимента
            return max(epoch.cut(sd, live=False), x)       # сброс счёта арены всё равно режет
        return epoch.cut(sd, live=live)                   # арена: общая эпоха (раньше — 0, судила 7 днями старых сделок)
    t_cut = epoch.cut(sd, main=live, live=live)
    for part in os.getenv("CODEX_EXP_SINCE_MAIN", "").split(","):
        k, _, v = part.strip().partition("=")
        if k.strip() == bot and v.strip():
            try:
                return max(t_cut, datetime.fromisoformat(v.strip()).replace(tzinfo=timezone.utc).timestamp())
            except ValueError:
                return t_cut
    return t_cut


C5_LIFT_N = int(os.getenv("CODEX_C5_LIFT_N", "8"))   # С-5: сколько свежих доказательств нужно, чтобы снять запрет


def c5_lifted_at(eng, bot: str) -> float:
    """Когда с бота сняли С-5 по условию (0 — не снимали). После снятия бота судят заново, только по сделкам с этой минуты."""
    s = (eng.__dict__.get("codex_c5") or {}).get(bot) or {}
    return float(s.get("lift") or 0.0)


def c5_lift(eng, bot: str, since: float) -> str:
    """04.12 (правила №10/11, сверка торговли с правилами): С-5 снимался только тем, что минус «уходил из окна» 7 дней,
    то есть таймером. Заблокированный бот не даёт новых закрытий и выйти по делу не может. Условие вместо таймера:
    с начала запрета набралось ≥ C5_LIFT_N свежих доказательств и они в плюсе после комиссий:
      * настоящие закрытия бота (на демо С-5 — учебная ставка ×0,25, fastmode; на основном счёте — только по карточке),
      * или виртуальные сделки по отказам «закон С-5» (virtual.csv: вход по цене заявки, стоп 2 ATR, итог за 24 ч,
        минус комиссии) — тень бота, которая работает и там, где проб нет (основной счёт, живые деньги).
    Возвращает причину снятия или ''."""
    now = float(getattr(eng, "now", 0) or 0)
    book = _exp_book(eng).get(bot) or []
    from . import fastmode
    if fastmode.applies(eng, bot):
        # Настоящие закрытия считаем только там, где после запрета бот входит учебной ставкой (демо): на основном
        # счёте после запрета закрываются лишь старые позиции, а у сетки и лесенки это почти всегда мелкие тейки
        # (история 04.12: снятие по ним вернуло сетку ядра в минус, IS −0,33%/мес). И плюс должен покрыть хотя бы
        # один средний стоп окна — суть С-5 «тейки не покрывают стопы».
        real = [x[1] for x in book if since <= x[0] <= now]
        lo = [x[1] for x in book if x[0] < since and x[1] < 0]
        need = -sum(lo) / len(lo) if lo else 0.0
        if len(real) >= C5_LIFT_N and sum(real) > need:
            return (f"после запрета {len(real)} закрытий дали {sum(real):+,.2f}$ после комиссий — больше среднего "
                    f"стопа окна {need:,.2f}$")
    if os.getenv("CODEX_C5_SHADOW", "on").lower() in ("off", "no", "0"):
        return ""
    vb = getattr(eng, "virtual", None)
    vv = []
    for r in (getattr(vb, "rows", None) or []):
        if r.get("bot") != bot or r.get("status") != "закрыта" or not str(r.get("reason", "")).startswith("закон С-5"):
            continue
        try:
            if datetime.fromisoformat(r["time_utc"]).timestamp() >= since:
                vv.append(float(r["result_pct"]))
        except (KeyError, ValueError, TypeError):
            continue
    if len(vv) >= C5_LIFT_N and sum(vv) / len(vv) > 0:
        return f"тень: {len(vv)} несыгранных из-за С-5 сделок в среднем {sum(vv) / len(vv):+.2%} после комиссий"
    return ""


def expectancy(eng, bot: str, key: str | None = None) -> tuple[int, float, float, float]:
    """С-5 за окно EXP_DAYS: (закрытий, итог $, средний плюс $, средний минус $). key — только закрытия в этом режиме."""
    now = float(getattr(eng, "now", 0) or 0)
    lift = c5_lifted_at(eng, bot)
    since = max(exp_since(eng, bot), lift)
    rows = _exp_book(eng).get(bot, [])
    rows[:] = [x for x in rows if now - x[0] <= EXP_DAYS * 86400]       # чистим только по возрасту: граница — фильтр
    rr = [x for x in rows if x[0] >= since and (key is None or (len(x) > 2 and x[2] == key))]
    # 05.12: граница эпохи сдвинута на сброс 07:45 NY (решение Станислава), но штраф не мягчеет там, где бот и после
    # сброса в минусе: свежих закрытий мало для вердикта, а они минусовые — судим окном с прежней границы.
    if hasattr(eng, "arena_names") and getattr(eng, "persist", False):
        from . import epoch
        prev = max(epoch.prev_since(), lift)
        if 0 < prev < since and len(rr) < EXP_MIN_N and sum(x[1] for x in rr) < 0:
            rr = [x for x in rows if x[0] >= prev and (key is None or (len(x) > 2 and x[2] == key))]
    w = [x[1] for x in rr if x[1] > 0]
    lo = [x[1] for x in rr if x[1] <= 0]
    return len(rr), sum(x[1] for x in rr), (sum(w) / len(w) if w else 0.0), (sum(lo) / len(lo) if lo else 0.0)


def check(brain, bot: str, coin: str, q: float, price: float, skip: tuple = ()) -> tuple[str, str] | None:
    """Азбука на входе и доборе. Возвращает (закон, почему) — мозг отклоняет; None — законы не против."""
    e = brain.eng
    now = float(getattr(e, "now", 0) or 0)
    sign = 1 if q > 0 else -1
    fam = family(bot)
    word = "лонг" if q > 0 else "шорт"
    _exp_book(e)                                       # после перезапуска: итоги из журнала (П-1, П-2, С-5)
    sl = e.account.sleeves.get(bot)
    have = sl.pos(coin).qty if sl is not None else 0.0
    adding = have * q > 0
    # П-2: стоп-день бота
    if not _off("П-2") and sl is not None:
        d, v = (getattr(e, "codex_day", None) or {}).get(bot, ("", 0.0))
        if d == _day(now) and v < 0:
            base = sl.equity(e.prices or {coin: price}) - v
            from . import toolkit              # 04.12 класс «база размера ≠ база мерки»: рукав кошелька — от кошелька
            base = toolkit.base(bot, e.account, e.prices or {coin: price}) or base
            if base > 0 and v / base <= -BOT_DAY_LOSS:
                return "П-2", f"стоп-день бота: за сутки {v:+,.0f}$ ({v / base:+.1%} капитала), новых входов до завтра"
    # П-1: без мести
    if not _off("П-1") and "П-1" not in skip:
        until = (getattr(e, "codex_cool", None) or {}).get((bot, coin, sign), 0)
        if until > now:
            return "П-1", (f"без мести рынку: {coin} {word} только что закрыт в убыток, "
                           f"повторный вход не раньше чем через {int((until - now) // 60) + 1} мин")
    # С-5: положительное ожидание с учётом комиссий (контроль-«монетка» — мерило, его не трогаем)
    if not _off("С-5") and "С-5" not in skip and fam not in CONTROL and not no_c5(bot):
        n, net, aw, al = expectancy(e, bot)
        # 04.12 Станислав: «нет плохих ботов, есть плохое назначение». Судим бота в ТЕКУЩЕМ режиме рынка: в режиме,
        # где он доказал плюс (≥ EXP_MIN_N закрытий), он работает и при общем минусе; где доказал минус — стоит.
        # Мало сделок в этом режиме — общий итог, как раньше (строже не стало, слабее только там, где доказан плюс).
        key = _key(e)
        rn, rnet, raw, ral = expectancy(e, bot, key) if key and REGIME_EXP else (0, 0.0, 0.0, 0.0)
        if rn >= EXP_MIN_N:
            n, net, aw, al = rn, rnet, raw, ral
        c5 = e.__dict__.setdefault("codex_c5", {})
        if n >= EXP_MIN_N and net < 0:
            st = c5.setdefault(bot, {})
            st.setdefault("since", now)
            got = c5_lift(e, bot, st["since"])
            if got:                                  # условие выполнено — снимаем, дальше бота судят с чистого листа
                c5[bot] = {"lift": now, "why": got}
                ev = getattr(e, "events", None)
                if isinstance(ev, list):
                    ev.append(f"⚖️ С-5 снят с «{bot}» по условию: {got}. Дальше судим только сделки с этой минуты.")
                n = 0
        elif c5.get(bot, {}).get("since"):
            c5.pop(bot, None)                        # запрет ушёл сам (режим, окно) — отметку начала стираем
        if n >= EXP_MIN_N and net < 0:
            return "С-5", (f"ожидание отрицательное{f' в режиме «{key}»' if rn >= EXP_MIN_N else ''}: "
                           f"за {EXP_DAYS:g} дн. {n} закрытий дали {net:+,.0f}$ после комиссий "
                           f"(средний плюс {aw:+,.2f}$, средний минус {al:+,.2f}$) — мелкие тейки не покрывают стопы, "
                           "новых входов нет, пока свежие сделки или тень бота не покажут плюс (≥"
                           f"{C5_LIFT_N}) или минус не уйдёт из окна")
    if is_neutral(bot) or fam in CONTROL:
        return None
    from . import toolkit
    if toolkit.against(bot):      # 03.12: учебный кошелёк — «против рынка» и нейтральные по паспорту (toolkit.CATALOG):
        return None               # Т-2 не пускал «лонг после капитуляции» ни разу (вызов №319), фильтры рынка мозг уже снял
    bars = (getattr(e, "hist", None) or {}).get(coin) or []
    cs = side_of(bars)
    run = run_atr(bars)
    # Т-2: не против тренда монеты (и не ловить нож); боты возврата к среднему — не против сильного тренда
    if not _off("Т-2") and against_trend(fam, cs, run, sign):
        return "Т-2", (f"против тренда монеты: {coin} {'растёт' if cs > 0 else 'падает'} (выше/ниже средней 72 ч и цены "
                       f"сутки назад), а заявка — {word}{' (добор)' if adding else ''}")
    # С-1: трендовый бот — только по тренду (нет истории — мозг не знает тренда и не запрещает)
    if not _off("С-1") and fam in TREND_FAMILY and not adding and cs != sign and len(bars) > max(MA_H, BACK_H):
        return "С-1", f"трендовый бот без тренда: у {coin} нет тренда по 72 ч — трендовому боту входить не во что"
    return None


def brief() -> str:
    """Короткий свод для мозга, отдела обучения и ИИ-помощника."""
    lines = ["Свод законов трейдинга (docs/CODEX_RU.md): азбука — жёстко, спорное — тень."]
    for lid, cat, text, kind, where in LAWS:
        lines.append(f"{lid} [{cat}, {kind}] {text} — {where}")
    return "\n".join(lines)
