"""Ревизия сделок: проверяем от сырых данных (исполнения и свечи), а не той же формулой, что у разбора."""
from tradebot.crypto import audit, tradedb
from tradebot.crypto.market import Bar

H = 3600
T0 = 1_796_000_400 - 1_796_000_400 % H


def _row(i, h, action, price, usd, fee=0.0, res=0.0, avg=0.0, side="лонг"):
    from datetime import datetime, timezone
    return {"id": str(i), "time_utc": datetime.fromtimestamp(T0 + h * H + 600, timezone.utc).isoformat(),
            "bot": "ladder", "coin": "X", "action": action, "side": side, "usd": f"{usd:.2f}", "price": f"{price:.8g}",
            "avg_entry": f"{avg:.8g}", "result_usd": f"{res:.2f}", "fee": f"{fee:.4f}", "reason": "тест", "brain": ""}


def _ladder():
    """Лесенка лонг: вход 100, цена падает, доборы 95 и 90, отскок до 94 и выход по стопу 85.
    От средней на тот момент цена НИ РАЗУ не была в плюсе; от итоговой средней (~93.3) — «была +2.9%»."""
    bars = [Bar(T0 + i * H, o, hi, lo, c) for i, (o, hi, lo, c) in enumerate(
        [(100, 100.2, 99, 99), (99, 99, 94.5, 95), (95, 95.5, 89.5, 90), (90, 94, 89.8, 93.5), (93.5, 93.6, 84, 85)])]
    q1, q2, q3 = 100 / 100, 100 / 95, 100 / 90
    avg2 = (100 + 100) / (q1 + q2)
    avg3 = 300 / (q1 + q2 + q3)
    out = (q1 + q2 + q3) * 85
    fills = [_row(1, 0, "открыта", 100, 100, 0.05, 0, 100), _row(2, 1, "добор", 95, 100, 0.05, 0, avg2),
             _row(3, 2, "добор", 90, 100, 0.05, 0, avg3),
             _row(4, 4, "закрыта", 85, out, 0.1, (q1 + q2 + q3) * (85 - avg3) - 0.1, avg3)]
    return fills, {"X": bars}


def test_false_best_moment_and_false_lesson_caught_from_raw_path():
    fills, hist = _ladder()
    rec = tradedb.build("4", "ladder", "ladder", "X", fills, hist, T0 + 5 * H)
    rec["inside"]["mfe_pct"] = 0.029                     # как считал старый разбор: от итоговой средней
    r = audit.check(rec, {"tags": "упустили_безубыток", "process": "плохо"})
    assert r["best"] is not None and r["best"] < 0.001   # по пути от средней на тот час — ни разу не в плюсе
    assert any(p.startswith("лучший момент") for p in r["problems"])
    assert any("ложный урок" in p for p in r["problems"])


def test_honest_trade_has_no_problems_and_pnl_net_of_all_fees():
    fills, hist = _ladder()
    rec = tradedb.build("4", "ladder", "ladder", "X", fills, hist, T0 + 5 * H)
    r = audit.check(rec, {"tags": "по_правилам"})
    assert not [p for p in r["problems"] if not p.startswith("лучший")], r["problems"]
    gross = sum(100 / p for p in (100, 95, 90)) * 85 - 300
    assert abs(rec["pnl"] - (gross - 0.25)) < 0.05       # все комиссии: три входа и выход
    assert abs(r["net"] - (gross - 0.25)) < 0.05


def test_pnl_mismatch_and_run_writes_files(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "FIX_UTC", "2000-01-01")     # сделка «после починки»: расхождение — новое
    fills, hist = _ladder()
    fills[-1]["result_usd"] = "5.00"                     # в журнале итог не сходится с ценами
    rec = tradedb.build("4", "ladder", "ladder", "X", fills, hist, T0 + 5 * H)
    assert any(p.startswith("итог") for p in audit.check(rec)["problems"])
    tradedb.save(tmp_path, rec)
    res = audit.run(tmp_path, T0 + 6 * H)
    assert res["books"]["основной"]["trades"] == 1 and res["books"]["основной"]["mismatch"] == 1
    assert (tmp_path / "audit.csv").exists() and "Ревизия всех сделок" in audit.text(res)
    ck = audit.check_result(tmp_path, T0 + 6 * H)
    assert not ck["ok"] and "расхождения" in ck["detail"]


