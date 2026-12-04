"""Тренд CTA по ETF (04.12): знак по окнам 1/3/6/12 мес, лонг и шорт, вес по волатильности, стоп у шорта выше цены."""
from tradebot.stocks.engine import EtfTrendBot, RSI2Bot, StockEngine
from tests.test_desk import daily
from tests.test_stocks import FakeAPI, engine, ts


def setup():
    api = FakeAPI()
    bot = EtfTrendBot("t", "Тренд", 1.5, symbols=["UPX", "DNX", "FLAT"])
    e = engine(api, [bot])
    api.daily["UPX"] = daily([50 + 0.2 * i for i in range(300)])
    api.daily["DNX"] = daily([150 - 0.2 * i + (1 if i % 2 else -1) for i in range(300)])
    api.daily["FLAT"] = daily([100 + (3 if (i // 30) % 2 else -3) for i in range(300)])
    for k in api.daily:
        api.px[k] = api.daily[k][-1][4]
    return api, bot, e


def test_long_uptrend_short_downtrend_with_stops_from_morning():
    api, bot, e = setup()
    e.step(ts(1, 9, 50))
    assert e.sleeves["t"].pos == {}                          # до 10:00 не пересматривает
    e.step(ts(1, 10, 5))
    pos = e.sleeves["t"].pos
    assert pos["UPX"]["qty"] > 0 and pos["UPX"]["stop"] < api.px["UPX"]
    assert pos["DNX"]["qty"] < 0 and pos["DNX"]["stop"] > api.px["DNX"]
    assert float(pos["DNX"]["qty"]).is_integer()
    gross = sum(abs(p["qty"]) * api.px[k] for k, p in pos.items())
    assert gross <= e.sleeves["t"].capital * 1.5 + 1


def test_short_stop_and_trend_flip_exit():
    api, bot, e = setup()
    e.step(ts(1, 10, 5))
    st = e.sleeves["t"].pos["DNX"]["stop"]
    api.px["DNX"] = st + 0.5
    e.step(ts(1, 10, 6))
    assert "DNX" not in e.sleeves["t"].pos                    # стоп шорта сработал при росте
    bot.day = ""
    api.daily["UPX"] = daily([110 - 0.2 * i for i in range(300)])
    api.px["UPX"] = api.daily["UPX"][-1][4]
    e.step(ts(1, 11, 0))
    assert e.sleeves["t"].pos.get("UPX", {}).get("qty", 0) <= 0   # тренд развернулся — лонг закрыт


def test_new_bot_on_flat_account_resplits_to_account_size():
    api = FakeAPI(100_000)
    e = StockEngine(api, "/nonexistent", bots=[RSI2Bot("r", "Откат", 1.0)], persist=False)
    e.start()
    assert e.sleeves["r"].capital == 100_000
    e.bots.append(EtfTrendBot("t", "Тренд", 1.5))
    e.split()
    assert e.sleeves["t"].capital == 30_000 and e.sleeves["r"].capital == 70_000


def test_unshortable_etf_remembered_and_skipped():
    """Т-824: Alpaca «asset "FXE" cannot be sold short» — не сбой каждые 10 мин, а пропуск шорта этой бумаги."""
    from tradebot.stocks.engine import unshortable
    err = Exception('{"code":42210000,"message":"asset \\"DNX\\" cannot be sold short"}')
    assert unshortable(err) == "DNX" and unshortable(Exception("other")) == ""
    api, bot, e = setup()
    e.no_short.add("DNX")
    e.step(ts(1, 10, 5))
    pos = e.sleeves["t"].pos
    assert "DNX" not in pos and pos["UPX"]["qty"] > 0          # лонг идёт, шорт запрещённой бумаги пропущен
