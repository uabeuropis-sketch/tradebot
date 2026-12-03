"""Разбор причин каждой закрытой сделки мозгом (правило 01.12.2026)."""
import csv
import json
from datetime import datetime, timezone

from tests.test_tradedb import _eng
from tradebot.crypto import inquest, tradedb
from tradebot.crypto.market import Bar

H = 3600
T0 = 1_764_000_000 - 1_764_000_000 % H


def _row(i, h, action, price, usd, avg, res=0.0, fee=0.04, side="лонг", brain=""):
    return {"id": str(i), "time_utc": datetime.fromtimestamp(T0 + h * H + 600, timezone.utc).isoformat(),
            "action": action, "side": side, "usd": f"{usd:.2f}", "price": str(price), "avg_entry": str(avg),
            "result_usd": f"{res:.2f}", "fee": str(fee), "reason": "", "brain": brain}


def _rec(path, fills, coin="X", hist=None):
    bars = [Bar(T0 + i * H, *x) for i, x in enumerate(path)]
    h = dict(hist or {})
    h[coin] = bars if coin not in h else h[coin]
    rec = tradedb.build("7", "trend", "trend", coin, fills, h, T0 + len(path) * H)
    rec["context"]["atr_pct"] = 0.01
    return rec


def test_had_plus_then_loss_blames_profit_taking():
    path = [(100, 100.3, 99.8, 100.2), (100.2, 103, 100.1, 102.8), (102.8, 103.5, 102, 103), (103, 103, 99, 99.2),
            (99.2, 99.5, 96, 96.5)]
    rec = _rec(path, [_row(1, 0, "открыта", 100, 100, 100), _row(2, 4, "закрыта", 96.5, 96.5, 100, -3.5)])
    iq = inquest.analyse(rec, equity=10_000)
    assert iq["chance"] == "да" and iq["best_usd"] > 2
    assert iq["cause"] == "нет_безубытка" and iq["dept"] == "Бот: фиксация прибыли"
    assert iq["break"] == "решение" and "MAIN_GUARD_BE_TREND" in iq["causes"][0]["text"]   # правило есть, но выключено
    rec["base"] = "grid"
    assert inquest.analyse(rec)["break"] == "стратегия"                                    # у сетки правила нет
    assert iq["alts"]["безубыток"]["pnl"] > iq["pnl"] and "безубыток" in iq["todo"]
    cap = inquest.caption(iq)
    assert "🔍 разбор мозга:" in cap and "Шанс на плюс был" in cap and "✅ надо было:" in cap


def test_adds_against_move_found_with_alternative():
    path = [(100, 100.2, 99.5, 99.6), (99.6, 99.7, 97, 97.2), (97.2, 97.3, 94.8, 95), (95, 95.1, 92, 92.5),
            (92.5, 92.6, 90, 90.2)]
    q = [1.0, 100 / 97, 100 / 95]
    a2 = 200 / (q[0] + q[1])
    a3 = 300 / sum(q)
    fills = [_row(1, 0, "открыта", 100, 100, 100), _row(2, 1, "добор", 97, 100, a2), _row(3, 2, "добор", 95, 100, a3),
             _row(4, 4, "закрыта", 90.2, sum(q) * 90.2, a3, sum(q) * (90.2 - a3))]
    iq = inquest.analyse(_rec(path, fills))
    assert iq["chance"] == "нет"
    codes = {c["code"]: c for c in iq["causes"]}
    assert "добор_против" in codes and codes["добор_против"]["alt"] > iq["pnl"]
    assert iq["alts"]["без_доборов"]["pnl"] > iq["pnl"]


def _market(up_from_h: int, n_before=120, n_after=10):
    """BTC и 4 монеты: ровно до часа up_from_h (от T0), потом растут — ширина рынка поворачивает вверх."""
    hist = {}
    for c in ("BTC", "A", "B", "C", "D"):
        bars = []
        for i in range(-n_before, n_after):
            px = 100.0 if i < up_from_h else 100.0 * (1.01 ** (i - up_from_h + 1))
            bars.append(Bar(T0 + i * H, px, px * 1.001, px * 0.999, px))
        hist[c] = bars
    return hist


def test_turn_during_trade_communication_vs_decision(tmp_path):
    hist = _market(2)
    path = [(b.open, b.high, b.low, b.close) for b in hist["A"] if T0 <= b.t < T0 + 8 * H]
    fills = [_row(1, 0, "открыта", 100, 100, 100, side="шорт"),
             _row(2, 7, "закрыта", path[-1][3], path[-1][3], 100, 100 - path[-1][3], side="шорт")]
    rec = _rec(path, fills, coin="A", hist=hist)
    iq = inquest.analyse(rec, hist, [tmp_path])
    turn = [c for c in iq["causes"] if c["code"] == "поздний_разворот"]
    assert turn and turn[0]["break"] == "связь"                    # сигнал никто не передал
    with (tmp_path / "lookout.csv").open("w", newline="") as fh:   # дозор записал поворот — значит, обрыв решения
        w = csv.writer(fh)
        w.writerow(["time_utc", "kind", "text"])
        w.writerow([datetime.fromtimestamp(T0 + 4 * H, timezone.utc).isoformat(), "turn60", "ширина повернула вверх"])
    inquest._TAIL.clear()
    iq = inquest.analyse(rec, hist, [tmp_path])
    turn = [c for c in iq["causes"] if c["code"] == "поздний_разворот"]
    assert turn and turn[0]["break"] == "решение" and turn[0]["dept"] == "Мозг"


