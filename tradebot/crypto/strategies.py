"""Четыре бота из исследования (/mnt/project-files/tradebot/research): грид 2%, медленный пробой,
безопасная лесенка, тренд EMA 4ч лонг/шорт. Каждый работает внутри своей полки капитала.

Внутри свечи цена идёт по пути open→low→high→close (растущая свеча) или open→high→low→close (падающая).
На минутных свечах это почти не влияет на результат; на часовых (бэктест) это осторожное допущение.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass

from . import pauses
from .market import Bar


def _f_brk(key: str, d: float) -> float:
    try:
        return max(float(os.getenv(key, str(d)) or 0), 0.0)
    except ValueError:
        return d


@dataclass
class Ctx:
    account: object          # PaperAccount
    prices: dict             # coin -> последняя цена
    mult: float              # множитель размера (плечо с учётом тормоза)
    can_open: bool           # False на паузе: новые позиции не открываем, выходы работают
    now: int                 # unix-секунды


def market_regime(hist: list[Bar], ma_hours: int = 1200, slope_hours: int = 168, slope: bool = True) -> int:
    """Режим рынка по монете (v1.9, «мозг» включает под него ботов): +1 рост, −1 падение, 0 неясно.
    Рост: цена выше 50-дневной средней и средняя за неделю выросла. Падение: наоборот."""
    if len(hist) < ma_hours + (slope_hours if slope else 0):
        return 0
    ma = sum(b.close for b in hist[-ma_hours:]) / ma_hours
    c = hist[-1].close
    if not slope:
        return 1 if c > ma else -1
    ma_prev = sum(b.close for b in hist[-ma_hours - slope_hours:-slope_hours]) / ma_hours
    if c > ma and ma >= ma_prev:
        return 1
    if c < ma and ma <= ma_prev:
        return -1
    return 0


def _same_market(rs: dict, coins, coin: str) -> dict:
    """Рейтинг силы для нейтральных сторон (сетка/лесенка в боковике) — только монеты того же рынка, что coin:
    крипта с криптой, металлы с металлами, валюта с валютой. Иначе золото на фоне альтов «слабое» и уходит в шорт
    по движению крипты (корень 04.12, сторож tests/test_tradfi_regime.py)."""
    from . import tradfi
    mk = tradfi.market_of(coin)
    return {c: v for c, v in rs.items() if c in coins and tradfi.market_of(c) == mk}


# 1.12.2026 (арена, «адаптивный портфель»): ширина рынка. Боты одной скорости пишут сюда режим каждой своей монеты,
# страховщик — режим BTC. «Рынок повернул» = BTC и не меньше BREADTH_SHARE монет корзины в одну сторону одновременно.
BREADTH: dict = {}
BREADTH_SHARE = 0.6


def market_signal(key) -> int:
    b = BREADTH.get(key)
    if not b or not b.get("coins"):
        return 0
    regs = list(b["coins"].values())
    up = sum(r > 0 for r in regs) / len(regs)
    down = sum(r < 0 for r in regs) / len(regs)
    btc = b.get("btc", 0)
    if btc > 0 and up >= BREADTH_SHARE:
        return 1
    if btc < 0 and down >= BREADTH_SHARE:
        return -1
    return 0


def path(bar: Bar, side: int = 0):
    """Путь цены внутри свечи. side ≠ 0 и FILL_MODE=strict (проверка исполнения 01.12): сначала ход В ПОЛЬЗУ позиции,
    потом против, — без «купил на дне и продал на вершине одной свечи». Для живых минутных свечей разница мала,
    для часовых свечей бэктеста — заметна (сетка 2% закрывала круг внутри часа)."""
    if side and os.getenv("FILL_MODE", "") == "strict":
        pts = [bar.open, bar.high, bar.low, bar.close] if side > 0 else [bar.open, bar.low, bar.high, bar.close]
    else:
        pts = [bar.open, bar.low, bar.high, bar.close] if bar.close >= bar.open else [bar.open, bar.high, bar.low, bar.close]
    return list(zip(pts[:-1], pts[1:]))


def fill_pen() -> float:
    """Насколько цена должна ПРОЙТИ уровень лимитной заявки, чтобы считать её исполненной (доля; 0 = касание).
    На бирже касание не гарантирует исполнения: впереди очередь. Проверка 01.12, по умолчанию 0."""
    try:
        return float(os.getenv("FILL_PEN", "0") or 0)
    except ValueError:
        return 0.0


class Bot:
    name = "bot"

    def __init__(self, coins):
        self.coins = list(coins)
        self.st: dict = {c: {} for c in self.coins}

    def step_of(self, coin: str) -> float:
        """Шаг монеты: свой шаг инструмента (coin_step) → шаг в шоке этой монеты (shock_step) → общий шаг бота.
        05.12: шаг, зависящий от монеты, — только словарём по монете, не общим атрибутом (сторож test_regime_book)."""
        v = (self.__dict__.get("coin_step") or {}).get(coin) or (self.__dict__.get("shock_step") or {}).get(coin)
        return v or getattr(self, "step", 0.0)

    def alloc(self, ctx: Ctx) -> float:
        if getattr(self, "school", False):    # 03.12 учебный кошелёк: место на монету — от кошелька, а не от рукава
            from . import toolkit
            w = toolkit.base(self.name, ctx.account, ctx.prices)
            if w:
                return w / toolkit.slots() * self._mind_k()
        eq = ctx.account.sleeves[self.name].equity(ctx.prices)
        # 04.12 таргет загрузки (loadtarget.py): рукав, который торгует, считает размер от капитала × load_k
        # 05.12 mind.py: в сильном тренде мозг разгоняет трендовые рукава (mind_k), законы проверяет brain как всегда
        return max(eq, 0.0) * self.load_k * self._mind_k() / len(self.coins)

    def _mind_k(self) -> float:
        if "mind_k" not in self.__dict__:
            return 1.0
        from . import mind
        return mind.k_of(self)

    def on_bar(self, coin: str, bar: Bar, ctx: Ctx) -> None: ...

    def on_hour(self, coin: str, hist: list[Bar], ctx: Ctx) -> None: ...

    # 1.12.2026, только арена («адаптивный портфель»): быстрый режим вместо 50-дневного и закрытие позиции против
    # нового режима сразу при развороте. По умолчанию выключено (reg_fast=None) — основной портфель не меняется.
    reg_fast: tuple | None = None          # (средняя, наклон) в свечах своего таймфрейма, например (72, 24)
    flip_close: bool = False
    breadth_key = None                     # своя корзина ширины рынка (скорость), None — смотреть только на монету
    loss_cap: float = 0.0                  # предохранитель позиции, доля счёта (engine._loss_cap), 0 — выкл
    # 01.12 решение Станислава: основной портфель подстраивается под рынок. Когда рынок повернул (ширина рынка),
    # движок ставит сюда +1/−1, и боты берут сторону рынка вместо медленного 50-дневного режима. 0 — как раньше.
    mkt_override: int = 0
    # 01.12 стратегия v2: режим от общего отдела режима рынка (regime_desk.py). None — бот его не слушает (арена,
    # стратегия v1); +1/−1/0 — движок ставит сюда режим раз в час.
    desk: int | None = None

    def _slow_regime(self, hist, ma_hours: int = 1200) -> int:
        return self.mkt_override or market_regime(hist, ma_hours)
    scen_risk: bool = False                # слушает сценарный риск-офис (scenarios.py): размер и действия, только арена
    situ_react: bool = False               # применяет реакцию из книги ситуаций (situations.py), только арена
    load_k: float = 1.0                    # 04.12 множитель капитала от таргета загрузки (loadtarget.py), 1 — выкл
    vol_size: float = 0.0                  # размер от волатильности: дневное колебание позиции ≤ доли счёта (0 — выкл)
    calm_atr: float = 0.0                  # 04.12 гипотеза ученика: без новых входов, когда ATR часа монеты выше доли (0 — выкл)
    # 03.12 Б-3 (план «до фондов»): паритет риска как у CTA (Man AHL, Winton, «черепахи»). Размер позиции обратно
    # пропорционален дневной волатильности монеты: спокойная монета — крупнее, бешеная — мельче, каждая позиция несёт
    # одинаковый риск. Средний размер по корзине бота не меняется (множитель = медиана волатильности / своя), рамки
    # [1/vol_parity, vol_parity]. 0 — выкл (основной как был); включено только у копий арены *_vp и двойника VP.
    vol_parity: float = 0.0
    vp_fast: bool = False                  # 03.12 как у AHL/Winton: волатильность = бо́льшая из 3 и 14 дней (взрыв тихой монеты)
    risk_stop: float = 0.0                 # 03.12 как у «черепах»: размер = доля рукава под риском / расстояние до стопа (0 — выкл)
    trail_atr: float = 0.0                 # подтягивающийся стоп: N часовых диапазонов от лучшей цены (0 — выкл)
    no_add_against: bool = False           # 1.12 надзор мозга: не добирать позицию, когда ширина рынка против неё
    guard_be: float = 0.0                  # 1.12 надзор: после хода в плюс на N диапазонов стоп не ниже входа + комиссии (0 — выкл)
    corr_units: float = 0.0                # лимит риска на группу связанных монет, в «обычных позициях» (0 — выкл)
    no_chase_atr: float = 0.0              # 01.12 мозг не пускает вход, если монета за сутки уже прошла N ATR в сторону сделки (0 — выкл)
    beta_cap: float = 0.0                  # 01.12 лимит зависимости от BTC: |Σ позиция × бета| ≤ beta_cap × счёт (0 — выкл)
    learn_gate: bool = False               # мозг слушает отчёт Центра обучения о похожих сделках (advisor.py), только арена
    risk_gate: bool = False                # мозг урезает вход против движения рынка по книге ситуаций (advisor.py), только арена

    def _vp_update(self, coin: str, hist) -> None:
        """Дневная волатильность монеты по часовым закрытиям за 14 дней (доля цены) — для паритета риска."""
        if not self.vol_parity or len(hist) < 49:
            return
        cl = [b.close for b in hist[-337:] if b.close > 0]
        r = [math.log(b / a) for a, b in zip(cl, cl[1:])]
        if len(r) < 48:
            return
        def _sd(xs):
            m = sum(xs) / len(xs)
            return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs) * 24)
        v = _sd(r)
        if self.vp_fast and len(r) >= 72:
            v = max(v, _sd(r[-72:]))
        self.st.setdefault(coin, {})["vp_vol"] = v

    def _vp(self, coin: str) -> tuple[float, str]:
        """Множитель размера по паритету риска и пояснение для причины сделки (1.0 и "" — выключено/нет данных)."""
        if not self.vol_parity:
            return 1.0, ""
        v = self.st.get(coin, {}).get("vp_vol")
        vs = sorted(x["vp_vol"] for c, x in self.st.items() if c in self.coins and x.get("vp_vol"))
        if not v or len(vs) < 2:
            return 1.0, ""
        med = vs[len(vs) // 2] if len(vs) % 2 else (vs[len(vs) // 2 - 1] + vs[len(vs) // 2]) / 2
        hi = max(float(self.vol_parity), 1.0)
        k = min(max(med / v, 1 / hi), hi)
        return k, f"; размер ×{k:.2f} по волатильности (дневная {v:.1%} против медианы {med:.1%}, паритет риска как у CTA)"

    def _risk_usd(self, ctx, px: float, stop: float | None, usd: float) -> tuple[float, str]:
        """Размер по расстоянию до стопа: риск сделки = risk_stop × капитал рукава; не больше двойного обычного."""
        if not self.risk_stop or not stop or px <= 0 or abs(px - stop) <= 0:
            return usd, ""
        eq = max(ctx.account.sleeves[self.name].equity(ctx.prices), 0.0)
        dist = abs(px - stop) / px
        from . import learning                   # 05.12 обучение (демо): риск сделки 1% → 1,5%
        r = min(self.risk_stop * learning.trade_k() * eq / dist * ctx.mult * self._mind_k(), 2 * usd)
        return r, (f"; размер по стопу: риск {self.risk_stop:.1%} рукава при стопе {dist:.1%} от цены "
                   f"(×{r / usd:.2f} к обычному, как у «черепах»)") if usd > 0 else ""

    # 04.12 пул ботов (разбор «трендовые шорты в падении 6 из 6 в минус»): размер тренда/пробоя считался от доли
    # монеты × плечо, а не от стопа. Стоп бота 2 ATR(4ч) ≈ 5% цены давал риск 1,5–3% капитала бота, а золотой стоп
    # (2% бота / число позиций) срабатывал на трети пути до стопа — внутри обычного отскока. Как у «черепах» и CTA
    # (AHL, Winton): размер = бюджет риска / расстояние до стопа, тогда стоп стратегии и есть предел убытка, а в бурном
    # рынке позиция сама мельче. Только уменьшает размер. 0 — выкл.
    stop_budget: float = 0.0

    # 05.12 разбор обвала BTC (Станислав: «по мерке фондов около $2 200 на монету»): размер тренда был долей рукава на
    # монету (капитал / число монет) и риском 0,5% рукава — позиции $7–116. Как у CTA и «черепах»: размер = риск СЧЁТА
    # (1% × learning.trade_k, в обучении 1,5%) ÷ дистанция до стопа; доля монеты больше не потолок. Сверху — законы мозга
    # (риск сделки, книга бота, VaR капсулы, плечо, гэп-стресс, золотой стоп). 0 — выкл (как было).
    risk_acct: float = 0.0

    def _cap_by_stop(self, ctx, px: float, stop: float | None, usd: float) -> tuple[float, str]:
        if self.risk_acct and stop and px > 0 and abs(px - stop) > 0:
            from . import learning
            eq = max(ctx.account.equity(ctx.prices) or 0.0, 0.0)
            dist = abs(px - stop) / px
            r = self.risk_acct * learning.trade_k() * eq / dist * ctx.mult
            return r, (f"; размер по риску счёта: {self.risk_acct * learning.trade_k():.1%} счёта при стопе {dist:.1%} "
                       f"(как у CTA: риск ÷ дистанция до стопа)")
        if not self.stop_budget or not stop or px <= 0 or abs(px - stop) <= 0:
            return usd, ""
        eq = max(ctx.account.sleeves[self.name].equity(ctx.prices), 0.0)
        dist = abs(px - stop) / px
        cap = self.stop_budget * eq / dist
        if cap >= usd:
            return usd, ""
        return cap, (f"; размер по стопу: убыток на стопе ≤{self.stop_budget:.1%} капитала бота при стопе {dist:.1%} "
                     f"(×{cap / usd:.2f} к обычному, как у «черепах»)") if usd > 0 else ""

    def _fast_regime(self, hist, coin=None) -> int:
        """Режим монеты по быстрой средней; если вся корзина с BTC во главе повернула — режим рынка главнее."""
        ma, sl = self.reg_fast
        reg = market_regime(hist, ma, sl)
        if self.breadth_key is None or coin is None:
            return reg
        from . import tradfi                      # 04.12: золото, нефть, валюта — свой режим, в ширину крипты не голосуют
        if tradfi.is_tradfi(coin):
            return reg
        BREADTH.setdefault(self.breadth_key, {"coins": {}, "btc": 0})["coins"][coin] = reg
        return market_signal(self.breadth_key) or reg

    def _flip(self, coin, ctx, reg: int, why: str) -> bool:
        """Позиция против нового режима (строго против, не «неясно») — закрыть сразу. True, если закрыли."""
        if not (self.flip_close and reg):
            return False
        q = ctx.account.sleeves[self.name].pos(coin).qty
        if q and (q > 0) != (reg > 0):
            px = ctx.prices.get(coin)
            if px:
                ctx.account.close(self.name, coin, px, f"разворот режима ({why}): закрываю позицию против рынка")
                return True
        return False

    def guard_stop(self, coin: str, qty: float) -> float | None:
        """Уровень, на котором бот сам закрыл бы позицию по стопу (для стоп-дублёра sentinel.py).
        Только читает состояние бота, логику выходов не меняет. None — стопа у позиции нет."""
        v = self.st.get(coin, {}).get("stop")
        return float(v) if v else None

    def close_all(self, ctx: Ctx, reason: str) -> None:
        for c in self.coins:
            if c in ctx.prices:
                ctx.account.close(self.name, c, ctx.prices[c], reason)
            self.st[c] = {}

    def to_dict(self):
        return self.st

    def load(self, d):
        for c in self.coins:
            if c in d:
                self.st[c] = d[c]


class GridBot(Bot):
    """Сетка 2%. В росте и боковике: покупка лота каждые −2%, продажа каждого лота на +2%.
    С v1.9 в падении зеркально: продажа (шорт) лота каждые +2%, откуп на −2%. Сторона меняется,
    только когда все лоты закрыты, поэтому сетка не держит лонг и шорт одновременно."""
    name = "grid"

    def __init__(self, coins, step=0.02, levels=25, two_sided=True, stop=0.0, cooldown_h=None, side=0, first_step=None):
        super().__init__(coins)
        # 04.12 (Станислав: «где ждём необоснованно — переписывай»): пауза монеты после стопа сетки — pauses.AFTER_STOP_S ≤ 1 мин (было 48 ч)
        cooldown_h = pauses.after_stop_s() / 3600 if cooldown_h is None else min(cooldown_h, pauses.after_stop_s() / 3600)
        self.step, self.levels, self.two_sided = step, levels, two_sided
        # 02.12 загрузка основного (0,02x): первый лот — на каком отступе от цены. None — как раньше, через шаг;
        # 0 — сразу у рынка, как у маркетмейкеров: сетка всегда держит стартовый лот и усредняет от него шагами.
        self.first_step = first_step
        # 30.11 (арена, Р-6): side=1/−1 — сетка всегда в одну сторону, без режима (пара копий = сетка в обе стороны)
        self.side = side
        self.stop, self.cool = stop, cooldown_h * 3600   # v1.10: стоп за самым дальним лотом (0 = нет)

    def on_hour(self, coin, hist, ctx):
        if getattr(self, "tp_atr", 0) and len(hist) > 15:
            # 02.12 копия grid_tpatr: цель лота — меньшее из шага и tp_atr часовых диапазонов (ATR 14)
            tr = [max(b.high, p.close) - min(b.low, p.close) for p, b in zip(hist[-15:-1], hist[-14:])]
            self.st[coin]["atr"] = sum(tr) / len(tr)
        if getattr(self, "mkt_flip_h", 0) and self.st[coin].get("mkt_d"):
            self.st[coin]["want"] = self.st[coin]["mkt_d"]   # 02.12 копия grid_flip: пока фильтр BTC стоит — по нему
        elif self.side:
            self.st[coin]["want"] = self.side
        elif self.desk is not None:
            # v2: сторона по режиму рынка; в боковике — по медленному режиму своей монеты (портфель почти нейтрален)
            self.st[coin]["want"] = self.desk or self._range_side(hist, coin)
            # 03.12 (карточка Станиславу 12:05 UTC): лоты против режима рынка закрываем, как у пробоя. Лонги
            # сетки BNB/PEPE/SUI сутки висели −8…−9% в падении и правилом «без встречных» не пускали тренд в шорт.
            # По умолчанию выключено: включается GRID_DESK_CLOSE=on в config/settings.env только по «да» Станислава.
            if self.desk and ctx is not None and os.getenv("GRID_DESK_CLOSE", "off").lower() in ("on", "yes", "1"):
                q = ctx.account.sleeves[self.name].pos(coin).qty
                if q and (q > 0) != (self.desk > 0):
                    ctx.account.close(self.name, coin, hist[-1].close,
                                      f"сетка: режим рынка — {'рост' if self.desk > 0 else 'падение'}, "
                                      f"закрываю лоты против режима")
                    if not ctx.account.sleeves[self.name].pos(coin).qty:
                        self.st[coin]["lots"] = []
                        self.st[coin].pop("nb", None)
        elif self.reg_fast:
            reg = self._fast_regime(hist, coin)
            s = self.st[coin]
            if reg:
                s["want"] = reg
            if self._flip(coin, ctx, reg, "сетка"):
                s["lots"] = []
                s.pop("nb", None)
        elif self.two_sided:
            self.st[coin]["want"] = -1 if self._slow_regime(hist) < 0 else 1

    def _range_side(self, hist, coin: str | None = None) -> int:
        """Сторона сетки в боковике (GRID_RANGE):
        neutral (с 01.12, Mercury 2.0) — как у маркетмейкеров и фондов относительной стоимости: в боковике у рынка нет
          направления, значит и портфель сетки нейтрален. Монеты ранжируются по силе за 3 дня: сильная половина —
          лонг-сетка, слабая — шорт-сетка. Перекос портфеля ≈ 0, мозгу нечего резать (было: все монеты в шорт →
          312 отказов «перекос в одну сторону», капитал простаивал);
        slow — медленный режим своей монеты (50 дней); fast — цена к EMA 3 дня."""
        mode = getattr(self, "range_mode", None) or os.getenv("GRID_RANGE", "neutral")
        if mode == "neutral" and coin is not None and len(hist) >= 73:
            if not hasattr(self, "_rs"):
                self._rs = {}
            self._rs[coin] = hist[-1].close / hist[-73].close - 1
            rs = _same_market(self._rs, self.coins, coin)   # 04.12: рейтинг силы только внутри своего рынка
            if len(rs) >= 2:
                order = sorted(rs, key=lambda c: rs[c], reverse=True)
                i, n = order.index(coin), len(order)
                # 03.12: при слабой ширине мозг режет лонги сетки (37 отказов за час), а «сильная половина» тоже падает —
                # капитал простаивает. Запрет стороны только с заменой: монета сама падает за 3 дня → её сетка в шорт
                # (с рынком), растущая против рынка остаётся лонгом. Широкий рост — зеркально. GRID_BREADTH_FLIP.
                if os.getenv("GRID_BREADTH_FLIP", "off").lower() in ("on", "1", "yes"):
                    up = sum(1 for v in rs.values() if v > 0) / n
                    if up <= 0.3 and rs[coin] < 0:
                        return -1
                    if up >= 0.7 and rs[coin] > 0:
                        return 1
                if n % 2 and i == n // 2:          # средняя монета при нечётном числе — по своему ходу
                    return 1 if rs[coin] >= 0 else -1
                return 1 if i < n // 2 else -1
        if mode == "edge" and len(hist) >= 168:
            # 02.12 копия grid_edge: в коридоре у дна покупают, у потолка продают — сторона по месту в коридоре 7 дней
            hs = hist[-168:]
            hi, lo = max(b.high for b in hs), min(b.low for b in hs)
            if hi > lo:
                return 1 if (hist[-1].close - lo) / (hi - lo) < 0.5 else -1
        if mode == "fast" and len(hist) >= 80:
            cl = [b.close for b in hist[-216:]]
            k, e = 2 / 73, cl[0]
            for x in cl[1:]:
                e += k * (x - e)
            return 1 if cl[-1] > e else -1
        return -1 if market_regime(hist) < 0 else 1

    def guard_stop(self, coin, qty):
        lots = self.st.get(coin, {}).get("lots") or []
        if not (self.stop and lots and qty):
            return None
        d = 1 if qty > 0 else -1
        worst = min(x[0] for x in lots) if d > 0 else max(x[0] for x in lots)
        return worst * (1 - d * self.stop)

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        acc = ctx.account
        if self.side and not getattr(self, "mkt_flip_h", 0):
            # 04.12 чекап 11:00 NY (sch_grid_short ×85 «открывает только шорт»): после перезапуска «want» ещё не задан
            # часовым шагом, по умолчанию был лонг — сетка всегда-в-шорт слала лонг-лоты до первого on_hour
            s["want"] = self.side
        lots = s.setdefault("lots", [])
        if lots:
            # аудит 01.12: позицию могли закрыть или урезать снаружи (стоп-дублёр, Центр, книга ситуаций, сценарии),
            # а лоты остались. Тогда продажа «лота» по цели продавала больше, чем есть, и открывала встречную
            # позицию без стопа (на арене 25 таких сделок). Лоты всегда сверяем с настоящей позицией.
            held = acc.sleeves[self.name].pos(coin).qty
            d0 = s.get("side", 1)
            have = abs(held) if held and (held > 0) == (d0 > 0) else 0.0
            if have <= 1e-12:
                lots.clear()
                s.pop("nb", None)
            elif sum(x[1] for x in lots) > have * (1 + 1e-9):
                lots.sort(key=lambda x: x[0] * d0, reverse=True)      # как быстрая ступень: дальние лоты считаем закрытыми
                keep, left = [], have
                for bp, q in lots:
                    if left <= 1e-12:
                        break
                    keep.append([bp, min(q, left)])
                    left -= min(q, left)
                lots[:] = keep
        if ctx.now < s.get("cool_until", 0) and not lots:
            return
        if not lots and s.get("want", 1) != s.get("side", 1):
            s["side"] = s.get("want", 1)
            s.pop("nb", None)
        d = s.get("side", 1)
        # 04.12: свой шаг инструмента (запасные инструменты сетки в шоке — золото, валюта: 2% у них не случается)
        st = self.step_of(coin)
        if "nb" not in s:
            fs = st if self.first_step is None else self.first_step
            s["nb"] = bar.open * (1 - d * fs)
        lot_usd = self.alloc(ctx) * ctx.mult / self.levels
        pen = fill_pen()
        for a, b in path(bar, d):
            adverse = b < a if d > 0 else b > a
            if adverse:
                # v1.11: если режим рынка сменился против стороны сетки, новых лотов не берём, только закрываем старые
                while (ctx.can_open and s.get("want", d) == d
                       and (s["nb"] * (1 - pen) >= b if d > 0 else s["nb"] * (1 + pen) <= b)
                       and len(lots) < self.levels and lot_usd > 1):
                    px = min(s["nb"], a) if d > 0 else max(s["nb"], a)   # цена проскочила уровень: по текущей
                    # 02.12 «весь депозит работает»: в боковике отдела режима стартовая позиция сетки — start_lots лотов
                    # (как у маркетмейкера: стартовый запас у рынка, дальше шагами). 1 лот из 10 держал 12% капитала.
                    k = max(1, int(getattr(self, "start_lots", 1) or 1)) if not lots and getattr(self, "desk", None) == 0 else 1
                    acc.fill(self.name, coin, d * lot_usd * k / px, px, True,
                             f"сетка {'лонг' if d > 0 else 'шорт'}: цена {px:.6g} на шаг {'−' if d > 0 else '+'}{st:.0%}, "
                             f"лот {len(lots) + 1} из {self.levels}" + (f" (стартовый ×{k})" if k > 1 else ""), edge=st)
                    if abs(acc.last_filled) <= 0:
                        break                      # мозг отказал: ждём следующей свечи
                    lots.append([px, abs(acc.last_filled)])
                    s["nb"] = px * (1 - d * st)
                if self.stop and lots:
                    worst = min(x[0] for x in lots) if d > 0 else max(x[0] for x in lots)
                    stop_px = worst * (1 - d * self.stop)
                    if (b <= stop_px) if d > 0 else (b >= stop_px):
                        acc.close(self.name, coin, stop_px, f"сетка: СТОП {self.stop:.0%} за последним лотом")
                        lots.clear()
                        s.pop("nb", None)
                        s["cool_until"] = ctx.now + self.cool
                        return
            else:
                keep = []
                ta = getattr(self, "tp_atr", 0) * s.get("atr", 0.0)
                for bp, q in lots:
                    tp = bp * (1 + d * st)
                    if ta > 0:
                        tp = bp + d * min(st * bp, ta)
                    if (tp * (1 + pen) <= b) if d > 0 else (tp * (1 - pen) >= b):
                        acc.fill(self.name, coin, -d * q, tp, True, f"grid {'sell +' if d > 0 else 'buy −'}{st:.0%}")
                    else:
                        keep.append([bp, q])
                lots[:] = keep
                if d > 0:
                    ref = b if not keep else min(x[0] for x in keep)
                    s["nb"] = max(s["nb"], ref * (1 - st))
                else:
                    ref = b if not keep else max(x[0] for x in keep)
                    s["nb"] = min(s["nb"], ref * (1 + st))


def _coin_cap_usd(ctx) -> float:
    """Место одной монеты при доведении до цели: ≤ TREND_COIN_CAP (30%) капитала счёта, как у CTA ядра (arena.size_usd)."""
    try:
        eq = max(float(ctx.account.equity(ctx.prices) or 0.0), 0.0)
    except Exception:  # noqa: BLE001
        return float("inf")
    return eq * float(os.getenv("TREND_COIN_CAP", "0.3") or 0.3)


class BreakoutBot(Bot):
    """Медленный пробой: лонг при пробое 5-дневного максимума, выход при пробое 2-дневного минимума.
    С v1.9 в падении зеркально: шорт при пробое 5-дневного минимума, выход при пробое 2-дневного максимума."""
    name = "breakout"

    def __init__(self, coins, n_in=120, n_out=48, two_sided=True):
        super().__init__(coins)
        self.n_in, self.n_out, self.two_sided = n_in, n_out, two_sided

    # 04.12 правило 12. Как у фондов («черепахи», CTA): вход целиком на пробое канала. Наша скорость: пробой видим
    # в ту же минуту, а закрепление за уровнем — на закрытии часа. Наш гибрид — вход частями: доля BRK_STARTER на
    # минутном пробое, остаток — на закрытии часа, если цена закрепилась за уровнем; ложный пробой стоит долю риска.
    # 0 — выкл (как было).
    @staticmethod
    def _starter() -> float:
        try:
            return min(max(float(os.getenv("BRK_STARTER", "0") or 0), 0.0), 0.9)
        except ValueError:
            return 0.0

    def _confirm_add(self, coin, hist, ctx):
        s = self.st[coin]
        ad = s.pop("add", None)
        if not ad or not hist:
            return
        acc = ctx.account
        q = acc.sleeves[self.name].pos(coin).qty
        c = hist[-1].close
        if not q or (q > 0) != (ad["d"] > 0) or not ctx.can_open or (c - ad["lvl"]) * ad["d"] <= 0:
            return                                    # пробой не закрепился за час — остаёмся пробной долей
        usd, rs = self._cap_by_stop(ctx, c, ad.get("stop"), ad["usd"])
        if usd > 1:
            acc.fill(self.name, coin, ad["d"] * usd / c, c, False,
                     f"пробой: добор — час закрылся за уровнем {ad['lvl']:.6g} (закрепление){rs}", edge=ad.get("edge", 0.0))

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        self._vp_update(coin, hist)
        self._confirm_add(coin, hist, ctx)
        if len(hist) >= self.n_in:
            s["hh"] = max(b.high for b in hist[-self.n_in:])
            s["ll"] = min(b.low for b in hist[-self.n_out:])
            s["ll5"] = min(b.low for b in hist[-self.n_in:])
            s["hh2"] = max(b.high for b in hist[-self.n_out:])
            if self._chand_k() and len(hist) >= 15:
                # 05.12 сервер (SOL шорт 62,24 → 55,07, стоп 69,24): 3 ДНЕВНЫХ ATR (часовой × √24) в обвале не тянули
                # люстру ближе канала никогда. Пробой торгует часовыми свечами — люстра в часовых ATR (BRK_CHAND_SCALE=
                # hour, по умолчанию); «day» — прежняя дневная шкала.
                sc = 24 ** 0.5 if os.getenv("BRK_CHAND_SCALE", "hour").lower() == "day" else 1.0
                s["atr"] = sum(max(b.high, p.close) - min(b.low, p.close)
                               for p, b in zip(hist[-15:-1], hist[-14:])) / 14 * sc
            s["reg"] = self._slow_regime(hist) if self.two_sided else 1
            if self.reg_fast:
                s["reg"] = self._fast_regime(hist, coin)
                self._flip(coin, ctx, s["reg"], "пробой")
            if self.desk is not None:
                # v2: входы только по режиму рынка, в боковике новых входов нет; позиция против режима — закрыть
                s["reg"] = self.desk if self.desk else None
                q = ctx.account.sleeves[self.name].pos(coin).qty
                if self.desk and q and (q > 0) != (self.desk > 0):
                    ctx.account.close(self.name, coin, hist[-1].close,
                                      f"пробой: режим рынка — {'рост' if self.desk > 0 else 'падение'}, "
                                      f"закрываю позицию против режима")
        self._topup_brk(coin, hist, ctx)

    def _topup_brk(self, coin, hist, ctx) -> None:
        """05.12 аудитор и чекапы (H7): позиция пробоя, открытая до 565 старым размером, при живом режиме в её сторону
        доводится до цели по риску счёта и текущему стопу (люстра/канал) — ребаланс к цели, как у CTA-фондов.
        Позиция < TOPUP_MIN (50%) цели, не чаще раза в TOPUP_H (4) ч; законы режет мозг. TOPUP=off — откат."""
        if not self.risk_acct or os.getenv("TOPUP", "on").lower() in ("off", "no", "0") or not hist or not ctx.can_open:
            return
        s = self.st[coin]
        q = ctx.account.sleeves[self.name].pos(coin).qty
        d = 1 if q > 0 else -1
        if not q or (s.get("reg") or 0) * d <= 0:
            return
        if ctx.now - s.get("topup_t", 0) < float(os.getenv("TOPUP_H", "4") or 4) * 3600:
            return
        px = hist[-1].close
        stop = self._stop_of(coin, q)
        if not stop or (stop - px) * d >= 0:
            return
        # 05.12 сервер 23:00 UTC: стоп пробоя в прибыли (люстра) стоит в 1% от цены — цель по нему выходила $19–23 тыс.
        # на монету (2× счёта). Цель — размер по ВОЛАТИЛЬНОСТИ, а не по защитному стопу: дистанция не меньше
        # TOPUP_MIN_ATR часовых ATR пробоя и не меньше 1%; позиция ≤ TREND_COIN_CAP (30%) счёта, как у CTA ядра.
        dist = max(abs(px - stop), float(os.getenv("TOPUP_MIN_ATR", "3") or 3) * float(s.get("atr") or 0), px * 0.01)
        target, rs = self._cap_by_stop(ctx, px, px + d * dist, float("inf"))
        target = min(target, _coin_cap_usd(ctx))
        have = abs(q) * px
        if not target or target == float("inf") or have >= float(os.getenv("TOPUP_MIN", "0.5") or 0.5) * target:
            return
        s["topup_t"] = ctx.now
        ctx.account.fill(self.name, coin, d * (target - have) / px, px, False,
                         f"пробой: довожу позицию до цели (${have:,.0f} → ${target:,.0f}), режим в её сторону, "
                         f"стоп {stop:.6g} — ребаланс к цели{rs}", edge=abs(px - stop) / px)

    # 05.12 фирменная модель Mercury (разбор упущенной прибыли 04–05.12): стоп пробоя — канал 2 дней, как у «черепах».
    # После обвала канал остаётся далеко (SOL: стоп 70,87 при цене 57, ~$120 риска на одной монете) — бюджет риска
    # занят прибыльной позицией, новых входов нет. Как у CTA (люстра): стоп = экстремум с входа ± BRK_CHAND_ATR ATR,
    # но не дальше канала; назад не отпускается. Освобождает риск и забирает ход. 0 — выкл (как было).
    @staticmethod
    def _chand_k() -> float:
        try:
            return max(float(os.getenv("BRK_CHAND_ATR", "0") or 0), 0.0)
        except ValueError:
            return 0.0

    def _stop_of(self, coin, qty):
        s = self.st.get(coin, {})
        v = s.get("ll") if qty > 0 else s.get("hh2")
        c = s.get("cstop")
        if c and v:
            v = max(v, c) if qty > 0 else min(v, c)
        return v

    def _chand_bar(self, coin, q, bar):
        k = self._chand_k()
        s = self.st[coin]
        if not k or not q or not s.get("atr"):
            s.pop("cpk", None), s.pop("cstop", None)
            return
        pk = s.get("cpk")
        pk = (max(pk, bar.high) if q > 0 else min(pk, bar.low)) if pk else (bar.high if q > 0 else bar.low)
        s["cpk"] = pk
        c = pk - k * s["atr"] if q > 0 else pk + k * s["atr"]
        prev = s.get("cstop")
        if prev:
            c = max(c, prev) if q > 0 else min(c, prev)
        # 05.12 пол люстры — безубыток: ход в нашу сторону ≥ BRK_BE_ATR (2) часовых ATR от средней — стоп не хуже
        # входа ± 0,2% (как у CTA: после 2–3 ATR хода позиция не может уйти в минус). 0 — выкл.
        avg = getattr(getattr(self, "_avg", {}), "get", lambda *_: None)(coin)
        be_k = _f_brk("BRK_BE_ATR", 2.0)
        if avg and be_k > 0 and (pk - avg) * (1 if q > 0 else -1) >= be_k * s["atr"]:
            be = avg * (1.002 if q > 0 else 0.998)
            c = max(c, be) if q > 0 else min(c, be)
        s["cstop"] = c

    def guard_stop(self, coin, qty):
        v = self._stop_of(coin, qty)
        return float(v) if v else None

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        if "hh" not in s:
            return
        acc = ctx.account
        q = acc.sleeves[self.name].pos(coin).qty
        reg = s.get("reg", 1)
        if self.desk is not None:
            # 03.12: режим берём живым от отдела, а не из последнего закрытия часа монеты — иначе после смены режима
            # пробой ждал до часа следующей свечи (10:00 режим «падение», а пробой до 11:00 считал боковик)
            reg = self.desk or None
        if reg is None:                        # v2, боковик: только выходы
            reg = 1 if q > 0 else (-1 if q < 0 else 0)
            if not q:
                return
        if q:
            self.__dict__.setdefault("_avg", {})[coin] = acc.sleeves[self.name].pos(coin).avg
        self._chand_bar(coin, q, bar)
        if q > 0 and bar.low < self._stop_of(coin, q):
            lv = self._stop_of(coin, q)
            acc.close(self.name, coin, min(lv, bar.open), "breakout exit: 2-day low" if lv == s["ll"] else
                      "breakout exit: люстра (стоп за пиком)")
        elif q < 0 and bar.high > (self._stop_of(coin, q) or float("inf")):
            lv = self._stop_of(coin, q)
            acc.close(self.name, coin, max(lv, bar.open), "breakout exit: 2-day high" if lv == s.get("hh2") else
                      "breakout exit: люстра (стоп за дном)")
        elif q == 0 and ctx.can_open and reg >= 0 and bar.high > s["hh"]:
            px = max(s["hh"], bar.open)
            k, vp = self._vp(coin)
            usd, rs = self._risk_usd(ctx, px, s.get("ll"), self.alloc(ctx) * ctx.mult * k)
            usd, rs2 = self._cap_by_stop(ctx, px, s.get("ll"), usd)
            vp += rs + rs2
            st = self._starter()
            if usd > 1:
                acc.fill(self.name, coin, usd * (st or 1.0) / px, px, False,
                         f"пробой: цена {px:.6g} выше максимума 5 дней {s['hh']:.6g}{vp}"
                         + (f"; пробная доля {st:.0%}, добор на закреплении часа" if st else ""),
                         edge=max(s["hh"] - s["ll"], 0.0) / px)
                if st and acc.last_filled:
                    s["add"] = {"d": 1, "lvl": s["hh"], "usd": usd * (1 - st), "stop": s.get("ll"),
                                "edge": max(s["hh"] - s["ll"], 0.0) / px}
                s["hh"] = float("inf")  # не входим повторно до пересчёта на закрытии часа
        elif q == 0 and ctx.can_open and reg < 0 and bar.low < s.get("ll5", 0.0):
            px = min(s["ll5"], bar.open)
            k, vp = self._vp(coin)
            usd, rs = self._risk_usd(ctx, px, s.get("hh2"), self.alloc(ctx) * ctx.mult * k)
            usd, rs2 = self._cap_by_stop(ctx, px, s.get("hh2"), usd)
            vp += rs + rs2
            st = self._starter()
            if usd > 1:
                acc.fill(self.name, coin, -usd * (st or 1.0) / px, px, False,
                         f"пробой вниз: цена {px:.6g} ниже минимума 5 дней {s['ll5']:.6g}, шорт{vp}"
                         + (f"; пробная доля {st:.0%}, добор на закреплении часа" if st else ""),
                         edge=max(s["hh2"] - s["ll5"], 0.0) / px)
                if st and acc.last_filled:
                    s["add"] = {"d": -1, "lvl": s["ll5"], "usd": usd * (1 - st), "stop": s.get("hh2"),
                                "edge": max(s["hh2"] - s["ll5"], 0.0) / px}
                s["ll5"] = 0.0


class LadderBot(Bot):
    """Безопасная лесенка: изолированно по монете, ≤5 доборов ×1.3 через 2.5%, тейк +0.8% от средней,
    стоп 6% ниже последнего добора, пауза монеты ≤1 мин после стопа (было 48 ч), вход только выше 50-дневной средней,
    общий номинал ≤ 3×equity×(плечо), дневной лимит потерь полки −5%."""
    name = "ladder"

    def __init__(self, coins, base=0.15, step=0.025, mult=1.3, nmax=5, tp=0.008, stop=0.06,
                 exp_cap=3.0, day_limit=0.05, cooldown_h=None, ma_hours=1200, two_sided=True, add_brake=0.0):
        super().__init__(coins)
        # 04.12: пауза монеты после стопа лесенки — pauses.AFTER_STOP_S ≤ 1 мин (было 48 ч)
        cooldown_h = pauses.after_stop_s() / 3600 if cooldown_h is None else min(cooldown_h, pauses.after_stop_s() / 3600)
        # 1.12 (арена): «тормоз доборов» — если монета за 4 часа ушла против позиции больше add_brake средних часовых
        # диапазонов, 4 часа не добираем в импульс (30.11 лесенка добирала шорты PEPE/DOGE в рост и взяла стопы). 0 = выкл.
        self.add_brake = add_brake
        self.two_sided = two_sided
        self.base, self.step, self.k_mult, self.nmax, self.tp, self.stop = base, step, mult, nmax, tp, stop
        self.tp_trail = 0.0         # 04.12 У6: цель → скольжение за пиком с отдачей tp_trail (0 — закрыть на цели)
        self.exp_cap, self.day_limit, self.cool, self.ma_hours = exp_cap, day_limit, cooldown_h * 3600, ma_hours
        self.day = {"d": None, "start": None}

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        if getattr(self, "confirm_hour", False) and hist:   # 03.12 вызов №270: сторона последней закрытой часовой свечи
            s["hdir"] = (hist[-1].close > hist[-1].open) - (hist[-1].close < hist[-1].open)
        if self.add_brake and len(hist) > 15 and s.get("d"):
            atr = sum(b.high - b.low for b in hist[-14:]) / 14
            move = hist[-1].close - hist[-5].close
            if atr > 0 and move * s["d"] <= -self.add_brake * atr:
                s["brake_until"] = ctx.now + 4 * 3600
        if self.reg_fast:
            reg = self._fast_regime(hist, coin)
            s["regime"], s["dir"] = reg > 0, reg
            if self._flip(coin, ctx, reg, "лесенка"):
                cu = s.get("cool_until", 0)
                s.clear()
                s.update(cool_until=cu, regime=reg > 0, dir=reg)
            return
        if getattr(self, "range_neutral", False) and self.desk == 0 and len(hist) >= 73:
            # 02.12 книга режимов (боковик, основной): у рынка нет направления — как нейтральная сетка: сильная половина
            # монет за 3 дня — лонг-лесенка, слабая — шорт. Фильтры мозга (BTC, азбука, план) решают дальше.
            if not hasattr(self, "_rs"):
                self._rs = {}
            self._rs[coin] = hist[-1].close / hist[-73].close - 1
            rs = _same_market(self._rs, self.coins, coin)   # 04.12: рейтинг силы только внутри своего рынка
            if len(rs) >= 2:
                order = sorted(rs, key=lambda c: rs[c], reverse=True)
                i, n = order.index(coin), len(order)
                # 03.12: при слабой ширине мозг режет лонги сетки (37 отказов за час), а «сильная половина» тоже падает —
                # капитал простаивает. Запрет стороны только с заменой: монета сама падает за 3 дня → её сетка в шорт
                # (с рынком), растущая против рынка остаётся лонгом. Широкий рост — зеркально. GRID_BREADTH_FLIP.
                if os.getenv("GRID_BREADTH_FLIP", "off").lower() in ("on", "1", "yes"):
                    up = sum(1 for v in rs.values() if v > 0) / n
                    if up <= 0.3 and rs[coin] < 0:
                        return -1
                    if up >= 0.7 and rs[coin] > 0:
                        return 1
                d = (1 if rs[coin] >= 0 else -1) if (n % 2 and i == n // 2) else (1 if i < n // 2 else -1)
                if s.get("k") and s.get("d") and s["d"] != d:
                    d = s["d"]                          # открытую лесенку доводим в её сторону
                s["regime"], s["dir"] = d > 0, d
                s["why"] = (f"монета в {'сильной' if d > 0 else 'слабой'} половине за 3 дня "
                            f"({rs[coin]:+.1%}, боковик: рыночно-нейтральная лесенка)")
                return
        if self.mkt_override:
            s["regime"], s["dir"] = self.mkt_override > 0, self.mkt_override
            s["why"] = f"сторона от отдела режима рынка ({'рост' if self.mkt_override > 0 else 'падение'})"
        elif len(hist) >= self.ma_hours:
            ma = sum(b.close for b in hist[-self.ma_hours:]) / self.ma_hours
            s["regime"] = hist[-1].close > ma
            s["why"] = f"цена {'выше' if s['regime'] else 'ниже'} {self.ma_hours // 24}-дневной средней"
            # v1.9: в падении лесенка работает зеркально (шорт, доборы на росте, тейк ниже средней)
            s["dir"] = 1 if s["regime"] else (-1 if self.two_sided and market_regime(hist, self.ma_hours) < 0 else 0)
        else:
            s["regime"] = False
            s["dir"] = 0

    def _day_ok(self, ctx):
        eq = ctx.account.sleeves[self.name].equity(ctx.prices)
        d = ctx.now // 86400
        if self.day["d"] != d:
            self.day = {"d": d, "start": eq}
        return eq >= self.day["start"] * (1 - self.day_limit)

    def guard_stop(self, coin, qty):
        s = self.st.get(coin, {})
        if not (qty and s.get("last") and (s.get("k", 0) >= self.nmax or s.get("capped"))):
            return None
        return s["last"] * (1 - (1 if qty > 0 else -1) * self.stop)

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        acc = ctx.account
        sl = acc.sleeves[self.name]
        p = sl.pos(coin)
        if p.qty == 0:
            s.pop("k", None)
            d = s.get("dir", 1 if s.get("regime") else 0)
            if not (d and ctx.can_open and ctx.now >= s.get("cool_until", 0) and self._day_ok(ctx)):
                s.pop("lim", None)
                return
            if os.getenv("LADDER_ALIGN", "on").lower() not in ("off", "no", "0"):
                # 03.12: мозг запрещает встречные позиции разных ботов по монете (PR #170) — лесенка слала заявку против
                # сетки, получала «конфликт» (37 отказов за час), и её доля капитала стояла. Теперь до заявки: другие боты
                # держат монету в другую сторону — в боковике (рыночно-нейтральная лесенка) идём их стороной, иначе ждём.
                others = sum(x.pos(coin).qty for b, x in acc.sleeves.items() if b != self.name)
                if others * d < 0:
                    if getattr(self, "range_neutral", False) and self.desk == 0:
                        d = 1 if others > 0 else -1
                        if not str(s.get("why", "")).startswith("сторона сетки"):
                            s["why"] = f"сторона сетки по монете (встречные позиции запрещены), {s.get('why') or 'боковик'}"
                    else:
                        s.pop("lim", None)
                        return
            if getattr(self, "confirm_hour", False) and s.get("hdir", 0) != d:
                # 03.12 (вызов №270: 19 входов лесенки арены за 7 дней «цена сразу пошла против», −$58.67):
                # тень ждёт подтверждения — последний закрытый час в сторону сделки. Только копия арены ladder_confirm.
                s.pop("lim", None)
                return
            n0 = self.base * self.alloc(ctx) * ctx.mult
            if n0 <= 1 or sl.notional(ctx.prices) + n0 > self.exp_cap * ctx.mult * sl.equity(ctx.prices):
                s.pop("lim", None)
                return
            # v1.8: старт лимитной заявкой (мейкер) по цене закрытия прошлой минуты, а не по рынку.
            # Не исполнилась — переставляем на новую цену. Так вход дешевле в 2,5 раза и без проскальзывания.
            lim = s.get("lim")
            if lim is None or (bar.low > lim if d > 0 else bar.high < lim):
                s["lim"] = bar.close
                return
            px = lim
            s.pop("lim", None)
            acc.fill(self.name, coin, d * n0 / px, px, True,
                     f"лесенка {'лонг' if d > 0 else 'шорт'}: старт лимиткой, цена {px:.6g}, "
                     f"{s.get('why') or 'сторона по режиму'}", edge=self.tp)
            if abs(acc.last_filled) <= 0:
                return
            s.update(k=0, d=d, n0=abs(acc.last_filled) * px, next=px * (1 - d * self.step_of(coin)), last=px)
        d = s.get("d", 1 if p.qty > 0 else -1)
        for a, b in path(bar):
            if p.qty == 0:
                break
            if self.tp_trail and "tpk" in s:            # 04.12 У6: после цели — только скольжение, без доборов
                s["tpk"] = max(s["tpk"], b) if d > 0 else min(s["tpk"], b)
                floor = p.avg * (1 + d * self.tp * 0.5)          # не меньше половины цели
                exit_px = s["tpk"] * (1 - d * self.tp_trail)
                exit_px = max(exit_px, floor) if d > 0 else min(exit_px, floor)
                if (b <= exit_px) if d > 0 else (b >= exit_px):
                    gain = (exit_px / p.avg - 1) * d
                    acc.close(self.name, coin, exit_px, f"ladder take→скольжение: +{gain:.2%} (пик "
                              f"{s['tpk']:.6g}, отдача {self.tp_trail:.1%})", maker=False)
                    cu, regime, dr = s.get("cool_until", 0), s.get("regime"), s.get("dir")
                    s.clear()
                    s.update(cool_until=cu, regime=regime, dir=dr)
                    break
                continue
            if (b < a) if d > 0 else (b > a):          # цена идёт против позиции: доборы и стоп
                while (s["k"] < self.nmax and not s.get("capped") and ctx.now >= s.get("brake_until", 0)
                       and ((b <= s["next"]) if d > 0 else (b >= s["next"]))):
                    px = min(s["next"], a) if d > 0 else max(s["next"], a)   # проскочили уровень: берём по рынку
                    add = s["n0"] * self.k_mult ** (s["k"] + 1)
                    if sl.notional(ctx.prices) + add > self.exp_cap * ctx.mult * sl.equity(ctx.prices):
                        s["capped"] = True         # доборов больше не будет: стоп включается сразу
                        break
                    acc.fill(self.name, coin, d * add / px, px, True,
                             f"лесенка: добор {s['k'] + 1} из {self.nmax}, цена {px:.6g} на {self.step_of(coin):.1%} "
                             f"{'ниже' if d > 0 else 'выше'} прошлой", edge=self.tp + self.step_of(coin))
                    if abs(acc.last_filled) <= 0:
                        s["capped"] = True         # мозг не дал добрать: стоп включается сразу
                        break
                    s["k"] += 1
                    s["last"] = px
                    s["next"] = px * (1 - d * self.step_of(coin))
                stop_px = s["last"] * (1 - d * self.stop)
                if (s["k"] >= self.nmax or s.get("capped")) and ((b <= stop_px) if d > 0 else (b >= stop_px)):
                    acc.close(self.name, coin, stop_px, f"лесенка: СТОП {self.stop:.0%} от последнего добора")
                    s.clear()
                    s["cool_until"] = ctx.now + self.cool
                    break
            else:
                tp_px = p.avg * (1 + d * self.tp)
                if self.tp_trail and ((b >= tp_px) if d > 0 else (b <= tp_px)) and "tpk" not in s:
                    # 04.12 устав У6 «прибыль скользит»: цель не закрывает, а включает слежение за пиком
                    s["tpk"] = b
                    continue
                if (b >= tp_px) if d > 0 else (b <= tp_px):
                    acc.close(self.name, coin, tp_px, f"ladder take {self.tp:.1%}", maker=True)
                    cu, regime, dr = s.get("cool_until", 0), s.get("regime"), s.get("dir")
                    s.clear()
                    s.update(cool_until=cu, regime=regime, dir=dr)


class TrendBot(Bot):
    """Тренд EMA 20/50 на 4-часовых свечах, лонг и шорт, стоп 2 ATR от входа (до следующего разворота)."""
    name = "trend"

    def __init__(self, coins, fast=20, slow=50, atr_n=14, stop_atr=2.0, strong_atr=1.0, limit_wait=3600, be_atr=0.0):
        super().__init__(coins)
        self.fast, self.slow, self.atr_n, self.stop_atr = fast, slow, atr_n, stop_atr
        self.strong_atr, self.limit_wait = strong_atr, limit_wait
        self.be_atr = be_atr        # 0 = выключено (исследование 28.11: перенос стопа в безубыток)   # v1.8: когда входить по рынку; сколько ждать лимитку
    # 04.12 устав пула У6 «прибыль скользит» (charter.py): выход как у CTA (AHL, «черепахи») — стоп идёт за пиком на
    # chand_atr ATR (люстра), назад не отпускается; разворот по теханализу (часовое закрытие по другую сторону EMA20)
    # сжимает его до chand_tight ATR. Безубыток на +1R не ставится — он режет хвост прибыли. 0 — выкл (основной как был).
    chand_atr: float = 0.0
    chand_tight: float = 1.5

    @staticmethod
    def _ema(xs, n):
        k = 2 / (n + 1)
        e = xs[0]
        for x in xs[1:]:
            e = x * k + e * (1 - k)
        return e

    def on_hour(self, coin, hist, ctx):
        self._vp_update(coin, hist)
        if self.chand_atr and len(hist) >= 21:    # 04.12 У6: разворот по теханализу — закрытие часа против EMA20
            st = self.st.setdefault(coin, {})
            q = ctx.account.sleeves[self.name].pos(coin).qty
            ema = self._ema([b.close for b in hist[-60:]], 20)
            st["rev"] = bool(q) and (hist[-1].close - ema) * (1 if q > 0 else -1) < 0
        if len(hist) >= 73:                       # Mercury 2.0: ширина рынка за 3 дня по всем монетам бота
            self.__dict__.setdefault("_r3", {})[coin] = hist[-1].close / hist[-73].close - 1
        if (hist[-1].t + 3600) % 14400:
            if self._early_frac():
                self._early_hour(coin, hist, ctx)
            if self.retry_1h:
                self._retry_hour(coin, hist, ctx)
            return  # полный пересчёт только на закрытии 4-часовой свечи
        bars4 = self._bars4(hist)
        if len(bars4) < self.slow * 3:
            return
        closes = [b[2] for b in bars4[-self.slow * 6:]]
        sig = 1 if self._ema(closes, self.fast) > self._ema(closes, self.slow) else -1
        rmode = ("off" if getattr(self, "range_off", False) else "half" if getattr(self, "range_half", False)
                 else getattr(self, "range_mode", None) or os.getenv("TREND_RANGE", "on").strip().lower())
        if self.desk == 0 and rmode == "off" and ctx.can_open:
            # 01.12 чекап (арена, копия trend_rangeoff): в боковике тренд новых входов не открывает — пилит
            ctx = Ctx(ctx.account, ctx.prices, ctx.mult, False, ctx.now)
        elif self.desk == 0 and rmode == "market" and ctx.can_open:
            # Mercury 2.0 «рынок решает»: в боковике вход только по ходу рынка (средний ход монет бота за 3 дня);
            # 01.12 арена: шорты тренда на растущем рынке −$2 066 при нуле прибыльных
            r3 = [v for c, v in (getattr(self, "_r3", None) or {}).items() if c in self.coins]
            mk = (1 if sum(r3) / len(r3) > 0 else -1) if len(r3) >= 2 else 0
            if mk and sig != mk:
                ctx = Ctx(ctx.account, ctx.prices, ctx.mult, False, ctx.now)
        elif self.desk == 0 and rmode == "half":
            # Mercury 2.0 (как Man AHL / Winton: размер тренда от силы тренда): в боковике новые входы вполовину
            ctx = Ctx(ctx.account, ctx.prices, ctx.mult * 0.5, ctx.can_open, ctx.now)
        if self.desk and self.desk != sig and ctx.can_open and not self._own_trend(hist, sig):
            # v2: вход против режима рынка не открываем (выход по развороту работает как раньше);
            # 04.12 TREND_DECOUPLE: монета в сильном собственном тренде по сигналу — её рынок, не BTC (как у CTA)
            ctx = Ctx(ctx.account, ctx.prices, ctx.mult, False, ctx.now)
        atr = sum(h - l for h, l, _ in bars4[-self.atr_n:]) / self.atr_n
        s = self.st[coin]
        acc = ctx.account
        px = hist[-1].close
        ear = s.pop("early", None)
        if ear:
            q = acc.sleeves[self.name].pos(coin).qty
            if ear["sig"] == sig and s.get("sig") != sig and q and (q > 0) == (sig > 0):
                # правило 12: пробная позиция взята за 1–3 ч до закрытия 4ч свечи, сигнал подтвердился — добор
                s.update(sig=sig, stopped=False, atr=atr, sig_px=px)
                s.pop("lim", None)
                s.pop("estop", None)                  # подтвердилось: вся позиция со стопом тренда
                self._enter(coin, hist, ctx, sig, atr, px, bars4, add=True)
                return
            s.pop("estop", None)
            if ear["sig"] != sig and q and (q > 0) == (ear["sig"] > 0):
                acc.close(self.name, coin, px, "тренд: ранний вход не подтвердился на закрытии 4ч свечи — выходим")
                s.pop("entry", None)
                s.pop("cstop", None)
                s.pop("peak", None)
        if s.get("sig") != sig:
            acc.close(self.name, coin, px, "trend reversal")
            s.pop("lim", None)
            s.pop("entry", None)
            s.pop("be", None)
            s.pop("part", None)
            s.pop("cstop", None)
            s.pop("peak", None)
            s.update(sig=sig, stopped=False, atr=atr, sig_px=px)
            self._enter(coin, hist, ctx, sig, atr, px, bars4)
        else:
            s["atr"] = atr
            # 01.12 аудит: вход по сигналу мог не случиться (мозг отказал, пауза после серии убытков, дневной стоп,
            # режим рынка против). Раньше бот молчал до следующего разворота EMA — иногда несколько дней, весь счёт
            # без позиций. Теперь на закрытии каждой 4ч свечи повторяем вход, пока сигнал жив и цена не ушла от цены
            # сигнала дальше 1 ATR (не догоняем рынок). После стопа — ждём разворота, как раньше.
            q = acc.sleeves[self.name].pos(coin).qty
            if (not q and ctx.can_open and not s.get("stopped") and "lim" not in s and "entry" not in s
                    and abs(px - s.get("sig_px", px)) <= atr):
                self._enter(coin, hist, ctx, sig, atr, px, bars4, retry=True)
            elif not q and ctx.can_open and "lim" not in s and self._new_break(bars4, sig, px):
                # 05.12 разбор обвала BTC: после стопа или ухода цены дальше 1 ATR тренд ждал разворота EMA — весь
                # обвал без позиции. Как у «черепах»/AHL: сигнал жив и цена пробила N-свечной канал 4ч по ходу —
                # новый вход со стопом от новой цены
                for k_ in ("entry", "cstop", "peak", "be", "part", "adds", "add_px", "add_for"):
                    s.pop(k_, None)                       # остатки закрытой позиции (стоп оставлял entry)
                s.update(stopped=False, sig_px=px)
                self._enter(coin, hist, ctx, sig, atr, px, bars4, retry=True)
            elif q and (q > 0) == (sig > 0) and ctx.can_open and "entry" in s:
                if not self._topup(coin, hist, ctx, sig, atr, px, bars4, q):
                    self._add(coin, ctx, sig, atr, px)

    def _topup(self, coin, hist, ctx, sig, atr, px, bars4, q) -> bool:
        """05.12 аудитор и чекапы (H7: медиана позиций тренда ядра — 4% цели): позиции, открытые до 565 старым
        размером, стояли крошками при живом сигнале. Как у CTA-фондов (ребаланс к цели по волатильности): позиция
        меньше TOPUP_MIN (50%) цели, сигнал жив — добор до цели по текущему стопу (_enter add=True: не сверх полного
        размера). Не чаще раза в TOPUP_H (4) ч на монету; законы режет мозг. Только рукава с риском от счёта (ядро);
        TOPUP=off — откат."""
        if not self.risk_acct or os.getenv("TOPUP", "on").lower() in ("off", "no", "0") or not atr:
            return False
        s = self.st[coin]
        if ctx.now - s.get("topup_t", 0) < float(os.getenv("TOPUP_H", "4") or 4) * 3600:
            return False
        target, _ = self._cap_by_stop(ctx, px, px - sig * self.stop_atr * atr, float("inf"))
        target = min(target, _coin_cap_usd(ctx))
        have = abs(q) * px
        if not target or have >= float(os.getenv("TOPUP_MIN", "0.5") or 0.5) * target:
            return False
        s["topup_t"] = ctx.now
        self._enter(coin, hist, ctx, sig, atr, px, bars4, add=True)
        return True

    # 05.12 доливки (правило модели «доливка + подтягивающий стоп», Станислав 08:17–08:20 UTC и 18:36 UTC): каждые
    # add_atr ATR хода по позиции — доливка, размер растёт с силой тренда (×1, ×1,5, ×2 — PYR_ADD_STEP), стоп всей
    # позиции подтягивается к цене − stop_atr ATR, после второй доливки — не ниже безубытка всей позиции. Новый риск
    # доливки ≤ закона сделки (1% × trade_k капитала рукава). 0 — выкл.
    adds: int = 0
    add_atr: float = 1.0
    reentry_n: int = 0

    def _new_break(self, bars4, sig, px) -> bool:
        n = int(self.reentry_n or 0)
        if n <= 0 or len(bars4) < n + 1:
            return False
        prev = bars4[-n - 1:-1]
        return px > max(b[0] for b in prev) if sig > 0 else px < min(b[1] for b in prev)

    def _add(self, coin, ctx, sig, atr, px):
        s = self.st[coin]
        if not self.adds or not atr:
            return
        if s.get("add_for") != s["entry"]:
            s.update(add_for=s["entry"], adds=0, add_px=s["entry"])
        n = s.get("adds", 0)
        if n >= self.adds or (px - s.get("add_px", s["entry"])) * sig < self.add_atr * atr:
            return
        acc = ctx.account
        pos = acc.sleeves[self.name].pos(coin)
        new_stop = px - sig * self.stop_atr * atr
        k = 1.0 + float(os.getenv("PYR_ADD_STEP", "0.5") or 0.5) * n
        usd, rs = self._cap_by_stop(ctx, px, new_stop, self.alloc(ctx) * ctx.mult)
        from . import learning
        eq = max(acc.sleeves[self.name].equity(ctx.prices), 0.0)
        law = 0.01 * learning.trade_k() * eq / (self.stop_atr * atr / px)
        usd = min(usd * k, law)
        s["add_px"] = px
        if usd <= 5:
            return
        acc.fill(self.name, coin, sig * usd / px, px, False,
                 f"тренд: доливка {n + 1} из {self.adds} ×{k:g} на +{self.add_atr:g} ATR хода, стоп всей позиции "
                 f"подтянут{rs}", edge=self.stop_atr * atr / px)
        if not acc.last_filled:
            return
        s["adds"] = n + 1
        avg = acc.sleeves[self.name].pos(coin).avg or px
        if n + 1 >= 2:                              # после второй доливки — вся позиция не хуже безубытка
            be = avg * (1.002 if sig > 0 else 0.998)
            new_stop = max(new_stop, be) if sig > 0 else min(new_stop, be)
        prev = s.get("cstop")
        if prev is not None:
            new_stop = max(new_stop, prev) if sig > 0 else min(new_stop, prev)
        if (px - new_stop) * sig > 0:              # стоп всегда по другую сторону цены
            s["cstop"] = new_stop

    @staticmethod
    def _own_trend(hist, sig) -> bool:
        from . import trendstrength
        if trendstrength.mode() not in ("on", "yes", "1"):
            return False
        d, t = trendstrength.score(hist)
        return d == sig and t >= trendstrength._f("TS_T", trendstrength.TS_T)

    # 04.12 правило 12 «каждая стратегия — наш гибрид». Как у фондов (AHL, Winton): тренд по закрытию 4ч свечи,
    # позиция целиком. Что даёт наша скорость: сигнал EMA видно с каждым часом формирующейся свечи, мы не ждём её
    # закрытия. Наш гибрид — вход частями: пробная доля TREND_EARLY (0,5 = половина) на часовом закрытии, как только
    # формирующаяся 4ч свеча развернула EMA и держит разворот TREND_EARLY_HOURS часов подряд; добор остатка на
    # закрытии 4ч свечи, если разворот подтвердился, иначе пробная доля закрывается (убыток — доля от риска).
    # Стоп прежний (2 ATR 4ч, золотой ≥3 диапазонов) — урок 01–03.12: скорость тренда не в узком стопе, а в раннем входе.
    # 0 — выкл (как было).
    early_frac: float = 0.0                            # основной — из TREND_EARLY (speed_from_env), арена — своё
    retry_1h: bool = False                             # основной — из TREND_RETRY_1H, арена — своё

    early_stop_h: float | None = None                  # узкий стоп пробной доли, часовых диапазонов (None — из env)

    def _early_stop_h(self) -> float:
        v = self.early_stop_h
        if v is None:
            v = os.getenv("TREND_EARLY_STOP_H", "0") or 0
        try:
            return max(float(v), 0.0)
        except ValueError:
            return 0.0

    def _early_frac(self) -> float:
        try:
            return min(max(float(self.early_frac or 0.0), 0.0), 0.9)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def speed_from_env(bot):
        """Основной счёт (engine): настройки скорости тренда из settings.env. Копии арены задают свои атрибутами."""
        try:
            bot.early_frac = float(os.getenv("TREND_EARLY", "0") or 0)
        except ValueError:
            bot.early_frac = 0.0
        rv = os.getenv("TREND_RETRY_1H", "off").strip().lower()
        bot.retry_1h = rv in ("on", "1", "yes", "half")
        # 05.12 (аудитор, двойник ветки скорости trend_retry1h +$103 против +$164 у контроля; Станислав: «доказанные
        # двойники — включай»): «half» — повторный часовой вход половинным размером рядом с трендом ядра (правило 8:
        # при сомнении — меньший размер, а не запрет). Вход на 4ч закрытии — полный, как был.
        bot.retry_k = 0.5 if rv == "half" else 1.0
        return bot

    @staticmethod
    def _bars4(hist, partial: bool = False):
        bars4 = []
        for i in range(len(hist) - 1, -1, -1):
            if hist[i].t % 14400 == 0 and (i + 4 <= len(hist) or (partial and not bars4)):
                chunk = hist[i:i + 4]
                bars4.append((max(b.high for b in chunk), min(b.low for b in chunk), chunk[-1].close))
        bars4.reverse()
        return bars4

    def _retry_hour(self, coin, hist, ctx):
        """Правило 12: несостоявшийся вход (мозг отказал, пауза, дневной стоп) повторяем каждый час, а не раз в 4 ч,
        пока сигнал жив и цена не ушла от цены сигнала дальше 1 ATR (не догоняем). Вход по рынку не форсируем —
        обычный путь _enter (лимитка или рынок по силе хода)."""
        s = self.st[coin]
        sig, atr = s.get("sig"), s.get("atr")
        if (not sig or not atr or not ctx.can_open or s.get("stopped") or s.get("early") or "lim" in s
                or "entry" in s or ctx.account.sleeves[self.name].pos(coin).qty):
            return
        if self.desk is not None and self.desk not in (0, sig) and not self._own_trend(hist, sig):
            return
        if self.desk == 0:
            return                                    # боковик: правила входа сложнее (rmode) — только на 4ч закрытии
        px = hist[-1].close
        if abs(px - s.get("sig_px", px)) > atr:
            return
        b4 = self._bars4(hist)
        if len(b4) >= 2:
            rk = float(getattr(self, "retry_k", 1.0) or 1.0)
            if rk < 1:
                ctx = Ctx(ctx.account, ctx.prices, ctx.mult * rk, ctx.can_open, ctx.now)
            self._enter(coin, hist, ctx, sig, atr, px, b4, retry=True)

    def _early_hour(self, coin, hist, ctx):
        s = self.st[coin]
        old = s.get("sig")
        if not old or s.get("early") or not ctx.can_open:
            s.pop("eh", None) if old is None else None
            return
        b4 = self._bars4(hist, partial=True)
        if len(b4) < self.slow * 3:
            return
        closes = [b[2] for b in b4[-self.slow * 6:]]
        prov = 1 if self._ema(closes, self.fast) > self._ema(closes, self.slow) else -1
        if prov == old:
            s.pop("eh", None)
            return
        s["eh"] = s.get("eh", 0) + 1                # часов подряд разворот держится
        try:
            need = int(os.getenv("TREND_EARLY_HOURS", "1") or 1)
        except ValueError:
            need = 1
        if s["eh"] < need:
            return
        acc = ctx.account
        if acc.sleeves[self.name].pos(coin).qty:      # старая позиция ещё жива (её ведёт стоп) — не переворачиваемся
            return
        if self.desk is not None and self.desk != prov and not self._own_trend(hist, prov):
            return                                    # против режима рынка пробную долю не берём (закон)
        atr = sum(h - l for h, l, _ in b4[-self.atr_n:]) / self.atr_n
        px = hist[-1].close
        k, vp = self._vp(coin)
        usd = self.alloc(ctx) * ctx.mult * k
        usd, rs = self._cap_by_stop(ctx, px, px - prov * self.stop_atr * atr, usd)
        usd *= self._early_frac()                     # доля от полного размера (после потолка риска стопа)
        if usd <= 1:
            return
        acc.fill(self.name, coin, prov * usd / px, px, False,
                 f"тренд, ранний вход (наш гибрид): формирующаяся 4ч свеча развернула EMA{self.fast}/{self.slow} "
                 f"{s['eh']} ч подряд, пробная доля {self._early_frac():.0%}, добор на подтверждении; "
                 f"стоп {self.stop_atr:g} ATR = {self.stop_atr * atr:.6g}{vp}{rs}", edge=self.stop_atr * atr / px)
        if acc.last_filled:
            p = acc.sleeves[self.name].pos(coin)
            s.update(early={"sig": prov, "t": hist[-1].t}, entry=p.avg or px, atr=atr, stopped=False)
            s.pop("estop", None)
            k1 = self._early_stop_h()
            if k1 and len(hist) >= 15:
                # 04.12 пункт 1 аудитора: у пробной доли — узкий стоп по часовому диапазону (≈ 2–3 пятнадцатиминутных),
                # ложный разворот режется за минуты; размер прежний (от широкого стопа), значит риск пробной доли меньше.
                a1 = sum(b.high - b.low for b in hist[-14:]) / 14
                e = s["entry"] - prov * k1 * a1
                wide = s["entry"] - prov * self.stop_atr * atr
                if (e - wide) * prov > 0:
                    s["estop"] = e
            s.pop("cstop", None)
            s.pop("peak", None)
            s.pop("be", None)
            s.pop("part", None)

    def _enter(self, coin, hist, ctx, sig, atr, px, bars4, retry=False, add=False):
        s = self.st[coin]
        acc = ctx.account
        if True:
            if ctx.can_open:
                k, vp = self._vp(coin)
                usd = self.alloc(ctx) * ctx.mult * k
                usd, rs = self._cap_by_stop(ctx, px, px - sig * self.stop_atr * atr, usd)
                vp += rs
                if add:                               # добор до полного размера, не сверх него
                    have = abs(acc.sleeves[self.name].pos(coin).qty) * px
                    usd = max(usd - have, 0.0)
                if usd > 1:
                    why = (f"тренд: EMA{self.fast} {'выше' if sig > 0 else 'ниже'} EMA{self.slow} на 4ч, "
                           f"{'лонг' if sig > 0 else 'шорт'}, стоп {self.stop_atr:g} ATR = {self.stop_atr * atr:.6g}{vp}")
                    if retry:
                        why += "; повтор входа: в момент сигнала вход не состоялся"
                    if add:
                        # добор после пробной доли — по рынку сразу (ход уже идёт), стоп от средней цены позиции
                        acc.fill(self.name, coin, sig * usd / px, px, False,
                                 why + "; добор после раннего входа: разворот подтвердился на закрытии 4ч свечи",
                                 edge=self.stop_atr * atr / px)
                        p = acc.sleeves[self.name].pos(coin)
                        if p.qty:
                            s["entry"] = p.avg or px
                        return
                    edge = self.stop_atr * atr / px
                    move = (bars4[-1][2] - bars4[-2][2]) * sig if len(bars4) > 1 else 0.0
                    if move >= self.strong_atr * atr:
                        # сильное движение в нашу сторону: ждать отката дороже комиссии, входим по рынку сразу
                        entry = acc.fill(self.name, coin, sig * usd / px, px, False,
                                         why + f"; сильное движение {move / px:.1%} за 4ч, вход по рынку", edge=edge)
                        if acc.last_filled:
                            s["entry"] = entry
                    else:
                        # обычный сигнал: лимитная заявка по цене закрытия, ждём до часа, потом по рынку
                        s["lim"] = {"usd": usd, "px": px, "until": hist[-1].t + 3600 + self.limit_wait,
                                    "why": why, "edge": edge}

    def _work_limit(self, coin, bar, ctx):
        s = self.st[coin]
        lim = s.get("lim")
        if not lim:
            return
        sig = s.get("sig", 0)
        touched = bar.high >= lim["px"] if sig < 0 else bar.low <= lim["px"]
        if not touched and bar.t + 60 < lim["until"]:
            return
        s.pop("lim")
        if not ctx.can_open:
            return
        px = lim["px"] if touched else bar.close
        why = lim["why"] + ("; лимитная заявка исполнена" if touched else "; лимитка не исполнилась за час, вход по рынку")
        entry = ctx.account.fill(self.name, coin, sig * lim["usd"] / px, px, touched, why, edge=lim["edge"])
        if ctx.account.last_filled:
            s["entry"] = entry

    def guard_stop(self, coin, qty):
        s = self.st.get(coin, {})
        if not (qty and s.get("entry") and s.get("atr")):
            return None
        if s.get("be"):
            return s["entry"] * (1.002 if qty > 0 else 0.998)
        if s.get("early") and s.get("estop"):
            return s["estop"]
        if s.get("cstop"):
            return s["cstop"]
        d = self.stop_atr * s["atr"]
        return s["entry"] - d if qty > 0 else s["entry"] + d

    def _chandelier(self, s, q, bar, stop):
        """Люстра (У6): стоп = пик − k·ATR, не хуже исходного и назад не отпускается; при развороте k сжимается."""
        pk = s.get("peak", s["entry"])
        pk = max(pk, bar.high) if q > 0 else min(pk, bar.low)
        s["peak"] = pk
        k = self.chand_tight if s.get("rev") else self.chand_atr
        c = pk - k * s["atr"] if q > 0 else pk + k * s["atr"]
        prev = s.get("cstop", stop)
        c = max(c, prev, stop) if q > 0 else min(c, prev, stop)
        s["cstop"] = c
        return c

    def on_bar(self, coin, bar, ctx):
        self._work_limit(coin, bar, ctx)
        s = self.st[coin]
        acc = ctx.account
        q = acc.sleeves[self.name].pos(coin).qty
        if not q or "entry" not in s:
            return
        d = self.stop_atr * s["atr"]
        stop = s["entry"] - d if q > 0 else s["entry"] + d
        pa = getattr(self, "part_atr", 0.0)
        if pa and not s.get("part"):
            # 02.12 (вызов №124, арена): «был плюс — не забрали часть» 43 раза за 7 дней. На +part_atr ATR забираем
            # половину лимиткой, остаток — со стопом в безубыток
            tp = s["entry"] + pa * s["atr"] * (1 if q > 0 else -1)
            if (bar.high >= tp) if q > 0 else (bar.low <= tp):
                acc.fill(self.name, coin, -q / 2, tp, True, f"тренд: забираю половину на +{pa:g} ATR, остаток — безубыток")
                s["part"], s["be"] = True, True
                q = acc.sleeves[self.name].pos(coin).qty
                if not q:
                    return
        if s.get("early") and s.get("estop"):
            stop = s["estop"]                         # пробная доля: узкий стоп до подтверждения
        if s.get("part"):
            stop = s["entry"] * (1.002 if q > 0 else 0.998)
        if self.chand_atr:
            stop = self._chandelier(s, q, bar, stop)
        elif s.get("cstop") is not None and self.adds:   # стоп, подтянутый доливкой
            stop = max(stop, s["cstop"]) if q > 0 else min(stop, s["cstop"])
        if self.be_atr:
            # перенос стопа в безубыток (+ запас на комиссии), когда цена ушла в нашу сторону на be_atr ATR
            fav = (bar.high - s["entry"]) if q > 0 else (s["entry"] - bar.low)
            if fav >= self.be_atr * s["atr"]:
                s["be"] = True
            if s.get("be"):
                stop = s["entry"] * (1.002 if q > 0 else 0.998)
        tag = (" (безубыток)" if s.get("be") else
               (" (люстра" + (", разворот" if s.get("rev") else "") + ")") if s.get("cstop") and s["cstop"] != (
                   s["entry"] - d if q > 0 else s["entry"] + d) else "")
        if q > 0 and bar.low <= stop:
            acc.close(self.name, coin, min(bar.open, stop), "trend STOP" + tag)
            s["stopped"] = True
            s.pop("cstop", None), s.pop("peak", None)
        elif q < 0 and bar.high >= stop:
            acc.close(self.name, coin, max(bar.open, stop), "trend STOP" + tag)
            s["stopped"] = True
            s.pop("cstop", None), s.pop("peak", None)
