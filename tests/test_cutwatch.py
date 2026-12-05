"""Сторож «служба режет стратегию» (05.12, Станислав): отказ или закрытие не стратегией, после которого цена ушла
в сторону сделки, — вызов аудитору по классу службы; базовые законы — только справка."""
from tradebot.crypto import cutwatch
from tradebot.crypto.market import Bar


def _w(p, header, rows):
    p.write_text(header + "\n" + "\n".join(rows) + "\n")


def _hist(coin, t0, px):
    return {coin: [Bar(t0 + 3600 * i, px, px, px, px) for i in range(-2, 1)]}


def test_service_cutting_profitable_shorts_calls_auditor_and_laws_do_not(tmp_path):
    t0 = 1_796_400_000
    now = t0 + 3 * 3600
    iso = "2026-12-05T{:02d}:00:00+00:00"
    from datetime import datetime, timezone
    ts = datetime.fromtimestamp(t0, timezone.utc).isoformat()
    rows = [f"{ts},breakout,SOL,sell,100,0,отклонено,зависимость от BTC: чистая бета книги −27% — потолок 30%,"] * 3
    rows += [f"{ts},grid,SOL,sell,100,0,отклонено,дневной лимит убытка: −3% за день,"] * 9
    _w(tmp_path / "decisions.csv", "time_utc,bot,coin,side,asked_usd,approved_usd,verdict,why,bot_basis", rows)
    res = cutwatch.scan(tmp_path, _hist("SOL", t0, 100.0), {"SOL": 90.0}, now)
    beta = next(g for k, g in res.items() if "зависимость от" in k)
    law = next(g for k, g in res.items() if "дневной лимит" in k)
    assert beta["n"] == 3 and abs(beta["usd"] - 30.0) < 1e-6 and not beta["law"]
    assert law["law"] and law["usd"] > beta["usd"]
    out = cutwatch.calls(res)
    assert len(out) == 1 and "зависимость от" in out[0] and "аудитор" in out[0].lower()
    assert "дневной лимит" not in out[0]                       # закон — только справка


def test_coin_in_reason_is_not_a_new_class_and_call_key_is_stable():
    from tradebot.crypto import oversight
    assert cutwatch.reason_class("гэп-стресс DOGE: обвал −40%") == cutwatch.reason_class("гэп-стресс NEAR: x")
    a = {"x": {"n": 3, "usd": 30.0, "law": False, "bots": {"b": 30.0}}}
    b = {"x": {"n": 7, "usd": 90.0, "law": False, "bots": {"c": 90.0}}, "y": {"n": 1, "usd": 25.0, "law": False, "bots": {}}}
    ka = oversight._key("основной: " + cutwatch.calls(a)[0])
    kb = oversight._key("основной: " + cutwatch.calls(b)[0])
    assert ka == kb


def test_cut_that_saved_money_is_not_a_call(tmp_path):
    from datetime import datetime, timezone
    t0 = 1_796_400_000
    ts = datetime.fromtimestamp(t0, timezone.utc).isoformat()
    rows = [f"{ts},breakout,SOL,sell,100,0,отклонено,нет места: потолок беты,"] * 9
    _w(tmp_path / "decisions.csv", "time_utc,bot,coin,side,asked_usd,approved_usd,verdict,why,bot_basis", rows)
    res = cutwatch.scan(tmp_path, _hist("SOL", t0, 100.0), {"SOL": 110.0}, t0 + 3600)
    assert cutwatch.calls(res) == []


def test_close_by_service_counts_via_exits(tmp_path):
    from datetime import datetime, timezone
    t0 = 1_796_400_000
    ts = datetime.fromtimestamp(t0, timezone.utc).isoformat()
    _w(tmp_path / "exits.csv", "time_utc,bot,coin,qty,price,class,owner,rule,reason",
       [f"{ts},sch_cta15,BTC,0.01,48000,right,oversight._do,решение Центра,Центр вмешался"])
    _w(tmp_path / "trades.csv", "id,time_utc,bot,coin,action,side,usd,price,avg_entry,result_usd,fee,reason,brain",
       [f"1,{ts},sch_cta15,BTC,закрыта,шорт,480,48000,49000,10,0,Центр,"])
    res = cutwatch.scan(tmp_path, {}, {"BTC": 42000.0}, t0 + 3600)
    g = next(iter(res.values()))
    assert g["n"] == 1 and g["usd"] > 50 and "oversight._do" in next(iter(res))
    assert cutwatch.calls(res)


def test_oversight_runs_the_cut_watch():
    import inspect
    from tradebot.crypto import oversight
    assert "cutwatch.run(" in inspect.getsource(oversight.Oversight._check)
