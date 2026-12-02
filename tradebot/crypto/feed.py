"""Лента Telegram-группы (02.12.2026, решение Станислава: «в группе много шума и спама — перебрать формат»).

Что теперь приходит в группу (GROUP_FEED=on, по умолчанию):
  1. Раз в день вечером (EVENING_TIME_UTC, 21:30 Минск) — «📒 Разбор дня»: все сделки дня (сколько в плюс и в минус,
     на что открывались, как закрывались, убыточные с причиной, тени и веер, уроки), акции, ревизия отделов; CSV
     и страница дневника файлами. Следом Claude присылает «план на завтра»: стратегия, исправления, обучение, по отделам.
  2. Каждый час — отчёт Центра о работе системы (Д-62, файл outbox/…-report.md).
  3. Лента новостей модели: обновление сервера (что влито), смена режима рынка и долей, паузы и снятие пауз,
     дневной стоп и тормоз, изменения правил на арене, совет и комитет, ночная лаборатория и экзамен, резкие ходы рынка.
Что НЕ приходит: каждая сделка (журнал — дневник, /find, /export, кабинет TradersDiaries), подробные отчёты отделов
(архив дня state/crypto/feed/ГГГГ-ММ-ДД.md → ветка reports → Claude берёт их в вечерний разбор), тревоги (Центру).
GROUP_FEED=off возвращает старый формат.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

ARCHIVE_DIR = "feed"
MAX_DAY_BYTES = 2_000_000                # архив дня не растёт без конца (служба живёт под потолком памяти)


def on() -> bool:
    return os.getenv("GROUP_FEED", "on").lower() not in ("off", "no", "0", "false")


def _day(now: float | None = None) -> str:
    return datetime.fromtimestamp(now or time.time(), timezone.utc).strftime("%Y-%m-%d")


def archive(state_dir, text: str, kind: str = "отчёт", now: float | None = None) -> Path | None:
    """Подробный отчёт — в архив дня вместо группы. Возвращает путь файла (None — не записалось)."""
    if not text or not str(text).strip():
        return None
    try:
        d = Path(state_dir) / ARCHIVE_DIR
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{_day(now)}.md"
        if p.exists() and p.stat().st_size > MAX_DAY_BYTES:
            return p
        stamp = datetime.fromtimestamp(now or time.time(), timezone.utc).strftime("%H:%M UTC")
        with p.open("a") as fh:
            fh.write(f"\n## {stamp} · {kind}\n\n{str(text).strip()}\n")
        return p
    except OSError as e:
        print(f"feed archive failed: {e}", flush=True)
        return None


def day_archive(state_dir, day: str | None = None, limit: int = 200_000) -> str:
    """Хвост архива дня (для вечернего разбора и Claude)."""
    p = Path(state_dir) / ARCHIVE_DIR / f"{day or _day()}.md"
    try:
        with p.open("rb") as fh:
            size = p.stat().st_size
            fh.seek(max(0, size - limit))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


def kinds_today(state_dir, day: str | None = None) -> dict[str, int]:
    """Сколько каких отчётов легло в архив за день: «## ЧЧ:ММ UTC · вид»."""
    out: dict[str, int] = {}
    p = Path(state_dir) / ARCHIVE_DIR / f"{day or _day()}.md"
    try:
        with p.open(errors="replace") as fh:
            for ln in fh:
                if ln.startswith("## ") and " · " in ln:
                    k = ln.split(" · ", 1)[1].strip()
                    out[k] = out.get(k, 0) + 1
    except OSError:
        pass
    return out


# ---------- новости: что влито на сервер ----------

def _git(repo: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=20)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def release_news(state_dir, repo: Path | None = None) -> str | None:
    """При запуске службы: если версия кода сменилась — новость «что влито» (заголовки коммитов main).
    Тот же код после перезапуска — None (перезапуск не новость, его видит дежурный)."""
    repo = repo or Path(__file__).resolve().parents[2]
    head = _git(repo, "rev-parse", "HEAD")
    if not head:
        return None
    f = Path(state_dir) / ARCHIVE_DIR / "last_head.txt"
    try:
        prev = f.read_text().strip()
    except OSError:
        prev = ""
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(head + "\n")
    except OSError:
        pass
    if prev == head:
        return None
    subj = _git(repo, "log", "--no-merges", "--format=%s", f"{prev}..{head}") if prev else ""
    lines = [s for s in subj.splitlines() if s.strip()][:10] if subj else []
    if not lines:
        last = _git(repo, "log", "-1", "--format=%s")
        lines = [last] if last else []
    if not lines:
        return None
    return ("🆕 Обновление модели установлено на сервере (" + head[:7] + "):\n"
            + "\n".join(f"• {s[:200]}" for s in lines)
            + "\nПодробности каждого изменения — в часовом отчёте Центра.")


# ---------- новости: не повторять одно и то же ----------

def fresh(state_dir, text: str, hours: float = 6.0, now: float | None = None) -> bool:
    """True — такую новость ещё не слали последние hours часов (по первой строке)."""
    now = now or time.time()
    key = (text or "").strip().split("\n", 1)[0][:160]
    p = Path(state_dir) / ARCHIVE_DIR / "news_seen.json"
    try:
        seen = json.loads(p.read_text())
    except (OSError, ValueError):
        seen = {}
    seen = {k: t for k, t in seen.items() if now - t < 48 * 3600}
    if key in seen and now - seen[key] < hours * 3600:
        return False
    seen[key] = now
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(seen, ensure_ascii=False))
    except OSError:
        pass
    return True
