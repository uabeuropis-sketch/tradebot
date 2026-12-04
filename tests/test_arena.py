"""Арена агрессивных ботов: свои счета, свой тормоз, стопы, контроль «монетка», не мешает основному портфелю."""
import math

import pytest

from tradebot.crypto.arena import ARENA_BOTS, ArenaEngine, CoinFlipBot, FastBreakoutBot
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar
from tradebot.crypto.panel import handle

T0 = 1_700_000_000 - 1_700_000_000 % 86400


@pytest.fixture(autouse=True)
def _no_extra_coins(monkeypatch):
    monkeypatch.setenv("ARENA_EXTRA_COINS", "")       # в тестах свечи только SOL и ETH


def cfg(tmp_path):
    return CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path)


def wave(n, base=100.0, amp=0.08, t0=T0):
    return [Bar(t0 + i * 3600, *(lambda p: (p, p * 1.006, p * 0.994, p))(base * (1 + amp * math.sin(i / 7))))
            for i in range(n)]


def run(e, bars, a=1400, b=1900):
    for c in e.all_coins:
        e.seed_history(c, bars[c][:a])
    for i in range(a, b):
        for c in e.all_coins:
            e.on_bar(c, bars[c][i], 3600)
        e.end_of_slice(1)


def test_each_bot_has_own_10k_account(tmp_path):
    e = ArenaEngine(cfg(tmp_path), persist=False)
    from tradebot.crypto.arena import retired
    assert set(e.account.sleeves) == set(ARENA_BOTS) - retired()   # 1.12: снятые копии не запускаются
    assert all(s.capital == pytest.approx(10_000) for s in e.account.sleeves.values())
    assert e.cfg.state_dir == tmp_path / "arena"
    assert e.cfg.no_conflict is False          # это разные счета, встречные позиции между ними не конфликт
    assert e.cfg.leverage <= 4.0               # потолок кода не обходится


def test_replay_runs_and_table(tmp_path):
    e = ArenaEngine(cfg(tmp_path), persist=False)
    run(e, {"SOL": wave(1900), "ETH": wave(1900, base=2000)})
    assert all(s.equity(e.prices) > 0 for s in e.account.sleeves.values())
    t = e.table()
    assert "Монетка" in t and "Пирамида" in t
    assert e.rebalance() == "арена: без ребаланса"
    assert sum(s.capital for s in e.account.sleeves.values()) == pytest.approx(10_000 * len(e.account.sleeves))  # не переливается


def test_save_load_roundtrip(tmp_path):
    e = ArenaEngine(cfg(tmp_path))
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    e.account.fill("flush", "SOL", 3, e.prices["SOL"], maker=False, reason="t")
    e.end_of_slice(1)
    e2 = ArenaEngine(cfg(tmp_path))
    assert e2.load()
    assert e2.account.sleeves["flush"].positions["SOL"].qty == pytest.approx(3)
    assert (tmp_path / "arena" / "state.json").exists()
    assert not (tmp_path / "state.json").exists()     # основной счёт не тронут


def test_risk_sizing_and_stop(tmp_path):
    e = ArenaEngine(cfg(tmp_path), persist=False, bots=["fastbo"])
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    bot = e.bots[0]
    ctx = e._ctx("fastbo", "SOL")
    px = e.prices["SOL"]
    usd = bot.size_usd(ctx, px, px * 0.99)                   # стоп 1% → риск 1% счёта = позиция ~$10 000 (или потолок)
    assert usd == pytest.approx(min(10_000, bot.alloc(ctx) * ctx.mult), rel=0.02)
    assert bot.enter("SOL", 1, px, px * 0.99, px * 1.02, ctx, "тест")
    loss_bar = Bar(e.now, px, px, px * 0.98, px * 0.985)
    bot.manage("SOL", loss_bar, ctx)
    assert e.account.sleeves["fastbo"].pos("SOL").qty == 0
    assert bot.st["SOL"]["losses"] == 1


def test_fast_breakout_pauses_after_3_stops(tmp_path):
    e = ArenaEngine(cfg(tmp_path), persist=False, bots=["fastbo"])
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    bot: FastBreakoutBot = e.bots[0]
    bot.on_stop("SOL", e._ctx(), 3)
    assert bot.st["SOL"]["cool_until"] > e.now


def test_bot_brake_halves_risk_then_pauses(tmp_path):
    e = ArenaEngine(cfg(tmp_path), persist=False)
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    s = e.account.sleeves["pyramid"]
    s.realized = -2_500
    e.end_of_slice(1)
    assert e.bots[0].risk_mult == 0.5 and "pyramid" not in e.bot_paused
    s.realized = -4_000
    e.end_of_slice(1)
    assert "pyramid" in e.bot_paused
    assert "dca" not in e.bot_paused            # другие боты продолжают


