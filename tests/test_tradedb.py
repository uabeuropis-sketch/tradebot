"""База закрытых сделок для разборов и моделей (29.11.2026)."""
import csv
from datetime import datetime, timezone
import json

from tradebot.crypto import tradedb
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar


def _eng(tmp_path, hours=250):
    e = Engine(CryptoConfig(coins=["SOL", "BTC"], trend_coins=["SOL"], state_dir=tmp_path), persist=True)
    t0 = 1_764_000_000 - 1_764_000_000 % 3600
    for c, k in (("SOL", 0.1), ("BTC", 1.0)):
        e.hist[c] = [Bar(t0 + i * 3600, 100 + i * k, 101 + i * k, 99 + i * k, 100.5 + i * k) for i in range(hours)]
    e.now = t0 + 200 * 3600
    return e, t0


def _close_trade(e):
    e.account.fill("grid", "SOL", 2, 120.0, True, "грид: уровень 120")
    e.now += 5 * 3600
    e.account.fill("grid", "SOL", 1, 119.0, True, "грид: добор")
    e.now += 5 * 3600
    e.account.fill("grid", "SOL", -3, 122.0, True, "грид: продажа на +2%")


def test_close_writes_record_and_index(tmp_path):
    e, _ = _eng(tmp_path)
    _close_trade(e)
    files = list((tmp_path / "tradedb").glob("*/*.json"))
    assert len(files) == 1
    r = json.loads(files[0].read_text())
    assert r["coin"] == "SOL" and r["side"] == "лонг" and r["entries"] == 2 and r["hold_h"] == 10
    assert r["reason_in"] == "грид: уровень 120" and r["reason_out"].startswith("грид: продажа")
    assert r["pnl"] > 0 and r["inside"]["mfe_pct"] is not None
    assert r["context"]["btc_24h"] > 0 and r["context"]["atr_pct"] > 0
    assert len(r["bars_1h"]["before"]) >= 48 and r["bars_1h"]["after"] is None
    rows = list(csv.DictReader((tmp_path / "tradedb" / "index.csv").open()))
    assert len(rows) == 1 and rows[0]["id"] == r["id"] and rows[0]["base"] == "grid"
    assert e.charts and e.charts[0]["db"] == files[0]          # картинка из Telegram ляжет рядом


def test_png_and_after_bars(tmp_path):
    e, t0 = _eng(tmp_path)
    _close_trade(e)
    p = list((tmp_path / "tradedb").glob("*/*.json"))[0]
    tradedb.save_png(p, b"\x89PNGfake")
    assert p.with_suffix(".png").exists() and json.loads(p.read_text())["png"] == p.with_suffix(".png").name
    left = tradedb.fill_after([p], e.hist, int(e.now) + 3600)      # 24 ч ещё не прошло
    assert left == [p] and json.loads(p.read_text())["bars_1h"]["after"] is None
    assert tradedb.pending_after(tmp_path) == [p]
    left = tradedb.fill_after([p], e.hist, int(e.now) + 25 * 3600)
    r = json.loads(p.read_text())
    assert left == [] and len(r["bars_1h"]["after"]) == 24 and "best_pct" in r["after_exit"]
    assert tradedb.pending_after(tmp_path) == []


def test_open_only_writes_nothing_and_replay_off(tmp_path):
    e, _ = _eng(tmp_path)
    e.account.fill("grid", "SOL", 2, 120.0, True, "вход")
    assert not (tmp_path / "tradedb").exists()
    r = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path / "r"), persist=False)
    r.account.fill("grid", "SOL", 2, 100.0, True, "вход")
    r.account.fill("grid", "SOL", -2, 101.0, True, "выход")
    assert not (tmp_path / "r" / "tradedb").exists()


def test_export_copies_tradedb(tmp_path):
    from tradebot.crypto.export import copy_tradedb
    e, _ = _eng(tmp_path / "state")
    _close_trade(e)
    out = tmp_path / "out"
    w = copy_tradedb(tmp_path / "state", out)
    assert any(x.endswith(".json") for x in w) and "tradedb/main/index.csv" in w
    assert copy_tradedb(tmp_path / "state", out) == []        # второй раз копировать нечего


def test_close_hour_never_duplicates_hour(tmp_path):
    e, t0 = _eng(tmp_path, hours=10)
    last = e.hist["SOL"][-1]
    e._close_hour("SOL", Bar(last.t, 1, 2, 0.5, 1.5))          # тот же час ещё раз — заменить, не дублировать
    assert len(e.hist["SOL"]) == 10 and e.hist["SOL"][-1].close == 1.5
    e._close_hour("SOL", Bar(last.t - 7200, 1, 2, 0.5, 1.5))   # старый час — пропустить
    assert len(e.hist["SOL"]) == 10
    e._close_hour("SOL", Bar(last.t + 3600, 1, 2, 0.5, 1.5))
    assert len(e.hist["SOL"]) == 11 and len({b.t for b in e.hist["SOL"]}) == 11


