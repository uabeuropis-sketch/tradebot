"""Блэк–Шоулз без ставки (крипта) и со ставкой (акции США): цена, дельта, гамма, вега, тета.

Греки считаем сами по подразумеваемой волатильности биржи: одна загрузка цепочки — и дельта у всех страйков
за доли миллисекунды, без запроса на каждый опцион (так быстрее, чем у биржи по одному тикеру).
"""
from __future__ import annotations

import math

YEAR_S = 365.0 * 86400


def _n(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def _d1d2(s: float, k: float, t: float, iv: float, r: float = 0.0):
    v = max(iv, 1e-4) * math.sqrt(max(t, 1e-6))
    d1 = (math.log(s / k) + (r + 0.5 * iv * iv) * t) / v
    return d1, d1 - v


def price(s: float, k: float, t: float, iv: float, kind: str, r: float = 0.0) -> float:
    """kind 'C'/'P'. t — годы. На экспирации — внутренняя стоимость."""
    if t <= 0 or iv <= 0:
        return max(0.0, s - k) if kind == "C" else max(0.0, k - s)
    d1, d2 = _d1d2(s, k, t, iv, r)
    df = math.exp(-r * t)
    if kind == "C":
        return s * _n(d1) - k * df * _n(d2)
    return k * df * _n(-d2) - s * _n(-d1)


def delta(s: float, k: float, t: float, iv: float, kind: str, r: float = 0.0) -> float:
    if t <= 0 or iv <= 0:
        itm = s > k if kind == "C" else s < k
        return (1.0 if kind == "C" else -1.0) if itm else 0.0
    d1, _ = _d1d2(s, k, t, iv, r)
    return _n(d1) if kind == "C" else _n(d1) - 1.0


def gamma(s: float, k: float, t: float, iv: float, r: float = 0.0) -> float:
    if t <= 0 or iv <= 0:
        return 0.0
    d1, _ = _d1d2(s, k, t, iv, r)
    return _pdf(d1) / (s * iv * math.sqrt(t))


def vega(s: float, k: float, t: float, iv: float, r: float = 0.0) -> float:
    """$ на 1 пункт волатильности (0.01)."""
    if t <= 0 or iv <= 0:
        return 0.0
    d1, _ = _d1d2(s, k, t, iv, r)
    return s * _pdf(d1) * math.sqrt(t) * 0.01


def theta_day(s: float, k: float, t: float, iv: float, kind: str, r: float = 0.0) -> float:
    """$ за сутки (отрицательна у купленного опциона)."""
    if t <= 1 / 365:
        return price(s, k, 0, iv, kind, r) - price(s, k, t, iv, kind, r)
    return price(s, k, t - 1 / 365, iv, kind, r) - price(s, k, t, iv, kind, r)