def test_coin_flip_is_reproducible():
    assert CoinFlipBot._rnd("SOL", 123) == CoinFlipBot._rnd("SOL", 123)
    assert CoinFlipBot._rnd("SOL", 123) != CoinFlipBot._rnd("ETH", 123)


def test_main_engine_unchanged_and_panel_arena(tmp_path):
    main = Engine(cfg(tmp_path), persist=False)
    assert set(main.account.sleeves) == {"ladder", "grid", "breakout", "trend"}
    assert "/arena" in handle(main, "/help", {})
    assert "выключена" in handle(main, "/arena", {})
    main.arena = ArenaEngine(cfg(tmp_path), persist=False)
    for c in main.arena.all_coins:
        main.arena.seed_history(c, wave(1500))
    assert "Арена" in handle(main, "/arena", {}, viewer=True)


def test_bot_peak_survives_restart(tmp_path):
    """Тормоз бота меряется от его пика: после перезапуска сервиса пик не должен сбрасываться."""
    e = ArenaEngine(cfg(tmp_path))
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    e.account.sleeves["pyramid"].realized = 5_000          # бот вырос до $15 000
    e.end_of_slice(1)
    e.account.sleeves["pyramid"].realized = 1_500          # отдал часть: −23% от пика → риск вдвое
    e.end_of_slice(1)
    e2 = ArenaEngine(cfg(tmp_path))
    assert e2.load()
    assert e2.bot_peak["pyramid"] == pytest.approx(15_000, rel=0.01)
    assert e2.bots[0].risk_mult == 0.5


def test_trailing_stop_locks_profit(tmp_path):
    e = ArenaEngine(cfg(tmp_path), persist=False, bots=["flush"])
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    bot = e.bots[0]
    bot.trail_r = 1.0
    ctx = e._ctx("flush", "SOL")
    px = e.prices["SOL"]
    assert bot.enter("SOL", 1, px, px * 0.99, px * 1.10, ctx, "тест")
    bot.manage("SOL", Bar(e.now, px, px * 1.03, px, px * 1.03), ctx)       # ушли на +3 риска
    r = bot.st["SOL"]["r"]
    assert bot.st["SOL"]["stop"] == pytest.approx(px * 1.03 - r, rel=1e-6)  # стоп подтянут на 1 риск ниже лучшей цены
    bot.manage("SOL", Bar(e.now, px * 1.03, px * 1.03, px * 1.01, px * 1.01), ctx)   # откат
    assert e.account.sleeves["flush"].pos("SOL").qty == 0
    assert e.account.sleeves["flush"].realized > 0                         # прибыль сохранена


def test_stall_exit_takes_profit(tmp_path):
    e = ArenaEngine(cfg(tmp_path), persist=False, bots=["fastbo"])
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    bot = e.bots[0]
    bot.stall_h, bot.stall_min_r = 6, 0.5
    ctx = e._ctx("fastbo", "SOL")
    px = e.prices["SOL"]
    assert bot.enter("SOL", 1, px, px * 0.99, px * 1.10, ctx, "тест")
    bot.manage("SOL", Bar(e.now, px, px * 1.01, px, px * 1.01), ctx)
    e.now += 7 * 3600
    ctx = e._ctx("fastbo", "SOL")
    bot.manage("SOL", Bar(e.now, px * 1.008, px * 1.009, px * 1.007, px * 1.008), ctx)
    assert e.account.sleeves["fastbo"].pos("SOL").qty == 0


def test_shadows_registered_with_protection_attrs():
    from tradebot.crypto.arena import ARENA_BOTS, SHADOW_BASE
    b = ARENA_BOTS["flush_trail"](["SOL"])
    assert b.name == "flush_trail" and b.trail_r == 1.0
    assert SHADOW_BASE["flush_trail"] == "flush"


def test_extra_coins_only_on_arena(tmp_path, monkeypatch):
    monkeypatch.setenv("ARENA_EXTRA_COINS", "XRP,LINK")
    e = ArenaEngine(cfg(tmp_path), persist=False)
    assert {"XRP", "LINK"} <= set(e.all_coins)
    assert "XRP" not in Engine(cfg(tmp_path), persist=False).all_coins


def test_param_copies_keep_risk():
    from tradebot.crypto.arena import ARENA_BOTS
    for n in ("fastbo_n4", "flush3", "pyramid120", "dca24", "grid1", "trend_fast"):
        b = ARENA_BOTS[n](["SOL"])
        assert b.name == n
        assert getattr(b, "risk", 0.01) <= 0.01


def test_copy_gets_base_open_limit(tmp_path):
    e = ArenaEngine(cfg(tmp_path), persist=False)
    assert e.brain._open_limit("grid1") == 40 and e.brain._open_limit("orig_grid") == 40
    assert e.brain._open_limit("coin") == 10


