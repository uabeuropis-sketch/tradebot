"""Контролёр («мозг»): каждая новая сделка бота проходит через него ДО исполнения.

Бот присылает заявку: бот, монета, направление, размер, цена и обоснование (почему он входит).
Мозг за доли миллисекунды проверяет правила и отвечает: одобрить, урезать размер или отклонить.
Каждое решение с причиной пишется в state/crypto/decisions.csv и видно в Telegram (/brain).

Выходы из позиций (тейк, стоп, закрытие) мозг НЕ блокирует никогда: запрет выхода опаснее любой ошибки.
Он только записывает их и проверяет цену.

Надзор: если бот ведёт себя странно (цена заявки вне рынка, слишком частые заявки, заявки на паузе),
мозг считает это «аномалией». 3 аномалии за час → бот на автопаузу и тревога в Telegram.
"""
from __future__ import annotations

import os

import csv
from collections import Counter, deque
from datetime import datetime, timezone

from . import fastmode   # 04.12 боевой режим демо: мягкие отказы → учебная ставка

# заявок на открытие в час на бота, выше считаем сбоем (грид в обвал делает много покупок)
MAX_OPENS_PER_HOUR = {"grid": 40, "ladder": 20, "dca": 20, "breakout": 8, "trend": 8}
MIN_ORDER_USD = 5.0
# Р-2: общий лимит позиции по одной монете на всех ботах, доля счёта на каждый 1x плеча. Было 0.60 (при 4x = 2.4 счёта).
COIN_CAP = float(os.getenv("BRAIN_COIN_CAP", "0.60"))
NET_CAP = float(os.getenv("BRAIN_NET_CAP", "1.00"))     # перекос всех ботов в одну сторону, доля счёта на 1x плеча
# Фильтр комиссий (v1.8): ожидаемое движение сделки должно быть хотя бы в FEE_EDGE_MULT раз больше
# полной стоимости входа и выхода (комиссии + проскальзывание; выход считаем по рынку, с запасом).
# 04.12 общая модель (docs/MODEL_RU.md): FEE_EDGE_MULT из настроек; у копии арены своё — атрибут бота fee_edge
FEE_EDGE_MULT = float(os.getenv("FEE_EDGE_MULT", "3.0") or 3.0)
# 01.12 решение Станислава: входы против направления BTC не пускаем никому (MARKET_SIDE_GUARD=off выключает)
def _gate(e, bot: str, why: str, soft: list, coin: str = "", q: float = 0.0, price: float = 0.0):
    """Ворота живого свода (rulebook.py): тени доказали, что правило режет здоровые сделки, — учебная ставка вместо
    отказа (fastmode, только демо); ворота HALF (правило 8) — размер ×0,5 и тень полного размера в virtual.csv
    (с той же причиной: по ней свод сам вернёт ворота в жёсткие, если тени в минусе); иначе — отказ, как раньше.
    Законы риска сюда не приходят."""
    from . import rulebook
    m = rulebook.mode(e, why)
    if m == "soft":
        return fastmode.soften(e, bot, "свод: ворота", why + " (тени ворот в плюсе — учебная ставка)", soft)
    if m == "half":
        r_ = fastmode.half(e, bot, why, soft)
        if r_ is None and coin and q and price and getattr(e, "persist", False):
            vb = getattr(e, "virtual", None)
            if vb is not None:
                try:
                    from .tradedb import _atr_pct
                    vb.add(int(e.now or 0), bot, coin, q, price, why,
                           lambda: _atr_pct(list(e.hist.get(coin, []))[-30:], int(e.now or 0)))
                except Exception as ex:  # noqa: BLE001 — тень не мешает входу
                    print(f"virtual add (half) failed: {ex}", flush=True)
        return r_
    return 0.0, "отклонено", why


def _series_culprit(e, bot: str):
    """Виновный слой серии убытков бота по разборам inquest (05.12, Станислав). Нет каталога/разборов — None."""
    sd = getattr(getattr(e, "cfg", None), "state_dir", None)
    if not sd or not getattr(e, "persist", False):
        return None
    try:
        from . import inquest
        n = int(os.getenv("OVERSIGHT_COOLDOWN_STREAK", "5"))
        return inquest.series_culprit(sd / "tradedb", bot, max(n, (getattr(e, "loss_run", None) or {}).get(bot, 0)))
    except Exception:  # noqa: BLE001 — разбор не мешает торговле
        return None


def _series_skip(e, bot: str, c, what: str, coin: str = "", q: float = 0.0) -> bool:
    """True — серия не вина стратегии: размер бота не режем, вопрос к виновному слою (отмечается в series_owner
    движка для размышлений мозга и надзора). Обрыв в стратегии или разборов мало — False (правило 8: ×0,5 + тень).
    05.12 цикл исправления (remedy.py): правка корня влита — серия обнулена, полный размер (шаг 6); спорный случай —
    довод лучших кошельков и «вход не похож на проигравшие» — в _situation_pass (серию не обнуляют)."""
    from . import inquest, remedy
    if remedy.on() and getattr(e, "persist", False):
        n = max(int(os.getenv("OVERSIGHT_COOLDOWN_STREAK", "5")), (getattr(e, "loss_run", None) or {}).get(bot, 0))
        losses = remedy._losses(e, bot, n)
        since = remedy._ts(losses[0].get("close_utc", "")) if losses else 0.0   # начало серии; не знаем — не сбрасываем
        if since and remedy.fix_reset(e, bot, since):
            return True
    if not inquest.series_not_bot(c):
        return False
    so = e.__dict__.setdefault("series_owner", {})
    if (so.get(bot) or {}).get("break") != c["break"]:
        print(f"серия {bot} ({what}): обрыв «{c['break']}» у {c['dept'] or '—'} в {c['share']:.0%} из {c['rows']} "
              f"разборов — бота не режу, вопрос к слою", flush=True)
    so[bot] = {**c, "t": int(e.now or 0), "what": what}
    return True


def _situation_pass(e, bot: str, c, coin: str, q: float) -> bool:
    """Цикл исправления, шаги 3 и 5 (remedy.py): True — этот вход полным размером, хотя серия бота идёт. Серию не
    обнуляет: следующий вход, похожий на проигравшие, снова получит ×0,5 + тень."""
    from . import inquest, remedy
    if not (remedy.on() and getattr(e, "persist", False) and coin and q):
        return False
    n = max(int(os.getenv("OVERSIGHT_COOLDOWN_STREAK", "5")), (getattr(e, "loss_run", None) or {}).get(bot, 0))
    losses = remedy._losses(e, bot, n)
    sd = getattr(getattr(e, "cfg", None), "state_dir", None)
    if c is None and len(losses) >= inquest.SERIES_MIN_ROWS and sd and remedy.wallets_vote(sd, coin, q) > 0:
        return True                          # спорно, а лучшие кошельки на нашей стороне — не режем, решит тень
    if c is not None and c.get("break") == "стратегия" and not remedy.situation_hit(losses, coin, q):
        return True                          # вина стратегии, но вход не похож на проигравшие — полный размер
    return False


def _is_neutral_book(bot: str) -> bool:
    from .codex import is_neutral
    return is_neutral(bot)


MARKET_NEUTRAL = ("pairs", "hedge", "relval", "carry", "basis")   # 03.12 А-3: relval/carry/basis — тоже нейтральные книги


def _neutral(bot: str) -> bool:
    from .codex import is_neutral          # 04.12: одна проверка нейтральности на весь код (strong_weak, alts_btc, sch_*)
    return is_neutral(bot)
MARKET_SIDE_MIN_BETA = float(os.getenv("MARKET_SIDE_MIN_BETA", "0.3"))
ADD_AGAINST_ATR = float(os.getenv("ADD_AGAINST_ATR", "2"))   # добор против хода ≥2 ATR за сутки не пускаем (арена 29.11–01.12: такие доборы −$17 на позицию, до 2 ATR +$5)


def side_skew_why(e, bot: str, q: float) -> str:
    """05.12 диверсификация (Станислав: «один тренд провалился — весь день провалился; где независимые корзины?»).
    Как у мультистратов (Millennium, Citadel, Balyasny: лимит перекоса книги, чистая экспозиция у нуля): если одна
    сторона книги основного уже держит больше SIDE_SKEW_MAX (60%) риска до стопов, новый вход В ТУ ЖЕ сторону — размером
    ×SIDE_SKEW_SIZE (0,5). Вход в противоположную сторону, нейтральные книги и хедж не режутся — свободный риск уходит
    туда. Это фильтр размера, не запрет (правило 8). Только основной; 0 — выключить."""
    if not q or hasattr(e, "arena_names") or _neutral(bot) or bot == "hedge":
        return ""
    mx = _f_env("SIDE_SKEW_MAX", 0.6)
    if mx <= 0 or mx >= 1:
        return ""
    try:
        # 05.12 Станислав: «лимиты динамические — на обвале BTC максимально забираем прибыль с падения». Сильный рынок
        # (factor.strong) в сторону заявки — перекос допускается до SIDE_SKEW_MAX_STRONG (80%); дальше — всё равно ×0,5,
        # чтобы книга не стала одной ставкой.
        from . import factor
        if factor.strong(e) == (1 if q > 0 else -1):
            mx = max(mx, min(0.95, _f_env("SIDE_SKEW_MAX_STRONG", 0.8)))
    except Exception:  # noqa: BLE001
        pass
    try:
        from .pilot import open_risk
        sl = e.account.sleeves
        lo = sum(open_risk(e, b, 1) for b in sl)
        sh = sum(open_risk(e, b, -1) for b in sl)
    except Exception:  # noqa: BLE001 — проверка не должна мешать торговле
        return ""
    tot = lo + sh
    if tot <= 0 or tot < _f_env("SIDE_SKEW_MIN_RISK", 0.005) * (e.account.equity(e.prices or {}) or 0):
        return ""
    same = lo if q > 0 else sh
    if same / tot <= mx:
        return ""
    return (f"перекос книги: {'лонги' if q > 0 else 'шорты'} держат {same / tot:.0%} риска до стопов (> {mx:.0%}) — "
            f"вход в ту же сторону ×{_f_env('SIDE_SKEW_SIZE', 0.5):g}, противоположная сторона и пары без урезания")


def _leg_lift() -> bool:
    """05.12 загрузка: поднимать ногу нейтральной пары до NEUTRAL_MIN_LEG, если места хватает (NEUTRAL_LEG_LIFT)."""
    return os.getenv("NEUTRAL_LEG_LIFT", "on").lower() not in ("off", "no", "0")


def _f_env(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, str(default)))
    except ValueError:
        return default


def _on_env(key: str, default: str = "on") -> bool:
    return os.getenv(key, default).lower() not in ("off", "no", "0", "false")


T3_BLOCK_FAMILY = ("trend", "breakout", "pyramid", "fastbo")


def t3_block_why(e, bot: str, coin: str, q: float) -> str:
    """03.12 разбор минуса ядра (А-6): тренд и пробой открыли 5 шортов в 12:00 UTC после обвала BTC −11%, когда монеты
    уже прошли 6–7,5 часовых диапазона за сутки в сторону входа, а база трейдера с 10:00 видела «капитуляцию»
    («новых шортов на дне нет»). Т-3 только резал размер вдвое — отскок +5…7% забрал −$99 за 3 часа.
    CODEX_T3_BLOCK=N: следующий за трендом вход после хода ≥ N диапазонов за сутки в его сторону — отказ, не половина
    (как «не догонять» у черепах и CTA с входом на откате). 0 — выключено (по умолчанию). Выходы не трогает."""
    try:
        lim = float(os.getenv("CODEX_T3_BLOCK", "0") or 0)
    except ValueError:
        return ""
    if lim <= 0 or not q:
        return ""
    fam = (getattr(e, "desk_base", {}).get(bot) or getattr(e, "bot_base", {}).get(bot, bot)).split("·")[0]
    extra = {x.strip() for x in os.getenv("CODEX_T3_EXTRA", "").split(",") if x.strip()}   # 04.12: «cta» — карточкой
    if fam.split("_")[0] not in set(T3_BLOCK_FAMILY) | extra:
        return ""
    from . import codex
    run = codex.run_atr(list((getattr(e, "hist", None) or {}).get(coin) or []))
    if run is None or run * (1 if q > 0 else -1) < lim:
        return ""
    if t3_is_add(e, bot, coin, q):
        return ""          # доливка в прибыльную позицию — не «догонялка»: мягкий Т-3 режет её вдвое, не запрещает
    return (f"Т-3 жёсткий: {coin} уже прошла {abs(run):.1f} диапазона за сутки в сторону входа "
            f"(порог {lim:g}) — не догоняем, ждём отката")


def t3_is_add(e, bot: str, coin: str, q: float) -> bool:
    """05.12 (аудитор, правило 05:04 NY «судить по рынку»): жёсткий Т-3 писался под НОВЫЙ шорт на дне после обвала
    (03.12, −$99 на отскоке). Доливка — другой случай: у бота уже есть позиция в ту же сторону и она в плюсе, стоп всей
    позиции подтянут (тренд, PR 565), отскок закрывает её около безубытка. Как у черепах и CTA (пирамида на +0,5…1 N):
    доливки по ходу — основа прибыли тренда. 05.12 Т-3 жёсткий отказал доливкам ETH/BNB на $700+ при обвале −17%.
    Не трогает новый вход. CODEX_T3_ADDS=block — вернуть старое."""
    if os.getenv("CODEX_T3_ADDS", "half").lower() == "block" or not q:
        return False
    try:
        pos = e.account.sleeves[bot].pos(coin)
        px = float((getattr(e, "prices", None) or {}).get(coin) or 0.0)
    except Exception:  # noqa: BLE001
        return False
    if not pos or not pos.qty or pos.qty * q <= 0 or px <= 0 or not pos.avg:
        return False
    return (px - pos.avg) * (1 if q > 0 else -1) > 0


