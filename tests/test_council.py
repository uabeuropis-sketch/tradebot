"""Ученик и совет Центра принятия решений (29.11.2026)."""
import csv
import json
import random

from tradebot.crypto import council, learn, tradedb
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar


def _index(db, rows):
    db.mkdir(parents=True, exist_ok=True)
    with (db / "index.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=tradedb.INDEX_HEADER)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in tradedb.INDEX_HEADER})


def _rows(n_bad=60, n_ok=60, day="2026-11-10"):
    """Сделки на 6 разных днях: ученик считает t по дневным средним (01.12), одна дата — не доказательство."""
    rnd = random.Random(1)
    y, m, d0 = day.split("-")
    dd = lambda i: f"{y}-{m}-{int(d0) + i % 6:02d}"  # noqa: E731
    out = []
    for i in range(n_bad):    # fastbo в падающем рынке стабильно теряет
        out.append({"id": f"b{i}", "close_utc": f"{dd(i)}T10:00:00", "bot": "fastbo", "base": "fastbo", "side": "лонг",
                    "regime": "-1", "btc_24h": "0.0", "atr_pct": "0.008", "pnl_pct": str(-0.01 + rnd.gauss(0, 0.005)),
                    "pnl": "-10", "mfe_pct": "0.02", "giveback_pct": "0.018"})
    for i in range(n_ok):
        out.append({"id": f"g{i}", "close_utc": f"{dd(i)}T10:00:00", "bot": "fastbo", "base": "fastbo", "side": "лонг",
                    "regime": "1", "btc_24h": "0.0", "atr_pct": "0.008", "pnl_pct": str(0.004 + rnd.gauss(0, 0.01)),
                    "pnl": "5", "mfe_pct": "0.02", "giveback_pct": "0.018"})
    return out


def test_learner_finds_losing_cell_and_hypotheses(tmp_path):
    _index(tmp_path / "tradedb", _rows())
    text = learn.daily(tmp_path, now=1_764_000_000)
    rules = json.loads((tmp_path / "learn" / "rules.json").read_text())
    assert any(r["bot"] == "fastbo" and r["value"] == "падение" for r in rules)
    assert not any(r["value"] == "рост" for r in rules)
    hyp = (tmp_path / "learn" / "hypotheses.csv").read_text()
    assert "падение" in hyp and "трейлингом" in hyp            # отдаёт 90% лучшего хода
    assert "Ученик" in text and (tmp_path / "learn" / "notes.md").exists()
    learn.daily(tmp_path, now=1_764_000_000)                    # повтор не плодит те же гипотезы
    assert (tmp_path / "learn" / "hypotheses.csv").read_text() == hyp


def test_learner_t_is_by_days_not_trades(tmp_path):
    """Аудит 01.12: 60 почти одинаковых сделок за один день не дают t в тысячи."""
    rows = [{"bot": "ladder", "close_utc": "2026-11-30T10:00:00", "pnl_pct": str(0.0078 + i * 1e-6)} for i in range(60)]
    st = {(s["bot"], s["feature"]): s for s in learn.stats(rows)}
    assert st[("ladder", "все")]["t"] == 0.0 and st[("ladder", "все")]["days"] == 1


def test_rule_born_date_kept_and_out_of_sample():
    old = [{"bot": "x", "feature": "режим", "value": "падение", "born": "2026-11-01"}]
    new = council.learn.merge_rules(old, [{"bot": "x", "feature": "режим", "value": "падение", "born": "2026-11-29",
                                           "mult": 0.5}])
    assert new[0]["born"] == "2026-11-01"
    rows = [{"bot": "x", "close_utc": "2026-10-30T00:00:00", "regime": "-1", "side": "лонг", "pnl": "-100"},
            {"bot": "x", "close_utc": "2026-11-05T00:00:00", "regime": "-1", "side": "лонг", "pnl": "-10"}]
    ev = learn.evaluate(new, rows)
    assert ev[0]["oos_n"] == 1 and ev[0]["oos_gain"] == 5.0     # до рождения не считается


def test_council_rule_chairman_applies_within_whitelist(tmp_path):
    arena_dir = tmp_path / "arena"
    rows = _rows(day="2026-11-01")
    _index(arena_dir / "tradedb", rows)
    learn.daily(arena_dir, now=1_793_491_200)                   # правило рождается 01.11
    _index(arena_dir / "tradedb", rows + [dict(r, id="n" + r["id"], close_utc="2026-11-20T10:00:00") for r in rows])
    text, props = council.run(arena_dir, None, now=1_795_910_400, use_ai=False)
    st = council.load_state(arena_dir)
    assert st["active_rules"] == [["fastbo", "режим", "падение"]]   # «сторона: лонг» = весь бот, не правило
    assert any(n.startswith("c_fastbo_tr1") for n in st["copies"])     # отдаёт прибыль → копия с трейлингом
    assert "Совет" in text and props == []
    assert list((arena_dir / "council").glob("*.md"))


def test_validate_rejects_risk_and_out_of_bounds(tmp_path):
    rep = {"защитник": {"rules": [{"bot": "a", "feature": "режим", "value": "рост"}]}}
    cst = council.load_state(tmp_path)
    acts = council.validate({"rules_on": [["a", "режим", "рост"], ["b", "x", "y"]],
                             "add_copies": [{"base": "fastbo", "params": {"risk": 0.05}},
                                            {"base": "fastbo", "params": {"trail_r": 10}},
                                            {"base": "orig_grid", "params": {"trail_r": 1}},
                                            {"base": "grid", "params": {"stall_h": 12}}],
                             "retire": ["fastbo", "c_none"]}, rep, cst)
    assert acts["rules_on"] == [["a", "режим", "рост"]]
    assert [c["base"] for c in acts["add_copies"]] == ["grid"]
    assert acts["retire"] == []


def test_brain_halves_size_on_learned_rule(tmp_path):
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=False)
    t0 = 1_764_000_000 - 1_764_000_000 % 3600
    e.hist["SOL"] = [Bar(t0 + i * 3600, 100, 101, 99, 100) for i in range(30)]
    e.now = t0 + 29 * 3600
    e.prices = {"SOL": 100.0}
    e.learn_rules = {"grid": {("сторона", "шорт")}}
    e.account.fill("grid", "SOL", 1, 100.0, True, "лонг")
    assert abs(e.account.sleeves["grid"].pos("SOL").qty - 1) < 1e-9
    e.account.fill("grid", "SOL", -1, 100.0, True, "закрыть")          # выход не трогаем
    e.account.fill("grid", "SOL", -1, 100.0, True, "шорт")
    assert abs(e.account.sleeves["grid"].pos("SOL").qty + 0.5) < 1e-9
    assert any("ученик" in r[7] for r in e.brain.recent)