def test_open_limit_scales_with_coins(tmp_path, monkeypatch):
    monkeypatch.setenv("ARENA_EXTRA_COINS", "XRP,ADA,AVAX,LINK,LTC,SUI,BTC,DOGE,PEPE,BNB")
    monkeypatch.setenv("ARENA_RETIRED", "")      # dca24 снят 02.12, проверяем механику лимита
    e = ArenaEngine(cfg(tmp_path), persist=False)
    n = len(next(b for b in e.bots if b.name == "dca24").coins)
    assert n >= 12 and e.brain._open_limit("dca24") >= 40      # 20 на 6 монет → вдвое на 12


def test_frequent_pause_cleared_on_load(tmp_path):
    e = ArenaEngine(cfg(tmp_path))
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    e.bot_paused["dca"] = "автопауза мозга: слишком частые заявки"
    e.bot_paused["coin"] = "тормоз: -35% от своего пика"
    e.end_of_slice(1)
    e2 = ArenaEngine(cfg(tmp_path))
    assert e2.load()
    assert "dca" not in e2.bot_paused and "coin" in e2.bot_paused


def test_fill_carries_stop_and_target(tmp_path):
    e = ArenaEngine(cfg(tmp_path), persist=False, bots=["fastbo"])
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    got = []
    e.account.on_fill = got.append
    bot = e.bots[0]
    ctx = e._ctx("fastbo", "SOL")
    px = e.prices["SOL"]
    assert bot.enter("SOL", 1, px, px * 0.99, px * 1.02, ctx, "тест")
    bot.manage("SOL", Bar(e.now, px, px, px * 0.98, px * 0.985), ctx)
    close = got[-1]
    assert close["stop"] == pytest.approx(px * 0.99, rel=1e-3) and close["target"] == pytest.approx(px * 1.02, rel=1e-3)


def test_max_side_open_limits_same_direction_entries():
    from tradebot.crypto.arena import RiskBot
    from tradebot.crypto.paper import Position

    class Acc:
        last_filled = True

        def __init__(self):
            self.sleeves = {"x": type("S", (), {"positions": {"A": Position(qty=1, avg=1), "B": Position(qty=2, avg=1)},
                                                "equity": lambda self, p: 10_000})()}
            self.calls = 0

        def fill(self, *a, **k):
            self.calls += 1
            return 1.0
    b = RiskBot(["A", "B", "C"])
    b.name, b.max_side_open = "x", 2
    ctx = type("C", (), {"account": Acc(), "prices": {}, "now": 0, "mult": 4})()
    assert b.enter("C", 1, 1.0, 0.99, 1.02, ctx, "лонг") is False and ctx.account.calls == 0


def test_breakeven_only_after_move_in_our_favour():
    """30.11 (утренний разбор): безубыток включался и при ходе ПРОТИВ нас (abs), стоп подтягивался к входу,
    и обычный стоп помечался «СТОП (безубыток)» (PEPE −81$). Теперь только при ходе в нашу сторону."""
    from tradebot.crypto.arena import RiskBot
    from tradebot.crypto.market import Bar
    from tradebot.crypto.paper import PaperAccount
    acc = PaperAccount({"fastbo": 10_000.0}, 0.0, 0.0, 0.0)
    acc.fill("fastbo", "SOL", 10.0, 100.0, True, "вход")
    b = RiskBot(["SOL"])
    b.name = "fastbo"
    b.st["SOL"] = {"d": 1, "entry": 100.0, "stop": 95.0, "take": 120.0, "r": 5.0, "best": 100.0, "tbest": 0}
    ctx = type("C", (), {"account": acc, "prices": {}, "now": 0, "mult": 1})()
    b.manage("SOL", Bar(0, 96.0, 96.5, 95.5, 96.4), ctx, be_r=0.0001)   # отскок вверх ниже входа
    assert not b.st["SOL"].get("be") and b.st["SOL"]["stop"] == 95.0
    b.manage("SOL", Bar(3600, 100.0, 106.0, 100.0, 105.0), ctx, be_r=1.0)  # +1R в нашу сторону
    assert b.st["SOL"]["be"] and b.st["SOL"]["stop"] > 100.0


def test_grid_pair_both_sides_ignores_regime():
    """30.11 (Р-6): пара копий сетки «всегда лонг» и «всегда шорт» не смотрит на режим рынка."""
    from tradebot.crypto.arena import ARENA_BOTS, SHADOW_BASE
    from tradebot.crypto.market import Bar
    down = [Bar(i * 3600, 100 - i * 0.5, 100 - i * 0.5, 100 - i * 0.5, 100 - i * 0.5) for i in range(150)]
    up = [Bar(i * 3600, 50 + i * 0.5, 50 + i * 0.5, 50 + i * 0.5, 50 + i * 0.5) for i in range(150)]
    lo, sh = ARENA_BOTS["grid_long"](["SOL"]), ARENA_BOTS["grid_short"](["SOL"])
    for hist in (down, up):
        lo.on_hour("SOL", hist, None)
        sh.on_hour("SOL", hist, None)
        assert lo.st["SOL"]["want"] == 1 and sh.st["SOL"]["want"] == -1
    assert SHADOW_BASE.get("grid_long") == "orig_grid" or "orig_grid" in ARENA_BOTS


