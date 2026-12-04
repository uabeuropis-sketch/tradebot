"""Сила собственного тренда инструмента — как у CTA-фондов (04.12.2026, Станислав 05:41 UTC: «биткоин не авторитет…
нам без разницы, на чём зарабатывать… распределение капитала по силе тренда, как у фондов, у топ-100»).

До этого «рынок» для всех монет = BTC: закон Т-1 (вход против хода BTC запрещён), план мозга по режиму BTC, тренд
и пробой входят только по режиму отдела. Монета в собственном сильном падении при растущем BTC не шортилась никогда,
а в сильном собственном росте при падающем BTC не покупалась.

Как у CTA (Moskowitz–Ooi–Pedersen 2012, Man AHL, AQR, Winton): каждый инструмент — свой рынок; направление — голос
нескольких окон доходности, сила — ход, делённый на свою волатильность (t-статистика), размер — от силы и обратно
волатильности. BTC — один из инструментов.

  * score(hist)          — (направление, сила): направление ±1, только если ВСЕ окна WINDOWS согласны; сила —
                           |ход за 7 дней| / (σ часового хода × √168);
  * strong(eng, coin, s) — инструмент в сильном собственном тренде в сторону s (сила ≥ TS_T);
  * decouple(eng,coin,s) — режим TREND_DECOUPLE включён и strong(...): законы «против рынка по BTC» такой вход
                           не режут (Т-2 «против тренда самой монеты» и все лимиты риска, потолок беты — как были);
  * rank(eng)            — все инструменты по силе тренда (для распределения капитала и отчёта).

TREND_DECOUPLE: off (по умолчанию, только считается) / on — меняет закон Т-1, включать только по решению Станислава.
"""
from __future__ import annotations

import math
import os

WINDOWS = (24, 72, 168, 336)     # сутки, 3 дня, неделя, 2 недели — часовые свечи
TS_T = 1.5                       # сила ≥ 1,5 σ за неделю — сильный тренд
MIN_BARS = 340


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)) or default)
    except ValueError:
        return default


def mode() -> str:
    return os.getenv("TREND_DECOUPLE", "off").strip().lower()


def score(hist) -> tuple[int, float]:
    h = list(hist or [])
    if len(h) < MIN_BARS:
        return 0, 0.0
    cl = [b.close for b in h[-MIN_BARS:]]
    if cl[-1] <= 0:
        return 0, 0.0
    signs = {(1 if cl[-1] > cl[-1 - n] else -1 if cl[-1] < cl[-1 - n] else 0) for n in WINDOWS}
    d = signs.pop() if len(signs) == 1 else 0
    rets = [math.log(b / a) for a, b in zip(cl[-169:-1], cl[-168:]) if a > 0 and b > 0]
    if len(rets) < 100:
        return 0, 0.0
    m = sum(rets) / len(rets)
    sd = math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1))
    if sd <= 0:
        return 0, 0.0
    t = abs(math.log(cl[-1] / cl[-169])) / (sd * math.sqrt(168))
    return d, round(t, 3)


def _memo(eng, coin):
    hist = (getattr(eng, "hist", None) or {}).get(coin) or []
    key = (coin, len(hist), hist[-1].t if hist else None)
    m = eng.__dict__.setdefault("_ts_memo", {}) if hasattr(eng, "__dict__") else {}
    if key not in m:
        if len(m) > 500:
            m.clear()
        m[key] = score(hist)
    return m[key]


def strong(eng, coin: str, side: int) -> bool:
    d, t = _memo(eng, coin)
    return bool(side) and d == side and t >= _f("TS_T", TS_T)


FAMILIES = ("trend", "cta")       # история 04.12: сетке и пробою своё «против BTC» стоило −0,5%/мес — только тренд


def decouple(eng, coin: str, side: int, bot: str = "") -> bool:
    if mode() not in ("on", "yes", "1"):
        return False
    base = bot[4:] if bot.startswith("sch_") else bot
    if bot and not any(base == f or base.startswith(f + "_") or base.startswith(f) for f in FAMILIES):
        return False
    try:
        return strong(eng, coin, side)
    except Exception:  # noqa: BLE001 — справка не должна ломать проверку входа
        return False


def rank(eng, coins=None) -> list[dict]:
    hist = getattr(eng, "hist", None) or {}
    out = []
    for c in coins or list(hist):
        d, t = _memo(eng, c)
        out.append({"coin": c, "dir": d, "t": t, "strong": bool(d) and t >= _f("TS_T", TS_T)})
    out.sort(key=lambda r: -(r["t"] if r["dir"] else 0))
    return out


def text(eng, n: int = 8) -> str:
    r = [x for x in rank(eng) if x["strong"]][:n]
    if not r:
        return "Сильных собственных трендов нет."
    return "Сильные тренды (свой рынок): " + ", ".join(
        f"{x['coin']} {'↑' if x['dir'] > 0 else '↓'} {x['t']:.1f}σ" for x in r)
