"""Техосмотр календарного базиса (05.12.2026, рукав `carry_basis` капсулы кэрри): спот лонг + срочный фьючерс шорт.

Как у фондов (базисные фонды, CME-basis у хедж-фондов, Ethena/«cash-and-carry» на срочных): покупают спот, продают
квартальный фьючерс дороже спота и держат до экспирации — разница (базис) фиксируется в момент входа и не зависит от
фандинга. Наша скорость: раз в минуту видим все срочные Bybit, входим, как только годовой базис после комиссий выше
порога, и выходим РАНЬШЕ экспирации, когда базис сжался (забрали ≥75% зафиксированного) — капитал сразу в работу снова.

Данные: data.binance.vision, дневные свечи спота и квартальных USDT-M контрактов BTC/ETH 2022–2026 (у Bybit нет
открытых архивов). Цены закрытия дня; комиссии Bybit: спот 0,1%, срочный тейкер 0,055% + проскальзывание.
Итог: таблица по порогам входа (годовых после комиссий) — доход на капитал рукава, сделок, время в рынке, худшая сделка.
"""
from __future__ import annotations

import argparse
import calendar
import csv
import io
import json
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

COINS = ["BTC", "ETH"]
SPOT_URL = "https://data.binance.vision/data/spot/monthly/klines/{s}USDT/1d/{s}USDT-1d-{y}-{m:02d}.zip"
FUT_URL = "https://data.binance.vision/data/futures/um/monthly/klines/{s}/1d/{s}-1d-{y}-{m:02d}.zip"
FEES = {"base": {"spot": 0.0010, "fut": 0.00055, "slip": 0.0001},
        "pess": {"spot": 0.0010, "fut": 0.00055, "slip": 0.0005}}
DAY = 86400


def _get(url):
    for i in range(3):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                z = zipfile.ZipFile(io.BytesIO(r.read()))
                return z.read(z.namelist()[0]).decode().splitlines()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return []
        except Exception:  # noqa: BLE001
            time.sleep(1 + i)
    return []


def _ts(x: str) -> int:
    t = int(x)
    return t // 1_000_000 if t > 10 ** 14 else t // 1000


def expiries(y0=2022, y1=2026) -> list[datetime]:
    """Последняя пятница марта/июня/сентября/декабря, 08:00 UTC."""
    out = []
    for y in range(y0, y1 + 1):
        for m in (3, 6, 9, 12):
            d = calendar.monthrange(y, m)[1]
            while calendar.weekday(y, m, d) != 4:
                d -= 1
            out.append(datetime(y, m, d, 8, tzinfo=timezone.utc))
    return out


def _months_before(exp: datetime, n=7):
    y, m = exp.year, exp.month
    res = []
    for _ in range(n):
        res.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return res[::-1]


