"""04.12: сверка «решение → исполнение» — постоянный контур для всех зеркал бирж (класс ошибок, а не один случай)."""
from tradebot.crypto import oversight
from tradebot.crypto.mirror import AutoScale
from tradebot.crypto.tracking import Tracking

T0 = 1_800_000_000.0                              # 2027-01-15 08:00 UTC


def test_gap_survives_restart_and_rolls_daily(tmp_path):
    Tracking(tmp_path, "bybit").update(10_000, 10_000, T0)
    tr = Tracking(tmp_path, "bybit").update(9_897, 10_047, T0 + 3 * 3600)   # новый процесс — та же отправная точка
    assert tr["alarm"] and round(tr["gap_pct"], 4) == round(-0.0103 - 0.0047, 4) and tr["gap_usd"] == -150.0
    nxt = Tracking(tmp_path, "bybit")
    d = nxt.update(9_900, 10_050, T0 + 20 * 3600)                             # новые сутки UTC — новая точка
    assert d["gap_pct"] == 0 and nxt.base["prev"]["gap_usd"] == round((9_900 / 10_000 - 10_050 / 10_000) * 10_000, 2)


def test_small_gap_no_alarm(tmp_path):
    t = Tracking(tmp_path, "bybit")
    t.update(10_000, 10_000, T0)
    assert not t.update(10_010, 10_030, T0 + 60)["alarm"]


def test_every_autoscale_mirror_tracks(tmp_path):
    """Класс закрыт в общем предке зеркал: Bybit, Binance, Alpaca считают разрыв одинаково."""
    class M(AutoScale):
        auto, name, sd = True, "binance", tmp_path

        def __init__(self):
            self.stat = {}

        def _exchange_equity(self):
            return 9_800.0
    m = M()
    m.set_ref_equity(10_000)
    m._refresh_equity(force=True)
    m.rebase_tracking()
    m.ex_eq_t = 0
    m._exchange_equity = lambda: 9_700.0
    m._refresh_equity(force=True)
    assert m.stat["track"]["alarm"] and m.stat["track"]["gap_pct"] < -0.01


def test_oversight_calls_center(tmp_path):
    class M:
        name, stat = "bybit", {}
    t = Tracking(tmp_path, "bybit")
    t.update(10_000, 10_000, T0)
    M.stat = {"track": t.update(9_900, 10_000, T0 + 60), "tca": {"shortfall_top": {"ETHUSDT": 2.0}}}
    out = oversight.extra_from(None, None, [M()])
    assert out and out[0][0] == "call" and "ETHUSDT" in out[0][2]


def test_track_visible_whatever_order_after_restart(tmp_path):
    """Класс: после перезапуска капитал биржи приходит раньше капитала бумаги — сверка пропадала из пульса до
    следующего опроса биржи (10 мин). В любом порядке прихода сверка видна, как только есть оба капитала."""
    class M(AutoScale):
        auto, name, sd = True, "bybit", tmp_path

        def __init__(self):
            self.stat = {}

        def _exchange_equity(self):
            return 9_900.0
    m = M()
    m._refresh_equity(force=True)          # биржа первой, бумаги ещё нет
    assert "track" not in m.stat
    m.set_ref_equity(10_000)               # бумага пришла минутой позже — сверка сразу
    assert "gap_pct" in m.stat["track"]


def test_partial_mirror_never_tracks_capital_against_whole_book(tmp_path):
    """Вызов №628: зеркало части монет (alpaca_only, 0 позиций, счёт делят боты акций) сравнивалось капиталом со
    всей бумагой — ложный «разрыв −0,63%». Класс: сверка капиталом у зеркала не всей книги. У любого зеркала с
    ограничением монет (only) сверка капиталом не ведётся и тревоги нет; у зеркала всей книги — ведётся."""
    class M(AutoScale):
        auto, name, sd = True, "alpaca_only", tmp_path

        def __init__(self, only):
            self.stat, self.only = {}, only

        def _exchange_equity(self):
            return 9_800.0
    part = M(set())
    part._refresh_equity(force=True)
    part.set_ref_equity(10_060)
    assert part.stat["track"].get("skip") and not part.stat["track"]["alarm"] and "gap_pct" not in part.stat["track"]
    full = M(None)
    full.name = "bybit"
    full._refresh_equity(force=True)
    full.set_ref_equity(10_060)
    assert "gap_pct" in full.stat["track"]