def test_broken_bot_does_not_stop_others(tmp_path):
    e, _ = _eng(tmp_path)
    bad = next(b for b in e.bots if "SOL" in b.coins)
    others = [b for b in e.bots if b is not bad and "SOL" in b.coins]
    calls = []
    for b in others:
        orig = b.on_bar
        b.on_bar = (lambda o: (lambda c, bar, ctx: (calls.append(c), o(c, bar, ctx))))(orig)
    e.account.fill(bad.name, "SOL", 1, 120.0, True, "вход")

    def boom(*a):
        raise ValueError("сломался")
    bad.on_bar = boom
    last = e.hist["SOL"][-1]
    for i in range(3):
        e.on_bar("SOL", Bar(last.t + 3600 + 60 * i, 120, 121, 119, 120), 60)
    assert len(calls) == 3 * len(others)                      # остальные боты получили все свечи
    assert bad.name in e.bot_paused and e.account.sleeves[bad.name].positions["SOL"].qty == 0
    assert any("три ошибки кода" in x for x in e.events)


def test_legacy_position_without_open_row_gets_pct():
    """Аудит 01.12: позиция открыта до начала журнала — процент считаем по размеру на закрытии."""
    fills = [{"time_utc": "2026-12-01T03:22:00+00:00", "action": "закрыта", "side": "шорт", "usd": "1052.85",
              "price": "3.72e-06", "avg_entry": "3.53e-06", "result_usd": "-55.21", "fee": "0.5"}]
    rec = tradedb.build("62", "trend", "trend", "PEPE", fills, {}, 1_796_000_000)
    assert rec["pnl_pct"] == round(-55.21 / 1052.85, 5) and rec["usd_max"] == 1052.85


def test_ladder_excursion_uses_running_average():
    """1.12 (А-8667): шорт-лесенка ARB, цена всё время шла против позиции, 6 доборов, выход по времени в минус.
    Раньше «лучший ход» мерили от итоговой средней — выходило «была в плюсе +7%», которого не было."""
    from tradebot.crypto import tradedb
    from tradebot.crypto.market import Bar
    t0 = 1_796_054_340                                     # 30.11 14:19 UTC
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()
    fills = [{"time_utc": iso(t0), "action": "открыта", "side": "шорт", "usd": 98.3, "price": 0.10664, "avg_entry": 0.10664},
             {"time_utc": iso(t0 + 3 * 3600), "action": "добор", "side": "шорт", "usd": 147, "price": 0.1082, "avg_entry": 0.1076},
             {"time_utc": iso(t0 + 12 * 3600), "action": "добор", "side": "шорт", "usd": 1120, "price": 0.1166, "avg_entry": 0.11388},
             {"time_utc": iso(t0 + 24 * 3600), "action": "закрыта", "side": "шорт", "usd": 3232, "price": 0.116378,
              "avg_entry": 0.113884, "result_usd": -70.87, "fee": 1.62}]
    h0 = t0 - t0 % 3600
    px = [0.1067 + i * 0.0005 for i in range(25)]          # цена ровно растёт против шорта
    bars = [Bar(h0 + i * 3600, p, p * 1.002, p * 0.998, p) for i, p in enumerate(px)]
    rec = tradedb.build("8667", "dca24", "dca", "ARB", fills, {"ARB": bars}, t0 + 24 * 3600)
    ins = rec["inside"]
    assert ins["mfe_pct"] < 0.01                        # в плюсе почти не была (раньше было бы ≈ +6%)
    assert ins["mae_pct"] < -0.04 and ins["giveback_pct"] < 0.05


def test_fast_trade_inside_one_hour_has_no_false_best():
    """01.12 22:30 (ревизия, Т-62): быстрая копия вошла и вышла внутри одного часа. Пик часа мог быть до входа —
    раньше «лучший момент» брал весь хай свечи (+2%), хотя позиция в плюсе не была."""
    from tradebot.crypto import tradedb
    from tradebot.crypto.market import Bar
    h0 = 1_796_054_400
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()
    bars = [Bar(h0 - 3600, 100, 100.5, 99.5, 100), Bar(h0, 100, 102, 98.5, 99)]   # хай 102 в начале часа
    fills = [{"time_utc": iso(h0 + 1800), "action": "открыта", "side": "лонг", "usd": 100, "price": 100, "avg_entry": 100},
             {"time_utc": iso(h0 + 2400), "action": "закрыта", "side": "лонг", "usd": 99, "price": 99, "avg_entry": 100,
              "result_usd": -1, "fee": 0.04}]
    rec = tradedb.build("1", "grid_a5", "grid", "X", fills, {"X": bars}, h0 + 3600)
    assert rec["inside"]["mfe_pct"] <= 0 and rec["inside"]["mae_pct"] < -0.01
