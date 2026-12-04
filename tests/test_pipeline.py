"""А-1 конвейер арена → учебный кошелёк → ядро и А-5 честная мерка «с открытыми» (03.12)."""
import json

from tradebot.crypto import committee, honest, pipeline, regime_book, toolkit
from tradebot.crypto.paper import Position, Sleeve

from tests.test_toolkit import _main

NOW = 1_764_800_000.0   # 03.12.2026


def _sl(realized=0.0, fees=0.0, n=0, pos=None):
    return {"capital": 10000.0, "realized": realized, "fees": fees, "funding": 0.0, "wins": n // 2,
            "losses": n - n // 2, "slip_usd": 0.0, "positions": pos or {}}


def _arena(sd, account, prices, first_h=24, now=NOW):
    ad = sd / "arena"
    ad.mkdir(parents=True, exist_ok=True)
    (ad / "state.json").write_text(json.dumps({"account": account}))
    (ad / "arena_feed.json").write_text(json.dumps({"prices": prices}))
    from datetime import datetime, timezone
    t = datetime.fromtimestamp(now - first_h * 3600, timezone.utc).isoformat(timespec="seconds")
    lines = ["time_utc,bot,coin,side,qty,price,notional,fee,realized_pnl,reason"]
    lines += [f"{t},{b},BTC,buy,1,100,100,0.1,0,вход" for b in account]
    (ad / "journal.csv").write_text("\n".join(lines) + "\n")
    return ad


def test_honest_row_sees_hidden_loss():
    s = Sleeve(10000.0, realized=120.0, fees=20.0, wins=40)
    s.positions = {"ETH": Position(qty=10.0, avg=100.0)}
    r = honest.row(s, {"ETH": 80.0})
    assert r["closed"] == 100.0 and r["open"] == -200.0 and r["total"] == -100.0
    assert "прячет минус" in r["hides"]
    ok = honest.row(_sl(realized=100.0, n=30), {})
    assert ok["total"] == 100.0 and not ok["hides"] and ok["n"] == 30


def test_pipeline_promotes_only_honest_standalone_bots(tmp_path, monkeypatch):
    monkeypatch.setenv("SCHOOL", "on")
    acc = {"pairs": _sl(realized=300.0, fees=50.0, n=40),                         # +250 с открытыми → в кошелёк
           "flush": _sl(realized=400.0, fees=10.0, n=40,                          # прячет минус → нет
                       pos={"ETH": {"qty": 10.0, "avg": 100.0}}),
           "rotation": _sl(realized=90.0, n=12),                                  # мало сделок → нет
           "coin": _sl(realized=50.0, n=60),                                      # контроль → нет
           "orig_grid": _sl(realized=900.0, n=80)}                                # копия ядра → карточкой
    _arena(tmp_path, acc, {"ETH": 50.0, "BTC": 100.0})
    st, lines = pipeline.run(tmp_path, NOW)
    assert set(st["promoted"]) == {"pairs"}
    assert st["promoted"]["pairs"]["fam"] == "neutral"
    txt = "\n".join(lines)
    assert "sch_pairs" in txt and "flush" in txt and "прячет минус" in txt
    sp = pipeline.promoted_specs(tmp_path)["pairs"]
    assert sp["regimes"] == {r for r, f in regime_book.BOOK.items() if "neutral" in f} and sp["neutral"]
    # второй прогон в тот же день не дублирует
    st2, _ = pipeline.run(tmp_path, NOW + 60)
    assert list(st2["promoted"]) == ["pairs"]


def test_pipeline_waits_six_hours(tmp_path):
    _arena(tmp_path, {"pairs": _sl(realized=300.0, n=40)}, {}, first_h=2)
    st, lines = pipeline.run(tmp_path, NOW)
    assert not st["promoted"] and "часов 2/6" in "\n".join(lines)


def test_wallet_gets_promoted_bot_and_drops_loser(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    _arena(tmp_path, {"pairs": _sl(realized=300.0, n=40)}, {}, now=e.now)
    st0, _ = pipeline.run(tmp_path, e.now)
    assert "pairs" in st0["promoted"], st0
    ev = toolkit.tick(e)
    assert "sch_pairs" in ev and "sch_pairs" in e.account.sleeves
    assert "sch_pairs" in {b.name for b in e.bots}
    e.desk.state = 0                                    # боковик: нейтральная стратегия работает
    monkeypatch.setattr(toolkit, "fast_down", lambda e: False)
    assert "sch_pairs" in toolkit.choose(e, "range")
    assert toolkit.sides("sch_pairs", "range") == [-1, 1]
    w = regime_book.main_weights("range", e)
    assert w.get("sch_pairs", 0) > 0
    # рукав кошелька: 30+ сделок и минус с открытыми → конвейер снимает, новых входов нет
    sl = e.account.sleeves["sch_rally_short"]
    sl.realized, sl.wins, sl.losses = -150.0, 10, 25
    pipeline.run(tmp_path, e.now + 3600, e)              # база для рукавов кошелька — при первом прогоне
    sl.realized, sl.wins, sl.losses = -400.0, 20, 50
    st, _ = pipeline.run(tmp_path, e.now + 7200, e)
    assert "sch_rally_short" in st["dropped"]
    assert "sch_rally_short" not in toolkit.choose(e, "down")
    c = e.cfg.coins[0]
    assert "снят конвейером" in toolkit.refuse(e, "sch_rally_short", -1.0)
    q, _, why = e.brain._check_open("sch_rally_short", c, -1.0, e.prices[c], False)
    assert q == 0


def test_committee_shows_open_and_runs_pipeline(tmp_path, monkeypatch):
    monkeypatch.setenv("SCHOOL", "on")
    _arena(tmp_path, {"pairs": _sl(realized=300.0, n=40)}, {})
    p, txt = committee.meeting(tmp_path, NOW)
    body = p.read_text()
    assert "С открытыми" in body and "Конвейер" in body and "sch_pairs" in body
    assert "Конвейер" in txt
    assert json.loads((tmp_path / "honest.json").read_text())["arena"]["pairs"]["total"] == 300.0


def test_pipeline_off(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPELINE", "off")
    _arena(tmp_path, {"pairs": _sl(realized=300.0, n=40)}, {})
    st, lines = pipeline.run(tmp_path, NOW)
    assert not st.get("promoted") and "выключен" in "\n".join(lines)
    assert pipeline.promoted_specs(tmp_path) == {}


def test_promoted_bot_survives_restart(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    _arena(tmp_path, {"pairs": _sl(realized=300.0, n=40)}, {}, now=e.now)
    pipeline.run(tmp_path, e.now)
    e2 = _main(tmp_path, monkeypatch)                  # перезапуск сервера: рукав создаётся сразу, позиции не теряются
    assert "sch_pairs" in {b.name for b in e2.bots} and "sch_pairs" in e2.account.sleeves


def test_one_family_does_not_fill_wallet(tmp_path, monkeypatch):
    monkeypatch.setenv("SCHOOL", "on")
    acc = {"dca": _sl(realized=500.0, n=500), "dca_nochase": _sl(realized=300.0, n=400),
           "dca_noadd": _sl(realized=200.0, n=400), "pairs": _sl(realized=100.0, n=40)}
    _arena(tmp_path, acc, {})
    st, _ = pipeline.run(tmp_path, NOW)
    fams = [v["fam"] for v in st["promoted"].values()]
    assert set(st["promoted"]) == {"dca", "pairs"} and fams.count("meanrev") == 1
    st, _ = pipeline.run(tmp_path, NOW + 86400)
    assert sum(1 for v in st["promoted"].values() if v["fam"] == "meanrev") == 2


def test_hourly_drop_only_does_not_promote(tmp_path, monkeypatch):
    """04.12 «чинить сразу»: раз в час конвейер только снимает рукав в минусе; приём с арены — утром."""
    e = _main(tmp_path, monkeypatch)
    _arena(tmp_path, {"pairs": _sl(realized=300.0, n=40)}, {}, now=e.now)
    sl = e.account.sleeves["sch_rally_short"]
    sl.realized, sl.wins, sl.losses = -150.0, 10, 25
    pipeline.run(tmp_path, e.now, e, promote=False)        # база рукава
    sl.realized, sl.wins, sl.losses = -400.0, 20, 50
    st, lines = pipeline.run(tmp_path, e.now + 3600, e, promote=False)
    assert "sch_rally_short" in st["dropped"] and lines
    assert "pairs" not in (st.get("promoted") or {})
    assert "sch_rally_short" in pipeline.dropped(tmp_path)


def test_tightening_core_copy_goes_through(tmp_path, monkeypatch):
    """04.12: копия ядра, которая только ужесточает риск (grid_cap), идёт конвейером; меняющая стратегию (grid_l5) — нет."""
    monkeypatch.setenv("SCHOOL", "on")
    assert pipeline.tightening("grid_cap") and pipeline.tightening("ladder_cap")
    assert not pipeline.tightening("grid_l5") and not pipeline.tightening("grid_same")
    acc = {"grid_cap": _sl(realized=200.0, n=150), "grid_same": _sl(realized=-50.0, n=60),
           "grid_l5": _sl(realized=900.0, n=200), "orig_grid": _sl(realized=500.0, n=200)}
    _arena(tmp_path, acc, {})
    st, lines = pipeline.run(tmp_path, NOW)
    assert set(st["promoted"]) == {"grid_cap"} and st["promoted"]["grid_cap"]["tighten"]
    assert st["promoted"]["grid_cap"]["base"] == "grid"


def test_tightening_copy_must_beat_twin(tmp_path, monkeypatch):
    monkeypatch.setenv("SCHOOL", "on")
    _arena(tmp_path, {"grid_cap": _sl(realized=20.0, n=150), "grid_same": _sl(realized=80.0, n=60)}, {})
    st, lines = pipeline.run(tmp_path, NOW)
    assert not st["promoted"] and "хуже двойника grid_same" in "\n".join(lines)


def test_tightening_copy_trades_in_main_wallet(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    _arena(tmp_path, {"grid_cap": _sl(realized=200.0, n=150)}, {}, now=e.now)
    pipeline.run(tmp_path, e.now)
    toolkit.tick(e)
    b = next(b for b in e.bots if b.name == "sch_grid_cap")
    assert getattr(b, "loss_cap", None) == 0.01
    assert "sch_grid_cap" in toolkit.choose(e, "range")


def test_wallet_counter_rebases_after_account_reset(tmp_path, monkeypatch):
    """04.12: после сброса счёта счётчик рукава меньше базы — база обнуляется, сделок в кошельке не бывает меньше нуля."""
    e = _main(tmp_path, monkeypatch)
    sl = e.account.sleeves["sch_rally_short"]
    sl.realized, sl.wins, sl.losses = 10.0, 14, 14
    pipeline.run(tmp_path, e.now, e, promote=False)        # база 28 сделок
    sl.realized, sl.wins, sl.losses = -30.0, 5, 10          # после сброса: 15 новых сделок в минусе
    st, _ = pipeline.run(tmp_path, e.now + 3600, e, promote=False)
    w = st["wallet"]["sch_rally_short"]
    assert w["n"] == 15 and w["total"] < 0                  # было −13 сделок и +$
    sl.realized, sl.wins, sl.losses = -200.0, 10, 25        # 35 сделок после сброса, минус — снимается
    st, _ = pipeline.run(tmp_path, e.now + 7200, e, promote=False)
    assert "sch_rally_short" in st["dropped"]


def test_arena_judged_only_after_epoch(tmp_path, monkeypatch):
    """Правило №9 (04.12): конвейер арены судит только сделки после границы epoch.cut — старый плюс не поднимает
    бота в кошелёк, старый минус не держит его за дверью. Сторож класса «вердикт по сделкам прошлой эпохи»."""
    from datetime import datetime, timezone
    monkeypatch.setenv("SCHOOL", "on")
    acc = {"pairs": _sl(realized=300.0, fees=50.0, n=45),        # плюс заработан до границы, после — 5 сделок
           "flush": _sl(realized=-500.0, n=80)}                   # минус до границы, после — 35 плюсовых сделок
    ad = _arena(tmp_path, acc, {"BTC": 100.0})
    cut = NOW - 10 * 3600
    (ad / "reset_t.json").write_text(json.dumps({"phase": "done", "t_begin": cut}))
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")  # noqa: E731
    rows = [f"{iso(cut - 3600)},pairs,BTC,sell,1,110,110,0.1,40,выход"] * 40
    rows += [f"{iso(cut + 3600)},pairs,BTC,sell,1,110,110,0.1,1,выход"] * 5
    rows += [f"{iso(cut - 3600)},flush,BTC,sell,1,90,90,0.1,-20,выход"] * 40
    rows += [f"{iso(cut + 1800 + i)},flush,BTC,sell,1,110,110,0.1,8,выход" for i in range(35)]
    with (ad / "journal.csv").open("a") as f:
        f.write("\n".join(rows) + "\n")
    c = {r["bot"]: r for r in pipeline.arena_candidates(tmp_path, NOW)}
    assert c["pairs"]["n"] == 5 and not c["pairs"]["ok"] and "сделок 5/30" in c["pairs"]["why"]
    assert c["flush"]["n"] == 35 and c["flush"]["total"] > 0
    assert "с открытыми" not in c["flush"]["why"] and "7 дней" not in c["flush"]["why"]