def test_entry_against_turned_market_brain_knew(tmp_path):
    hist = _market(-40)                                            # рынок уже растёт до входа
    path = [(b.open, b.high, b.low, b.close) for b in hist["A"] if T0 <= b.t < T0 + 4 * H]
    did = "М-0112-0000-trend-A"
    fills = [_row(1, 0, "открыта", path[0][0], 100, path[0][0], side="шорт", brain=f"решение {did}: одобрено"),
             _row(2, 3, "закрыта", path[-1][3], path[-1][3], path[0][0], path[0][0] - path[-1][3], side="шорт")]
    rec = _rec(path, fills, coin="A", hist=hist)
    rec["decision_id"] = did
    with (tmp_path / "dossiers.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time_utc", "bot", "coin", "situation", "learn_verdict", "learn_n", "decision_id"])
        w.writerow([rec["open_utc"], "trend", "A", "ширина рынка повернула вверх против режима", "мало опыта", 0, did])
    inquest._TAIL.clear()
    iq = inquest.analyse(rec, hist, [tmp_path])
    assert iq["cause"] == "вход_против_рынка" and iq["dept"] == "Мозг" and iq["break"] == "решение"
    assert "мозг знал" in iq["lesson"]


def test_profit_trade_has_no_blame_and_merge_rewrites_old_lesson():
    path = [(100, 100.2, 99.9, 100.1), (100.1, 102, 100, 101.9), (101.9, 102.2, 101.5, 102)]
    rec = _rec(path, [_row(1, 0, "открыта", 100, 100, 100), _row(2, 2, "закрыта", 102, 102, 100, 2)])
    iq = inquest.analyse(rec)
    assert iq["cause"] == "" and iq["dept"] == ""
    les = {"tags": ["по_правилам"], "lesson": "Ошибки нет, это цена торговли.", "process": "нормально", "apply": ""}
    bad = dict(iq, pnl=-5, cause="нет_безубытка", todo="перенести стоп в безубыток", lesson="Шанс на плюс был")
    m = inquest.merge(les, bad)
    assert "по_правилам" not in m["tags"] and "нет_безубытка" in m["tags"] and m["process"] == "плохо"
    assert m["lesson"] == "Шанс на плюс был" and "безубыток" in m["apply"]


def _rows(n, base="ladder", cause="добор_против", pnl=-10):
    now = datetime.fromtimestamp(T0, timezone.utc).isoformat()
    return [{"id": str(i), "close_utc": now, "base": base, "bot": base, "cause": cause, "dept": "Бот: добор",
             "break": "стратегия", "pnl": str(pnl), "gain_usd": "5"} for i in range(n)]


def test_ledger_and_repeat_calls_once(tmp_path):
    led = inquest.ledger(_rows(4))
    assert led["dept"]["Бот: добор"]["n"] == 4 and led["break"]["стратегия"]["n"] == 4
    assert inquest.repeats(_rows(2), "основной", T0 + 60) == []
    rep = inquest.repeats(_rows(3), "основной", T0 + 60)
    assert rep and rep[0]["n"] == 3 and rep[0]["cause"] == "добор_против"
    assert inquest.repeats(_rows(5, cause="рынок"), "основной", T0 + 60) == []   # «цена торговли» — не повтор
    bk = inquest.Book(tmp_path, "основной")
    for r in _rows(3):
        bk.add(dict(r, causes=[]), T0 + 60)
    assert len(bk.take()) == 1
    bk.add(dict(_rows(1)[0], causes=[]), T0 + 120)
    assert bk.take() == []                                         # раз в сутки на пару «основа × причина»
    txt = inquest.ledger_text(_rows(3), "2000-01-01")
    assert "Табель ответственности" in txt and "Бот: добор" in txt


def test_history_check_counts_winners_too(tmp_path):
    db = tmp_path / "tradedb"
    win = [(100, 100.2, 99.9, 100.1), (100.1, 102, 100, 101.9), (101.9, 102.2, 101.5, 102)]
    lose = [(100, 100.3, 99.8, 100.2), (100.2, 103, 100.1, 102.8), (102.8, 103.5, 102, 103), (103, 103, 99, 99.2),
            (99.2, 99.5, 96, 96.5)]
    for i, (path, px) in enumerate([(lose, 96.5), (lose, 96.5), (win, 102)]):
        fills = [_row(1, 0, "открыта", 100, 100, 100), _row(2, len(path) - 1, "закрыта", px, px, 100, px - 100)]
        rec = _rec(path, fills)
        rec["id"] = str(i)
        tradedb.save(db.parent, rec)
    chk = inquest.history_check(db, "trend", "нет_безубытка", now=T0 + 10 * H, days=3650)
    assert chk["n"] == 3 and chk["better"] == 2 and chk["helps"] and chk["delta"] > 0
    txt = inquest.proposal_text({"base": "trend", "cause": "нет_безубытка", "n": 3, "usd": -7, "gain": 7,
                                 "ids": ["0", "1"]}, chk, "основной")
    assert "Проверка на истории" in txt and "тень" in txt
    assert inquest.history_check(db, "trend", "рынок") is None


