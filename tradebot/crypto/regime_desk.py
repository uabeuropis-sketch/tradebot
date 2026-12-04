"""Отдел режима рынка (стратегия v2, 01.12.2026): одно определение «куда идёт рынок» на весь основной портфель.

Зачем. До v2 у каждого бота был свой режим (медленная 50-дневная средняя по монете), а 01.12 утром добавили быстрый
поворот по ширине рынка с подтверждением 2 часа. Проверка на годе часовых свечей (6 окон) показала: медленный режим
держит шорты на развороте, а двухчасовой поворот — пила, портфель хуже во всех 6 окнах. Отдел режима — середина:
решение по четырём независимым голосам и смена режима только после суток подтверждения.

Голоса (каждый +1 / −1, медленный режим может дать 0):
  1. BTC выше / ниже EMA 72 часа (3 дня) — быстрый;
  2. BTC выше / ниже EMA 240 часов (10 дней) — средний;
  3. медленный режим BTC: 50-дневная средняя и её наклон за неделю (strategies.market_regime);
  4. ширина рынка: доля монет портфеля выше своей средней за 240 часов (> 60% → +1, < 40% → −1, иначе 0).
Счёт −4…+4. Рост: счёт ≥ +2. Падение: счёт ≤ −2. Иначе боковик (0).
Новый режим включается, только если держится CONFIRM часов подряд (по умолчанию 24).
Шок: BTC за 4 часа прошёл больше 6 средних часовых диапазонов — флаг на сутки (для отчётов и риск-офиса).

Что делают боты с режимом (strategies.py, атрибут desk у бота):
  сетка — сторона по режиму, в боковике по своей монете (обе стороны рынка в портфеле → почти нейтрально);
  пробой — входит только по режиму, в боковике новых входов нет, позицию против нового режима закрывает;
  тренд — входы только по режиму (в боковике — любые).

03.12 вечер (план «до фондов», Г-2 и Г-3; Станислав: «режимы рынка слабые, проверка моделей слабая»).
Как у фондов: режим строят по многим независимым сигналам (тренд, волатильность, позиционирование, потоки), его
точность меряют и от уверенности зависит размер. У нас:
  Г-2 «Широкий режим» — ещё голоса поверх четырёх: 5) волатильность цены (часовая волатильность за сутки выросла в
      1,5 раза к 10-дневной → голос в сторону суточного хода, иначе 0); 6) DVOL опционов Deribit (ожидаемая
      волатильность за сутки +10% при падении BTC → −1, −5% при росте → +1); 7) фандинг BTC/ETH на Hyperliquid
      (толпа в лонгах с плечом выше ~44%/год → −1, в шортах → +1); 8) открытый интерес BTC+ETH за сутки +3% вместе с
      ценой → голос в её сторону (новые деньги подтверждают ход), при падающем интересе 0; 9) потоки ETF и
      10) ликвидации — места готовы, ждут данных (пункты В-3, В-4). Широкий режим считается всегда рядом с базовым и
      пишет свою точность: «чемпион и претендент», как у фондов. Торгует базовый, пока DESK_VOTES=base; на широкий
      основной переходит карточкой, когда его точность за 7 дней лучше базовой.
  Г-3 Точность «прогноз → факт» за 7 дней по каждому часу (горизонт сутки: рост — BTC выше, падение — ниже,
      боковик — ход не больше 2,5%) и ПРЕИМУЩЕСТВО режима: средний ход BTC за сутки в сторону режима на
      направленных часах. Проверка на годе истории: угадывание стороны у направленного режима 45–48% (ниже монетки),
      но средний ход в его сторону положительный (+0,05%/сутки базовый, +0,10% широкий) — тренд зарабатывает на
      размере хода, а не на частоте, как у CTA. Поэтому урезка смотрит на преимущество, а не на процент: за 7 дней
      на ≥48 направленных часах преимущество ≤ 0 — сигнал режима сейчас не работает, conf_mult() = 0,5: книга
      режимов урезает направленные стратегии вдвое и отдаёт долю сетке (regime_book.confidence).
"""
from __future__ import annotations

import os

from .strategies import market_regime

