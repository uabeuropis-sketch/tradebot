"""Сторож «служба режет стратегию» (05.12, Станислав: «если где-то будет резаться наша стратегия, контролёр или аудитор
сразу этот вопрос снимает»; правило CLAUDE.md, PR 520: проверка, урезавшая прибыльную сделку своим замером, — ошибка её кода).

Раз в 5 минут в надзоре основного: каждый отказ и урезание мозга (decisions.csv) и каждое закрытие не самой стратегией
(exits.csv) за последние WINDOW_H часов оцениваются по живой цене: «упущено $ = срезанный объём × ход цены от решения
до сейчас в сторону сделки». Суммы — по классу причины (текст до двоеточия, без чисел). Класс с упущенным ≥ CALL_USD
или ≥ CALL_N случаев в плюс → вызов «служба режет стратегию → аудитору»: снять или сделать динамичной (правило 8:
×0,5 + тень). Базовые законы (стоп, сделка ≤1%, −3% в день, −20% от пика, счёт) — строкой «закон, справочно», без вызова:
их меняет только карточка Станиславу. Только чтение и отчёт: торговлю не трогает. Итог — cutwatch.json.
"""
from __future__ import annotations

import csv
import json
import os
import re
from collections import deque
from datetime import datetime
from pathlib import Path

FILE = "cutwatch.json"
WINDOW_H = float(os.getenv("CUTWATCH_H", "6"))
CALL_USD = float(os.getenv("CUTWATCH_CALL_USD", "20"))
CALL_N = int(os.getenv("CUTWATCH_CALL_N", "5"))
MIN_MOVE = 0.002            # ход меньше 0,2% — шум, не «упущено»

# Базовые законы Станислава (CLAUDE.md, жёсткие правила): их не снимает ни аудитор, ни мозг — только справка.
BASE_LAW = ("портфель на паузе", "нельзя поставить стоп", "после золотого стопа", "счёт ≤ 0", "дневной лимит убытка",
            "общий риск счёта: дневной", "−3%", "-3%", "−20%", "1% сделки", "риск сделки", "Р-9", "стоп-кран", "Р-7")


def _ts(s: str) -> float | None:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _tail(path: Path, n: int = 6000) -> list[dict]:
    try:
        with path.open(newline="") as fh:
            return list(deque(csv.DictReader(fh), maxlen=n))
    except OSError:
        return []


def reason_class(why: str) -> str:
    head = (why or "").split(":", 1)[0]
    head = re.sub(r"\b(?!BTC\b)[A-Z][A-Z0-9]{1,9}\b", "", head)          # монета в причине — подробность, не класс
    return re.sub(r"\s+", " ", re.sub(r"\d[\d.,]*%?", "#", head)).strip(" —-")[:60] or "?"


def is_base_law(why: str) -> bool:
    return any(k in (why or "") for k in BASE_LAW)


def _px_at(hist: dict, coin: str, t: float) -> float | None:
    bars = hist.get(coin) or []
    best = None
    for b in bars:
        if b.t <= t:
            best = b.close
        else:
            break
    return best


def _side(side: str) -> int:
    s = (side or "").lower()
    return -1 if s in ("sell", "шорт", "short", "-1") else 1 if s in ("buy", "лонг", "long", "1") else 0


