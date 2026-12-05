"""Эпоха стратегии: с какого момента считается история основного счёта (Mercury 2.0, 01.12.2026).

Станислав, 01.12: «чтобы отклики от старой версии не мешали версии 2.0». Как у фондов: новая стратегия — новый
счёт результатов (track record), старые сделки — в архив и в тени для сравнения, но не в решения новой.
Сделки основного счёта до перехода на v2 (01.12 07:00 UTC) не идут в:
  * серии убытков надзора (oversight) — пауза v2 из-за убытков v1 была ошибкой (config/errors.csv, 01.12 17:15);
  * память похожих сделок мозга (advisor) по основному — v1 торговал по другим правилам;
  * недельный комитет по основному (дни и сделки v2).
v1 при этом живёт тенями на арене (роль «тень v1» в описи) и в ночном двойнике — честное сравнение к 8.12.
MAIN_EPOCH_UTC в config/settings.env сдвигает начало эпохи при следующей смене версии.

04.12 (Станислав: «новая версия живёт по новым правилам и новым данным»): одна граница — cut(). Всё, что НАКАЗЫВАЕТ
или ЗАПРЕЩАЕТ по итогам сделок (отсев, С-5, серии убытков, наклон долей по доходу), считает только сделки после
последнего сброса счёта (reset_<метка>.json, фаза done) и, у основного, после MAIN_EPOCH_UTC. Знания (база стратегий,
бэктесты, уроки, tradedb, brain.db) не стираются — это опыт, а не приговор.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

DEFAULT = "2026-12-01T07:00:00+00:00"
# 04.12 правило проекта №9 (Станислав): «Эпоха 04.12: запреты и наказания считают только сделки после сброса 04.12
# 01:00 NY, знания из прошлого остаются». Граница общая для ВСЕХ книг (основной, арена, кошелёк): арену не обнуляли,
# и её С-5 судил ботов по 7 дням старых сделок — 15 680 отказов из 39 673 за 7 ч после сброса (разбор 04.12 15:30 NY).
GLOBAL_DEFAULT = "2026-12-04T12:45:00+00:00"   # сброс 04.12 07:45 NY (было 01:00 NY — время первого сброса)


def main_since() -> float:
    try:
        return datetime.fromisoformat(os.getenv("MAIN_EPOCH_UTC", DEFAULT)).timestamp()
    except ValueError:
        return datetime.fromisoformat(DEFAULT).timestamp()


def global_since() -> float:
    """Общая эпоха наказаний для всех книг (EPOCH_UTC, по умолчанию 04.12 07:45 NY — последний сброс)."""
    try:
        return datetime.fromisoformat(os.getenv("EPOCH_UTC", GLOBAL_DEFAULT)).timestamp()
    except ValueError:
        return datetime.fromisoformat(GLOBAL_DEFAULT).timestamp()


def prev_since() -> float:
    """Прежняя общая граница (EPOCH_PREV_AT, 04.12 01:00 NY = 06:00 UTC; 0 — нет). Граница сдвинута на сброс 07:45 NY
    по решению Станислава («судить по сделкам после последнего сброса»), но штраф не должен стать мягче у бота, который
    и после сброса торгует в минус: тогда его судят по окну с прежней границы (codex.expectancy). Только живые книги."""
    v = os.getenv("EPOCH_PREV_AT", "").strip()
    try:
        return datetime.fromisoformat(v).timestamp() if v else 0.0
    except ValueError:
        return 0.0


def experiment_since(bot: str) -> float | None:
    """Своё окно ботов-контролей эксперимента (EPOCH_EXPERIMENTS=«бот=ГГГГ-ММ-ДДTЧЧ:ММ+00:00,…»): контроль судится
    так же, как в начале эксперимента, иначе сравнение «двойник против контроля» ломается посередине (C5-TWIN до
    11.12: контроли grid_l10 и orig_ladder с границей 06:00 UTC). None — у бота своего окна нет."""
    for part in os.getenv("EPOCH_EXPERIMENTS", "").split(","):
        k, _, v = part.strip().partition("=")
        if k.strip() == bot and v.strip():
            try:
                return datetime.fromisoformat(v.strip()).timestamp()
            except ValueError:
                return None
    return None


def main_since_iso() -> str:
    return os.getenv("MAIN_EPOCH_UTC", DEFAULT)


def reset_ts(state_dir) -> float:
    """Время последнего завершённого сброса счёта (reset_<метка>.json рядом с состоянием, фаза done); 0 — не было."""
    best = 0.0
    try:
        files = list(Path(state_dir).glob("reset_*.json"))
    except (OSError, TypeError):
        return 0.0
    for p in files:
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and d.get("phase") == "done":
            best = max(best, float(d.get("t_begin") or d.get("t_done") or 0))
    return best


def cut(state_dir, main: bool = False, live: bool = True) -> float:
    """Единая граница «новый счёт»: сделки раньше неё не судят ботов (запреты, отсев, штрафы, наклон долей).
    Любая книга — не раньше общей эпохи (правило №9); основной — ещё и не раньше MAIN_EPOCH_UTC и своего сброса.
    Всё, что наказывает по итогам сделок, берёт границу только отсюда (сторож tests/test_epoch_cut.py).
    live=False — прогон на истории (replay, history_gate): там своё время, общая эпоха не режет прошлое.
    """
    return max(reset_ts(state_dir), global_since() if live else 0.0, main_since() if main else 0.0)