def test_fastbo_btc_gate_blocks_entries_unless_btc_falls():
    """30.11: тень fastbo_btcdown входит только в шорт и только когда режим BTC «падает»."""
    from types import SimpleNamespace

    from tradebot.crypto.arena import ARENA_BOTS
    from tradebot.crypto.market import Bar
    from tradebot.crypto.paper import PaperAccount
    b = ARENA_BOTS["fastbo_btcdown"](["BTC", "SOL"])
    acc = PaperAccount({b.name: 10_000.0}, 0.0, 0.0, 0.0)
    ctx = SimpleNamespace(account=acc, prices={"SOL": 100.0}, mult=1, can_open=True, now=1_796_000_000)
    b.st["SOL"] = {"box": [101.0, 99.0], "reg": -1}
    b.btc_reg = 1                                              # BTC растёт — шорт не открываем
    b.on_bar("SOL", Bar(ctx.now, 99.5, 99.6, 98.0, 98.2), ctx)
    assert not acc.sleeves[b.name].pos("SOL").qty
    b.btc_reg = -1                                             # BTC падает — шорт по пробою вниз
    b.on_bar("SOL", Bar(ctx.now, 99.5, 99.6, 98.0, 98.2), ctx)
    assert acc.sleeves[b.name].pos("SOL").qty < 0
    b2 = ARENA_BOTS["fastbo_btcdown"](["SOL"])
    b2.st["SOL"], b2.btc_reg = {"box": [101.0, 99.0], "reg": 1}, -1
    acc2 = PaperAccount({b2.name: 10_000.0}, 0.0, 0.0, 0.0)
    b2.on_bar("SOL", Bar(ctx.now, 100.5, 102.0, 100.4, 101.8), SimpleNamespace(**{**vars(ctx), "account": acc2}))
    assert not acc2.sleeves[b2.name].pos("SOL").qty           # лонги выключены


def _trend(n, base, up_until, t0=T0):
    """Плавный рост до up_until, потом плавное падение — без проливов и пробоев."""
    out, p = [], base
    for i in range(n):
        p *= 1.002 if i < up_until else 0.998
        out.append(Bar(t0 + i * 3600, p, p * 1.001, p * 0.999, p))
    return out


def test_standby_idle_bot_trades_market_side_and_flips(tmp_path, monkeypatch):
    """01.12 «на обучении работать должен весь депозит»: бот без позиций 6+ ч дежурит по стороне рынка,
    при развороте закрывает против рынка и открывает в новую сторону; контроль «монетка» не дежурит."""
    monkeypatch.setenv("REGIME_BOOK", "off")       # проверяем другой механизм; книга режимов — test_regime_book
    import tradebot.crypto.arena as ar
    monkeypatch.setattr(ar, "STANDBY_COINS", ["BTC", "ETH"])
    monkeypatch.setattr(ar, "STANDBY_MAX_COIN", 99)          # лимит «одна ставка» — свой тест
    c = CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], state_dir=tmp_path)
    e = ArenaEngine(c, persist=False, bots=["flush", "coin"])
    flush = next(b for b in e.bots if b.name == "flush")
    flush.on_hour = lambda *a, **k: None               # своих сигналов нет — бот простаивает
    bars = {"BTC": _trend(1700, 60_000, 1500), "ETH": _trend(1700, 3_000, 1500)}
    run(e, bars, 1400, 1420)
    sb = e.standby.get("flush", {})
    assert set(sb) == {"BTC", "ETH"} and all(v["d"] == 1 for v in sb.values())
    assert "BTC" not in flush.coins and "ETH" not in flush.coins      # правила бота дежурную позицию не трогают
    assert flush.guard_stop("BTC", 1.0) == pytest.approx(sb["BTC"]["stop"])   # у позиции есть стоп
    assert not e.standby.get("coin")
    eq = e.account.sleeves["flush"].equity(e.prices)
    risk = sum(abs(e.account.sleeves["flush"].pos(k).qty) * v["entry"] * ar.STANDBY_STOP for k, v in sb.items())
    assert risk <= 0.021 * eq                          # риск ≤ 1% счёта на позицию
    assert "Дежурство" in e.table()
    for i in range(1420, 1700):                        # рынок развернулся вниз
        for k in e.all_coins:
            e.on_bar(k, bars[k][i], 3600)
        e.end_of_slice(1)
    sb = e.standby.get("flush", {})
    assert sb and all(v["d"] == -1 for v in sb.values())
    sl = e.account.sleeves["flush"]
    assert sl.wins + sl.losses >= 2                    # лонги закрыты при развороте (сделки посчитаны)


