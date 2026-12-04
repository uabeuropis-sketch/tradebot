"""Быстрый прогон связок настроек основного портфеля v2 на истории (04.12, общая модель docs/MODEL_RU.md).

Тот же прогон, что history_gate (настройки сервера config/settings.env + переопределения варианта), но много
вариантов сразу, по окнам compare_strategies.windows и с издержками по ботам. ~40 с на окно IS, 4 потока.

    python scripts/model_sweep.py --data <market/1h из reports> --vars vars.json [--windows IS,OOS,LIVE] [--out res.jsonl]

vars.json: {"base": {}, "stop45": {"GOLDEN_MIN_ATR": "4.5"}, ...}. Решение по основному — только карточкой.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ONE = r"""
import importlib.util, json, os, sys
from pathlib import Path
sys.path.insert(0, ".")
data, w, ov, name = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4]
from tradebot import repo_settings
conf = {k: v for _, k, v in repo_settings.parse(Path("config/settings.env").read_text(encoding="utf-8"))
        if v is not None and not repo_settings.is_secret(k)}
conf.update({k: str(v) for k, v in ov.items()})
os.environ.update(conf)
spec = importlib.util.spec_from_file_location("cs", "scripts/compare_strategies.py")
cs = importlib.util.module_from_spec(spec); spec.loader.exec_module(cs)
cs.VARIANTS["v2"] = ("v2", dict(conf, MAIN_STRATEGY="v2"))
for k, c in (("BRAKE_HALF_DD", "CMP_BRAKE_HALF"), ("BRAKE_STOP_DD", "CMP_BRAKE_STOP")):
    if conf.get(k):
        os.environ[c] = conf[k]
from tradebot.crypto import twins, engine
cap, orig, eos = {}, twins.replay, engine.Engine.end_of_slice
def rp(folder, s, variant, **kw):
    os.environ["CRYPTO_NO_CONFLICT"] = conf.get("CRYPTO_NO_CONFLICT", "on")
    return orig(folder, s, variant, **kw)
def eos2(self, *a, **k):
    cap["e"] = self
    return eos(self, *a, **k)
twins.replay, engine.Engine.end_of_slice = rp, eos2
end = max(twins._load(Path(data), "BTC")) + 3600
s, e = cs.windows(end)[w]
r = cs._job((data, "v2", w, s, e))[2]
bots = {b: {"pnl": round(x.realized - x.fees, 2), "fees": round(x.fees, 2), "n": x.wins + x.losses}
        for b, x in cap["e"].account.sleeves.items()} if "e" in cap else {}
print("RES " + json.dumps({"name": name, "w": w, **{k: r.get(k) for k in ("month", "ret", "dd", "trades", "util")},
                           "bots": bots}, ensure_ascii=False))
"""


def one(data: str, w: str, name: str, ov: dict) -> dict:
    p = subprocess.run([sys.executable, "-c", ONE, data, w, json.dumps(ov), name], cwd=ROOT, capture_output=True,
                       text=True, timeout=3600, env=dict(os.environ, REPO_SETTINGS="off", PYTHONPATH=str(ROOT)))
    for ln in p.stdout.splitlines():
        if ln.startswith("RES "):
            return json.loads(ln[4:])
    return {"name": name, "w": w, "err": p.stderr[-800:]}


def line(r: dict) -> str:
    if "err" in r:
        return f"{r['w']}: ошибка"
    fees = sum(b["fees"] for b in r["bots"].values())
    return f"{r['w']}: {r['month']:+.2%}/мес, просадка {r['dd']:.1%}, сделок {r['trades']}, издержки ${fees:.0f}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--vars", required=True)
    ap.add_argument("--windows", default="IS,OOS")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    v = json.loads(Path(a.vars).read_text())
    jobs = [(n, w) for n in v for w in a.windows.split(",")]
    res: dict = {}
    with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as ex:
        for r in ex.map(lambda j: one(a.data, j[1], j[0], v[j[0]]), jobs):
            res.setdefault(r["name"], []).append(r)
            if a.out:
                with open(a.out, "a") as f:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
    for n, rows in res.items():
        print(f"{n}: " + " | ".join(line(r) for r in rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
