"""Мозг-процесс: отделы отдельно от торгового цикла (03.12, docs/BRAIN_PROCESS_RU.md, tradebot/crypto/brainproc.py).

    python scripts/run_brain.py          # служба deploy/tradebot-brain.service

Раз в BRAIN_LOOP_S секунд (30): пульс → свежие копии счетов из state.json (без истории свечей) → просьбы торговли
(правило на испытание) → часовые отделы (учебные тревоги, чекап, сводка начальников, отсев по ожиданию, быстрый
цикл обучения) → вечерний разбор и обучение, когда торговля отметила «пора». Свои выводы для торговли — рамками
в brain_inbox/. Счета, стопы и заявки мозг не трогает никогда.

Новая версия кода (самообновление раз в час) — процесс сам завершается, systemd поднимает его на новом коде:
права перезапускать эту службу у пользователя bot нет, и не нужно.
"""
import importlib.util
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tradebot.crypto import brainproc  # noqa: E402
from tradebot.crypto.config import CryptoConfig  # noqa: E402

LOOP_S = float(os.getenv("BRAIN_LOOP_S", "30"))


def load_trading_script():
    """Отделы — те же функции, что вела торговля до 03.12 (scripts/run_crypto.py): одна копия кода на оба пути."""
    spec = importlib.util.spec_from_file_location("run_crypto", ROOT / "scripts" / "run_crypto.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def code_version() -> float:
    """Время последнего изменения кода: самообновление поменяло файлы — пора перезапуститься."""
    newest = 0.0
    for d in (ROOT / "tradebot", ROOT / "scripts"):
        for p in d.rglob("*.py"):
            try:
                newest = max(newest, p.stat().st_mtime)
            except OSError:
                pass
    return newest


def acquire(state_dir: Path):
    import fcntl
    state_dir.mkdir(parents=True, exist_ok=True)
    f = open(state_dir / ".brain.lock", "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return None
    return f


class Brain:
    """Состояние мозг-процесса между проходами: чекап, быстрый цикл. Копии счетов — каждый проход заново."""

    def __init__(self, cfg, rc, panel_cls=None, now: float | None = None):
        from tradebot.crypto.checkup import Checkup
        from tradebot.crypto.deputy import FastLoop
        self.cfg, self.rc = cfg, rc
        now = now or time.time()
        self.checkup = Checkup(cfg.state_dir)
        self.checkup.last = now - Checkup.EVERY_S + float(os.getenv("BRAIN_FIRST_CHECKUP_S", "300"))
        self.fast_loop = FastLoop(cfg.state_dir / "arena")
        self.panel_cls = panel_cls
        self.panel = None
        self.heads_hour = int(os.getenv("HEADS_HOUR_UTC", "5"))
        self.arena_on = os.getenv("ARENA", "on").lower() not in ("off", "no", "0")
        self.exp_hour = None

    def engines(self):
        eng, arena = brainproc.light_engines(self.cfg, self.arena_on)
        eng.checkup, eng.fast_loop, eng.exp_hour = self.checkup, self.fast_loop, self.exp_hour
        if self.panel is None:
            if self.panel_cls is None:
                from tradebot.crypto.panel import CryptoPanel
                self.panel_cls = CryptoPanel
            self.panel = self.panel_cls(eng)
        self.panel.eng = eng
        return eng, arena

    def requests(self, now: float) -> None:
        for r in brainproc.take_requests(self.cfg.state_dir):
            if r.get("kind") == "fast_propose":
                msg = self.fast_loop.propose(r["bot"], r["feature"], r["value"], float(r.get("now") or now),
                                             r.get("src", "Claude"))
                print(f"мозг: просьба {r['bot']}/{r['feature']}={r['value']} → {msg or 'отказ'}", flush=True)

    def step(self, now: float | None = None) -> list[str]:
        """Один проход. Возвращает строки рамок, отправленные торговле (для журнала и тестов)."""
        now = now or time.time()
        brainproc.beat(self.cfg.state_dir, now, "копии счетов")
        eng, arena = self.engines()
        brainproc.beat(self.cfg.state_dir, time.time(), "просьбы торговли")
        self.requests(now)
        self.incidents(now)
        out: list[str] = []
        brainproc.beat(self.cfg.state_dir, time.time(), "часовые отделы")
        self.rc.departments_hour(eng, arena, self.panel, self.cfg, time.gmtime(now), self.heads_hour,
                                 depts=True, inquest=False, capture=out)
        self.exp_hour = getattr(eng, "exp_hour", self.exp_hour)
        if "checkup_calls" in vars(eng):             # чекап прошёл в этот проход — свежие вызовы надзору торговли
            brainproc.write_calls(self.cfg.state_dir, checkup_calls=list(eng.checkup_calls or []))
        if "growth_calls" in vars(eng):              # 03.12: ночная пачка обучения прошла в этом проходе
            brainproc.write_calls(self.cfg.state_dir, growth_calls=list(eng.growth_calls or []))
        rev = brainproc.take_review(self.cfg.state_dir)
        if rev is not None:
            brainproc.beat(self.cfg.state_dir, time.time(), "вечерний разбор и обучение")
            out += self.review(eng, arena)
        self.benchmarks(eng)
        try:                                         # 03.12 А-7: живой статус 132 стратегий базы по режимам, раз в 5 мин
            from tradebot.kb import live as kb_live
            kb_live.step(self.cfg.state_dir)
        except Exception as e:  # noqa: BLE001 — живой статус не мешает мозгу
            print(f"kb.live error: {type(e).__name__}: {e}", flush=True)
        if out:
            brainproc.post(self.cfg.state_dir, out, "мозг-процесс")
        brainproc.beat(self.cfg.state_dir, time.time(), "ожидание")
        return out

    def incidents(self, now: float) -> None:
        """03.12 (Станислав: «а мозг в это время что делает?»): события сторожа с диагнозом (incidents.jsonl) — в книгу
        опыта и летопись мозга раз в проход (30 с). Мозг — отдельная служба: служба ботов упала, а он видит аварию."""
        from tradebot.crypto import playbook, sentinel
        seen = float(getattr(self, "_inc_seen", 0.0) or brainproc._read(Path(self.cfg.state_dir) / "brain_inc.json", {})
                     .get("t", now - 3600))
        rows = sentinel.read_incidents(self.cfg.state_dir, seen)
        for r in rows:
            playbook.record(self.cfg.state_dir, float(r["t"]), "сбой", f"сторож: {r.get('diag')}",
                            r.get("action", "")[:200], True, note=f"простой {int(r.get('age', 0)) // 60} мин")
            playbook.note(self.cfg.state_dir, float(r["t"]), "сторож→мозг", r.get("diag", ""), r.get("text", ""))
            print(f"мозг: авария от сторожа — {r.get('diag')}: {r.get('text', '')[:160]}", flush=True)
        if rows:
            self._inc_seen = max(float(r["t"]) for r in rows)
            brainproc._write(Path(self.cfg.state_dir) / "brain_inc.json", {"t": self._inc_seen})

    def benchmarks(self, eng) -> None:
        """03.12 эталоны (benchmarks.py): сверка с топ-кошельками Hyperliquid раз в 30 мин. Сеть — в своём потоке,
        проход мозга её не ждёт; один поток за раз."""
        import threading
        if os.getenv("PYTEST_CURRENT_TEST"):        # тесты мозга не ходят в сеть
            return
        th = getattr(self, "_bench_th", None)
        if th is not None and th.is_alive():
            return
        from tradebot.crypto import benchmarks

        def run():
            try:
                msg = benchmarks.step(self.cfg.state_dir, eng)
                if msg:
                    print(msg, flush=True)
            except Exception as e:  # noqa: BLE001 — эталоны не мешают мозгу
                print(f"benchmarks error: {type(e).__name__}: {e}", flush=True)
        self._bench_th = threading.Thread(target=run, daemon=True, name="benchmarks")
        self._bench_th.start()

    def review(self, eng, arena) -> list[str]:
        """Вечерний разбор и обучение (daily_review). Совет может снять копию на арене — это действие торговли:
        снятые копии уходят рамкой !retire, правила совета торговля перечитает из council.json сама."""
        out = []
        before = set()
        try:
            from tradebot.crypto import council
            before = set(council.load_state(Path(self.cfg.state_dir) / "arena").get("retired", []))
        except Exception:  # noqa: BLE001
            pass
        try:
            self.rc.daily_review(eng, self.panel, arena)
        except Exception as e:  # noqa: BLE001
            print(f"brain review error: {type(e).__name__}: {e}", flush=True)
        try:
            from tradebot.crypto import council
            after = set(council.load_state(Path(self.cfg.state_dir) / "arena").get("retired", []))
            out += [f"!retire арена {n} совет: копия хуже базы, снята" for n in sorted(after - before)]
        except Exception:  # noqa: BLE001
            pass
        try:   # 03.12 Д-1: независимый разбор «прогноз → факт» после вечернего разбора (бюджет — fcheck.DAY_USD)
            from tradebot.crypto import fcheck
            ln = fcheck.run(self.cfg.state_dir, time.time())
            if ln:
                print(ln, flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"fcheck error: {type(e).__name__}: {e}", flush=True)
        if "growth_calls" in vars(eng):
            brainproc.write_calls(self.cfg.state_dir, growth_calls=list(eng.growth_calls or []))
        return out


def main() -> None:
    if not brainproc.enabled():
        print("BRAIN_PROC=off: отделы ведёт процесс ботов, мозг-процесс не нужен", flush=True)
        time.sleep(3600)                      # не крутить systemd перезапусками
        return
    cfg = CryptoConfig()
    lock = acquire(cfg.state_dir)
    if lock is None:
        sys.exit("мозг-процесс уже работает")
    rc = load_trading_script()
    brain = Brain(cfg, rc)
    ver = code_version()
    print(f"🧠 мозг-процесс запущен (pid {os.getpid()}), проход раз в {LOOP_S:.0f} с", flush=True)
    while True:
        t0 = time.time()
        try:
            sent = brain.step(t0)
            if sent:
                print(f"мозг: рамок торговле {len(sent)}", flush=True)
        except Exception as e:  # noqa: BLE001 — сбой одного прохода не роняет процесс
            print(f"brain step error: {type(e).__name__}: {e}", flush=True)
        took = time.time() - t0
        if took > float(os.getenv("SLOW_STEP_S", "20")):
            print(f"мозг: медленный проход {took:.0f} с (торговля не ждала)", flush=True)
        if code_version() != ver:
            print("мозг: код обновлён — перезапуск на новой версии", flush=True)
            return                            # Restart=always поднимет службу на новом коде
        time.sleep(max(1.0, LOOP_S - took))


if __name__ == "__main__":
    main()
