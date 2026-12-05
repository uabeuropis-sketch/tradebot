"""Единый принцип выхода (04.12, карта конфликтов аудитора, решение «выход из позиции» №7).

Правила выхода принадлежат СТРАТЕГИИ. Мозг и надстройки закрывают позицию только:
  * по ЗАКОНУ риска (золотой стоп, предохранитель, авария, стоп-дублёр, KILL, голая нога нейтральной книги…) или
  * по ЯВНОМУ ПРАВУ с флагом (ведение по плану, сценарии, книга ситуаций, Центр, совет, дозор…),
и каждое такое закрытие пишет строку в журнал выходов exits.csv (кто, класс, причина).

Как у фондов (pod-модель): выход пишет владелец стратегии; риск-офис вмешивается только по лимиту риска и с записью
в журнал, а мнение аналитика (здесь — ИИ-размышления think.py) влияет на размер СЛЕДУЮЩИХ входов, а не режет
открытую позицию на вершине отскока (04.12 шорт BNB: ИИ урезал cta/breakout/sch_trend_cap сразу после входа и
у максимума отскока 508,8 — разбор в config/errors.csv).

Реестр OWNERS: (модуль, функция) → (класс, что за правило). Сторож — тест tests/test_exits.py: любое место в
tradebot/crypto, где позиция закрывается или урезается вне кода стратегии, должно стоять в реестре; во время работы
выход из места вне реестра пишется классом «unowned» и попадает в pulse.json.
"""
from __future__ import annotations

import csv
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

STRATEGY, LAW, RIGHT, UNOWNED = "strategy", "law", "right", "unowned"

OWNERS: dict[tuple[str, str], tuple[str, str]] = {
    # закон риска — всегда, без флага
    ("engine", "_safe"): (LAW, "сбой кода бота: защитное закрытие"),
    ("engine", "_loss_cap"): (LAW, "предохранитель убытка позиции"),
    ("engine", "_close_hour"): (LAW, "авария: монета −20% за час"),
    ("engine", "_v2_migrate"): (LAW, "переход на v2: чистый старт"),
    ("engine", "kill"): (LAW, "KILL владельца"),
    ("pilot", "_golden"): (LAW, "золотой стоп"),
    ("sentinel", "apply_fills"): (LAW, "стоп-дублёр сторожа"),
    ("regime_book", "sync_extra"): (LAW, "базовый рынок закрывается"),
    ("factor", "orphans"): (LAW, "нейтральная книга без второй ноги"),
    ("factor", "dust"): (LAW, "пыль: позиция меньше минимальной заявки"),
    ("brain", "_check_open"): (LAW, "ядро главнее учебного кошелька; стратегия главнее бета-хеджа"),
    # стоп или правило самой стратегии, исполняемое движком
    ("engine", "_trail"): (STRATEGY, "стоп бота (guard_stop) и подтягивающийся стоп"),
    ("engine", "_desk_sweep"): (STRATEGY, "правило стратегии «против режима рынка закрыть» сразу после пересчёта режима (#466)"),
    ("regime_book", "shock_keeper"): (STRATEGY, "сетка в шоке: срок лота и две свечи против"),
    ("arena", "_sb_close"): (STRATEGY, "арена: дежурная позиция"),
    ("arena", "_grid_flip_hour"): (STRATEGY, "арена: сетка-разворот"),
    ("arena", "_standby_hour"): (STRATEGY, "арена: дежурная позиция"),
    ("carrydesk", "_close"): (STRATEGY, "отдел кэрри: правила выхода"),
    # явное право (флаг) — с записью в журнал
    ("pilot", "on_bar"): (RIGHT, "ведение позиции по плану (MAIN_BRAIN_EXIT, копии *_pilot)"),
    ("engine", "_scen_actions"): (RIGHT, "сценарии риск-офиса"),
    ("engine", "_situ_actions"): (RIGHT, "книга ситуаций"),
    ("engine", "_main_adapt"): (RIGHT, "рынок повернул (MAIN_ADAPT)"),
    ("engine", "_fast_guard"): (RIGHT, "быстрая ступень разворота (FAST_GUARD_H)"),
    ("oversight", "_do"): (RIGHT, "решение Центра"),
    ("brainproc", "retire"): (RIGHT, "совет снял копию"),
    ("council", "apply"): (RIGHT, "совет снял копию"),
    ("lookout", "_break"): (RIGHT, "дозор: пробой коридора"),
    ("think", "_act"): (RIGHT, "ИИ-мозг: только при THINK_EXIT=on (по умолчанию — совет и размер следующих входов)"),
}

# модули, где закрытия — учебные/служебные (не торговля)
SKIP_MODULES = {"paper", "drills"}

STATS: Counter = Counter()
FILE = "exits.csv"
_HDR = ["time_utc", "bot", "coin", "qty", "price", "class", "owner", "rule", "reason"]


def _is_bot(obj) -> bool:
    try:
        from .strategies import Bot
        return isinstance(obj, Bot)
    except Exception:  # noqa: BLE001
        return False


def who(depth: int = 2) -> tuple[str, str, str]:
    """(класс, владелец «модуль.функция», правило) по стеку вызова: первый кадр вне paper.py."""
    f = sys._getframe(depth)
    first = None
    while f is not None:
        mod = f.f_globals.get("__name__", "").rsplit(".", 1)[-1]
        if mod != "paper":
            if first is None:
                first = (mod, f.f_code.co_name)
            if _is_bot(f.f_locals.get("self")):
                return STRATEGY, f"{mod}.{f.f_code.co_name}", "правило выхода стратегии"
            if (mod, f.f_code.co_name) in OWNERS:
                cls, rule = OWNERS[(mod, f.f_code.co_name)]
                return cls, f"{mod}.{f.f_code.co_name}", rule
        f = f.f_back
    mod, fn = first or ("?", "?")
    if mod in SKIP_MODULES or mod.startswith("test_"):
        return "test", f"{mod}.{fn}", "учебный вызов"
    return UNOWNED, f"{mod}.{fn}", "место выхода вне реестра exits.OWNERS"


def note(acc, bot: str, coin: str, qty: float, price: float, reason: str) -> str:
    """Вызывает PaperAccount.fill для закрывающей части заявки. Ничего не блокирует (выходы мозг не держит никогда)."""
    try:
        cls, owner, rule = who(3)
    except Exception:  # noqa: BLE001
        return ""
    STATS[cls] += 1
    try:                                       # 05.12 контролёр: закрытие не стратегией — упустило ли прибыль (controller.py)
        from . import controller as _ctl
        _ctl.note_exit(acc, bot, coin, qty, price, cls, reason)
    except Exception:  # noqa: BLE001
        pass
    if cls == UNOWNED:
        STATS["unowned:" + owner] += 1
    j = getattr(acc, "journal", None)
    if j is not None and cls not in (STRATEGY, "test"):
        try:
            p = Path(j).parent / FILE
            new = not p.exists()
            t = acc.clock() if callable(getattr(acc, "clock", None)) else datetime.now(timezone.utc)
            with p.open("a", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(_HDR)
                w.writerow([t.isoformat(timespec="seconds") if hasattr(t, "isoformat") else t, bot, coin,
                            f"{qty:.8g}", f"{price:.8g}", cls, owner, rule, (reason or "")[:200]])
        except Exception:  # noqa: BLE001
            pass
    return cls


def summary() -> dict:
    return {k: v for k, v in STATS.items()}
