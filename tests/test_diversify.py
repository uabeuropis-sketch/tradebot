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
    # история 04.12: в тренде теряет и отнимает долю у тренда (ядро — только боковик); кошелёк — ещё падение и шок
    assert toolkit.BY_ID["relval"]["regimes"] == {"range", "down", "shock"}
    assert "up" not in toolkit.BY_ID["pairs_rev"]["regimes"] and "shock" in toolkit.BY_ID["pairs_rev"]["regimes"]


def test_beta_cap_15pct_cuts_new_entries_same_side_only(monkeypatch):
    monkeypatch.delenv("BETA_CAP", raising=False)
    e, _ = _fake()
    assert factor.cap_now(e) == 0.15                 # обычный рынок: 15%
    e.account.sleeves["sch_strong_weak"].pos("ETH").qty = 0.0
    e.account.sleeves["trend"].pos("SOL").qty = -1.5  # шорт: бета −15% — у потолка
    why, room = factor.room(e, "BTC", -1, 100.0)
    assert room == 0.0 and "потолок 15%" in why and "слабый рынок" in why
    assert factor.room(e, "BTC", +1, 100.0) is None   # лонг бету уменьшает — потолок не трогает
    e.account.sleeves["trend"].pos("SOL").qty = -0.75 # бета −7,5%: дальше — до края
    assert factor.room(e, "BTC", -1, 50.0) is None
    why, room = factor.room(e, "BTC", -1, 200.0)
    assert room == 75.0 and "потолок 15%" in why
    monkeypatch.setenv("BETA_TARGET_EQ", "0.1")       # зона «вдвое» перед потолком — по настройке
    why, room = factor.room(e, "BTC", -1, 50.0)
    assert room == 25.0 and "вдвое" in why
    monkeypatch.delenv("BETA_TARGET_EQ")
    monkeypatch.setenv("BETA_CAP", "off")
    assert factor.room(e, "BTC", -1, 1000.0) is None


def test_beta_cap_dynamic_strong_btc_trend():
    from types import SimpleNamespace
    e, _ = _fake(now=1000)
    e.account.sleeves["sch_strong_weak"].pos("ETH").qty = 0.0
    e.desk = SimpleNamespace(state=0, score=1, shock_until=0)     # боковик — слабый рынок BTC: 15%
    assert factor.cap_now(e, side=-1) == 0.15 and factor.cap_now(e, side=+1) == 0.15
    e.desk = SimpleNamespace(state=-1, score=-2, shock_until=0)   # падение, обычной силы: 25% в его сторону
    assert factor.strong(e) == 0 and factor.cap_now(e, side=-1) == 0.25 and factor.cap_now(e, side=+1) == 0.15
    e.desk.score = -3                                              # сильное падение: шорт-бета до 50%
    assert factor.strong(e) == -1
    assert factor.cap_now(e, side=-1) == 0.5 and factor.cap_now(e, side=+1) == 0.15 and factor.cap_now(e) == 0.5
    e.account.sleeves["trend"].pos("SOL").qty = -3.0               # бета −30%: шорт ещё можно, до −50%
    assert factor.room(e, "BTC", -1, 100.0) is None
    why, room = factor.room(e, "BTC", -1, 300.0)
    assert room == 200.0 and "сильный тренд BTC" in why
    e.desk.score, e.desk.shock_until = -2, 5000                    # шок в сторону режима — тоже сильный
    assert factor.strong(e) == -1
    e.desk.state = 0                                               # боковик — никогда не сильный
    assert factor.strong(e) == 0


def test_beta_in_utilization_line(tmp_path):
    import json
    from tradebot.crypto import utilization
    (tmp_path / "utilization.json").write_text(json.dumps({"use": 0.5, "measure": "gross", "risk_use": 0.1, "bots": {},
        "beta": {"beta_usd": -300, "beta_pct": -0.45, "beta_share": 0.9, "neutral_share": 0.1, "gross_pct": 0.5, "cap": 0.15}}))
    s = utilization.line(tmp_path, "основной")
    assert "бета к BTC -45% счёта (потолок ±15%: слабый рынок BTC" in s and "⚠️ бета" in s