def scan(state_dir: Path, hist: dict, prices: dict, now: float, hours: float = WINDOW_H) -> dict:
    """Упущенная прибыль по классу службы за окно. Возвращает {класс: {n, usd, law, owner, bots, example}}."""
    t0 = now - hours * 3600
    agg: dict[str, dict] = {}

    def put(cls, usd, why, bot, owner):
        law = is_base_law(why)
        cls = cls + (" · закон" if law else "")         # закон и не-закон с одним началом причины — разные классы
        g = agg.setdefault(cls, {"n": 0, "usd": 0.0, "law": law, "owner": owner, "bots": {},
                                 "example": why[:160]})
        g["n"] += 1
        g["usd"] += usd
        g["bots"][bot] = round(g["bots"].get(bot, 0.0) + usd, 2)

    for r in _tail(Path(state_dir) / "decisions.csv"):
        if r.get("verdict") not in ("отклонено", "урезано"):
            continue
        t = _ts(r.get("time_utc", ""))
        if t is None or t < t0:
            continue
        try:
            cut = float(r.get("asked_usd") or 0) - float(r.get("approved_usd") or 0)
        except ValueError:
            continue
        sd, c = _side(r.get("side")), r.get("coin", "")
        p0, p1 = _px_at(hist, c, t), (prices or {}).get(c)
        if cut <= 0 or not sd or not p0 or not p1:
            continue
        m = sd * (p1 / p0 - 1)
        if m < MIN_MOVE:
            continue
        put(f"{r['verdict']}: {reason_class(r.get('why', ''))}", cut * m, r.get("why", ""), r.get("bot", ""), "мозг")

    trades = _tail(Path(state_dir) / "trades.csv")
    by_key = {(x.get("bot"), x.get("coin"), (x.get("time_utc") or "")[:16]): x for x in trades
              if x.get("action") != "открыта"}
    for r in _tail(Path(state_dir) / "exits.csv"):
        t = _ts(r.get("time_utc", ""))
        if t is None or t < t0:
            continue
        x = by_key.get((r.get("bot"), r.get("coin"), (r.get("time_utc") or "")[:16]))
        if not x:
            continue
        sd = _side(x.get("side"))
        try:
            usd, p0 = float(x.get("usd") or 0), float(r.get("price") or x.get("price") or 0)
        except ValueError:
            continue
        p1 = (prices or {}).get(r.get("coin", ""))
        if not sd or not p0 or not p1 or usd <= 0:
            continue
        m = sd * (p1 / p0 - 1)
        if m < MIN_MOVE:
            continue
        why = f"{r.get('rule', '')}: {r.get('reason', '')}"
        put(f"закрыл: {r.get('owner', '?')} ({reason_class(r.get('rule', ''))})", usd * m, why, r.get("bot", ""),
            r.get("owner", ""))
    for g in agg.values():
        g["usd"] = round(g["usd"], 2)
    return dict(sorted(agg.items(), key=lambda kv: -kv[1]["usd"]))


def hot(res: dict) -> list[tuple[str, dict]]:
    """Классы, которые надо снять или сделать динамичными (не базовые законы): упущено ≥ CALL_USD или ≥ CALL_N
    случаев с упущенным хотя бы CALL_USD/4 (много отказов на копейки — не повод будить аудитора)."""
    return [(c, g) for c, g in res.items()
            if not g["law"] and (g["usd"] >= CALL_USD or (g["n"] >= CALL_N and g["usd"] >= CALL_USD / 4))]


def calls(res: dict) -> list[str]:
    """Один вызов на все горячие классы: ключ вызова стабилен (числа надзор убирает), подробности — после
    «. Главные причины отказов» (в ключ не входят)."""
    h = hot(res)
    if not h:
        return []
    tot = sum(g["usd"] for _, g in h)
    det = "; ".join(f"«{c}» {g['n']} раз ${g['usd']:.0f} ("
                    + ", ".join(f"{b} ${v:.0f}" for b, v in sorted(g["bots"].items(), key=lambda kv: -kv[1])[:2]) + ")"
                    for c, g in h[:5])
    return [f"служба режет стратегию: классов {len(h)}, упущено ${tot:.0f} за {WINDOW_H:g} ч (цена ушла в сторону "
            f"срезанных сделок) — аудитору снять или сделать динамичными (правило 8: ×0,5 + тень). "
            f"Главные причины отказов: {det}"]


def run(state_dir: Path, hist: dict, prices: dict, now: float) -> list[str]:
    res = scan(state_dir, hist, prices, now)
    out = calls(res)
    try:
        (Path(state_dir) / FILE).write_text(json.dumps(
            {"t": now, "window_h": WINDOW_H, "call_usd": CALL_USD, "call_n": CALL_N, "classes": res, "calls": out},
            ensure_ascii=False, indent=1))
    except OSError:
        pass
    return out
