"""Защита от двух копий ботов на одном счёте (с v1.7).

27.11.2026 какое-то время работали две копии сразу: обе торговали и по очереди перезаписывали
state/crypto/state.json, поэтому часть позиций «исчезла» без закрытия. Теперь вторая копия не стартует.
"""
from __future__ import annotations

import fcntl
import os
from pathlib import Path


def acquire(state_dir: Path):
    """Вернёт открытый файл-замок, пока он жив, вторую копию запустить нельзя. None = уже кто-то работает."""
    state_dir.mkdir(parents=True, exist_ok=True)
    f = open(state_dir / ".run.lock", "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return None
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    return f


def holder(state_dir: Path) -> str:
    try:
        return (state_dir / ".run.lock").read_text().strip() or "?"
    except OSError:
        return "?"