def stretch_why(e, bot: str, coin: str, q: float) -> str:
    """04.12 (разбор поздних шортов 01–03.12): тренд, CTA и пробой входили в шорт, когда цена уже ушла от средней за
    сутки на 2,6–4,7 часовых диапазона вниз, — и их выбивало отскоком к средней (≈−3…−5% цены на сделку). Как у CTA с
    входом на откате (Man AHL, «черепахи» с фильтром удалённости): вход по тренду, только пока цена не дальше
    CODEX_STRETCH_ATR диапазонов от средней за 24 ч в сторону сделки; дальше — ждём возврата к средней.
    0 — выключено (по умолчанию). Выходы не трогает."""
    try:
        lim = float(os.getenv("CODEX_STRETCH_ATR", "0") or 0)
    except ValueError:
        return ""
    if lim <= 0 or not q:
        return ""
    fam = (getattr(e, "desk_base", {}).get(bot) or getattr(e, "bot_base", {}).get(bot, bot)).split("·")[0]
    fams = {x.strip() for x in os.getenv("CODEX_STRETCH_FAMILY", "trend,cta").split(",") if x.strip()}
    if fam.split("_")[0] not in fams:     # пробой по устройству входит на краю — на истории фильтр ему вредит
        return ""
    bars = list((getattr(e, "hist", None) or {}).get(coin) or [])
    if len(bars) < 26:
        return ""
    tr = [max(b.high - b.low, abs(b.high - a.close), abs(b.low - a.close)) for a, b in zip(bars[-15:-1], bars[-14:])]
    atr = sum(tr) / len(tr)
    if atr <= 0:
        return ""
    ma = sum(b.close for b in bars[-24:]) / 24
    ext = (bars[-1].close - ma) / atr * (1 if q > 0 else -1)
    if ext < lim:
        return ""
    return (f"далеко от средней: {coin} уже на {ext:.1f} диапазона от средней за сутки в сторону входа "
            f"(порог {lim:g}) — вход по тренду только на откате")


STARVE_H, STARVE_MIN, STARVE_SHARE = 6, 20, 0.8    # 01.12 чекап: тревога «капитал простаивает»
REFUSE_LOG_S = int(os.getenv("BRAIN_REFUSE_LOG_S", "1800"))   # 02.12: одинаковый отказ в decisions.csv не чаще раза в 30 мин

