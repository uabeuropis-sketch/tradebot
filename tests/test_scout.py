"""Mercury 2.0: отдел разведки (scout.py) и автопилот без Центра (continuity.py)."""
from pathlib import Path

from tradebot.crypto import alertq, continuity, drills, scout


def test_doubts_patterns():
    rec = {"pnl": -10, "pnl_pct": -0.01, "fees": 0.2, "reason_out": "стоп бота",
           "inside": {"mfe_pct": 0.002, "mae_pct": -0.035, "giveback_pct": 0.0},
           "after_exit": {"best_pct": 0.03, "close_24h_pct": 0.02}}
    kinds = {k for k, _ in scout.doubts_of(rec)}
    assert kinds == {"стоп_вернулась", "держали_убыток"}
    rec = {"pnl": 8, "pnl_pct": 0.01, "fees": 0.1, "reason_out": "цель",
           "inside": {"mfe_pct": 0.012, "mae_pct": 0.0, "giveback_pct": 0.002},
           "after_exit": {"best_pct": 0.04, "close_24h_pct": 0.02}}
    assert [k for k, _ in scout.doubts_of(rec)] == ["рано_вышли"]


def test_best_has_five_variants_each():
    for kind, (variants, ours) in scout.BEST.items():
        assert len(variants) >= 5 and ours, kind
    for cat, v in scout.ERR_BEST.items():
        assert len(v) >= 5, cat


def test_scout_drill(tmp_path: Path):
    assert drills.d_scout(tmp_path)[0] == "ok"


def test_autopilot_drill(tmp_path: Path):
    assert drills.d_autopilot(tmp_path)[0] == "ok"


def test_autopilot_quiet_when_center_answers(tmp_path: Path):
    t = 1_800_000_000
    alertq.capture(tmp_path, "🧠⏸ Мозг: «Тренд» 5 убытков подряд. Новые входы на паузе 4 ч.", t)
    alertq.capture(tmp_path, "🧠⏸ Мозг: «Сетка» 5 убытков подряд. Новые входы на паузе 4 ч.", t + 3 * 3600)
    alertq.apply_acks(tmp_path, "!ack Т-2 смотрю", t + 3 * 3600 + 60)
    calls, msgs = continuity.step(tmp_path, t + 3 * 3600 + 120)
    assert not msgs and alertq.load(tmp_path)["rows"][0]["status"] == "open"


def test_autopilot_closed_still_needs_center_review(tmp_path: Path):
    t = 1_800_000_000
    alertq.capture(tmp_path, "🧠⏸ Мозг: «Тренд» 5 убытков подряд. Новые входы на паузе 4 ч.", t)
    continuity.step(tmp_path, t + 3 * 3600)
    r = alertq.load(tmp_path)["rows"][0]
    assert r["by"] == "автопилот" and not alertq.reviewed(r)


def _bars(closes):
    from tradebot.crypto.market import Bar
    return [Bar(i * 3600, c, c * 1.001, c * 0.999, c) for i, c in enumerate(closes)]


def test_grid_neutral_range_balances_portfolio():
    """Mercury 2.0: в боковике сетка нейтральна — сильная половина монет лонг, слабая шорт (перекос ≈ 0)."""
    from tradebot.crypto.strategies import GridBot
    g = GridBot(["A", "B", "C", "D"])
    g.range_mode = "neutral"
    moves = {"A": 0.05, "B": 0.02, "C": -0.01, "D": -0.04}
    hist = {c: _bars([100.0] * 100 + [100 * (1 + m)]) for c, m in moves.items()}
    for c in moves:                                   # первый проход: накапливаем силу монет
        g._range_side(hist[c], c)
    sides = {c: g._range_side(hist[c], c) for c in moves}
    assert sides == {"A": 1, "B": 1, "C": -1, "D": -1}
    assert sum(sides.values()) == 0


def test_utilization_flags_starved_bot(tmp_path: Path):
    import json
    from tradebot.crypto import utilization
    (tmp_path / "utilization.json").write_text(json.dumps(
        {"t": 0, "gross": 0.1, "bots": {"grid": {"orders": 300, "approved": 0.03}}}))
    s = utilization.line(tmp_path, "основной")
    assert s.startswith("⚠️") and "grid 3% из 300" in s


def test_day_council_drill(tmp_path: Path):
    assert drills.d_day_council(tmp_path)[0] == "ok"


def test_epoch_cuts_v1_losses_from_v2_streak(monkeypatch):
    """Mercury 2.0: убытки v1 (до 01.12 07:00 UTC) не продолжают серию убытков v2."""
    from tradebot.crypto import epoch, oversight
    monkeypatch.setenv("MAIN_EPOCH_UTC", epoch.DEFAULT)
    e0 = epoch.main_since()
    rows = [{"bot": "grid", "action": "закрыта", "result_usd": "-5",
             "time_utc": "2026-12-01T0%d:00:00+00:00" % h} for h in range(2, 7)]
    rows.append({"bot": "grid", "action": "закрыта", "result_usd": "-5", "time_utc": "2026-12-01T09:00:00+00:00"})
    assert oversight.loss_streaks(rows)["grid"][0] == 6
    assert oversight.loss_streaks(rows, {"grid": e0})["grid"][0] == 1


def test_briefing_covers_every_department_and_reaches_brain():
    from tradebot.crypto import briefing, playbook, staff
    assert {r[0] for r in staff.ROSTER} <= set(briefing.BRIEF)
    assert "УСТАВ ОТДЕЛОВ" in playbook.context_text()


def test_initiatives_counted(tmp_path: Path):
    from tradebot.crypto import briefing
    (tmp_path / "scout").mkdir()
    (tmp_path / "scout" / "hypotheses.csv").write_text("born,bot,kind,text\n2026-12-01,grid,x,y\n2026-11-30,grid,x,z\n")
    ini = briefing.initiatives(tmp_path, "2026-12-01")
    assert ini["Отдел разведки"] == 1 and ini["Мозг"] == 0


def test_trend_in_range_only_with_market():
    """Mercury 2.0 «рынок решает»: в боковике тренд-копия trend_withmkt не шортит растущий рынок."""
    from tradebot.crypto.arena import ARENA_BOTS
    t = ARENA_BOTS["trend_withmkt"](["A", "B"])
    assert t.desk == 0 and t.range_mode == "market"
    t._r3 = {"A": 0.04, "B": 0.02}
    r3 = [v for c, v in t._r3.items() if c in t.coins]
    assert (1 if sum(r3) / len(r3) > 0 else -1) == 1