UP_TH = int(os.getenv("DESK_UP_TH", "2"))
EXT_TH = int(os.getenv("DESK_EXT_TH", "3"))           # широкий режим: до 8 голосов с данными, порог 3
ACC_H = 24                                            # горизонт сверки «прогноз → факт», часов
ACC_RANGE = 0.025                                     # боковик верен, если BTC за сутки сходил не больше 2,5%
ACC_DAYS = 7
CONF_MIN_N = int(os.getenv("REGIME_CONF_MIN_N", "48"))
CONF_EDGE = float(os.getenv("REGIME_CONF_EDGE", "0"))   # средний ход BTC за сутки в сторону режима
CONF_CUT = float(os.getenv("REGIME_CONF_CUT", "0.5"))
FUND_HOT = 0.00005                                    # фандинг за час ≈ 44%/год: толпа с плечом
FUND_COLD = -0.00002
EXT_MAX_AGE = 3 * 3600                                # снимок деривативов старше 3 ч — голоса 0
CONFIRM = int(os.getenv("DESK_CONFIRM_H", "24"))
FAST, MID = 72, 240
NAMES = {1: "рост", -1: "падение", 0: "боковик"}


def _ema(xs, n):
    k = 2 / (n + 1)
    e = xs[0]
    for x in xs[1:]:
        e = x * k + e * (1 - k)
    return e


def votes_mode() -> str:
    """base — торгует базовый режим (4 голоса), широкий только считается; ext — торгует широкий (карточкой)."""
    return "ext" if os.getenv("DESK_VOTES", "base").lower() == "ext" else "base"


def _sign(x: float) -> int:
    return 1 if x > 0 else (-1 if x < 0 else 0)


def vol_vote(h: list) -> int:
    """Голос волатильности цены: часовая волатильность за сутки ≥ 1,5× от 10-дневной → в сторону суточного хода."""
    if len(h) < 250:
        return 0
    r = [h[i].close / h[i - 1].close - 1 for i in range(len(h) - 240, len(h)) if h[i - 1].close]
    if len(r) < 48:
        return 0

    def sd(xs):
        m = sum(xs) / len(xs)
        return (sum((x - m) ** 2 for x in xs) / len(xs)) ** 0.5
    s24, s240 = sd(r[-24:]), sd(r)
    if not s240 or s24 < 1.5 * s240:
        return 0
    return _sign(h[-1].close - h[-25].close)


def deriv_votes(ext: dict | None, now_t: float, btc_chg24: float, oi_prev: float | None) -> tuple[dict, float]:
    """Голоса из снимка деривативов (insight.d / derivs.snapshot). Возвращает ({голос: −1/0/+1 или None}, OI сейчас).
    None — нет данных: голос не считается (а не «0 за боковик»)."""
    out = {"DVOL опционов": None, "фандинг толпы": None, "открытый интерес": None,
           "потоки ETF": None, "ликвидации": None}
    oi = 0.0
    if not ext or now_t - float(ext.get("t") or 0) > EXT_MAX_AGE:
        return out, oi
    dv = (ext.get("dvol") or {}).get("BTC") or {}
    if dv.get("dvol") and dv.get("dvol_24h_ago"):
        ch = dv["dvol"] / dv["dvol_24h_ago"] - 1
        out["DVOL опционов"] = -1 if (ch > 0.10 and btc_chg24 < 0) else (1 if (ch < -0.05 and btc_chg24 > 0) else 0)
    hl = ext.get("hl") or {}
    fs = [hl[c]["funding_1h"] for c in ("BTC", "ETH") if c in hl and "funding_1h" in hl[c]]
    if fs:
        f = sum(fs) / len(fs)
        out["фандинг толпы"] = -1 if f > FUND_HOT else (1 if f < FUND_COLD else 0)
    oi = sum(float(hl[c].get("oi_usd") or 0) for c in ("BTC", "ETH") if c in hl)
    if oi and oi_prev:
        ch = oi / oi_prev - 1
        out["открытый интерес"] = _sign(btc_chg24) if ch > 0.03 else 0
    flows = ext.get("etf_flow")                          # В-3: чистый поток ETF BTC+ETH за день, $ (когда появится)
    if flows is not None:
        out["потоки ETF"] = _sign(float(flows)) if abs(float(flows)) > 1e8 else 0
    liq = ext.get("liq") or {}                           # В-4: ликвидации лонгов/шортов за час, $
    if liq.get("long") is not None and liq.get("short") is not None:
        lo, sh = float(liq["long"]), float(liq["short"])
        out["ликвидации"] = -1 if lo > 3 * max(sh, 1.0) else (1 if sh > 3 * max(lo, 1.0) else 0)
    return out, oi