def test_shared_account_other_desk_money_is_not_mirror_gap(tmp_path):
    """05.12 (разрыв Bybit −$62): отдел опционов торгует на том же демо-счёте. Его премии, комиссии и переоценка —
    не ошибка зеркала: сверка меряет капитал биржи минус ход денег других отделов с той же отправной точки."""
    class M(AutoScale):
        auto, name, sd = True, "bybit", tmp_path

        def __init__(self):
            self.stat = {}
            self.eq, self.opt_cash, self.opt_val = 10_040.0, 0.0, 40.0   # опционы на $40 открыты ДО точки

        def _exchange_equity(self):
            return self.eq

        def _foreign_parts(self, since):
            return self.opt_cash, self.opt_val
    m = M()
    m.set_ref_equity(10_000)
    m._refresh_equity(force=True)
    m.rebase_tracking()
    # старые опционы подешевели $40 → $30, купили колл за $60 (поток −60), он стоит $15; перпы — ровно как бумага (+$20)
    m.opt_cash, m.opt_val = -60.0, 30.0 + 15.0
    m.eq = 10_040 + 20 - 10 - 60 + 15
    m.ex_eq_t = 0
    m.set_ref_equity(10_020)
    m._refresh_equity(force=True)
    assert not m.stat["track"]["alarm"] and abs(m.stat["track"]["gap_usd"]) < 0.5, m.stat["track"]   # доли от базы с опционами
    assert m.stat["equity_foreign"] == -55.0   # ход опционов, а не их стоимость: старые $40 уже сидели в точке
    # без учёта чужих денег тот же счёт дал бы ложный разрыв
    m._foreign_parts = lambda since: (0.0, 0.0)
    m._tracker.base.pop("fv0", None)
    m.ex_eq_t = 0
    m._refresh_equity(force=True)
    assert m.stat["track"]["gap_usd"] < -40


def test_bybit_foreign_equity_reads_options_flow_and_value(tmp_path):
    from tradebot.crypto.bybit_mirror import BybitDemoMirror
    m = BybitDemoMirror(tmp_path, "k", "s", session=object())
    calls = []

    def req(method, path, params=None):
        calls.append((path, dict(params or {})))
        if path == "/v5/position/list":
            assert params["category"] == "option"
            return {"list": [{"side": "Buy", "size": "0.03", "markPrice": "400"},
                             {"side": "Sell", "size": "1", "markPrice": "20"}]}
        if path == "/v5/account/transaction-log":
            assert params["category"] == "option" and params["startTime"] == 1_000_000
            if not params.get("cursor"):
                return {"list": [{"change": "-12.6"}, {"change": "-0.3"}], "nextPageCursor": "c2"}
            return {"list": [{"change": "21.8"}], "nextPageCursor": ""}
        raise AssertionError(path)
    m._req = req
    cash, val = m._foreign_parts(1_000.0)
    assert abs(cash - (-12.6 - 0.3 + 21.8)) < 1e-9 and abs(val - (0.03 * 400 - 20)) < 1e-9


