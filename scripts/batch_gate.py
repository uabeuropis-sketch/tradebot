"""Пачка вливаний (04.12, Станислав: «после каждого чекапа собрал со всех веток, прогнал на правильность общей модели,
влил пачкой; не жди временных отрезков»).

Как у лучших (очередь вливаний Google / Meta / Jane Street): каждая правка проверена сама по себе (CI на PR), а пачка
проверяется ВМЕСТЕ поверх свежего main — так ловятся правки, которые по отдельности хороши, а вместе конфликтуют.
Если пачка хуже, она делится пополам, пока не найдётся виновная правка (без ручного разбора). Остальное вливается.

    python scripts/batch_gate.py --data <market/1h> 331 332 335      # номера открытых PR
    python scripts/batch_gate.py --data <market/1h> --all             # все открытые PR в main с зелёными тестами

Вывод: какие PR сливаются без конфликтов, таблица «main → пачка» (IS / OOS %/мес, просадка), а при провале —
виновные PR. Сам ничего не вливает: вливать по списку «можно» — ветки или координатор, сразу после отчёта.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import history_gate as hg  # noqa: E402

REPO = os.getenv("GH_REPO", "uabeuropis-sketch/tradebot")


def sh(*cmd, cwd=None, check=True) -> str:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(cmd)}: {r.stderr.strip()[-400:]}")
    return r.stdout.strip()


def open_prs() -> list[int]:
    """Открытые PR в main, у которых последние проверки (pytest) зелёные."""
    out = json.loads(sh("gh", "api", f"repos/{REPO}/pulls?state=open&base=main&per_page=100"))
    ok = []
    for p in out:
        runs = json.loads(sh("gh", "api", f"repos/{REPO}/commits/{p['head']['sha']}/check-runs"))["check_runs"]
        if any(r["name"] == "pytest" and r.get("conclusion") == "success" for r in runs):
            ok.append(p["number"])
    return ok


def build(tree: Path, prs: list[int]) -> tuple[list[int], list[int]]:
    """Ветка от свежего main + PR по очереди. Возвращает (слились, конфликт)."""
    sh("git", "fetch", "-q", "origin", "main", cwd=ROOT)
    sh("git", "worktree", "add", "-q", "--detach", str(tree), "origin/main", cwd=ROOT)
    merged, bad = [], []
    for n in prs:
        sh("git", "fetch", "-q", "origin", f"pull/{n}/head:batch-pr-{n}", "--force", cwd=ROOT)
        r = subprocess.run(["git", "-c", "user.name=batch", "-c", "user.email=batch@local", "merge", "-q",
                            "--no-edit", f"batch-pr-{n}"], cwd=tree, capture_output=True, text=True)
        if r.returncode:
            subprocess.run(["git", "merge", "--abort"], cwd=tree, capture_output=True)
            bad.append(n)
        else:
            merged.append(n)
    return merged, bad


def score(tree: Path, data: str) -> dict:
    return {w: hg.run(tree, data, w) for w in ("IS", "OOS")}


def worse(base: dict, head: dict) -> bool:
    return any(head[w]["month"] < base[w]["month"] - hg.TOL for w in ("IS", "OOS"))


def drop(tree: Path) -> None:
    subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=ROOT, capture_output=True)


def culprits(prs: list[int], data: str, base: dict, tmp: Path) -> list[int]:
    """Пачка хуже main: делим пополам, пока не найдём PR, без которых пачка не хуже (не больше log2(N) прогонов)."""
    if len(prs) == 1:
        return prs
    half = len(prs) // 2
    out = []
    for part in (prs[:half], prs[half:]):
        t = tmp / ("p" + "_".join(map(str, part)))
        build(t, part)
        try:
            if worse(base, score(t, data)):
                out += culprits(part, data, base, tmp)
        finally:
            drop(t)
    return out or prs                       # по отдельности не хуже, вместе хуже — виновата связка целиком


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("prs", nargs="*", type=int)
    a = ap.parse_args()
    prs = open_prs() if a.all else a.prs
    if not prs:
        print("Пачка пустая: открытых PR с зелёными тестами нет.")
        return 0
    tmp = Path(tempfile.mkdtemp(prefix="batch-"))
    base_t, head_t = tmp / "main", tmp / "batch"
    sh("git", "fetch", "-q", "origin", "main", cwd=ROOT)
    sh("git", "worktree", "add", "-q", "--detach", str(base_t), "origin/main", cwd=ROOT)
    try:
        merged, conflict = build(head_t, prs)
        base, head = score(base_t, a.data), score(head_t, a.data)
        lines = [f"Пачка: {', '.join(f'#{n}' for n in merged) or '—'}"
                 + (f"; конфликт с остальными, вливать отдельно после пачки: {', '.join(f'#{n}' for n in conflict)}"
                    if conflict else ""),
                 "| окно | main | пачка | разница | просадка main → пачка |", "|---|---|---|---|---|"]
        for w in ("IS", "OOS"):
            b, h = base[w], head[w]
            d = h["month"] - b["month"]
            lines.append(f"| {w} | {b['month']:+.2%} | {h['month']:+.2%} | {d:+.2%} {'❌' if d < -hg.TOL else '✅'} | "
                         f"{b['dd']:.1%} → {h['dd']:.1%} |")
        bad = []
        if merged and worse(base, head):
            bad = culprits(merged, a.data, base, tmp)
            lines.append(f"❌ Вместе хуже main. Виновные: {', '.join(f'#{n}' for n in bad)} — их не вливать, "
                         f"остальные можно: {', '.join(f'#{n}' for n in merged if n not in bad) or '—'}")
        else:
            lines.append("✅ Пачка не хуже main — вливать все PR пачки подряд.")
        print("\n".join(lines))
        print(json.dumps({"merged": merged, "conflict": conflict, "bad": bad, "base": base, "head": head},
                         ensure_ascii=False, default=float))
        return 1 if bad else 0
    finally:
        drop(base_t)
        drop(head_t)


if __name__ == "__main__":
    sys.exit(main())
