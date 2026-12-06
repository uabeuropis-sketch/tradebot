"""Охотники разведки в учебном кошельке основного демо (04.12.2026, просьба Станислава поднять загрузку демо уже ночью).

Разведка трендов (hunt.py, служба арены) раз в 5 минут пишет в папку арены hunt.json: «монеты в игре» — сильная серия
свечей, пробой на объёме или разворот после ±8% за сутки. На арене у неё свои книги hunt_long / hunt_short. Здесь —
два рукава учебного кошелька основного счёта, которые берут те же сигналы, но торгуют через движок основного (с
зеркалами на демо Bybit и всеми законами мозга):
  * монеты основного + список охоты разведки hunt.watch_coins() за 48 ч (≤30): движок берёт их при запуске и тянет
    свечи с Bybit; зеркала Binance/Alpaca монету, которой у них нет, пропускают, на демо Bybit она торгуется;
  * сигнал свежий — не старше FRESH_S (две свечи сканера), направление совпадает с книгой;
  * стоп с первой секунды: 1,5 ATR(15 мин) от входа, не ближе 0,6% и не дальше 4% (как в hunt.py); цель 3R;
  * безубыток после +1R, трейлинг 1,5R за лучшей ценой, выход по времени через 12 ч;
  * риск 0,25% кошелька на сделку (0,5% арены × 0,5 — учебная ставка новой стратегии), не больше 4 позиций в сторону;
  * режимы — по закону «без сделок против рынка»: лонг — рост и боковик, шорт — падение, боковик и шок.
Дальше как у всех: конвейер снимает рукав при минусе С ОТКРЫТЫМИ на ≥30 сделках (pipeline.py).
hunt.json нет (HUNT=off или служба арены выключена) — рукава молчат, торговля не ломается.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import arena as _arena  # noqa: F401  (bear.py и arena.py импортируют друг друга: arena первой)
from . import pauses
from .bear import BearBot

FRESH_S = 1800              # сигнал сканера живёт две свечи по 15 минут
STOP_ATR, STOP_MIN, STOP_MAX = 1.5, 0.006, 0.04
RR = 3.0
COOL_S = pauses.after_stop_s()  # после стопа ≤ 1 мин (04.12, было 2 ч; закон «паузы недопустимы»)
# 04.12 (чекап 07:00 NY: 13 сделок −$14,3, 7 стопов, 4 — в первые 15 минут, средний R −0,41): рукав входил по рынку
# на закрытии свечи сигнала — на выдохе серии. Как у тренд-фолловеров: ждём отката к сигналу (PULL_ATR диапазона против
# движения) в пределах свежести сигнала, стоп — за структурой (экстремум 6 свечей сигнала + запас), а не по ATR от входа.
PULL_ATR = float(os.getenv("HUNT_WALLET_PULL_ATR", "0.25"))
# 05.12 (живое 04.12: книги разведки 39 сделок, 19 дошли до +1R, 15 из них вернулись к 0; двойник «половина на +1R» лучше
# основной с обеих сторон — шорт +$76 против +$39, лонг −$21 против −$28, n=17): на +1R забираем половину, остаток как был.
# Включено сразу по «да» Станислава 05.12 04:58 UTC («внедряй сразу, потом проверки»), исключение из порога 30 сделок.
# HUNT_PART_R=0 — старый выход (безубыток на +1R).
PART_R = float(os.getenv("HUNT_PART_R", "1.0"))
SWING_PAD_ATR = 0.2           # запас стопа за экстремумом
_CACHE: dict = {"p": None, "mt": 0.0, "v": {}}
KEEP_S = 48 * 3600          # монета разведки остаётся у рукава 48 ч (позиция живёт ≤12 ч — открытая не теряется)
MAX_EXTRA = int(os.getenv("HUNT_WALLET_COINS", "30"))
MEMO = "hunt_wallet_coins.json"


def _dir() -> Path | None:
    from . import toolkit
    sd = toolkit._SD[0]
    if sd is None:
        return None
    try:
        from .arenaproc import arena_dir
        return Path(arena_dir(sd))
    except Exception:  # noqa: BLE001
        return Path(sd) / "arena"


def extra_coins(now: float | None = None) -> list[str]:
    """Монеты разведки для рукавов сверх монет основного (04.12, «загрузка ночью»): список охоты hunt.watch_coins()
    (свежие кандидаты + самые оборотистые перпы Bybit) за последние 48 ч. Движок берёт монеты при запуске
    (engine.all_coins из b.coins), поэтому память в state_dir: монета с открытой позицией не выпадает при перезапуске.
    Зеркала Binance и Alpaca монеты, которой у них нет, пропускают сами (rules) — торгуется на демо Bybit."""
    from . import toolkit
    sd, d = toolkit._SD[0], _dir()
    if sd is None or d is None:
        return []
    now = float(now or time.time())
    p = Path(sd) / MEMO
    try:
        memo = json.loads(p.read_text()) or {}
    except (OSError, ValueError):
        memo = {}
    try:
        from .hunt import watch_coins
        fresh = watch_coins(d, MAX_EXTRA)
    except Exception:  # noqa: BLE001 — нет разведки: остаются прежние монеты
        fresh = []
    for c in fresh:
        memo[c] = now
    memo = {c: t for c, t in memo.items() if now - float(t) <= KEEP_S and str(c).isalpha()}
    try:
        p.write_text(json.dumps(memo))
    except OSError:
        pass
    return [c for c, _ in sorted(memo.items(), key=lambda x: -x[1])][:MAX_EXTRA]


def view() -> dict:
    """hunt.json с кэшем по времени изменения файла (бары идут каждую минуту по каждой монете)."""
    d = _dir()
    if d is None:
        return {}
    p = d / "hunt.json"
    try:
        mt = p.stat().st_mtime
    except OSError:
        return {}
    if _CACHE["p"] != p or _CACHE["mt"] != mt:
        try:
            _CACHE.update(p=p, mt=mt, v=json.loads(p.read_text()) or {})
        except (OSError, ValueError):
            return {}
    return _CACHE["v"]


def signal(coin: str, side: int, now: float) -> dict | None:
    """Самый сильный свежий кандидат разведки по монете в сторону книги."""
    best = None
    for c in view().get("candidates") or []:
        try:
            if c.get("coin") != coin or int(c.get("d", 0)) != side or now - float(c.get("t", 0)) > FRESH_S:
                continue
            if float(c.get("atr") or 0) <= 0 or c.get("entry_ok") is False:
                continue                              # entry_ok=False: не из лучших на сторону за проход (одна ставка)
        except (TypeError, ValueError):
            continue
        if best is None or c.get("score", 0) > best.get("score", 0):
            best = c
    return best


OWN_FRESH_S = 1800          # 06.12: список «свой ход» сканера живёт две свечи по 15 минут
OWN_HOLD_H = 48.0           # свой тренд держим до двух суток (время — не выход, выход — стоп за ходом)
OWN_ADDS = ((1.0, 1.0), (2.0, 0.5))   # доливки своего тренда: на +1R — ещё 100% первой части, на +2R — 50%


def own_listed(coin: str, side: int, now: float) -> bool:
    """Сканер разведки сейчас видит у монеты свой сильный ход в сторону side (hunt.own_state, проход ≤ 30 мин)."""
    for o in view().get("own_trend") or []:
        try:
            if o.get("coin") == coin and int(o.get("d", 0)) == side and now - float(o.get("t", 0)) <= OWN_FRESH_S:
                return True
        except (TypeError, ValueError):
            continue
    return False


def own_coins(side: int, now: float) -> list[str]:
    out = []
    for o in view().get("own_trend") or []:
        try:
            if int(o.get("d", 0)) == side and now - float(o.get("t", 0)) <= OWN_FRESH_S and str(o.get("coin", "")).isalpha():
                out.append(o["coin"])
        except (TypeError, ValueError):
            continue
    return out


class HuntWalletBot(BearBot):
    """Рукав кошелька по сигналам разведки: side=+1 — охотник на лонг, −1 — на шорт."""
    hold_h = 12.0
    trail_r = 1.5
    max_side_open = 4
    # 04.12 (первые сделки 05:17–05:23 UTC: $10–18 на сделку): лимит риска кошелька считал каждую позицию до золотого
    # стопа на 3 часовых диапазонах (до 15% от цены), хотя собственный стоп охотника — 1,5 диапазона 15 мин
    # (0,6–4%). Золотой стоп охотника — 1 часовой диапазон: он по-прежнему дальше стопа бота (запасной), а риск
    # в лимите кошелька считается ближе к правде. Лимиты сделки (≤1%), кошелька (3%) и дня не меняются.
    gold_min_atr = float(os.getenv("HUNT_GOLD_MIN_ATR", "1.0"))

    def __init__(self, coins, side: int = 1, risk: float | None = None):
        try:
            extra = extra_coins() if os.getenv("HUNT_WALLET_WATCH", "on").lower() not in ("off", "no", "0") else []
        except Exception:  # noqa: BLE001
            extra = []
        super().__init__(list(dict.fromkeys(list(coins) + extra)))
        self.side = 1 if side > 0 else -1
        self.risk = float(risk if risk is not None else os.getenv("HUNT_WALLET_RISK", "0.0025"))
        self.name = "hunt_long" if self.side > 0 else "hunt_short"

    def on_hour(self, coin, hist, ctx):
        return None                                   # сигнал — от разведки, в on_bar

    def on_stop(self, coin, ctx, losses):
        # 04.12 (ARIA: стоп 07:20, новый шорт той же монеты 07:21 по свежему проходу сканера): после стопа монета
        # отдыхает COOL_S, как у книг разведки на арене (hunt.COOL_S) — не входим второй раз в тот же выдох.
        self.st[coin]["cool_until"] = max(self.st[coin].get("cool_until", 0), ctx.now + COOL_S)

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        if ctx.account.sleeves[self.name].pos(coin).qty:
            if s.get("own"):
                # 06.12 свой тренд: без частичной фиксации на +1R (она отдавала ход), доливки на +1R и +2R, после
                # первой доливки стоп в безубыток, после второй — на +1R; трейлинг 1,5R; держим до 48 ч
                if not self.time_stop(coin, ctx, OWN_HOLD_H, bar.close):
                    self._own_add(coin, bar, ctx)
                    if ctx.account.sleeves[self.name].pos(coin).qty:
                        self.manage(coin, bar, ctx, be_r=1.0)
                return
            if not self.time_stop(coin, ctx, self.hold_h, bar.close):
                self.manage(coin, bar, ctx, be_r=1.0, part_r=PART_R)
            return
        if "entry" in s:
            self._flat(coin)
        if ctx.now < s.get("cool_until", 0):
            return                                    # монета отдыхает после стопа
        if s.get("seen") and ctx.now - s.get("seen_t", 0) < FRESH_S:
            return                                    # этот сигнал уже отработан (вход или отказ) — не повторять
        c = signal(coin, self.side, ctx.now)
        if not c:
            return
        key = f"{c.get('t')}:{c.get('kind', '')}"
        if s.get("seen") == key:
            return
        px, a = bar.close, float(c["atr"])
        ref, swing = float(c.get("close") or 0), c.get("swing")
        if swing is not None and (px - float(swing)) * self.side <= 0:
            s["seen"], s["seen_t"] = key, ctx.now         # цена за структурой — тезис сломан, сигнал отработан
            return
        if ref and PULL_ATR > 0 and not c.get("own") and (ref - px) * self.side < PULL_ATR * a:
            return                                        # ждём отката к сигналу, пока он свежий; вдогонку не входим
        s["seen"], s["seen_t"] = key, ctx.now
        if swing is not None:
            dist = max(abs(float(swing) - px) + SWING_PAD_ATR * a, a)
        else:
            dist = STOP_ATR * a
        dist = min(max(dist, px * STOP_MIN), px * STOP_MAX)
        stop = px - self.side * dist
        take = px + self.side * RR * dist
        why = f"разведка трендов: {c.get('why') or c.get('kind') or 'сильный тренд'} (балл {float(c.get('score', 0)):.1f})"
        s["sig"] = (self.side, stop, take, why)
        base = getattr(self, "risk_mult", 1.0)          # 04.12 уровень силы сигнала: сильный ×1, средний ×0,5, слабый ×0,25
        self.risk_mult = base * max(0.0, min(1.0, float(c.get("size", 1.0))))
        try:
            super().on_bar(coin, bar, ctx)
        finally:
            self.risk_mult = base
        if c.get("own") and self.st[coin].get("entry") is not None and ctx.account.sleeves[self.name].pos(coin).qty:
            self.st[coin].update(own=True, q0=abs(ctx.account.sleeves[self.name].pos(coin).qty), adds=0)
            e0 = float(self.st[coin]["entry"])         # свой тренд: цель не режет ход, выход — стоп и трейлинг
            self.st[coin]["take"] = e0 * (10.0 if self.side > 0 else 0.1)

    def _own_add(self, coin, bar, ctx):
        s = self.st[coin]
        n = int(s.get("adds", 0))
        if n >= len(OWN_ADDS) or not ctx.can_open or not s.get("r"):
            return
        at_r, part = OWN_ADDS[n]
        d = int(s.get("d", self.side))
        if d * (bar.close - s["entry"]) < at_r * s["r"]:
            return
        acc = ctx.account
        q = d * float(s.get("q0", 0)) * part
        if not q:
            return
        acc.fill(self.name, coin, q, bar.close, False,
                 f"разведка трендов: свой тренд, доливка {n + 1} на +{at_r:g}R (×{part:g} первой части); "
                 f"стоп {'в безубыток' if n == 0 else 'на +1R'}")
        s["adds"] = n + 1                              # отказ мозга — тоже попытка: не долбим каждую минуту
        if acc.last_filled:
            lvl = s["entry"] * (1 + d * 0.002) if n == 0 else s["entry"] + d * s["r"]
            if (lvl - s["stop"]) * d > 0:
                s["stop"], s["be"] = lvl, True
