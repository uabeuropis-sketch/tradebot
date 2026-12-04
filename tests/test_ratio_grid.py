"""04.12 сетка на отношении ETH/BTC (закон №2 аудитора, «сетке найти другую работу»)."""
import math
from types import SimpleNamespace

from tradebot.crypto import charter, codex, regime_book
from tradebot.crypto.arena import ARENA_BOTS, RatioGridBot
from tradebot.crypto.market import Bar
from tradebot.crypto.paper import PaperAccount

T0 = 1_796_000_000 - 1_796_000_000 % 3600
PX = {"ETH": 3_000.0, "BTC": 90_000.0}


def _bot():
    b = ARENA_BOTS["pairs_ethbtc"](["BTC", "ETH", "SOL"])
    acc = PaperAccount({b.name: 10_000.0}, 0.0, 0.0, 0.0)
    return b, acc


def _ctx(acc, h=0, prices=None, ok=True):
    return SimpleNamespace(account=acc, prices=dict(prices or PX), mult=1, can_open=ok, now=T0 + h * 3600)


def _legs(b, acc, prices=PX):
    sl = acc.sleeves[b.name]
    return sl.pos("ETH").qty * prices["ETH"], sl.pos("BTC").qty * prices["BTC"]


def test_ratio_grid_is_neutral_pairs_capsule():
    b, _ = _bot()
    assert isinstance(b, RatioGridBot) and b.coins == ["ETH", "BTC"]
    assert regime_book.family(b) == "neutral"                 # работает в любом режиме, в шоке тоже
    assert codex.is_neutral(b.name) and charter.capsule_of(b.name, b) == "pairs"


def test_zscore_from_both_coins_hours():
    b, acc = _bot()
    eth, btc = [], []
    for i in range(200):
        x = 0.01 * math.sin(i / 5)                            # отношение колеблется ±1%
        btc.append(Bar(T0 + i * 3600, *(4 * [90_000.0])))
        eth.append(Bar(T0 + i * 3600, *(4 * [3_000.0 * math.exp(x)])))
    ctx = _ctx(acc, 200)
    b.on_hour("ETH", eth, ctx)
    assert b.last_z is None                                   # BTC этого часа ещё нет — не считаем
    b.on_hour("BTC", btc, ctx)
    assert b.last_z is not None and abs(b.last_z) < 3


def test_grid_levels_trail_and_close():
    b, acc = _bot()
    b._step(1.2, _ctx(acc, 0))                                # ETH дорогой к BTC: шорт ETH + лонг BTC
    ea, eb = _legs(b, acc)
    assert ea < 0 < eb and abs(ea + eb) < 0.01 * abs(ea)      # равные доллары
    unit = abs(ea)
    assert unit * 0.08 * 2 * b.levels <= 0.85 * 0.02 * 10_000 + 1    # вся книга до стопов ног влезает в бюджет риска
    b._step(1.6, _ctx(acc, 1))
    assert len(b.book["units"]) == 1                          # до следующего шага не добираем
    b._step(2.1, _ctx(acc, 2))
    assert len(b.book["units"]) == 2 and abs(_legs(b, acc)[0]) > 1.9 * unit
    b._step(0.9, _ctx(acc, 3))                                # вернулось на шаг — второй лот закрыт
    assert len(b.book["units"]) == 1
    b._step(-0.3, _ctx(acc, 4))                               # за средней — не закрываем, прибыль ведёт скольжение
    b._step(-0.8, _ctx(acc, 5))
    assert b.book and b.book["best"] <= -0.8
    b._step(-0.2, _ctx(acc, 6))                               # отдал 0,6 ≥ 0,5 шага от лучшего — пара закрыта
    assert not b.book and _legs(b, acc) == (0.0, 0.0)


def test_pair_stop_and_leg_stop_close_both_legs():
    b, acc = _bot()
    b._step(-1.5, _ctx(acc, 0))                               # ETH дешёвый: лонг ETH + шорт BTC
    assert _legs(b, acc)[0] > 0
    b._step(-4.1, _ctx(acc, 1))                               # ушло на 4 шага — стоп пары
    assert not b.book and _legs(b, acc) == (0.0, 0.0)
    assert b.cool_until - _ctx(acc, 1).now <= 60              # пауза после стопа ≤ 1 мин (паузы недопустимы, 04.12)
    b._step(-1.5, _ctx(acc, 2))
    assert not b.book                                         # без пауз по часам: держит сам сигнал — нужен взвод
    b._step(-0.5, _ctx(acc, 3))                               # отношение прошло к средней — сигнал взведён
    b._step(-1.5, _ctx(acc, 4))
    assert b.book
    stop = b.st["ETH"]["stop"]
    ctx = _ctx(acc, 5)
    b.on_bar("ETH", Bar(ctx.now, stop * 1.01, stop * 1.01, stop * 0.98, stop * 0.99), ctx)
    assert _legs(b, acc) == (0.0, 0.0) and not b.book         # стоп одной ноги закрыл обе — голой ноги нет


def test_book_survives_restart_and_time_stop():
    b, acc = _bot()
    b._step(2.0, _ctx(acc, 0))
    b2, _ = _bot()
    b2.load(b.to_dict())
    assert b2.book["d"] == -1 and len(b2.book["units"]) == 1 and b2.st["ETH"]["stop"] == b.st["ETH"]["stop"]
    b2._step(2.2, _ctx(acc, 170))                             # неделя без возврата — стоп по времени
    assert not b2.book and _legs(b2, acc) == (0.0, 0.0)
