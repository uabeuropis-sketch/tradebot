"""Карточка закрытой сделки на акциях (В-3) и память переписки ИИ."""
import csv
import importlib.util
import sys
from pathlib import Path

from tradebot.crypto import assistant, charts
from tradebot.stocks.engine import ORBBot, StockEngine

sys.path.insert(0, str(Path(__file__).parent))
from test_stocks import FakeAPI, ts  # noqa: E402


def _run_crypto():
    spec = importlib.util.spec_from_file_location("run_crypto", Path(__file__).parents[1] / "scripts/run_crypto.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_closed_stock_trade_becomes_chart_job(tmp_path):
    api = FakeAPI()
    api.px["SPY"] = 730.0
    e = StockEngine(api, tmp_path, bots=[ORBBot("orb_4x", "Пробой 4x", 4)])
    e.start()
    bot = e.bots[0]
    assert e.trade(bot, "SPY", -8, "пробой вниз", stop=733.4)
    assert e.sleeves["orb_4x"].pos["SPY"]["fills"][0]["action"] == "открыта"
    api.px["SPY"] = 733.8
    assert e.trade(bot, "SPY", 8, "стоп $733.40")
    assert len(e.charts) == 1 and not any("закрыл шорт" in x for x in e.events)
    j = e.charts[0]
    assert j["side"] == "шорт" and j["stop"] == 733.4
    sm = charts.summary(j["fills"], j["side"])
    assert round(sm["result"], 2) == round(-3.8 * 8, 2) and sm["closed"]


def test_stock_bars_and_render():
    rc = _run_crypto()
    api = FakeAPI()
    t0 = ts(1, 9, 30)
    api.minute["SPY"] = [(t0 + i * 60, 730 + i * .01, 730.2 + i * .01, 729.8 + i * .01, 730.1 + i * .01)
                         for i in range(120)]
    from datetime import datetime, timezone
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")  # noqa: E731
    fills = [{"time_utc": iso(t0 + 600), "action": "открыта", "price": "730.4", "usd": "5843", "fee": "0",
              "reason": "пробой вниз"},
             {"time_utc": iso(t0 + 3600), "action": "закрыта", "price": "733.8", "usd": "5870", "fee": "0",
              "result_usd": "-27.2", "avg_entry": "730.4", "reason": "стоп"}]
    job = {"coin": "SPY", "fills": fills}
    bars = rc.stock_bars(api, job)
    assert len(bars) == 24 and bars[1].t - bars[0].t == 300
    png = charts.render(bars, "SPY", "Акции · тест", fills, "шорт", 733.4, None, None, 300)
    assert png[:4] == b"\x89PNG"


def test_stocks_trades_text(tmp_path):
    f = tmp_path / "trades.csv"
    with f.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time_utc", "bot", "symbol", "qty", "price", "pnl", "reason"])
        w.writerow(["2026-11-30T15:10:00+00:00", "orb_4x", "SPY", -8, "730.43", "0.00", "пробой вниз"])
        w.writerow(["2026-11-30T17:51:00+00:00", "orb_4x", "SPY", 8, "733.845", "-27.32", "стоп"])
    t = assistant.stocks_trades_text(tmp_path)
    assert "продал 8 по $730.43" in t and "итог -27.32$" in t
    assert "пока нет" in assistant.stocks_trades_text(tmp_path / "нет")


def test_history_text_same_person(tmp_path):
    with (tmp_path / "chat.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time_utc", "role", "from", "kind", "text", "answer"])
        w.writerow(["2026-11-30T17:50:00+00:00", "owner", "Stan", "текст", "как акции?", "Если нужны детали — передам"])
        w.writerow(["2026-11-30T17:55:00+00:00", "partner", "Siarhei", "текст", "привет", "привет"])
        w.writerow(["2026-11-30T17:56:00+00:00", "owner", "Stan", "группа", "болтовня", ""])
    h = assistant.history_text(tmp_path, "Stan")
    assert "как акции?" in h and "передам" in h and "Siarhei" not in h and "болтовня" not in h
    assert assistant.history_text(tmp_path, "") == ""
