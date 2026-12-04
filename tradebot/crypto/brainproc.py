"""Мозг-процесс отдельно от торгового цикла (03.12, docs/BRAIN_PROCESS_RU.md).

Зачем. До 03.12 всё жило в одной программе: цикл цен, исполнение, отделы (чекап, сводка начальников, отсев по
ожиданию, быстрый цикл обучения, вечерний разбор, обучение и совет). Тяжёлый отдел держал цикл цен (02.12 22:00 и
23:20 UTC — «боты не отвечают»), утечка памяти в отделе убивала ботов вместе с ним (SIGKILL 21:57), а перезапуск
ботов ради отделов стоил минуты загрузки истории.

Как теперь. Две службы:
  tradebot-crypto — торговля: цены каждую минуту, боты, привратник мозга на каждой заявке (правила, микросекунды),
                    стопы, риск-офис, надзор. Единственный, кто пишет состояние счетов.
  tradebot-brain  — отделы: читают состояние счетов из state.json (обновляется каждую минуту), думают, пишут отчёты.
                    Свои выводы для торговли кладут «рамками» в папку brain_inbox/ (строки !directive и !retire —
                    тот же язык, что у Центра). Торговля применяет их сама, со своими проверками.

Если мозг завис или упал, боты торгуют дальше в последних рамках: директивы на сроке, стопы на месте, риск-офис и
привратник в торговом процессе. Мозг-процесс перезапускает systemd (Restart=always), зависший — убивает сторож.
Если мозг молчит дольше BRAIN_STALE_S (10 мин), торговый процесс сам снова ведёт отделы, как до 03.12, — ни один
отдел не теряется, даже если служба мозга не поставлена. BRAIN_PROC=off — всё как до 03.12.

Файлы в папке состояния основного счёта:
  brain_proc.json   — пульс мозга: pid, время, шаг (пишет мозг каждые ~30 с)
  brain_inbox/*.txt — рамки от мозга торговле (торговля применяет и удаляет)
  brain_requests.jsonl — просьбы торговли мозгу (правило на испытание от размышлений Claude)
  brain_review.json — «пора вечерний разбор» + таблица акций (пишет торговля, забирает мозг)
  brain_feed.json   — то, что знает только живой процесс: таблица и опись акций (раз в 10 мин)
  brain_calls.json  — вызовы Центру от чекапа и табеля роста (мозг пишет, надзор в торговле читает)
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import time
from pathlib import Path

LEASE = "brain_proc.json"
INBOX = "brain_inbox"
REQUESTS = "brain_requests.jsonl"
REVIEW = "brain_review.json"
FEED = "brain_feed.json"
CALLS = "brain_calls.json"

RETIRE_RE = re.compile(r"^!retire\s+(\S+)\s+(\S+)\s+(.+)$", re.I)


def enabled() -> bool:
    return os.getenv("BRAIN_PROC", "on").lower() not in ("off", "no", "0")


def stale_s() -> float:
    return float(os.getenv("BRAIN_STALE_S", "600"))


def _write(path: Path, data) -> None:
    """Атомарная запись: читатель в другом процессе не увидит полфайла."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False))
    tmp.replace(path)


