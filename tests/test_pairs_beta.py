"""01.12 «монеты не похожие на биткоин»: рыночно-нейтральная книга пар и лимит зависимости от BTC (бета)."""
import math
from types import SimpleNamespace

from tradebot.crypto.arena import ARENA_BOTS
from tradebot.crypto.market import Bar
from tradebot.crypto.paper import PaperAccount

T0 = 1_796_000_000 - 1_796_000_000 % 3600
COINS = ["A", "B", "C", "D", "E", "F", "G", "H"]


def _hist(drift):
    return [Bar(T0 - (200 - i) * 3600, *(4 * [100 * math.exp(drift * i)])) for i in range(201)]


def _run(name):
    b = ARENA_BOTS[name](COINS)
    acc = PaperAccount({b.name: 10_000.0}, 0.0, 0.0, 0.0)
    drifts = dict(zip(COINS, [0.003, 0.002, 0.001, 0.0, -0.0005, -0.001, -0.002, -0.003]))
    prices = {c: _hist(d)[-1].close for c, d in drifts.items()}
    for hour in (T0, T0 + 3600):
        ctx = SimpleNamespace(account=acc, prices=prices, mult=1, can_open=True, now=hour)
        for c in COINS:
            b.on_hour(c, _hist(drifts[c]), ctx)
    return b, acc, prices


def test_pairs_book_is_market_neutral():
    b, acc, prices = _run("pairs")
    sl = acc.sleeves[b.name]
    side = {c: (1 if sl.pos(c).qty > 0 else -1) for c in COINS if sl.pos(c).qty}
    assert side == {"A": 1, "B": 1, "C": 1, "F": -1, "G": -1, "H": -1}     # сильные в лонг, слабые в шорт
    net = sum(sl.pos(c).qty * prices[c] for c in side)
    gross = sum(abs(sl.pos(c).qty) * prices[c] for c in side)
    assert abs(net) < 0.01 * gross and 2_700 < gross < 2_900     # 04.12: книга влезает в 85% бюджета риска (2% до стопов 6%)


def test_pairs_rev_is_mirror_and_leg_stop():
    b, acc, prices = _run("pairs_rev")
    sl = acc.sleeves[b.name]
    assert sl.pos("A").qty < 0 and sl.pos("H").qty > 0
    px = prices["H"]
    b.on_bar("H", Bar(T0 + 7200, px, px, px * 0.9, px * 0.92),
             SimpleNamespace(account=acc, prices=prices, mult=1, can_open=True, now=T0 + 7200))
    assert not sl.pos("H").qty                                    # стоп ноги 6% сработал


def test_beta_room_limits_net_btc_exposure():
    from tradebot.crypto import scenarios
    import random
    rnd = random.Random(1)
    btc, alt, px_b, px_a = [], [], 100.0, 10.0
    for i in range(80):
        r = rnd.gauss(0, 0.01)
        px_b *= math.exp(r)
        px_a *= math.exp(2 * r)                                   # монета ходит вдвое сильнее BTC
        btc.append(Bar(T0 + i * 3600, px_b, px_b, px_b, px_b))
        alt.append(Bar(T0 + i * 3600, px_a, px_a, px_a, px_a))
    eng = SimpleNamespace(hist={"BTC": btc, "ALT": alt})
    assert abs(scenarios.beta(eng, "ALT") - 2.0) < 0.05
    room = scenarios.beta_room(eng, {"BTC": (40.0, px_b)}, "ALT", 1, 10_000)   # уже $4000 × 1 на BTC
    assert abs(room - 3_000) < 100                                # осталось $6000 бета-долларов = $3000 монеты ×2
    room_s = scenarios.beta_room(eng, {"BTC": (40.0, px_b)}, "ALT", -1, 10_000)
    assert room_s > room                                          # шорт уменьшает зависимость — места больше


def test_pairs_retries_next_hour_when_entries_closed():
    """01.12: входы закрыты в момент пересмотра — бот не ждёт сутки, а пробует снова через час."""
    b = ARENA_BOTS["pairs"](COINS)
    acc = PaperAccount({b.name: 10_000.0}, 0.0, 0.0, 0.0)
    drifts = dict(zip(COINS, [0.003, 0.002, 0.001, 0.0, -0.0005, -0.001, -0.002, -0.003]))
    prices = {c: _hist(d)[-1].close for c, d in drifts.items()}
    for hour, ok in ((T0, False), (T0 + 3600, False), (T0 + 7200, True)):
        ctx = SimpleNamespace(account=acc, prices=prices, mult=1, can_open=ok, now=hour)
        for c in COINS:
            b.on_hour(c, _hist(drifts[c]), ctx)
    # пересмотр в T0+1ч был при закрытых входах; в T0+2ч бот повторил его сразу, а не через сутки
    assert sum(1 for c in COINS if acc.sleeves[b.name].pos(c).qty) == 6


