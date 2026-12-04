"""Цена ошибки (1.12.2026): вечерний разбор, дозор и предохранитель позиции."""
import json

from tradebot.crypto import errcost
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.lookout import Lookout
from tradebot.crypto.market import Bar

HEAD = "time_utc,bot,coin,side,qty,price,notional,fee,realized_pnl,reason\n"


def _journal(d, rows):
    d.mkdir(parents=True, exist_ok=True)
    (d / "journal.csv").write_text(HEAD + "".join(rows))
    (d / "state.json").write_text(json.dumps({"equity_log": [[0, 10000.0]]}))


def test_cost_and_repeat(tmp_path):
    _journal(tmp_path, [
        "2026-11-28T01:00:00+00:00,ladder,DOGE,sell,1,1,1,0,-50,лесенка: СТОП 6% от последнего добора\n",
        "2026-11-30T01:00:00+00:00,ladder,PEPE,sell,1,1,1,0,10,ladder take 0.8%\n",
        "2026-12-01T02:00:00+00:00,ladder,PEPE,sell,1,1,1,0,-183,лесенка: СТОП 5% от последнего добора\n",
        "2026-12-01T03:00:00+00:00,trend,PEPE,sell,1,1,1,0,-55,trend STOP\n"])
    xs = errcost.losses(tmp_path)
    assert [x["repeats"] for x in xs] == [0, 1, 0]          # 6% и 5% — один вид ошибки
    assert round(xs[1]["pct"], 4) == -0.0183
    text = errcost.block(tmp_path, "2026-12-01T00:00")
    assert "ПОВТОР (2-й раз" in text and "дороже 1% счёта" in text and "ladder −" not in text
    assert "бот за сутки дороже 2%" not in text              # 1.83% < 2%


def test_lookout_calls_center_on_big_loss_once(tmp_path):
    _journal(tmp_path, ["2026-12-01T02:00:00+00:00,ladder,PEPE,sell,1,1,1,0,-183,лесенка: СТОП\n"])
    lk = Lookout(tmp_path)
    now = 1_764_561_600 + 3 * 3600                          # 2026-12-01 03:00 UTC
    first = lk._cost(None, now)
    assert first and first[0][0].startswith("big_loss") and "−1" not in first[0][1]
    assert lk._cost(None, now + 300) == []


def test_loss_cap_closes_position(tmp_path, monkeypatch):
    from tradebot.crypto import pilot
    monkeypatch.setattr(pilot, "GOLD_SLOTS", 1)      # проверяем потолок убытка бота, не золотой стоп
    monkeypatch.setenv("BETA_CAP", "off")            # лонг $2000 = 20% счёта: потолок беты 15% (factor.room) урезал бы его
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    bot = e.bots[0]
    coin = bot.coins[0]
    e.prices = {c: 100.0 for c in e.all_coins}
    e.now = 3600
    e.account.fill(bot.name, coin, 20.0, 100.0, False, "тест")      # $2000 лонг
    eq = e.account.equity(e.prices)
    bot.loss_cap = 0.01
    e.on_bar(coin, Bar(3600, 100.0, 100.5, 99.0, 99.5), 60)          # −$20, меньше 1% счёта
    assert e.account.sleeves[bot.name].pos(coin).qty == 20.0
    e.on_bar(coin, Bar(3660, 99.5, 99.5, 90.0, 92.0), 60)            # уровень 1% счёта пробит
    assert e.account.sleeves[bot.name].pos(coin).qty == 0
    lost = e.account.sleeves[bot.name].realized
    assert abs(lost + 0.01 * eq) < 1.0
