"""05.12 Р-24 (вечернее совещание 04.12, ALGO +25% при рынке −16%): шорт монеты, которая за сутки сильнее BTC на 20%+,
на основном — размер ×0,5, а не запрет."""
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar

T0 = 1_800_000_000


def _bars(k_day: float, start=100.0, n=48):
    out = []
    for i in range(n):
        px = start * (1 + k_day * max(0, i - (n - 25)) / 24)
        out.append(Bar(T0 - (n - i) * 3600, px, px * 1.001, px * 0.999, px))
    return out


def _eng(tmp_path, alt_k, btc_k):
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    e.hist["ALGO"], e.hist["BTC"] = _bars(alt_k), _bars(btc_k, 50_000)
    return e


def test_short_of_coin_far_stronger_than_btc_is_half_size(tmp_path):
    e = _eng(tmp_path, 0.25, -0.16)
    why = e.brain._r24("grid", "ALGO", -1.0)
    assert why.startswith("Р-24") and "×0.5" in why
    assert e.brain._r24("grid", "ALGO", 1.0) == ""                 # лонг — не трогаем
    assert e.brain._r24("pairs", "ALGO", -1.0) == ""               # нейтральная книга — без фильтра


def test_ordinary_move_is_untouched(tmp_path, monkeypatch):
    e = _eng(tmp_path, 0.05, -0.05)
    assert e.brain._r24("grid", "ALGO", -1.0) == ""
    monkeypatch.setenv("R24", "off")
    e2 = _eng(tmp_path, 0.25, -0.16)
    assert e2.brain._r24("grid", "ALGO", -1.0) == ""
