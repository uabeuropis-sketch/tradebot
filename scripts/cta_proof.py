"""03.12: «не изобретаем велосипед — берём у лучших». Проверка стратегий фондов управляемых фьючерсов (CTA) и
рыночно-нейтральных фондов на нашей истории Binance 2020–2026, отдельно в ПАДАЮЩЕМ рынке (BTC ниже средней 200 дней).

Что проверяем (как у лучших, без подгонки параметров — классические значения из публикаций):
  tsmom_ls     — трендследование по многим монетам (Moskowitz-Ooi-Pedersen 2012, AQR, Man AHL): знак доходности за
                 20/60/120 дней, размер обратно волатильности (цель 40% годовых на монету / N), лонг и шорт;
  tsmom_short  — то же, только шорты (для учебного кошелька в падении);
  tsmom_short_f — только шорты и только когда BTC ниже средней 200 дней;
  xs_mom       — кросс-секционный моментум (Jegadeesh-Titman; Liu-Tsyvinski 2021 для крипты): лонг 3 сильнейших,
                 шорт 3 слабейших за 30 дней, нейтрально к рынку;
  xs_weak_btc  — шорт 3 слабейших против лонга BTC на ту же сумму;
  carry        — базис/фандинг (как у нейтральных крипто-фондов): лонг спот + шорт бессрочного фьючерса, когда
                 средний фандинг за 3 дня > 0,01% за 8 ч; доход — фандинг минус комиссии (4 ноги).
Издержки: 0,04% за сторону на оборот (мейкер с запасом), пессимизм — 0,06%. Сделки по закрытию дня, сигнал по прошлому.
Вердикт «проходит в падении»: в днях падения средний доход > 0 в обеих половинах истории и Шарп падения > 0,5.

python scripts/cta_proof.py --download ../cta   — скачать дневные свечи и фандинг (data.binance.vision) и прогнать
python scripts/cta_proof.py --data ../cta        — только прогнать
Итог — строка CTA_PROOF_JSON {...} в журнале и таблица markdown.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import time
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

COINS = ["BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOGE", "AVAX", "LINK", "DOT", "LTC", "TRX", "NEAR", "ATOM", "UNI",
         "FIL", "ETC", "BCH", "AAVE", "INJ"]
K_URL = "https://data.binance.vision/data/spot/monthly/klines/{s}USDT/1d/{s}USDT-1d-{y}-{m:02d}.zip"
F_URL = "https://data.binance.vision/data/futures/um/monthly/fundingRate/{s}USDT/{s}USDT-fundingRate-{y}-{m:02d}.zip"


def _months(start=(2020, 1)):
    y, m = start
    end = time.gmtime()[:2]
    while (y, m) < tuple(end):
        yield y, m
        m += 1
        if m > 12:
            y, m = y + 1, 1


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            z = zipfile.ZipFile(io.BytesIO(r.read()))
            return z.read(z.namelist()[0]).decode().splitlines()
    except Exception:  # noqa: BLE001 — монеты/фьючерса ещё не было
        return []


def download(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for c in COINS:
        k, f = folder / f"{c}.csv", folder / f"{c}_funding.csv"
        if not k.exists():
            rows = []
            for y, m in _months():
                for line in _get(K_URL.format(s=c, y=y, m=m)):
                    p = line.split(",")
                    if p[0].isdigit():
                        t = int(p[0])
                        rows.append((t // 1000000 if t > 10 ** 14 else t // 1000, p[4]))
            with k.open("w", newline="") as fh:
                csv.writer(fh).writerows([("t", "close")] + sorted(set(rows)))
        if not f.exists():
            rows = []
            for y, m in _months():
                for line in _get(F_URL.format(s=c, y=y, m=m)):
                    p = line.split(",")
                    if p[0].isdigit():
                        rows.append((int(p[0]) // 1000, p[-1]))
            with f.open("w", newline="") as fh:
                csv.writer(fh).writerows([("t", "rate")] + sorted(set(rows)))
        print(c, flush=True)


def load(folder: Path):
    px, fu = {}, {}
    for c in COINS:
        k = folder / f"{c}.csv"
        if k.exists():
            d = pd.read_csv(k)
            if len(d):
                px[c] = pd.Series(d["close"].values, index=pd.to_datetime(d["t"], unit="s").dt.normalize())
        f = folder / f"{c}_funding.csv"
        if f.exists():
            d = pd.read_csv(f)
            if len(d):
                fu[c] = pd.Series(d["rate"].astype(float).values,
                                  index=pd.to_datetime(d["t"], unit="s").dt.normalize()).groupby(level=0).sum()
    P = pd.DataFrame(px).sort_index()
    P = P[~P.index.duplicated()]
    F = pd.DataFrame(fu).reindex(P.index) if fu else pd.DataFrame(index=P.index)
    return P, F


def run(P: pd.DataFrame, F: pd.DataFrame, fee: float) -> tuple[dict, pd.Series]:
    R = P.pct_change(fill_method=None)
    vol = R.rolling(30).std() * np.sqrt(365)
    s = sum(np.sign(P / P.shift(n) - 1) for n in (20, 60, 120)) / 3
    btc = P["BTC"]
    down = btc < btc.rolling(200).mean()
    nact = P.notna().sum(axis=1).clip(lower=1)
    base = (0.40 / vol).clip(upper=4).div(nact, axis=0)
    W = {}
    W["tsmom_ls"] = (s * base).fillna(0)
    W["tsmom_short"] = (s.clip(upper=0) * base).fillna(0)
    W["tsmom_short_f"] = W["tsmom_short"].mul(down.astype(float), axis=0)
    m30 = P / P.shift(30) - 1
    rk = m30.rank(axis=1)
    n = m30.notna().sum(axis=1)
    top = rk.ge(n - 2, axis=0) & (n >= 8).values[:, None]
    bot = rk.le(3, axis=0) & (n >= 8).values[:, None]
    W["xs_mom"] = (top.astype(float) - bot.astype(float)) / 6
    xw = -bot.astype(float) / 6
    xw["BTC"] = xw["BTC"] + 0.5 * (n >= 8)
    W["xs_weak_btc"] = xw
    out = {}
    for k, w in W.items():
        gross = w.abs().sum(axis=1)
        w = w.div(gross.clip(lower=2.0), axis=0) * 2.0              # плечо портфеля ≤ 2
        ret = (w.shift(1) * R).sum(axis=1) - fee * w.diff().abs().sum(axis=1).shift(1).fillna(0)
        out[k] = ret
    if len(F.columns):
        f3 = F.rolling(9, min_periods=3).mean() * 3                   # средний дневной фандинг за 3 дня
        on = (f3.shift(1) > 0.0003).astype(float)                      # > 0,01% за 8 ч
        on = on.where(P.notna(), 0)
        k_on = on.sum(axis=1).clip(lower=1)
        w = on.div(k_on, axis=0) * 0.5                                 # половина капитала в споте, половина — маржа
        ret = (w * F.fillna(0)).sum(axis=1) - 2 * fee * w.diff().abs().sum(axis=1).fillna(0)
        out["carry"] = ret
    return out, down


def stats(r: pd.Series, mask: pd.Series | None = None) -> dict:
    r = r.dropna()
    if mask is not None:
        r = r[mask.reindex(r.index).fillna(False)]
    if len(r) < 60:
        return {"days": int(len(r))}
    eq = (1 + r).cumprod()
    dd = float((eq / eq.cummax() - 1).min())
    return {"days": int(len(r)), "month": round(float(r.mean() * 30.4 * 100), 2),
            "sharpe": round(float(r.mean() / (r.std() + 1e-12) * np.sqrt(365)), 2), "dd": round(dd * 100, 1)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--download")
    ap.add_argument("--data")
    a = ap.parse_args()
    folder = Path(a.download or a.data)
    if a.download:
        download(folder)
    P, F = load(folder)
    P = P[P.index >= "2020-01-01"]
    F = F.reindex(P.index)
    mid = P.index[len(P) // 2]
    res = {"period": f"{P.index[0].date()}…{P.index[-1].date()}", "coins": int(P.shape[1]),
           "funding_coins": int(F.notna().any().sum()), "mid": str(mid.date())}
    lines = [f"# CTA на истории Binance {res['period']}, {res['coins']} монет; падение = BTC ниже средней 200 дней", "",
             "| стратегия | издержки | весь период %/мес | Шарп | просадка | падение %/мес | Шарп | 1-я пол. | 2-я пол. | вердикт |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for fee in (0.0004, 0.0006):
        out, down = run(P, F, fee)
        res[f"down_days_{fee}"] = int(down.sum())
        for k, r in out.items():
            a_ = stats(r)
            d_ = stats(r, down)
            h1 = stats(r[r.index < mid], down)
            h2 = stats(r[r.index >= mid], down)
            ok = (d_.get("month", -1) > 0 and h1.get("month", -1) > 0 and h2.get("month", -1) > 0
                  and d_.get("sharpe", 0) > 0.5)
            res[f"{k}@{fee}"] = {"all": a_, "down": d_, "h1": h1, "h2": h2, "ok": ok}
            lines.append(f"| {k} | {fee * 100:.2f}% | {a_.get('month')} | {a_.get('sharpe')} | {a_.get('dd')}% | "
                         f"{d_.get('month')} | {d_.get('sharpe')} | {h1.get('month')} | {h2.get('month')} | "
                         f"{'✅ проходит' if ok else '❌'} |")
    print("\n".join(lines))
    print("CTA_PROOF_JSON " + json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