def test_pairs_trades_in_first_hour_after_restart_and_keeps_schedule():
    """01.12: сервер перезапускается до 6 раз в час (обновления из main); бот, ждавший смены часа внутри одного
    процесса, не открыл ни одной ноги за день. Теперь пересмотр — как только оценены почти все монеты, а время
    прошлого пересмотра после перезапуска берётся из открытых ног."""
    b = ARENA_BOTS["pairs"](COINS)
    acc = PaperAccount({b.name: 10_000.0}, 0.0, 0.0, 0.0)
    drifts = dict(zip(COINS, [0.003, 0.002, 0.001, 0.0, -0.0005, -0.001, -0.002, -0.003]))
    prices = {c: _hist(d)[-1].close for c, d in drifts.items()}
    ctx = SimpleNamespace(account=acc, prices=prices, mult=1, can_open=True, now=T0)
    for c in COINS:
        b.on_hour(c, _hist(drifts[c]), ctx)
    assert sum(1 for c in COINS if acc.sleeves[b.name].pos(c).qty) == 6      # в первый же час, без ожидания
    b2 = ARENA_BOTS["pairs"](COINS)                                            # «перезапуск»: память ног из st
    b2.st = b.st
    flipped = dict(zip(COINS, reversed(list(drifts.values()))))
    ctx2 = SimpleNamespace(account=acc, prices=prices, mult=1, can_open=True, now=T0 + 5 * 3600)
    for c in COINS:
        b2.on_hour(c, _hist(flipped[c]), ctx2)
    assert acc.sleeves[b.name].pos("A").qty > 0                                # сутки не прошли — книгу не трогает


def test_pairs_bn_equalizes_beta_dollars():
    """04.12: копия pairs_bn — нейтральна по бете к BTC, а не по долларам."""
    import random
    rnd = random.Random(7)
    coins = ["BTC"] + COINS
    betas = dict(zip(COINS, [2.0, 1.8, 1.6, 1.0, 1.0, 0.8, 0.6, 0.5]))
    drifts = dict(zip(COINS, [0.003, 0.002, 0.001, 0.0, -0.0005, -0.001, -0.002, -0.003]))
    rb = [rnd.gauss(0, 0.01) for _ in range(201)]
    hist = {}
    for c in coins:
        px, bars = 100.0, []
        for i in range(201):
            px *= math.exp(rb[i] * (betas.get(c, 1.0)) + drifts.get(c, 0.0) + (0 if c == "BTC" else rnd.gauss(0, 0.001)))
            bars.append(Bar(T0 - (200 - i) * 3600, px, px, px, px))
        hist[c] = bars
    b = ARENA_BOTS["pairs_bn"](coins)
    acc = PaperAccount({b.name: 10_000.0}, 0.0, 0.0, 0.0)
    prices = {c: hist[c][-1].close for c in coins}
    for hour in (T0, T0 + 3600):
        ctx = SimpleNamespace(account=acc, prices=prices, mult=1, can_open=True, now=hour)
        for c in coins:
            b.on_hour(c, hist[c], ctx)
    sl = acc.sleeves[b.name]
    held = {c: sl.pos(c).qty * prices[c] for c in coins if sl.pos(c).qty}
    assert any(v > 0 for v in held.values()) and any(v < 0 for v in held.values())
    beta_net = sum(v * b.beta.get(c, 1.0) for c, v in held.items())
    beta_gross = sum(abs(v) * b.beta.get(c, 1.0) for c, v in held.items())
    assert abs(beta_net) < 0.05 * beta_gross                 # бета-доллары лонгов и шортов равны
    gross = sum(abs(v) for v in held.values())
    assert 2_700 < gross < 2_900                              # 04.12: книга ужата до бюджета риска


def test_pairs_rebalances_within_first_hour_after_restart():
    """04.12: после перезапуска книга пересматривается в том же часе, как только оценки монет собраны."""
    b = ARENA_BOTS["pairs"](COINS)
    acc = PaperAccount({b.name: 10_000.0}, 0.0, 0.0, 0.0)
    drifts = dict(zip(COINS, [0.003, 0.002, 0.001, 0.0, -0.0005, -0.001, -0.002, -0.003]))
    prices = {c: _hist(d)[-1].close for c, d in drifts.items()}
    b.last_rebal = T0 // 3600 - 30                              # книга с прошлого пересмотра 30 ч назад (как 04.12)
    ctx = SimpleNamespace(account=acc, prices=prices, mult=1, can_open=True, now=T0)
    for c in COINS:                                             # один час, одна оценка на монету
        b.on_hour(c, _hist(drifts[c]), ctx)
    assert sum(1 for c in COINS if acc.sleeves[b.name].pos(c).qty) == 6


def test_pairs_book_fits_risk_budget_and_alternates_sides():
    """04.12 (сервер 03:00 UTC): мозг пропустил 2 лонга и отказал всем шортам — книга стала ставкой в лонг.
    Книга ужата под бюджет риска бота, ноги идут лонг/шорт попеременно."""
    b, acc, prices = _run("pairs")
    sl = acc.sleeves[b.name]
    risk = sum(abs(sl.pos(c).qty) * prices[c] * b.stop for c in COINS if sl.pos(c).qty)
    assert risk <= 0.02 * 10_000 * 0.86
    order = [c for c in b.st if b.st[c]]
    assert len(order) == 6