def test_legacy_mismatch_counted_apart_and_dust_row_not_checked(tmp_path, monkeypatch):
    """03.12 (В-2): позиции, открытые до починки повтора, считаются «унаследованными» — чекап их показывает,
    но не краснеет; строка-пыль ($0.00) не сверяется по средней."""
    monkeypatch.setattr(audit, "FIX_UTC", "2100-01-01")
    fills, hist = _ladder()
    fills[-1]["result_usd"] = "5.00"
    rec = tradedb.build("4", "ladder", "ladder", "X", fills, hist, T0 + 5 * H)
    tradedb.save(tmp_path, rec)
    res = audit.run(tmp_path, T0 + 6 * H)
    assert res["books"]["основной"]["mismatch"] == 0 and res["books"]["основной"]["legacy"] == 1
    ck = audit.check_result(tmp_path, T0 + 6 * H)
    assert ck["ok"] and "унаследованных" in ck["detail"]
    fills, hist = _ladder()
    fills.append(dict(fills[-1], id="5", usd="0.00", avg_entry="1.0", result_usd="-0.00", fee="0"))
    rec = tradedb.build("5", "ladder", "ladder", "X", fills, hist, T0 + 5 * H)
    assert not [p for p in audit.check(rec)["problems"] if p.startswith("средняя")]


def test_brain_acts_on_advisor_on_live_main_only(tmp_path, monkeypatch):
    """01.12 «дай мозгу все права»: на живом основном счёте мозг применяет справку (урезать/отказать)."""
    from test_crypto import cfg
    from tradebot.crypto.engine import Engine
    e = Engine(cfg(tmp_path), persist=True)
    assert e.brain_gates and all(b.learn_gate and b.risk_gate for b in e.bots)
    assert not any(b.learn_gate for b in Engine(cfg(tmp_path / "h"), persist=False).bots)   # история и экзамен
    monkeypatch.setenv("BRAIN_MAIN_GATES", "off")
    assert not any(b.learn_gate for b in Engine(cfg(tmp_path / "o"), persist=True).bots)


