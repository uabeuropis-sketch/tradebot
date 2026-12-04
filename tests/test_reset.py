"""Обнуление счетов 04.12 (tradebot/crypto/reset.py): разово, в три шага, арену не трогает."""
import json
import threading
from types import SimpleNamespace

from tradebot.crypto import reset


class FakeMirror:
    def __init__(self, name, base="x"):
        self.name, self.base = name, base
        self.calls = []

    def close_all(self, why):
        self.calls.append(("close", why))
        return 3

    def cancel_all(self):
        self.calls.append(("cancel",))
        return 2

    def set_balance(self, usd):
        self.calls.append(("balance", usd))
        return f"стало {usd:.2f}"

    def _refresh_equity(self, force=False):
        self.calls.append(("eq", force))

    def _save(self):
        pass


class Plain:                                  # без set_balance (как Binance)
    name, base = "binance", "x"

    def close_all(self, why):
        return 0


def _eng(tmp_path, mirrors):
    acct = SimpleNamespace(equity=lambda prices: 9530.62)
    return SimpleNamespace(lock=threading.RLock(), paused="", mirror=SimpleNamespace(mirrors=mirrors),
                           cfg=SimpleNamespace(state_dir=tmp_path), account=acct, prices={"BTC": 1.0})


def test_parse_and_due(tmp_path):
    assert reset.parse("") is None and reset.parse("2026-12-04") is None and reset.parse("../x@2026-12-04T11:40:00Z") is None
    tag, ts = reset.parse("2026-12-04@2026-12-04T11:40:00Z")
    assert tag == "2026-12-04"
    v = "2026-12-04@2026-12-04T11:40:00Z"
    assert reset.due(tmp_path, ts - 1, v) is None
    assert reset.due(tmp_path, ts + 1, v) == "2026-12-04"
    reset.marker(tmp_path, tag).write_text("{}")
    assert reset.due(tmp_path, ts + 1, v) is None          # разово


def test_three_steps(tmp_path):
    (tmp_path / "state.json").write_text('{"peak": 10315}')
    (tmp_path / "crane.json").write_text("{}")
    (tmp_path / "journal.csv").write_text("x\n")
    (tmp_path / "trades.csv").write_text("keep\n")        # знания модели остаются
    (tmp_path / "arena").mkdir()
    (tmp_path / "arena" / "state.json").write_text("arena")
    by = FakeMirror("bybit")
    eng = _eng(tmp_path, [by, Plain()])
    msg = reset.begin(eng, "2026-12-04", now=1.0)
    assert eng.paused and ("close", "reset") in by.calls and ("cancel",) in by.calls
    assert "9,530.62" in msg
    d = json.loads(reset.marker(tmp_path, "2026-12-04").read_text())
    assert d["phase"] == "fresh" and d["exchanges_close"]["bybit"]["closed"] == 3

    out = reset.on_start(tmp_path)
    assert out and "10,000" in out
    assert not (tmp_path / "state.json").exists() and not (tmp_path / "crane.json").exists()
    arch = tmp_path / "archive" / "reset_2026-12-04"
    assert (arch / "state.json").read_text() == '{"peak": 10315}'
    assert (tmp_path / "trades.csv").exists() and (tmp_path / "arena" / "state.json").read_text() == "arena"
    assert reset.on_start(tmp_path) is None                # второй запуск ничего не двигает

    res = reset.finish(eng, wait_s=0)
    assert ("balance", 10000.0) in by.calls and "вручную" in res["binance"]
    d = json.loads(reset.marker(tmp_path, "2026-12-04").read_text())
    assert d["balance_done"] is True
    assert reset.finish(eng, wait_s=0) == {}               # баланс выставляется один раз


def test_no_connection_retries_next_start(tmp_path):
    reset.marker(tmp_path, "t").write_text(json.dumps({"tag": "t", "phase": "done", "usd": 10000}))
    eng = _eng(tmp_path, [FakeMirror("bybit", base=None)])
    res = reset.finish(eng, wait_s=0)
    assert "нет связи" in res["bybit"]
    assert json.loads(reset.marker(tmp_path, "t").read_text())["balance_done"] is False


def test_pending_until_begun(tmp_path):
    from tradebot.crypto import reset
    v = "2026-12-04b@2099-01-01T00:00:00Z"
    assert reset.pending(tmp_path, v) == "2026-12-04b"        # назначено, время не пришло — письмо ждёт
    assert reset.due(tmp_path, value=v) is None
    reset.marker(tmp_path, "2026-12-04b").write_text("{}")
    assert reset.pending(tmp_path, v) is None                 # обнуление начато — письмо можно слать
    assert reset.pending(tmp_path, "") is None


def test_guard_unsent_orders_never_reach_exchange_after_reset_or_kill(tmp_path):
    """04.12 (карта конфликтов №10): заявки, стоявшие в очереди счёта биржи, уходили ПОСЛЕ закрытия на обнулении и
    снова открывали старые позиции. Сторож класса: у КАЖДОГО класса счёта биржи с очередью (self.q) обнуление и
    выключатель выбрасывают всё неотправленное — даже у счёта, который сам закрывать не умеет."""
    import queue
    from tradebot.crypto import alpaca_mirror, bybit_mirror, mirror

    assert alpaca_mirror and bybit_mirror                      # импорт регистрирует их классы в AutoScale
    classes = [C for C in mirror.AutoScale.__subclasses__() if "self.q" in __import__("inspect").getsource(C)]
    assert {C.__name__ for C in classes} >= {"Mirror", "AlpacaCryptoMirror", "BybitDemoMirror"}
    for C in classes:
        for how in ("reset", "kill"):
            m = object.__new__(C)
            m.name, m.base, m.stat = C.__name__, None, {}
            m.q = queue.Queue()
            for i in range(3):
                m.q.put_nowait(({"coin": "ALGO", "qty": 1.0}, str(i)))
            ms = mirror.MirrorSet([m])
            if how == "reset":
                eng = _eng(tmp_path / f"{C.__name__}_{how}", [])
                (tmp_path / f"{C.__name__}_{how}").mkdir()
                eng.mirror = ms
                reset.begin(eng, "t", now=1.0)
            else:
                ms.close_all("kill")
            assert m.q.qsize() == 0, f"{C.__name__}: очередь пережила {how}"
            assert m.stat.get("dropped_on_kill") == 3
