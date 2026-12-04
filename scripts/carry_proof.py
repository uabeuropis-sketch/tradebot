"""04.12: капсула «фандинг и базис» — техосмотр на истории, как это делают базисные крипто-фонды.

Станислав 04.12: «остальные виды торговли на Bybit (фандинг и т.д.) — тоже запускаешь параллельно?», «аккуратно,
кодом, чтобы не было шумом». Правило проекта №3: история — техосмотр, главный судья — живой рынок. Здесь меряем,
сколько дают и где ломаются три классических подхода, с комиссиями Bybit (не Binance) и пессимистом.

Данные: data.binance.vision (у Bybit нет открытых архивов, а из облака США биржи закрыты) — 8-часовые свечи спота и
бессрочного фьючерса и история фандинга 2022–2026 по 30 ликвидным монетам. Фандинг Binance и Bybit по крупным
монетам почти совпадает (одни и те же арбитражёры). Шаг — 8 ч (момент расчёта фандинга), сигнал только по прошлому.

Подходы (как у топов → наш гибрид под скорость описан в docs/CARRY_RU.md):
  cash_carry_T — cash-and-carry (Ethena, базисные фонды, Jump/Wintermute): спот в лонг + перп в шорт на ту же
                 сумму. Вход: средний фандинг за 3 дня ≥ T годовых и последний > 0; выход: средний за сутки < T/3
                 или два отрицательных подряд. До 8 монет, лучшие по фандингу. Деньги пары: спот целиком + маржа
                 шорта при плече 3 → 75% капитала в споте. Доход = фандинг + дрейф базиса − комиссии 4 ног.
  disp         — разброс фандинга («фактор кэрри», AQR/Koijen et al. «Carry» 2018 для крипты): перп-перп, шорт 4 монет
                 с самым высоким фандингом за 3 дня, лонг 4 с самым низким, поровну долларов (нейтрально к рынку).
                 Держим, пока монета в верхней/нижней восьмёрке. Доход = цена ног + фандинг − комиссии перпа.
  disp_beta    — то же, ноги выровнены по бете к BTC за 30 дней (нейтрально к BTC, а не к долларам).
  extreme_h    — только крайности: шорт перпа с фандингом ≥ 30% годовых, лонг перпа с ≤ −15%, остаток беты
                 закрываем перпом BTC. Стоп ноги −8% от входа (золотое правило).
Комиссии Bybit (не VIP): спот 0,1% мейкер и тейкер, перп 0,02% мейкер / 0,055% тейкер. База — мейкер на перпе,
пессимист — тейкер везде + 0,02% проскальзывания на ногу.

python scripts/carry_proof.py --download ../carry   — скачать и прогнать (CI carry-proof)
python scripts/carry_proof.py --data ../carry       — только прогнать
Итог — строка CARRY_PROOF_JSON {...} и таблица markdown.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

COINS = ["BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOGE", "AVAX", "LINK", "DOT", "LTC", "TRX", "NEAR", "ATOM", "UNI",
         "FIL", "ETC", "BCH", "AAVE", "INJ", "APT", "ARB", "OP", "SUI", "SEI", "TIA", "WLD", "PEPE", "WIF", "ORDI"]
PERP_SYM = {"PEPE": "1000PEPE"}            # у фьючерса Binance множитель в имени
SPOT_URL = "https://data.binance.vision/data/spot/monthly/klines/{s}USDT/8h/{s}USDT-8h-{y}-{m:02d}.zip"
PERP_URL = "https://data.binance.vision/data/futures/um/monthly/klines/{s}USDT/8h/{s}USDT-8h-{y}-{m:02d}.zip"
FUND_URL = "https://data.binance.vision/data/futures/um/monthly/fundingRate/{s}USDT/{s}USDT-fundingRate-{y}-{m:02d}.zip"
START = (2022, 1)
BAR_H = 8
PER_YEAR = 365 * 24 / BAR_H

# Комиссии Bybit (за сторону, доля номинала)
FEES = {
    "base": {"spot": 0.0010, "perp": 0.0002, "slip": 0.0},
    "pess": {"spot": 0.0010, "perp": 0.00055, "slip": 0.0002},
}


def _months(start=START):
    y, m = start
    end = time.gmtime()[:2]
    while (y, m) < tuple(end):
        yield y, m
        m += 1
        if m > 12:
            y, m = y + 1, 1


def _get(url):
    for i in range(3):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                z = zipfile.ZipFile(io.BytesIO(r.read()))
                return z.read(z.namelist()[0]).decode().splitlines()
        except urllib.error.HTTPError as e:  # 404 — монеты/месяца не было
            if e.code == 404:
                return []
        except Exception:  # noqa: BLE001
            time.sleep(1 + i)
    return []


def _ts(x: str) -> int:
    t = int(x)
    return t // 1_000_000 if t > 10 ** 14 else t // 1000


def _fetch(kind: str, coin: str) -> list[tuple[int, str]]:
    sym = PERP_SYM.get(coin, coin) if kind != "spot" else coin
    url = {"spot": SPOT_URL, "perp": PERP_URL, "fund": FUND_URL}[kind]
    rows = []
    for y, m in _months():
        for line in _get(url.format(s=sym, y=y, m=m)):
            p = line.split(",")
            if p[0].isdigit():
                rows.append((_ts(p[0]), p[4] if kind != "fund" else p[-1]))
    return rows


def download(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    jobs = [(k, c) for c in COINS for k in ("spot", "perp", "fund") if not (folder / f"{c}_{k}.csv").exists()]

    def one(job):
        k, c = job
        rows = _fetch(k, c)
        with (folder / f"{c}_{k}.csv").open("w", newline="") as fh:
            csv.writer(fh).writerows([("t", "v")] + sorted(set(rows)))
        return f"{c} {k} {len(rows)}"

    with ThreadPoolExecutor(12) as ex:
        for s in ex.map(one, jobs):
            print(s, flush=True)


def load(folder: Path):
    S, P, F = {}, {}, {}
    for c in COINS:
        for k, dst in (("spot", S), ("perp", P), ("fund", F)):
            f = folder / f"{c}_{k}.csv"
            if not f.exists():
                continue
            d = pd.read_csv(f)
            if not len(d):
                continue
            idx = pd.to_datetime(d["t"], unit="s")
            if k == "fund":                    # фандинг 4 ч/1 ч у части монет → сумма за 8-часовое окно
                idx = idx.dt.ceil(f"{BAR_H}h")
                dst[c] = pd.Series(d["v"].astype(float).values, index=idx).groupby(level=0).sum()
            else:                              # свеча 8 ч открывается в t, закрытие — в t+8ч
                dst[c] = pd.Series(d["v"].astype(float).values, index=idx + pd.Timedelta(hours=BAR_H))
    P = pd.DataFrame(P).sort_index()
    P = P[~P.index.duplicated()]
    S = pd.DataFrame(S).reindex(P.index)
    F = pd.DataFrame(F).reindex(P.index)
    if "PEPE" in P:                             # 1000PEPE: цена ×1000 — на доходность не влияет
        pass
    return S, P, F


# ---------- метрики ----------
def metrics(ret: pd.Series, btc: pd.Series, gross: pd.Series | None = None, trades: int = 0) -> dict:
    ret = ret.fillna(0)
    eq = (1 + ret).cumprod()
    yrs = max(len(ret) / PER_YEAR, 1e-9)
    ann = eq.iloc[-1] ** (1 / yrs) - 1 if eq.iloc[-1] > 0 else -1.0
    sd = ret.std() * np.sqrt(PER_YEAR)
    dd = float((eq / eq.cummax() - 1).min())
    d_ret = (1 + ret).resample("1D").prod() - 1
    d_btc = btc.pct_change(fill_method=None).resample("1D").apply(lambda x: (1 + x).prod() - 1)
    j = pd.concat([d_ret, d_btc], axis=1).dropna()
    beta = float(np.cov(j.iloc[:, 0], j.iloc[:, 1])[0, 1] / j.iloc[:, 1].var()) if len(j) > 30 else 0.0
    m = (1 + ret).resample("ME").prod() - 1
    return {"ann_pct": round(100 * ann, 2), "month_pct": round(100 * ((1 + ann) ** (1 / 12) - 1), 2),
            "sharpe": round(float(ret.mean() * PER_YEAR / sd), 2) if sd > 0 else 0.0,
            "max_dd_pct": round(100 * dd, 2), "beta_btc": round(beta, 3),
            "months_up_pct": round(100 * float((m > 0).mean()), 0) if len(m) else 0,
            "worst_month_pct": round(100 * float(m.min()), 2) if len(m) else 0.0,
            "gross_avg": round(float(gross.mean()), 2) if gross is not None else None,
            "in_market_pct": round(100 * float((gross > 0.01).mean()), 0) if gross is not None else None,
            "trades": int(trades)}


# ---------- подходы ----------
def cash_carry(S, P, F, enter_ann: float, fee: dict, max_n: int = 8, spot_frac: float = 0.75):
    """Спот лонг + перп шорт. Возвращает (доход на капитал за шаг, валовая экспозиция, число входов,
    доход только от фандинга)."""
    rs = S.pct_change(fill_method=None)
    rp = P.pct_change(fill_method=None)
    f = F.fillna(0.0)
    avg3 = F.rolling(9, min_periods=6).mean() * 3 * 365          # годовых
    avg1 = F.rolling(3, min_periods=2).mean() * 3 * 365
    held: dict[str, float] = {}
    rets, gross, carry_only = [], [], []
    n_in = 0
    exit_ann = enter_ann / 3
    cols = list(P.columns)
    ok = S.notna() & P.notna()
    for i, t in enumerate(P.index):
        r = 0.0
        c_only = 0.0
        w = spot_frac / max_n                                       # номинал одной ноги на монету, доля капитала
        # 1) доход за шаг (t-1, t] по позициям, открытым на t-1
        for c in held:
            ds, dp = rs.at[t, c], rp.at[t, c]
            if np.isnan(ds) or np.isnan(dp):
                continue
            r += w * (ds - dp + f.at[t, c])                          # шорт перпа получает фандинг
            c_only += w * f.at[t, c]
        # 2) решения на t по известному к t
        for c in list(held):
            a1, ft = avg1.at[t, c], f.at[t, c]
            prev = f.iloc[i - 1][c] if i else 0
            if not ok.at[t, c] or (not np.isnan(a1) and a1 < exit_ann) or (ft < 0 and prev < 0):
                r -= w * (fee["spot"] + fee["perp"] + 2 * fee["slip"])
                del held[c]
        if len(held) < max_n:
            cand = []
            for c in cols:
                if c in held or not ok.at[t, c]:
                    continue
                a3 = avg3.at[t, c]
                if not np.isnan(a3) and a3 >= enter_ann and f.at[t, c] > 0:
                    cand.append((a3, c))
            for _a, c in sorted(cand, reverse=True)[: max_n - len(held)]:
                held[c] = 1.0
                n_in += 1
                r -= w * (fee["spot"] + fee["perp"] + 2 * fee["slip"])
        rets.append(r)
        carry_only.append(c_only)
        gross.append(2 * w * len(held))
    idx = P.index
    return pd.Series(rets, idx), pd.Series(gross, idx), n_in, pd.Series(carry_only, idx)


def dispersion(P, F, fee: dict, k: int = 4, keep: int = 8, beta_neutral: bool = False, gross_lev: float = 2.0,
               stop: float = 0.0, spread_min: float = 0.0, cool_bars: int = 9):
    """Перп/перп по фандингу. stop — стоп ноги от входа (монета уходит на cool_bars шагов), spread_min — входим, только
    если разница среднего фандинга верхних и нижних k ≥ spread_min годовых (иначе книга пустая)."""
    rp = P.pct_change(fill_method=None)
    f = F.fillna(0.0)
    avg3 = F.rolling(9, min_periods=6).mean()
    b_ret = rp["BTC"]
    beta = rp.rolling(90, min_periods=60).cov(b_ret).div(b_ret.rolling(90, min_periods=60).var(), axis=0).clip(0.3, 3)
    w_prev = pd.Series(0.0, index=P.columns)
    longs: set = set()
    shorts: set = set()
    rets, gross, carry_only = [], [], []
    n_in = 0
    cum: dict = {}
    cool: dict = {}
    for i_t, t in enumerate(P.index):
        a = avg3.loc[t].dropna()
        a = a[P.loc[t, a.index].notna()]
        # доход за шаг по весам, выставленным на прошлом шаге
        rt = rp.loc[t].fillna(0)
        r = float((w_prev * rt).sum() - (w_prev * f.loc[t]).sum())   # лонг платит фандинг, шорт получает
        c_only = float(-(w_prev * f.loc[t]).sum())
        if stop:
            for c in list(longs | shorts):
                sd = 1 if c in longs else -1
                cum[c] = (1 + cum.get(c, 0.0)) * (1 + sd * (rt[c] if not np.isnan(rt[c]) else 0)) - 1
                if cum[c] <= -stop:
                    longs.discard(c)
                    shorts.discard(c)
                    cum.pop(c, None)
                    cool[c] = i_t + cool_bars
            a = a[[cool.get(c, -1) < i_t for c in a.index]]
        if len(a) >= 2 * k + 2:
            order = a.sort_values()
            if spread_min and (order.iloc[-k:].mean() - order.iloc[:k].mean()) * 3 * 365 < spread_min:
                longs, shorts = set(), set()
                order = order.iloc[0:0]
            lo_keep, hi_keep = set(order.index[:keep]), set(order.index[-keep:])
            longs = {c for c in longs if c in lo_keep}
            shorts = {c for c in shorts if c in hi_keep}
            for c in order.index:
                if len(longs) >= k:
                    break
                if c not in longs and c not in shorts:
                    longs.add(c)
                    cum[c] = 0.0
                    n_in += 1
            for c in order.index[::-1]:
                if len(shorts) >= k:
                    break
                if c not in shorts and c not in longs:
                    shorts.add(c)
                    cum[c] = 0.0
                    n_in += 1
            w = pd.Series(0.0, index=P.columns)
            side = gross_lev / 2
            if beta_neutral:
                bl = beta.loc[t, list(longs)].fillna(1.0)
                bs = beta.loc[t, list(shorts)].fillna(1.0)
                wl = side / len(longs) if longs else 0
                ws = side / len(shorts) if shorts else 0
                bL, bS = float((wl * bl).sum()), float((ws * bs).sum())
                if bL > 0 and bS > 0:                               # выровнять бету: меньше ногу с большей бетой
                    m = min(bL, bS)
                    wl, ws = wl * m / bL, ws * m / bS
                w[list(longs)] = wl
                w[list(shorts)] = -ws
            else:
                if longs:
                    w[list(longs)] = side / len(longs)
                if shorts:
                    w[list(shorts)] = -side / len(shorts)
            turn = float((w - w_prev).abs().sum())
            r -= turn * (fee["perp"] + fee["slip"])
            w_prev = w
        rets.append(r)
        carry_only.append(c_only)
        gross.append(float(w_prev.abs().sum()))
    idx = P.index
    return pd.Series(rets, idx), pd.Series(gross, idx), n_in, pd.Series(carry_only, idx)


def extreme_hedged(P, F, fee: dict, hi_ann: float = 0.30, lo_ann: float = -0.15, max_n: int = 6,
                   leg: float = 0.25, stop: float = 0.08):
    """Крайности фандинга: шорт перпа при ≥hi, лонг при ≤lo, бета закрыта перпом BTC; стоп ноги −8%."""
    rp = P.pct_change(fill_method=None)
    f = F.fillna(0.0)
    avg3 = F.rolling(9, min_periods=6).mean() * 3 * 365
    b_ret = rp["BTC"]
    beta = rp.rolling(90, min_periods=60).cov(b_ret).div(b_ret.rolling(90, min_periods=60).var(), axis=0).clip(0.3, 3)
    pos: dict[str, dict] = {}          # монета → {side, pnl с входа}
    rets, gross, carry_only = [], [], []
    n_in = 0
    cost = fee["perp"] + fee["slip"]
    for t in P.index:
        r, c_only, hedge = 0.0, 0.0, 0.0
        for c, p in list(pos.items()):
            d = rp.at[t, c]
            if np.isnan(d):
                continue
            leg_r = p["side"] * (d - f.at[t, c] * 1.0)           # лонг платит фандинг (f>0), шорт получает
            h_r = -p["side"] * p["beta"] * (rp.at[t, "BTC"] if not np.isnan(rp.at[t, "BTC"]) else 0)
            r += leg * (leg_r + h_r)
            c_only += leg * (-p["side"] * f.at[t, c])
            p["pnl"] = (1 + p["pnl"]) * (1 + p["side"] * d) - 1
        for c, p in list(pos.items()):
            a3 = avg3.at[t, c]
            back = (p["side"] < 0 and (np.isnan(a3) or a3 < hi_ann / 3)) or (p["side"] > 0 and (np.isnan(a3) or a3 > lo_ann / 3))
            if back or p["pnl"] <= -stop or np.isnan(P.at[t, c]):
                r -= leg * cost * (1 + p["beta"])
                del pos[c]
        if len(pos) < max_n:
            a = avg3.loc[t].dropna()
            cand = [(-abs(v), c, -1 if v >= hi_ann else 1) for c, v in a.items()
                    if c != "BTC" and c not in pos and (v >= hi_ann or v <= lo_ann) and not np.isnan(P.at[t, c])]
            for _v, c, s in sorted(cand)[: max_n - len(pos)]:
                b = float(beta.at[t, c]) if not np.isnan(beta.at[t, c]) else 1.0
                pos[c] = {"side": s, "beta": b, "pnl": 0.0}
                n_in += 1
                r -= leg * cost * (1 + b)
        for p in pos.values():
            hedge += p["beta"]
        rets.append(r)
        carry_only.append(c_only)
        gross.append(leg * (len(pos) + hedge))
    idx = P.index
    return pd.Series(rets, idx), pd.Series(gross, idx), n_in, pd.Series(carry_only, idx)


def vol_target(res, target: float = 0.15, look: int = 90, cap: float = 2.0):
    """Размер от волатильности (как у CTA и мульти-менеджеров): масштаб = цель / реализованная вол за 30 дней, по
    прошлому, не больше cap."""
    ret, gross, n_in, c_only = res
    vol = ret.rolling(look, min_periods=30).std() * np.sqrt(PER_YEAR)
    k = (target / vol).clip(upper=cap).shift(1).fillna(0.0)
    return ret * k, gross * k, n_in, c_only * k


def run(S, P, F) -> dict:
    btc = P["BTC"]
    half = P.index[len(P.index) // 2]
    out: dict = {"period": f"{P.index[0]:%Y-%m-%d} … {P.index[-1]:%Y-%m-%d}", "split": f"{half:%Y-%m-%d}",
                 "coins": int(P.notna().any().sum()), "results": {}}
    # фон: средний фандинг по монетам, годовых
    out["funding_ann_median_pct"] = round(float((F.mean() * 3 * 365).median() * 100), 1)
    out["neg_funding_share_pct"] = round(float((F < 0).sum().sum() / max(F.notna().sum().sum(), 1) * 100), 1)
    out["funding_ann_btc_by_year"] = {str(y): round(float(g.mean() * 3 * 365 * 100), 1)
                                      for y, g in F["BTC"].groupby(F.index.year)} if "BTC" in F else {}
    variants = []
    for T in (0.08, 0.15, 0.25):
        variants.append((f"cash_carry_{int(T * 100)}", lambda fee, T=T: cash_carry(S, P, F, T, fee)))
    variants += [("disp", lambda fee: dispersion(P, F, fee)),
                 ("disp_beta", lambda fee: dispersion(P, F, fee, beta_neutral=True)),
                 ("disp_beta_stop", lambda fee: dispersion(P, F, fee, beta_neutral=True, stop=0.08)),
                 ("disp_beta_spread", lambda fee: dispersion(P, F, fee, beta_neutral=True, stop=0.08, spread_min=0.5)),
                 ("disp_beta_vt15", lambda fee: vol_target(dispersion(P, F, fee, beta_neutral=True, stop=0.08))),
                 ("cash_carry_15_x3", lambda fee: tuple(x * 3 if i in (0, 1, 3) else x for i, x in
                                                        enumerate(cash_carry(S, P, F, 0.15, fee)))),
                 ("extreme_h", lambda fee: extreme_hedged(P, F, fee))]
    for name, fn in variants:
        for mode, fee in FEES.items():
            ret, gross, n_in, c_only = fn(fee)
            row = metrics(ret, btc, gross, n_in)
            row["is"] = metrics(ret[ret.index < half], btc[btc.index < half])["ann_pct"]
            row["oos"] = metrics(ret[ret.index >= half], btc[btc.index >= half])["ann_pct"]
            last90 = ret[ret.index >= ret.index[-1] - pd.Timedelta(days=90)]
            row["last90_pct"] = round(float((1 + last90.fillna(0)).prod() - 1) * 100, 2)
            row["carry_part_ann_pct"] = round(float(c_only.mean() * PER_YEAR * 100), 2)
            row["by_year"] = {str(y): round(float((1 + g.fillna(0)).prod() - 1) * 100, 1)
                              for y, g in ret.groupby(ret.index.year)}
            out["results"][f"{name}/{mode}"] = row
            print(name, mode, row, flush=True)
    return out


def table(res: dict) -> str:
    lines = [f"Период {res['period']}, монет {res['coins']}, раздел IS/OOS {res['split']}. "
             f"Медианный фандинг монет {res['funding_ann_median_pct']}% годовых, отрицательных расчётов {res['neg_funding_share_pct']}%; BTC по годам: "
             + ", ".join(f"{y}: {v}%" for y, v in res.get("funding_ann_btc_by_year", {}).items()),
             "",
             "| подход / комиссии | % год | %/мес | IS | OOS | 90 дн % | худший мес % | Шарп | просадка | бета BTC | фандинг % год | в рынке | экспозиция | входов |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for k, r in res["results"].items():
        lines.append(f"| {k} | {r['ann_pct']} | {r['month_pct']} | {r['is']} | {r['oos']} | {r['last90_pct']} | {r['worst_month_pct']} | {r['sharpe']} | "
                     f"{r['max_dd_pct']} | {r['beta_btc']} | {r['carry_part_ann_pct']} | {r['in_market_pct']}% | "
                     f"{r['gross_avg']} | {r['trades']} |")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--download", type=Path)
    ap.add_argument("--data", type=Path)
    a = ap.parse_args()
    folder = a.download or a.data
    if a.download:
        download(folder)
    S, P, F = load(folder)
    res = run(S, P, F)
    print("CARRY_PROOF_JSON " + json.dumps(res, ensure_ascii=False))
    print(table(res))


if __name__ == "__main__":
    main()
