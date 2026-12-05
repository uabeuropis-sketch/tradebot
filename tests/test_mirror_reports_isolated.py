"""05.12 (критик пачки 496): отчёты и учёт зеркала вызываются внутри пути заявок. Класс ошибок: исключение в отчёте
(формат ответа биржи, диск, сериализация) останавливает заявки и стопы. Сторож: каждый отчётный метод зеркала
заставляем падать — заявки всё равно уходят, сверка позиций догоняет, капитал обновляется."""
from tradebot.crypto.bybit_mirror import BybitDemoMirror

REPORT_ONLY = ("_coins_breakdown", "_remember_px", "_track", "_update_foreign", "_ensure_tracker", "_save")


def _boom(*a, **kw):
    raise ValueError("сломанный отчёт")


def _mirror(tmp_path):
    m = BybitDemoMirror(tmp_path, "k", "s", session=object())
    m.base = "demo"
    m.rules = {"SOLUSDT": {"step": 0.1, "min_qty": 0.1, "min_usd": 5, "tick": 0.01}}
    m.ref_eq = m.ref_at_ex = 10_000.0
    m.ex_eq = 10_000.0
    m.maker_mode = False
    sent = []
    m._send = lambda sym, side, ps, n, reduce, cid, maker: sent.append((sym, side, ps, n)) or ""
    for name in REPORT_ONLY:
        setattr(m, name, _boom)
    return m, sent


def test_orders_go_out_when_every_report_fails(tmp_path):
    m, sent = _mirror(tmp_path)
    m._order("SOLUSDT", "SELL", "SHORT", 1.0, 60.0, "c1")
    assert sent == [("SOLUSDT", "SELL", "SHORT", 1.0)]


def test_reconcile_catches_up_when_breakdown_fails(tmp_path):
    m, sent = _mirror(tmp_path)
    m.entry_scale = lambda: 1.0
    m.resolve = lambda coin: ("SOLUSDT", 1.0)
    m.targets = {("SOL", "SHORT"): (2.0, 60.0)}
    for _ in range(2):                                       # отклонение держится две сверки подряд
        m.reconcile([])
    assert sent and sent[0][:3] == ("SOLUSDT", "SELL", "SHORT")
    assert "coins" in m.stat.get("report_errors", {})


def test_equity_refresh_survives_tracking_errors(tmp_path):
    m, _ = _mirror(tmp_path)
    m.auto = True
    m._exchange_equity = lambda: 9_900.0
    m._refresh_equity(force=True)
    m.set_ref_equity(10_050)
    assert m.ex_eq == 9_900.0 and m.ex_eq_t > 0 and m.current_scale() < 1
    assert {"track", "foreign", "tracker"} <= set(m.stat["report_errors"])
