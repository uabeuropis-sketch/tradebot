"""04.12 диверсификация («мы идём одной ставкой»): нейтральные книги не режутся в однобокие, замер фактора BTC."""
from types import SimpleNamespace

from tradebot.crypto import arena as _arena  # noqa: F401  (arena первой: bear и arena импортируют друг друга)
from tradebot.crypto import codex, factor, pilot, toolkit
from tradebot.crypto.bear import StrongWeakBot, free_side
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar
from tradebot.crypto.paper import Sleeve


def test_is_neutral_names():
    for n in ("pairs", "pairs_rev", "relval", "strong_weak", "sch_strong_weak", "alts_btc", "sch_alts_btc",
              "sch_relval", "sch_pairs_rev", "carry", "hedge_a5", "strong_weak·v1"):
        assert codex.is_neutral(n), n
    for n in ("trend", "grid", "sch_rally_short", "sch_cta_trend", "breakout_beta", "cta"):
        assert not codex.is_neutral(n), n


def _seed(e, up_from=150, hours=200):
    for c in e.all_coins:
        bars, px = [], 100.0
        for i in range(hours):
            o = px
            px *= 0.998 if i < up_from else 1.01
            bars.append(Bar(1_700_000_000 + i * 3600, o, max(o, px), min(o, px), px))
        e.seed_history(c, bars)
        e.prices[c] = px
    e.now = 1_700_000_000 + hours * 3600


def test_strong_weak_leg_not_refused_as_against_market(tmp_path):
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    _seed(e)
    e._main_adapt()
    assert e.mkt == 1
    coin = e.bots[0].coins[0]
    for name in ("strong_weak", "alts_btc"):
        _, _, why = e.brain._check_open(name, coin, -5.0, e.prices[coin], False)
        assert "против рынка" not in (why or "")


def _eng(sleeves, prices):
    return SimpleNamespace(account=SimpleNamespace(sleeves=sleeves), prices=prices, now=0, hist={})


def test_balancing_leg_passes_risk_room():
    sl = Sleeve(1000.0)
    sl.pos("ETH").qty, sl.pos("ETH").avg = -1.0, 100.0
    sl.pos("BNB").qty, sl.pos("BNB").avg = -1.0, 100.0
    eng = _eng({"sch_strong_weak": sl}, {"ETH": 100.0, "BNB": 100.0, "NEAR": 10.0})
    assert pilot._balancing_leg(eng, "sch_strong_weak", sl, 10.0, 10.0) == 1.0     # лонг $100 против шорта $200
    assert pilot._balancing_leg(eng, "sch_strong_weak", sl, 40.0, 10.0) == 0.5     # не больше перекоса книги
    assert pilot._balancing_leg(eng, "sch_strong_weak", sl, -10.0, 10.0) == 0.0    # ещё один шорт — не выравнивает
    assert pilot._balancing_leg(eng, "sch_rally_short", sl, 10.0, 10.0) == 0.0     # направленная — как раньше


def test_free_side_only_in_school():
    core = Sleeve(1000.0)
    core.pos("NEAR").qty = -5.0
    ctx = SimpleNamespace(account=SimpleNamespace(sleeves={"trend": core, "sch_strong_weak": Sleeve(100.0)}))
    assert not free_side(ctx, "sch_strong_weak", "NEAR", 1)       # ядро держит шорт NEAR — лонг не берём
    assert free_side(ctx, "sch_strong_weak", "NEAR", -1)
    assert free_side(ctx, "strong_weak", "NEAR", 1)               # арена: у каждого бота свой счёт


def test_strong_weak_balanced_and_skips_conflict():
    coins = ["BTC", "A", "B", "C", "D", "E", "F", "G"]
    b = StrongWeakBot(coins)
    b.name = "sch_strong_weak"
    core = Sleeve(1000.0)
    core.pos("G").qty = -1.0                                      # самую сильную ядро держит в шорт
    ctx = SimpleNamespace(account=SimpleNamespace(sleeves={"trend": core, "sch_strong_weak": Sleeve(100.0)}),
                          now=10 * 86400)
    ch = {"BTC": -0.10, "A": -0.30, "B": -0.25, "C": -0.2, "D": -0.12, "E": -0.05, "F": 0.0, "G": 0.05}
    for c in coins:
        b.st[c]["px"] = 100.0
        p0 = 100.0 / (1 + ch[c])
        hist = [Bar(i * 3600, p0, p0 * 1.01, p0 * 0.99, p0) for i in range(169)] + [Bar(169 * 3600, 100, 101, 99, 100.0)]
        b.on_hour(c, hist, ctx)
    sides = {c: s["sig"][0] for c, s in b.st.items() if "sig" in s}
    assert sorted(c for c, d in sides.items() if d < 0) == ["A", "B"]
    assert sorted(c for c, d in sides.items() if d > 0) == ["E", "F"]      # G занята ядром — берём следующую


