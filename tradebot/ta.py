"""Технический анализ без внешних библиотек (только numpy/pandas): индикаторы, свечные модели, фигуры.

Почему не TA-Lib: ей нужна сборка C-библиотеки на сервере, а самообновление ставит пакеты само —
лишняя точка отказа. Всё ниже считается по ПРОШЛЫМ данным (без заглядывания вперёд), кроме
`pivots()`: точке разворота нужно `k` свечей справа, поэтому она подтверждается с опозданием `k`
(в признаках для ботов это учтено: `levels()` берёт только подтверждённые точки).

Вход: DataFrame со столбцами open/high/low/close (volume — по желанию) или Series цен закрытия.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .indicators import atr, rsi, sma  # noqa: F401 — переэкспорт, чтобы всё было в одном месте


# ---------------- сглаживания ----------------
def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, min_periods=n, adjust=False).mean()


def wma(s: pd.Series, n: int) -> pd.Series:
    w = np.arange(1, n + 1, dtype=float)
    return s.rolling(n, min_periods=n).apply(lambda x: float(np.dot(x, w) / w.sum()), raw=True)


def hma(s: pd.Series, n: int) -> pd.Series:
    """Скользящая Халла: быстрая и гладкая."""
    return wma(2 * wma(s, max(n // 2, 1)) - wma(s, n), max(int(np.sqrt(n)), 1))


def kama(s: pd.Series, n: int = 10, fast: int = 2, slow: int = 30) -> pd.Series:
    """Адаптивная скользящая Кауфмана: в тренде быстрая, в боковике почти стоит."""
    er = efficiency_ratio(s, n).fillna(0.0).to_numpy()
    sc = (er * (2 / (fast + 1) - 2 / (slow + 1)) + 2 / (slow + 1)) ** 2
    x = s.to_numpy(dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) > n:
        out[n] = x[n]
        for i in range(n + 1, len(x)):
            out[i] = out[i - 1] + sc[i] * (x[i] - out[i - 1])
    return pd.Series(out, index=s.index)


def efficiency_ratio(s: pd.Series, n: int = 10) -> pd.Series:
    """Эффективность движения 0..1: 1 = цена шла прямо (тренд), около 0 = болтанка (боковик)."""
    change = (s - s.shift(n)).abs()
    path = s.diff().abs().rolling(n, min_periods=n).sum()
    return (change / path.replace(0, np.nan)).clip(0, 1)


# ---------------- осцилляторы и тренд ----------------
def macd(s: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(s, fast) - ema(s, slow)
    sig = ema(line, signal)
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def bollinger(s: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(s, n)
    sd = s.rolling(n, min_periods=n).std(ddof=0)
    up, lo = mid + k * sd, mid - k * sd
    return pd.DataFrame({"mid": mid, "upper": up, "lower": lo,
                         "pct_b": (s - lo) / (up - lo).replace(0, np.nan),
                         "width": (up - lo) / mid})


def keltner(bars: pd.DataFrame, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = ema(bars["close"], n)
    a = atr(bars, n)
    return pd.DataFrame({"mid": mid, "upper": mid + k * a, "lower": mid - k * a})


def squeeze(bars: pd.DataFrame, n: int = 20) -> pd.Series:
    """«Сжатие»: полосы Боллинджера внутри канала Кельтнера — затишье перед сильным движением."""
    bb, kc = bollinger(bars["close"], n), keltner(bars, n, 1.5)
    return (bb["upper"] < kc["upper"]) & (bb["lower"] > kc["lower"])


def stochastic(bars: pd.DataFrame, n: int = 14, d: int = 3) -> pd.DataFrame:
    lo = bars["low"].rolling(n, min_periods=n).min()
    hi = bars["high"].rolling(n, min_periods=n).max()
    k = 100 * (bars["close"] - lo) / (hi - lo).replace(0, np.nan)
    return pd.DataFrame({"k": k, "d": k.rolling(d, min_periods=d).mean()})


def stoch_rsi(s: pd.Series, n: int = 14) -> pd.Series:
    r = rsi(s, n)
    lo, hi = r.rolling(n, min_periods=n).min(), r.rolling(n, min_periods=n).max()
    return 100 * (r - lo) / (hi - lo).replace(0, np.nan)


def williams_r(bars: pd.DataFrame, n: int = 14) -> pd.Series:
    hi = bars["high"].rolling(n, min_periods=n).max()
    lo = bars["low"].rolling(n, min_periods=n).min()
    return -100 * (hi - bars["close"]) / (hi - lo).replace(0, np.nan)


def cci(bars: pd.DataFrame, n: int = 20) -> pd.Series:
    tp = (bars["high"] + bars["low"] + bars["close"]) / 3
    m = tp.rolling(n, min_periods=n).mean()
    md = tp.rolling(n, min_periods=n).apply(lambda x: float(np.mean(np.abs(x - x.mean()))), raw=True)
    return (tp - m) / (0.015 * md.replace(0, np.nan))


def adx(bars: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    """Сила тренда ADX (>25 — тренд, <20 — боковик) и направления +DI / −DI."""
    up = bars["high"].diff()
    dn = -bars["low"].diff()
    plus_dm = up.where((up > dn) & (up > 0), 0.0)
    minus_dm = dn.where((dn > up) & (dn > 0), 0.0)
    a = atr(bars, n).replace(0, np.nan)
    pdi = 100 * plus_dm.ewm(alpha=1 / n, min_periods=n, adjust=False).mean() / a
    mdi = 100 * minus_dm.ewm(alpha=1 / n, min_periods=n, adjust=False).mean() / a
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return pd.DataFrame({"adx": dx.ewm(alpha=1 / n, min_periods=n, adjust=False).mean(), "plus_di": pdi, "minus_di": mdi})


def supertrend(bars: pd.DataFrame, n: int = 10, k: float = 3.0) -> pd.DataFrame:
    """Супертренд: линия-стоп за ценой; dir = +1 (вверх) / −1 (вниз)."""
    a = atr(bars, n).to_numpy()
    hl2 = ((bars["high"] + bars["low"]) / 2).to_numpy()
    c = bars["close"].to_numpy()
    up_b, lo_b = hl2 + k * a, hl2 - k * a
    line = np.full(len(c), np.nan)
    d = np.zeros(len(c))
    fu, fl = np.nan, np.nan
    for i in range(len(c)):
        if np.isnan(a[i]):
            continue
        fu = up_b[i] if np.isnan(fu) or up_b[i] < fu or c[i - 1] > fu else fu
        fl = lo_b[i] if np.isnan(fl) or lo_b[i] > fl or c[i - 1] < fl else fl
        prev = d[i - 1] if i else 0
        d[i] = 1 if c[i] > fu else (-1 if c[i] < fl else (prev or 1))
        line[i] = fl if d[i] > 0 else fu
    return pd.DataFrame({"line": line, "dir": d}, index=bars.index)


def ichimoku(bars: pd.DataFrame) -> pd.DataFrame:
    """Облако Ишимоку (без сдвига вперёд, чтобы не заглядывать в будущее)."""
    def mid(n):
        return (bars["high"].rolling(n, min_periods=n).max() + bars["low"].rolling(n, min_periods=n).min()) / 2
    tenkan, kijun = mid(9), mid(26)
    return pd.DataFrame({"tenkan": tenkan, "kijun": kijun, "span_a": ((tenkan + kijun) / 2).shift(26),
                         "span_b": mid(52).shift(26)})


def parabolic_sar(bars: pd.DataFrame, step: float = 0.02, max_step: float = 0.2) -> pd.Series:
    h, lo = bars["high"].to_numpy(), bars["low"].to_numpy()
    out = np.full(len(h), np.nan)
    if len(h) < 2:
        return pd.Series(out, index=bars.index)
    up, af, ep, sar = True, step, h[0], lo[0]
    for i in range(1, len(h)):
        sar = sar + af * (ep - sar)
        if up:
            sar = min(sar, lo[i - 1], lo[i - 2] if i > 1 else lo[i - 1])
            if lo[i] < sar:
                up, sar, ep, af = False, ep, lo[i], step
            elif h[i] > ep:
                ep, af = h[i], min(af + step, max_step)
        else:
            sar = max(sar, h[i - 1], h[i - 2] if i > 1 else h[i - 1])
            if h[i] > sar:
                up, sar, ep, af = True, ep, h[i], step
            elif lo[i] < ep:
                ep, af = lo[i], min(af + step, max_step)
        out[i] = sar
    return pd.Series(out, index=bars.index)


# ---------------- объём (если есть столбец volume) ----------------
def obv(bars: pd.DataFrame) -> pd.Series:
    return (np.sign(bars["close"].diff()).fillna(0) * bars["volume"]).cumsum()


def vwap(bars: pd.DataFrame, n: int | None = None) -> pd.Series:
    """VWAP: средняя цена с весом объёма; n=None — с начала ряда, иначе скользящая за n свечей."""
    tp = (bars["high"] + bars["low"] + bars["close"]) / 3
    pv, v = tp * bars["volume"], bars["volume"]
    if n is None:
        return pv.cumsum() / v.cumsum().replace(0, np.nan)
    return pv.rolling(n, min_periods=n).sum() / v.rolling(n, min_periods=n).sum().replace(0, np.nan)


def mfi(bars: pd.DataFrame, n: int = 14) -> pd.Series:
    tp = (bars["high"] + bars["low"] + bars["close"]) / 3
    flow = tp * bars["volume"]
    pos = flow.where(tp.diff() > 0, 0.0).rolling(n, min_periods=n).sum()
    neg = flow.where(tp.diff() < 0, 0.0).rolling(n, min_periods=n).sum()
    return 100 - 100 / (1 + pos / neg.replace(0, np.nan))


# ---------------- свечные модели ----------------
CANDLE_NAMES = {
    "doji": "доджи (нерешительность)", "hammer": "молот (возможен отскок вверх)",
    "shooting_star": "падающая звезда (возможен разворот вниз)", "bull_engulf": "бычье поглощение",
    "bear_engulf": "медвежье поглощение", "morning_star": "утренняя звезда (разворот вверх)",
    "evening_star": "вечерняя звезда (разворот вниз)", "three_soldiers": "три белых солдата",
    "three_crows": "три чёрные вороны", "inside_bar": "внутренний бар (сжатие)",
    "bull_pin": "пин-бар вниз (выкуп)", "bear_pin": "пин-бар вверх (продажи)",
}
BULLISH = {"hammer", "bull_engulf", "morning_star", "three_soldiers", "bull_pin"}
BEARISH = {"shooting_star", "bear_engulf", "evening_star", "three_crows", "bear_pin"}


def candles(bars: pd.DataFrame) -> pd.DataFrame:
    """Таблица True/False по свечным моделям (на закрытии свечи, без будущего)."""
    o, h, lo, c = (bars[k] for k in ("open", "high", "low", "close"))
    body = (c - o).abs()
    rng = (h - lo).replace(0, np.nan)
    upper = h - pd.concat([o, c], axis=1).max(axis=1)
    lower = pd.concat([o, c], axis=1).min(axis=1) - lo
    green, red = c > o, c < o
    avg_body = body.rolling(14, min_periods=3).mean()
    trend_dn = c.shift(1) < c.shift(5)
    trend_up = c.shift(1) > c.shift(5)
    out = pd.DataFrame(index=bars.index)
    out["doji"] = body <= 0.1 * rng
    small = body <= 0.35 * rng
    out["hammer"] = small & (lower >= 2 * body) & (upper <= 0.25 * rng) & trend_dn
    out["shooting_star"] = small & (upper >= 2 * body) & (lower <= 0.25 * rng) & trend_up
    po, pc = o.shift(1), c.shift(1)
    out["bull_engulf"] = green & (pc < po) & (c >= po) & (o <= pc) & (body > (pc - po).abs())
    out["bear_engulf"] = red & (pc > po) & (c <= po) & (o >= pc) & (body > (pc - po).abs())
    b1, b2 = body.shift(2), body.shift(1)
    big1 = b1 > avg_body.shift(2)
    out["morning_star"] = (c.shift(2) < o.shift(2)) & big1 & (b2 < 0.5 * b1) & green & (c > (o.shift(2) + c.shift(2)) / 2)
    out["evening_star"] = (c.shift(2) > o.shift(2)) & big1 & (b2 < 0.5 * b1) & red & (c < (o.shift(2) + c.shift(2)) / 2)
    g3 = green & green.shift(1, fill_value=False) & green.shift(2, fill_value=False)
    r3 = red & red.shift(1, fill_value=False) & red.shift(2, fill_value=False)
    out["three_soldiers"] = g3 & (c > c.shift(1)) & (c.shift(1) > c.shift(2)) & (body > 0.5 * rng)
    out["three_crows"] = r3 & (c < c.shift(1)) & (c.shift(1) < c.shift(2)) & (body > 0.5 * rng)
    out["inside_bar"] = (h < h.shift(1)) & (lo > lo.shift(1))
    out["bull_pin"] = (lower >= 0.6 * rng) & (lo < lo.shift(1).rolling(5, min_periods=1).min())
    out["bear_pin"] = (upper >= 0.6 * rng) & (h > h.shift(1).rolling(5, min_periods=1).max())
    return out.fillna(False).astype(bool)


def last_candles(bars: pd.DataFrame, lookback: int = 3) -> list[str]:
    """Модели на последних `lookback` свечах, новые первыми, без повторов."""
    tab = candles(bars).tail(lookback)
    seen: list[str] = []
    for _, row in tab.iloc[::-1].iterrows():
        for k, v in row.items():
            if v and k not in seen:
                seen.append(k)
    return seen


# ---------------- фигуры: точки разворота, уровни, двойные вершины, дивергенции ----------------
def pivots(bars: pd.DataFrame, k: int = 3) -> pd.DataFrame:
    """Локальные экстремумы: high выше k соседей слева и справа (подтверждается через k свечей)."""
    h, lo = bars["high"], bars["low"]
    w = 2 * k + 1
    ph = h == h.rolling(w, center=True, min_periods=w).max()
    pl = lo == lo.rolling(w, center=True, min_periods=w).min()
    return pd.DataFrame({"pivot_high": ph.fillna(False), "pivot_low": pl.fillna(False)})


def _confirmed(bars: pd.DataFrame, k: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Свечи и метки разворотов без последних k свечей (там разворот ещё не подтверждён)."""
    n = max(len(bars) - k, 0)
    return bars.iloc[:n], pivots(bars, k).iloc[:n]


