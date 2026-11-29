"""Матстатистика для трейдинга без scipy: метрики, честная оценка «везения», Монте-Карло, режимы рынка.

Зачем: на бумаге боты набирают десятки сделок, и главный вопрос — это мастерство или удача.
Здесь собраны инструменты, которые отвечают на него числом:
- `metrics()` — доходность, Шарп, Сортино, Кальмар, просадка, профит-фактор, матожидание сделки;
- `psr()` / `deflated_sharpe()` — вероятность, что настоящий Шарп > 0 с поправкой на число попыток
  (если перебрали 50 вариантов, лучший почти всегда выглядит хорошо — дефлированный Шарп это вычитает);
- `monte_carlo()` — перемешиваем сделки тысячи раз: разброс итога, худшая просадка, риск потерять X%;
- `hurst()`, `variance_ratio()`, `autocorr()` — рынок сейчас трендовый или возвратный;
- `regime()` — простая метка режима (тренд вверх/вниз, боковик, буря) по ADX, эффективности и волатильности;
- `kelly()` — верхняя граница доли риска (на практике берём ¼ Келли, не больше);
- `walk_forward_splits()` — окна «обучение → проверка» без заглядывания вперёд;
- `adf_stat()` / `half_life()` — стационарность и период возврата для пар (коинтеграция);
- `logit_fit()` / `logit_predict()` — маленькая логистическая регрессия на numpy для исследований (не для торговли).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


# ---------------- распределения ----------------
def norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def norm_ppf(p: float) -> float:
    """Обратная нормальная функция (Акклам), точность ~1e-9 — для порогов значимости хватает."""
    if not 0 < p < 1:
        return math.inf if p >= 1 else -math.inf
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02, 1.383577518672690e+02,
         -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02, 6.680131188771972e+01,
         -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00, -2.549732539343734e+00,
         4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00, 3.754408661907416e+00]
    lo = 0.02425
    if p < lo:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if p > 1 - lo:
        return -norm_ppf(1 - p)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
        (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)


# ---------------- метрики ----------------
def max_drawdown(equity) -> float:
    e = np.asarray(equity, dtype=float)
    if e.size == 0:
        return 0.0
    peak = np.maximum.accumulate(e)
    return float((e / peak - 1).min())


def metrics(returns, periods_per_year: float = 365.0) -> dict:
    """Метрики по ряду доходностей периода (например, дневных). Пустой ряд — нули."""
    r = pd.Series(returns, dtype=float).dropna()
    if r.empty:
        return {k: 0.0 for k in ("total", "cagr", "vol", "sharpe", "sortino", "max_dd", "calmar", "win_rate", "n")}
    eq = (1 + r).cumprod()
    years = len(r) / periods_per_year
    total = float(eq.iloc[-1] - 1)
    cagr = float(eq.iloc[-1] ** (1 / years) - 1) if years > 0 and eq.iloc[-1] > 0 else -1.0
    sd = float(r.std(ddof=1)) if len(r) > 1 else 0.0
    down = r[r < 0]
    dsd = float(np.sqrt((down ** 2).sum() / len(r))) if len(r) else 0.0
    mdd = max_drawdown(np.r_[1.0, eq.to_numpy()])
    ann = math.sqrt(periods_per_year)
    return {"total": total, "cagr": cagr, "vol": sd * ann,
            "sharpe": float(r.mean() / sd * ann) if sd > 0 else 0.0,
            "sortino": float(r.mean() / dsd * ann) if dsd > 0 else 0.0,
            "max_dd": mdd, "calmar": float(cagr / abs(mdd)) if mdd < 0 else 0.0,
            "win_rate": float((r > 0).mean()), "n": int(len(r))}


def trade_stats(pnls) -> dict:
    """По списку итогов сделок ($ или %): доля прибыльных, профит-фактор, матожидание, payoff, серии."""
    p = np.asarray(pnls, dtype=float)
    if p.size == 0:
        return {"n": 0, "win_rate": 0.0, "profit_factor": 0.0, "expectancy": 0.0, "payoff": 0.0, "max_loss_streak": 0}
    wins, losses = p[p > 0], p[p < 0]
    streak = best = 0
    for x in p:
        streak = streak + 1 if x < 0 else 0
        best = max(best, streak)
    return {"n": int(p.size), "win_rate": float(wins.size / p.size),
            "profit_factor": float(wins.sum() / -losses.sum()) if losses.size else float("inf") if wins.size else 0.0,
            "expectancy": float(p.mean()),
            "payoff": float(wins.mean() / -losses.mean()) if wins.size and losses.size else 0.0,
            "max_loss_streak": int(best)}


def psr(returns, sr_benchmark: float = 0.0) -> float:
    """Вероятностный Шарп (Бейли и Лопес де Прадо): P(настоящий Шарп за период > benchmark).
    Учитывает длину ряда, асимметрию и «толстые хвосты». Шарп здесь НЕ годовой, а за период."""
    r = pd.Series(returns, dtype=float).dropna()
    n = len(r)
    if n < 3 or r.std(ddof=1) == 0:
        return 0.5
    sr = r.mean() / r.std(ddof=1)
    skew = float(r.skew()) if n > 2 else 0.0
    kurt = float(r.kurt()) + 3 if n > 3 else 3.0
    den = math.sqrt(max(1 - skew * sr + (kurt - 1) / 4 * sr ** 2, 1e-12))
    return norm_cdf((sr - sr_benchmark) * math.sqrt(n - 1) / den)


def expected_max_sharpe(n_trials: int, sr_std: float) -> float:
    """Какой Шарп (за период) покажет лучший из n_trials случайных вариантов без преимущества."""
    if n_trials <= 1:
        return 0.0
    g = 0.5772156649
    return sr_std * ((1 - g) * norm_ppf(1 - 1 / n_trials) + g * norm_ppf(1 - 1 / (n_trials * math.e)))


def deflated_sharpe(returns, n_trials: int, sr_std: float | None = None) -> float:
    """Дефлированный Шарп: PSR против планки «лучший из n_trials случайных». > 0.95 — похоже на правду.
    sr_std — разброс Шарпов между испытанными вариантами (если не знаем — 1/√n, оценка для шума)."""
    r = pd.Series(returns, dtype=float).dropna()
    sd = sr_std if sr_std is not None else 1 / math.sqrt(max(len(r), 1))
    return psr(r, expected_max_sharpe(n_trials, sd))


def monte_carlo(trade_returns, n_paths: int = 2000, n_trades: int | None = None, seed: int = 7,
                ruin: float = -0.30) -> dict:
    """Бутстрэп сделок: тасуем доходности сделок (доли счёта) с возвращением и смотрим разброс.
    Возвращает медиану и 5-й перцентиль итога, медиану и 95-й перцентиль худшей просадки,
    вероятность хоть раз провалиться ниже `ruin` (по умолчанию −30%)."""
    x = np.asarray(trade_returns, dtype=float)
    if x.size == 0:
        return {"median": 0.0, "p5": 0.0, "dd_median": 0.0, "dd_p95": 0.0, "p_ruin": 0.0, "p_loss": 0.0}
    rng = np.random.default_rng(seed)
    m = n_trades or x.size
    paths = rng.choice(x, size=(n_paths, m), replace=True)
    eq = np.cumprod(1 + paths, axis=1)
    eq = np.concatenate([np.ones((n_paths, 1)), eq], axis=1)
    dd = (eq / np.maximum.accumulate(eq, axis=1) - 1).min(axis=1)
    fin = eq[:, -1] - 1
    return {"median": float(np.median(fin)), "p5": float(np.percentile(fin, 5)),
            "dd_median": float(np.median(dd)), "dd_p95": float(np.percentile(dd, 5)),
            "p_ruin": float((eq.min(axis=1) - 1 <= ruin).mean()), "p_loss": float((fin < 0).mean())}


def kelly(win_rate: float, payoff: float) -> float:
    """Доля Келли f* = p − (1−p)/b. Отрицательная — преимущества нет. На практике ¼ от неё."""
    if payoff <= 0:
        return 0.0
    return win_rate - (1 - win_rate) / payoff


# ---------------- свойства ряда ----------------
def hurst(prices, max_lag: int = 50) -> float:
    """Показатель Хёрста: ~0.5 случайное блуждание, >0.55 тренды держатся, <0.45 цена возвращается к среднему."""
    x = np.log(np.asarray(prices, dtype=float))
    lags = [lag for lag in range(2, min(max_lag, len(x) // 4)) if lag > 1]
    if len(lags) < 4:
        return 0.5
    tau = [np.std(x[lag:] - x[:-lag]) for lag in lags]
    tau = np.maximum(tau, 1e-12)
    return float(np.polyfit(np.log(lags), np.log(tau), 1)[0])


def variance_ratio(prices, q: int = 4) -> float:
    """Отношение дисперсий Ло–Маккинли: >1 тренд (инерция), <1 возврат к среднему, ≈1 случайность."""
    r = np.diff(np.log(np.asarray(prices, dtype=float)))
    if len(r) < q * 4:
        return 1.0
    v1 = np.var(r, ddof=1)
    rq = np.convolve(r, np.ones(q), "valid")
    return float(np.var(rq, ddof=1) / (q * v1)) if v1 > 0 else 1.0


def autocorr(prices, lag: int = 1) -> float:
    r = pd.Series(np.diff(np.log(np.asarray(prices, dtype=float))))
    return float(r.autocorr(lag)) if len(r) > lag + 2 else 0.0


def realized_vol(prices, periods_per_year: float = 24 * 365) -> float:
    r = np.diff(np.log(np.asarray(prices, dtype=float)))
    return float(np.std(r, ddof=1) * math.sqrt(periods_per_year)) if len(r) > 2 else 0.0


def vol_percentile(prices, window: int = 24, history: int = 24 * 30) -> float:
    """Где текущая волатильность (за window) среди своих значений за history: 0 — тишина, 1 — буря."""
    r = pd.Series(np.diff(np.log(np.asarray(prices, dtype=float))))
    v = r.rolling(window, min_periods=window).std().dropna().tail(history)
    if len(v) < 10:
        return 0.5
    return float((v < v.iloc[-1]).mean())


def zscore(s: pd.Series, n: int = 48) -> pd.Series:
    m = s.rolling(n, min_periods=n).mean()
    sd = s.rolling(n, min_periods=n).std(ddof=0)
    return (s - m) / sd.replace(0, np.nan)


def beta_corr(a, b) -> tuple[float, float]:
    """Бета и корреляция доходностей a к b (например, монеты к BTC)."""
    ra = np.diff(np.log(np.asarray(a, dtype=float)))
    rb = np.diff(np.log(np.asarray(b, dtype=float)))
    n = min(len(ra), len(rb))
    if n < 5:
        return 0.0, 0.0
    ra, rb = ra[-n:], rb[-n:]
    vb = np.var(rb, ddof=1)
    beta = float(np.cov(ra, rb, ddof=1)[0, 1] / vb) if vb > 0 else 0.0
    return beta, float(np.corrcoef(ra, rb)[0, 1])


def adf_stat(x, lags: int = 1) -> float:
    """Статистика Дики–Фуллера (с константой). Меньше −2.86 → ряд стационарен на 5% (возвращается к среднему).
    Для пар: x = лог-цена A − β·лог-цена B."""
    y = np.asarray(x, dtype=float)
    dy = np.diff(y)
    if len(dy) < lags + 10:
        return 0.0
    rows = []
    for t in range(lags, len(dy)):
        rows.append([1.0, y[t]] + [dy[t - i] for i in range(1, lags + 1)])
    X = np.asarray(rows)
    Y = dy[lags:]
    beta, *_ = np.linalg.lstsq(X, Y, rcond=None)
    res = Y - X @ beta
    s2 = res @ res / max(len(Y) - X.shape[1], 1)
    cov = s2 * np.linalg.pinv(X.T @ X)
    se = math.sqrt(max(cov[1, 1], 1e-18))
    return float(beta[1] / se)


def half_life(x) -> float:
    """Период полураспада отклонения (в свечах): за сколько спред обычно возвращается наполовину."""
    y = np.asarray(x, dtype=float)
    if len(y) < 10:
        return math.inf
    dy, lag = np.diff(y), y[:-1] - y[:-1].mean()
    b = float(np.dot(lag, dy) / max(np.dot(lag, lag), 1e-18))
    return float(-math.log(2) / b) if b < 0 else math.inf


# ---------------- режим рынка ----------------
REGIME_NAMES = {"trend_up": "тренд вверх", "trend_down": "тренд вниз", "range": "боковик",
                "storm": "буря (высокая волатильность)", "quiet": "затишье", "unknown": "мало данных"}


def regime(bars: pd.DataFrame) -> dict:
    """Метка режима по часовым свечам: ADX (сила тренда), эффективность Кауфмана, Хёрст, перцентиль волатильности.
    Правило простое и прозрачное, чтобы бот и человек понимали, почему метка такая."""
    from . import ta
    if len(bars) < 60:
        return {"label": "unknown", "adx": 0.0, "er": 0.0, "hurst": 0.5, "vol_pct": 0.5}
    c = bars["close"]
    a = ta.adx(bars).iloc[-1]
    er = float(ta.efficiency_ratio(c, 24).iloc[-1])
    h = hurst(c.tail(240).to_numpy())
    vp = vol_percentile(c.to_numpy())
    adx_v = float(a["adx"]) if pd.notna(a["adx"]) else 0.0
    if vp >= 0.9:
        label = "storm"
    elif adx_v >= 25 and er >= 0.3:
        label = "trend_up" if a["plus_di"] > a["minus_di"] else "trend_down"
    elif vp <= 0.1:
        label = "quiet"
    else:
        label = "range"
    return {"label": label, "adx": adx_v, "er": er, "hurst": h, "vol_pct": vp}


# ---------------- проверка без заглядывания вперёд ----------------
def walk_forward_splits(n: int, train: int, test: int, step: int | None = None) -> list[tuple[range, range]]:
    """Скользящие окна: обучаемся на [i, i+train), проверяем на [i+train, i+train+test). Пересечений нет."""
    step = step or test
    out, i = [], 0
    while i + train + test <= n:
        out.append((range(i, i + train), range(i + train, i + train + test)))
        i += step
    return out


# ---------------- маленькое машинное обучение (исследования) ----------------
def logit_fit(X, y, l2: float = 1.0, iters: int = 300, lr: float = 0.1) -> np.ndarray:
    """Логистическая регрессия с L2 (градиентный спуск). Признаки стандартизуются внутри; веса [μ, σ, w]."""
    X = np.asarray(X, dtype=float)
    y = np.asarray(y, dtype=float)
    mu, sd = X.mean(axis=0), X.std(axis=0)
    sd[sd == 0] = 1.0
    Z = np.c_[np.ones(len(X)), (X - mu) / sd]
    w = np.zeros(Z.shape[1])
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(Z @ w, -30, 30)))
        g = Z.T @ (p - y) / len(y) + l2 * np.r_[0, w[1:]] / len(y)
        w -= lr * g
    return np.concatenate([mu, sd, w])


def logit_predict(model: np.ndarray, X) -> np.ndarray:
    X = np.asarray(X, dtype=float)
    k = X.shape[1]
    mu, sd, w = model[:k], model[k:2 * k], model[2 * k:]
    Z = np.c_[np.ones(len(X)), (X - mu) / sd]
    return 1 / (1 + np.exp(-np.clip(Z @ w, -30, 30)))
