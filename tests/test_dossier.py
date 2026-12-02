"""Досье стратегий: каждый бот находит своё досье, голос в решении мозга, ссылка в плане, довод в решении по акциям."""
from tradebot.desk import dossier
from tradebot.crypto import decide as dc


def test_all_dossiers_parsed():
    ds = dossier.load()
    assert len(ds) >= 20
    for d in ds.values():
        assert d["keys"] and d["rule"] and d["floor"] is not None, d["id"]


def test_find_by_prefix_and_copies():
    assert dossier.ref("grid").startswith("Д-1")
    assert dossier.ref("orig_trend") == dossier.ref("trend")
    assert dossier.ref("v1_ladder·v1") == dossier.ref("ladder")
    assert dossier.ref("fastbo_m15") == dossier.ref("breakout")
    assert dossier.ref("rsi2_2x").startswith("Д-16")
    assert dossier.ref("opt_wheel").startswith("Д-18")
    assert dossier.ref("nonexistent_bot") == ""


def test_arena_bots_all_have_dossier():
    from tradebot.crypto import arena
    names = list(arena.ARENA_BOTS) + list(getattr(arena, "DESK_BASE", {}).values())
    assert [n for n in names if not dossier.find(n)] == []


def test_vote_rule_and_breakdown(monkeypatch):
    v = dossier.vote("grid", 5, 1, -50)                 # мало сделок — только правило
    assert v[1] == 0 and "сетка" in v[2]
    v = dossier.vote("trend", 172, 40, -4625)           # 23% < 25% и минус — поломка
    assert v[1] == -1 and "поломки" in v[2]
    assert dossier.vote("grid", 489, 450, 374)[1] == 0  # работает
    assert dossier.vote("trend", 30, 5, +100)[1] == 0   # мало плюсовых, но итог в плюсе — тренд так и живёт
    d = dc.decide({"laws": [dossier.vote("trend", 172, 40, -4625)], "bot": "trend", "coin": "BTC", "side": "лонг",
                   "price": 100.0, "atr": 1.0, "usd": 100.0})
    assert d["mult"] < 1 and "досье Д-4" in d["text"]
    monkeypatch.setenv("DOSSIER_VOICE", "off")
    assert dossier.vote("trend", 172, 40, -4625) is None


def test_brief_has_all():
    t = dossier.brief()
    assert "Д-1 Сетка" in t and "Д-20" in t


def test_stock_gate_cites_dossier(tmp_path):
    from tradebot.desk.gate import Ask, Gatekeeper
    from tradebot.desk.spec import STOCKS
    g = Gatekeeper(STOCKS, tmp_path, "А")
    a = Ask(bot="orb_4x", symbol="SPY", side=1, price=100.0, stop=99.0, now=0.0, overnight=False, equity=1000, peak=1000)
    d = g.decide(a)
    assert any("досье Д-20" in r for r in d.reasons) and d.mult == 1
    a.recent = [-5.0] * 20 + [3.0] * 3
    d = g.decide(a)
    assert d.mult < 1 and any("поломки" in r for r in d.reasons)
