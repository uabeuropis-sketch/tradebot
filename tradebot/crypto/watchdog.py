"""Дежурный по данным и сбоям (отдел из «Целевой структуры модели», 29.11.2026).

Раз в час проверяет, что обучение не учится на мусоре и что ни одна часть системы тихо не умерла:
  * свечи в истории движка: дубли часов, дыры, порядок, нулевые/битые цены, невероятные скачки за час;
  * пульс потоков: признаки рынка (insight), акции, разбор дня — когда последний раз отработали;
  * ошибки в циклах за последний час (note_error вызывают обработчики исключений);
  * счёт: нет ли NaN/отрицательного капитала у ботов;
  * место на диске и свежесть базы мозга brain.db.
Тревога в Telegram только когда проблема появилась, и «✅ починилось», когда ушла — без повторов каждый час.
Каждая смена состояния пишется строкой в <state_dir>/health.csv (и в brain.db, таблица health) — для разборов.
Дежурный ничего не торгует и не останавливает: при сбое данных тревога, решение — за Центром.
"""
from __future__ import annotations

import csv
import math
import re
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

HEADER = ["time_utc", "check", "status", "detail"]
JUMP = 0.30            # скачок цены за час больше 30% — почти наверняка битая свеча
GAP_WINDOW_H = 48      # дыры ищем за последние двое суток
GAP_MIN = 3            # Coinbase не шлёт часы без сделок у тихих монет — 1–2 пропуска не тревога
ERRORS_ALERT = 20      # столько ошибок за час — тревога
DISK_MIN_GB = 1.0

_lock = threading.Lock()
_beats: dict[str, float] = {}
_errors: list[tuple[float, str]] = []


def beat(name: str, now: float | None = None) -> None:
    """Поток жив: вызывать после каждого успешного прохода."""
    with _lock:
        _beats[name] = now or time.time()


def note_error(src: str, now: float | None = None) -> None:
    with _lock:
        _errors.append((now or time.time(), src))
        del _errors[:-2000]


