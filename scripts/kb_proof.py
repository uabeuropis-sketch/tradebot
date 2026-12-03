"""Проверка базы трейдера на длинной истории (03.12): стратегии (kb/proof.py) и полки (kb/verify.py).

python scripts/kb_proof.py --binance <папка>   — скачать часовые свечи Binance 2020–2026 (data.binance.vision) и прогнать
python scripts/kb_proof.py --data <папка с CSV t,open,high,low,close>   — прогнать на готовых свечах
Итог: kb_proof.md / kb_proof.json (и в GITHUB_STEP_SUMMARY, если запущено в CI)."""
import argparse
import csv
import io
import json
import os
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradebot.kb import proof, verify  # noqa: E402

COINS = ["BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOGE", "AVAX", "LINK", "DOT", "LTC", "TRX", "NEAR", "ATOM", "UNI",
         "FIL", "ETC", "BCH", "AAVE", "INJ"]
URL = "https://data.binance.vision/data/spot/monthly/klines/{s}USDT/1h/{s}USDT-1h-{y}-{m:02d}.zip"


def download(folder: Path, start=(2020, 1), end=None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    end = end or time.gmtime()[:2]
    for c in COINS:
        out = folder / f"{c}.csv"
        if out.exists():
            continue
        rows = []
        y, m = start
        while (y, m) < tuple(end):
            try:
                with urllib.request.urlopen(URL.format(s=c, y=y, m=m), timeout=60) as r:
                    z = zipfile.ZipFile(io.BytesIO(r.read()))
                    for line in z.read(z.namelist()[0]).decode().splitlines():
                        p = line.split(",")
                        if not p[0].isdigit():
                            continue
                        t = int(p[0])
                        t = t // 1000000 if t > 10 ** 14 else t // 1000      # с 2025 Binance отдаёт микросекунды
                        rows.append((t, p[1], p[2], p[3], p[4]))
            except Exception:  # noqa: BLE001 — монеты ещё не было в этом месяце
                pass
            m += 1
            if m > 12:
                y, m = y + 1, 1
        if rows:
            with out.open("w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["t", "open", "high", "low", "close"])
                w.writerows(sorted(set(rows)))
        print(c, len(rows), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--binance")
    ap.add_argument("--data")
    ap.add_argument("--out", default="kb_proof")
    ap.add_argument("--fee", type=float, default=proof.FEE, help="издержки за круг (0.0012 — тейкер; 0.0004 — мейкер)")
    ap.add_argument("--no-shelves", action="store_true")
    a = ap.parse_args()
    proof.FEE = a.fee
    folder = Path(a.binance or a.data)
    if a.binance:
        download(folder)
    hist = verify.load(folder, max_coins=40)
    b = hist["BTC"]
    period = time.strftime("%m.%Y", time.gmtime(b[250].t)) + "–" + time.strftime("%m.%Y", time.gmtime(b[-1].t))
    rows = proof.run_all(hist)
    md = proof.markdown(rows, period).replace("30 монет", f"{len(hist)} монет")
    if a.fee != 0.0012:
        md = md.replace("издержки 0,12% за круг", f"издержки {a.fee:.2%} за круг".replace(".", ","))
    vr = [] if a.no_shelves else verify.evaluate(verify.run(folder))
    if vr:
        md += "\n" + verify.markdown(vr, period)
    Path(a.out + ".md").write_text(md)
    Path(a.out + ".json").write_text(json.dumps({"period": period, "strategies": rows, "shelves": vr}, ensure_ascii=False))
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(md)
    print(md)
    print("KB_PROOF_JSON " + json.dumps({"period": period, "fee": a.fee, "strategies": rows, "shelves": vr},
                                        ensure_ascii=False))


if __name__ == "__main__":
    main()
