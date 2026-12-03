"""Арена отдельной службой (разбор фондов 03.12): пересылка рамок, события, копия для чтения, один владелец арены."""
import importlib.util
from pathlib import Path

from tradebot.crypto import arenaproc, brainproc
from tradebot.crypto.lock import acquire

ROOT = Path(__file__).resolve().parents[1]


def test_split_keeps_arena_commands_apart():
    text = "Почему: перекос\n!directive арена grid_x * no_long 2 тест\n!cooldown основной grid 2\n!retire arena c1 плохо"
    a, rest = arenaproc.split(text)
    assert "!directive арена" in a and "!retire arena" in a and "!cooldown основной" not in a
    assert "Почему: перекос" in a and "!cooldown основной grid 2" in rest and "арена" not in rest.split("\n", 1)[1]
    assert arenaproc.split("!pause основной grid")[0] == ""


def test_forward_take_and_events(tmp_path):
    arenaproc.forward(tmp_path, "!pause арена grid_x")
    assert arenaproc.take(tmp_path) == ["!pause арена grid_x"] and arenaproc.take(tmp_path) == []
    arenaproc.push_events(tmp_path, ["сделка 1", "сделка 2"])
    assert arenaproc.pull_events(tmp_path) == ["сделка 1", "сделка 2"] and arenaproc.pull_events(tmp_path) == []


def test_brain_frames_for_arena_go_to_arena_service(tmp_path):
    main, adir = tmp_path, tmp_path / "arena"
    inbox = main / brainproc.INBOX
    inbox.mkdir()
    (inbox / "1.txt").write_text("!directive основной grid * no_long 1 отсев\n!directive арена grid_x * no_long 1 отсев")
    (inbox / "2.txt").write_text("!retire арена copy1 совет снял")
    assert brainproc.forward_arena(main, adir) == 2
    assert (inbox / "1.txt").read_text().strip() == "!directive основной grid * no_long 1 отсев"
    assert not (inbox / "2.txt").exists()
    got = "\n".join(arenaproc.take(adir))
    assert "grid_x" in got and "copy1" in got


def test_only_one_owner_of_arena(tmp_path):
    a = acquire(tmp_path / "arena")
    assert a is not None and acquire(tmp_path / "arena") is None     # вторую арену поднять нельзя
    a.close()


def test_beat_and_age(tmp_path):
    assert arenaproc.age(tmp_path) is None
    arenaproc.beat(tmp_path, "цикл")
    assert arenaproc.age(tmp_path) < 5


def test_view_is_read_only(tmp_path, monkeypatch):
    from tradebot.crypto.arena import ArenaEngine
    from tradebot.crypto.config import CryptoConfig
    cfg = CryptoConfig(state_dir=tmp_path)
    a = ArenaEngine(cfg)
    a.save()
    arenaproc.write_feed(arenaproc.arena_dir(tmp_path), type("A", (), {"prices": {"BTC": 123.0}, "closed_n": 7,
                                                                        "stale": False})())
    v = arenaproc.load_view(cfg)
    assert v.external and v.prices.get("BTC") == 123.0 and v.closed_n == 7
    before = (arenaproc.arena_dir(tmp_path) / "state.json").stat().st_mtime_ns
    v.save()
    assert (arenaproc.arena_dir(tmp_path) / "state.json").stat().st_mtime_ns == before


def test_arena_service_idle_when_off(monkeypatch):
    monkeypatch.setenv("ARENA_PROC", "off")
    spec = importlib.util.spec_from_file_location("run_arena", ROOT / "scripts" / "run_arena.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    slept = []
    monkeypatch.setattr(m.time, "sleep", lambda s: slept.append(s))
    m.main()
    assert slept == [600]


def test_arena_unit_passes_helper():
    ns: dict = {}
    import importlib.machinery
    loader = importlib.machinery.SourceFileLoader("au", str(ROOT / "deploy" / "tradebot-apply-units"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("au", loader))
    loader.exec_module(mod)
    assert mod.validate("tradebot-arena.service", (ROOT / "deploy" / "tradebot-arena.service").read_text()) == []
    assert ns == {}


def test_arena_service_runs_and_saves(tmp_path, monkeypatch):
    """Служба арены на синтетике: грузит историю, ест минутные свечи, сохраняет состояние, пишет пульс и цены."""
    from tradebot.crypto import drills
    monkeypatch.setenv("ARENA_PROC", "on")
    spec = importlib.util.spec_from_file_location("run_arena", ROOT / "scripts" / "run_arena.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    real = m.CryptoConfig
    monkeypatch.setattr(m, "CryptoConfig", lambda: real(state_dir=tmp_path))
    import time as _t
    hour = int(_t.time()) // 3600 * 3600

    class Mkt:
        def candles(self, c, gran, start, end):
            return drills._bars(1300, t0=end - 1300 * 3600) if gran == 3600 else []

    def minutes(coins, last):
        t = hour + 60
        return {c: [drills.Bar(t, 100.0, 100.2, 99.8, 100.1)] for c in coins}
    monkeypatch.setattr(m, "CoinbaseMarket", Mkt)
    monkeypatch.setattr(m, "closed_minutes_many", minutes)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    m.main(loops=2)
    adir = tmp_path / "arena"
    assert (adir / "state.json").exists() and arenaproc.age(adir) < 60
    assert arenaproc.read_feed(adir).get("prices")
