"""Арена отдельной службой (03.12.2026, разбор «фонды против Mercury»: исследования отдельно от боя).

Зачем. У всех фондов из разбора исследовательский контур живёт отдельно от боевого: свой процесс, потом своя машина.
До 03.12 арена (112 ботов на 34 монетах, быстрые копии на 15/5-мин свечах) крутилась в том же цикле, что и основной
счёт: каждую минуту цикл цен ждал, пока арена переварит свои свечи, а сбой или утечка памяти арены роняли и боевой счёт.

Как с ARENA_PROC=on:
  tradebot-crypto — только основной счёт: цены своих монет, боты, мозг, стопы, зеркала бирж. Арену видит «глазами»
                    (ArenaView — копия из arena/state.json раз в ARENA_VIEW_S, только чтение) для отчётов, /arena,
                    теней ведения (pilot.peer) и памяти похожих сделок. Рамки и команды Центра для арены не применяет,
                    а пересылает в arena/brain_inbox/ — их применяет служба арены.
  tradebot-arena  — scripts/run_arena.py: свои цены, свои боты, свой стоп-кран, сохраняет arena/state.json, пишет
                    пульс arena/arena_proc.json и цены arena/arena_feed.json. Режим рынка основного берёт из
                    state.json основного (MainView) — копии v2 слушают тот же отдел режима, что и раньше.
Если служба арены упала, основной торгует дальше как ни в чём не бывало (так и задумано); надзор видит старый пульс.
ARENA_PROC=off (по умолчанию) — всё как до 03.12, одна программа. Переезд на отдельную машину — та же служба там.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

LEASE = "arena_proc.json"
FEED = "arena_feed.json"
EVENTS = "arena_events.jsonl"
INBOX = "brain_inbox"
ARENA_LINE = re.compile(r"^\s*!\w+\s+(арена|arena)\b", re.I)


def enabled() -> bool:
    return os.getenv("ARENA_PROC", "off").lower() in ("on", "yes", "1", "true")


def view_s() -> float:
    return float(os.getenv("ARENA_VIEW_S", "300"))


def arena_dir(state_dir: Path) -> Path:
    return Path(state_dir) / "arena"


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False))
    tmp.replace(path)


def _read(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


# ---------- пульс службы арены ----------
def beat(adir: Path, step: str = "") -> None:
    _write(Path(adir) / LEASE, {"pid": os.getpid(), "t": time.time(), "step": step})


def age(adir: Path) -> float | None:
    d = _read(Path(adir) / LEASE)
    return time.time() - float(d["t"]) if d and d.get("t") else None


# ---------- рамки и команды: строки для арены уходят службе арены ----------
def split(text: str) -> tuple[str, str]:
    """(строки-команды для арены, всё остальное). Пояснения без «!» остаются в обеих частях: это «почему» команды."""
    arena, rest, notes = [], [], []
    for ln in text.splitlines():
        if ARENA_LINE.match(ln):
            arena.append(ln)
        else:
            rest.append(ln)
            if ln.strip() and not ln.strip().startswith("!"):
                notes.append(ln)
    return ("\n".join(notes[:3] + arena) if arena else ""), "\n".join(rest)


def forward(adir: Path, text: str, tag: str = "main") -> Path | None:
    """Положить команды для арены в её папку рамок (применит служба арены, один раз)."""
    if not text.strip():
        return None
    p = Path(adir) / INBOX / f"{time.time():.6f}-{tag}-{os.getpid()}.txt"
    _write(p, text)
    return p


def take(adir: Path) -> list[str]:
    """Служба арены: забрать и удалить все пересланные ей рамки."""
    d = Path(adir) / INBOX
    out = []
    for p in sorted(d.glob("*.txt")) if d.is_dir() else []:
        try:
            out.append(p.read_text())
            p.unlink()
        except OSError:
            continue
    return out


# ---------- события арены для Telegram: служба арены пишет, торговля отправляет ----------
def push_events(adir: Path, events: list[str]) -> None:
    if not events:
        return
    p = Path(adir) / EVENTS
    with p.open("a") as f:
        for e in events:
            f.write(json.dumps({"t": time.time(), "text": e}, ensure_ascii=False) + "\n")


def pull_events(adir: Path) -> list[str]:
    p = Path(adir) / EVENTS
    if not p.exists():
        return []
    tmp = p.with_name(f".{p.name}.{os.getpid()}.take")
    try:
        p.replace(tmp)                      # атомарно забрать: служба арены начнёт новый файл
        lines = tmp.read_text().splitlines()
        tmp.unlink()
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln)["text"])
        except (ValueError, KeyError, TypeError):
            pass
    return out


def write_feed(adir: Path, arena) -> None:
    _write(Path(adir) / FEED, {"t": time.time(), "prices": {c: float(px) for c, px in dict(arena.prices).items()},
                               "closed_n": int(getattr(arena, "closed_n", 0) or 0), "stale": bool(arena.stale)})


def read_feed(adir: Path) -> dict:
    return _read(Path(adir) / FEED, {}) or {}


# ---------- арена глазами торговли ----------
def load_view(cfg, main=None):
    """Копия арены из arena/state.json — только чтение: запись состояния и закрытия выключены."""
    from .arena import ArenaEngine
    a = ArenaEngine(cfg)
    a.load()
    a.main = main
    a.save = lambda: None
    a.account.close = lambda *x, **k: None
    a.light = a.external = True
    feed = read_feed(arena_dir(cfg.state_dir))
    for c, px in (feed.get("prices") or {}).items():
        a.prices[c] = px
    a.closed_n = int(feed.get("closed_n", 0) or 0)
    a.stale = bool(feed.get("stale", False))
    return a


class ArenaView:
    """Держит свежую копию арены для торгового процесса; обновляет её фоном, цикл цен не ждёт."""

    def __init__(self, cfg, main=None):
        self.cfg, self.main = cfg, main
        self.arena = None
        self.t = 0.0
        self.busy = threading.Event()
        self.refresh(block=True)

    def refresh(self, block: bool = False) -> None:
        if self.busy.is_set():
            return
        self.busy.set()

        def _do():
            try:
                self.arena = load_view(self.cfg, self.main)
                self.t = time.time()
            except Exception as e:  # noqa: BLE001 — копия арены не должна ронять торговлю
                print(f"arena view error: {type(e).__name__}: {e}", flush=True)
            finally:
                self.busy.clear()
        if block:
            _do()
        else:
            threading.Thread(target=_do, daemon=True).start()

    def tick(self) -> bool:
        """True, если копия обновилась с прошлого вызова (пора переназначить ссылки)."""
        if time.time() - self.t >= view_s():
            self.refresh()
        return False


class MainView:
    """Основной счёт глазами службы арены: режим рынка и итог счёта из state.json основного (раз в ARENA_VIEW_S)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.eng = None
        self.t = 0.0

    def get(self):
        if self.eng is None or time.time() - self.t >= view_s():
            try:
                from . import brainproc
                self.eng, _ = brainproc.light_engines(self.cfg, arena_on=False)
                self.t = time.time()
            except Exception as e:  # noqa: BLE001
                print(f"main view error: {type(e).__name__}: {e}", flush=True)
        return self.eng
