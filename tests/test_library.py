import csv
import json
import time
from pathlib import Path
from types import SimpleNamespace

from tradebot.crypto import checkup, heads, library, staff


def _csv(p: Path, head, rows):
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(head)
        w.writerows(rows)


def _state(tmp: Path) -> Path:
    sd = tmp / "crypto"
    did = "М-0112-0930-grid-BTC"
    _csv(sd / "trades.csv", ["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry",
                             "result_usd", "fee", "reason", "brain"],
         [["7", "2026-12-01T09:30:05+00:00", "grid", "BTC", "открыта", "лонг", "100", "1", "1", "0", "0.1", "сетка",
           f"{did} одобрено: в пределах лимитов"],
          ["8", "2026-12-01T11:00:00+00:00", "grid", "BTC", "закрыта", "лонг", "100", "1", "1", "2", "0.1", "цель", "выход"]])
    _csv(sd / "dossiers.csv", ["time_utc", "bot", "coin", "decision_id", "reasoning"],
         [["2026-12-01T09:30:00+00:00", "grid", "BTC", did, "⚖️ правила: ок"]])
    _csv(sd / "decisions.csv", ["time_utc", "bot", "coin", "side", "asked_usd", "approved_usd", "verdict", "why", "bot_basis"],
         [["2026-12-01T09:30:00+00:00", "grid", "BTC", "лонг", "100", "100", "одобрено", "лимиты", ""]])
    _csv(sd / "tradedb" / "index.csv", ["id", "close_utc", "bot", "coin", "side", "pnl"],
         [["8", "2026-12-01T11:00:00+00:00", "grid", "BTC", "лонг", "2"]])
    return sd


def test_lookup_by_trade_and_decision(tmp_path):
    sd = _state(tmp_path)
    by_trade = library.lookup(sd, "7")
    assert "3. Решения мозга / dossiers.csv" in by_trade
    assert by_trade["3. Решения мозга / номер решения"][0]["decision_id"] == "М-0112-0930-grid-BTC"
    by_dec = library.lookup(sd, "м-0112-0930-grid-btc".upper())
    assert "2. Заявки и сделки / trades.csv" in by_dec
    assert "3. Решения мозга / decisions.csv" in by_dec
    assert "обоснование" in library.case_text(sd, "7")
    assert "ничего нет" in library.case_text(sd, "999")


def test_integrity_finds_missing_labels_and_dups(tmp_path):
    sd = _state(tmp_path)
    _csv(sd / "risk.csv", ["time_utc", "book"], [["x", "основной"]])            # нет gross_x, net_pct
    with (sd / "trades.csv").open("a", newline="") as fh:
        csv.writer(fh).writerow(["7", "t", "grid", "BTC", "добор", "лонг", "1", "1", "1", "0", "0", "", "x"])
    (sd / "state.json").write_text("{broken")
    res = library.integrity(sd, time.time())
    issues = {(p["file"], p["issue"].split(":")[0]) for p in library.serious(res["problems"])}
    assert ("risk.csv", "нет меток") in issues
    assert ("trades.csv", "двойных номеров") in issues
    assert ("state.json", "не читается") in issues
    assert (sd / "library.json").exists()
    assert "Библиотека данных" in library.text(res)


def test_backup_keeps_last_days(tmp_path):
    sd = _state(tmp_path)
    day = 86400
    t0 = 1_780_000_000
    for i in range(10):
        library.backup(sd, t0 + i * day, keep=3)
    assert len(list((sd.parent / "backups").glob("crypto-*.tar.gz"))) == 3


def _eng(clash=False):
    pos = lambda q: SimpleNamespace(qty=q)  # noqa: E731
    sleeves = {"grid": SimpleNamespace(positions={"BTC": pos(1.0)}),
               "trend": SimpleNamespace(positions={"BTC": pos(-1.0 if clash else 1.0)})}
    return SimpleNamespace(account=SimpleNamespace(sleeves=sleeves), mkt="вверх", mkt_why="")


def test_checkup_flags_entry_without_brain_and_reports_deploy(tmp_path, monkeypatch):
    sd = _state(tmp_path)
    now = time.mktime(time.strptime("2026-12-01 12:00", "%Y-%m-%d %H:%M")) - time.timezone
    with (sd / "trades.csv").open("a", newline="") as fh:
        csv.writer(fh).writerow(["9", "2026-12-01T11:30:00+00:00", "trend", "ETH", "открыта", "лонг", "1", "1", "1",
                                 "0", "0", "", ""])
    mark = tmp_path / ".tradebot_deployed"
    mark.write_text("abcdef1234")
    monkeypatch.setattr(checkup, "DEPLOY_MARK", mark)
    monkeypatch.setattr(checkup, "deploy_info", lambda now, mark=mark: ("abcdef12", 1.0))
    ck = checkup.Checkup(sd)
    r = ck.run(_eng(clash=True), None, now)
    names = {c["name"]: c for c in r["checks"]}
    assert not names["каждый вход прошёл через мозг (основной)"]["ok"]
    assert not names["нет встречных позиций в основном портфеле"]["ok"]     # мягкая: не зовёт Центр
    calls = ck.calls()
    assert any("без решения мозга: 9" in c[2] and "после обновления abcdef12" in c[2] for c in calls)
    assert not any("встречных" in c[2] for c in calls)
    assert json.loads((sd / "checkup.json").read_text())["deploy"]["commit"] == "abcdef12"
    assert "Чекап" in ck.text()


def test_heads_report_and_once_a_day(tmp_path):
    sd = _state(tmp_path)
    checkup.Checkup(sd).run(_eng(), None, time.time())
    rep = heads.build(sd, _eng(), time.time())
    depts = {d["dept"]: d for d in rep}
    assert set(depts) == {r[0] for r in staff.ROSTER}
    assert "Отдел данных" in depts and depts["Отдел данных"]["facts"]
    assert depts["Отдел режима рынка"]["facts"] == ["рынок: вверх"]
    t = heads.text(rep)
    assert "Сводка начальников отделов" in t
    heads.save(sd, rep)
    assert (sd / "heads.json").exists()
    now = time.time()
    assert heads.due(sd, now) and not heads.due(sd, now + 60)


def test_integrity_streams_csv_rows(tmp_path, monkeypatch):
    """02.12: проверка целостности не держит файл в памяти целиком (OOM на сервере 1 ГБ) и считает то же самое."""
    p = tmp_path / "trades.csv"
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "time_utc", "bot"])
        for i in range(500):
            w.writerow([i % 498, "2026-12-02T00:00:00+00:00", "grid"])    # два двойных номера
    monkeypatch.setattr(library, "_read_csv", lambda *_: (_ for _ in ()).throw(AssertionError("весь файл в память")))
    c = library.check_file(p, ["id", "time_utc", "bot"], None, time.time())
    assert c["rows"] == 500
    assert c["issues"] == ["двойных номеров: 2"]