def test_beta_cap_uses_selector_btc_state_when_present(monkeypatch):
    import sys
    import types
    from types import SimpleNamespace
    mod = types.ModuleType("tradebot.kb.select")
    mod.btc_state = lambda e: {"state": "strong", "dir": -1, "r72": -0.06, "beta_cap": 0.5}
    monkeypatch.setitem(sys.modules, "tradebot.kb.select", mod)
    e, _ = _fake()
    e.desk = SimpleNamespace(state=0, score=0, shock_until=0)     # отдел режима молчит — главный отборщик мозга
    assert factor.cap_now(e, side=-1) == 0.5 and factor.cap_now(e, side=+1) == 0.15 and factor.strong(e) == -1
    mod.btc_state = lambda e: {"state": "neutral", "dir": 0, "r72": 0.03, "beta_cap": 0.25}
    assert factor.cap_now(e, side=+1) == 0.25 and factor.cap_now(e, side=-1) == 0.15
    mod.btc_state = lambda e: {"state": "neutral", "dir": 0, "r72": None, "beta_cap": 0.25}   # нет свечей — отдел режима
    assert factor.cap_now(e) == 0.15


def test_school_bear_bot_never_asks_against_core():
    """Вызов №623 (04.12): рукав кошелька слал мозгу лонг SOL против шорта ядра — отказ «конфликт» и «простой 3 ч».
    Сторож класса: ни один рукав BearBot не просит вход во встречную к ядру сторону — сигнал ждёт свободную монету."""
    from tradebot.crypto.bear import BEAR_BOTS
    core = Sleeve(1000.0)
    core.pos("SOL").qty = -1.0
    for name, cls in BEAR_BOTS.items():
        try:
            b = cls(["BTC", "SOL"])
        except TypeError:
            continue
        if not hasattr(b, "st") or "SOL" not in b.st:
            continue
        b.name = "sch_" + name
        asked = []
        b.enter = lambda *a, **k: asked.append(a)                     # noqa: E731
        sl = Sleeve(100.0)
        ctx = SimpleNamespace(account=SimpleNamespace(sleeves={"trend": core, b.name: sl}), can_open=True, now=10)
        b.st["SOL"] = {"sig": (1, 90.0, 120.0, "тест: лонг против шорта ядра")}
        b.on_bar("SOL", SimpleNamespace(close=100.0, high=100.0, low=100.0, open=100.0, t=10), ctx)
        assert not asked, f"{name}: просит вход против позиции ядра"


def test_orphan_leg_hedged_longer_when_beta_hedge_on(monkeypatch):
    """05.12 опись лимитов В5: при включённом бета-хедже голую ногу не закрываем через час — её бету держит хедж."""
    monkeypatch.setenv("NEUTRAL_ORPHAN_MIN", "60")
    monkeypatch.setenv("BETA_HEDGE", "on")
    e, closed = _fake(now=0.0)
    assert factor.orphans(e) == []
    e.now = 61 * 60
    assert factor.orphans(e) == []
    e.now = 241 * 60
    assert factor.orphans(e) == ["sch_strong_weak:ETH"]