def _fake(now=0.0):
    sw, tr = Sleeve(1000.0), Sleeve(1000.0)
    sw.pos("ETH").qty, sw.pos("ETH").avg = -1.0, 100.0
    tr.pos("SOL").qty, tr.pos("SOL").avg = -2.0, 100.0
    e = SimpleNamespace(prices={"ETH": 100.0, "SOL": 100.0}, now=now, hist={})
    closed = []

    class Acc:
        sleeves = {"sch_strong_weak": sw, "trend": tr}

        def equity(self, p):
            return 1000.0

        def close(self, bot, coin, price, why):
            closed.append((bot, coin))
            self.sleeves[bot].pos(coin).qty = 0.0
    e.account = Acc()
    return e, closed


def test_exposure_one_bet():
    e, _ = _fake()
    x = factor.exposure(e)
    assert x["short_usd"] == 300.0 and x["beta_share"] == 1.0 and x["gross_pct"] == 0.3
    assert factor.one_bet(e)
    assert "ОДНА СТАВКА" in factor.text(e)


def test_orphan_neutral_leg_closed_after_grace(monkeypatch):
    monkeypatch.setenv("NEUTRAL_ORPHAN_MIN", "60")
    e, closed = _fake(now=0.0)
    assert factor.orphans(e) == []                 # только что стала однобокой — ждём
    e.now = 30 * 60
    assert factor.orphans(e) == []
    e.now = 61 * 60
    assert factor.orphans(e) == ["sch_strong_weak:ETH"]
    assert closed == [("sch_strong_weak", "ETH")]  # направленный тренд не трогаем


def test_school_catalog_has_neutral_books():
    for i in ("relval", "pairs_rev", "strong_weak", "alts_btc"):
        assert toolkit.BY_ID[i]["neutral"] and toolkit.BY_ID[i]["status"] == "school"
    assert toolkit.BY_ID["relval"]["regimes"] == {"range"}      # история 04.12: в тренде теряет и отнимает долю у тренда


def test_beta_cap_30pct_cuts_new_entries_same_side_only(monkeypatch):
    monkeypatch.delenv("BETA_CAP", raising=False)
    e, _ = _fake(now=factor.BETA_CAP_START + 8 * 86400)   # через 8 дней — потолок 30% в полную силу
    assert factor.cap_now(e) == 0.3
    why, room = factor.room(e, "BTC", -1, 100.0)  # шорты $300 при счёте $1000: бета −30% — у потолка
    assert room == 0.0 and "потолок 30%" in why     # ещё шорт — нет места
    assert factor.room(e, "BTC", +1, 100.0) is None # лонг бету уменьшает — потолок не трогает
    e.account.sleeves["trend"].pos("SOL").qty = -0.5  # бета −15%: до потолка 30% — свободно, дальше — до края
    assert factor.room(e, "BTC", -1, 100.0) is None
    why, room = factor.room(e, "BTC", -1, 200.0)
    assert room == 150.0 and "потолок 30%" in why
    monkeypatch.setenv("BETA_TARGET_EQ", "0.2")       # зона «вдвое» перед потолком — по настройке
    why, room = factor.room(e, "BTC", -1, 100.0)
    assert room == 50.0 and "вдвое" in why
    monkeypatch.delenv("BETA_TARGET_EQ")
    monkeypatch.setenv("BETA_CAP", "off")
    assert factor.room(e, "BTC", -1, 1000.0) is None


def test_beta_cap_glides_50_to_30_by_time_or_neutral_books():
    e, _ = _fake(now=factor.BETA_CAP_START)
    e.account.sleeves["sch_strong_weak"].pos("ETH").qty = 0.0   # нейтральных книг нет
    assert factor.cap_now(e) == 0.5                              # старт: 50%
    e.now = factor.BETA_CAP_START + 3.5 * 86400
    assert factor.cap_now(e) == 0.4                              # полпути: 40%
    e.now = factor.BETA_CAP_START + 30 * 86400
    assert factor.cap_now(e) == 0.3                              # дальше не ниже 30%
    e.now = factor.BETA_CAP_START
    e.account.sleeves["sch_strong_weak"].pos("ETH").qty = -1.5   # нейтральные книги 15% счёта
    assert abs(factor.cap_now(e) - 0.35) < 0.002                 # потолок сжимается раньше срока


def test_beta_in_utilization_line(tmp_path):
    import json
    from tradebot.crypto import utilization
    (tmp_path / "utilization.json").write_text(json.dumps({"use": 0.5, "measure": "gross", "risk_use": 0.1, "bots": {},
        "beta": {"beta_usd": -300, "beta_pct": -0.45, "beta_share": 0.9, "neutral_share": 0.1, "gross_pct": 0.5, "cap": 0.3}}))
    s = utilization.line(tmp_path, "основной")
    assert "бета к BTC -45% счёта (потолок ±30%, к 11.12 ±30%)" in s and "⚠️ бета" in s
