"""Дневник трейдера (02.12): запись дня, CSV с обоснованием входа, кривая прибыли, команды только на чтение."""
import csv
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from tradebot.crypto import diary, panel

COLS = ["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd", "fee", "reason", "brain"]


def _write(p, cols, rows):
    with p.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def _state(tmp_path):
    now = datetime.now(timezone.utc)
    t = lambda h: (now - timedelta(hours=h)).isoformat()
    _write(tmp_path / "trades.csv", COLS, [
        dict(id="1", time_utc=(now - timedelta(days=3)).isoformat(), bot="grid", coin="SOL", action="открыта", side="лонг",
             usd="100", price="70", avg_entry="70", result_usd="0", fee="0.02", reason="старый вход", brain="одобрено"),
        dict(id="2", time_utc=t(5), bot="ladder", coin="DOGE", action="открыта", side="лонг", usd="300", price="0.06",
             avg_entry="0.06", result_usd="0", fee="0.1", reason="лесенка лонг: цена выше 50-дневной", brain="одобрено: в лимитах"),
        dict(id="3", time_utc=t(2), bot="ladder", coin="DOGE", action="закрыта", side="лонг", usd="290", price="0.058",
             avg_entry="0.06", result_usd="-8.06", fee="0.1", reason="золотой стоп", brain="выход разрешён"),
        dict(id="4", time_utc=t(1), bot="grid", coin="SOL", action="закрыта", side="лонг", usd="105", price="73",
             avg_entry="70", result_usd="4.5", fee="0.02", reason="grid take", brain="выход разрешён"),
    ])
    _write(tmp_path / "decisions.csv", ["time_utc", "bot", "coin", "side", "asked_usd", "approved_usd", "verdict", "why", "bot_basis"], [
        dict(time_utc=t(3), bot="ladder", coin="BNB", side="buy", asked_usd="461", approved_usd="0", verdict="отклонено",
             why="против рынка: BTC падает", bot_basis="x"),
        dict(time_utc=t(3), bot="grid", coin="SOL", side="buy", asked_usd="100", approved_usd="100", verdict="одобрено", why="ok", bot_basis="x"),
    ])
    (tmp_path / "tradedb").mkdir()
    _write(tmp_path / "tradedb" / "lessons.csv", ["id", "close_utc", "bot", "coin", "lesson", "apply"], [
        dict(id="x", close_utc=t(2), bot="ladder", coin="DOGE", lesson="цена сразу пошла против", apply="не добирать против BTC"),
    ])
    acc = SimpleNamespace(equity=lambda prices: 9605.83)
    return SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path, paper_capital=10000.0), account=acc, prices={},
                           day_start_equity=9590.0, peak=10315.56)


def test_build_has_day_key_trades_reasons_and_lesson(tmp_path):
    eng = _state(tmp_path)
    text, rows, st = diary.build(eng)
    assert "Дневник трейдера" in text and "$9,605.83" in text
    assert "№3" in text and "лесенка лонг: цена выше 50-дневной" in text      # обоснование входа у закрытия
    assert "не добирать против BTC" in text                                  # урок разбора
    assert "против рынка ×1" in text                                          # почему мозг не пускал
    assert len(rows) == 3 and not st                                          # сделка трёхдневной давности не попала


def test_export_csv_links_entry_reason(tmp_path):
    _state(tmp_path)
    files = diary.export_files(tmp_path, 5)
    name, data, cap = files[0]
    assert name.endswith(".csv") and data.startswith("﻿".encode())
    rows = list(csv.DictReader(data.decode("utf-8-sig").splitlines()))
    sol = [r for r in rows if r["номер"] == "4"][0]
    assert "старый вход" in sol["обоснование_входа_позиции"]
    assert len(rows) == 4


def test_curve_png(tmp_path):
    _state(tmp_path)
    rows = diary.trades_since(tmp_path, datetime.now(timezone.utc) - timedelta(days=30))
    s = diary.stats(rows)
    assert s["n"] == 2 and s["wins"] == 1
    png = diary.curve_png(rows, "t")
    assert png is None or png[:4] == b"\x89PNG"


def test_diary_commands_are_view_only():
    assert {"/diary", "/export"} <= panel.VIEW_CMDS
    assert sum(1 for x in panel.VIEW_CMDS if x == "/export") == 1
    assert "/diary" in panel.PARTNER_HELP and "/export" in panel.VIEW_HELP


def test_sent_once_a_day(tmp_path):
    import time
    now = time.time()
    assert not diary.sent_today(tmp_path, now)
    diary.remember(tmp_path, now)
    assert diary.sent_today(tmp_path, now)


def test_diary_page_renders_trades_and_positions(tmp_path):
    import json
    import threading
    from tradebot.crypto import diary_html, tradedb
    now = datetime.now(timezone.utc)
    close = now - timedelta(hours=2)
    (tmp_path / "tradedb").mkdir(exist_ok=True)
    _write(tmp_path / "tradedb" / "index.csv", tradedb.INDEX_HEADER, [
        dict(id="7", close_utc=close.isoformat(), bot="grid", coin="SOL", side="лонг", hold_h="1.5", pnl="2.5",
             pnl_pct="0.02", fees="0.04", usd_max="115", reason_in="сетка лонг", brain_in="одобрено")])
    p = tradedb.path_for(tmp_path, "7", int(close.timestamp()))
    p.parent.mkdir(parents=True, exist_ok=True)
    t0 = int(close.timestamp()) - 5400
    p.write_text(json.dumps({"open_utc": datetime.fromtimestamp(t0, timezone.utc).isoformat(), "reason_in": "сетка лонг: шаг −2%",
                             "fills": [{"time_utc": "x", "action": "открыта", "side": "лонг", "price": "70", "usd": "115"}],
                             "bars_1h": {"before": [[t0 - 3600 * i, 70, 71, 69, 70.5] for i in range(5)]},
                             "lesson": {"lesson": "вход по плану"}}))
    pos = SimpleNamespace(qty=2.0, avg=70.0)
    eng = SimpleNamespace(lock=threading.Lock(), prices={"SOL": 72.0}, cfg=SimpleNamespace(state_dir=tmp_path),
                          account=SimpleNamespace(sleeves={"grid": SimpleNamespace(positions={"SOL": pos})}))
    op = diary_html.open_positions(eng)
    assert op and abs(op[0]["upnl"] - 4.0) < 1e-9
    page = diary_html.render(tmp_path, op, 9600.0)
    assert "Дневник трейдера Mercury" in page and "сетка лонг: шаг −2%" in page and "вход по плану" in page
    assert "</script>" in page and page.count("<script>") == 1
