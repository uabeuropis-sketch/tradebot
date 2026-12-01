"""1.12.2026: адаптивный портфель на арене — быстрый режим, разворот закрывает позицию против рынка,
ширина рынка (BTC + доля монет), страховщик группы. Основной портфель не меняется."""
from tradebot.crypto import strategies as S
from tradebot.crypto.arena import ADAPT_GROUPS, ARENA_BOTS, HedgeBot, adapt_names
from tradebot.crypto.market import Bar
from tradebot.crypto.paper import PaperAccount
from tradebot.crypto.strategies import Ctx, GridBot, LadderBot


def _hist(n, slope, start=100.0):
    out, px = [], start
    for i in range(n):
        o = px
        px *= 1 + slope
        out.append(Bar(1_700_000_000 + i * 3600, o, max(o, px), min(o, px), px))
    return out


def _acc(names):
    return PaperAccount({n: 10_000.0 for n in names}, 0.0004, 0.0012, 0.0005)


def test_main_bots_unchanged_by_default():
    assert LadderBot(["SOL"]).reg_fast is None and GridBot(["SOL"]).flip_close is False


def test_groups_registered_on_four_speeds():
    assert set(ADAPT_GROUPS) == {1, 5, 15, 60}
    for tf, names in ADAPT_GROUPS.items():
        assert names[-1] == f"hedge_a{tf}" and all(n in ARENA_BOTS for n in names)
    assert "ladder_a1" in adapt_names()


def test_regime_flip_closes_short_and_turns_long():
    S.BREADTH.clear()
    b = LadderBot(["SOL"])
    b.name, b.reg_fast, b.flip_close = "ladder_x", (72, 24), True
    acc = _acc(["ladder_x"])
    acc.fill("ladder_x", "SOL", -1.0, 100.0, True, "старый шорт")
    up = _hist(200, 0.004)
    ctx = Ctx(acc, {"SOL": up[-1].close}, 1.0, True, up[-1].t)
    b.on_hour("SOL", up, ctx)
    assert acc.sleeves["ladder_x"].pos("SOL").qty == 0          # шорт против рынка закрыт сразу
    assert b.st["SOL"]["dir"] == 1                              # дальше — в сторону рынка


def test_breadth_market_turn_overrides_single_coin():
    S.BREADTH.clear()
    S.BREADTH["k"] = {"coins": {"A": 1, "B": 1, "C": 1, "D": -1}, "btc": 1}
    assert S.market_signal("k") == 1
    S.BREADTH["k"]["btc"] = -1                                  # без BTC-лидера поворота рынка нет
    assert S.market_signal("k") == 0
    b = GridBot(["D"])
    b.name, b.reg_fast, b.breadth_key = "grid_x", (72, 24), "k"
    S.BREADTH["k"] = {"coins": {"A": 1, "B": 1, "C": -1}, "btc": 1}
    down = _hist(200, -0.004)
    assert b._fast_regime(down, "D") == -1                      # вверх только 2 из 4: рынок не повернул, слушаем монету
    S.BREADTH["k"]["coins"].update({"E": 1, "F": 1, "G": 1})
    assert b._fast_regime(down, "D") == 1                       # 5 из 7 и BTC вверх: рынок повернул — он главнее
    S.BREADTH.clear()


def test_hedge_opens_against_group_skew_and_exits():
    acc = _acc(["grid_g", "hedge_g"])
    acc.fill("grid_g", "BTC", -0.2, 100.0, True, "шорт группы")   # перекос группы −$20
    h = HedgeBot(group=["grid_g"], window_min=60, thr=0.03)
    h.name = "hedge_g"
    t0 = 1_700_000_040
    for i, px in enumerate([100.0, 101.0, 102.0, 103.5]):
        bar = Bar(t0 + i * 60, px, px, px, px)
        h.on_bar("BTC", bar, Ctx(acc, {"BTC": px}, 1.0, True, bar.t))
    assert acc.sleeves["hedge_g"].pos("BTC").qty > 0               # BTC +3.5% против шорта — страховка в лонг
    bar = Bar(t0 + 300, 101.0, 101.0, 101.0, 101.0)                # рывок выдохся: стоп на половине порога
    h.on_bar("BTC", bar, Ctx(acc, {"BTC": 101.0}, 1.0, True, bar.t))
    assert acc.sleeves["hedge_g"].pos("BTC").qty == 0


def test_seed_fast_history_after_restart():
    from tradebot.crypto.arena import seed_fast
    b = ARENA_BOTS["grid_a15"](["SOL"])
    bars = [Bar(1_700_000_000 + i * 900, 1, 1, 1, 1) for i in range(120)]
    seed_fast(b, "SOL", bars)
    seed_fast(b, "SOL", bars[-10:])                               # повтор не дублирует свечи
    assert len(b._fast_buf["SOL"][0]) == 120


def test_ladder_add_brake_blocks_adds_into_impulse():
    b = LadderBot(["SOL"], add_brake=2.0)
    b.name = "ladder"
    acc = _acc(["ladder"])
    b.st["SOL"] = {"d": -1, "k": 0, "n0": 100.0, "next": 102.0, "last": 100.0}
    hist = _hist(30, 0.0005)[:-5] + _hist(5, 0.02, start=101.0)  # последние 4 часа резкий рост против шорта
    ctx = Ctx(acc, {"SOL": hist[-1].close}, 1.0, True, hist[-1].t)
    b.on_hour("SOL", hist, ctx)
    assert b.st["SOL"]["brake_until"] > ctx.now
    assert LadderBot(["SOL"]).add_brake == 0.0                    # основной бот без тормоза
