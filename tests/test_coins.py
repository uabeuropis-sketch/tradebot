"""Больше данных на арене (29.11.2026): больше монет, быстрые копии на 15/5-мин свечах, база поведения монет."""
import math

from tradebot.crypto import arena, coinbook
from tradebot.crypto.arena import ARENA_BOTS, DESK_BASE, ArenaEngine, FastBreakoutBot, fast_tf
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.market import Bar

T0 = 1_700_000_000 - 1_700_000_000 % 86400


def test_arena_coin_pool_is_much_bigger(monkeypatch, tmp_path):
    monkeypatch.delenv("ARENA_EXTRA_COINS", raising=False)
    e = ArenaEngine(CryptoConfig(state_dir=tmp_path), persist=False)
    assert len(e.all_coins) >= 30 and {"DOT", "NEAR", "AAVE", "XRP"} <= set(e.all_coins)
    assert "PUMP" not in e.all_coins


def test_fast_copies_registered_with_own_label():
    for n in ("fastbo_m15", "fastbo_m5", "coin_m15", "flush_m15"):
        assert n in ARENA_BOTS
    assert DESK_BASE["fastbo_m15"] == "fastbo·15м" and DESK_BASE["coin_m15"] == "coin·15м"
    assert "flush_m15" not in DESK_BASE            # пролив и так минутный: метка обычная
    b = ARENA_BOTS["fastbo_m15"](["SOL"])
    assert b.tf_min == 15 and b.n == 8 and b.trail_r == 1.0


def test_fast_tf_calls_logic_on_15m_close():
    b = FastBreakoutBot(["SOL"], n=2)
    seen = []
    b.on_hour = lambda coin, hist, ctx: seen.append([x.t for x in hist])
    b.on_bar = lambda coin, bar, ctx: None
    fast_tf(b, 15)
    for i in range(45):                               # 45 минут = три 15-минутные свечи
        b.on_bar("SOL", Bar(T0 + 60 * i, 100, 101, 99, 100 + i), None)
    b.on_hour("SOL", [], None)                        # часовой вызов больше ничего не делает
    assert len(seen) == 3 and seen[-1] == [T0, T0 + 900, T0 + 1800]


def test_fast_copy_trades_in_arena(tmp_path, monkeypatch):
    monkeypatch.setenv("ARENA_EXTRA_COINS", "")
    e = ArenaEngine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path),
                    persist=False, bots=["fastbo_m5"])
    assert e.desk_base["fastbo_m5"] == "fastbo·5м"
    hist = [Bar(T0 + i * 3600 - 1500 * 3600, 100, 100.5, 99.5, 100) for i in range(1500)]
    for c in e.all_coins:
        e.seed_history(c, hist)
    t = T0
    for i in range(600):                               # 10 часов минуток: узкий коридор, потом рост
        p = 100 * (1 + 0.002 * math.sin(i / 3)) if i < 300 else 100 * (1 + 0.0004 * (i - 300))
        for c in e.all_coins:
            e.on_bar(c, Bar(t, p, p * 1.0005, p * 0.9995, p), 60)
        e.end_of_slice(1 / 60)
        t += 60
    assert not e.bot_errors.get("fastbo_m5")                          # код быстрой копии не падает
    b = e.bots[0]
    assert b.st["SOL"].get("box") is not None or "entry" in b.st["SOL"] or b.st["SOL"].get("day")


def test_coinbook_profile_and_text():
    rev = [{"coin": "SOL", "base": "grid", "r": "1.0" if i % 4 else "-0.5"} for i in range(40)]
    hist_tr = [{"coin": "DOGE", "base": "fastbo", "r": "-0.6"} for _ in range(80)]
    bars = [Bar(T0 + i * 3600, 100, 101, 99, 100 + (i % 5)) for i in range(400)]
    btc = [Bar(T0 + i * 3600, 100, 101, 99, 100 + (i % 7)) for i in range(400)]
    rows = coinbook.profile(rev, hist_tr, {"SOL": bars, "BTC": btc, "AAVE": bars[:10]})
    by = {r["coin"]: r for r in rows}
    assert by["SOL"]["verdict"] == "торгуется хорошо" and by["SOL"]["best"].startswith("grid")
    assert by["DOGE"]["verdict"] == "торгуется плохо"
    assert by["AAVE"]["verdict"] == "мало данных" and by["AAVE"]["hours"] == 10
    assert by["SOL"]["atr_pct"] > 0 and by["SOL"]["btc_corr"] is not None and by["SOL"]["gaps"] == 0
    txt = coinbook.text(rows)
    assert "🪙 Монеты арены: 4" in txt and "SOL: торгуется хорошо" in txt


def test_coinbook_flags_gaps(tmp_path):
    bars = [Bar(T0 + i * 3600 * (2 if i > 300 else 1), 100, 101, 99, 100) for i in range(330)]
    r = coinbook.profile([], [], {"XYZ": bars})[0]
    assert r["gaps"] >= 6 and "ликвидность" in r["verdict"]
    (tmp_path / "tradedb").mkdir()
    assert coinbook.write(tmp_path, {"XYZ": bars}) and (tmp_path / "tradedb" / "coins.json").exists()


def test_trainer_takes_only_coins_with_full_history(tmp_path, monkeypatch):
    from tradebot.crypto import lab
    monkeypatch.setenv("ARENA_EXTRA_COINS", "DOT,NEAR,AAVE")
    for c, n in (("BTC", 100), ("DOT", 95), ("NEAR", 50)):
        (tmp_path / f"{c}.csv").write_text("t,open,high,low,close\n" + "1,1,1,1,1\n" * n)
    assert lab._full_coins(str(tmp_path)) == ["DOT"]
    assert arena.ARENA_EXTRA_DEFAULT.count(",") >= 27
