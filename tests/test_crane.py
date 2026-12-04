"""Стоп-кран риск-офиса: капсула −5% от пика → размер вдвое, −7,5% → закрыть и выключить (лимиты фондов, 01.12)."""
import math

import pytest

from tradebot.crypto import crane
from tradebot.crypto.arena import ArenaEngine
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar

T0 = 1_700_000_000 - 1_700_000_000 % 86400


@pytest.fixture(autouse=True)
def _no_extra_coins(monkeypatch):
    monkeypatch.setenv("ARENA_EXTRA_COINS", "")


def bars(n=300):
    return [Bar(T0 + i * 3600, *(lambda p: (p, p * 1.003, p * 0.997, p))(100 * (1 + 0.02 * math.sin(i / 9))))
            for i in range(n)]


def prep(e):
    for c in e.all_coins:
        e.seed_history(c, bars())
    e.now = T0 + 300 * 3600
    e.prices = {c: e.hist[c][-1].close for c in e.all_coins}
    for b in e.bots:
        b.close_all(e._ctx(), "тест: чистый старт")
    return e


def main_engine(tmp_path):
    return prep(Engine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path), persist=False))


def hit(e, bot, frac):
    """Убыток капсулы на долю frac от её текущего счёта."""
    sl = e.account.sleeves[bot]
    sl.realized -= frac * sl.equity(e.prices)


def test_half_at_minus_5(tmp_path):
    e = main_engine(tmp_path)
    e.crane.tick(e)                                       # пик = текущий счёт
    assert e.crane.mult("grid") == 1.0
    hit(e, "grid", 0.055)
    ev = e.crane.tick(e)
    assert e.crane.mult("grid") == 0.5 and any("grid" in x and "вдвое" in x for x in ev)
    # мозг урезает новую заявку вдвое
    px = e.prices["SOL"]
    q, verdict, why = e.brain._check_open("grid", "SOL", 50 / px, px, False)
    assert verdict == "урезано" and "стоп-кран" in why and q == pytest.approx(25 / px, rel=0.01)


def test_main_default_half_only_warns_about_close(tmp_path, monkeypatch):
    monkeypatch.delenv("CRANE_MAIN", raising=False)
    e = main_engine(tmp_path)
    e.crane.tick(e)
    hit(e, "trend", 0.09)
    ev = e.crane.tick(e)
    assert "trend" not in e.bot_paused
    assert any("пора закрыть" in x for x in ev)
    assert e.crane.mult("trend") == 0.5


def test_main_on_closes_and_human_resumes(tmp_path, monkeypatch):
    monkeypatch.setenv("CRANE_MAIN", "on")
    e = main_engine(tmp_path)
    e.crane.tick(e)
    hit(e, "trend", 0.08)
    ev = e.crane.tick(e)
    assert "стоп-кран" in e.bot_paused.get("trend", "")
    assert any("/resume_bot trend" in x for x in ev)
    e.now += 8 * 86400                                    # на основном сам не включается
    e.crane.tick(e)
    assert "trend" in e.bot_paused
    e.resume_bot("trend")
    e.crane.tick(e)
    assert e.crane.level["trend"] == 1 and e.crane.mult("trend") == 0.5
    assert e.crane.peak["trend"] == pytest.approx(e.account.sleeves["trend"].equity(e.prices))


def test_recover_to_full(tmp_path):
    e = main_engine(tmp_path)
    e.crane.tick(e)
    hit(e, "grid", 0.06)
    e.crane.tick(e)
    e.account.sleeves["grid"].realized += 0.06 * e.account.sleeves["grid"].equity(e.prices)
    ev = e.crane.tick(e)
    assert e.crane.mult("grid") == 1.0 and any("полный" in x for x in ev)