def _step(raw: int, st: int, cand: int, n: int, confirm: int) -> tuple[int, int, int, bool]:
    """Шаг машины подтверждения: (режим, кандидат, часов подтверждения, сменился ли)."""
    if raw == st:
        return st, raw, 0, False
    if raw == cand:
        n += 1
    else:
        cand, n = raw, 1
    if n < confirm:
        return st, cand, n, False
    return raw, raw, 0, True


def hit(state: int, move: float) -> bool:
    if state > 0:
        return move > 0
    if state < 0:
        return move < 0
    return abs(move) <= ACC_RANGE


class RegimeDesk:
    def __init__(self, up_th: int | None = None, confirm: int | None = None):
        self.up_th = up_th if up_th is not None else int(os.getenv("DESK_UP_TH", UP_TH))
        self.confirm = confirm if confirm is not None else int(os.getenv("DESK_CONFIRM_H", CONFIRM))
        self.t = None              # время последней учтённой часовой свечи BTC
        self.state = 0             # действующий режим: +1 рост, −1 падение, 0 боковик
        self.cand, self.cand_n = 0, 0
        self.score = 0
        self.votes: dict = {}
        self.breadth = 0.5
        self.shock_until = 0
        self.since = 0             # когда включился действующий режим
        self.changes: list = []    # последние смены режима (время, режим, счёт, ширина)
        # Г-2: широкий режим (больше голосов) и «теневая» машина второго режима; Г-3: журнал для точности
        self.votes_ext: dict = {}
        self.score_ext, self.n_ext = 0, 4
        self.alt_state, self.alt_cand, self.alt_n = 0, 0, 0   # машина того режима, что сейчас не торгует
        self.oi_hist: list = []    # [(час, OI BTC+ETH $)] за 30 ч — для голоса открытого интереса
        self.track: list = []      # [(час, базовый, широкий, BTC)] за 8 суток — точность «прогноз → факт»

    # ---------- расчёт ----------
    def update(self, hist: dict, coins: list, ext: dict | None = None) -> bool:
        """Пересчитать по закрытым часовым свечам. True — режим сменился. ext — снимок деривативов (необязательно)."""
        h = hist.get("BTC") or []
        if len(h) < MID + 10 or h[-1].t == self.t:
            return False
        self.t = h[-1].t
        cl = [b.close for b in h[-MID * 3:]]
        c = cl[-1]
        v_fast = 1 if c > _ema(cl[-FAST * 3:], FAST) else -1
        v_mid = 1 if c > _ema(cl, MID) else -1
        v_slow = market_regime(h)
        up = n = 0
        for coin in coins:
            hh = hist.get(coin) or []
            if len(hh) >= MID:
                n += 1
                up += hh[-1].close > sum(b.close for b in hh[-MID:]) / MID
        self.breadth = up / n if n else 0.5
        v_br = 1 if self.breadth > 0.6 else (-1 if self.breadth < 0.4 else 0)
        self.votes = {"BTC к EMA 3 дня": v_fast, "BTC к EMA 10 дней": v_mid, "BTC 50 дней": v_slow,
                      "ширина рынка": v_br}
        self.score = v_fast + v_mid + v_slow + v_br
        raw_b = 1 if self.score >= self.up_th else (-1 if self.score <= -self.up_th else 0)
        atr = sum(x.high - x.low for x in h[-24:]) / 24
        if atr and len(h) > 5 and abs(h[-1].close - h[-5].close) > 6 * atr:
            self.shock_until = self.t + 24 * 3600
        # 04.12 пул ботов (ветка «Пересобрать пул ботов»): обвал BTC 03.12 59,3→51,3 тыс. (−13,5% за 8 ч, потом пила
        # ±5% в час) шоком не стал — ход за 4 ч был 5,5 часового диапазона при пороге 6 (диапазон раздувается вместе с
        # обвалом). Сетка, лесенка и DCA арены ловили нож: −$3 500 за 19 ч, в падении до этого +$1 300. Как у риск-деска
        # фондов — второй признак по горизонту 12 ч: ход BTC ≥ SHOCK_MOVE_12H (6%: 14 эпизодов за год, ~раз в месяц).
        # Только ужесточение: шок запрещает входы сетке и возврату к среднему, доли не двигает. 0 — выкл.
        mv12 = float(os.getenv("SHOCK_MOVE_12H", "0.06") or 0)
        hit12 = bool(mv12 and len(h) > 12 and h[-13].close and abs(h[-1].close / h[-13].close - 1) >= mv12)
        if hit12:
            self.shock_until = max(self.shock_until, self.t + 24 * 3600)
        # 04.12 Станислав «паузы недопустимы»: шок держался ровно 24 ч по таймеру, даже когда рынок уже успокоился.
        # Теперь 24 ч — только верхняя граница; шок кончается по условию, как у риск-деска фондов (снятие стресс-режима
        # по реализованной волатильности): последние 6 часов диапазон свечи BTC вернулся к обычному (≤ SHOCK_CALM ×
        # медиана за неделю) и ход за 12 ч меньше половины порога шока.
        calm = float(os.getenv("SHOCK_CALM", "1.3") or 0)
        if calm and self.shock_until > self.t and len(h) >= 48 and not hit12:
            rng = sorted(x.high - x.low for x in h[-168:])
            base = rng[len(rng) // 2]
            last6 = sum(x.high - x.low for x in h[-6:]) / 6
            mv = abs(h[-1].close / h[-13].close - 1) if len(h) > 12 and h[-13].close else 1.0
            if base and last6 <= calm * base and mv < (mv12 or 0.06) / 2 \
                    and abs(h[-1].close - h[-5].close) <= 6 * atr * 0.5:
                self.shock_until = self.t
        # Г-2: широкий режим
        chg24 = h[-1].close / h[-25].close - 1 if h[-25].close else 0.0
        prev = next((v for t, v in reversed(self.oi_hist) if self.t - t >= 23 * 3600), None)
        dv, oi = deriv_votes(ext, self.t, chg24, prev)
        if oi:
            self.oi_hist.append((self.t, oi))
            self.oi_hist = [x for x in self.oi_hist if self.t - x[0] <= 30 * 3600]
        self.votes_ext = {"волатильность цены": vol_vote(h), **dv}
        live = [v for v in self.votes_ext.values() if v is not None]
        self.score_ext = self.score + sum(live)
        self.n_ext = 4 + len(live)
        raw_e = 1 if self.score_ext >= EXT_TH else (-1 if self.score_ext <= -EXT_TH else 0)
        ext_on = votes_mode() == "ext"
        raw, raw_alt = (raw_e, raw_b) if ext_on else (raw_b, raw_e)
        self.alt_state, self.alt_cand, self.alt_n, _ = _step(raw_alt, self.alt_state, self.alt_cand, self.alt_n,
                                                             self.confirm)
        st, self.cand, self.cand_n, changed = _step(raw, self.state, self.cand, self.cand_n, self.confirm)
        if changed:
            self.state, self.since = st, self.t + 3600
            self.changes.append((self.since, st, self.score_ext if ext_on else self.score, round(self.breadth, 2)))
            del self.changes[:-20]
        b, e = (self.alt_state, self.state) if ext_on else (self.state, self.alt_state)
        self.track.append((self.t, b, e, c))
        self.track = [x for x in self.track if self.t - x[0] <= (ACC_DAYS + 1) * 86400 + 3600]
        return changed

    # ---------- Г-3: точность и уверенность ----------
    def accuracy(self, which: str = "active") -> tuple[int, int]:
        """(верно, всего) за ACC_DAYS суток по часам, у которых факт через ACC_H часов уже наступил.
        which: base / ext / active (тот, что торгует)."""
        if which == "active":
            which = votes_mode()
        k = 1 if which == "base" else 2
        if not self.track:
            return 0, 0
        px = {int(x[0]): x[3] for x in self.track}
        last = self.track[-1][0]
        ok = n = 0
        for x in self.track:
            if last - x[0] > ACC_DAYS * 86400 + ACC_H * 3600:
                continue
            fut = px.get(int(x[0] + ACC_H * 3600))
            if fut is None or not x[3]:
                continue
            n += 1
            ok += hit(int(x[k]), fut / x[3] - 1)
        return ok, n

    def edge(self, which: str = "active") -> tuple[float, int]:
        """(средний ход BTC за ACC_H ч в сторону режима, число направленных часов) за ACC_DAYS суток."""
        if which == "active":
            which = votes_mode()
        k = 1 if which == "base" else 2
        if not self.track:
            return 0.0, 0
        px = {int(x[0]): x[3] for x in self.track}
        last = self.track[-1][0]
        sm, n = 0.0, 0
        for x in self.track:
            if not x[k] or last - x[0] > ACC_DAYS * 86400 + ACC_H * 3600:
                continue
            fut = px.get(int(x[0] + ACC_H * 3600))
            if fut is None or not x[3]:
                continue
            sm += int(x[k]) * (fut / x[3] - 1)
            n += 1
        return (sm / n if n else 0.0), n

    def conf_mult(self) -> float:
        """Г-3: множитель направленных стратегий. Преимущество торгующего режима за 7 дней ≤ 0 на ≥48 часах → 0,5."""
        e, n = self.edge()
        return CONF_CUT if n >= CONF_MIN_N and e <= CONF_EDGE else 1.0

    def conf_text(self) -> str:
        def pct(a):
            return f"{a[0]}/{a[1]} ({a[0] / a[1]:.0%})" if a[1] else "фактов ещё нет"
        def ed(w):
            e, n = self.edge(w)
            return f"{e:+.2%} за сутки на {n} ч" if n else "нет направленных часов"
        m = self.conf_mult()
        return (f"Точность режима за 7 дней (через сутки): базовый {pct(self.accuracy('base'))}, широкий "
                f"{pct(self.accuracy('ext'))}; преимущество (ход BTC в сторону режима): базовый {ed('base')}, "
                f"широкий {ed('ext')}; торгует {'широкий' if votes_mode() == 'ext' else 'базовый'}"
                + (f" — преимущества нет, направленные стратегии ×{m:g}" if m < 1 else ""))

    # ---------- текст ----------
    def text(self) -> str:
        vs = ", ".join(f"{k} {'+' if v > 0 else ('−' if v < 0 else '0')}" for k, v in self.votes.items())
        wait = ""
        if self.cand != self.state and self.cand_n:
            wait = f"; к режиму «{NAMES[self.cand]}» {self.cand_n} из {self.confirm} ч подтверждения"
        ve = ", ".join(f"{k} {'+' if v > 0 else ('−' if v < 0 else '0')}" for k, v in self.votes_ext.items()
                       if v is not None)
        miss = [k for k, v in self.votes_ext.items() if v is None]
        ext = (f". Широкий режим: {NAMES[self.alt_state if votes_mode() == 'base' else self.state]} "
               f"(счёт {self.score_ext:+d} из ±{self.n_ext}" + (f": {ve}" if ve else "")
               + (f"; без данных: {', '.join(miss)}" if miss else "") + ")") if self.votes_ext else ""
        return (f"Режим рынка: {NAMES[self.state]} (счёт {self.score:+d} из ±4: {vs}; "
                f"ширина {self.breadth:.0%} монет выше средней за 10 дней{wait}){ext}")

    # ---------- состояние ----------
    def to_dict(self) -> dict:
        return {"t": self.t, "state": self.state, "cand": self.cand, "cand_n": self.cand_n, "score": self.score,
                "votes": self.votes, "breadth": self.breadth, "shock_until": self.shock_until, "since": self.since,
                "changes": self.changes, "votes_ext": self.votes_ext, "score_ext": self.score_ext,
                "n_ext": self.n_ext, "alt_state": self.alt_state, "alt_cand": self.alt_cand, "alt_n": self.alt_n,
                "oi_hist": self.oi_hist, "track": self.track}

    def load(self, d: dict | None) -> None:
        for k, v in (d or {}).items():
            if hasattr(self, k):
                setattr(self, k, v)
        self.changes = [tuple(x) for x in self.changes]
        self.oi_hist = [tuple(x) for x in self.oi_hist]
        self.track = [tuple(x) for x in self.track]