def test_standby_survives_restart_and_returns_coin(tmp_path, monkeypatch):
    monkeypatch.setenv("REGIME_BOOK", "off")       # проверяем другой механизм; книга режимов — test_regime_book
    import tradebot.crypto.arena as ar
    monkeypatch.setattr(ar, "STANDBY_COINS", ["BTC"])
    monkeypatch.setattr(ar, "STANDBY_MAX_COIN", 99)          # лимит «одна ставка» — свой тест
    c = CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], state_dir=tmp_path)
    e = ArenaEngine(c, bots=["flush", "coin"])
    next(b for b in e.bots if b.name == "flush").on_hour = lambda *a, **k: None
    bars = {"BTC": _trend(1500, 60_000, 1500), "ETH": _trend(1500, 3_000, 1500)}
    run(e, bars, 1400, 1410)
    assert "BTC" in e.standby.get("flush", {})
    e.save()
    e2 = ArenaEngine(c, bots=["flush", "coin"])
    assert e2.load()
    f2 = next(b for b in e2.bots if b.name == "flush")
    assert "BTC" in e2.standby["flush"] and "BTC" not in f2.coins
    e2._sb_close(f2, "BTC", e2.prices.get("BTC", 60_000), "тест")
    assert "BTC" in f2.coins and not e2.account.sleeves["flush"].pos("BTC").qty


def test_standby_off_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("ARENA_STANDBY", "off")
    c = CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], state_dir=tmp_path)
    e = ArenaEngine(c, persist=False, bots=["flush", "coin"])
    next(b for b in e.bots if b.name == "flush").on_hour = lambda *a, **k: None
    run(e, {"BTC": _trend(1500, 60_000, 1500), "ETH": _trend(1500, 3_000, 1500)}, 1400, 1420)
    assert not any(e.standby.values())

def test_scalp_trades_on_5min_with_limit_and_stop(tmp_path):
    e = ArenaEngine(cfg(tmp_path), persist=False, bots=["scalp"])
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    bot = e.bots[0]
    assert bot.name == "scalp" and bot.tf_min == 5
    t = e.now - e.now % 300 + 300
    for i in range(900):                                   # 15 часов минутных свечей: рост + колебания 1,5%
        for c in e.all_coins:
            p = 100 * (1 + 0.0004 * i / 6) * (1 + 0.0075 * math.sin(i / 9))
            e.on_bar(c, Bar(t + i * 60, p, p * 1.0006, p * 0.9994, p), 60)
        if i % 60 == 59:
            e.end_of_slice(1)
    sl = e.account.sleeves["scalp"]
    assert sl.wins + sl.losses > 0                          # сделки были
    for c, s in bot.st.items():                             # у каждой открытой позиции есть стоп (золотое правило)
        if sl.pos(c).qty:
            assert s.get("stop")


def test_carry_collects_real_funding_and_exits(tmp_path):
    from tradebot.crypto import crowd
    crowd._snap.clear(); crowd._oi_hist.clear(); crowd._f_hist.clear()
    e = ArenaEngine(cfg(tmp_path), persist=False, bots=["carry"])
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    bot = e.bots[0]
    assert bot.live is False
    bot.last_h = None                                      # час старта уже прошёл в движке
    sl = e.account.sleeves["carry"]
    eq0 = sl.equity(e.prices)
    t = e.now
    for i in range(72):                                    # 3 дня фандинга SOL +30% годовых
        crowd.update({"SOL": {"funding_1h": 0.30 / 8760, "funding_ann": 0.30, "oi_usd": 1}}, t - (71 - i) * 3600)
    bot.on_hour("SOL", [], e._ctx("carry", "SOL"))
    assert "SOL" in bot.book and "ETH" not in bot.book
    for i in range(1, 25):                                 # сутки держим: получаем фандинг
        e.now = t + i * 3600
        crowd.update({"SOL": {"funding_1h": 0.30 / 8760, "funding_ann": 0.30, "oi_usd": 1}}, e.now)
        bot.on_hour("SOL", [], e._ctx("carry", "SOL"))
    assert sl.equity(e.prices) > eq0 - 1e-9 or bot.book["SOL"]["got"] > 0
    assert bot.book["SOL"]["got"] > 0
    for i in range(25, 50):                                # фандинг ушёл в минус — выходим
        e.now = t + i * 3600
        crowd.update({"SOL": {"funding_1h": -0.05 / 8760, "funding_ann": -0.05, "oi_usd": 1}}, e.now)
        bot.on_hour("SOL", [], e._ctx("carry", "SOL"))
    assert "SOL" not in bot.book and sl.wins + sl.losses == 1
    assert not any(p.qty for p in sl.positions.values())   # позиций в счёте нет — ноги в книге капсулы


