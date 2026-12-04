"""Мозг-процесс отдельно от торгового цикла (03.12, brainproc.py, scripts/run_brain.py)."""
import json
import math
import os
import sys
import time
from pathlib import Path

import pytest

from tradebot.crypto import brainproc, directives, sentinel
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar

ROOT = Path(__file__).resolve().parent.parent
T0 = 1_700_000_000 - 1_700_000_000 % 86400


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ARENA_EXTRA_COINS", "")
    monkeypatch.setenv("BRAIN_PROC", "on")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")


def cfg(tmp_path):
    return CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path)


def wave(n, base=100.0, amp=0.08):
    return [Bar(T0 + i * 3600, *(lambda p: (p, p * 1.006, p * 0.994, p))(base * (1 + amp * math.sin(i / 7))))
            for i in range(n)]


def engine(tmp_path):
    e = Engine(cfg(tmp_path))
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    e.end_of_slice(1)
    return e


def test_delegated_needs_fresh_pulse(tmp_path, monkeypatch):
    assert not brainproc.delegated(tmp_path)                       # службы мозга нет — отделы ведёт торговля
    brainproc.beat(tmp_path, time.time(), "тест")
    assert brainproc.delegated(tmp_path)
    assert not brainproc.delegated(tmp_path, time.time() + 3600)   # мозг молчит час — торговля снова сама
    monkeypatch.setenv("BRAIN_PROC", "off")
    assert not brainproc.delegated(tmp_path)


def test_frames_applied_once_by_trading(tmp_path):
    e = engine(tmp_path)
    bot = e.bots[0].name
    brainproc.post(tmp_path, [f"!directive основной {bot} * half 2 отсев по ожиданию: тестовая причина"])
    out = brainproc.drain(tmp_path, {"основной": e, "арена": None})
    assert any("Ц-1" in m for m in out)
    assert [d["kind"] for d in directives.get(e).active(time.time())] == ["half"]
    assert brainproc.drain(tmp_path, {"основной": e, "арена": None}) == []          # второй раз не применяется
    assert json.loads((tmp_path / "directives.json").read_text())["n"] == 1


def test_bad_frame_does_not_break_trading(tmp_path):
    e = engine(tmp_path)
    brainproc.post(tmp_path, ["!directive основной нетбота * half 2 причина достаточно длинная", "мусор"])
    out = brainproc.drain(tmp_path, {"основной": e, "арена": None})
    assert out and out[0].startswith("❌")
    assert directives.get(e).active(time.time()) == []


def test_retire_closes_and_pauses(tmp_path):
    e = engine(tmp_path)
    bot = e.bots[0].name
    e.account.fill(bot, "SOL", 1, e.prices["SOL"], maker=False, reason="t")
    brainproc.post(tmp_path, [f"!retire основной {bot} совет: копия хуже базы, снята"])
    out = brainproc.drain(tmp_path, {"основной": e, "арена": None})
    assert out[0].startswith("🗑")
    assert not e.account.sleeves[bot].positions.get("SOL") or not e.account.sleeves[bot].positions["SOL"].qty
    assert bot in e.bot_paused


def test_capture_keeps_book_single_writer(tmp_path):
    e = engine(tmp_path)
    bot = e.bots[0].name
    directives.get(e).add("основной", bot, "*", "no_long", "3", "старая директива торговли", time.time())
    before = (tmp_path / "directives.json").read_text()
    out = []
    with brainproc.capture_directives(e, "основной", out):
        directives.get(e).add("основной", bot, "*", "no_short", "24", "отсев по ожиданию: тест", time.time())
    assert (tmp_path / "directives.json").read_text() == before     # книгу на диске пишет только торговля
    assert len(out) == 1 and out[0].startswith(f"!directive основной {bot} * no_short 24.00 отсев")
    brainproc.post(tmp_path, out)
    brainproc.drain(tmp_path, {"основной": e, "арена": None})
    assert {d["kind"] for d in directives.get(e).active(time.time())} == {"no_long", "no_short"}


def test_requests_and_fast_proxy(tmp_path):
    px = brainproc.FastProxy(tmp_path)
    assert px.propose("grid", "режим", "непонятно", time.time()) is None          # чужой признак — отказ сразу
    assert px.propose("grid", "режим", "рост", time.time()).startswith("🧪")
    reqs = brainproc.take_requests(tmp_path)
    assert [r["kind"] for r in reqs] == ["fast_propose"] and reqs[0]["value"] == "рост"
    assert brainproc.take_requests(tmp_path) == []


def test_reloader_picks_up_brain_rules(tmp_path):
    from types import SimpleNamespace
    import threading

    from tradebot.crypto.deputy import FastLoop
    adir = tmp_path / "arena"
    adir.mkdir()
    arena = SimpleNamespace(cfg=SimpleNamespace(state_dir=adir), lock=threading.RLock(), fast_rules={}, learn_rules={})
    eng = SimpleNamespace()
    rl = brainproc.Reloader()
    assert rl.tick(eng, arena) == []
    fl = FastLoop(adir)
    fl.propose("grid", "режим", "рост", time.time())                 # мозг-процесс пишет fast_rules.json
    assert rl.tick(eng, arena) == ["быстрый цикл"]                    # файл появился после старта — подхватили
    assert rl.tick(eng, arena) == []
    assert arena.fast_rules == {"grid": {("режим", "рост")}}
    assert eng.fast_loop.lookup() == arena.fast_rules


