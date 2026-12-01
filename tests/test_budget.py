"""Бюджет волатильности капсулы и лимит ликвидности (Д-56, 01.12)."""
import pytest

from tradebot.crypto import budget, crowd
from tradebot.crypto.arena import ArenaEngine
from tradebot.crypto.config import CryptoConfig
from tests.test_crane import main_engine, prep


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setenv("ARENA_EXTRA_COINS", "")
    saved = dict(crowd._snap)
    crowd._snap.clear()
    yield
    crowd._snap.clear()
    crowd._snap.update(saved)


def test_liquidity_cap_main_sums_all_bots(tmp_path):
    e = main_engine(tmp_path)
    crowd._snap["SOL"] = {"vol_24h": 100_000.0}             # 1% = $1 000
    px = e.prices["SOL"]
    e.account.fill("trend", "SOL", 600 / px, px, False, "тест")
    q, v, why = e.brain._check_open("grid", "SOL", 2000 / px, px, False)
    assert v in ("урезано", "отклонено") and "ликвидность" in why
    assert q * px <= 400 + 1


def test_vol_budget_arena_on_main_watch(tmp_path, monkeypatch):
    monkeypatch.delenv("VOL_BUDGET_MAIN", raising=False)
    e = main_engine(tmp_path)
    assert not any("бюджет" in k for k in budget.caps(e, "grid", "SOL", 1, e.prices["SOL"]))
    a = prep(ArenaEngine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path / "a"),
                         persist=False, bots=["fastbo", "orig_grid"]))
    c = budget.caps(a, "fastbo", "SOL", 1, a.prices["SOL"])
    assert "бюджет волатильности капсулы" in c and c["бюджет волатильности капсулы"] > 0
    assert not any("бюджет" in k for k in budget.caps(a, "orig_grid", "SOL", 1, a.prices["SOL"]))
    d = budget.snapshot(a, tmp_path)
    assert (tmp_path / "budget.json").exists() and "fastbo" in d["bots"]
