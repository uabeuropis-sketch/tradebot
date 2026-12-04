"""Журнал работы Claude в Telegram (v1.12).

Claude (в облаке) пишет выводы, изменения ботов, разборы новостей и итоги дня файлами в ветку `journal`
репозитория: outbox/ГГГГ-ММ-ДД-ЧЧММ-вид.md (время UTC; вид: brief, review, decision, update, evening,
weekly, alert, note, answer, vote, chart). Картинка сделки по просьбе — outbox/…-chart-a98.md (А-98) или …-chart-15.md. Вывод по вопросу партнёра — outbox/…-answer-q12.md: бот пришлёт его
ответом на сообщение с вопросом В-12 (в группу или в личку партнёра). Первая строка — заголовок, текст по-русски, до 4000 символов, без секретов. Бот на сервере раз в NOTES_EVERY_MIN минут
забирает ветку и отправляет новые заметки в общую группу (или владельцу и партнёру). Отправленные
запоминаются в state/crypto/journal_seen.txt. При первом запуске шлём только заметки моложе 12 часов.
Ключ тот же, что у выгрузки отчётов (REPORTS_REPO, ~/.ssh/reports_key), доступ только к этому репо.
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from .export import _git, git_env, scrub

BRANCH = os.getenv("JOURNAL_BRANCH", "journal")
NAME_RE = re.compile(r"^outbox/(\d{4}-\d{2}-\d{2})[-T](\d{4})-?([a-z]*)[^/]*\.md$")
ICONS = {"brief": "🌅 Утренний брифинг", "review": "🔎 Разбор ботов", "decision": "🧭 Решение", "update": "🛠 Изменения ботов",
         "evening": "🌙 Итог дня и план", "weekly": "🗓 Итог недели", "alert": "⚠️ Важно", "note": "🧠 Заметка",
         "answer": "💬 Вывод по вопросу", "vote": "🗳 Нужно решение",
         "chart": "📊 Сделка на графике", "act": "🧭 Центр вмешался"}
ANSWER_RE = re.compile(r"-answer-q(\d+)")
VOTE_RE = re.compile(r"-vote-r(\d+)")
CHART_RE = re.compile(r"-chart-(a?)(\d+)")
FIRST_RUN_HOURS = 12


def answer_ref(name: str) -> str | None:
    """outbox/…-answer-q12.md → «В-12»: вывод по вопросу партнёра, бот пришлёт его ответом на вопрос."""
    m = ANSWER_RE.search(name)
    return f"В-{m.group(1)}" if m else None


def vote_ref(name: str) -> str | None:
    """outbox/…-vote-r12.md → «Р-12»: предложение, по которому бот покажет кнопки ✅ / ❌."""
    m = VOTE_RE.search(name)
    return f"Р-{m.group(1)}" if m else None


def chart_ref(name: str) -> str | None:
    """outbox/…-chart-a98.md → «А-98» (арена), …-chart-15.md → «15»: бот пришлёт текст заметки и картинку сделки."""
    m = CHART_RE.search(name)
    return (("А-" if m.group(1) else "") + m.group(2)) if m else None


def _stamp(name: str) -> float | None:
    m = NAME_RE.match(name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1) + m.group(2), "%Y-%m-%d%H%M").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def pick_new(names: list[str], seen: set[str] | None, now: float) -> list[str]:
    """Какие заметки отправить. seen=None — первый запуск: только свежие."""
    out = []
    for n in sorted(names):
        ts = _stamp(n)
        if ts is None:
            continue
        if seen is None:
            if now - ts <= FIRST_RUN_HOURS * 3600:
                out.append(n)
        elif n not in seen:
            out.append(n)
    return out


def fetch_new(repo: Path, remote: str, key: Path | None, seen_file: Path, now: float | None = None) -> list[tuple[str, str]]:
    """Забирает ветку notes и возвращает [(имя, текст)] новых заметок, отмечая их отправленными."""
    now = now or time.time()
    env = git_env(key)
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        _git(repo, "init", "-q")
        _git(repo, "remote", "add", "origin", remote)
    _git(repo, "remote", "set-url", "origin", remote)
    r = _git(repo, "fetch", "-q", "--depth=1", "origin", BRANCH, env=env)
    if r.returncode != 0:
        return []                                  # ветки ещё нет или нет сети — попробуем позже
    ls = _git(repo, "ls-tree", "-r", "--name-only", "FETCH_HEAD", "outbox/")
    names = [x.strip() for x in ls.stdout.splitlines() if x.strip()]
    seen = set(seen_file.read_text().split()) if seen_file.exists() else None
    new = pick_new(names, seen, now)
    out = []
    for n in new:
        show = _git(repo, "show", f"FETCH_HEAD:{n}")
        if show.returncode == 0 and show.stdout.strip():
            m = NAME_RE.match(n)
            head = ICONS.get(m.group(3) if m else "", "🧠 Журнал Claude")
            out.append((n, head + "\n" + scrub(show.stdout.strip(), [])[:3800]))
    seen_file.parent.mkdir(parents=True, exist_ok=True)
    seen_file.write_text("\n".join(sorted((seen or set()) | set(names))) + "\n")
    return out
