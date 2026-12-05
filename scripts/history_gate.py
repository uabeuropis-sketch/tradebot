"""Обязательная проверка торговой правки на истории до вливания в main (03.12, обещание пользователю после того,
как выяснилось, что правки 01–02.12 незаметно увели v2 на истории с +4%/мес в ноль).

Прогоняет основной портфель v2 с настройками config/settings.env на окнах подбора (IS) и свежем (OOS) — в двух
версиях кода: базовой (main) и новой (ветка PR). Правка проходит, если новая не хуже базовой больше чем на
GATE_TOL (0,2%/мес) ни в одном из двух окон. Иначе — выход 1 и таблица, почему.

04.12 решение Станислава: история — техосмотр, а не запрет; главный судья — живой рынок. Красная проверка с записанной
понятной причиной (строка «Причина history-gate: …» в описании PR, например «закрыта лазейка в законе риска»,
«ужесточение стопа») проходит без Станислава. Его «да» нужно, только если правка ослабляет законы риска, включает
живые деньги или опционы (это ловит scripts/critic.py hard_checks).

    python scripts/history_gate.py --data <market/1h из ветки reports> --base <папка с main> [--head .]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

TOL = float(os.getenv("GATE_TOL", "0.002"))
WINDOWS = ("IS", "OOS")

SNIPPET = r"""
import importlib.util, json, os, sys
from pathlib import Path
sys.path.insert(0, ".")
data, w = sys.argv[1], sys.argv[2]
conf = {}
try:
    from tradebot import repo_settings
    for _, k, v in repo_settings.parse(Path("config/settings.env").read_text(encoding="utf-8")):
        if v is not None and not repo_settings.is_secret(k):
            os.environ[k] = conf[k] = v
except Exception as e:
    print("settings:", e, file=sys.stderr)
spec = importlib.util.spec_from_file_location("cs", "scripts/compare_strategies.py")
cs = importlib.util.module_from_spec(spec); spec.loader.exec_module(cs)
# все настройки сервера — в вариант: _job сбрасывает свои ключи (монеты, флаги сетки) и иначе прогнал бы без них
cs.VARIANTS["v2"] = ("v2", dict(conf, MAIN_STRATEGY="v2"))
# 03.12: compare_strategies._job для v2 ставит CRYPTO_NO_CONFLICT=off, а сервер торгует с запретом встречных
# (settings.env, решение Станислава 02.12). Прогон должен проверять ту модель, что торгует: берём значение сервера.
# То же для тормозов просадки: _job ставит CMP_BRAKE_HALF/STOP (0.15/0.30), а сервер — BRAKE_HALF_DD/BRAKE_STOP_DD.
for _k, _c in (("BRAKE_HALF_DD", "CMP_BRAKE_HALF"), ("BRAKE_STOP_DD", "CMP_BRAKE_STOP")):
    if conf.get(_k):
        os.environ[_c] = conf[_k]
if conf.get("CRYPTO_NO_CONFLICT"):
    from tradebot.crypto import twins as _tw
    _orig = _tw.replay
    def _replay(folder, s, variant, **kw):
        os.environ["CRYPTO_NO_CONFLICT"] = conf["CRYPTO_NO_CONFLICT"]
        return _orig(folder, s, variant, **kw)
    _tw.replay = _replay
from tradebot.crypto.twins import _load
end = max(_load(Path(data), "BTC")) + 3600
s, e = cs.windows(end)[w]
r = cs._job((data, "v2", w, s, e))[2]
print("GATE " + json.dumps({"w": w, "month": r.get("month"), "dd": r.get("dd"), "trades": r.get("trades"), "bots": r.get("bots"), "util": r.get("util"), **{k: r.get(k) for k in ("fees", "gross_max", "net_max", "btc10", "om", "worst_day", "om_bc", "om_coin", "om_bc_coin")}}))
"""


def run(tree: Path, data: str, w: str) -> dict:
    env = dict(os.environ, REPO_SETTINGS="off", PYTHONPATH=str(tree))
    p = subprocess.run([sys.executable, "-c", SNIPPET, data, w], cwd=tree, env=env, capture_output=True, text=True,
                       timeout=int(os.getenv("GATE_RUN_TIMEOUT", "7200")))   # 05.12: 60 мин стало краем (2b), класс «gate у края таймаута»
    for ln in p.stdout.splitlines():
        if ln.startswith("GATE "):
            return json.loads(ln[5:])
    raise RuntimeError(f"{tree} {w}: прогон не дал итога\n{p.stderr[-2000:]}")


REASON_TAG = "Причина history-gate:"


def reason(body: str) -> str:
    """Записанная причина, почему правка хуже на истории и всё равно вливается (пустая — причины нет)."""
    for ln in (body or "").splitlines():
        if REASON_TAG.lower() in ln.lower():
            txt = ln[ln.lower().index(REASON_TAG.lower()) + len(REASON_TAG):].strip(" *_:-—")
            if len(txt) >= 10:
                return txt
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--head", default=".")
    a = ap.parse_args()
    from concurrent.futures import ThreadPoolExecutor
    jobs = {(t, w): (Path(p).resolve(), w) for t, p in (("base", a.base), ("head", a.head)) for w in WINDOWS}
    with ThreadPoolExecutor(4) as ex:
        res = dict(zip(jobs, ex.map(lambda x: run(x[0], a.data, x[1]), jobs.values())))
    ok = True
    lines = ["| окно | main | правка | разница |", "|---|---|---|---|"]
    for w in WINDOWS:
        b, h = res[("base", w)]["month"], res[("head", w)]["month"]
        if b is None or h is None:     # 05.12: прогон без итога (мало свечей) — внятная причина, а не TypeError
            raise SystemExit(f"{w}: прогон без итога (main={b}, правка={h}) — проверь данные истории в --data")
        bad = h < b - TOL
        ok &= not bad
        lines.append(f"| {w} | {b:+.2%}/мес | {h:+.2%}/мес | {h - b:+.2%} {'❌' if bad else '✅'} |")
    why = reason(os.getenv("PR_BODY", ""))
    if ok:
        verdict = "✅ Правка не хуже main — можно вливать."
    elif why:
        verdict = (f"⚠ Правка хуже main на истории больше чем на {TOL:.1%}/мес, но причина записана: «{why}». "
                   "История — техосмотр, судья — живой рынок (решение Станислава 04.12): вливается, живой результат "
                   "смотрим на арене и в отчётах.")
    else:
        verdict = (f"❌ Правка хуже main больше чем на {TOL:.1%}/мес. Разберись, почему, и запиши в описание PR строку "
                   f"«{REASON_TAG} …» — тогда проверка пройдёт. «Да» Станислава нужно, только если правка ослабляет "
                   "законы риска, включает живые деньги или опционы.")
    md = ("## Проверка на истории (v2, настройки из config/settings.env)\n\n" + "\n".join(lines) + "\n\n" + verdict)
    print(md)
    print(json.dumps({f"{t}:{w}": r for (t, w), r in res.items()}, ensure_ascii=False))
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(md + "\n")
    return 0 if (ok or why) else 1


if __name__ == "__main__":
    sys.exit(main())