def test_engine_writes_inquest_and_caption(tmp_path):
    e, t0 = _eng(tmp_path)
    e.trade_alerts = "all"
    e.account.fill("grid", "SOL", 2, 120.0, True, "грид: уровень 120")
    e.now += 5 * 3600
    e.account.fill("grid", "SOL", -2, 110.0, True, "грид: стоп")
    p = list((tmp_path / "tradedb").glob("*/*.json"))[0]
    rec = json.loads(p.read_text())
    assert rec["inquest"]["cause"] and rec["inquest"]["dept"] and "inquest" not in rec["lesson"]
    rows = inquest.load(tmp_path / "tradedb")
    assert rows and rows[-1]["id"] == rec["id"] and rows[-1]["cause"] == rec["inquest"]["cause"]
    assert "🔍 разбор мозга:" in e.charts[0]["text"] and "🎓 урок:" not in e.charts[0]["text"]
    assert e.inquest_book.rows
    d = inquest.write_day(tmp_path / "tradedb", e.now, " (основной)")
    assert d and "Разбор каждой сделки" in d.read_text()
    assert "Табель ответственности" in inquest.status_text(tmp_path / "tradedb", None, e.now)


def test_hard_rule_cause_not_proposed_as_shadow(monkeypatch):
    """01.12 Станислав: «не входить против рынка» — азбука, жёсткое правило мозга, а не тень на арене."""
    rep = {"base": "ladder_a5", "cause": "вход_против_рынка", "n": 11, "usd": -24.6, "gain": 24.6, "ids": [1]}
    chk = {"n": 42, "delta": 28.0, "better": 26, "worse": 16, "helps": True}
    txt = inquest.proposal_text(rep, chk, "арена")
    assert "уже жёсткое" in txt and "тень" not in txt
    monkeypatch.setenv("MARKET_SIDE_GUARD", "off")
    assert "тень" in inquest.proposal_text(rep, chk, "арена")


def test_backfill_analyses_trades_closed_before_inquest(tmp_path):
    """01.12 обход 22:04: 15 сделок основного закрыты до включения разбора — «разобрано 0 из 15» весь день."""
    path = [(100, 100.3, 99.8, 100.2), (100.2, 103, 100.1, 102.8), (102.8, 103.5, 102, 103), (103, 103, 99, 99.2),
            (99.2, 99.5, 96, 96.5)]
    for i in range(3):
        rec = _rec(path, [_row(1, 0, "открыта", 100, 100, 100), _row(2, 4, "закрыта", 96.5, 96.5, 100, -3.5)])
        rec["id"] = f"b{i}"
        tradedb.save(tmp_path, rec)
    now = T0 + 10 * H
    assert inquest.backfill(tmp_path, None, 10_000, "основной", now, cap=2) == 2
    assert inquest.backfill(tmp_path, None, 10_000, "основной", now) == 1                  # остаток, уже разобранные не трогает
    assert inquest.backfill(tmp_path, None, 10_000, "основной", now) == 0
    assert {r["id"] for r in inquest.load(tmp_path / "tradedb")} == {"b0", "b1", "b2"}
    assert inquest.backfill(tmp_path, None, 10_000, "основной", now + 5 * 86400) == 0     # старше 2 суток — не трогаем


def test_tail_rows_reads_only_tail_of_big_file_with_multiline_fields(tmp_path, monkeypatch):
    """03.12: первый вызов читал dossiers.csv арены целиком (100+ МБ → OOM службы каждые 90 с). Теперь только хвост,
    многострочные поля (обоснования мозга) разбираются верно, дописанные строки дочитываются."""
    monkeypatch.setattr(inquest, "TAIL_FIRST_BYTES", 20_000)
    p = tmp_path / "dossiers.csv"
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time_utc", "decision_id", "reasoning"])
        for i in range(2000):
            w.writerow([f"2026-12-03T00:{i // 60 % 60:02d}:{i % 60:02d}+00:00", f"D{i}", "строка 1\nстрока 2\n2026 тоже"])
    inquest._TAIL.clear()
    rows = inquest._tail_rows(p)
    assert 0 < len(rows) < 600                                   # только хвост, не 2000
    assert rows[-1]["decision_id"] == "D1999" and all(r["reasoning"].count("\n") == 2 for r in rows)
    assert inquest.dossier([tmp_path], "D1999")["decision_id"] == "D1999"
    with p.open("a", newline="") as fh:
        csv.writer(fh).writerow(["2026-12-03T01:00:00+00:00", "D2000", "новая\nзапись"])
    assert inquest._tail_rows(p)[-1]["decision_id"] == "D2000"