def test_arena_quarter_then_second_strike_and_spares_controls(tmp_path, monkeypatch):
    monkeypatch.delenv("CRANE_ARENA", raising=False)
    e = prep(ArenaEngine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path),
                         persist=False, bots=["fastbo", "orig_grid"]))
    e.crane.tick(e)
    hit(e, "fastbo", 0.08)
    hit(e, "orig_grid", 0.08)
    ev = e.crane.tick(e)
    assert "fastbo" not in e.bot_paused and e.crane.mult("fastbo") == 0.25 and any("четверть" in x for x in ev)
    assert e.crane.level.get("orig_grid", 0) == 0          # контроль v2 живёт по правилам основного
    e.account.sleeves["fastbo"].realized += 0.03 * e.account.sleeves["fastbo"].equity(e.prices)
    e.crane.tick(e)
    assert e.crane.mult("fastbo") == 0.5
    e.crane.level["fastbo"] = 3                            # второй удар на четверти — выключение на 7 дней
    e.crane.peak["fastbo"] = e.account.sleeves["fastbo"].equity(e.prices)
    hit(e, "fastbo", 0.08)
    e.crane.tick(e)
    assert "стоп-кран" in e.bot_paused.get("fastbo", "")
    e.now += crane.COOL_D * 86400 + 1
    ev = e.crane.tick(e)
    assert "fastbo" not in e.bot_paused and any("снова в работе" in x for x in ev)


def test_old_drawdown_not_punished(tmp_path):
    e = main_engine(tmp_path)
    hit(e, "grid", 0.2)                                   # просадка до появления стоп-крана
    assert e.crane.tick(e) == []
    assert "grid" not in e.bot_paused


def test_off(tmp_path, monkeypatch):
    monkeypatch.setenv("CRANE_MAIN", "off")
    e = main_engine(tmp_path)
    e.crane.tick(e)
    hit(e, "grid", 0.2)
    assert e.crane.tick(e) == []


def test_capital_transfer_is_not_drawdown(tmp_path):
    """02.12: книга режимов забрала у сетки 10% капитала — это перевод, а не убыток: стоп-кран не урезает сетку.
    А настоящий убыток после перевода считается от сдвинутого пика."""
    e = main_engine(tmp_path)
    e.crane.tick(e)
    sl = e.account.sleeves["grid"]
    move = 0.10 * sl.equity(e.prices)
    sl.capital -= move
    e.account.sleeves["ladder"].capital += move
    e.crane.tick(e)
    assert e.crane.level.get("grid", 0) == 0 and e.crane.mult("grid") == 1.0
    hit(e, "grid", 0.06)
    e.crane.tick(e)
    assert e.crane.level["grid"] == 1


def test_false_half_from_transfer_lifted_on_upgrade(tmp_path, monkeypatch):
    """Старое состояние без учёта переводов: сетка «вдвое», а к выданному капиталу она в плюсе — снимаем."""
    import json
    e = main_engine(tmp_path)
    sl = e.account.sleeves["grid"]
    (tmp_path / "crane.json").write_text(json.dumps({"peak": {"grid": sl.equity(e.prices) * 1.2},
                                                    "level": {"grid": 1}, "need": {"grid": 1e9}}))
    e.crane.folder = tmp_path
    e.crane.load()
    ev = e.crane.tick(e)
    assert e.crane.level["grid"] == 0 and any("перевода капитала" in x for x in ev)


def test_same_twin_is_under_crane_while_control_is_not(tmp_path, monkeypatch):
    """03.12: двойник контроля (*_same) — тот же бот без изменений, но под стоп-краном, как все копии."""
    monkeypatch.delenv("CRANE_ARENA", raising=False)
    e = prep(ArenaEngine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path),
                         persist=False, bots=["grid_same", "orig_grid"]))
    assert {"grid_same", "orig_grid"} <= {b.name for b in e.bots}
    e.crane.tick(e)
    hit(e, "grid_same", 0.06)
    hit(e, "orig_grid", 0.06)
    e.crane.tick(e)
    assert e.crane.mult("grid_same") == 0.5
    assert e.crane.level.get("orig_grid", 0) == 0


def test_dust_capsule_no_false_minus_100(tmp_path):
    """04.12 (Т-808, Т-811 С1): книга режимов оставила капсуле $0,2 — крошечный убыток давал «−100% от пика» и ложный С1.
    Капсула без денег и без позиций кран не будит; когда ей дают капитал, пик считается заново."""
    e = main_engine(tmp_path)
    sl = e.account.sleeves["grid"]
    total = sl.equity(e.prices)
    e.crane.tick(e)
    sl.capital, sl.realized = 0.21, -0.105
    ev = e.crane.tick(e)
    assert not [x for x in ev if "стоп-кран" in x] and e.crane.level.get("grid", 0) == 0
    sl.capital, sl.realized = total, 0.0                  # капсуле вернули деньги — пик от них, без ложной просадки
    e.crane.tick(e)
    assert e.crane.level.get("grid", 0) == 0 and e.crane.peak["grid"] == pytest.approx(total)