def test_gap_compares_paper_and_exchange_of_same_moment(tmp_path):
    """05.12 (вызов №634): биржа опрашивается раз в 10 мин, бумага — раз в минуту. Бумага выросла за 6 минут, а
    биржа ещё не переопрошена — это не разрыв: сверка берёт бумагу на момент последнего опроса биржи."""
    class M(AutoScale):
        auto, name, sd = True, "bybit", tmp_path

        def __init__(self):
            self.stat = {}

        def _exchange_equity(self):
            return 10_000.0
    m = M()
    m.set_ref_equity(10_000)
    m._refresh_equity(force=True)
    m.rebase_tracking()
    m.set_ref_equity(10_040)                         # рынок сдвинулся, биржу ещё не опрашивали
    assert abs(m.stat["track"]["gap_usd"]) < 0.01, m.stat["track"]
    m._exchange_equity = lambda: 10_040.0
    m.ex_eq_t = 0
    m._refresh_equity(force=True)                    # опрос биржи — та же пара времени
    assert abs(m.stat["track"]["gap_usd"]) < 0.01


def test_bybit_gap_breakdown_by_coin(tmp_path):
    """05.12: разрыв раскладывается по монетам — оценка (mark против цены бумаги) и состав (объём не тот)."""
    from tradebot.crypto.bybit_mirror import BybitDemoMirror
    m = BybitDemoMirror(tmp_path, "k", "s", session=object())
    want = {("SOLUSDT", "SHORT"): (8.0, 60.0), ("ETHUSDT", "SHORT"): (0.3, 1500.0)}
    pos = [{"symbol": "SOLUSDT", "side": "Sell", "size": "8", "markPrice": "61", "avgPrice": "62.2",
            "unrealisedPnl": "9.6"},
           {"symbol": "ETHUSDT", "side": "Sell", "size": "0.2", "markPrice": "1500", "avgPrice": "1530",
            "unrealisedPnl": "6"}]
    m._coins_breakdown(want, pos)
    g = m.stat["gap_parts"]
    assert g["valuation_usd"] == -8.0          # шорт SOL: mark на $1 выше цены бумаги — биржа видит на $8 меньше
    assert abs(g["size_usd"] - 150.0) < 1e-9   # на бирже шорт ETH на $150 меньше бумаги (×масштаб)
    assert m.stat["coins"]["SOLUSDT S"]["ex_avg"] == 62.2


def test_point_of_other_formula_is_not_mixed_with_new_one(tmp_path):
    """05.12 (разрыв Bybit +$191 после выката #500): точка суток записана формулой #499 (ex0 = счёт минус полная
    стоимость опционов = $9 850 при счёте $10 104), а «сейчас» считала уже новая формула (минус ход опционов с точки):
    биржа +2,34% при счёте, упавшем на 0,5%. Сторож: база другой формулы не смешивается — новая точка с текущей пары."""
    import json
    from tradebot.crypto import tracking
    (tmp_path / "tracking_bybit.json").write_text(json.dumps(
        {"t0": T0, "day": tracking._day(T0), "ex0": 9_850.0, "ref0": 10_357.0, "why": "новые сутки UTC", "own": 1}))

    class M(AutoScale):
        auto, name, sd = True, "bybit", tmp_path

        def __init__(self):
            self.stat = {}
            self.eq = 10_104.0

        def _exchange_equity(self):
            return self.eq

        def _foreign_parts(self, since):
            return 0.0, 254.0                           # опционы на счёте, хода с точки нет

    m = M()
    m.set_ref_equity(10_357.0)
    m._refresh_equity(force=True)
    assert m._tracker.base["formula"] == tracking.FORMULA and m._tracker.base["ex0"] == 10_104.0
    m.eq, m.ex_eq_t = 10_050.0, 0
    m.set_ref_equity(10_398.5)
    m._refresh_equity(force=True)
    tr = m.stat["track"]
    assert tr["exchange_pct"] < 0 and tr["gap_usd"] < 0, tr     # биржа упала — разрыв не может быть «в плюс»
    # любая запись без нынешней метки формулы — не точка отсчёта
    (tmp_path / "tracking_x.json").write_text(json.dumps(
        {"t0": T0, "day": tracking._day(T0), "ex0": 1.0, "ref0": 1.0, "formula": "old"}))
    assert Tracking(tmp_path, "x").update(100.0, 100.0, T0 + 60)["gap_pct"] == 0
