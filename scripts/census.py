"""Перепись модулей крипто-модели (03.12.2026, разбор «фонды против Mercury», пункт «перепись»).

У фонда у каждого компонента есть владелец и одна метрика, и известно, стоит ли он в пути заявки. Компонент, который
две недели ни на что не влиял, уходит в архив. Перепись отвечает на три вопроса по каждому модулю tradebot/crypto:
  1) где он: в пути заявки (мозг решает по нему вход), в торговом цикле (движок, боты, ведение позиции) или рядом
     (отчёты, надзор, обучение);
  2) кто владелец (отдел из staff.ROSTER; «—» — владельца нет);
  3) влиял ли он на решения: сколько отказов и урезаний основного за последние дни прямо называют его причиной
     (по decisions.csv из ветки reports или локального state).
Ничего не удаляет. Кандидаты в архив — только список; архив после недели журнала и по карточке.

Запуск: python scripts/census.py [--decisions путь/к/decisions.csv] [--days 3] [--out docs/MODULE_CENSUS_RU.md]
"""
from __future__ import annotations

import argparse
import ast
import csv
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "tradebot" / "crypto"

# причина в decisions.csv → модуль, который её дал; «жёсткая» — риск-лимит (решает и при MAIN_HARD_ONLY)
REASONS = [
    (r"^нет места", "brain", "жёсткая", "перекос в одну сторону / потолок плеча"),
    (r"^директива Центра.*ИИ.?мозг", "think", "совет", "запрет от размышлений ИИ"),
    (r"^директива Центра", "directives", "жёсткая", "директива Центра"),
    (r"^против рынка", "brain", "жёсткая", "фильтр «не против рынка» (BTC, ширина)"),
    (r"^план мозга", "regime_book", "жёсткая", "план мозга / книга режимов"),
    (r"^книга режимов", "regime_book", "жёсткая", "книга режимов"),
    (r"^пауза после серии", "brain", "жёсткая", "пауза после серии убытков"),
    (r"^закон", "codex", "жёсткая", "свод законов"),
    (r"^стоп.кран", "crane", "жёсткая", "стоп-кран риск-офиса"),
    (r"^конфликт", "brain", "жёсткая", "встречные позиции"),
    (r"^решение мозга", "decide", "совет", "решение мозга по справке"),
    (r"учебник|глава", "textbook", "совет", "главы учебника"),
    (r"досье", "dossier", "совет", "досье стратегий"),
    (r"похожие сделки|справк", "advisor", "совет", "справка о похожих сделках"),
    (r"^не усредняюсь", "brain", "жёсткая", "не усредняться против хода"),
    (r"дневной стоп", "engine", "жёсткая", "дневной стоп"),
    (r"золот", "pilot", "жёсткая", "золотой стоп"),
    (r"бюджет", "budget", "жёсткая", "бюджет волатильности"),
]


def _refs(path: Path) -> set[str]:
    """Какие модули пакета упоминает файл: импорты `from .x`, `from . import x`, `from tradebot.crypto import x`."""
    try:
        tree = ast.parse(path.read_text())
    except (OSError, SyntaxError):
        return set()
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            mod = n.module or ""
            if n.level >= 1 and mod:
                out.add(mod.split(".")[0])
            elif n.level >= 1 or mod == "tradebot.crypto":
                out.update(a.name for a in n.names)
            elif mod.startswith("tradebot.crypto."):
                out.add(mod.split(".")[2])
    return out


def owners() -> dict[str, set[str]]:
    try:
        import sys
        sys.path.insert(0, str(ROOT))
        from tradebot.crypto import staff
    except Exception:  # noqa: BLE001
        return {}
    m: dict[str, set[str]] = {}
    for dept, _who, methods, duties, _rep in staff.ROSTER:
        for _meth, where in methods:
            m.setdefault(where.split(".")[0].split(" ")[0], set()).add(dept)
    return m


def influence(dec: Path | None, days: int) -> tuple[Counter, Counter, int]:
    hits, kinds = Counter(), Counter()
    n = 0
    if not dec or not dec.exists():
        return hits, kinds, n
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with dec.open(newline="") as f:
        for r in csv.DictReader(f):
            if (r.get("time_utc") or "") < since or r.get("verdict") not in ("отклонено", "урезано"):
                continue
            n += 1
            for part in re.split(r";\s*", r.get("why") or ""):
                for pat, mod, kind, _what in REASONS:
                    if re.search(pat, part.strip()):
                        hits[mod] += 1
                        kinds[kind] += 1
                        break
    return hits, kinds, n


