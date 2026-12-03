"""Разметка базы трейдера «проверено / гипотеза» (03.12) из итога проверки на истории (scripts/kb_proof.py → kb_proof.json).

    python scripts/kb_proven.py kb_proof.json        # пишет tradebot/kb/proven.py

Стратегия: статус проверки, ситуации, в которых она держится, и строка-доказательство (период, сделок, PF, половины).
Полка: подтверждается / слабо / не подтверждается / мало случаев / нет истории данных. Всё, чего нет в таблице, —
гипотеза: знание для мозга, но не сигнал (kb/decide.py даёт ей только учебный размер)."""
from __future__ import annotations

import json
import pprint
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(d: dict) -> str:
    st = {}
    for r in d["strategies"]:
        v = r["verdict"]
        sits = v.split(":", 1)[1].strip().split(", ") if v.startswith("работает в ситуации") else []
        a, h1, h2 = r["all"], r["h1"], r["h2"]
        line = (f"{d['period']}: {a['n']} сделок, PF {a['pf']}, в среднем {a['exp']:+.3f}% на сделку; "
                f"половины PF {h1['pf']} / {h2['pf']}")
        if sits:
            line += "; " + "; ".join(f"{k}: PF {r['by'][k]['pf']} на {r['by'][k]['n']}" for k in sits)
        ok = {sh: x for sh, x in (r.get("shelves") or {}).items() if x["verdict"] == "проверено в полке"}
        in_shelf = {sh: f"в полке {sh}: {x['all']['n']} сделок, PF {x['all']['pf']}, половины "
                        f"{x['h1']['exp']:+.2f}% / {x['h2']['exp']:+.2f}%" for sh, x in ok.items()}
        st[r["id"]] = {"verdict": v, "sits": sits, "line": line, "name": r["name"], "in_shelf": in_shelf}
    sh = {r["id"]: {"verdict": r["verdict"], "line": r.get("metric", ""), "episodes": r.get("episodes", 0)}
          for r in d["shelves"]}
    return (f'"""Сгенерировано scripts/kb_proven.py из проверки на истории ({d["period"]}). Руками не править."""\n'
            f"PERIOD = {d['period']!r}\n\nSTRATEGIES = {pprint.pformat(st, width=118, sort_dicts=True)}\n\n"
            f"SHELVES = {pprint.pformat(sh, width=118, sort_dicts=True)}\n")


if __name__ == "__main__":
    src = json.loads(Path(sys.argv[1]).read_text())
    (ROOT / "tradebot/kb/proven.py").write_text(build(src))
    print("tradebot/kb/proven.py:", len(src["strategies"]), "стратегий,", len(src["shelves"]), "полок")