def test_basis_converges_and_exits(tmp_path):
    from tradebot.crypto import derivs
    e = ArenaEngine(cfg(tmp_path), persist=False, bots=["basis"])
    for c in e.all_coins:
        e.seed_history(c, wave(1500))
    bot = e.bots[0]
    bot.last_h = None
    exp = e.now + 30 * 86400
    state = {"b": 0.01}
    from datetime import datetime, timezone
    d = datetime.fromtimestamp(exp, timezone.utc)
    name = f"BTC-{d.day}{['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'][d.month - 1]}{d.year % 100}"
    bot.fetch = lambda cur: derivs.parse_deribit_futures(
        [{"instrument_name": name, "mark_price": 100 * (1 + state["b"]), "estimated_delivery_price": 100}], e.now) \
        if cur == "BTC" else []
    bot.on_hour("BTC", [], e._ctx("basis", "BTC"))
    assert "BTC" in bot.book                                   # 1% за ~30 дней ≈ 12% годовых — вход
    sl = e.account.sleeves["basis"]
    state["b"] = 0.0005
    e.now += 3600
    bot.on_hour("BTC", [], e._ctx("basis", "BTC"))
    assert "BTC" not in bot.book and sl.wins == 1 and sl.realized > 0


def test_checkup_copies_grid_rfast_and_trend_rangeoff():
    """01.12 полный чекап: сетка в боковике по своей монете, тренд в боковике без новых входов."""
    g = ARENA_BOTS["grid_rfast"](["SOL", "ETH"])
    up = wave(300, amp=0.0)
    for i, b in enumerate(up):                       # цена растёт последние сутки — выше EMA 3 дня
        up[i] = Bar(b.t, *(lambda p: (p, p * 1.001, p * 0.999, p))(100 * (1 + 0.002 * max(0, i - 250))))
    assert g.desk == 0 and g.range_mode == "fast" and g._range_side(up) == 1
    t = ARENA_BOTS["trend_rangeoff"](["SOL", "ETH"])
    assert t.desk == 0 and t.range_off


def test_standby_obeys_regime_book(tmp_path, monkeypatch):
    """02.12 (Р-9): дежурство не обходит мозг. Нейтральные/сетка/лесенка не дежурят вовсе; тренд дежурит только
    если книга и план мозга пускают его вход (01.12 17 разных ботов стали близнецами на одних дежурных лонгах)."""
    import tradebot.crypto.arena as ar
    from tradebot.crypto import regime_book
    monkeypatch.setattr(ar, "STANDBY_COINS", ["BTC", "ETH"])
    c = CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], state_dir=tmp_path)
    e = ArenaEngine(c, persist=False, bots=["flush", "carry", "trend_cap"])
    for b in e.bots:
        b.on_hour = lambda *a, **k: None
    assert not e._standby_ok(next(b for b in e.bots if b.name == "flush"))
    assert not e._standby_ok(next(b for b in e.bots if b.name == "carry"))
    assert e._standby_ok(next(b for b in e.bots if b.name == "trend_cap"))
    monkeypatch.setattr(regime_book, "refuse", lambda *a, **k: "книга режимов: боковик")
    run(e, {"BTC": _trend(1500, 60_000, 1500), "ETH": _trend(1500, 3_000, 1500)}, 1400, 1420)
    assert not any(e.standby.values())
    monkeypatch.setattr(regime_book, "refuse", lambda *a, **k: "")
    run(e, {"BTC": _trend(1500, 60_000, 1500), "ETH": _trend(1500, 3_000, 1500)}, 1420, 1440)
    assert e.standby.get("trend_cap") and not e.standby.get("flush") and not e.standby.get("carry")


def test_grid_flip_closes_lots_when_btc_filter_holds_against(tmp_path, monkeypatch):
    """02.12 grid_flip (вызов №107): фильтр BTC против стороны сетки 2+ ч — лоты закрыты, сетка идёт по рынку."""
    c = CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], state_dir=tmp_path)
    e = ArenaEngine(c, persist=False, bots=["grid_flip"])
    b = e.bots[0]
    assert b.mkt_flip_h == 2.0
    e.prices = {"BTC": 60_000.0, "ETH": 3_000.0}
    e.account.fill("grid_flip", "ETH", 0.1, 3_000.0, True, "тест: лот")
    b.st["ETH"] = {"lots": [[3_000.0, 0.1]], "side": 1, "want": 1}
    monkeypatch.setattr(e.brain, "_btc_side", lambda coin: (-1, "BTC падает"))
    e.now = T0
    e._grid_flip_hour()
    assert e.account.sleeves["grid_flip"].pos("ETH").qty > 0        # час — ещё держим
    e.now = T0 + 2 * 3600
    e._grid_flip_hour()
    assert not e.account.sleeves["grid_flip"].pos("ETH").qty and b.st["ETH"]["want"] == -1
    from types import SimpleNamespace
    b.on_hour("ETH", [], SimpleNamespace())
    assert b.st["ETH"]["want"] == -1                                 # пока фильтр стоит — по нему