def download(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    jobs = []
    for c in COINS:
        jobs.append(("spot", c, None))
        for e in expiries():
            if e.replace(month=1, day=1) > now:
                continue
            jobs.append(("fut", c, e))

    def one(job):
        kind, c, e = job
        name = f"{c}_spot.csv" if kind == "spot" else f"{c}_{e:%y%m%d}.csv"
        if (folder / name).exists():
            return name + " есть"
        rows = []
        if kind == "spot":
            ym = [(y, m) for y in range(2021, now.year + 1) for m in range(1, 13) if (y, m) <= (now.year, now.month)]
            urls = [SPOT_URL.format(s=c, y=y, m=m) for y, m in ym if y >= 2021 and (y, m) >= (2021, 6)]
        else:
            sym = f"{c}USDT_{e:%y%m%d}"
            urls = [FUT_URL.format(s=sym, y=y, m=m) for y, m in _months_before(e) if (y, m) <= (now.year, now.month)]
        for u in urls:
            for line in _get(u):
                p = line.split(",")
                if p[0].isdigit():
                    rows.append((_ts(p[0]), p[4]))
        with (folder / name).open("w", newline="") as fh:
            csv.writer(fh).writerows([("t", "v")] + sorted(set(rows)))
        return f"{name} {len(rows)}"

    with ThreadPoolExecutor(12) as ex:
        for s in ex.map(one, jobs):
            print(s, flush=True)


def _read(p: Path) -> dict[int, float]:
    if not p.exists():
        return {}
    with p.open() as fh:
        r = csv.reader(fh)
        next(r, None)
        return {(_ts(t) if int(t) > 10 ** 11 else int(t)) // DAY * DAY: float(v) for t, v in r if float(v) > 0}


def load(folder: Path):
    data = {}
    for c in COINS:
        spot = _read(folder / f"{c}_spot.csv")
        futs = {}
        for e in expiries():
            f = _read(folder / f"{c}_{e:%y%m%d}.csv")
            if len(f) > 10:
                futs[e.timestamp()] = f
        data[c] = (spot, futs)
    return data


def run(data, enter: float, fees: dict, take: float = 0.75, min_d=7, max_d=200, early=True) -> dict:
    """Один слот на монету, капитал рукава делится поровну между монетами; номинал = 0,75 доли (спот + маржа шорта)."""
    fee_rt = 2 * (fees["spot"] + fees["fut"] + 2 * fees["slip"])
    trades, days_in, eq_curve = [], 0, []
    days_all = sorted({d for c in data for d in data[c][0]})
    pos = {c: None for c in data}
    eq = 1.0
    share = 0.75 / len(data)
    for d in days_all:
        day_pnl = 0.0
        for c, (spot, futs) in data.items():
            s = spot.get(d)
            if not s:
                continue
            p = pos[c]
            if p:
                f = futs[p["exp"]].get(d)
                left = (p["exp"] - d) / DAY
                if f is None and left > 1:
                    continue
                f = f if f is not None else s                             # экспирация: фьючерс = спот
                ret = (s / p["s"] - 1) - (f / p["f"] - 1)                 # на номинал
                cur = f / s - 1
                why = None
                if left <= 1:
                    why = "экспирация"
                elif early and cur <= (1 - take) * p["b"]:
                    why = "базис сжался"
                if why:
                    net = ret - fee_rt
                    trades.append({"coin": c, "days": (d - p["t"]) / DAY, "net": net, "why": why,
                                   "b_ann": p["ann"]})
                    day_pnl += share * (net - p["marked"])
                    pos[c] = None
                else:
                    day_pnl += share * (ret - p["marked"])
                    p["marked"] = ret
                    days_in += 1 / len(data)
            if pos[c] is None:
                best = None
                for exp, f_ser in futs.items():
                    f = f_ser.get(d)
                    left = (exp - d) / DAY
                    if f is None or not (min_d <= left <= max_d):
                        continue
                    b = f / s - 1
                    a = (b - fee_rt) * 365 / left
                    if best is None or a > best[0]:
                        best = (a, exp, f, b)
                if best and best[0] >= enter:
                    pos[c] = {"t": d, "exp": best[1], "s": s, "f": best[2], "b": best[3], "ann": best[0], "marked": 0.0}
        eq *= 1 + day_pnl
        eq_curve.append((d, eq))
    years = (days_all[-1] - days_all[0]) / DAY / 365 if days_all else 1
    peak, mdd = 1.0, 0.0
    for _, v in eq_curve:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    last365 = [v for t, v in eq_curve if t >= days_all[-1] - 365 * DAY]
    yr = (last365[-1] / last365[0] - 1) if len(last365) > 1 else 0.0
    return {"enter": enter, "cagr": eq ** (1 / years) - 1 if years > 0 else 0.0, "mdd": mdd, "trades": len(trades),
            "in_mkt": days_in / max(len(days_all), 1), "worst": min((t["net"] for t in trades), default=0.0),
            "avg_ann": sum(t["b_ann"] for t in trades) / len(trades) if trades else 0.0,
            "early": sum(1 for t in trades if t["why"] == "базис сжался"), "last365": yr}


def basis_now(data) -> list[tuple]:
    """Годовой базис после комиссий по дням последних 90 дней (медиана по ближайшему контракту ≥ 7 дней)."""
    out = []
    fee_rt = 2 * (FEES["base"]["spot"] + FEES["base"]["fut"] + 2 * FEES["base"]["slip"])
    for c, (spot, futs) in data.items():
        xs = []
        last = max(spot) if spot else 0
        for d in sorted(spot):
            if d < last - 90 * DAY:
                continue
            best = None
            for exp, f_ser in futs.items():
                f, left = f_ser.get(d), (exp - d) / DAY
                if f and 7 <= left <= 200:
                    a = (f / spot[d] - 1 - fee_rt) * 365 / left
                    best = a if best is None else max(best, a)
            if best is not None:
                xs.append(best)
        xs.sort()
        out.append((c, xs[len(xs) // 2] if xs else None, xs[-1] if xs else None, len(xs)))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--download", default="")
    ap.add_argument("--data", default="")
    a = ap.parse_args()
    folder = Path(a.download or a.data or "basis_data")
    if a.download:
        download(folder)
    data = load(folder)
    res = []
    for kind, fees in FEES.items():
        for enter in (0.04, 0.06, 0.08, 0.10, 0.12):
            r = run(data, enter, fees)
            r["fees"] = kind
            res.append(r)
        r = run(data, 0.08, fees, early=False)
        r["fees"], r["enter"] = kind, "0.08 до экспирации"
        res.append(r)
    now = basis_now(data)
    print("BASIS_PROOF_JSON " + json.dumps({"res": res, "now": now}, ensure_ascii=False))
    print("Период 2022–2026, BTC и ETH, квартальные USDT-M Binance, дневные закрытия; доход — на капитал рукава "
          "(номинал 75%, по слоту на монету)\n")
    print("| комиссии | порог годовых после комиссий | доход/год | за 365 дн | просадка | сделок | досрочно | в рынке | "
          "ср. базис входа | худшая сделка |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for r in res:
        e = r["enter"] if isinstance(r["enter"], str) else f"{r['enter']:.0%}"
        print(f"| {r['fees']} | {e} | {r['cagr']:+.1%} | {r['last365']:+.1%} | {r['mdd']:.1%} | {r['trades']} | "
              f"{r['early']} | {r['in_mkt']:.0%} | {r['avg_ann']:.1%} | {r['worst']:+.2%} |")
    print("\nБазис последних 90 дней (лучший контракт 7–200 дней, годовых после комиссий): " +
          "; ".join(f"{c}: медиана {m:.1%}, максимум {x:.1%} ({n} дн.)" if m is not None else f"{c}: нет данных"
                    for c, m, x, n in now))


if __name__ == "__main__":
    main()