def _read(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


@contextlib.contextmanager
def flock(path: Path):
    """Замок между процессами (fcntl). Без fcntl (не Linux) — без замка: там служб нет."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover
        yield
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


# ---------- пульс мозга ----------
def beat(state_dir: Path, now: float | None = None, step: str = "") -> None:
    _write(Path(state_dir) / LEASE, {"pid": os.getpid(), "t": now or time.time(), "step": step})


def lease(state_dir: Path) -> dict:
    return _read(Path(state_dir) / LEASE, {}) or {}


def age(state_dir: Path, now: float | None = None) -> float | None:
    t = lease(state_dir).get("t")
    return None if t is None else (now or time.time()) - float(t)


def delegated(state_dir: Path, now: float | None = None) -> bool:
    """Отделы ведёт мозг-процесс: он включён и его пульс свежий. Иначе торговля ведёт их сама (как до 03.12)."""
    if not enabled():
        return False
    a = age(state_dir, now)
    return a is not None and a < stale_s()


# ---------- рамки: мозг → торговля ----------
def post(state_dir: Path, lines: list[str], src: str = "мозг") -> Path | None:
    lines = [ln.strip() for ln in lines if ln and ln.strip()]
    if not lines:
        return None
    d = Path(state_dir) / INBOX
    p = d / f"{time.time():.6f}-{os.getpid()}.txt"
    _write(p, f"# {src}\n" + "\n".join(lines) + "\n")
    return p


def directive_line(d: dict) -> str:
    hours = max(0.25, (float(d["until"]) - float(d["t"])) / 3600)
    kind = d["kind"] + (f"={d['val']}" if d.get("val") else "")
    why = " ".join(str(d["why"]).split())
    return f"!directive {d['book']} {d['bot']} {d['coin']} {kind} {hours:.2f} {why}"


def retire(eng, bot: str, why: str) -> str:
    """Совет снял копию на арене (council.py): закрыть её позиции и поставить на паузу — в торговом процессе."""
    if bot not in eng.account.sleeves:
        return f"ℹ️ снятие копии: бота «{bot}» нет на счёте"
    with eng.lock:
        for coin in list(eng.account.sleeves[bot].positions):
            eng.account.close(bot, coin, eng.prices.get(coin, 0), "совет: копия снята")
        eng.bot_paused[bot] = why[:120]
    return f"🗑 снята копия {bot}: {why[:120]}"


def drain(state_dir: Path, engines: dict, now: float | None = None) -> list[str]:
    """Применить рамки мозга. engines: {"основной": eng, "арена": arena}. Каждый файл применяется один раз."""
    from . import directives
    from .oversight import BOOKS
    now = now or time.time()
    d = Path(state_dir) / INBOX
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.txt")):
        try:
            text = p.read_text()
        except OSError:
            continue
        try:
            p.unlink()                               # сначала убрать: сбой применения не превращается в повтор
        except OSError:
            continue
        try:
            out += directives.apply_text(engines, text, now)
            for ln in text.splitlines():
                m = RETIRE_RE.match(ln.strip())
                if m:
                    eng = engines.get(BOOKS.get(m.group(1).lower(), ""))
                    out.append(retire(eng, m.group(2), m.group(3)) if eng is not None
                               else f"❌ снятие копии: нет счёта «{m.group(1)}»")
        except Exception as e:  # noqa: BLE001 — кривая рамка не роняет торговлю
            out.append(f"❌ рамка мозга {p.name}: {type(e).__name__}: {e}")
    return out


def forward_arena(state_dir: Path, adir: Path) -> int:
    """Арена отдельной службой (arenaproc.py): строки рамок мозга для арены — в её папку рамок, остальное остаётся
    торговле основного. Возвращает, сколько файлов затронуто."""
    from . import arenaproc
    d = Path(state_dir) / INBOX
    n = 0
    for p in sorted(d.glob("*.txt")) if d.is_dir() else []:
        try:
            text = p.read_text()
        except OSError:
            continue
        a_text, rest = arenaproc.split(text)
        if not a_text:
            continue
        arenaproc.forward(adir, a_text, "brain")
        if any(ln.strip().startswith("!") for ln in rest.splitlines()):
            _write(p, rest)
        else:
            with contextlib.suppress(OSError):
                p.unlink()
        n += 1
    return n


@contextlib.contextmanager
def capture_directives(eng, book: str, out: list):
    """Отдел в мозг-процессе ставит директивы как раньше (directives.get(eng).add), но в копию книги;
    новые директивы уходят строками в out — их применит торговля. Файл директив пишет только торговля."""
    from . import directives
    bk = directives.Book(None)
    saved = directives.Book(eng.cfg.state_dir)          # читаем свежую книгу с диска
    bk.items, bk.n = saved.items, saved.n
    seen = {x["id"] for x in bk.items}
    was_on = {x["id"] for x in bk.items if not x.get("off")}
    old = getattr(eng, "directives", None)
    eng.directives = bk
    try:
        yield bk
    finally:
        eng.directives = old
        out += [directive_line(x) for x in bk.items if x["id"] not in seen and x.get("book", book)]
        # 04.12: снятие директивы отделом мозга (отсев снимает запрет по сделкам до сброса) — тоже рамкой,
        # иначе снятие оставалось в копии книги и запрет продолжал действовать в торговле (Ц-74 после PR 398).
        out += [f"!undirective {x.get('book') or book} {x['id']}" for x in bk.items
                if x["id"] in was_on and x.get("off")]


# ---------- просьбы: торговля → мозг ----------
def request(state_dir: Path, kind: str, **data) -> None:
    p = Path(state_dir) / REQUESTS
    with flock(p.with_suffix(".lock")):
        with p.open("a") as f:
            f.write(json.dumps({"kind": kind, "t": time.time(), **data}, ensure_ascii=False) + "\n")


def take_requests(state_dir: Path) -> list[dict]:
    p = Path(state_dir) / REQUESTS
    if not p.exists():
        return []
    with flock(p.with_suffix(".lock")):
        try:
            lines = p.read_text().splitlines()
            p.unlink()
        except OSError:
            return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out


class FastProxy:
    """Вместо быстрого цикла обучения в торговом процессе: правило из размышлений мозга — просьбой мозг-процессу,
    который один пишет fast_rules.json (иначе два процесса перетирали бы файл друг друга)."""

    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)

    def propose(self, bot: str, feature: str, value: str, now: float, src: str = "Claude") -> str | None:
        from .deputy import FastLoop
        if value not in FastLoop.VOCAB.get(feature, ()):
            return None
        request(self.state_dir, "fast_propose", bot=bot, feature=feature, value=value, now=now, src=src)
        return f"🧪 Мозг ({src}): правило «{bot} при {feature}: {value} — размер ×0.5» передано на испытание."


class Reloader:
    """Торговый процесс подхватывает правила, которые пишет мозг-процесс: быстрый цикл (fast_rules.json) и совет
    (council.json) — по времени изменения файла, без перезапуска."""

    def __init__(self):
        self.seen: dict[str, float | None] = {}

    def _changed(self, p: Path) -> bool:
        try:
            m = p.stat().st_mtime
        except OSError:
            self.seen[str(p)] = None                  # файла пока нет: его появление — тоже новость
            return False
        if self.seen.get(str(p), -1.0) == m:
            return False
        first = str(p) not in self.seen
        self.seen[str(p)] = m
        return not first                              # первый взгляд — запомнить, правила уже загружены при старте

    def tick(self, eng, arena) -> list[str]:
        out = []
        if arena is None:
            return out
        adir = Path(arena.cfg.state_dir)
        if self._changed(adir / "fast_rules.json"):
            from .deputy import FastLoop
            fl = FastLoop(adir)
            with arena.lock:
                arena.fast_rules = fl.lookup()
            eng.fast_loop = fl
            out.append("быстрый цикл")
        if self._changed(adir / "council.json") and os.getenv("COUNCIL", "on").lower() not in ("off", "no", "0"):
            from . import council
            rules = council.rule_lookup(council.load_state(adir))
            with arena.lock:
                arena.learn_rules = rules
            out.append("совет")
        return out


# ---------- обмен данными, которые знает только живой процесс ----------
def mark_review(state_dir: Path, now: float, stocks_text: str = "") -> None:
    _write(Path(state_dir) / REVIEW, {"t": now, "stocks": stocks_text})


def take_review(state_dir: Path) -> dict | None:
    p = Path(state_dir) / REVIEW
    d = _read(p)
    if d is None:
        return None
    try:
        p.unlink()
    except OSError:
        return None
    return d


def write_feed(state_dir: Path, eng=None, arena=None, stocks=None) -> None:
    """Раз в минуту из торгового процесса: последние цены (их нет в state.json) и раз в 10 мин — акции."""
    old = read_feed(state_dir)
    d: dict = {"t": time.time(), "stocks_table": old.get("stocks_table", ""), "stocks_roster": old.get("stocks_roster") or [],
               "stocks_t": old.get("stocks_t", 0)}
    for key, e in (("prices", eng), ("arena_prices", arena)):
        if e is not None:
            d[key] = {c: float(px) for c, px in dict(e.prices).items()}
    if arena is not None:
        d["arena_closed_n"] = int(getattr(arena, "closed_n", 0) or 0)   # быстрый цикл реагирует на каждую сделку
    if stocks is not None and time.time() - float(d["stocks_t"]) >= 600:
        d["stocks_t"] = time.time()
        with stocks.lock:
            d["stocks_table"] = stocks.table()
            d["stocks_roster"] = stocks.roster_rows()
    _write(Path(state_dir) / FEED, d)


class StocksView:
    """Акции глазами мозг-процесса: таблица и опись из brain_feed.json (сам счёт Alpaca мозг не трогает)."""

    def __init__(self, d: dict):
        import threading
        self.lock = threading.Lock()
        self._table = d.get("stocks_table", "")
        self._roster = d.get("stocks_roster") or []

    def table(self) -> str:
        return self._table

    def roster_rows(self) -> list[dict]:
        return list(self._roster)


def read_feed(state_dir: Path) -> dict:
    return _read(Path(state_dir) / FEED, {}) or {}


def write_calls(state_dir: Path, checkup_calls=None, growth_calls=None) -> None:
    old = read_calls(state_dir, max_age=1e18)
    _write(Path(state_dir) / CALLS, {"t": time.time(),
                                     "checkup": checkup_calls if checkup_calls is not None else old["checkup"],
                                     "growth": growth_calls if growth_calls is not None else old["growth"]})


def read_calls(state_dir: Path, max_age: float = 3 * 3600) -> dict:
    d = _read(Path(state_dir) / CALLS, {}) or {}
    if time.time() - float(d.get("t", 0)) > max_age:
        return {"checkup": [], "growth": []}
    return {"checkup": [tuple(x) for x in d.get("checkup") or []], "growth": [tuple(x) for x in d.get("growth") or []]}


# ---------- лёгкие копии счетов для отделов ----------
def light_engines(cfg=None, arena_on: bool = True):
    """Основной и арена из state.json — только для чтения: без истории свечей (~40 МБ вместо ~1,2 ГБ), запись
    состояния и закрытия сделок в копии выключены (их делает только торговля, через рамки)."""
    from .config import CryptoConfig
    from .engine import Engine
    cfg = cfg or CryptoConfig()
    eng = Engine(cfg)
    eng.load()
    arena = None
    if arena_on:
        from .arena import ArenaEngine
        arena = ArenaEngine(cfg)
        arena.load()
        arena.main = eng
    eng.arena = arena
    for e in (eng, arena):
        if e is None:
            continue
        e.save = lambda: None
        e.account.close = lambda *a, **k: None
        e.light = True
    feed = read_feed(cfg.state_dir)
    for e, key in ((eng, "prices"), (arena, "arena_prices")):     # цены последней минуты (в state.json их нет)
        if e is not None:
            for c, px in (feed.get(key) or {}).items():
                e.prices[c] = px
    if arena is not None:
        arena.closed_n = int(feed.get("arena_closed_n", 0) or 0)
        from . import arenaproc                                   # арена отдельной службой: её цены — в её файле
        af = arenaproc.read_feed(arenaproc.arena_dir(cfg.state_dir))
        if af and float(af.get("t", 0)) > float(feed.get("t", 0)) - 120 and not feed.get("arena_prices"):
            for c, px in (af.get("prices") or {}).items():
                arena.prices[c] = px
            arena.closed_n = int(af.get("closed_n", 0) or 0)
    if feed.get("stocks_t"):
        eng.stocks = StocksView(feed)
    return eng, arena
