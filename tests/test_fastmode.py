"""04.12 боевой режим мозга (fastmode.py), доля обучения в бюджете ИИ (think.py) и пульс-самочекап (pulse.py)."""
import json

from tradebot.crypto import fastmode, oversight, pulse, think
from tradebot.crypto.arena import ArenaEngine
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine

from tests.test_oversight import _trades


def _arena_in_cooldown(tmp_path):
    a = ArenaEngine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path))
    sd = a.cfg.state_dir
    sd.mkdir(parents=True, exist_ok=True)
    bot = a.bots[0].name
    _trades(sd / "trades.csv", [(f"2026-12-01T0{i}:00:00+00:00", bot, "SOL", "закрыта", -5) for i in range(5)])
    a.now = 1_800_000_000
    oversight.Oversight(tmp_path).tick([(a, "арена")], a.now)
    a.prices["SOL"] = 100.0
    return a, bot


def test_fast_mode_turns_cooldown_into_small_learning_bet(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_MODE", "fast")
    a, bot = _arena_in_cooldown(tmp_path)
    q, verdict, why = a.brain._check_open(bot, "SOL", 1.0, 100.0, False)
    assert verdict == "урезано" and 0 < q <= 0.25 + 1e-9 and "учебная ставка" in why
    assert a.fast_stat.get("пауза после серии") == 1


def test_careful_mode_keeps_refusal(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_MODE", "careful")
    a, bot = _arena_in_cooldown(tmp_path)
    q, _, why = a.brain._check_open(bot, "SOL", 1.0, 100.0, False)
    assert q == 0 and why == "пауза после серии убытков"


def test_live_money_forces_careful(monkeypatch):
    monkeypatch.setenv("BRAIN_MODE", "fast")
    monkeypatch.setenv("CRYPTO_MODE", "live")
    assert fastmode.mode() == "careful"
    monkeypatch.setenv("CRYPTO_MODE", "paper")
    monkeypatch.setenv("ALPACA_PAPER", "false")
    assert fastmode.mode() == "careful"
    monkeypatch.setenv("ALPACA_PAPER", "true")
    assert fastmode.mode() == "fast"


def test_hard_streak_still_blocks(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_MODE", "fast")
    a, bot = _arena_in_cooldown(tmp_path)
    a.loss_run = {bot: 12}
    q, _, why = a.brain._check_open(bot, "SOL", 1.0, 100.0, False)
    assert q == 0 and "даже учебной ставки нет" in why


def test_hard_rules_still_refuse_in_fast_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_MODE", "fast")
    a, bot = _arena_in_cooldown(tmp_path)
    a.paused = "тест"                                  # пауза портфеля — жёсткая
    q, _, _ = a.brain._check_open(bot, "SOL", 1.0, 100.0, False)
    assert q == 0
    a.paused = None
    a.day_start_equity = a.account.equity(a.prices) / 0.5   # день −50% — дневной лимит мозга жёсткий
    q, _, why = a.brain._check_open(bot, "SOL", 1.0, 100.0, False)
    assert q == 0 and "дневной лимит" in why


def test_main_core_only_by_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_MODE", "fast")
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    monkeypatch.delenv("BRAIN_FAST_MAIN", raising=False)
    assert not fastmode.applies(e, "grid")
    assert fastmode.applies(e, "sch_grid_short")
    monkeypatch.setenv("BRAIN_FAST_MAIN", "on")
    assert fastmode.applies(e, "grid")


def test_learning_share_caps_learning_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("THINK_LEARN_SHARE", "0.3")
    monkeypatch.setenv("THINK_BUDGET_USD", "4")             # тест про долю, не про базу бюджета
    th = think.Thinker(tmp_path, call=lambda s, u: ("{}", 0.0), persist=False)
    th._day(0)
    th.st["kinds"] = {"убыточная сделка": [10, 1.3]}      # обучение уже съело 1,3 из 4 (> 30%)
    th.busy = True                                        # без потока
    assert not th.ask("убыточная сделка", "k1", "случай", 3600 * 20)
    assert th.ask("план режима", "k2", "случай", 3600 * 20)


def test_pulse_tracks_pnl_and_acts_on_red(tmp_path, monkeypatch):
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    p = pulse.Pulse(tmp_path)
    eq = [10_000.0]
    monkeypatch.setattr(p, "_equity", lambda eng: eq[0])
    monkeypatch.setattr("tradebot.crypto.autocheck.items",
                        lambda sd, eng, now: [{"code": "Т4", "name": "загрузка капитала", "ok": False, "detail": "в рынке 8%"},
                                              {"code": "Т1", "name": "версия", "ok": True, "detail": "ok"}])
    t0 = 1_800_000_000
    for i in range(62):
        eq[0] = 10_000 + i
        msgs = p.step(e, t0 + i * 60)
        if i == 0:
            assert msgs and "Т4" in msgs[0]
        elif i < 30:
            assert not msgs                               # повтор пункта — не чаще раза в 30 мин
    d = json.loads((tmp_path / "pulse.json").read_text())
    assert d["pnl_30m"] == 30 and d["pnl_60m"] == 60
    assert d["reds"][0]["code"] == "Т4" and d["mode"] in ("fast", "careful")
    assert (tmp_path / "pulse_log.csv").read_text().count("Т4") >= 2


def test_plan_side_is_soft_but_plan_coin_is_hard(tmp_path, monkeypatch):
    from tradebot.crypto import regime_book
    monkeypatch.setenv("BRAIN_MODE", "fast")
    a, bot = _arena_in_cooldown(tmp_path)
    a.cooldown = {}
    a.loss_run = {}
    monkeypatch.setattr(regime_book, "refuse", lambda e, b, c=None, q=0.0: f"план мозга: {b} сейчас только шорт (тест)")
    q, verdict, why = a.brain._check_open(bot, "SOL", 1.0, 100.0, False)
    assert verdict == "урезано" and "учебная ставка" in why, why
    assert a.fast_stat.get("план: сторона") == 1
    monkeypatch.setattr(regime_book, "refuse", lambda e, b, c=None, q=0.0: f"план мозга: SOL не в плане {b} (тест)")
    q, _, why = a.brain._check_open(bot, "SOL", 1.0, 100.0, False)
    assert q == 0 and why.startswith("план мозга: SOL не в плане")


def test_pulse_brake_reads_brain_rows_and_load_is_not_sev1():
    """04.12 Т-659: пульс писал «журнала отказов нет» (строки мозга — списки), а «главный тормоз» давал С1."""
    from types import SimpleNamespace
    from tradebot.crypto import alertq, pulse
    row = ["2026-12-04T03:00:00+00:00", "grid", "ETH", "sell", "50", "0", "отклонено", "закон С-5", ""]
    eng = SimpleNamespace(brain=SimpleNamespace(recent=[row, row], starve={}))
    assert pulse.brake(eng) == "grid: закон С-5 ×2"
    txt = "🫀 Пульс мозга: Т4 загрузка капитала — в рынке 3%, 🔴 красная зона; держит входы: grid: закон С-5 ×2"
    assert alertq.severity(txt) == "С2"
    assert alertq.severity("🛑 ТОРМОЗ бота grid") == "С1"


def test_fifth_loss_blocks_fully_like_law_p4(tmp_path, monkeypatch):
    """Т-661 (04.12): «Зеркальная сетка в шорт» дошла до 11 убытков подряд — учебная ставка шла до 10-го.
    Договорённость (закон П-4): на 5-м убытке входы перекрыты полностью, без учебной ставки."""
    monkeypatch.setenv("BRAIN_MODE", "fast")
    monkeypatch.delenv("FAST_HARD_STREAK", raising=False)
    a, bot = _arena_in_cooldown(tmp_path)
    a.loss_run = {bot: 5}
    q, _, why = a.brain._check_open(bot, "SOL", 1.0, 100.0, False)
    assert q == 0 and "даже учебной ставки нет" in why
