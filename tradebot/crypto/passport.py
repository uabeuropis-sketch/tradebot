"""Паспорт стратегии и правило снятия (03.12.2026, разбор «фонды против Mercury», пункт «паспорт и снятие»).

У фонда каждая команда (капсула) имеет паспорт: что торгует, чем доказано преимущество (история с издержками,
проверка на свежих данных, срок на бумаге) и при каком итоге её снимают. Снятие — не обида, а правило:
у мульти-менеджеров команду закрывают после −7,5% от пика, а сигнал без доказанного плюса не получает денег.

Паспорта стратегий основного — config/passports.csv (боевая / кандидат на снятие / снята). Каждые сутки:
  * ВХОД: у боевой стратегии в паспорте должны быть история, свежее окно и дата начала бумаги — иначе «без паспорта»;
  * ВЫХОД: после SAMPLE (30) закрытых сделок эпохи средний итог после комиссий ниже нуля → «снять на арену»;
    стоп-кран риск-офиса довёл капсулу до выключения (−7,5% от пика) → «снять на арену».
Код только считает и предлагает (passport.json, вечерний отчёт, /passport). Снятие с основного — правило торговли,
поэтому идёт карточкой Станиславу; сам паспорт меняется строкой в passports.csv тем же PR.
"""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path

from . import scoreboard

PASSPORTS = Path(__file__).resolve().parents[2] / "config" / "passports.csv"
SAMPLE = int(os.getenv("PASSPORT_SAMPLE", "30"))
REQUIRED = ("backtest", "oos", "paper_since")


def load(path: Path = PASSPORTS) -> dict[str, dict]:
    try:
        with Path(path).open(newline="") as f:
            return {r["bot"]: r for r in csv.DictReader(f) if r.get("bot")}
    except OSError:
        return {}


def _crane_off(state_dir: Path) -> set[str]:
    try:
        d = json.loads((Path(state_dir) / "crane.json").read_text())
    except (OSError, ValueError):
        return set()
    return {b for b, lv in (d.get("level") or {}).items() if int(lv) >= 2}


def run(state_dir: Path, bots: list[str] | None = None, now: float | None = None, since: str | None = None,
        path: Path = PASSPORTS) -> dict:
    pp = load(path)
    trades = scoreboard.load_trades(state_dir)
    start = scoreboard._dt(since or scoreboard.board_from())
    if start is not None:
        trades = [t for t in trades if t["t"] >= start]
    off = _crane_off(state_dir)
    names = list(dict.fromkeys(list(bots or []) + list(pp)))
    rows = []
    from . import toolkit
    for b in names:
        p = pp.get(b)
        if p is None and toolkit.is_school(b):
            # 04.12 (Центр, Ж4): рукав учебного кошелька включает отборщик базы или конвейер — его паспорт и есть
            # паспорт кошелька (toolkit.py): мерка конвейера ≥30 сделок с открытыми, снятие — конвейер. Строку в
            # passports.csv под каждый новый рукав не ждём, иначе любой новый рукав снова красит Ж4.
            sp = toolkit.spec(b) or {}
            p = {"bot": b, "status": "учебная", "backtest": "паспорт кошелька: конвейер арены (pipeline.py)",
                 "oos": "мерка honest: закрытые + открытые, ≥30 сделок", "paper_since": "учебный кошелёк",
                 "family": sp.get("name", "")}
        pnl = [t["pnl"] for t in trades if t["bot"] == b]
        n = len(pnl)
        avg = sum(pnl) / n if n else None
        missing = [k for k in REQUIRED if not (p or {}).get(k)] if p else list(REQUIRED)
        verdict, why = "держать", ""
        if p is None:
            verdict, why = "без паспорта", "стратегии нет в config/passports.csv"
        elif missing:
            verdict, why = "без паспорта", "не заполнено: " + ", ".join(missing)
        if b in off:
            verdict, why = "снять на арену", "стоп-кран: капсула −7,5% от пика"
        elif n >= SAMPLE and avg is not None and avg < 0:
            verdict, why = "снять на арену", f"{n} сделок, средний итог ${avg:+.2f} после комиссий"
        elif verdict == "держать" and n < SAMPLE:
            why = f"набирает выборку: {n} из {SAMPLE} сделок"
        elif verdict == "держать":
            why = f"{n} сделок, средний ${avg:+.2f}"
        rows.append({"bot": b, "status": (p or {}).get("status", ""), "trades": n,
                     "avg": round(avg, 2) if avg is not None else None, "verdict": verdict, "why": why})
    rep = {"sample": SAMPLE, "rows": rows, "retire": [r["bot"] for r in rows if r["verdict"] == "снять на арену"],
           "no_passport": [r["bot"] for r in rows if r["verdict"] == "без паспорта"]}
    try:
        (Path(state_dir) / "passport.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    except OSError:
        pass
    return rep


def text(rep: dict) -> str:
    mark = {"держать": "✅", "без паспорта": "⚠️", "снять на арену": "🔻"}
    lines = [f"🪪 Паспорта стратегий основного (снятие: {rep['sample']} сделок со средним ниже нуля или стоп-кран −7,5%)"]
    for r in rep["rows"]:
        st = f" [{r['status']}]" if r["status"] else ""
        lines.append(f"{mark.get(r['verdict'], '•')} {r['bot']}{st}: {r['verdict']} — {r['why']}")
    if rep["retire"]:
        lines.append("Предложение Центру: снять " + ", ".join(rep["retire"])
                     + " с основного на арену. Снятие — правило торговли, только по «да» Станислава.")
    return "\n".join(lines)