def levels(bars: pd.DataFrame, k: int = 3, tol: float = 0.006, max_levels: int = 6) -> list[dict]:
    """Уровни поддержки/сопротивления: подтверждённые развороты, склеенные в кластеры шириной tol.
    Сила уровня = сколько раз цена от него разворачивалась. Возвращает ближние к цене первыми."""
    b, pv = _confirmed(bars, k)
    pts = list(b["high"][pv["pivot_high"]]) + list(b["low"][pv["pivot_low"]])
    if not pts:
        return []
    pts.sort()
    clusters: list[list[float]] = [[pts[0]]]
    for p in pts[1:]:
        if p <= np.mean(clusters[-1]) * (1 + tol):
            clusters[-1].append(p)
        else:
            clusters.append([p])
    px = float(bars["close"].iloc[-1])
    out = [{"price": float(np.mean(c)), "touches": len(c),
            "kind": "сопротивление" if np.mean(c) > px else "поддержка"} for c in clusters]
    out.sort(key=lambda d: (abs(d["price"] / px - 1), -d["touches"]))
    return out[:max_levels]


def double_top_bottom(bars: pd.DataFrame, k: int = 3, tol: float = 0.01) -> str:
    """'double_top' / 'double_bottom' / '' по двум последним подтверждённым вершинам/впадинам."""
    b, pv = _confirmed(bars, k)
    c = float(bars["close"].iloc[-1])
    hs = b["high"][pv["pivot_high"]].tail(2)
    ls = b["low"][pv["pivot_low"]].tail(2)
    if len(hs) == 2 and abs(hs.iloc[0] / hs.iloc[1] - 1) <= tol:
        neck = bars["low"].loc[hs.index[0]:hs.index[1]].min()
        if c < neck:
            return "double_top"
    if len(ls) == 2 and abs(ls.iloc[0] / ls.iloc[1] - 1) <= tol:
        neck = bars["high"].loc[ls.index[0]:ls.index[1]].max()
        if c > neck:
            return "double_bottom"
    return ""


