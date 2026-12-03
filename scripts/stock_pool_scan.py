"""Разведка пула акций/ETF (03.12.2026). Только отчёт, в торговлю не идёт.

Для каждой бумаги: ликвидность ($ оборот), ATR%, годовая волатильность, бета к SPY, гэпы на открытии,
средняя корреляция с остальными; проверка на истории RSI-2 (Коннорс, как у бота rsi2), моментум 12-1 и 3 мес;
пробой утра (15 мин) на 5-минутных свечах за последние ~60 дней. Даты отчётностей — из yfinance.
Запуск: python scripts/stock_pool_scan.py --out pool_scan
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

CURRENT = {
    "sideavg": ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "JPM", "V", "MA", "UNH", "HD", "PG",
                "KO", "PEP", "COST", "XOM", "JNJ", "WMT", "LLY"],
    "orb": ["QQQ", "SPY"],
    "rsi2": ["SPY", "QQQ", "IWM", "DIA", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "JPM", "XOM", "COST", "LLY"],
    "macro": ["SPY", "QQQ", "EFA", "EEM", "GLD", "SLV", "TLT", "IEF", "UUP", "USO", "DBA", "XLE"],
}
CANDIDATES = ["XLK", "XLF", "XLV", "XLY", "XLP", "XLI", "XLU", "XLB", "XLC", "XLRE", "SMH", "IBB", "KRE", "XBI",
              "TSLA", "AMD", "NFLX", "BRK-B", "MU", "PLTR", "COIN", "MSTR", "BAC", "CAT", "GS", "ORCL", "CRM",
              "TQQQ", "SOXL", "DBC", "SHY", "TIP", "HYG", "VNQ", "EWJ", "FXI", "GDX", "UNG", "CPER", "FXE", "BITO"]
COST = 0.0005   # на сторону: проскальзывание + сборы


def rsi(c: pd.Series, n=2):
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def rsi2_bt(df: pd.DataFrame, start=None):
    c = df["Close"]
    r, s200, s5 = rsi(c), c.rolling(200).mean(), c.rolling(5).mean()
    trades, i, n = [], 200, len(c)
    while i < n - 1:
        if c.iloc[i] > s200.iloc[i] and r.iloc[i] < 10 and (start is None or c.index[i] >= start):
            e, j = c.iloc[i], i + 1
            while j < n - 1 and not (c.iloc[j] > s5.iloc[j]) and j - i < 5:
                j += 1
            trades.append(c.iloc[j] / e - 1 - 2 * COST)
            i = j + 1
        else:
            i += 1
    t = np.array(trades)
    if not len(t):
        return {"n": 0}
    w, l = t[t > 0].sum(), -t[t <= 0].sum()
    return {"n": int(len(t)), "win": float((t > 0).mean()), "avg": float(t.mean()),
            "pf": float(w / l) if l > 0 else 99.0, "worst": float(t.min()), "sum": float(t.sum())}


def orb_bt(sym):
    try:
        m = yf.download(sym, period="60d", interval="5m", auto_adjust=False, progress=False, prepost=False)
    except Exception as e:  # noqa
        return {"err": str(e)}
    if m is None or m.empty:
        return {"n": 0}
    if isinstance(m.columns, pd.MultiIndex):
        m.columns = m.columns.get_level_values(0)
    m.index = m.index.tz_convert("America/New_York")
    res = []
    for day, g in m.groupby(m.index.date):
        g = g.between_time("09:30", "15:55")
        if len(g) < 60:
            continue
        orr = g.between_time("09:30", "09:40")   # три 5-минутные свечи = 15 минут
        hi, lo = orr["High"].max(), orr["Low"].min()
        w = (hi - lo) / orr["Close"].iloc[-1]
        if not (0.0015 <= w <= 0.02):
            continue
        rest = g.between_time("09:45", "15:55")
        pos = None
        for ts, b in rest.iterrows():
            t = ts.time()
            if pos is None:
                if t > pd.Timestamp("11:30").time():
                    break
                if b["Close"] > hi:
                    pos = (1, b["Close"], lo)
                elif b["Close"] < lo:
                    pos = (-1, b["Close"], hi)
                continue
            d, e, stop = pos
            R = abs(e - stop)
            if (d > 0 and b["Low"] <= stop) or (d < 0 and b["High"] >= stop):
                res.append(-1 - 2 * COST * e / R)
                break
            if t >= pd.Timestamp("15:50").time():
                res.append(d * (b["Close"] - e) / R - 2 * COST * e / R)
                break
    t = np.array(res)
    if not len(t):
        return {"n": 0}
    return {"n": int(len(t)), "win": float((t > 0).mean()), "avgR": float(t.mean()), "sumR": float(t.sum())}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="pool_scan")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    syms = sorted({s for v in CURRENT.values() for s in v} | set(CANDIDATES))
    raw = yf.download(syms, period="11y", interval="1d", auto_adjust=True, group_by="ticker", progress=False,
                      threads=True)
    closes, rows = {}, []
    for s in syms:
        try:
            df = raw[s].dropna()
        except KeyError:
            continue
        if len(df) < 260:
            continue
        closes[s] = df["Close"]
        c, h, l, o, v = df["Close"], df["High"], df["Low"], df["Open"], df["Volume"]
        tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
        last = df.iloc[-252:]
        gap = (o / c.shift() - 1).iloc[-252:]
        rows.append({
            "sym": s,
            "price": float(c.iloc[-1]),
            "dollar_vol_m": float((c * v).iloc[-60:].mean() / 1e6),
            "atr_pct": float((tr / c).iloc[-20:].mean()),
            "vol_1y": float(np.log(last["Close"]).diff().std() * math.sqrt(252)),
            "gap2_pct": float((gap.abs() > 0.02).mean()),
            "gap_max": float(gap.abs().max()),
            "mom_3m": float(c.iloc[-1] / c.iloc[-64] - 1),
            "mom_12_1": float(c.iloc[-22] / c.iloc[-253] - 1),
            "above_200": bool(c.iloc[-1] > c.iloc[-200:].mean()),
            "rsi2_10y": rsi2_bt(df),
            "rsi2_3y": rsi2_bt(df, start=df.index[-756]),
        })
    px = pd.DataFrame(closes).dropna(how="all")
    ret = np.log(px).diff().iloc[-252:]
    corr = ret.corr()
    spy = ret["SPY"]
    for r in rows:
        s = r["sym"]
        r["beta"] = float(ret[s].cov(spy) / spy.var())
        r["corr_spy"] = float(corr.loc[s, "SPY"])
    corr.round(2).to_csv(out / "corr_1y.csv")
    # пробой утра — на кандидатах с большим оборотом
    orb_syms = ["SPY", "QQQ", "IWM", "DIA", "NVDA", "TSLA", "AMD", "AAPL", "MSFT", "AMZN", "META", "GOOGL", "AVGO",
                "PLTR", "COIN", "MSTR", "SMH", "XLF", "XLE", "NFLX", "MU", "TQQQ", "SOXL"]
    orb = {s: orb_bt(s) for s in orb_syms}
    # отчётности
    earn = {}
    for s in syms:
        try:
            cal = yf.Ticker(s).calendar
            d = cal.get("Earnings Date") if isinstance(cal, dict) else None
            if d:
                earn[s] = [str(x) for x in d]
        except Exception:  # noqa
            pass
    # средняя корреляция внутри пулов
    def avgc(lst):
        lst = [x for x in lst if x in corr]
        m = corr.loc[lst, lst].values
        return float((m.sum() - len(lst)) / (len(lst) ** 2 - len(lst))) if len(lst) > 1 else None
    pools = {k: avgc(v) for k, v in CURRENT.items()}
    json.dump({"rows": rows, "orb": orb, "earnings": earn, "pool_corr": pools,
               "asof": str(px.index[-1].date())}, open(out / "scan.json", "w"), indent=1, default=str)
    print(json.dumps({"asof": str(px.index[-1].date()), "n": len(rows), "pool_corr": pools}, indent=1))


if __name__ == "__main__":
    main()