class Brain:
    def __init__(self, eng):
        self.eng = eng
        self.recent: deque = deque(maxlen=200)                 # последние решения для /brain
        self.opens: dict[str, deque] = {}                      # время одобренных открытий по ботам
        self.anomalies: dict[str, deque] = {}
        self.day = Counter()                                   # счётчики решений за день
        self.day_reasons = Counter()
        self.last_alert = {}
        self.conflict_logged: dict = {}                        # (бот, монета, сторона) -> когда записали отказ «конфликт»
        self.last_decision: dict = {}                          # (бот, монета) -> номер решения и обоснование (advisor.explain)
        self._debate_logged: dict = {}                         # (бот, монета, сторона) -> когда записали спор в debate.csv

    # ---------- лимиты (зависят от текущего плеча) ----------
    def limits(self, eq: float) -> dict:
        from . import riskdial as _rd
        m = self.eng.mult
        return {
            "order": 0.10 * m * eq,          # одна сделка не больше 10% счёта на каждый 1x плеча
            "gross": _rd.gross_cap_usd(self.eng, eq),   # все позиции вместе (владелец — riskdial, было 1,25 × плечо)
            "coin": COIN_CAP * m * eq,       # все боты по одной монете (Р-2, проверка 29.11)
            "net": NET_CAP * m * eq,         # перекос в одну сторону (лонг минус шорт)
            "day_loss": 0.04 * self.eng.lev_target,   # 4x → новые входы стоп при −16% за день
        }

    # ---------- главная проверка ----------
    def review(self, bot: str, coin: str, qty: float, price: float, maker: bool, reason: str) -> float:
        """Вызывается бумажным счётом перед исполнением. Возвращает одобренное количество (0 = отказ)."""
        e = self.eng
        acc = e.account
        p = acc.sleeves[bot].pos(coin)
        reducing = p.qty != 0 and (p.qty > 0) != (qty > 0)
        close_part = (1 if qty > 0 else -1) * min(abs(qty), abs(p.qty)) if reducing else 0.0
        open_part = qty - close_part
        bad_px = self._price_bad(coin, price)
        if close_part:
            if bad_px:
                self._anomaly(bot, f"выход по цене {price:.6g} вне свечи")
            self._log(bot, coin, close_part, price, close_part, "выход", "выходы всегда разрешены", reason)
        if abs(open_part) < 1e-12:
            return qty
        self._cuts, self._cut_notes = [], []     # 02.12: какие урезания хотели сработать (для сверки с итогом)
        self._hard_q = None
        from . import rights
        if rights.enabled() and p.qty * open_part >= 0:
            # 04.12 право мозга «boost»: размер нового входа ×1…×1,5; дальше режут все лимиты как обычно
            open_part *= rights.boost_for(e, bot)
        # 04.12 единая модель: лот сетки в шоке (regime_book.shock_lot) — теперь край в общем списке лимитов
        # (_check_open), а не множитель до проверки: раньше он перемножался со стоп-краном и просадкой (×0,5 × ×0,5).
        self._conv = (1.0, "")
        try:                                     # 04.12 слой 2 динамичных лимитов (riskdial.py): размер от уверенности
            from . import riskdial
            cm, cwhy = riskdial.conviction(e, bot, coin, 1 if open_part > 0 else -1)
            self._conv = (cm, cwhy)
            if cm > 1 and p.qty * open_part >= 0:
                k0 = rights.boost_for(e, bot) if rights.enabled() else 1.0
                open_part *= max(1.0, min(cm, 2.0 / max(k0, 1.0)))   # вместе с правом boost — не больше ×2
                riskdial.note(e, bot, coin, "уверенность", cwhy)
                riskdial.mark_up(e, bot, coin)
        except Exception as ex:  # noqa: BLE001 — слой не должен ломать проверку
            print(f"riskdial conviction error: {type(ex).__name__}: {ex}", flush=True)
        approved, verdict, why = self._check_open(bot, coin, open_part, price, bad_px, maker)
        approved, verdict, why = self._directed(bot, coin, approved, verdict, why, p.qty != 0)
        approved, verdict, why = self._learned(bot, coin, approved, verdict, why)
        approved, verdict, why = self._advised(bot, coin, open_part, price, approved, verdict, why)
        approved, why = self._cut_floor(approved, verdict, why)
        if approved:
            # 04.12 пессимист (pessimist.py): встречная проверка каждого входа — режет размер или пропускает один вход
            try:
                from . import pessimist
                q2, pw = pessimist.check(e, self, bot, coin, approved, price, p)
                if pw:
                    # 04.12 единая модель: пессимист — советник, он меняет размер, но не ниже пола CUT_FLOOR от
                    # разрешённого законами (урезания не перемножаются; советник не отказывает — owners.py)
                    hq = getattr(self, "_hard_q", None)
                    fl = float(os.getenv("CUT_FLOOR", "0.5"))
                    if hq and fl > 0 and (hq > 0) == (approved > 0) and abs(q2) < fl * abs(hq):
                        q2 = min(abs(approved), fl * abs(hq)) * (1 if approved > 0 else -1)
                        pw += f"; урезания не перемножаются: итог ×{fl:g} от разрешённого лимитами"
                    approved, verdict = q2, ("урезано" if q2 else "отклонено")
                    why = (why + "; " if why else "") + pw
            except Exception as ex:  # noqa: BLE001
                print(f"pessimist error: {type(ex).__name__}: {ex}", flush=True)
        self._log(bot, coin, open_part, price, approved, verdict, why, reason)
        if approved:
            self.opens.setdefault(bot, deque()).append(e.now)
            if p.qty == 0 and hasattr(e, "arena_names") and self._crowd_fam(bot):  # Р-20: кто из копий арены вошёл в монету и сторону за час
                self.__dict__.setdefault("crowd_log", {}).setdefault((coin, 1 if approved > 0 else -1), {})[bot] = e.now or 0
            pl = getattr(e, "pilot", None)
            if pl is not None and p.qty == 0:            # новая позиция — план сделки (pilot.py)
                try:
                    from .pilot import critic
                    sign = 1 if approved > 0 else -1
                    did = (self.last_decision.get((bot, coin)) or {}).get("id") or f"план-{bot}-{coin}-{int(e.now or 0)}"
                    pl.open(e, did, bot, coin, sign, price, reason,
                            critic(e, coin, sign, price, getattr(self, "_last_votes", None)),
                            (self.last_decision.get((bot, coin)) or {}).get("decide"))
                except Exception as ex:  # noqa: BLE001
                    print(f"plan error: {type(ex).__name__}: {ex}", flush=True)
            fan = getattr(e, "fan", None)
            if fan is not None and p.qty == 0:           # новая позиция — веер вариантов на живых ценах (fan.py)
                try:
                    fan.start(e, bot, coin, 1 if approved > 0 else -1, price)
                except Exception as ex:  # noqa: BLE001
                    print(f"fan error: {type(ex).__name__}: {ex}", flush=True)
        return close_part + approved

    def _cut_floor(self, approved, verdict, why):
        """04.12 (ветка «Упростить и ускорить»): мягкие урезания не перемножаются. Раньше Р-17 ×0,5, ученик ×0,5,
        директива ×0,5 и решение мозга ×0,5 шли цепочкой — 45 из 163 урезаний с 02.12 кончились на ×0,25 и меньше.
        Как у фондов — один множитель риска на сделку: работает самое сильное урезание, но не меньше CUT_FLOOR (0,5)
        от размера, который пропустили жёсткие лимиты (риск, размер сделки, монета, перекос, стоп-кран). Отказы
        (законы, против рынка, дневной стоп) пол не трогает: там размер 0."""
        hq = getattr(self, "_hard_q", None)
        floor = float(os.getenv("CUT_FLOOR", "0.5"))
        if not approved or verdict != "урезано" or not hq or floor <= 0 or (approved > 0) != (hq > 0):
            return approved, why
        if abs(approved) >= floor * abs(hq) - 1e-12:
            return approved, why
        new = floor * hq
        return new, why + f"; урезания не перемножаются: итог ×{floor:g} от разрешённого лимитами"

    def _directed(self, bot, coin, q, verdict, why, adding: bool):
        """Директивы Центра (directives.py): мозг читает их перед каждым решением; только урезают или отказывают.
        03.12: при MAIN_HARD_ONLY директивы ИИ-мозга на основном — совет: пишутся в обоснование, вход не меняют."""
        self._dir_notes = []
        if not q:
            return q, verdict, why
        try:
            from . import directives
            q2, notes, refuse = directives.get(self.eng).apply(self.eng.now or 0, bot, coin, q, adding,
                                                               advise_ai=getattr(self.eng, "hard_only", False),
                                                               regime=directives.regime_of(self.eng))
        except Exception as ex:  # noqa: BLE001 — директивы не должны мешать торговле
            print(f"directives error: {type(ex).__name__}: {ex}", flush=True)
            return q, verdict, why
        self._dir_notes = notes
        if refuse:
            from . import fastmode as _fm, rulebook
            if rulebook.mode(self.eng, refuse) == "soft" and _fm.applies(self.eng, bot):
                # живой свод: тени директив в плюсе (04.12: +1,7% в среднем, 69% в плюс) — учебная ставка, а не отказ
                return q * _fm.size(), "урезано", f"{refuse} — тени директив в плюсе: учебная ставка ×{_fm.size():g}"
            return 0.0, "отклонено", refuse
        if q2 != q:
            return q2, "урезано", "директива Центра: размер вдвое" + (f"; {why}" if verdict == "урезано" else "")
        return q, verdict, why

    def _decide(self, bot, coin, q, price, approved, verdict, why, learn, risk, vs, may_act):
        """Мозг взвешивает доклады отделов по этой сделке и выбирает вариант (decide.py). Только урезать/отказать."""
        from . import decide as dc
        e = self.eng
        side = "лонг" if q > 0 else "шорт"
        eff = {}
        try:
            if hasattr(e, "effbook_get"):
                base = (getattr(e, "desk_base", {}).get(bot) or getattr(e, "bot_base", {}).get(bot, bot)).split("·")[0]
                b = e.effbook_get()
                eff = dict(b.stats(b.rows(base, side)), hint=b.hint(base, side))
        except Exception:  # noqa: BLE001
            eff = {}
        laws, cap, tstop = [], "", ""
        try:                                   # спорные законы свода (codex.py) — доводом в рассуждении, не запретом
            from . import codex
            bars = list(e.hist.get(coin) or [])
            sign = 1 if q > 0 else -1
            fam = (getattr(e, "desk_base", {}).get(bot) or getattr(e, "bot_base", {}).get(bot, bot)).split("·")[0]
            run = codex.run_atr(bars)
            t3_skip = {x.strip() for x in os.getenv("CODEX_T3_SKIP", "").split(",") if x.strip()}   # Р-18 (03.12): двойник
            if run is not None and run * sign >= codex.STRONG_ATR and fam not in t3_skip:
                cap = f"Т-3 не догонять: {coin} уже прошла {abs(run):.1f} диапазона за сутки в сторону входа"
                laws.append(("закон Т-3", -1, cap + " — размер вдвое"))
            cs = codex.side_of(bars)
            if fam.startswith(codex.MEAN_REV) and cs and cs != sign and not codex.against_trend(fam, cs, run, sign):
                laws.append(("закон Т-2", -1, f"осторожно: слабый тренд {coin} против заявки (сильный был бы запретом)"))
            b = e.effbook_get() if hasattr(e, "effbook_get") else None
            h = b.hold(fam) if b is not None else None
            if h:
                tstop = (f"бот обычно доходит до результата за ~{h:.0f} ч; не пошла за {2 * h:.0f} ч — выходить, "
                         "время тоже стоп")
        except Exception as ex:  # noqa: BLE001
            print(f"codex voice error: {type(ex).__name__}: {ex}", flush=True)
        try:                                   # 01.12 учебник трейдера: главы под эту сделку — голосами в решении
            from . import textbook
            laws += textbook.consult(e, bot, coin, q, price)
        except Exception as ex:  # noqa: BLE001 — справка не должна мешать торговле
            print(f"textbook error: {type(ex).__name__}: {ex}", flush=True)
        try:                                   # 01.12 досье своей стратегии: главное правило и признаки поломки по живым сделкам
            from ..desk import dossier
            base = (getattr(e, "desk_base", {}).get(bot) or getattr(e, "bot_base", {}).get(bot, bot))
            sl = e.account.sleeves.get(bot) if hasattr(e, "account") else None
            dv = dossier.vote(base, (sl.wins + sl.losses) if sl else 0, sl.wins if sl else 0,
                              (sl.realized - sl.fees - sl.funding) if sl else 0.0)
            if dv:
                laws.append(dv)
        except Exception as ex:  # noqa: BLE001 — справка не должна мешать торговле
            print(f"dossier error: {type(ex).__name__}: {ex}", flush=True)
        from .pilot import atr_of
        self._last_laws = list(laws)            # 04.12: законы и главы учебника тоже сдают экзамен вкладом (advisor.score_money)
        d = dc.decide({"laws": laws, "cap_half": cap, "time_stop": tstop,"bot": bot, "coin": coin, "side": side, "price": price, "atr": atr_of(e, coin),
                       "usd": abs(approved or q) * price, "votes": vs, "learn": learn, "risk": risk or {}, "eff": eff,
                       "directives": getattr(self, "_dir_notes", []),
                       "trust": getattr(getattr(self, "advisor", None), "trust", None), "may_act": may_act})
        miss = dc.quality(d["text"])
        if approved and not may_act and getattr(e, "hard_only", False) and (miss or d["mult"] < 1):
            d["text"] += ("\n   совет (не применён, MAIN_HARD_ONLY): "
                          + ("отказал бы — не обосновал: " + ", ".join(miss) if miss else f"урезал бы ×{d['mult']:g}"))
        if approved and may_act:
            if miss:
                return 0.0, "отклонено", "мозг не смог обосновать вход: " + ", ".join(miss), d
            if d["mult"] < 1 and self._cut_allowed("решение мозга", d["mult"]):
                approved *= d["mult"]
                prev = why if verdict == "урезано" else ""   # 03.12: прежнее урезание (Р-17, всплеск, календарь) не затираем
                verdict = "отклонено" if not approved else "урезано"
                why = f"решение мозга: «{d['choice']}» — " + d["text"].split("выбрал «", 1)[-1].split("\n")[0].split(": ", 1)[-1]
                if prev:
                    why += f"; ранее: {prev}"
        return approved, verdict, why, d

    def _cut_allowed(self, src: str, mult: float) -> bool:
        """02.12 (аудит): урезание применяется, только пока его урезанные сделки выигрывают реже обычных.
        Сделку запоминаем в любом случае — источник продолжает сдавать экзамен и сам вернётся, когда исправится."""
        cuts = getattr(self, "_cuts", None)
        if cuts is not None and src not in cuts:
            cuts.append(src)
        adv = getattr(self, "advisor", None)
        if adv is None:
            return True
        from .advisor import cut_useful
        ok, line = cut_useful(adv.trust, src)
        if not ok:
            notes = getattr(self, "_cut_notes", None)
            if notes is not None:
                notes.append(f"урезание «{src}» ×{mult:g} пропущено: {line}")
        return ok

    def _learned(self, bot, coin, q, verdict, why):
        """Правила «урезать», выученные на базе сделок и включённые советом (council.py), только арена.
        Только уменьшают размер (×0.5), никогда не увеличивают и не трогают выходы."""
        rules = dict(getattr(self.eng, "learn_rules", None) or {})
        for b_, cells in (getattr(self.eng, "fast_rules", None) or {}).items():   # быстрый цикл мозга (deputy.py), раз в час
            rules[b_] = set(rules.get(b_, set())) | cells
        if not q or not rules or bot not in rules:
            return q, verdict, why
        from .council import entry_buckets
        hit = [b for b in entry_buckets(self.eng, coin, q) if b in rules[bot]]
        if not hit:
            return q, verdict, why
        f, v = hit[0]
        if not self._cut_allowed("ученик", 0.5):
            return q, verdict, why
        return q * 0.5, "урезано", f"ученик: при «{f}: {v}» этот бот в убытке, размер ×0.5" + (
            f"; {why}" if verdict == "урезано" else "")

    def _advised(self, bot, coin, q, price, approved, verdict, why):
        """Справка мозгу (advisor.py, 01.12): отчёт Центра обучения (похожие сделки) и риск-офиса (ситуация, сценарии).
        Слушают её копии арены с learn_gate (*_kb, *_brain) и risk_gate (*_brain) и с 01.12 основной счёт
        (Engine.brain_gates, «дай мозгу все права»): только урезать или отказать, выходы не трогает."""
        e = self.eng
        bobj = next((b for b in getattr(e, "bots", []) if b.name == bot), None)
        lg, rg = getattr(bobj, "learn_gate", False), getattr(bobj, "risk_gate", False)
        if not (lg or rg or e.persist):
            return approved, verdict, why
        from .advisor import explain
        t = datetime.fromtimestamp(e.now or 0, timezone.utc)
        did = f"{'А' if hasattr(e, 'arena_names') else ''}М-{t:%d%m}-{t:%H%M}-{bot}-{coin}"
        try:
            if getattr(self, "advisor", None) is None:
                from .advisor import Advisor
                self.advisor = Advisor(e)
            adv = self.advisor
            sign = 1 if q > 0 else -1
            if not approved and e.persist and (e.now or 0) - adv.logged.get(
                    (bot, coin, "buy" if q > 0 else "sell", verdict), -1e18) < 3600:
                # 03.12 скорость: заявка уже отклонена, а справка может только урезать или отказать — решение не
                # изменится. Полный разбор (обучение, риск, спор отделов, учебник) по такой заявке уже записан в этот
                # час (досье и спор пишутся раз в час на бот × монету × сторону). Сетки повторяют отклонённую заявку
                # каждую минуту: на арене это 95% заявок и половина времени прохода свечи.
                return approved, verdict, why
            learn = adv.learning(bot, coin, sign)
            risk, applied = None, False
            if lg:
                approved, verdict, why, applied = adv.gate(learn, approved, verdict, why)
            if rg and approved:
                risk = adv.risk(bot, coin, sign, approved, price)
                approved, verdict, why, a2 = adv.risk_gate(risk, approved, verdict, why)
                applied = applied or a2
            if approved and risk is None and e.persist:       # прогоны на истории и экзамен — без лишних сценариев
                risk = adv.risk(bot, coin, sign, approved, price)
            full, short = explain(did, verdict, why, learn, risk, applied, lg)
            vs = []
            try:                                   # спор отделов (deputy.py): каждый со своим доводом, веса равные
                from . import deputy
                vs = deputy.votes(e, self, bot, coin, sign, learn, risk)
                self._last_votes = vs
                side, line = deputy.tally(vs)
                full += f". {line}: {deputy.votes_text(vs)}"
                short += f"\n      🗣 {line}"
                try:                               # 01.12: мозг сам выбирает вариант по докладам отделов (decide.py)
                    approved, verdict, why, dec = self._decide(bot, coin, q, price, approved, verdict, why, learn,
                                                                risk, vs, lg)
                    full += "\n" + dec["text"]
                    tx = dec["text"].splitlines()
                    short += "\n      🧠 " + "\n      ".join(x.strip() for x in tx if x.strip().startswith(
                        ("выбрал", "не «", "тезис", "директивы Центра: Ц")))
                    self._decision = dec
                    th = getattr(e, "thinker", None)
                    if th is not None and approved and e.persist:      # 02.12: ИИ обдумывает входы, а не только убытки
                        arena = hasattr(e, "arena_names")
                        big = dec["contested"] or abs(approved) * price >= 0.05 * e.account.equity(e.prices)
                        tgt = {"bot": bot, "coin": coin, "qty": approved}
                        sent = False
                        if big and not arena:
                            from .think import dossier
                            sent = th.ask("позиция: спорный вход", f"{did}:вход",
                                          "Мозг только что вошёл в сделку основного счёта. Проверь его решение как "
                                          "управляющий фонда: держать, урезать или закрыть, и почему.\n" + dec["text"]
                                          + "\n   досье:\n" + dossier(e, bot, coin),
                                          e.now or 0, {**tgt, "book": "основной"}, prio=1)
                        if not sent and (not arena or big):
                            th.note_entry("арена" if arena else "основной", did, dec["text"], tgt, e.now or 0)
                except Exception as ex:  # noqa: BLE001
                    print(f"decide error: {type(ex).__name__}: {ex}", flush=True)
                if e.persist and (e.now or 0) - self._debate_logged.get((bot, coin, sign), -1e18) >= 3600:
                    self._debate_logged[(bot, coin, sign)] = e.now or 0
                    deputy.log_debate(e.cfg.state_dir, did, bot, coin, sign, vs, verdict)
            except Exception as ex:  # noqa: BLE001 — спор не мешает торговле
                print(f"debate error: {type(ex).__name__}: {ex}", flush=True)
            av = []
            try:                                   # 03.12 (В-5): справка альтернативных данных — уровень «гипотеза»,
                from . import altdata              # в подсчёт голосов не входит, правоту считает журнал доверия
                sd = e.cfg.state_dir
                if not (sd / altdata.FILE).exists() and (sd.parent / altdata.FILE).exists():
                    sd = sd.parent                 # арена читает снимок основного
                alt = altdata.cached_load(sd)
                if alt:
                    av = altdata.advisory_votes(alt, coin, sign)
                    full += ". справка данных как у фондов (гипотеза, в счёт не идёт): " + altdata.advisory_text(av)
            except Exception as ex:  # noqa: BLE001 — справка не мешает торговле
                print(f"altdata advisory error: {type(ex).__name__}: {ex}", flush=True)
            self.last_decision[(bot, coin)] = {"id": did, "full": full, "short": short,
                                               "decide": (getattr(self, "_decision", None) or {}).get("text")}
            self._decision = None
            if getattr(self, "_cut_notes", None):
                full += ". " + "; ".join(self._cut_notes)
                self.last_decision[(bot, coin)]["full"] = full
            adv.note(did, verdict, learn, risk, vs, cuts=list(getattr(self, "_cuts", None) or []), advisory=av,
                     laws=list(getattr(self, "_last_laws", None) or []), why=why,
                     asked=abs(q) * price, approved=abs(approved or 0) * price)   # 04.12: честная мерка в $
            self._last_laws = None
            adv.record(bot, coin, q, price, approved, verdict, why, learn, applied, risk, did, full)
        except Exception as ex:  # noqa: BLE001 — справка не должна мешать торговле
            print(f"advisor error: {type(ex).__name__}: {ex}", flush=True)
        return approved, verdict, why

    def _btc_side(self, coin: str) -> tuple[int, str]:
        """Направление рынка по BTC (быстрый режим Engine.ADAPT_REG): +1 — BTC выше средней за 72 ч и выше, чем
        сутки назад; −1 — ниже обеих; 0 — боковик, тогда фильтр ничего не запрещает. Для монет с бетой к BTC
        ниже MARKET_SIDE_MIN_BETA (золото PAXG и т.п.) — 0: их направление не рынок."""
        if not _on_env("MARKET_SIDE_GUARD"):
            return 0, ""
        e = self.eng
        h = (getattr(e, "hist", None) or {}).get("BTC") or []
        ma_h, back = getattr(e, "ADAPT_REG", (72, 24))
        if len(h) <= max(ma_h, back):
            return 0, ""
        # 03.12 скорость: ответ зависит только от закрытых часовых свечей BTC и монеты — считаем раз в час на монету,
        # а не на каждую заявку (сетки арены шлют их сотнями в минуту)
        hc = (getattr(e, "hist", None) or {}).get(coin) or []
        key = (coin, len(h), h[-1].t, h[-1].close, hc[-1].t if hc else None, hc[-1].close if hc else None, len(hc),
               ma_h, back)
        memo = self.__dict__.setdefault("_btc_side_memo", {})
        if key in memo:
            return memo[key]
        if len(memo) > 2000:
            memo.clear()
        memo[key] = res = self._btc_side_calc(coin, h, ma_h, back)
        return res

    def _btc_side_calc(self, coin, h, ma_h, back) -> tuple[int, str]:
        e = self.eng
        px = h[-1].close
        ma = sum(b.close for b in h[-ma_h:]) / ma_h
        ago = h[-1 - back].close
        s = 1 if px > ma and px > ago else (-1 if px < ma and px < ago else 0)
        if not s:
            return 0, ""
        if coin != "BTC":
            from . import tradfi
            if tradfi.is_tradfi(coin):            # 04.12: золото, нефть, валюта, индексы — направление не рынок крипты
                return 0, ""
            try:
                from . import scenarios
                b = scenarios.beta(e, coin)
            except Exception:  # noqa: BLE001
                b = None
            if b is not None and b < MARKET_SIDE_MIN_BETA:
                return 0, ""
        why = (f"BTC {'растёт' if s > 0 else 'падает'} ({'выше' if s > 0 else 'ниже'} средней за {ma_h} ч и "
               f"{px / ago - 1:+.1%} за сутки)")
        return s, why

    def _range_exempt(self, bot: str) -> bool:
        """02.12 аудит торговли (Станислав: «счёт почти не торгует»): в боковике фильтр «BTC растёт/падает» (средняя
        72 ч + сутки назад) перещёлкивается внутри коридора и режет у сетки и лесенки ровно ту сторону, ради которой
        они стоят: покупку у нижнего края, когда BTC «падает», и шорт у верхнего, когда «растёт». Так делают
        маркетмейкеры и сеточные боты бирж: в коридоре — обе стороны, защита — края коридора и ширина рынка.
        Только копии с range_exempt (арена *_range), только когда отдел режима говорит «боковик» и BTC за сутки
        прошёл меньше RANGE_EXEMPT_MAX (3%). Фильтр ширины рынка (≥70%), законы, стопы и доборы — как у всех."""
        bobj = next((b for b in getattr(self.eng, "bots", []) if b.name == bot), None)
        if not getattr(bobj, "range_exempt", False) or getattr(bobj, "desk", None) != 0:
            return False
        h = (getattr(self.eng, "hist", None) or {}).get("BTC") or []
        if len(h) < 26:
            return False
        lim = float(os.getenv("RANGE_EXEMPT_MAX", "0.03"))
        if abs(h[-1].close / h[-25].close - 1) >= lim:
            return False
        return not self.range_break()[0]

    # ---------- 02.12 защита полной загрузки (Станислав: «разработай механизмы защиты заранее и научи мозг») ----------
    def range_break(self) -> tuple[int, str]:
        """Пробой коридора BTC: закрытие часа за краем коридора 7 дней (без последних 3 ч) с запасом RANGE_BREAK_PAD.
        −1 вниз, +1 вверх, 0 — внутри. В пробое сетка и лесенка теряют исключение из фильтра BTC: против пробоя не входят."""
        h = (getattr(self.eng, "hist", None) or {}).get("BTC") or []
        if len(h) < 171:
            return 0, ""
        w = h[-171:-3]
        hi, lo = max(b.high for b in w), min(b.low for b in w)
        pad = float(os.getenv("RANGE_BREAK_PAD", "0.003"))
        px = h[-1].close
        if px < lo * (1 - pad):
            return -1, f"BTC закрыл час ниже коридора 7 дней ${lo:,.0f}"
        if px > hi * (1 + pad):
            return 1, f"BTC закрыл час выше коридора 7 дней ${hi:,.0f}"
        return 0, ""

    def vol_spike(self) -> float:
        """Всплеск волатильности: ход последнего часа BTC к среднему ходу часа за сутки. ≥ VOL_SPIKE_X (3) — размер вдвое."""
        h = (getattr(self.eng, "hist", None) or {}).get("BTC") or []
        if len(h) < 26:
            return 0.0
        rng = [(b.high - b.low) / b.close for b in h[-25:-1] if b.close]
        avg = sum(rng) / len(rng) if rng else 0.0
        last = (h[-1].high - h[-1].low) / h[-1].close if h[-1].close else 0.0
        return last / avg if avg > 0 else 0.0

    def crowd_cap(self, bot: str, coin: str, q: float) -> str:
        """Р-20 (совещание 03.12): 15:18 UTC пять копий арены держали шорт ETH от ~$1 520, все получили золотой стоп
        на $1 595,5 — −$525 на одной ставке. На арене новая позиция в монете в одну сторону — не больше
        ARENA_CROWD_MAX (2) копий за ARENA_CROWD_H (1) ч; остальные ждут. Доборы своей позиции не считаются."""
        e = self.eng
        if not hasattr(e, "arena_names"):
            return ""
        lim = int(os.getenv("ARENA_CROWD_MAX", "2") or 0)
        if lim <= 0:
            return ""
        if not self._crowd_fam(bot):
            return ""
        side = 1 if q > 0 else -1
        p = e.account.sleeves[bot].pos(coin)
        if p.qty and (p.qty > 0) == (side > 0):
            return ""
        now = e.now or 0
        win = float(os.getenv("ARENA_CROWD_H", "1")) * 3600
        log = self.__dict__.setdefault("crowd_log", {}).setdefault((coin, side), {})
        for b, t in list(log.items()):
            if now - t >= win:
                del log[b]
        others = [b for b in log if b != bot]
        if len(others) >= lim:
            return (f"Р-20: в {coin} {'лонг' if side > 0 else 'шорт'} за час уже вошли {len(others)} копии арены "
                    f"({', '.join(sorted(others)[:3])}) — одна ставка не на всех")
        return ""

    def _crowd_fam(self, bot: str) -> bool:
        """Р-20 касается направленных ставок (тренд, пробой, импульс, медвежьи); сетки и лесенки по устройству входят
        во многие монеты сразу, а контроли (orig_*, v1_) — мерило, их не ограничиваем и не считаем."""
        from . import regime_book
        b = next((x for x in getattr(self.eng, "bots", []) if x.name == bot), None)
        fam = regime_book.family(b) if b is not None else ""
        fams = [f.strip() for f in os.getenv("ARENA_CROWD_FAMILIES", "trend,breakout,momentum,bear").split(",")]
        return fam in fams and not regime_book.is_control(bot, fam)

    def corr_room(self, bot: str, coin: str, q: float, price: float) -> tuple[float | None, str]:
        """Лимит связанных монет: монеты со связью с BTC ≥ 0.8 (карта разведки) на одной стороне вместе не больше
        CORR_CAP (60%) капитала основного — пробой коридора не должен бить по всему депозиту сразу.
        Возвращает (сколько долларов ещё можно добавить, причина) или (None, "") — лимит не касается заявки.
        05.12 (вызов №679): раньше заявка больше остатка отклонялась целиком — пробой 3 ч без входов при занятых
        $1,825 из $6,2 тыс. Как у фондов, лимит концентрации урезает размер до остатка, а не запрещает вход."""
        e = self.eng
        pool = {d["coin"]: d.get("corr", 0) for d in (getattr(e, "scout_pool", None) or [])}
        if hasattr(e, "arena_names") or pool.get(coin, 0) < 0.8:
            return None, ""
        p = e.prices or {}
        eq = e.account.equity(p) or 0.0
        if eq <= 0:
            return None, ""
        side = 1 if q > 0 else -1
        same = 0.0
        for sl in e.account.sleeves.values():
            for c, pos in sl.positions.items():
                if pos.qty and (pos.qty > 0) == (side > 0) and pool.get(c, 0) >= 0.8 and p.get(c):
                    same += abs(pos.qty) * p[c]
        cap = float(os.getenv("CORR_CAP", "0.6"))
        if same + abs(q) * price <= cap * eq:
            return None, ""
        return max(0.0, cap * eq - same), (
            f"лимит связанных монет: {'лонги' if side > 0 else 'шорты'} монет, идущих за BTC (связь ≥ 0.8), "
            f"уже ${same:,.0f} из {cap:.0%} капитала — остаток в эту монету, остальное в монеты со слабой связью")

    def corr_cap(self, bot: str, coin: str, q: float, price: float) -> str:
        """Совместимость: причина, если заявка целиком не помещается в лимит связанных монет."""
        return self.corr_room(bot, coin, q, price)[1]

    def _breadth(self) -> tuple[int, str]:
        """Ширина рынка (Engine.market_turn), не чаще раза в час на движок."""
        e = self.eng
        h = int(e.now or 0) // 3600
        c = getattr(self, "_breadth_cache", None)
        if not c or c[0] != h:
            try:
                c = (h, *e.market_turn())
            except Exception:  # noqa: BLE001 — нет данных: мозг ничего не запрещает, работают правила бота
                c = (h, 0, "")
            self._breadth_cache = c
        return c[1], c[2]

    def scen_guard(self) -> str | None:
        """Р-17 (Станислав 03.12): предохранитель риск-офиса на загрузку депозита. Худшие 5% сценариев портфеля
        на сутки хуже −2,5% счёта → новые входы основного вдвое; снимается, когда риск вернулся выше −2%
        (гистерезис, чтобы не дёргаться на границе). Позиции, стопы и выходы не трогает."""
        if os.getenv("SCEN_GUARD", "on").lower() in ("off", "no", "0"):
            return None
        ro = getattr(self.eng, "riskoffice", None)
        p = (((getattr(ro, "scen", None) or {}).get("основной") or {}).get("portfolio") or {})
        w = p.get("worst")
        if not p.get("n") or w is None:
            return None
        on_ = -float(os.getenv("SCEN_GUARD_ON", "0.025"))
        off_ = -float(os.getenv("SCEN_GUARD_OFF", "0.02"))
        was = getattr(self, "_scen_half", False)
        self._scen_half = w <= on_ or (was and w < off_)
        if not self._scen_half:
            return None
        return (f"риск-офис (Р-17): худшие 5% сценариев на сутки {w:+.2%} счёта хуже {on_:.1%} — новые входы вдвое, "
                f"пока риск не вернётся выше {off_:.0%}")

    def _check_open(self, bot, coin, q, price, bad_px, maker=False):
        e = self.eng
        acc = e.account
        usd = abs(q) * price
        if e.paused:
            self._anomaly(bot, "заявка на открытие во время паузы")
            return 0.0, "отклонено", f"портфель на паузе ({e.paused})"
        if bot in e.bot_paused:
            from . import pauses
            if not pauses.center_half(e, bot):
                self._anomaly(bot, "заявка на открытие, хотя бот на паузе")
                return 0.0, "отклонено", "бот на паузе"
            center_pause = True                  # 05.12 правило 8: пауза Центра на демо — ×0,5 + тень, не стоп
        else:
            center_pause = False
        from . import rights
        rg = rights.get(e) if rights.enabled() else None
        off = rg.active(e.now or 0, "bot_off", bot) if rg else None
        cd = getattr(e, "cooldown", None) or {}
        soft: list = []                        # 04.12 мягкие отказы, ставшие учебной ставкой (fastmode.py)
        if center_pause:
            r_ = _gate(e, bot, f"пауза Центра: {e.bot_paused[bot][7:80]}", soft, coin=coin, q=q, price=price)
            if r_:
                return r_
        if off:
            # 04.12 единая модель (правило №5 «советник не отказывает»; аудитор: П-69 держал sch_pairs_rev 12 ч по
            # таймеру): bot_off — совет ИИ-мозга. На демо (арена, кошелёк) — учебная ставка ×0,25: бот даёт свежие
            # закрытия, по ним право снимается условием (rights.tick). Ядро основного и живые деньги — отказ, как было.
            # 05.12 правило 8: ворота HALF — ×0,5 и тень полного размера на любом демо-счёте (ядро тоже), живые — отказ.
            r_ = _gate(e, bot, f"мозг выключил бота ({off['id']}): {off['why']}", soft, coin=coin, q=q, price=price)
            if r_ is not None:
                return r_
        _relax_pauses(e, bot, coin)
        culprit = _series_culprit(e, bot)   # 05.12: серия — сначала виновный слой, не наказание бота по умолчанию
        if (cd.get(bot, 0) > (e.now or 0) and not _series_skip(e, bot, culprit, "пауза после серии", coin, q)
                and not _situation_pass(e, bot, culprit, coin, q)):
            # право мозга (oversight.py, 01.12): пауза новых входов после серии убытков; не аномалия, бот исправен.
            # 04.12 боевой режим демо (fastmode.py): на арене и в учебном кошельке — учебная ставка ×0,25, не отказ
            r_ = _gate(e, bot, "пауза после серии убытков", soft, coin=coin, q=q, price=price)   # правило 8: ×0,5
            if r_:
                return r_
        # 01.12: серия убытков видна сразу при закрытии сделки (engine.loss_run), а не раз в 5 минут надзора —
        # на 5-м убытке новые входы перекрыты в ту же секунду; пауза надзора обнулит счётчик.
        lr = (getattr(e, "loss_run", None) or {}).get(bot, 0)
        lim = int(os.getenv("OVERSIGHT_COOLDOWN_STREAK", "5"))
        if lr >= lim and (getattr(e, "arena_names", None) is not None
                          or os.getenv("OVERSIGHT_COOLDOWN_MAIN", "on").lower() not in ("off", "no", "0")):
            # 04.12 (вызов №536): перекрытие держалось 3+ ч и дольше — паузу ставит надзор в мозг-процессе, а торговый
            # процесс после перезапуска поднимал серию из журнала заново (11) без паузы и без сброса. Перекрытие по
            # серии живёт не дольше паузы надзора (OVERSIGHT_COOLDOWN_H), потом серия считается заново.
            from .oversight import COOLDOWN_H
            st = self.__dict__.setdefault("streak_block", {})
            t0 = st.setdefault(bot, e.now or 0)
            if (e.now or 0) - t0 < COOLDOWN_H * 3600 and not _series_skip(e, bot, culprit, f"серия {lr}", coin, q):
                # 05.12 шаг 3/5 (remedy.py): вход не похож на проигравшие — полный размер, серия жива
                r_ = None if _situation_pass(e, bot, culprit, coin, q) else _gate(
                    e, bot, f"серия убытков: {lr} убытков подряд — вместо паузы размер ×0,5", soft,
                    coin=coin, q=q, price=price)                                    # правило 8
                if r_:
                    return r_
            else:
                st.pop(bot, None)
                e.loss_run[bot] = 0
        else:
            (self.__dict__.get("streak_block") or {}).pop(bot, None)
        if e.stale:
            return 0.0, "отклонено", "нет свежих цен"
        if getattr(e, "arena_names", None) is None and os.getenv("MAIN_TRADFI", "off").lower() in ("off", "no", "0"):
            # 05.12 11:00 NY (чекап, В5): CTA ядра открыла лонг USDJPY — демо Bybit отклонил заявку 110126 «нужно
            # подписать соглашение для этого контракта»: на бумаге позиция есть, на бирже нет, разрыв растёт. Класс:
            # инструмент, которого нет у биржи счёта. Пока соглашение TradFi не подписано — основной счёт новых
            # позиций по TradFi не открывает (арена — открывает); выходы не трогаем. MAIN_TRADFI=on — после подписи.
            from . import tradfi
            if tradfi.market_of(coin) != "crypto":
                return 0.0, "отклонено", (f"TradFi на основном счёте выключен (MAIN_TRADFI=off): Bybit демо требует "
                                          f"подписать соглашение для {coin} (ошибка 110126)")
        if e.blocked.get(coin, 0) > e.now:
            return 0.0, "отклонено", f"{coin} заблокирована после обвала"
        if bad_px:
            self._anomaly(bot, f"цена заявки {price:.6g} вне рынка")
            return 0.0, "отклонено", "цена заявки вне текущей свечи (похоже на ошибку)"
        sl_ = acc.sleeves.get(bot)
        if sl_ is None or sl_.equity(e.prices or {coin: price}) <= 0:
            from . import toolkit
            if toolkit.is_school(bot):
                # 04.12 (аудитор, строка №10 «нельзя поставить стоп ×21» у sch_grid_short): это не стоп и не шаг цены.
                # Распределитель кошелька дал рукаву 0 — мозг не выбрал его под рынок или кошелёк на паузе; рукав
                # доводит свои позиции и новых не открывает. Как у фондов-платформ: у капсулы без капитала нет
                # мандата на вход — причина «нет доли», а не «нельзя поставить стоп».
                g = toolkit.guard(e)
                return 0.0, "отклонено", (g or "учебный рукав без доли: мозг не выбрал его под этот рынок — "
                                               "новые входы ждут выбора, позиции доводятся своими стопами")
            # золотое правило (01.12): без стопа не входим; золотой стоп мозга считается от капитала бота
            return 0.0, "отклонено", "нельзя поставить стоп: у бота нет капитала — без стопа не входим"
        pl = getattr(e, "pilot", None)
        if pl is not None and pl.pause.get(f"{bot}|{coin}", 0) > (e.now or 0):
            return 0.0, "отклонено", "после золотого стопа монета у бота на паузе"
        edge = getattr(e.account, "cur_edge", None)
        if edge is not None:
            acc_ = e.account
            cost = (acc_.maker if maker else acc_.taker + acc_.slip) + acc_.taker + acc_.slip
            bo = next((x for x in getattr(e, "bots", None) or () if x.name == bot), None)
            k_edge = float(getattr(bo, "fee_edge", 0) or 0) or FEE_EDGE_MULT
            if edge < k_edge * cost:
                return 0.0, "отклонено", (f"комиссия съест прибыль: ждём движения {edge:.2%}, "
                                          f"а вход и выход стоят {cost:.2%}")
        from . import regime_book
        rb = regime_book.refuse(e, bot, coin, q)
        if rb and rg is not None and rg.active(e.now or 0, "bot_on", bot) and (
                rb.startswith("книга режимов:") or rb.startswith("план мозга:")):
            rb = ""                              # 04.12 право мозга «bot_on»: главный трейдер включил бота сам
        if rb:
            # 02.12 книга режимов (Станислав: «стратегия должна соответствовать состоянию рынка»): стратегия, которая
            # в этом режиме по устройству теряет (тренд в боковике, сетка в шоке), новых входов и доборов не делает.
            # 04.12 боевой режим демо: «семья не входит в этом режиме» — гипотеза книги, её проверяем учебной ставкой.
            # Сторона из плана мозга — тоже учебной ставкой (тени отказов 02–04.12: 52 отказа, 90% закрытых теней в плюс,
            # упущено ~$142; «против рынка» остаётся жёстким отдельно). Монеты плана, доля 0 у основного и
            # паспорт/предохранитель учебного кошелька — жёсткие.
            plan_side = rb.startswith("план мозга:") and " сейчас только " in rb
            # 05.12 контролёр №654 (правило 8): мандат стороны учебного рукава — гипотеза режима, а не закон:
            # ×0,5 и тень полного размера (rulebook.HALF «кошелёк: сторона»), минус теней ≥30 — жёстко само
            wallet_side = rb.startswith("учебный кошелёк:") and (" открывает только " in rb or " не для режима " in rb)
            # 05.12 09:55 NY (Станислав: «шок — тоже рынок, всё ради прибыли»; heartbeat: «sch_grid_short: учебный
            # кошелёк» ×538 — режим рукава): режим учебного рукава — тоже гипотеза, а не закон: ×0,5 с тенью
            if not (rb.startswith("книга режимов: рынок —") or plan_side or wallet_side):
                return 0.0, "отклонено", rb
            if wallet_side:
                r_ = _gate(e, bot, ("кошелёк: сторона — " if " открывает только " in rb else "кошелёк: режим — ")
                           + rb[len("учебный кошелёк:"):].strip(), soft,
                           coin=coin, q=q, price=price)
            elif plan_side and getattr(e, "arena_names", None) is None:
                # 05.12 один владелец — свод (rulebook.HALF): на основном план мозга по стороне режет прибыль
                # (аудитор: n=47, +0,72%, верен в 40%; опись: 51 тень, +0,47%) — ×0,5 + тень полного размера,
                # ≥30 теней после эпохи в минусе — жёстко само. На арене (896 теней, −2,65%) — учебная ставка, как было.
                r_ = _gate(e, bot, "план мозга: сторона — " + rb[len("план мозга:"):].strip(), soft,
                           coin=coin, q=q, price=price)
            else:
                r_ = fastmode.soften(e, bot, "план: сторона" if plan_side else "книга режимов", rb, soft)
            if r_:
                return r_
        from . import toolkit
        sch_free = toolkit.against(bot)   # 03.12 учебный кошелёк: нейтральные и «против рынка» — по своему паспорту
        mkt = getattr(e, "mkt", 0) if (getattr(e, "adapt", False) or getattr(e, "v2", False)) else 0
        neutral = _neutral(bot)
        from . import trendstrength          # 04.12 TREND_DECOUPLE: свой сильный тренд инструмента — свой рынок (как у CTA)
        own = trendstrength.decouple(e, coin, 1 if q > 0 else -1, bot)
        if toolkit.is_school(bot) and toolkit.own_trend_mode(e, bot):
            # 05.12 охотник кошелька в падении/шоке: лонг только по монете со своим сильным трендом вверх — она свой
            # рынок (как у CTA), фильтры «против BTC» к ней не применяются; размер ×0,5 и тень полного размера (правило 8)
            if not trendstrength.strong(e, coin, 1 if q > 0 else -1):
                return 0.0, "отклонено", (f"охотник кошелька против рынка: только монеты со своим сильным трендом — "
                                          f"у {coin} его нет (режим «{toolkit.regime(e)}»)")
            own = True
            r_ = fastmode.half(e, bot, f"охотник: свой тренд {coin} против рынка", soft)
            if r_:
                return r_
            vb = getattr(e, "virtual", None)
            if vb is not None and price and getattr(e, "persist", False):
                try:
                    from .tradedb import _atr_pct
                    vb.add(int(e.now or 0), bot, coin, q, price, f"охотник: свой тренд {coin} против рынка",
                           lambda: _atr_pct(list(e.hist.get(coin, []))[-30:], int(e.now or 0)))
                except Exception as ex:  # noqa: BLE001 — тень не мешает входу
                    print(f"virtual add (own trend) failed: {ex}", flush=True)
        if mkt and (q > 0) != (mkt > 0) and not sch_free and not neutral and not own:
            # 03.12 А-3: нога рыночно-нейтральной книги (пары, relval) — не ставка против рынка: без неё книга
            # остаётся с одними шортами в падении и становится направленной (pairs 02.12: лонги отсечены, 3 шорта)
            # 01.12 наблюдение Станислава «рынок повернул — против рынка не входим». 04.12 19:45 NY он уточнил: это
            # наблюдение, а не закон. Фильтр по данным: дышит по теням (rulebook), владелец — owners.HARD_GATES (мандат)
            r_ = _gate(e, bot, f"против рынка: {e.mkt_why}", soft)
            if r_:
                return r_
        self._corr = None
        cc = self.corr_cap(bot, coin, q, price)
        if cc:
            c_room = self.corr_room(bot, coin, q, price)[0] or 0.0
            if c_room < MIN_ORDER_USD:
                return 0.0, "отклонено", cc
            # урезание до остатка СРАЗУ: все проверки ниже (потолок монеты, мягкие ворота, лимиты размера) видят уже
            # урезанную заявку — ни один путь одобрения не проходит мимо лимита 60% (критик PR 573)
            self._corr = (cc, usd, c_room)
            q = (1 if q > 0 else -1) * c_room / price
            usd = c_room
        cw = self.crowd_cap(bot, coin, q)
        if cw:
            return 0.0, "отклонено", cw
        t3b = t3_block_why(e, bot, coin, q)
        if t3b:
            return 0.0, "отклонено", t3b
        stw = stretch_why(e, bot, coin, q)
        if stw:
            return 0.0, "отклонено", stw
        # 04.12: мягкие урезания (всплеск, Р-17, календарь) раньше выходили из проверки досрочно — и заявка
        # проходила мимо законов ниже (против рынка, С-5, Т-2, конфликт, дневной стоп Р-7, лимиты и риск Р-9).
        # Теперь это ещё один лимит размера в общем списке: работает самый строгий, проверки идут до конца.
        soft_caps: dict = {}
        skw = side_skew_why(e, bot, q)
        if skw:
            soft_caps[skw] = _f_env("SIDE_SKEW_SIZE", 0.5)
        vs = self.vol_spike() if not hasattr(e, "arena_names") else 0.0
        if vs >= float(os.getenv("VOL_SPIKE_X", "3")):
            soft_caps[(f"всплеск волатильности: час BTC в {vs:.1f} раза шире среднего за сутки — "
                       "размер вдвое, пока рынок не успокоится")] = 0.5
        sg = self.scen_guard() if not hasattr(e, "arena_names") else None
        if sg:
            soft_caps[sg] = 0.5
        if not hasattr(e, "arena_names"):
            from . import events
            ev = events.window(float(getattr(e, "now", 0) or 0))
            if ev and ev["mult"] < 1:
                # 02.12 Станислав: «из-за календаря не становиться на паузу, работать с оглядкой» — без отказа,
                # меньший размер нового входа в окне новости; открытые позиции, стопы и выходы не трогаются
                when = f"через {ev['min']} мин" if ev["min"] > 0 else f"{-ev['min']} мин назад"
                soft_caps[(f"календарь: {ev['name']} {when} — вход {ev['mult']:.0%} размера, "
                           "не пауза; после окна обычный размер")] = ev["mult"]
        bside, bwhy = self._btc_side(coin)
        if bside and (q > 0) != (bside > 0) and self._range_exempt(bot):
            bside = 0           # 02.12 копии *_range: возврат к среднему в боковике работает от обоих краёв (см. ниже)
        if bside and (q > 0) != (bside > 0) and not _neutral(bot) and not sch_free and not own:
            # 01.12 наблюдение Станислава («чтобы я больше не видел сделок против рынка»; 04.12: не закон, а
            # фильтр по данным — дышит по теням через rulebook): после −$2 066 тренд-шортов
            # на растущем рынке вход и добор против направления BTC не пускаем никому, а не только при ширине 60%.
            # Исключения: рыночно-нейтральные книги (пары, страховка) и монеты, почти не зависящие от BTC.
            # 04.12 08:20 UTC Станислав: «BTC без приоритета — берём от него только то, что в плюс, как у топов».
            # MARKET_SIDE_MODE: hard — отказ (как было); soft — монета с высокой бетой (≥ MARKET_SIDE_HIGH_BETA) при
            # сильном BTC — размер ×MARKET_SIDE_PENALTY, остальные идут своим ходом; mid — высокая бета при сильном
            # BTC — отказ, высокая бета в обычном рынке — ×штраф, низкая бета — своим ходом.
            md = os.getenv("MARKET_SIDE_MODE", "hard").strip().lower()
            msg = f"против рынка: {bwhy}, а заявка — {'лонг' if q > 0 else 'шорт'}"
            if md not in ("soft", "mid"):
                r_ = _gate(e, bot, msg, soft)
                if r_:
                    return r_
            try:
                from . import factor, scenarios
                b_ = scenarios.beta(e, coin) if coin != "BTC" else 1.0
                st_ = factor.strong(e) != 0
            except Exception:  # noqa: BLE001
                b_, st_ = 1.0, True
            hi = b_ is None or b_ >= float(os.getenv("MARKET_SIDE_HIGH_BETA", "0.7"))
            pen = float(os.getenv("MARKET_SIDE_PENALTY", "0.5"))
            if md == "mid" and hi and st_:
                r_ = _gate(e, bot, msg + " (высокая бета, сильный BTC)", soft)
                if r_:
                    return r_
            if hi and (st_ or md == "mid"):
                soft_caps[msg + f" — бета {b_ if b_ is not None else 1:.2f}, размер ×{pen:g}"] = pen
        desk = getattr(e, "desk", None)
        gate = float(os.getenv("BREADTH_GATE", "0.7"))
        if (getattr(e, "v2", False) and desk is not None and desk.state == 0 and 0.5 < gate < 1 and not sch_free
                and not neutral and not own):
            # 01.12 вечер, Станислав: «чтобы я больше не видел сделок против рынка». В боковике отдел режима не даёт
            # стороны, и нейтральная сетка шортила слабые монеты, когда почти все монеты росли (BNB 20:33, ширина 100%).
            # Как фильтр ширины рынка у О'Нила/Минервини и фильтр тренда CTA: когда ≥70% монет выше средней за 10 дней,
            # новых шортов и доборов в шорт нет; ≤30% — нет лонгов. В росте и падении сторону и так задаёт отдел режима.
            br = getattr(desk, "breadth", 0.5)
            if (q < 0 and br >= gate) or (q > 0 and br <= 1 - gate):
                r_ = _gate(e, bot, (f"против рынка: {br:.0%} монет выше средней за 10 дней — "
                                    f"{'шорт' if q < 0 else 'лонг'} не открываю"), soft)
                if r_:
                    return r_
        if (_on_env("ADD_AGAINST_GUARD") and not _neutral(bot)
                and acc.sleeves[bot].pos(coin).qty * q > 0):
            # 01.12 азбука (Станислав: «не детский садик»): не усредняемся против сильного хода. Монета за сутки ушла
            # против позиции на ADD_AGAINST_ATR+ часовых диапазонов — добор не пускаем, стоп и выходы работают.
            run = self._run_atr(coin)
            if run is not None and -run * (1 if q > 0 else -1) >= ADD_AGAINST_ATR:
                return 0.0, "отклонено", (f"не усредняюсь против сильного хода: {coin} за сутки прошла "
                                          f"{abs(run):.1f} часовых диапазона против позиции (порог {ADD_AGAINST_ATR:g})")
        from . import codex                     # 01.12 свод законов: азбука трейдинга — жёстко, без теней
        law = codex.check(self, bot, coin, q, price)
        skipped: tuple = ()
        while law and law[0] in ("С-5", "П-1") and law[0] not in skipped:
            # 04.12 (правила №10/11): С-5 — закон стратегии (ожидание), П-1 — «без мести», а не законы риска счёта.
            # 05.12 правило 8: ворота HALF — размер ×0,5 и тень полного размера (бот даёт свежие закрытия и выходит из
            # С-5 по условию codex.c5_lift); тени в минусе ≥30 — свод сам вернёт жёсткий отказ. Живые деньги — отказ.
            r_ = _gate(e, bot, f"закон {law[0]}: {law[1]}", soft, coin=coin, q=q, price=price)
            if r_:
                return r_
            skipped += (law[0],)
            law = codex.check(self, bot, coin, q, price, skip=skipped)   # остальные законы азбуки — как всегда
        if law:
            return 0.0, "отклонено", f"закон {law[0]}: {law[1]}"
        bobj0 = next((b for b in getattr(e, "bots", []) if b.name == bot), None)
        nc = getattr(bobj0, "no_chase_atr", 0)
        if nc and acc.sleeves[bot].pos(coin).qty * q >= 0:
            # 01.12 «не покупать на вершине» (проверка на арене): монета за сутки уже прошла в сторону сделки
            # nc часовых диапазонов — не догоняем. На годе истории такие входы лучшие, за 29.11–01.12 — худшие.
            run = self._run_atr(coin)
            if run is not None and run * (1 if q > 0 else -1) >= nc:
                r_ = fastmode.soften(e, bot, "не догоняю",
                                       f"не догоняю: {coin} за сутки уже прошла {abs(run):.1f} часовых диапазона "
                                       f"в сторону сделки (порог {nc:g})", soft)
                if r_:
                    return r_
        crowd_mult, crowd_why = 1.0, ""
        if getattr(bobj0, "crowd_filter", False) and acc.sleeves[bot].pos(coin).qty * q >= 0:
            # 01.12 фильтр толпы по фандингу (решение Станислава), только копии *_crowd на арене: crowd.py
            from . import crowd
            if getattr(e, "persist", False):
                crowd.refresh(e.now or None)
            crowd_mult, crowd_why = crowd.verdict(coin, 1 if q > 0 else -1, e.now or 0)
            if crowd_mult <= 0:
                r_ = fastmode.soften(e, bot, "толпа", crowd_why, soft)
                if r_:
                    return r_
                crowd_mult = 1.0                 # учебная ставка: край — в fastmode.caps, а не ноль толпы
        if getattr(bobj0, "no_add_against", False) and acc.sleeves[bot].pos(coin).qty * q > 0:
            # 1.12 надзор (сделка А-8667: 6 доборов шорта ARB на росте всего рынка): добор — это рост риска,
            # и когда BTC и 60%+ монет идут против позиции, мозг добор не пускает. Стоп и выходы бота не трогаем.
            side, why = self._breadth()
            if side and side * q < 0:
                r_ = _gate(e, bot, f"добор против рынка не пускаю: {why}", soft)
                if r_:
                    return r_
        ban = (getattr(e, "side_ban", None) or {}).get(bot)
        if ban and ban[1] > (e.now or 0) and ban[0] * q > 0:
            # 01.12 право мозга (oversight._side_ban): эта сторона у бота доказанно проигрывает против текущего рынка —
            # пока рынок идёт против неё, новых входов и доборов в неё нет. Выходы и стопы бота не трогаем.
            side, why = self._breadth()
            if side and side * q < 0:
                r_ = _gate(e, bot, f"сторона выключена: «{'лонг' if q > 0 else 'шорт'}» выключена мозгом: {ban[2]}; "
                                   f"рынок против неё ({why})", soft, coin=coin, q=q, price=price)   # правило 8
                if r_:
                    return r_
        if e.cfg.no_conflict and not toolkit.is_school(bot):
            # 03.12 учебный кошелёк уступает ядру: встречная позиция кошелька по этой монете закрывается, ядро входит
            # (Д-66: лонг и шорт по одной монете не держим; прогон на истории: без уступки тренд ядра терял 90% итога)
            for b_, sl_ in list(acc.sleeves.items()):
                qq = sl_.pos(coin).qty
                if toolkit.is_school(b_) and qq and (qq > 0) != (q > 0) and coin in (e.prices or {}):
                    acc.close(b_, coin, e.prices[coin], f"ядро ({bot}) входит в {coin}: учебный кошелёк уступает монету")
        if (toolkit.is_school(bot) and os.getenv("SCHOOL_NO_DUP", "on").lower() not in ("off", "0", "no")
                and not _is_neutral_book(bot)):
            # 04.12 сверка торговли с правилами (разбор 15:30 NY): кошелёк — «второе направление, ставки ядра
            # перекрываются ДРУГИМИ идеями», а на сервере sch_grid_short открывал те же лоты, что сетка ядра (SEI, NEAR
            # в ту же минуту), sch_cta_trend/sch_cta15 — те же шорты, что CTA ядра (BNB, DOGE, ETH, PEPE): одна ставка
            # дважды, риск кошелька съеден дублем (69 отказов «нет места в кошельке» за 7 ч). Как у мультистратов:
            # центр риска не даёт двум капсулам одну и ту же позицию (crowding) — капсула берёт другие монеты.
            # Нейтральные книги (пары, relval) не трогаем: их нога — часть пары. Выходы не трогаем.
            # 05.12 аудитор (счётчик 1729, загрузка 32% в падении): дубль — это ТА ЖЕ идея дважды. Как Д-66 по семьям:
            # жёстко только внутри одной идеи (сетка ядра и сетка кошелька, CTA ядра и CTA кошелька); другая идея
            # (сетка продаёт отскоки, а ядро держит шорт пробоя) — не дубль: ×0,5 и тень полного размера (правило 8,
            # rulebook.HALF «кошелёк: другая идея»). Концентрацию на монете держат потолок монеты и бета-потолок.
            from .codex import idea as _idea
            mine = _idea(bot)
            same = other = 0.0
            for b_, sl_ in acc.sleeves.items():
                if toolkit.is_school(b_):
                    continue
                qq = sl_.pos(coin).qty
                if qq and (qq > 0) == (q > 0):
                    if _idea(b_) == mine:
                        same += qq
                    else:
                        other += qq
            try:                       # 05.12 разгон: трендовый рукав по ходу сильного рынка — добор, а не дубль
                from . import riskdial as _rdx
                _strong = _rdx.strong_signal(e, bot, 1 if q > 0 else -1)
            except Exception:  # noqa: BLE001
                _strong = False
            if same and not _strong:
                # 05.12 09:45 NY (Станислав: «всё ради прибыли»; правило №8): та же идея на монете — не запрет, а ×0,5 и
                # тень полного размера (rulebook.HALF «кошелёк: та же идея»). Риск концентрации держат законы: потолок
                # монеты, бета-потолок, гэп-стресс, стоп у каждой позиции. Тени ≥30 в минусе — ворота жёсткие сами.
                r_ = _gate(e, bot, f"кошелёк: та же идея — ядро уже держит {'лонг' if same > 0 else 'шорт'} по {coin} "
                                   f"той же идеей ({mine}), рукав входит ×0,5", soft, coin=coin, q=q, price=price)
                if r_:
                    return r_
            if other and not _strong:
                r_ = _gate(e, bot, f"кошелёк: другая идея — ядро держит {'лонг' if other > 0 else 'шорт'} по {coin} "
                                   f"другой идеей, рукав ({mine}) входит ×0,5", soft, coin=coin, q=q, price=price)
                if r_:
                    return r_
        from .betahedge import NAME as _HEDGE
        hq = acc.sleeves[_HEDGE].pos(coin).qty if bot != _HEDGE and _HEDGE in acc.sleeves else 0.0
        if hq and (hq > 0) != (q > 0) and coin in (e.prices or {}):
            # 05.12 единая модель, правило «один владелец»: бета-хедж — страховка книги, а не ставка; он не держит
            # монету против стратегии. Стратегия входит встречно — хедж уступает монету сразу (снова встанет на
            # другой монете из HEDGE_COINS на следующем пересмотре), а не блокирует вход «конфликтом».
            acc.close(_HEDGE, coin, e.prices[coin], f"{bot} входит в {coin}: бета-хедж уступает монету стратегии")
        if e.cfg.no_conflict and not mkt:          # разворот по рынку «конфликт» не блокирует (Р-8, 01.12)
            # 05.12 Д-66 по семьям (Станислав 20:38 NY, опись правил из реплик п. 5; тени основного: 21, +1,6%, 71% —
            # правило резало прибыль): у мультистратов поды держат встречные позиции по одной бумаге, неттинг делает
            # исполнение. Встречная позиция запрещена только внутри ОДНОЙ семьи стратегий (сетка против сетки — это
            # «комиссия за ноль»); разные идеи (тренд и возврат к среднему, CTA и выкуп пролива) — можно.
            from .codex import family as _cfam
            from .regime_book import family as _rfam
            objs = {b_.name: b_ for b_ in getattr(e, "bots", [])}

            def _fam(name):          # семья книги режимов (CTA ядра = тренд, лесенка/DCA/выкуп = возврат к среднему)
                o_ = objs.get(name)
                return (_rfam(o_) if o_ is not None else "") or _cfam(name)
            fam_ = _fam(bot)
            others = sum(sl.pos(coin).qty for b, sl in acc.sleeves.items() if b != bot and _fam(b) == fam_)
            if others * (1 if q > 0 else -1) < 0:
                r_ = _gate(e, bot, (f"конфликт: другие боты держат {'лонг' if others > 0 else 'шорт'} по {coin} "
                                    f"(та же семья «{fam_}»), встречную позицию не открываю"), soft)
                if r_:
                    return r_
        if self._too_frequent(bot):
            self._anomaly(bot, "слишком частые заявки")
            return 0.0, "отклонено", f"больше {self._open_limit(bot)} открытий за час"
        prices = e.prices
        eq = acc.equity(prices)
        if eq <= 0:
            return 0.0, "отклонено", "счёт ≤ 0"
        L = self.limits(eq)
        if ((getattr(e, "adapt", False) or getattr(e, "half_dd_on", False)) and e.peak
                and eq / e.peak - 1 <= -getattr(e, "ADAPT_DD_HALF", 0.04)):
            L["order"] *= 0.5                      # 01.12: счёт ниже −4% от пика — новые сделки вполовину
        if e.day_start_equity and eq / e.day_start_equity - 1 <= -L["day_loss"]:
            return 0.0, "отклонено", f"дневной лимит убытка −{L['day_loss']:.0%} исчерпан"
        sign = 1 if q > 0 else -1
        sleeve_mode = getattr(e, "loss_cap_sleeve", False) or toolkit.is_school(bot)
        if sleeve_mode:
            # 03.12 учебный кошелёк: лимиты размера, позиций и монеты — от своего рукава, как на арене; место ядра
            # (общий лимит позиций, перекос портфеля) кошелёк не занимает. Риск держат стоп сделки, золотой стоп,
            # стоп-кран, предохранитель кошелька −10% и дневной стоп счёта.
            # 01.12 (сквозная проверка): на арене у каждого бота свой счёт $10 000, а лимиты считались от всей арены
            # (~$750 000) — «размер одной сделки» и остальные лимиты не держали никого. Теперь — от счёта бота.
            own = acc.sleeves[bot]
            books = [own]
            L = self.limits(max(own.equity(prices), 0.0))
            gross_now = own.notional(prices)
            w_ = toolkit.base(bot, acc, prices)
            if w_:
                # 03.12 (загрузка 0,36%): рукав кошелька — $133–266, «размер одной сделки» резал шорт до $107, а лот
                # сетки был $10. Лимиты учебного рукава — от всего кошелька и по всем его рукавам вместе.
                books = [s_ for b_, s_ in acc.sleeves.items() if toolkit.is_school(b_)]
                L = self.limits(w_)
                gross_now = sum(s_.notional(prices) for s_ in books)
        else:
            books = list(acc.sleeves.values())
            gross_now = acc.notional(prices)
        caps = {"размер одной сделки": L["order"],
                "общий лимит позиций": L["gross"] - gross_now}
        coin_gross = sum(abs(s.pos(coin).qty) for s in books) * price
        caps["лимит на одну монету"] = L["coin"] - coin_gross
        if not sleeve_mode:
            # перекос — понятие портфеля; на арене однобокие копии (grid_long / grid_short) так задуманы.
            # 03.12: шорты учебного кошелька не съедают место ядра (паспорт кошелька, toolkit.py п.3) — у кошелька
            # свои лимиты от своей доли; без этого в падении шорты кошелька упирали тренд ядра в «перекос».
            net = sum(s.pos(c).qty * prices.get(c, 0) for b_, s in acc.sleeves.items() if not toolkit.is_school(b_)
                      for c in list(s.positions))
            caps["перекос в одну сторону"] = L["net"] - sign * net
        bobj = next((b for b in getattr(e, "bots", []) if b.name == bot), None)
        if bobj is not None and getattr(bobj, "scen_risk", False):
            # сценарный риск-офис (1.12, только арена): худшие 5% путей позиции за сутки — не дороже 1% счёта
            from . import scenarios
            sc = scenarios.get(e)
            sl = acc.sleeves[bot]
            base = sl.equity(prices) if getattr(e, "loss_cap_sleeve", False) else eq
            room_sc = scenarios.max_order_usd(sc, coin, sign, price, base, sl.pos(coin).qty) if sc else None
            if room_sc is not None:
                caps["сценарии: худшие 5% дороже 1% счёта"] = room_sc
        if bobj is not None and getattr(bobj, "calm_atr", 0):
            # 04.12 гипотеза ученика (trend_brain: при ATR часа >1,2% 47 сделок −140$, ниже — 44 сделки +681$; минус
            # в обеих половинах выборки): копия не входит в бурный час. Только новые входы — выходы не трогаем.
            from .tradedb import _atr_pct
            a_h = _atr_pct(list(e.hist.get(coin, []))[-30:], int(e.now or 0))
            if a_h and a_h > bobj.calm_atr:
                caps[f"спокойный рынок: ATR часа {a_h:.2%} выше {bobj.calm_atr:.1%}"] = 0.0
        if bobj is not None and getattr(bobj, "shock_half", False):
            # 05.12 Р-26 (брифинг 5.12: сетка основного 186 монето-часов стояла с отказом «шок у BTC»): копия сетки
            # в шоке не стоит на неспокойной монете, а входит размером ×0,5 (шаг сетки уже свой у монеты, #502).
            # Предохранитель режима (минус сетки в шоке −0,3% счёта) по-прежнему выключает её до конца шока.
            from . import regime_book
            if regime_book.shock_half(e, bobj) and regime_book.regime_for(e, coin) == "shock":
                w = regime_book.calm_why(e, coin)
                if w:
                    caps[f"Р-26: шок у BTC, {coin} — {w}; сетка ×0,5"] = 0.5 * usd
        if bobj is not None and getattr(bobj, "r24_gap", 0) and sign < 0 and coin != "BTC" \
                and acc.sleeves[bot].pos(coin).qty <= 0:
            # 05.12 Р-24 (вечернее совещание 04.12: ALGO +25% при рынке −16%, trend_w3 −$87 на золотом стопе): шорт
            # монеты, которая за сутки сильнее BTC на r24_gap и больше, — размером ×0,5. Фильтр размера, не запрет.
            from .tradedb import _chg
            c24 = _chg(list(e.hist.get(coin, []))[-30:], int(e.now or 0), 24)
            b24 = _chg(list(e.hist.get("BTC", []))[-30:], int(e.now or 0), 24)
            if c24 is not None and b24 is not None and c24 - b24 >= bobj.r24_gap:
                caps[f"Р-24: {coin} сильнее BTC на {c24 - b24:+.0%} за сутки — шорт ×0,5"] = 0.5 * usd
        if bobj is not None and (getattr(bobj, "vol_size", 0) or getattr(bobj, "corr_units", 0)):
            # риск-офис для заявок (1.12, только арена): размер от волатильности и лимит на связанные монеты
            from . import scenarios
            sl = acc.sleeves[bot]
            base = sl.equity(prices) if getattr(e, "loss_cap_sleeve", False) else eq
            v = scenarios.vol_d(e, coin)
            if bobj.vol_size and v:
                have = sl.pos(coin).qty * price * sign
                caps["волатильность: дневное колебание позиции"] = bobj.vol_size * base / v - max(have, 0.0)
            if bobj.corr_units:
                book = sl.positions if getattr(e, "loss_cap_sleeve", False) else None
                if book is None:
                    pos = {}
                    for s_ in acc.sleeves.values():
                        for c_, p_ in s_.positions.items():
                            pos[c_] = pos.get(c_, 0.0) + p_.qty
                else:
                    pos = {c_: p_.qty for c_, p_ in book.items()}
                room_g = scenarios.group_room(e, {c_: (q_, prices.get(c_, 0.0)) for c_, q_ in pos.items()},
                                              coin, sign, price, 0.10 * e.mult * base,
                                              bobj.corr_units)
                if room_g is not None:
                    caps["связанные монеты: группа в одну сторону"] = room_g
        if bobj is not None and getattr(bobj, "beta_cap", 0):
            # 01.12 лимит зависимости от BTC (арена): почти все монеты в обвал идут за BTC, поэтому считаем не число
            # позиций, а сколько всего книга «стоит на BTC» — доллары × бета монеты, лонги минус шорты.
            from . import scenarios
            sl = acc.sleeves[bot]
            base = sl.equity(prices) if getattr(e, "loss_cap_sleeve", False) else eq
            book = {c_: (p_.qty, prices.get(c_, 0.0)) for c_, p_ in sl.positions.items()}
            from . import riskdial
            room_b = scenarios.beta_room(e, book, coin, sign, riskdial.twin_beta_cap_usd(bobj, base))
            if room_b is not None:
                caps["зависимость от BTC (бета)"] = room_b
        if not hasattr(e, "arena_names") and not _neutral(bot):
            # 04.12 Станислав: «не хочу, чтобы мы везде зависели от биткоина; зависимых 25–30%, максимум 50%» —
            # потолок чистой беты всей книги основного к BTC (factor.room); нейтральные книги держат бету сами
            from . import factor
            fr = factor.room(e, coin, sign, usd)
            if fr is not None:
                caps[fr[0]] = fr[1]
        if crowd_mult < 1:
            caps[crowd_why] = usd * crowd_mult
        cr = getattr(e, "crane", None)
        if cr is not None and cr.mult(bot) < 1:   # 01.12 стоп-кран риск-офиса: капсула ниже −5% от пика — вдвое
            caps["стоп-кран риск-офиса: капсула ниже −5% от пика"] = usd * cr.mult(bot)
        try:                                     # 04.12 динамичные лимиты (riskdial.py): слой 3 и слабая уверенность
            from . import riskdial
            dm, dwhy = riskdial.dd_mult(e, bot)
            if dm < 1:
                caps[dwhy or "динамичный лимит: просадка (riskdial.dd_mult)"] = usd * dm
            tc = riskdial.tier_cap(e, coin, 1 if q > 0 else -1)
            if tc is not None:
                caps[tc[1] or "уровень монеты (riskdial.tier_cap)"] = tc[0]
            xc = riskdial.exposure_cap(e, bot, coin, 1 if q > 0 else -1, usd, price)
            if xc is not None:
                caps[xc[1] or "экспозиция (riskdial.exposure_cap)"] = xc[0]
            from . import scamguard          # 04.12 гэп-стресс: обвал монеты (OM −90%) стоит ≤2% счёта
            gc = scamguard.gap_cap(e, coin, 1 if q > 0 else -1)
            if gc is not None:
                caps[gc[1] or "гэп-стресс монеты (scamguard.gap_cap)"] = gc[0]
            cm, cwhy = getattr(self, "_conv", (1.0, ""))
            if cm < 1:
                caps[cwhy or "уверенность (conv)"] = usd * cm
        except Exception as ex:  # noqa: BLE001
            print(f"riskdial caps error: {type(ex).__name__}: {ex}", flush=True)
        sp_ = toolkit.spec(bot) if toolkit.is_school(bot) else None
        if sp_ and sp_.get("against"):
            # 03.12 учебный кошелёк: стратегия против рынка (лонг после капитуляции) — только малым размером и с пометкой
            caps["ПРОТИВ РЫНКА (учебный кошелёк): размер ×" + os.getenv("SCHOOL_AGAINST_SIZE", "0.5")] = \
                usd * float(os.getenv("SCHOOL_AGAINST_SIZE", "0.5"))
        r24 = self._r24(bot, coin, q)            # 05.12 Р-24: шорт монеты, которая за сутки сильнее BTC на 20%+ — ×0,5
        if r24:
            caps[r24] = usd * _f_env("R24_SIZE", 0.5)
            vb = getattr(e, "virtual", None)
            if vb is not None and getattr(e, "persist", False):
                try:                             # тень полного размера: по ней свод решит, оставить ли фильтр
                    vb.add(int(e.now or 0), bot, coin, q, price, r24,
                           lambda: _atr_pct(list(e.hist.get(coin, []))[-30:], int(e.now or 0)))
                except Exception as ex:  # noqa: BLE001
                    print(f"virtual add (Р-24) failed: {ex}", flush=True)
        from . import regime_book as _rb         # 04.12 «нет плохих ботов»: сетка в общем шоке — лот ×0,5 (край, не множитель)
        lot_k = _rb.shock_lot(e, bot)
        if lot_k < 1:
            caps[f"шок: лот сетки ×{lot_k:g} (книга режимов)"] = usd * lot_k
        from . import continuity                 # 01.12 Mercury 2.0: Центр молчит при открытом С1 — входы вдвое
        if continuity.mult(e) < 1:
            caps["автопилот: Центр молчит при инциденте С1"] = usd * continuity.mult(e)
        if getattr(e, "pilot", None) is not None and os.getenv("GOLDEN_BOOK_GATE", "off").lower() in ("on", "yes", "1"):
            from .pilot import risk_room
            k, rwhy = risk_room(e, bot, coin, q, price)
            if k <= 0:
                if not hasattr(e, "arena_names"):
                    # 04.12 Р-22 (сетка: ×409 за полчаса): книга исчерпана — бот молчит, пока риск не освободится
                    from .pilot import open_risk
                    e.__dict__.setdefault("_book_full", {})[bot] = (open_risk(e, bot), e.now or 0)
                return 0.0, "отклонено", f"нет места для риска: {rwhy}"
            risk_k = k                       # урезание — в общем списке лимитов ниже, остальные проверки идут как обычно
        else:
            risk_k = 1.0
        from . import budget                     # 01.12 бюджет волатильности капсулы и лимит ликвидности (Д-56)
        caps.update(budget.caps(e, bot, coin, sign, price))
        caps.update(fastmode.caps(e, bot, coin, usd, price, soft))
        if risk_k < 1:
            caps["риск бота до золотых стопов (стоп не ближе 1,5 часового диапазона)"] = usd * risk_k
        hard_room = min(min(caps.values()), usd)
        self._hard_q = sign * max(hard_room, 0.0) / price    # 04.12: размер по жёстким лимитам — пол для урезаний
        for k_, m_ in soft_caps.items():
            caps[k_] = usd * m_
        name, room = min(caps.items(), key=lambda kv: kv[1])
        mo = MIN_ORDER_USD
        if not hasattr(e, "arena_names"):
            from .codex import neutral_min_leg
            nm = neutral_min_leg(bot)
            if nm > mo:
                mo = nm
                if usd < nm <= room and _leg_lift():
                    # 05.12 загрузка (диагноз на истории OOS: ~2 тыс. отказов «нога пары < $200», нейтральная книга
                    # 0): стратегия посчитала ногу меньше минимума, а места по ВСЕМ лимитам хватает — нога поднимается
                    # до минимума, как минимальный тикет у фондов. Законы не ослабляются: room — минимум всех
                    # лимитов (риск сделки, VaR, бета, 50%, золотая книга). Откат: NEUTRAL_LEG_LIFT=off.
                    usd, q = nm, sign * nm / price
                elif usd >= nm and room < nm and ("×" in name or "вдвое" in name) and "кран" not in name and _leg_lift() \
                        and min((v for k_, v in caps.items() if k_ != name), default=nm) >= nm:
                    # 05.12 аудитор (сервер: нейтраль 0, «нога $93 < $200») + прогон LIVE: 282+ отказа ноги пары, где
                    # ногу ниже минимума опустил МЯГКИЙ множитель (уверенность ×0,65, учебная ставка ×0,5), а все
                    # остальные лимиты пускали минимальную ногу. Класс: множитель × минимальный тикет = ноль сделок.
                    # Как у фондов: множитель уменьшает размер, но не ниже минимального тикета. Законы (риск сделки,
                    # VaR, гэп-стресс, бета, 50%) и стоп-кран — нет: их край — отказ, как было.
                    # 05.12 сервер 07:00 NY: «нога $120–194 < $200 (край «риск-офис (Р-17) … входы вдвое»)». Тормоз
                    # Р-17 — тоже множитель (×0,5 к направленному хвосту); нога нейтральной пары хвост книги не растит.
                    usd, q = nm, sign * nm / price
                    room = nm
                elif min(room, usd) < nm:  # 04.12: нога нейтральной пары меньше минимума — комиссии съедают
                    return 0.0, "отклонено", (f"нога нейтральной пары ${min(room, usd):,.0f} < ${nm:,.0f}: "
                                              f"комиссии съедят доход, рукав не торгует (край «{name}»)")
        if soft and room >= mo:
            fastmode.note(e, bot, coin, sign * min(room, usd) / price, price, soft[0][0], soft[0][1])
        if room >= usd:
            if getattr(self, "_corr", None):
                c_, u0, u1 = self._corr
                return q, "урезано", f"{c_}: ${u0:,.0f} → ${u1:,.0f}"
            return q, "одобрено", (f"в пределах всех лимитов: ${usd:,.0f}, ближе всего к краю «{name}» — "
                                   f"запас ${room - usd:,.0f}")
        if room < mo:
            return 0.0, "отклонено", f"нет места: {name}"
        return sign * room / price, "урезано", f"{name}: ${usd:,.0f} → ${room:,.0f}"

    def _r24(self, bot: str, coin: str, q: float) -> str:
        """05.12 Р-24 (вечернее совещание 04.12: ALGO +25% за сутки при рынке −16%, шорт сетки и тренда — золотой стоп):
        фильтр размера, не запрет. Шорт монеты основного, которая за 24 ч сильнее BTC на R24_GAP (20%) и больше, —
        размер ×R24_SIZE (0,5). Нейтральные книги и арена (там свой Р-24) — без него."""
        e = self.eng
        if (q >= 0 or coin == "BTC" or getattr(e, "arena_names", None) is not None or _neutral(bot)
                or os.getenv("R24", "on").lower() in ("off", "no", "0")):
            return ""
        h, hb = (e.hist or {}).get(coin) or [], (e.hist or {}).get("BTC") or []
        if len(h) < 25 or len(hb) < 25 or not h[-25].close or not hb[-25].close:
            return ""
        rc, rb_ = h[-1].close / h[-25].close - 1, hb[-1].close / hb[-25].close - 1
        gap = _f_env("R24_GAP", 0.20)
        if rc - rb_ < gap:
            return ""
        return (f"Р-24: {coin} за сутки {rc:+.0%} при BTC {rb_:+.0%} (сильнее на {rc - rb_:.0%} ≥ {gap:.0%}) — "
                f"шорт размером ×{_f_env('R24_SIZE', 0.5):g}")

    def _run_atr(self, coin: str) -> float | None:
        """Ход монеты за 24 ч в часовых диапазонах ATR(14): +3 — выросла на 3 диапазона."""
        h = (getattr(self.eng, "hist", {}) or {}).get(coin) or []
        if len(h) < 26:
            return None
        tr = [max(b.high - b.low, abs(b.high - a.close), abs(b.low - a.close)) for a, b in zip(h[-15:-1], h[-14:])]
        atr = sum(tr) / len(tr)
        return (h[-1].close - h[-25].close) / atr if atr > 0 else None

    # ---------- надзор ----------
    def _price_bad(self, coin, price) -> bool:
        bar = self.eng.bar_now.get(coin)
        if bar is None:
            last = self.eng.prices.get(coin)
            return bool(last) and abs(price / last - 1) > 0.03
        return not (bar.low * 0.99 <= price <= bar.high * 1.01)

    def _too_frequent(self, bot) -> bool:
        dq = self.opens.setdefault(bot, deque())
        while dq and dq[0] <= self.eng.now - 3600:
            dq.popleft()
        return len(dq) >= self._open_limit(bot)

    def _open_limit(self, bot) -> int:
        """Лимит открытий в час. Копии на арене (grid1, orig_grid…) берут лимит своего основного бота."""
        base = getattr(self.eng, "bot_base", {}).get(bot)
        lim = MAX_OPENS_PER_HOUR.get(bot) or MAX_OPENS_PER_HOUR.get(base, 10)
        # 29.11: на арене 12 монет вместо 5–6 — лесенка ставит старт по всем сразу, и лимит «на 5 монет» душил её
        # (dca24 ушёл на автопаузу через 5 минут). Лимит растёт с числом монет бота.
        n = next((len(getattr(b, "coins", [])) for b in getattr(self.eng, "bots", []) if b.name == bot), 0)
        return int(lim * max(1.0, n / 6))

    def _anomaly(self, bot, what):
        e = self.eng
        dq = self.anomalies.setdefault(bot, deque())
        dq.append(e.now)
        while dq and dq[0] <= e.now - 3600:
            dq.popleft()
        self.day["аномалий"] += 1
        if len(dq) >= 3 and bot not in e.bot_paused:
            for b in e.bots:
                if b.name == bot:
                    b.close_all(e._ctx(), f"мозг: автопауза {bot}")
            e.bot_paused[bot] = f"автопауза мозга: {what}"
            e.events.append(f"🧠🛑 Мозг поставил бота «{bot}» на паузу: 3 странных действия за час (последнее: {what}). "
                            f"Его позиции закрыты. Разберём журнал, включить: /resume_bot {bot}")
            dq.clear()
        elif e.now - self.last_alert.get(bot, -10 ** 9) >= 3600:
            self.last_alert[bot] = e.now
            e.events.append(f"🧠⚠️ Бот «{bot}»: {what}. Заявка отклонена, слежу дальше.")

    # ---------- журнал и отчёты ----------
    def _log(self, bot, coin, q, price, approved, verdict, why, basis):
        e = self.eng
        t = datetime.fromtimestamp(e.now or 0, timezone.utc).isoformat(timespec="seconds")
        row = [t, bot, coin, "buy" if q > 0 else "sell", f"{abs(q) * price:.2f}", f"{abs(approved) * price:.2f}",
               verdict, why, basis]
        self.recent.append(row)
        try:                                   # 05.12 контролёр: срез входа — цена, через час/6 ч упущено ли (controller.py)
            from . import controller as _ctl
            _ctl.note_decision(e, bot, coin, q, price, approved, verdict, why)
        except Exception:  # noqa: BLE001 — контролёр не мешает мозгу
            pass
        if verdict == "отклонено" and why.startswith("нет места для риска") and bot.startswith("sch_"):
            # П-039 (04.12): у учебного рукава кончился общий бюджет риска кошелька — это «бюджет занят», а не спор
            # мозга с ботом. Рукав повторяет заявку каждую минуту (03.12: sch_dca_nochase 220 отказов в час, 0 входов),
            # счётчики простоя, след перелива и виртуальные сделки раздувались. Считаем раз в час на бота × монету × сторону.
            seen = self.__dict__.setdefault("room_seen", {})
            k = (bot, coin, row[3])
            if (e.now or 0) - seen.get(k, -1e18) < 3600:
                return
            seen[k] = e.now or 0
        self.day[verdict] += 1
        if verdict in ("урезано", "отклонено"):
            self.day_reasons[why.split(":")[0].split(" (")[0]] += 1
        if verdict in ("одобрено", "урезано", "отклонено"):   # 03.12 перелив доли: поминутный след заявок бота
            tr = self.__dict__.setdefault("trail", {}).setdefault(bot, deque(maxlen=200))
            tr.append((e.now or 0, verdict == "отклонено", why.split(":")[0].split(" (")[0]))
        if verdict in ("одобрено", "урезано", "отклонено"):   # 01.12 чекап: доля отказов по боту за 6 ч (простой капитала)
            h = int((e.now or 0) // 3600)
            w = self.__dict__.setdefault("starve", {}).setdefault(bot, {})
            c = w.setdefault(h, [0, 0, Counter()])
            c[0] += 1
            if verdict == "отклонено":
                c[1] += 1
                c[2][why.split(":")[0].split(" (")[0]] += 1
            for k in [k for k in w if k < h - STARVE_H]:
                del w[k]
        if not e.persist:
            return
        vb = getattr(e, "virtual", None)
        if vb is not None and verdict == "отклонено" and approved == 0:
            try:                                    # несыгранная сделка → виртуальная, для обучения (virtual.py)
                from .tradedb import _atr_pct
                vb.add(int(e.now or 0), bot, coin, q, price, why,
                       lambda: _atr_pct(list(e.hist.get(coin, []))[-30:], int(e.now or 0)))
            except Exception as ex:  # noqa: BLE001
                print(f"virtual add failed: {ex}", flush=True)
        if verdict == "отклонено":
            # одинаковые отказы (бот повторяет заявку каждые 1–2 минуты, пока причина держится) пишем раз в
            # REFUSE_LOG_S на бота × монету × сторону × причину; счётчики дня и простоя (starve) — все.
            # 1.12: «нет места ×1044» было одной заявкой; 2.12: 644 отказа основного = 20 идей, журнал и память
            # службы раздувались повторами. «конфликт», «нет места», «пауза после серии» — раз в час, как раньше.
            hourly = why.startswith("конфликт") or why.startswith("нет места") or why.startswith("пауза после серии")
            k = (bot, coin, row[3], why.split(":")[0])
            if (e.now or 0) - self.conflict_logged.get(k, -1e18) < (3600 if hourly else REFUSE_LOG_S):
                return
            self.conflict_logged[k] = e.now or 0
        f = e.cfg.state_dir / "decisions.csv"
        f.parent.mkdir(parents=True, exist_ok=True)
        new = not f.exists()
        with f.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(["time_utc", "bot", "coin", "side", "asked_usd", "approved_usd", "verdict", "why", "bot_basis"])
            w.writerow(row)

    def blocked(self) -> dict[str, str]:  # главная причина — по классу (oversight.top_reason, вызов №649)
        """03.12 Станислав: «если не работает полный депозит — вопросы к мозгу, почему не распределил». Боты, которых
        мозг не пускает: за REFLOW_WIN_MIN минут ≥ REFLOW_MIN заявок и почти все (≥ REFLOW_SHARE) отклонены.
        {бот: главная причина}. Их доля переливается работающим стратегиям (regime_book.reflow)."""
        now = self.eng.now or 0
        win = float(os.getenv("REFLOW_WIN_MIN", "30")) * 60
        need = int(os.getenv("REFLOW_MIN", "3"))
        share = float(os.getenv("REFLOW_SHARE", "0.9"))
        out = {}
        for bot, tr in (getattr(self, "trail", None) or {}).items():
            rows = [r for r in tr if r[0] > now - win]
            if len(rows) >= need and sum(r[1] for r in rows) >= share * len(rows):
                why = Counter(r[2] for r in rows if r[1])
                out[bot] = _top_reason(why) if why else ""
        return out

    def starved(self) -> list[tuple[str, float, int, str]]:
        """Боты, которым мозг отказал в ≥ STARVE_SHARE заявок за STARVE_H часов (при ≥ STARVE_MIN заявках):
        капитал простаивает, части модели противоречат друг другу (01.12: сетка основного — 312 отказов за день,
        тревоги не было). [(бот, доля отказов, заявок, главная причина)]."""
        h = int((self.eng.now or 0) // 3600)
        out = []
        for bot, w in (getattr(self, "starve", None) or {}).items():
            n = rej = 0
            why = Counter()
            for k, (a, r, c) in w.items():
                if k > h - STARVE_H:
                    n, rej = n + a, rej + r
                    why.update(c)
            if n >= STARVE_MIN and rej / n >= STARVE_SHARE:
                out.append((bot, rej / n, n, _top_reason(why) if why else ""))
        return out

    def day_summary(self, reset=True) -> str:
        d = self.day
        s = (f"🧠 Мозг за день: одобрено {d['одобрено']}, урезано {d['урезано']}, отклонено {d['отклонено']}, "
             f"выходов {d['выход']}, аномалий {d['аномалий']}")
        if self.day_reasons:
            s += "\n   причины: " + ", ".join(f"{k} ×{v}" for k, v in self.day_reasons.most_common(4))
        if reset:
            self.day, self.day_reasons = Counter(), Counter()
        return s

    def recent_text(self, n=10) -> str:
        rows = [r for r in self.recent if r[6] != "выход"][-n:]
        if not rows:
            return "Мозг ещё не рассматривал заявок на открытие."
        out = ["🧠 Последние решения мозга:"]
        for t, bot, coin, side, ask, ok, verdict, why, basis in rows:
            out.append(f"{t[5:16]} {bot} {coin} {'покупка' if side == 'buy' else 'продажа'} ${float(ask):,.0f} → "
                       f"{verdict} (${float(ok):,.0f}): {why}. Бот: {basis}")
        return "\n".join(out)


def _relax_pauses(e, bot: str, coin: str) -> None:
    """03.12 Станислав: «никаких суток, никаких часов мы не ждём». Паузы, поставленные по старым длинам (золотой стоп
    24 ч, серия убытков 4 ч), укорачиваются до текущих настроек (GOLDEN_PAUSE_H, OVERSIGHT_COOLDOWN_H) без ожидания."""
    now = float(e.now or 0)
    try:
        from .pilot import GOLD_PAUSE_H
        pl = getattr(e, "pilot", None)
        k = f"{bot}|{coin}"
        cap = now + GOLD_PAUSE_H * 3600
        if pl is not None and pl.pause.get(k, 0) > cap + 60:
            old = pl.pause[k]
            pl.pause[k] = cap
            b = next((x for x in getattr(e, "bots", []) if x.name == bot), None)
            st = getattr(b, "st", None)
            if isinstance(st, dict) and isinstance(st.get(coin), dict) and abs(st[coin].get("cool_until", 0) - old) < 1:
                st[coin]["cool_until"] = cap          # та же пауза золотого стопа в состоянии бота
        from .oversight import COOLDOWN_H
        cd = getattr(e, "cooldown", None)
        if cd and cd.get(bot, 0) > now + COOLDOWN_H * 3600 + 60:
            cd[bot] = now + COOLDOWN_H * 3600
    except Exception as ex:  # noqa: BLE001 — укорачивание пауз не должно мешать решению
        print(f"relax pauses error: {type(ex).__name__}: {ex}", flush=True)


def _top_reason(c) -> str:
    """Главная причина отказов — по классу причины, а не по полному тексту (oversight.top_reason, вызов №649)."""
    from .oversight import top_reason
    return top_reason(c)
