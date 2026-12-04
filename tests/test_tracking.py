"""04.12: сверка «решение → исполнение» — постоянный контур для всех зеркал бирж (класс ошибок, а не один случай)."""
from tradebot.crypto import oversight
from tradebot.crypto.mirror import AutoScale
from tradebot.crypto.tracking import Tracking

T0 = 1_800_000_000.0                              # 2027-01-15 08:00 UTC


def test_gap_survives_restart_and_rolls_daily(tmp_path):
    Tracking(tmp_path, "bybit").update(10_000, 10_000, T0)
    tr = Tracking(tmp_path, "bybit").update(9_897, 10_047, T0 + 3 * 3600)   # новый процесс — та же отправная точка
    assert tr["alarm"] and round(tr["gap_pct"], 4) == round(-0.0103 - 0.0047, 4) and tr["gap_usd"] == -150.0
    nxt = Tracking(tmp_path, "bybit")
    d = nxt.update(9_900, 10_050, T0 + 20 * 3600)                             # новые сутки UTC — новая точка
    assert d["gap_pct"] == 0 and nxt.base["prev"]["gap_usd"] == round((9_900 / 10_000 - 10_050 / 10_000) * 10_000, 2)


def test_small_gap_no_alarm(tmp_path):
    t = Tracking(tmp_path, "bybit")
    t.update(10_000, 10_000, T0)
    assert not t.update(10_010, 10_030, T0 + 60)["alarm"]


def test_every_autoscale_mirror_tracks(tmp_path):
    """Класс закрыт в общем предке зеркал: Bybit, Binance, Alpaca считают разрыв одинаково."""
    class M(AutoScale):
        auto, name, sd = True, "binance", tmp_path

        def __init__(self):
            self.stat = {}

        def _exchange_equity(self):
            return 9_800.0
    m = M()
    m.set_ref_equity(10_000)
    m._refresh_equity(force=True)
    m.rebase_tracking()
    m.ex_eq_t = 0
    m._exchange_equity = lambda: 9_700.0
    m._refresh_equity(force=True)
    assert m.stat["track"]["alarm"] and m.stat["track"]["gap_pct"] < -0.01


def test_oversight_calls_center(tmp_path):
    class M:
        name, stat = "bybit", {}
    t = Tracking(tmp_path, "bybit")
    t.update(10_000, 10_000, T0)
    M.stat = {"track": t.update(9_900, 10_000, T0 + 60), "tca": {"shortfall_top": {"ETHUSDT": 2.0}}}
    out = oversight.extra_from(None, None, [M()])
    assert out and out[0][0] == "call" and "ETHUSDT" in out[0][2]


def test_track_visible_whatever_order_after_restart(tmp_path):
    """Класс: после перезапуска капитал биржи приходит раньше капитала бумаги — сверка пропадала из пульса до
    следующего опроса биржи (10 мин). В любом порядке прихода сверка видна, как только есть оба капитала."""
    class M(AutoScale):
        auto, name, sd = True, "bybit", tmp_path

        def __init__(self):
            self.stat = {}

        def _exchange_equity(self):
            return 9_900.0
    m = M()
    m._refresh_equity(force=True)          # биржа первой, бумаги ещё нет
    assert "track" not in m.stat
    m.set_ref_equity(10_000)               # бумага пришла минутой позже — сверка сразу
    assert "gap_pct" in m.stat["track"]