def test_arena_starts_council_copies(tmp_path, monkeypatch):
    monkeypatch.setenv("ARENA_EXTRA_COINS", "")
    from tradebot.crypto.arena import ArenaEngine
    council.save_state(tmp_path / "arena", {"copies": {"c_fastbo_tr1p5": {"base": "fastbo", "params": {"trail_r": 1.5},
                                                                        "born": "2026-11-29"},
                                                       "c_bad": {"base": "fastbo", "params": {"risk": 1}, "born": "x"}},
                                            "retired": [], "active_rules": [["fastbo", "режим", "падение"]]})
    a = ArenaEngine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=True)
    assert "c_fastbo_tr1p5" in a.arena_names and "c_bad" not in a.arena_names
    b = next(x for x in a.bots if x.name == "c_fastbo_tr1p5")
    assert b.trail_r == 1.5 and a.learn_rules == {"fastbo": {("режим", "падение")}}


def test_conflict_rejections_logged_once_per_hour(tmp_path, monkeypatch):
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=True)
    t0 = 1_764_000_000 - 1_764_000_000 % 3600
    e.hist["SOL"] = [Bar(t0 + i * 3600, 100, 101, 99, 100) for i in range(30)]
    e.now = t0 + 29 * 3600
    e.prices = {"SOL": 100.0}
    from tradebot.crypto import regime_book
    monkeypatch.setattr(regime_book, "family", lambda b: "одна")   # 05.12 Д-66: встречно нельзя только в своей семье
    e.account.fill("trend", "SOL", -1, 100.0, True, "шорт")
    for i in range(5):
        e.now += 60
        e.account.fill("grid", "SOL", 1, 100.0, True, "лонг")
    rows = (tmp_path / "decisions.csv").read_text().count("конфликт")
    assert rows == 1 and e.brain.day["отклонено"] == 5
    e.now += 3600
    e.account.fill("grid", "SOL", 1, 100.0, True, "лонг")
    assert (tmp_path / "decisions.csv").read_text().count("конфликт") == 2


def test_vote_button_keeps_full_id(tmp_path, monkeypatch):
    from tradebot.crypto import panel as P
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=True)
    p = P.CryptoPanel(e, token="x", chat_id="1", partner_ids="", viewer_ids="", group_id="-100")
    sent = []
    monkeypatch.setattr(p, "_call", lambda m, **kw: sent.append(kw) or {})
    p.post_vote("С-1", "предложение")
    p.post_vote("Р-7", "решение")
    assert sent[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "v:С-1:y"
    assert sent[1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "v:7:y"
    p.on_callback({"data": "v:С-1:y", "from": {"id": 1, "first_name": "Stan"}, "message": {}, "id": "q"})
    rows = (tmp_path / "votes.csv").read_text()
    assert ",С-1,Stan,owner,да," in rows and ",Р-1," not in rows


def test_passive_proposals_dropped(tmp_path):
    rep = {"защитник": {"rules": []}}
    acts = council.validate({"propose_main": ["Пока ничего не менять: мало сделок", "Продолжать наблюдение",
                                              "Снизить шаг сетки до 1.5%: на арене копия лучше после 40 сделок"]},
                            rep, council.load_state(tmp_path))
    assert acts["propose_main"] == ["Снизить шаг сетки до 1.5%: на арене копия лучше после 40 сделок"]