def test_pairs_leg_prefers_coin_not_crowded_by_core(monkeypatch):
    """05.12 вызовы №665/№666: нога пары $0 — «гэп-стресс NEAR/SEI [уровень C]»: ядро уже в шорте монеты, место монеты
    исчерпано. Нейтральная книга кошелька берёт сначала монеты, где ядро не стоит в ту же сторону."""
    from tradebot.crypto.arena import PairsBot
    from tradebot.crypto.bear import crowded
    core = Sleeve(1000.0)
    core.pos("NEAR").qty = -5.0
    me = Sleeve(1000.0)
    ctx = SimpleNamespace(account=SimpleNamespace(sleeves={"trend": core, "sch_pairs_rev": me}), now=100 * 3600,
                          prices={c: 10.0 for c in "ABCDEF"} | {"NEAR": 10.0}, can_open=False)
    assert crowded(ctx, "sch_pairs_rev", "NEAR", -1) and not crowded(ctx, "sch_pairs_rev", "NEAR", 1)
    assert not crowded(ctx, "pairs_rev", "NEAR", -1)                # арена: свой счёт
    b = PairsBot(["A", "B", "C", "D", "E", "F", "NEAR"], k=1, mode=-1)
    b.name = "sch_pairs_rev"
    # NEAR ушла вперёд сильнее всех (первая в шорт при mode=-1), но ядро уже в шорте NEAR — берём следующую
    b.score = {"A": (100, -0.2), "B": (100, -0.1), "C": (100, 0.0), "D": (100, 0.05), "E": (100, 0.1),
               "F": (100, 0.2), "NEAR": (100, 0.5)}
    seen = {}
    monkeypatch.setattr(PairsBot, "_legs", lambda self, want, eq, k: seen.setdefault("want", dict(want)) or {})
    ctx.can_open = True
    b._rebalance(ctx, 100)
    sh = [c for c, d in seen["want"].items() if d < 0]
    assert sh and "NEAR" not in sh, seen


def test_pairs_refused_leg_rests_hour_next_coin_taken(monkeypatch):
    """05.12 чекапы: sch_pairs_rev NEAR — 7 откатов за час (вторую ногу мозг не пускал), −$2 комиссиями. Нога, которую
    не пустил мозг, час не предлагается: пересмотр берёт следующую по рейтингу монету."""
    from tradebot.crypto.arena import PairsBot
    me = Sleeve(1000.0)
    ctx = SimpleNamespace(account=SimpleNamespace(sleeves={"sch_pairs_rev": me}), now=100 * 3600,
                          prices={c: 10.0 for c in "ABCDEF"}, can_open=True)
    b = PairsBot(list("ABCDEF"), k=1, mode=-1)
    b.name = "sch_pairs_rev"
    b.score = {c: (100, r) for c, r in zip("ABCDEF", (-0.2, -0.1, 0.0, 0.05, 0.1, 0.5))}
    monkeypatch.setattr(PairsBot, "_legs", lambda self, want, eq, k: {c: 300.0 for c in want})

    def fake_open(self, ctx, seq, want, legs, sl, acc, fresh, what):
        self._tried_no.append(next(c for c in seq if want[c] > 0))    # лонг-ногу мозг не пустил
        return [next(c for c in seq if want[c] < 0)]                  # шорт вошёл
    monkeypatch.setattr(PairsBot, "_open_legs", fake_open)
    ctx.account.close = lambda *a, **k: None
    b._rebalance(ctx, 100)
    assert b._refused == {"A": ctx.now + 3600}
    b2 = PairsBot(list("ABCDEF"), k=1, mode=-1)
    b2.load(b.to_dict())                                              # переживает перезапуск сервера
    assert b2._refused == b._refused and "_refused" not in b2.st
    seen = {}
    monkeypatch.setattr(PairsBot, "_open_legs", lambda self, ctx, seq, want, *a: seen.update(want) or [])
    b.last_rebal = None
    b._rebalance(ctx, 101)
    assert "A" not in seen and any(d > 0 for d in seen.values()), seen


def test_pairs_rest_only_for_coin_specific_refusal():
    """06.12 критик PR 576: отказ по размеру ноги (общий минимум $200) или пыль не кладут монету на отдых."""
    from tradebot.crypto.arena import _leg_refused_by_coin
    assert _leg_refused_by_coin("гэп-стресс монеты: ход 30% за час")
    assert not _leg_refused_by_coin("нога нейтральной пары $121 < $200: край «риск-офис»")
    assert not _leg_refused_by_coin("")