def _arm_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("CRANE_DUST_USD", "0")
    monkeypatch.setenv("SCHOOL", "on")
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = main_engine(tmp_path)
    arm = next(b for b in e.bots if b.name.startswith("sch_"))
    sl = e.account.sleeves[arm.name]
    sl.capital = 16.22
    sl.positions["SOL"] = type(sl.pos("SOL"))(qty=0.0, avg=0.0)
    sl.capital += 30 * e.crane.arm_r(e, arm)            # бухгалтерский запас, чтобы счёт рукава не ушёл в ноль
    return e, arm, sl


def test_school_arm_drawdown_in_r_not_bookkeeping_capital(tmp_path, monkeypatch):
    """04.12 Станислав «мерить в R»: рукав с капиталом $16 и минусом $1,4 — не «−8,6%»; вдвое только на −5R
    (риск своей сделки), а не после одного стопа, как было с базой 1/8 кошелька."""
    e, arm, sl = _arm_engine(tmp_path, monkeypatch)
    r = e.crane.arm_r(e, arm)
    from tradebot.crypto import toolkit
    assert r == pytest.approx(toolkit.base(arm.name, e.account, e.prices) * (arm.risk if getattr(arm, "risk", 0)
                                                                              else crane.ARM_RISK)
                              * getattr(arm, "risk_mult", 1), rel=1e-6)
    e.crane.tick(e)
    sl.realized -= 1.4
    assert not any(arm.name in x for x in e.crane.tick(e)) and e.crane.mult(arm.name) == 1.0
    sl.realized -= 1.5 * r                                # полтора стопа — шум, рукав торгует полным размером
    e.crane.tick(e)
    assert e.crane.mult(arm.name) == 1.0
    sl.realized -= 4 * r                                  # всего ≈ −5,6R — вдвое
    ev = e.crane.tick(e)
    assert e.crane.mult(arm.name) == 0.5 and any("вдвое" in x for x in ev)
    # тень «1/8 кошелька» к этому моменту уже «закрыла бы» рукав — видно, что прежняя база резала шум
    assert e.crane.shadow["1/8 кошелька"].get(arm.name, 0) >= 1


def test_school_arm_close_goes_quarter_and_twin_brings_back(tmp_path, monkeypatch):
    """−8R → позиции закрыты, четверть размера (не выключение и не таймер); двойник полного размера +2R — шаг вверх."""
    e, arm, sl = _arm_engine(tmp_path, monkeypatch)
    r = e.crane.arm_r(e, arm)
    e.crane.tick(e)
    sl.realized -= 8.5 * r
    ev = e.crane.tick(e)
    assert e.crane.mult(arm.name) == 0.25 and arm.name not in e.bot_paused and any("четверть" in x for x in ev)
    sl.realized += 0.4 * r                                # на четверти +0,4R = двойник +1,6R — ещё мало
    e.crane.tick(e)
    assert e.crane.mult(arm.name) == 0.25
    sl.realized += 0.2 * r                                # двойник +2,4R — вдвое
    e.crane.tick(e)
    assert e.crane.mult(arm.name) == 0.5
    sl.realized += 1.0 * r                                # на половине +1R = двойник +2R — полный
    e.crane.tick(e)
    assert e.crane.mult(arm.name) == 1.0


def test_school_arm_early_cut_by_statistics(tmp_path, monkeypatch):
    """Ранний отсев: 8 сделок со стабильно отрицательным R (t ≤ −2) режут вдвое раньше −5R."""
    e, arm, sl = _arm_engine(tmp_path, monkeypatch)
    r = e.crane.arm_r(e, arm)
    e.crane.tick(e)
    for i in range(8):
        sl.losses += 1
        sl.realized -= (0.4 + 0.1 * (i % 2)) * r          # −0,4…−0,5R за сделку, всего ≈ −3,6R
        e.crane.tick(e)
    assert e.crane.mult(arm.name) == 0.5


def test_school_arm_mixed_results_not_cut_early(tmp_path, monkeypatch):
    """Обычная серия: плюсы и минусы вперемешку — статистика не режет."""
    e, arm, sl = _arm_engine(tmp_path, monkeypatch)
    r = e.crane.arm_r(e, arm)
    e.crane.tick(e)
    for x in (-1, 1.5, -1, -1, 2, -1, 1, -1, -1, 2):
        sl.wins += x > 0
        sl.losses += x < 0
        sl.realized += x * r
        e.crane.tick(e)
    assert e.crane.mult(arm.name) == 1.0