def build(dec: Path | None, days: int) -> tuple[list[dict], dict]:
    mods = sorted(p.stem for p in PKG.glob("*.py") if p.stem != "__init__")
    brain_refs = _refs(PKG / "brain.py") | {"brain"}
    cycle_refs = (_refs(PKG / "engine.py") | _refs(PKG / "strategies.py") | _refs(PKG / "pilot.py")
                  | _refs(PKG / "paper.py") | {"engine", "strategies", "pilot", "paper", "market"})
    own = owners()
    hits, kinds, n = influence(dec, days)
    rows = []
    for m in mods:
        lines = sum(1 for _ in (PKG / f"{m}.py").open())
        where = "путь заявки" if m in brain_refs else "торговый цикл" if m in cycle_refs else "рядом"
        o = ", ".join(sorted(own.get(m, set()))) or "—"
        h = hits.get(m, 0)
        if where == "рядом":
            rec = "рядом с торговлей — не мешает; метрика у владельца" if o != "—" else "владельца нет — назначить или в архив после недели журнала"
        elif h:
            rec = "влияет на решения — оставить, табель точности"
        elif where == "путь заявки":
            rec = "в пути заявки без следа в решениях — проверить, нужен ли (кандидат в совет)"
        else:
            rec = "торговый цикл — оставить"
        rows.append({"module": m, "lines": lines, "where": where, "owner": o, "hits": h, "rec": rec})
    meta = {"decisions": n, "days": days, "hard": kinds.get("жёсткая", 0), "soft": kinds.get("совет", 0),
            "lines": sum(r["lines"] for r in rows), "path_lines": sum(r["lines"] for r in rows if r["where"] != "рядом")}
    return rows, meta


def render(rows: list[dict], meta: dict) -> str:
    by = Counter(r["where"] for r in rows)
    out = ["# Перепись модулей крипто-модели", "",
           f"Создано {datetime.now(timezone.utc):%d.%m.%Y %H:%M} UTC скриптом `scripts/census.py`, разбор «фонды против Mercury».", "",
           f"Модулей {len(rows)}, строк {meta['lines']:,}. В пути заявки {by['путь заявки']}, в торговом цикле "
           f"{by['торговый цикл']}, рядом с торговлей {by['рядом']}. Строк в пути торговли (заявка и цикл): {meta['path_lines']:,}.", ""]
    if meta["decisions"]:
        out += [f"За {meta['days']} дн. отказов и урезаний основного: {meta['decisions']}. По причинам: жёсткие проверки "
                f"риска {meta['hard']}, советы (отделы, ИИ, учебник) {meta['soft']}.", ""]
    if meta["decisions"] and meta["hard"] > 4 * max(meta["soft"], 1):
        out += ["**Вывод для короткого пути заявки:** основную массу отказов дают жёсткие проверки (перекос в одну "
                "сторону, «не против рынка», директивы Центра, план мозга), а не голоса отделов. Режим MAIN_HARD_ONLY "
                "уберёт только советы; чтобы депозит работал больше, смотреть надо на сами жёсткие пороги — "
                "это правила торговли, только по карточке.", ""]
    out += ["Ничего не удалено. Архив — только после недели журнала и по карточке.", "",
            "| Модуль | Строк | Где | Владелец | Отказов/урезаний | Вывод |", "|---|---:|---|---|---:|---|"]
    order = {"путь заявки": 0, "торговый цикл": 1, "рядом": 2}
    for r in sorted(rows, key=lambda r: (order[r["where"]], -r["hits"], -r["lines"])):
        out.append(f"| {r['module']} | {r['lines']} | {r['where']} | {r['owner']} | {r['hits'] or ''} | {r['rec']} |")
    return "\n".join(out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--decisions", type=Path, default=None)
    ap.add_argument("--days", type=int, default=3)
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "MODULE_CENSUS_RU.md")
    a = ap.parse_args()
    rows, meta = build(a.decisions, a.days)
    a.out.write_text(render(rows, meta))
    print(f"{a.out}: {len(rows)} модулей, {meta['decisions']} отказов разобрано")


if __name__ == "__main__":
    main()
