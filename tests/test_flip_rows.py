"""04.12 (ревизия А-311096): переворот одной заявкой пишет в trades.csv две строки — закрытие своим объёмом и вход."""
import csv

import pytest

from tradebot.crypto import audit
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine


def test_flip_fill_writes_close_and_open_rows(tmp_path):
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=True)
    e.trade_alerts = "off"
    bot = e.bots[0].name
    e.account.fill(bot, "SOL", 0.5, 100.0, True, "вход лонг")
    e.account.fill(bot, "SOL", -2.5, 104.0, True, "переворот в шорт")
    rows = list(csv.DictReader((tmp_path / "trades.csv").open()))
    assert [(r["action"], r["side"]) for r in rows] == [("открыта", "лонг"), ("закрыта", "лонг"), ("открыта", "шорт")]
    close, new = rows[1], rows[2]
    assert float(close["usd"]) == pytest.approx(52.0) and float(new["usd"]) == pytest.approx(208.0)
    fee_all = 2.5 * 104.0 * e.account.maker
    assert float(close["fee"]) + float(new["fee"]) == pytest.approx(fee_all, abs=1e-3)
    assert float(close["result_usd"]) == pytest.approx(0.5 * 4.0 - float(close["fee"]), abs=0.01)
    # независимая ревизия сходится с записью закрытой сделки (раньше объём всей заявки давал чужой итог)
    assert not audit.check({"fills": rows[:2], "pnl": float(close["result_usd"]) - float(rows[0]["fee"])})["problems"]
    # паспорт новой позиции начинается со строки «открыта» шорт
    assert [r["id"] for r in e._position_fills(bot, "SOL")] == [new["id"]]