def test_arena_pods_platform_ticks(tmp_path, monkeypatch):
    """02.12 ошибка: второй end_of_slice (дежурство) затёр первый — платформа капсул не считалась с 01.12."""
    c = CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], state_dir=tmp_path)
    e = ArenaEngine(c, persist=False, bots=["flush"])
    called = []
    monkeypatch.setattr(e, "_pods_hour", lambda: called.append(1))
    e.end_of_slice(1)
    assert called


def test_trend_part_takes_half_at_one_atr_then_breakeven(tmp_path):
    """02.12 (вызов №124): тень тренда забирает половину на +1 ATR, остаток со стопом в безубыток."""
    from types import SimpleNamespace
    c = CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], state_dir=tmp_path)
    e = ArenaEngine(c, persist=False, bots=["trend_part"])
    b = e.bots[0]
    acc = e.account
    acc.fill("trend_part", "ETH", 1.0, 100.0, True, "тест: вход")
    b.st["ETH"] = {"entry": 100.0, "atr": 2.0, "sig": 1}
    ctx = SimpleNamespace(account=acc, prices={"ETH": 101.0}, mult=1, can_open=True, now=T0)
    b.on_bar("ETH", Bar(T0, 100.5, 102.5, 100.4, 102.2), ctx)
    assert acc.sleeves["trend_part"].pos("ETH").qty == pytest.approx(0.5)
    b.on_bar("ETH", Bar(T0 + 60, 101.0, 101.0, 100.1, 100.15), ctx)     # откат к безубытку — остаток закрыт
    assert not acc.sleeves["trend_part"].pos("ETH").qty


def test_scalp_max_two_positions_one_side(tmp_path):
    """02.12: скальп не держит больше 2 позиций в одну сторону — связанные альты одним ходом выбивают все."""
    from types import SimpleNamespace
    c = CryptoConfig(coins=["BTC", "ETH", "SOL", "XRP", "DOGE"], trend_coins=["BTC", "ETH"], state_dir=tmp_path)
    e = ArenaEngine(c, persist=False, bots=["scalp"])
    b = e.bots[0]
    b = getattr(b, "inner", b)
    px = {"BTC": 60_000.0, "ETH": 3_000.0, "SOL": 70.0, "XRP": 0.5, "DOGE": 0.06}
    ctx = SimpleNamespace(account=e.account, prices=px, mult=1, can_open=True, now=T0)
    got = [b.enter(k, 1, v, v * 0.997, v * 1.004, ctx, "тест", maker=True) for k, v in px.items()]
    assert sum(bool(x) for x in got) == 2
    assert b.enter("XRP", -1, 0.5, 0.5015, 0.498, ctx, "тест", maker=True)     # другая сторона — можно


def test_grid_tpatr_takes_profit_at_two_atr(tmp_path):
    """02.12 grid_tpatr: цель лота — меньшее из шага 2% и 2 часовых диапазонов."""
    from types import SimpleNamespace
    c = CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], state_dir=tmp_path)
    e = ArenaEngine(c, persist=False, bots=["grid_tpatr"])
    b = e.bots[0]
    assert b.tp_atr == 2.0
    acc = e.account
    acc.fill("grid_tpatr", "ETH", 1.0, 100.0, True, "тест: лот")
    b.st["ETH"] = {"lots": [[100.0, 1.0]], "side": 1, "want": 1, "nb": 98.0, "atr": 0.4}   # 2 ATR = 0.8 < 2%
    ctx = SimpleNamespace(account=acc, prices={"ETH": 100.9}, mult=1, can_open=True, now=T0)
    b.on_bar("ETH", Bar(T0, 100.1, 100.95, 100.05, 100.9), ctx)
    assert not acc.sleeves["grid_tpatr"].pos("ETH").qty            # закрыт на +0.8, а не ждал +2


