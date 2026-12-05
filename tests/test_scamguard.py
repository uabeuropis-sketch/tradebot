"""Скам-фильтр и гэп-стресс (scamguard.py, 04.12): флаг токеномики, O(1) чтение, позиция так, чтобы обвал ≤2% счёта."""
import json
import time

from tradebot.crypto import drills, riskdial, scamguard, toolkit

OM_2025 = {"symbol": "om", "market_cap": 6.0e9, "fully_diluted_valuation": 6.3e9, "total_volume": 40e6,
           "price_change_percentage_1y_in_currency": 650.0}
CLEAN = {"symbol": "near", "market_cap": 3.0e9, "fully_diluted_valuation": 3.4e9, "total_volume": 300e6,
         "price_change_percentage_1y_in_currency": -20.0}
LOW_FLOAT = {"symbol": "new", "market_cap": 300e6, "fully_diluted_valuation": 3.0e9, "total_volume": 60e6}


def _reset():
    scamguard._MEM.update(m=0.0, coins={}, checked=0.0, busy=False, path=None)


def test_assess_flags_om_like_coin_and_passes_clean():
    lv, why = scamguard.assess(OM_2025)
    assert lv == 2 and any("тонком обороте" in w for w in why)          # OM: тонкий оборот + накачанный рост
    assert scamguard.assess(CLEAN) == (0, [])
    assert scamguard.assess(LOW_FLOAT)[0] == 2                            # 10% в обороте — впереди разлоки


def test_level_reads_cache_and_defaults_to_zero(tmp_path, monkeypatch):
    _reset()
    monkeypatch.setattr(toolkit, "_SD", [tmp_path])
    assert scamguard.level("OM", hunt_level=0) == (0, [])                 # нет кэша — торгуем по умолчанию
    p = scamguard.cache_path(tmp_path)
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps(scamguard.build([OM_2025, CLEAN], time.time())))
    _reset()
    assert scamguard.level("OM", hunt_level=0)[0] == 2
    assert scamguard.level("NEAR", hunt_level=0)[0] == 0
    assert scamguard.level("NEAR", hunt_level=1)[0] == 1                  # разведка подняла — берём максимум
    assert scamguard.level("ZZZ", hunt_level=0)[0] == 1                   # нет в топ-1000
    assert scamguard.level("XAU", hunt_level=0)[0] == 0
    t0 = time.perf_counter()
    for _ in range(10000):
        scamguard.level("OM", hunt_level=0)
    assert time.perf_counter() - t0 < 0.5                                 # O(1): 10 тыс. чтений < 0,5 с


def test_gap_cap_by_tier_and_flag(tmp_path, monkeypatch):
    _reset()
    e = drills._engine(tmp_path, persist=False)
    coin = next(c for c in e.prices if c not in ("BTC", "ETH"))
    acc = e.account.equity(e.prices)
    monkeypatch.setattr(riskdial, "tier", lambda eng, c: "A")
    assert scamguard.gap_cap(e, coin, 1) is None                          # мейджоры не трогаем
    monkeypatch.setattr(riskdial, "tier", lambda eng, c: "B")
    monkeypatch.setattr(scamguard, "level", lambda c, hunt_level=None, now=None: (0, []))
    room, why = scamguard.gap_cap(e, coin, 1)
    assert abs(room - 0.02 * acc / 0.4 * 0.85) < 1e-6 and "−40%" in why   # вход до 85% потолка: запас на ход цены
    monkeypatch.setattr(scamguard, "level", lambda c, hunt_level=None, now=None: (2, ["тест"]))
    room2, _ = scamguard.gap_cap(e, coin, 1)
    assert abs(room2 * 0.9 - 0.02 * acc * 0.85) < 1e-6                    # OM-сценарий на входе 1,7% счёта
    room_s, why_s = scamguard.gap_cap(e, coin, -1)                       # 05.12: шорт стрессуется сквизом вверх
    assert abs(room_s * 0.6 - 0.02 * acc * 0.85) < 1e-6 and "сквиз +60%" in why_s
    monkeypatch.setenv("GAP_STRESS_ENTRY", "1")
    room3, _ = scamguard.gap_cap(e, coin, 1)
    assert abs(room3 * 0.9 - 0.02 * acc) < 1e-6                           # без запаса — ровно 2% счёта
    monkeypatch.delenv("GAP_STRESS_ENTRY")
    monkeypatch.setenv("GAP_STRESS_COIN", "0.5")
    assert scamguard.budget() == scamguard.GAP_MAX                         # настройкой выше 3% не поднять
    monkeypatch.setenv("SCAMGUARD", "off")
    assert scamguard.gap_cap(e, coin, 1) is None


def test_same_ticker_keeps_first_big_coin():
    big = {"symbol": "ton", "market_cap": None, "fully_diluted_valuation": None, "total_volume": 300e6}
    small = {"symbol": "ton", "market_cap": 13e6, "total_volume": 1e6}
    d = scamguard.build([big, small], time.time())
    assert d["coins"]["TON"]["level"] == 0                                 # мелкий тёзка не перекрывает Toncoin
