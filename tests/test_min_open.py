"""04.12 (дежурство Центра): пары открыли 7 ног «по $0» — бумага открывала то, чего биржа не примет (минимум ~$5).
Класс закрыт в одной точке PaperAccount.fill: открытие/добор меньше MIN_OPEN_USD не исполняется, выход — всегда."""
from tradebot.crypto import paper
from tradebot.crypto.paper import PaperAccount


def _acc():
    return PaperAccount({"grid": 5_000.0, "sch_pairs": 5_000.0}, 0.0002, 0.00055, 0.0005)


def test_dust_open_refused_for_any_bot():
    a = _acc()
    for bot in ("grid", "sch_pairs"):
        a.fill(bot, "ETH", 0.4 / 2000, 2000.0, True, "нога-пыль")
        assert a.last_filled == 0 and a.sleeves[bot].pos("ETH").qty == 0
    assert a.dust_refused == 2


def test_dust_add_refused_but_exit_always_filled():
    a = _acc()
    a.fill("grid", "ETH", 50 / 2000, 2000.0, True, "вход $50")
    assert a.sleeves["grid"].pos("ETH").qty > 0
    a.fill("grid", "ETH", 1 / 2000, 2000.0, True, "добор $1")
    assert abs(a.sleeves["grid"].pos("ETH").qty - 50 / 2000) < 1e-12
    a.fill("grid", "ETH", -1 / 2000, 2000.0, True, "частичный выход $1")
    assert a.last_filled != 0                       # выход меньше минимума всё равно исполняется


def test_switch_off(monkeypatch):
    monkeypatch.setattr(paper, "MIN_OPEN_USD", 0.0)
    a = _acc()
    a.fill("grid", "ETH", 0.4 / 2000, 2000.0, True, "пыль при выключенном фильтре")
    assert a.last_filled != 0
