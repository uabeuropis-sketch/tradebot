"""05.12 (Центр): новый бот при продолжении счёта прогревается сразу, а не ждёт закрытия часа (engine.warm_cold)."""
import math

from tradebot.crypto.arena import PyramidBot
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar

T0 = 1_700_000_000 - 1_700_000_000 % 86400


def wave(n, base=100.0):
    return [Bar(T0 + i * 3600, *(lambda p: (p, p * 1.006, p * 0.994, p))(base * (1 - 0.0002 * i + 0.03 * math.sin(i / 7))))
            for i in range(n)]


class Spy:
    def __init__(self, name, st):
        self.name, self.coins, self.st, self.calls = name, ["SOL"], st, []

    def on_hour(self, coin, hist, ctx):
        self.calls.append(ctx.can_open)


def test_warm_cold_arms_new_bot_without_opening(tmp_path):
    e = Engine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path), persist=False)
    bars = wave(1400)
    e.hist["SOL"] = bars
    e.prices["SOL"] = bars[-1].close
    e.now = bars[-1].t + 3600
    new, armed = Spy("new_bot", {"SOL": {}}), Spy("old_bot", {"SOL": {"atr": 1.0}})
    pb = PyramidBot(["SOL"])
    pb.name = "pyramid"
    e.bots += [new, armed, pb]
    warmed = e.warm_cold("SOL")
    assert "new_bot" in warmed and "old_bot" not in warmed
    assert new.calls == [False]                    # входы на старом часе запрещены
    assert armed.calls == []                       # бот с состоянием не трогаем
    assert pb.st["SOL"].get("atr")                 # пирамида сразу с индикаторами (раньше ждала часа)
    assert not e.account.sleeves.get("pyramid") or not e.account.sleeves["pyramid"].positions
