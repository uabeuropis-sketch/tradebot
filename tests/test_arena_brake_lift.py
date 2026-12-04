"""04.12 аудитор, карта конфликтов №8: тормоз бота арены снимается условием (смена режима = новое назначение)."""
from tradebot.crypto.arena import ArenaEngine
from tradebot.crypto.config import CryptoConfig


class _Desk:
    def __init__(self, state):
        self.state, self.t = state, 1


def _arena(tmp_path):
    e = ArenaEngine(CryptoConfig(state_dir=tmp_path), persist=False, bots=["orig_ladder", "ladder_kb"])
    e.desk = _Desk(-1)
    e.now = 1_800_000_000
    return e


def test_brake_pauses_then_lifts_on_regime_change_with_half_risk(tmp_path):
    e = _arena(tmp_path)
    b = e.bots[0]
    sl = e.account.sleeves[b.name]
    e.bot_peak[b.name] = sl.capital / 0.6                  # капитал на −40% от пика — ниже тормоза −35%
    e._brake(0.0)
    assert str(e.bot_paused.get(b.name, "")).startswith("тормоз:")
    assert e.brake_meta[b.name]["desk"] == -1
    e._brake(0.0)                                          # тот же режим — пауза держится
    assert b.name in e.bot_paused
    e.desk = _Desk(0)                                      # рынок сменил режим — новое назначение
    e._brake(0.0)
    assert b.name not in e.bot_paused and b.name not in e.brake_meta
    assert b.risk_mult == 0.5 and b.name in e.comeback     # вдвое, пока не заработает +2,5%
    sl.capital *= 1.03
    e._brake(0.0)
    assert b.name not in e.comeback and b.risk_mult == 1.0


def test_brake_state_survives_restart(tmp_path):
    e = ArenaEngine(CryptoConfig(state_dir=tmp_path), persist=False, bots=["orig_ladder", "ladder_kb"])
    e.brake_meta = {"x": {"desk": 1, "t": 1.0}}
    e.comeback = {"y": 123.0}
    d = e.to_dict()["arena"]
    assert d["brake_meta"]["x"]["desk"] == 1 and d["comeback"]["y"] == 123.0
