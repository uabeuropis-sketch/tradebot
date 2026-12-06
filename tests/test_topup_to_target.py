"""05.12 аудитор и чекапы (H7: медиана позиций тренда ядра — 4% цели): позиции, открытые до 565 старым размером,
доводятся до цели по риску счёта при живом сигнале — ребаланс к цели по волатильности, как у CTA-фондов."""
from tradebot.crypto import arena  # noqa: F401  (arena первой: bear и arena импортируют друг друга)
from tradebot.crypto.bear import CtaTrendBot
from tradebot.crypto.market import Bar
from tradebot.crypto.paper import PaperAccount
from tradebot.crypto.strategies import Ctx
from test_fees import _trend_signal


def test_trend_small_position_topped_up_to_target_once(monkeypatch):
    monkeypatch.setenv("LEARNING_MODE", "off")
    bot, acc, hist, t, p = _trend_signal(closed=True)
    bot.risk_acct = 0.01
    s = bot.st["X"]
    acc.fill("trend", "X", -10.0 / p, p, False, "старый размер")
    s["entry"] = p
    atr = s.get("atr") or p * 0.02
    ctx = Ctx(acc, {"X": p}, 1.0, True, t)
    target, _ = bot._cap_by_stop(ctx, p, p + bot.stop_atr * atr, float("inf"))
    assert bot._topup("X", hist, ctx, -1, atr, p, [], acc.sleeves["trend"].pos("X").qty)
    have = abs(acc.sleeves["trend"].pos("X").qty) * p
    assert have >= 0.9 * target                                     # доведена до цели, не сверх неё
    assert have <= target * 1.01
    assert not bot._topup("X", hist, Ctx(acc, {"X": p}, 1.0, True, t + 3600), -1, atr, p, [],
                          acc.sleeves["trend"].pos("X").qty)        # не чаще раза в 4 ч и уже у цели
    monkeypatch.setenv("TOPUP", "off")
    s.pop("topup_t", None)
    acc.fill("trend", "X", have * 0.9 / p, p, False, "урезали")
    assert not bot._topup("X", hist, Ctx(acc, {"X": p}, 1.0, True, t + 5 * 3600), -1, atr, p, [],
                          acc.sleeves["trend"].pos("X").qty)        # флаг выкл — как было


def _cta(monkeypatch):
    monkeypatch.setenv("LEARNING_MODE", "off")
    b = CtaTrendBot(["X"], side=0, risk=0.01)
    b.name, b.family = "cta", "trend"
    acc = PaperAccount({"cta": 10_000.0}, 0.0002, 0.00055, 0.0)
    return b, acc


def _hist(n=1300, step=-0.002, px=100.0):
    out = []
    for i in range(n):
        px *= 1 + step + (0.003 if i % 2 else -0.003)
        out.append(Bar(i * 3600, px, px * 1.004, px * 0.996, px))
    return out


def test_cta_core_position_rebalanced_to_target(monkeypatch):
    b, acc = _cta(monkeypatch)
    h = _hist()
    p = h[-1].close
    t = h[-1].t + 3600
    acc.fill("cta", "X", -10.0 / p, p, False, "старый размер")
    b.st["X"].update(d=-1, entry=p, stop=p * 1.15, take=p * 0.1, r=p * 0.15)
    ctx = Ctx(acc, {"X": p}, 1.0, True, t)
    b.on_hour("X", h, ctx)
    q = acc.sleeves["cta"].pos("X").qty
    stop = b.st["X"]["stop"]
    target = b.size_usd(Ctx(acc, {"X": p}, 1.0, True, t), p, stop)
    assert q < 0 and abs(q) * p >= 0.9 * target > 100                # $10 → цель
    n = abs(q)
    b.on_hour("X", h, Ctx(acc, {"X": p}, 1.0, True, t + 3600))
    assert abs(acc.sleeves["cta"].pos("X").qty) == n                 # раз в 4 ч


def test_cta_arena_copy_not_topped_up(monkeypatch):
    b, acc = _cta(monkeypatch)
    b.name = "cta_ls"                                                 # копия арены: риск от рукава, без ребаланса
    acc = PaperAccount({"cta_ls": 10_000.0}, 0.0002, 0.00055, 0.0)
    h = _hist()
    p = h[-1].close
    acc.fill("cta_ls", "X", -10.0 / p, p, False, "старый размер")
    b.st["X"].update(d=-1, entry=p, stop=p * 1.15, take=p * 0.1, r=p * 0.15)
    b.on_hour("X", h, Ctx(acc, {"X": p}, 1.0, True, h[-1].t + 3600))
    assert abs(acc.sleeves["cta_ls"].pos("X").qty) * p < 11


def test_breakout_position_topped_up_when_regime_agrees(monkeypatch):
    from tradebot.crypto.strategies import BreakoutBot
    monkeypatch.setenv("LEARNING_MODE", "off")
    b = BreakoutBot(["X"])
    b.risk_acct = 0.01
    acc = PaperAccount({"breakout": 10_000.0}, 0.0002, 0.00055, 0.0)
    h = _hist(200)
    p = h[-1].close
    acc.fill("breakout", "X", -10.0 / p, p, False, "старый размер")
    b.st["X"].update(reg=-1, hh2=p * 1.05)
    b._topup_brk("X", h, Ctx(acc, {"X": p}, 1.0, True, h[-1].t + 3600))
    have = abs(acc.sleeves["breakout"].pos("X").qty) * p
    assert 0.9 * 0.01 * 10_000 / 0.05 <= have <= 1.01 * 0.01 * 10_000 / 0.05
    b.st["X"].update(reg=1, topup_t=0)                                # режим против позиции — не доводим
    acc.fill("breakout", "X", have * 0.9 / p, p, False, "урезали")
    q = acc.sleeves["breakout"].pos("X").qty
    b._topup_brk("X", h, Ctx(acc, {"X": p}, 1.0, True, h[-1].t + 9 * 3600))
    assert acc.sleeves["breakout"].pos("X").qty == q


def test_breakout_topup_target_ignores_tight_protective_stop(monkeypatch):
    """05.12 сервер: стоп пробоя в прибыли в 1% от цены давал цель $19–23 тыс. на монету — цель по волатильности
    и не больше 30% счёта на монету."""
    from tradebot.crypto.strategies import BreakoutBot
    monkeypatch.setenv("LEARNING_MODE", "off")
    b = BreakoutBot(["X"])
    b.risk_acct = 0.01
    acc = PaperAccount({"breakout": 10_000.0}, 0.0002, 0.00055, 0.0)
    h = _hist(200)
    p = h[-1].close
    acc.fill("breakout", "X", -10.0 / p, p, False, "старый размер")
    b.st["X"].update(reg=-1, hh2=p * 1.003)                            # защитный стоп в 0,3% от цены
    b._topup_brk("X", h, Ctx(acc, {"X": p}, 1.0, True, h[-1].t + 3600))
    have = abs(acc.sleeves["breakout"].pos("X").qty) * p
    assert 100 < have <= 0.3 * acc.equity({"X": p}) * 1.01
