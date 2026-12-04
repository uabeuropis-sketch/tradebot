"""Досье стратегий (docs/STRATEGIES_DOSSIER_RU.md): мозг знает свою стратегию как профи (01.12, Станислав: «по каждой
стратегии, которая сейчас идёт, дай мозгу исчерпывающую информацию»).

Общий каркас для всех рынков (крипта и акции):
  find(bot)            — досье бота по префиксу имени (копии orig_/v1_/_m15/_kb… находят досье базового бота);
  ref(bot)             — короткая ссылка «Д-4 Тренд» для плана мозга;
  vote(bot, n, wins, net) — голос в решении: 0 с главным правилом стратегии, −1 при признаках поломки
                         (MIN_N+ закрытых сделок, доля плюсовых ниже порога досье и итог в минусе);
  brief(limit)         — текст досье для размышлений мозга, отдела обучения и ИИ-помощника.
Права — только урезать (голос «против» в решении), выходы не трогает. Выключатель: DOSSIER_VOICE=off.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

DOC = Path(__file__).resolve().parents[2] / "docs" / "STRATEGIES_DOSSIER_RU.md"
MIN_N = 20
_CACHE: dict = {}


def on() -> bool:
    return os.getenv("DOSSIER_VOICE", "on").lower() not in ("off", "no", "0", "false")


def load() -> dict[str, dict]:
    """{«Д-4»: {id, title, keys, floor, rule, body}} из документа (кэш по времени изменения)."""
    try:
        m = DOC.stat().st_mtime
    except OSError:
        return {}
    if _CACHE.get("m") != m:
        out = {}
        for blk in re.split(r"\n## ", DOC.read_text(encoding="utf-8"))[1:]:
            head, _, body = blk.partition("\n")
            mm = re.match(r"(Д-\d+)\s+(.*)", head.strip())
            if not mm:
                continue
            body = body.split("\n---")[0].strip()
            keys = re.search(r"\*\*Ключ:\*\*\s*(.+)", body)
            floor = re.search(r"Порог поломки:\*\*\s*доля плюсовых\s*<\s*(\d+)%", body)
            rule = re.search(r"\*\*Главное правило:\*\*\s*(.+)", body)
            out[mm.group(1)] = {
                "id": mm.group(1), "title": re.sub(r"\s*\(.*?\)\s*$", "", mm.group(2)).strip(),
                "keys": [k.strip() for k in keys.group(1).split(",")] if keys else [],
                "floor": int(floor.group(1)) / 100 if floor else None,
                "rule": rule.group(1).strip() if rule else "", "body": body}
        _CACHE.update(m=m, d=out)
    return _CACHE["d"]


def base_name(bot: str) -> str:
    b = str(bot).split("·")[0]
    return re.sub(r"^(orig|v1|c|sch)_", "", b)


def find(bot: str) -> dict | None:
    """Досье по самому длинному совпавшему префиксу имени бота."""
    b = base_name(bot)
    best, n = None, 0
    for d in load().values():
        for k in d["keys"]:
            if k and b.startswith(k) and len(k) > n:
                best, n = d, len(k)
    return best


def ref(bot: str) -> str:
    d = find(bot)
    return f"{d['id']} {d['title']}" if d else ""


def broken(d: dict, n: int, wins: int, net: float) -> str:
    """Признак поломки по живым сделкам или пустая строка."""
    if not d or d.get("floor") is None or n < MIN_N or net >= 0:
        return ""
    rate = wins / n if n else 0.0
    if rate >= d["floor"]:
        return ""
    return (f"признак поломки: {n} сделок, в плюс {rate:.0%} (порог досье {d['floor']:.0%}), итог {net:+,.0f}$ — "
            "стратегия сейчас не работает, размер урезать и проверить режим")


def vote(bot: str, n: int = 0, wins: int = 0, net: float = 0.0) -> tuple[str, int, str] | None:
    """Голос досье для decide.py: (отдел, 0/−1, довод) или None, если досье нет или голос выключен."""
    if not on():
        return None
    d = find(bot)
    if not d:
        return None
    bad = broken(d, n, wins, net)
    return (f"досье {d['id']} ({d['title']})", -1 if bad else 0, bad or d["rule"])


def brief(limit: int = 30000) -> str:
    """Все досье (с потолком) — для размышлений мозга, отдела обучения и ИИ-помощника."""
    ds = load()
    t = "Досье стратегий Mercury (docs/STRATEGIES_DOSSIER_RU.md):\n" + "\n\n".join(
        f"{k} {v['title']}:\n{v['body']}" for k, v in ds.items())
    return t if len(t) <= limit else t[:limit] + "…"
