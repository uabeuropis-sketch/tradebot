"""Эпоха стратегии: с какого момента считается история основного счёта (Mercury 2.0, 01.12.2026).

Станислав, 01.12: «чтобы отклики от старой версии не мешали версии 2.0». Как у фондов: новая стратегия — новый
счёт результатов (track record), старые сделки — в архив и в тени для сравнения, но не в решения новой.
Сделки основного счёта до перехода на v2 (01.12 07:00 UTC) не идут в:
  * серии убытков надзора (oversight) — пауза v2 из-за убытков v1 была ошибкой (config/errors.csv, 01.12 17:15);
  * память похожих сделок мозга (advisor) по основному — v1 торговал по другим правилам;
  * недельный комитет по основному (дни и сделки v2).
v1 при этом живёт тенями на арене (роль «тень v1» в описи) и в ночном двойнике — честное сравнение к 8.12.
MAIN_EPOCH_UTC в config/settings.env сдвигает начало эпохи при следующей смене версии.
"""
from __future__ import annotations

import os
from datetime import datetime

DEFAULT = "2026-12-01T07:00:00+00:00"


def main_since() -> float:
    try:
        return datetime.fromisoformat(os.getenv("MAIN_EPOCH_UTC", DEFAULT)).timestamp()
    except ValueError:
        return datetime.fromisoformat(DEFAULT).timestamp()


def main_since_iso() -> str:
    return os.getenv("MAIN_EPOCH_UTC", DEFAULT)