def candle_issues(hist: dict, now: int) -> list[str]:
    out = []
    for coin, bars in hist.items():
        if not bars:
            continue
        ts = [b.t for b in bars]
        dup = len(ts) - len(set(ts))
        if dup:
            out.append(f"{coin}: дубли часов в истории ({dup})")
        if any(b2 <= b1 for b1, b2 in zip(ts, ts[1:])):
            out.append(f"{coin}: свечи не по порядку")
        bad = [b for b in bars if not all(math.isfinite(x) and x > 0 for x in (b.open, b.high, b.low, b.close))
               or b.high < b.low]
        if bad:
            out.append(f"{coin}: битые свечи ({len(bad)})")
        recent = sorted({t for t in ts if t > now - GAP_WINDOW_H * 3600})
        gaps = sum(max(0, (b - a) // 3600 - 1) for a, b in zip(recent, recent[1:]))
        if gaps >= GAP_MIN:
            out.append(f"{coin}: пропущено часов за 48 ч: {gaps}")
        jumps = [b for a, b in zip(bars, bars[1:]) if a.close > 0 and abs(b.close / a.close - 1) > JUMP]
        if jumps:
            out.append(f"{coin}: скачок больше {JUMP:.0%} за час ({len(jumps)} раз) — проверить свечу")
    return out


def _school(name: str) -> bool:
    try:
        from . import toolkit
        return toolkit.is_school(name)
    except Exception:  # noqa: BLE001
        return False


def account_issues(eng) -> list[str]:
    """Сбой учёта счёта: капитал не считается, не число или ушёл в минус.
    05.12 (вызов №646, «sch_pairs: отрицательный капитал −1$»): рукав учебного кошелька торгует от КОШЕЛЬКА, а его
    бухгалтерский капитал — центы (кошелёк делит деньги по занятости), поэтому минус в $1 у одного рукава — не сбой,
    а тот же класс, что Т-850 у стоп-крана. Рукава кошелька судим вместе: минус всего кошелька — тревога."""
    out = []
    school = 0.0
    seen_school = False
    for name, sl in getattr(eng.account, "sleeves", {}).items():
        try:
            eq = sl.equity(eng.prices)
        except Exception as e:  # noqa: BLE001
            out.append(f"{name}: капитал не считается ({type(e).__name__})")
            continue
        if not math.isfinite(eq):
            out.append(f"{name}: капитал не число")
        elif _school(name):
            school += eq
            seen_school = True
        elif eq < -1.0:     # 02.12 (Р-8): книга режимов отдаёт весь свободный капитал, у бота остаётся ~$0 — это не тревога
            out.append(f"{name}: отрицательный капитал {eq:,.0f}$")
    if seen_school and school < -1.0:
        out.append(f"учебный кошелёк: отрицательный капитал {school:,.0f}$")
    return out


def beat_issues(now: float, expect: dict[str, float]) -> list[str]:
    """expect: имя потока → сколько секунд тишины допустимо."""
    out = []
    with _lock:
        beats = dict(_beats)
    for name, limit in expect.items():
        t = beats.get(name)
        if t is None:
            continue                   # поток ещё ни разу не отработал после запуска — не тревожим
        if now - t > limit:
            out.append(f"{name}: не работает {int((now - t) // 60)} мин")
    return out


def error_issues(now: float) -> list[str]:
    with _lock:
        recent = [s for t, s in _errors if t > now - 3600]
    if len(recent) < ERRORS_ALERT:
        return []
    by: dict[str, int] = {}
    for s in recent:
        by[s] = by.get(s, 0) + 1
    return [f"ошибок за час: {len(recent)} (" + ", ".join(f"{k} {v}" for k, v in sorted(by.items(), key=lambda x: -x[1])) + ")"]


def disk_issues(state_dir: Path, now: float) -> list[str]:
    out = []
    try:
        free = shutil.disk_usage(state_dir).free / 1e9
        if free < DISK_MIN_GB:
            out.append(f"мало места на диске: {free:.1f} ГБ")
    except OSError:
        pass
    db = Path(state_dir) / "brain.db"
    if db.exists() and now - db.stat().st_mtime > 30 * 3600:
        out.append(f"база мозга не обновлялась {int((now - db.stat().st_mtime) // 3600)} ч (разбор дня не прошёл?)")
    return out


class Watchdog:
    def __init__(self, state_dir: Path, expect: dict[str, float] | None = None):
        self.state_dir = Path(state_dir)
        self.expect = expect or {"признаки рынка": 3 * 3600, "акции": 15 * 60, "цикл цен": 10 * 60}
        self.open: dict[str, str] = {}           # текущие проблемы: ключ → текст
        self.last = 0.0

    def check(self, engines: list, now: float | None = None) -> list[str]:
        """Все проверки; возвращает текущие проблемы."""
        now = now or time.time()
        issues = []
        for e in engines:
            if e is None:
                continue
            tag = "арена" if hasattr(e, "arena_names") else "основной"
            with e.lock:
                hist = {c: list(b) for c, b in e.hist.items()}
                acc = account_issues(e)
            issues += [f"{tag}: {x}" for x in candle_issues(hist, int(now)) + acc]
        issues += beat_issues(now, self.expect) + error_issues(now) + disk_issues(self.state_dir, now)
        return issues

    def tick(self, engines: list, now: float | None = None, every: float = 3600) -> str | None:
        """Раз в час: сравнить с прошлым разом, вернуть текст тревоги/починки (или None)."""
        now = now or time.time()
        if now - self.last < every:
            return None
        self.last = now
        cur = {re.sub(r"[\d.,]+", "N", x): x for x in self.check(engines, now)}   # ключ без чисел: та же беда — не новая
        new = [cur[k] for k in cur if k not in self.open]
        gone = [self.open[k] for k in self.open if k not in cur]
        self.open = cur
        for x in new:
            self._log(now, x, "проблема")
        for x in gone:
            self._log(now, x, "починилось")
        parts = []
        if new:
            parts.append("🩺 Дежурный: новые проблемы\n" + "\n".join(f"• {x}" for x in new))
        if gone:
            parts.append("✅ Дежурный: починилось\n" + "\n".join(f"• {x}" for x in gone))
        return "\n\n".join(parts) or None

    def status(self) -> str:
        if not self.open:
            return "🩺 Дежурный: всё в порядке."
        return "🩺 Дежурный: открытые проблемы\n" + "\n".join(f"• {x}" for x in self.open.values())

    def _log(self, now: float, check: str, status: str) -> None:
        try:
            p = self.state_dir / "health.csv"
            new = not p.exists()
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(HEADER)
                w.writerow([datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
                            check.split(":")[0], status, check])
        except OSError as e:
            print(f"health.csv write failed: {e}", flush=True)