def test_light_engines_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("ARENA", "off")
    e = engine(tmp_path)
    bot = e.bots[0].name
    e.account.fill(bot, "SOL", 2, e.prices["SOL"], maker=False, reason="t")
    e.save()
    brainproc.write_feed(tmp_path, e, None, None)
    st = (tmp_path / "state.json").read_text()
    eng, arena = brainproc.light_engines(cfg(tmp_path), arena_on=False)
    assert arena is None
    assert eng.account.sleeves[bot].positions["SOL"].qty == pytest.approx(2)
    assert eng.prices["SOL"] == pytest.approx(e.prices["SOL"])        # цены последней минуты — из brain_feed.json
    eng.save()
    eng.account.close(bot, "SOL", 1.0, "тест")                       # закрытие в копии ничего не делает
    assert (tmp_path / "state.json").read_text() == st


def test_brain_step_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("CRYPTO_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("ARENA", "off")
    e = engine(tmp_path)
    e.save()
    (tmp_path / "drills.json").write_text("{}")      # учебные тревоги не запускать фоном: они мешают другим тестам
    sys.path.insert(0, str(ROOT / "scripts"))
    import importlib
    run_brain = importlib.import_module("run_brain")
    sent = []

    class Panel:
        def __init__(self, eng):
            self.eng = eng

        def alert(self, text, **kw):
            sent.append(text)

        digest = news = send = alert

    rc = run_brain.load_trading_script()
    b = run_brain.Brain(cfg(tmp_path), rc, panel_cls=Panel)
    brainproc.request(tmp_path, "fast_propose", bot="grid", feature="режим", value="рост", now=time.time())
    b.step()
    assert brainproc.delegated(tmp_path)
    assert brainproc.lease(tmp_path)["step"] == "ожидание"
    assert json.loads((tmp_path / "arena" / "fast_rules.json").read_text())["trial"]   # просьба торговли исполнена


def test_sentinel_kills_hung_brain(tmp_path):
    killed = []
    brainproc._write(tmp_path / brainproc.LEASE, {"pid": os.getpid(), "t": time.time() - 3600, "step": "чекап"})
    msgs = sentinel.brain_check(tmp_path, kill=lambda pid, sig: killed.append(pid))
    assert killed == [os.getpid()] and "чекап" in msgs[0]
    assert sentinel.brain_check(tmp_path, kill=lambda pid, sig: killed.append(pid)) == []   # один раз на зависание
    brainproc.beat(tmp_path)
    assert sentinel.brain_check(tmp_path)[0].startswith("✅")


def test_sentinel_quiet_without_brain_service(tmp_path):
    assert sentinel.brain_check(tmp_path, kill=lambda *a: pytest.fail("не должен убивать")) == []


def test_brain_unit_passes_installer():
    src = (ROOT / "deploy" / "tradebot-apply-units").read_text().replace('if __name__ == "__main__":', "if False:")
    ns: dict = {}
    exec(compile(src, "apply-units", "exec"), ns)
    assert ns["validate"]("tradebot-brain.service", (ROOT / "deploy" / "tradebot-brain.service").read_text()) == []


def test_brain_reads_sentinel_incidents(tmp_path):
    """03.12: авария с диагнозом от сторожа попадает в книгу опыта и летопись мозга, один раз."""
    import importlib
    sys.path.insert(0, str(ROOT / "scripts"))
    run_brain = importlib.import_module("run_brain")
    b = run_brain.Brain.__new__(run_brain.Brain)
    b.cfg = cfg(tmp_path)
    now = time.time()
    sentinel.record_incident(tmp_path, now - 5, "catchup", 600, "🩺 Сторож: диагноз — catchup")
    b.incidents(now)
    b.incidents(now + 30)
    j = (tmp_path / "playbook_journal.csv").read_text()
    assert j.count("сторож: catchup") == 1
    assert "catchup" in (tmp_path / "chronicle.csv").read_text()


def test_capture_forwards_cancel(tmp_path):
    """04.12: отсев в мозг-процессе снял запрет по сделкам до сброса — снятие должно дойти до торговли (Ц-74)."""
    e = engine(tmp_path)
    bot = e.bots[0].name
    now = time.time()
    directives.get(e).add("основной", bot, "*", "no_short", "24", "отсев по ожиданию: старый счёт", now)
    did = directives.get(e).active(now)[0]["id"]
    out = []
    with brainproc.capture_directives(e, "основной", out):
        directives.get(e).cancel(did)
    assert out == [f"!undirective основной {did}"]
    assert directives.get(e).active(now)                                  # до рамки торговля ещё держит запрет
    brainproc.post(tmp_path, out)
    brainproc.drain(tmp_path, {"основной": e, "арена": None})
    assert not directives.get(e).active(now)