def test_repair_fixes_false_best_moment_and_lesson(tmp_path):
    """Сюрприз №6 (01.12): старые записи с завышенным «лучшим моментом» и ложные уроки на них — пересчитать."""
    import csv
    import json
    fills, hist = _ladder()
    rec = tradedb.build("4", "ladder", "ladder", "X", fills, hist, T0 + 5 * H)
    rec["inside"]["mfe_pct"] = 0.029
    tradedb.save(tmp_path, rec)
    d = tmp_path / "tradedb"
    with (d / "lessons.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "stage", "tags", "lesson"])
        w.writerow(["4", "сразу", "упустили_безубыток;против_рынка", "была в плюсе"])
    res = audit.repair(tmp_path, T0 + 6 * H)
    assert res["основной"] == {"mfe": 1, "tags": 1, "phantom": 0, "lost": 0, "flip": 0}
    p = next(d.glob("*/*.json"))
    assert json.loads(p.read_text())["inside"]["mfe_pct"] < 0.001
    with (d / "lessons.csv").open() as fh:
        row = next(csv.DictReader(fh))
    assert row["tags"] == "против_рынка" and "метка снята" in row["lesson"]
    assert not any(audit.repair(tmp_path, T0 + 6 * H)["основной"].values())
    assert audit.run(tmp_path, T0 + 6 * H)["books"]["основной"]["mismatch"] == 0


def test_lost_close_after_sigkill_not_double_counted(tmp_path):
    """02.12: служба убита после записи закрытия, но до сохранения — позиция закрыта второй раз. Итог не удваиваем,
    раннюю запись (фантом) убираем из базы."""
    fills, hist = _ladder()
    early = tradedb.build("4", "ladder", "ladder", "X", fills, hist, T0 + 5 * H)
    tradedb.save(tmp_path, early)
    again = dict(fills[-1], id="5", time_utc=fills[-1]["time_utc"].replace(":10:", ":20:"))
    rec = tradedb.build("5", "ladder", "ladder", "X", fills + [again], hist, T0 + 5 * H)
    assert abs(rec["pnl"] - early["pnl"]) < 1e-6                  # одно закрытие, а не два
    rec["fills"] = fills + [again]                                  # как в старой записи до исправления
    rec["pnl"] = round(early["pnl"] + float(again["result_usd"]), 2)
    tradedb.save(tmp_path, rec)
    res = audit.repair(tmp_path, T0 + 6 * H)
    assert res["основной"]["phantom"] == 1 and res["основной"]["lost"] == 1
    import csv
    with (tmp_path / "tradedb" / "index.csv").open() as fh:
        rows = list(csv.DictReader(fh))
    assert [r["id"] for r in rows] == ["5"] and abs(float(rows[0]["pnl"]) - early["pnl"]) < 0.01
    assert audit.run(tmp_path, T0 + 6 * H)["books"]["основной"]["trades"] == 1


def test_lost_add_after_sigkill_dropped():
    """02.12 (А-32044): добор записан в журнал, состояние потеряно — закрытие идёт со средней до добора."""
    fills, _ = _ladder()
    fills = [dict(f, id=str(i)) for i, f in enumerate(fills)]
    lost = dict(fills[2], id="lost", price="80", avg_entry="88")    # добор, которого счёт не помнит
    out = tradedb.drop_lost_closes(fills[:3] + [lost] + fills[3:])
    assert [f["id"] for f in out] == [f["id"] for f in fills]
    assert tradedb.drop_lost_closes(fills) == fills                 # честная лесенка не трогается


def test_records_is_lazy(tmp_path):
    """02.12: записи базы сделок отдаются по одной (генератор), а не списком всех записей арены разом."""
    import types
    from tradebot.crypto import audit
    assert isinstance(audit.records(tmp_path, 0), types.GeneratorType)


def test_flip_row_before_fix_is_legacy_and_repair_reruns(tmp_path, monkeypatch):
    """04.12 (А-311096): переворот до починки #431 писался одной строкой «закрыта» с объёмом всей заявки —
    деньги верные, строка нет. Такая запись — унаследованная; ремонт её метит, чтобы ревизия перезапустилась."""
    monkeypatch.setattr(audit, "FIX_UTC", "2000-01-01")
    monkeypatch.setattr(audit, "FLIP_FIX_UTC", "2100-01-01")
    fills, hist = _ladder()
    flip = [dict(fills[-1], id="9", action="закрыта", usd="33.00", avg_entry="80", result_usd="-0.01", fee="0.01")]
    rec = tradedb.build("9", "ladder", "ladder", "X", flip, hist, T0 + 5 * H)
    tradedb.save(tmp_path, rec)
    res = audit.run(tmp_path, T0 + 6 * H)
    assert res["books"]["основной"]["mismatch"] == 0 and res["books"]["основной"]["legacy"] == 1
    fx = audit.repair(tmp_path, T0 + 6 * H)
    assert fx["основной"]["flip"] == 1
    monkeypatch.setattr(audit, "FLIP_FIX_UTC", "2000-01-01")     # после починки: метка в записи держит её унаследованной
    assert audit.run(tmp_path, T0 + 6 * H)["books"]["основной"]["mismatch"] == 0
    assert audit.repair(tmp_path, T0 + 6 * H)["основной"]["flip"] == 0


def test_flip_signature_after_fix_still_red(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "FIX_UTC", "2000-01-01")
    monkeypatch.setattr(audit, "FLIP_FIX_UTC", "2000-01-01")
    fills, hist = _ladder()
    flip = [dict(fills[-1], id="9", action="закрыта", usd="33.00", avg_entry="80", result_usd="-0.01", fee="0.01")]
    tradedb.save(tmp_path, tradedb.build("9", "ladder", "ladder", "X", flip, hist, T0 + 5 * H))
    assert audit.run(tmp_path, T0 + 6 * H)["books"]["основной"]["mismatch"] == 1


def _stale_last_bar_trade(exit_px):
    """Шорт сетки: вход в прошлом часе, выход по цели в текущем часе, а свеча текущего часа снята раньше выхода
    и цену выхода не содержит (04.12, А-425027: выход 0.06951 при свече 0.07028–0.07095)."""
    bars = [Bar(T0, 100.0, 100.4, 99.6, 100.0), Bar(T0 + H, 100.0, 100.5, 99.5, 99.8)]
    side = "шорт"
    fills = [_row(1, 0, "открыта", 100.0, 100, 0.02, 0, 100.0, side),
             _row(2, 1, "закрыта", exit_px, 100 * exit_px / 100, 0.02, (100 - exit_px) - 0.02, 100.0, side)]
    return fills, {"X": bars}


def test_exit_beyond_stale_last_bar_is_not_false_best():
    """Сторож класса: цена исполнения — факт рынка. Свеча, снятая раньше выхода, не делает «лучший момент» ложным —
    ни в базе (tradedb.with_fills), ни в ревизии (recompute)."""
    fills, hist = _stale_last_bar_trade(98.0)
    rec = tradedb.build("2", "grid", "grid", "X", fills, hist, T0 + 2 * H)
    assert rec["inside"]["mfe_pct"] >= 0.02 - 1e-9
    assert rec["bars_1h"]["before"][-1][3] <= 98.0           # последняя (неполная) свеча расширена ценой выхода
    assert rec["bars_1h"]["before"][0][3] == 99.6            # полные свечи не тронуты
    r = audit.check(rec)
    assert not r["problems"], r["problems"]


def test_inflated_best_still_caught_with_fill_prices():
    """Цена выхода не прячет настоящий ложный «лучший момент»: в базе +5%, а ни свечи, ни исполнения столько не дают."""
    fills, hist = _stale_last_bar_trade(98.0)
    rec = tradedb.build("2", "grid", "grid", "X", fills, hist, T0 + 2 * H)
    rec["inside"]["mfe_pct"] = 0.05
    assert any(p.startswith("лучший момент") for p in audit.check(rec)["problems"])