def test_edge_bot_buys_bottom_of_range_with_stop_beyond_edge(tmp_path):
    """02.12 «край коридора»: в коридоре 7 дней у дна — лонг к середине, стоп за краем, риск 1% счёта."""
    from tradebot.crypto.arena import EdgeBot
    e = ArenaEngine(cfg(tmp_path), persist=False, bots=["edge"])
    bars = wave(400, amp=0.05)                       # коридор ±5%: ширина ~10%, ход за 7 дней мал
    for c in e.all_coins:
        e.seed_history(c, bars)
    bot = e.bots[0]
    assert isinstance(bot, EdgeBot) and bot.range_exempt and bot.desk == 0
    hs = bars[-168:]
    lo, hi = min(b.low for b in hs), max(b.high for b in hs)
    low = lo * 1.01
    for c in e.all_coins:
        e.on_bar(c, Bar(e.now + 3600, low, low * 1.001, low * 0.999, low), 3600)
    e.end_of_slice(1)
    s, q = bot.st["SOL"], e.account.sleeves["edge"].pos("SOL").qty
    assert q > 0 and s["d"] == 1
    assert s["stop"] < lo and s["take"] == pytest.approx((hi + lo) / 2, rel=0.02)
    assert abs(s["entry"] - s["stop"]) * q <= 0.0101 * 10_000            # риск до стопа ≤ 1% счёта бота
    assert bot.guard_stop("SOL", q) == pytest.approx(s["stop"])          # золотое правило: стоп виден дублёру
    for c in e.all_coins:                                                # середина коридора — новых входов нет
        e.account.close("edge", c, (hi + lo) / 2, "тест")
    bot.st["SOL"].pop("cool_until", None)
    mid = (hi + lo) / 2
    for c in e.all_coins:
        e.on_bar(c, Bar(e.now + 3600, mid, mid * 1.001, mid * 0.999, mid), 3600)
    e.end_of_slice(1)
    assert e.account.sleeves["edge"].pos("SOL").qty == 0


def test_edge_bot_skips_trend():
    from tradebot.crypto.arena import EdgeBot
    b = EdgeBot(["SOL"])
    trend = [Bar(T0 + i * 3600, p, p * 1.002, p * 0.998, p) for i, p in enumerate(100 * 1.001 ** k for k in range(300))]
    b.on_hour("SOL", trend, None)
    assert "box" not in b.st["SOL"]                  # +35% за 300 ч — не коридор


def test_grid_edge_side_by_place_in_range():
    from tradebot.crypto.strategies import GridBot
    g = GridBot(["SOL"])
    g.range_mode = "edge"
    bars = wave(300, amp=0.05)
    i_low = min(range(200, 300), key=lambda i: bars[i].close)
    i_high = max(range(200, 300), key=lambda i: bars[i].close)
    assert g._range_side(bars[:i_low + 1], "SOL") == 1
    assert g._range_side(bars[:i_high + 1], "SOL") == -1


def test_standby_one_bet_cap_and_reentry_after_stop(tmp_path, monkeypatch):
    """04.12 (разбор суток): дежурство — одна ставка на монету. Не больше STANDBY_MAX_COIN дежурных позиций на монету
    на всю арену, первым место получает бот с меньшим числом сделок (двойники набирают выборку). После стопа дежурства
    в ту же сторону — не таймер, а подтверждение хода: цена снова за входом выбитой позиции (и после перезапуска)."""
    monkeypatch.setenv("REGIME_BOOK", "off")
    import tradebot.crypto.arena as ar
    monkeypatch.setattr(ar, "STANDBY_COINS", ["BTC"])
    monkeypatch.setattr(ar, "STANDBY_MAX_COIN", 2)
    c = CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], state_dir=tmp_path)
    names = ["flush", "flush3", "flush6"]
    e = ArenaEngine(c, bots=names + ["coin"])
    for b in e.bots:
        if b.name in names:
            b.on_hour = lambda *a, **k: None
    e.account.sleeves["flush"].wins = 50                       # старая копия с выборкой — в очередь последней
    bars = {"BTC": _trend(1500, 60_000, 1500), "ETH": _trend(1500, 3_000, 1500)}
    run(e, bars, 1400, 1403)                                   # коротко: до безубытка дежурства (+3%) не дойти
    on_duty = [n for n in names if "BTC" in e.standby.get(n, {})]
    assert sorted(on_duty) == ["flush3", "flush6"]             # третий в запасе: одна ставка — один лимит
    sb = e.standby["flush3"]["BTC"]
    low = sb["stop"] * 0.99
    e.on_bar("BTC", Bar(int(e.now) + 60, sb["stop"] * 1.001, sb["stop"] * 1.001, low, low), 60)
    assert "BTC" not in e.standby.get("flush3", {}) and e.sb_cool.get("BTC", {}).get("d") == 1
    left = sum(1 for n in names if "BTC" in e.standby.get(n, {}))
    e._standby_hour()
    assert sum(1 for n in names if "BTC" in e.standby.get(n, {})) == left   # цена ниже входа — лонг не повторяем
    e.save()
    e2 = ArenaEngine(c, bots=names + ["coin"])
    assert e2.load() and e2.sb_cool.get("BTC") == e.sb_cool["BTC"]
    e.prices["BTC"] = sb["entry"] * 1.002                      # ход подтвердился: цена снова выше входа
    assert e._sb_room("BTC", 1) and "BTC" not in e.sb_cool     # место снова открыто, условие снято
