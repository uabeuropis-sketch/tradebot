"""03.12 А-7: живой статус стратегий базы по режимам (kb/live.py)."""
import csv
import json

from tradebot.kb import live


def test_strategy_of_maps_copies_and_skips_control():
    assert live.strategy_of("ladder_a5") == "ladder"
    assert live.strategy_of("orig_trend") == "trend_core"
    assert live.strategy_of("grid_short") == "grid_short"
    assert live.strategy_of("sch_rally_short") == "rally_short"
    assert live.strategy_of("ahl_trend") == "tsmom"
    assert live.strategy_of("cta") == "tsmom"
    assert live.strategy_of("coin_m15") == ""


def _journal(p, rows):
    with p.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time_utc", "bot", "coin", "side", "qty", "price", "notional", "fee", "realized_pnl", "reason"])
        w.writerows(rows)


def test_build_counts_closes_by_entry_regime_and_skips_duty_and_repeats(tmp_path, monkeypatch):
    t0 = 1796000400
    regs = {t0 // 3600 * 3600 + 3600 * i: "down" for i in range(200)}
    monkeypatch.setattr(live, "regimes", lambda folder, sd: regs)
    (tmp_path / "arena").mkdir()
    rows = []
    for i in range(25):                      # 25 закрытий лесенки в плюс
        rows += [[f"2026-12-01T{i % 24:02d}:00:00+00:00", "ladder_a5", "ETH", "buy", "1", "100", "100", "0", "0", "вход"],
                 [f"2026-12-01T{i % 24:02d}:30:00+00:00", "ladder_a5", "ETH", "sell", "1", "101", "101", "0", "1", "выход"]]
    rows += [["2026-12-01T05:00:00+00:00", "carry", "BTC", "buy", "1", "100", "100", "0", "0", "дежурство: бот без позиций"],
             ["2026-12-01T06:00:00+00:00", "carry", "BTC", "sell", "1", "90", "90", "0", "-10", "золотой стоп"],
             ["2026-12-01T06:01:00+00:00", "carry", "BTC", "sell", "1", "90", "90", "0", "-10", "золотой стоп повтор"]]
    _journal(tmp_path / "arena" / "journal.csv", rows)
    (tmp_path / "arena" / "state.json").write_text(json.dumps({"account": {"ladder_a5": {}, "pairs": {}}}))
    r = live.build(tmp_path, tmp_path, now=1796000400 + 86400 * 3)
    lad = r["strategies"]["ladder"]
    assert lad["by"]["down"]["n"] == 25 and lad["by"]["down"]["verdict"] == "работает"
    assert lad["status"].startswith("проверено вживую")
    assert "funding_carry" not in [k for k, v in r["strategies"].items() if v["by"]]   # дежурство и повтор — мимо
    assert r["strategies"]["pairs"]["status"].startswith("гипотеза: мало")            # бот есть, сделок нет
    assert r["strategies"]["rsi2_crypto"]["status"] == "гипотеза: бота нет, живых цифр нет"
    assert r["cover"]["total"] == len(__import__("tradebot.kb", fromlist=["x"]).STRATEGIES) and r["cover"]["judged"] == 1
    assert "ladder" in r["by_regime"]["down"]["works"]
    assert (tmp_path / "kb_live.json").exists()
    assert live.factor(live.load(tmp_path), "ladder", "down")[0] == 1.25
    assert "ladder" in live.brief(tmp_path, "down") and len(live.brief(tmp_path).encode()) <= 1500


def test_verdict_and_evidence_come_from_the_same_sample(tmp_path, monkeypatch):
    """04.12 сверка с правилами: trend_core −$8 864 за 30 дней получал «работает ×1,25» по нескольким плюсам после
    эпохи, а «164 в плюс» брались из 30 дней. Сторож: цифры вердикта — из той же выборки, что его вынесла."""
    from tradebot.kb import select
    t0 = 1796000400
    regs = {t0 // 3600 * 3600 + 3600 * i: "down" for i in range(400)}
    monkeypatch.setattr(live, "regimes", lambda folder, sd: regs)
    monkeypatch.setenv("MAIN_EPOCH_UTC", "2026-12-04T00:00:00+00:00")
    (tmp_path / "arena").mkdir()
    rows = []
    for i in range(40):                      # до эпохи: 40 убытков тренда
        rows += [[f"2026-12-02T{i % 24:02d}:00:00+00:00", "orig_trend", "ETH", "sell", "1", "100", "100", "0", "0", "вход"],
                 [f"2026-12-02T{i % 24:02d}:30:00+00:00", "orig_trend", "ETH", "buy", "1", "110", "110", "0", "-10", "стоп"]]
    for i in range(22):                      # после эпохи: 22 мелких плюса
        rows += [[f"2026-12-04T{i:02d}:00:00+00:00", "orig_trend", "ETH", "sell", "1", "100", "100", "0", "0", "вход"],
                 [f"2026-12-04T{i:02d}:30:00+00:00", "orig_trend", "ETH", "buy", "1", "99", "99", "0", "1", "выход"]]
    _journal(tmp_path / "arena" / "journal.csv", rows)
    (tmp_path / "arena" / "state.json").write_text(json.dumps({"account": {"orig_trend": {}}}))
    r = live.build(tmp_path, tmp_path, now=1796000400 + 86400 * 4)
    c = r["strategies"]["trend_core"]["by"]["down"]
    assert c["verdict"] == "работает" and c["n"] == 22 and c["wins"] == 22 and c["pnl"] > 0
    assert c["n30"] == 62 and c["pnl30"] < 0                                # прошлое — знание, видно отдельно
    k, lvl, _ = select.size_of("trend_core", "down", r)
    assert k == 1.0, lvl                                                     # не ×1,25: 22 плюса, а не 40+22