def rsi_divergence(bars: pd.DataFrame, k: int = 3, n: int = 14) -> str:
    """'bull' — цена обновила минимум, RSI нет (слабеют продавцы); 'bear' — наоборот на максимумах."""
    r = rsi(bars["close"], n)
    b, pv = _confirmed(bars, k)
    lows = b["low"][pv["pivot_low"]].tail(2)
    highs = b["high"][pv["pivot_high"]].tail(2)
    res = ""
    rv = r.iloc[: len(b)].to_numpy()          # по позициям: не зависит от повторов в индексе
    li = np.flatnonzero(pv["pivot_low"].to_numpy())[-2:]
    hi = np.flatnonzero(pv["pivot_high"].to_numpy())[-2:]
    if len(lows) == 2 and lows.iloc[1] < lows.iloc[0] and rv[li[1]] > rv[li[0]]:
        res = "bull"
    if len(highs) == 2 and highs.iloc[1] > highs.iloc[0] and rv[hi[1]] < rv[hi[0]]:
        if not res or hi[1] > li[1]:
            res = "bear"
    return res


def regression_channel(s: pd.Series, n: int = 48) -> dict:
    """Линейный канал за n свечей: наклон в % за свечу, R² (насколько ровный тренд), где цена в канале (σ)."""
    y = np.log(s.tail(n).to_numpy(dtype=float))
    if len(y) < max(10, n // 2):
        return {"slope_pct": 0.0, "r2": 0.0, "z": 0.0}
    x = np.arange(len(y), dtype=float)
    b, a = np.polyfit(x, y, 1)
    fit = a + b * x
    res = y - fit
    ss_tot = float(((y - y.mean()) ** 2).sum()) or 1e-12
    sd = float(res.std()) or 1e-12
    return {"slope_pct": float(np.expm1(b) * 100), "r2": float(1 - (res ** 2).sum() / ss_tot), "z": float(res[-1] / sd)}


def fibonacci(bars: pd.DataFrame, n: int = 120) -> dict:
    """Уровни Фибоначчи от максимума к минимуму за n свечей (для подсказки, не для сигнала)."""
    t = bars.tail(n)
    hi, lo = float(t["high"].max()), float(t["low"].min())
    return {f"{r:.3f}": hi - (hi - lo) * r for r in (0.236, 0.382, 0.5, 0.618, 0.786)}


def to_frame(bars) -> pd.DataFrame:
    """Список Bar (t, open, high, low, close[, volume]) → DataFrame с индексом времени UTC."""
    rows = [{"t": b.t, "open": b.open, "high": b.high, "low": b.low, "close": b.close,
             **({"volume": b.volume} if hasattr(b, "volume") else {})} for b in bars]
    df = pd.DataFrame(rows)
    if df.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close"])
    # повторы одного часа (бывают после перезапуска/догрузки свечей) ломают выбор по времени — оставляем последнюю
    df = df.drop_duplicates("t", keep="last").sort_values("t")
    df.index = pd.to_datetime(df.pop("t"), unit="s", utc=True)
    return df
