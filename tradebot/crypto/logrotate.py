"""Ротация журналов состояния (03.12).

Журналы мозга и пилота на арене растут на 1–2 МБ в час (dossiers.csv ~57 МБ в сутки). 03.12 с 06:54 UTC служба
ботов падала по памяти каждые ~90 с: модули читали эти файлы целиком. Чтение починили (хвостом, #245), а здесь —
предел размера: файл больше ROTATE_MB → его начало уходит в архив `archive/<имя>-<время>.csv.gz` рядом с файлом,
в рабочем файле остаются заголовок и последние KEEP_MB. Архивы старше ARCHIVE_DAYS удаляются.

Не трогаем учётные книги: trades.csv и journal.csv (номер сделки = число строк, сверки и аудит читают их целиком
по смыслу) — их не ротируем. Записи с переводами строк внутри полей (обоснования мозга) не разрываются: граница
ставится на начало записи. Файл копируется кусками, в память целиком не читается.
"""
from __future__ import annotations

import csv
import gzip
import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

ROTATE_MB = float(os.getenv("LOG_ROTATE_MB", "32"))
KEEP_MB = float(os.getenv("LOG_KEEP_MB", "20"))
ARCHIVE_DAYS = float(os.getenv("LOG_ARCHIVE_DAYS", "14"))
FILES = ("dossiers.csv", "decisions.csv", "chronicle.csv", "pilot_log.csv", "debate.csv", "playbook_journal.csv",
         "efficiency.csv", "brain_reports.csv", "fan.csv", "lookout.csv", "virtual.csv", "fast_log.csv")
NEVER = ("trades.csv", "journal.csv")
_ISO = re.compile(rb"^\d{4}-\d\d-\d\dT")
_CHUNK = 1 << 20
_last: dict[str, float] = {}


def on() -> bool:
    return os.getenv("LOG_ROTATE", "on").lower() not in ("off", "no", "0")


def _is_start(line: bytes, header: list[str]) -> bool:
    """Начинается ли с этой строки новая запись (а не продолжение многострочного поля)."""
    if header and header[0] == "time_utc":
        return bool(_ISO.match(line))
    try:
        r = next(csv.reader([line.decode("utf-8", "replace")]))
    except (csv.Error, StopIteration):
        return False
    return len(r) == len(header)


def _cut_offset(fh, head_len: int, size: int, keep: int, header: list[str]) -> int | None:
    """Байт, с которого начинается сохраняемый хвост (начало записи). None — границы не нашли."""
    off = max(head_len, size - keep)
    fh.seek(off)
    if off > head_len:
        fh.readline()                                   # обрывок строки
    while True:
        at = fh.tell()
        ln = fh.readline()
        if not ln:
            return None
        if _is_start(ln, header):
            return at


def rotate_file(p: Path, rotate_mb: float | None = None, keep_mb: float | None = None, now: float | None = None) -> str:
    """Сжать начало файла в архив, оставить хвост. Возвращает строку для журнала ('' — ничего не делали)."""
    rotate_mb = ROTATE_MB if rotate_mb is None else rotate_mb
    keep_mb = KEEP_MB if keep_mb is None else keep_mb
    if p.name in NEVER:
        return ""
    try:
        size = p.stat().st_size
    except OSError:
        return ""
    if size <= rotate_mb * (1 << 20):
        return ""
    now = now or time.time()
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%d-%H%M")
    arch = p.parent / "archive"
    arch.mkdir(exist_ok=True)
    dst = arch / f"{p.stem}-{stamp}.csv.gz"
    tmp = p.with_name(p.name + ".rot")
    with p.open("rb") as fh:
        first = fh.readline()
        header = next(csv.reader([first.decode("utf-8", "replace")]), [])
        cut = _cut_offset(fh, len(first), size, int(keep_mb * (1 << 20)), header)
        if cut is None or cut <= len(first):
            return ""
        fh.seek(0)
        with gzip.open(dst, "wb", compresslevel=6) as gz:     # начало файла (с заголовком) — в архив
            left = cut
            while left > 0:
                b = fh.read(min(_CHUNK, left))
                if not b:
                    break
                gz.write(b)
                left -= len(b)
        with tmp.open("wb") as out:                           # заголовок + хвост — новый рабочий файл
            out.write(first)
            fh.seek(cut)
            shutil.copyfileobj(fh, out, _CHUNK)
    shutil.copystat(p, tmp)
    os.replace(tmp, p)
    new = p.stat().st_size
    return f"{p.parent.name}/{p.name}: {size / 1048576:.0f} → {new / 1048576:.0f} МБ, начало в {dst.name}"


def prune(d: Path, now: float | None = None) -> int:
    now = now or time.time()
    n = 0
    for f in (d / "archive").glob("*.csv.gz") if (d / "archive").exists() else []:
        try:
            if now - f.stat().st_mtime > ARCHIVE_DAYS * 86400:
                f.unlink()
                n += 1
        except OSError:
            pass
    return n


def run_dir(d: Path, now: float | None = None) -> list[str]:
    out = []
    if not d.exists():
        return out
    for name in FILES:
        try:
            msg = rotate_file(d / name, now=now)
        except Exception as e:  # noqa: BLE001 — ротация не должна ронять торговлю
            msg = f"{d.name}/{name}: ротация не удалась ({type(e).__name__}: {e})"
        if msg:
            out.append(msg)
    prune(d, now)
    return out


def run(state_dir: Path, now: float | None = None) -> list[str]:
    """Пройти журналы основного и арены. Сбой одного файла не мешает остальным."""
    sd = Path(state_dir)
    return run_dir(sd, now) + run_dir(sd / "arena", now)


def tick(state_dir: Path, main_lock=None, arena_lock=None, every_s: float = 3600, now: float | None = None) -> list[str]:
    """Раз в час из цикла цен. Файлы каждого счёта — под замком своего движка (писатели дописывают под ним);
    два замка сразу не берём (порядок замков в других потоках разный)."""
    if not on():
        return []
    now = now or time.time()
    key = str(state_dir)
    if now - _last.get(key, 0) < every_s:
        return []
    _last[key] = now
    sd = Path(state_dir)
    out = []
    for d, lk in ((sd, main_lock), (sd / "arena", arena_lock)):
        if lk is None:
            out += run_dir(d, now)
        else:
            with lk:
                out += run_dir(d, now)
    return out
