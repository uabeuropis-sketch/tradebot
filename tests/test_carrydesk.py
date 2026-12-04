"""Капсула «фандинг и базис» (carrydesk.py): фандинг начисляется в момент расчёта, вход/выход кэрри, стоп ноги
разброса, законы капсулы, разбор ответа Bybit."""
from tradebot.crypto import carrydesk as cd

H = 3600


def tick(sym, px, rate, next_t, turnover=5e8, spot=True):
    t = {"symbol": f"{sym}USDT", "bid1Price": str(px * 0.9999), "ask1Price": str(px * 1.0001), "markPrice": str(px),
         "fundingRate": str(rate), "fundingIntervalHour": "8", "nextFundingTime": str(int(next_t * 1000)),
         "turnover24h": str(turnover)}
    s = {"symbol": f"{sym}USDT", "bid1Price": str(px * 0.9999), "ask1Price": str(px * 1.0001)} if spot else None
    return t, s


class FakeMarket:
    def __init__(self):
        self.rows = {}
        self.hist = {}

    def set(self, sym, px, rate, next_t, **kw):
        self.rows[sym] = tick(sym, px, rate, next_t, **kw)

    def snapshot(self):
        lin = [t for t, _ in self.rows.values()]
        spot = [s for _, s in self.rows.values() if s]
        return cd.parse_snapshot(lin, spot)

    def funding_history(self, sym, limit=30):
        return self.hist.get(sym, [])

    def closes_4h(self, sym, n=180):
        return []


def test_parse_skips_multipliers_and_keeps_spot():
    lin = [tick("BTC", 100, 0.0001, 0)[0], tick("1000PEPE", 1, 0.0001, 0)[0], {"symbol": "BTC-26DEC26"}]
    spot = [tick("BTC", 100, 0, 0)[1]]
    s = cd.parse_snapshot(lin, spot)
    assert list(s) == ["BTC"] and s["BTC"]["spot_bid"] > 0
    assert abs(cd.ann(0.0001, 8) - 0.1095) < 1e-3


def test_cash_carry_enters_collects_funding_and_exits(tmp_path, monkeypatch):
    monkeypatch.setenv("CARRY_DISP", "off")
    m = FakeMarket()
    t0 = 1_800_000_000.0
    rate = 0.0003                                       # 0,03% за 8 ч ≈ 33% годовых
    m.hist["SOLUSDT"] = [(t0 - i * 8 * H, rate) for i in range(9, 0, -1)]
    m.set("SOL", 100, rate, t0 + 8 * H)
    m.set("BTC", 50000, 0.00001, t0 + 8 * H)
    d = cd.CarryDesk(tmp_path, market=m, capital=10000)
    d.step(t0)
    assert "cash:SOL" in d.st["pos"]
    p = d.st["pos"]["cash:SOL"]
    assert {lg["leg"] for lg in p["legs"]} == {"spot", "perp"}
    eq0 = d.equity()
    d.step(t0 + 8 * H + 30)                             # расчёт прошёл — шорт получил фандинг
    assert d.st["funding"] > 0
    assert d.equity() > eq0
    # фандинг ушёл в минус: прогноз < 0 и сутки ниже порога → выход в ту же минуту
    for i in range(3):
        d.st["fund_hist"]["SOL"].append([t0 + (9 + i) * 8 * H, -0.0002, 8])
    m.set("SOL", 100, -0.0002, t0 + 16 * H)
    d.step(t0 + 9 * H)
    assert "cash:SOL" not in d.st["pos"]
    assert (tmp_path / "trades.csv").read_text().count("close") == 1


def test_disp_leg_stop_and_beta_side(tmp_path, monkeypatch):
    monkeypatch.setenv("CARRY_CASH", "off")
    m = FakeMarket()
    t0 = 1_800_000_000.0
    coins = [f"C{i}" for i in range(12)]
    for i, c in enumerate(coins):
        r = (i - 6) * 0.0001
        m.hist[f"{c}USDT"] = [(t0 - k * 8 * H, r) for k in range(9, 0, -1)]
        m.set(c, 10, r, t0 + 8 * H)
    m.set("BTC", 50000, 0.0, t0 + 8 * H)
    m.hist["BTCUSDT"] = [(t0 - k * 8 * H, 0.0) for k in range(9, 0, -1)]
    d = cd.CarryDesk(tmp_path, market=m, capital=10000)
    d.step(t0)
    pos = d.st["pos"]
    longs = [p["coin"] for p in pos.values() if p["legs"][0]["side"] > 0]
    shorts = [p["coin"] for p in pos.values() if p["legs"][0]["side"] < 0]
    assert len(longs) == 4 and len(shorts) == 4
    assert "C11" in shorts and "C0" in longs             # высокий фандинг — шорт, низкий — лонг
    m.set("C11", 11, 0.0005, t0 + 8 * H)                 # шорт-нога +10% против нас → стоп −8%
    d.step(t0 + 60)
    assert "disp:C11" not in d.st["pos"]
    assert "стоп ноги" in (tmp_path / "trades.csv").read_text()


def test_capsule_crane_closes_and_pauses(tmp_path, monkeypatch):
    monkeypatch.setenv("CARRY_DISP", "off")
    sent = []
    m = FakeMarket()
    t0 = 1_800_000_000.0
    m.hist["SOLUSDT"] = [(t0 - i * 8 * H, 0.0003) for i in range(9, 0, -1)]
    m.set("SOL", 100, 0.0003, t0 + 8 * H)
    d = cd.CarryDesk(tmp_path, market=m, capital=10000, notify=sent.append)
    d.step(t0)
    assert d.st["pos"]
    d.st["cash"] -= 900                                   # капсула −9% от пика
    d.step(t0 + 60)
    assert not d.st["pos"] and d.st["paused_until"] > t0 and sent
    d.step(t0 + 120)
    assert not d.st["pos"]                                # на паузе новых входов нет


def test_market_error_does_not_crash(tmp_path):
    class Bad:
        def snapshot(self):
            raise RuntimeError("403")
    d = cd.CarryDesk(tmp_path, market=Bad(), capital=10000)
    d.step(1_800_000_000.0)
    assert "403" in d.last_err and (tmp_path / "status.json").exists()


def test_cash_carry_skips_small_new_and_closes_tier_c(tmp_path, monkeypatch):
    """04.12 живой первый вход был в FIGHT (уровень C): кэрри — только мейджоры и проверенные альты."""
    monkeypatch.setenv("CARRY_DISP", "off")
    m = FakeMarket()
    t0 = 1_800_000_000.0
    m.launch_times = lambda: {"NEWX": t0 - 5 * 86400, "LINK": t0 - 900 * 86400}
    for c in ("FIGHT", "NEWX", "LINK"):
        m.hist[f"{c}USDT"] = [(t0 - i * 8 * H, 0.0004) for i in range(9, 0, -1)]
        m.set(c, 10, 0.0004, t0 + 8 * H, turnover=2e8)
    d = cd.CarryDesk(tmp_path, market=m, capital=10000)
    d.step(t0)
    assert set(p["coin"] for p in d.st["pos"].values()) == {"LINK"}
    # LINK — уровень B: половина размера
    assert abs(d.st["pos"]["cash:LINK"]["legs"][0]["usd"] - 10000 * d.split["cash"] * 0.75 / 6 * 0.5) < 1
    # старая позиция в монете уровня C закрывается
    d.st["pos"]["cash:FIGHT"] = {"sleeve": "cash", "coin": "FIGHT", "t0": t0, "got": 0.0, "fee": 0.0,
                                 "legs": [{"leg": "spot", "side": 1, "qty": 10, "px": 10, "usd": 100},
                                          {"leg": "perp", "side": -1, "qty": 10, "px": 10, "usd": 100}]}
    d.step(t0 + 60)
    assert "cash:FIGHT" not in d.st["pos"] and "уровня C" in (tmp_path / "trades.csv").read_text()


class FakeExec:
    def __init__(self, ok=True):
        self.ok, self.opened, self.closed, self.gone, self.fail_close = ok, [], [], [], False

    def supports(self, c):
        return c != "XRP"

    def open(self, coin, usd, mark):
        self.opened.append((coin, usd))
        return {"spot_qty": usd / mark, "perp_qty": usd / mark} if self.ok else None

    def close(self, coin, info, why):
        if self.fail_close:
            raise RuntimeError("биржа молчит")
        self.closed.append(coin)

    def reconcile(self, book):
        return [c for c in self.gone if c in book]


def _sol_market(t0):
    m = FakeMarket()
    m.hist["SOLUSDT"] = [(t0 - i * 8 * H, 0.0003) for i in range(9, 0, -1)]
    m.set("SOL", 100, 0.0003, t0 + 8 * H)
    return m


def test_exec_demo_open_close_and_exchange_stop(tmp_path, monkeypatch):
    monkeypatch.setenv("CARRY_DISP", "off")
    t0 = 1_800_000_000.0
    ex = FakeExec()
    d = cd.CarryDesk(tmp_path, market=_sol_market(t0), capital=10000, executor=ex)
    d.step(t0)
    assert ex.opened and d.st["pos"]["cash:SOL"]["ex"]["spot_qty"] > 0
    ex.fail_close, ex.gone = True, ["SOL"]                  # стоп у биржи сработал, но продать спот не вышло
    d.step(t0 + 60)
    assert "cash:SOL" in d.st["pos"] and "биржа молчит" in d.last_err   # книга держит и повторит
    ex.fail_close = False
    d.step(t0 + 120)
    assert ex.closed == ["SOL"] and "стоп у биржи" in (tmp_path / "trades.csv").read_text()


def test_exec_failure_leaves_no_book_and_waits_for_link(tmp_path, monkeypatch):
    monkeypatch.setenv("CARRY_DISP", "off")
    t0 = 1_800_000_000.0
    d = cd.CarryDesk(tmp_path, market=_sol_market(t0), capital=10000, executor=FakeExec(ok=False))
    d.step(t0)
    assert not d.st["pos"]                                  # шорт не встал — в книге пусто
    monkeypatch.setenv("CARRY_EXEC", "demo")
    d2 = cd.CarryDesk(tmp_path / "b", market=_sol_market(t0), capital=10000, executor=None)
    d2.step(t0)
    assert not d2.st["pos"] and d2.status()["exec"] == "ждёт связи с демо"


def test_carry_exec_unwinds_spot_when_short_fails(tmp_path):
    from tradebot.crypto import carry_exec

    class Resp:
        def __init__(self, d):
            self.d, self.status_code = d, 200

        def json(self):
            return self.d

    calls = []

    class Http:
        def request(self, method, url, data=None, timeout=0, headers=None):
            body = __import__("json").loads(data) if data else {}
            calls.append((url.split("?")[0].rsplit("/v5", 1)[1], body))
            if "order/create" in url and body.get("category") == "linear":
                return Resp({"retCode": 110007, "retMsg": "нет маржи"})
            if "order/create" in url:
                return Resp({"retCode": 0, "result": {"orderId": "1"}})
            if "order/history" in url:
                return Resp({"retCode": 0, "result": {"list": [{"orderStatus": "Filled", "cumExecQty": "0.5"}]}})
            if "wallet-balance" in url:
                return Resp({"retCode": 0, "result": {"list": [{"coin": [{"coin": "SOL", "walletBalance": "0.5"}]}]}})
            return Resp({"retCode": 0, "result": {}})

    ex = carry_exec.CarryExec(tmp_path, "k", "s", session=Http())
    ex.spot["SOL"] = {"sym": "SOLUSDT", "step": 0.001, "min_amt": 5}
    ex.perp["SOL"] = {"sym": "SOLPERP", "step": 0.1, "min_qty": 0.1, "tick": 0.01}
    assert ex.open("SOL", 50, 100) is None
    sells = [b for u, b in calls if u == "/order/create" and b.get("side") == "Sell" and b.get("category") == "spot"]
    assert sells and sells[0]["qty"] == "0.500"            # спот продан обратно — голой ноги нет


def test_carry_universe_single_owner():
    """Сторож класса «вход и выход фильтруют вселенную по-разному» (04.12 FIGHT): в рукаве кэрри нет своих
    фильтров вселенной — только CarryDesk.eligible."""
    import inspect
    src = inspect.getsource(cd.CarryDesk._cash_sleeve)
    assert "self.eligible(" in src
    for bad in ("self.tier(", "cash_ok", "self.universe(", ".supports(", "MEMES", "turnover", "spot_bid"):
        assert bad not in src, f"фильтр вселенной «{bad}» мимо eligible"
    assert not hasattr(cd.CarryDesk, "cash_ok")


def test_carry_entry_and_exit_agree_on_universe(tmp_path, monkeypatch):
    """Один снимок: монету, которую вход берёт, выход не закрывает; «out» — закрыта и не открыта снова;
    «hold» (мягкое: спред, оборот) — открытая держится, новая не открывается."""
    monkeypatch.setenv("CARRY_DISP", "off")
    t0 = 1_800_000_000.0
    m = FakeMarket()
    m.launch_times = lambda: {c: t0 - 900 * 86400 for c in ("SOL", "LINK", "AVAX", "NEWX")} | {"NEWX": t0 - 5 * 86400}
    for c in ("SOL", "LINK", "AVAX", "NEWX", "FIGHT"):
        m.hist[f"{c}USDT"] = [(t0 - i * 8 * H, 0.0004) for i in range(9, 0, -1)]
        m.set(c, 10, 0.0004, t0 + 8 * H, turnover=3e8)
    d = cd.CarryDesk(tmp_path, market=m, capital=10000)
    d.step(t0)
    verdict = {c: d.eligible(c)[0] for c in d.snap}
    held = {p["coin"] for p in d.st["pos"].values()}
    assert held == {c for c, v in verdict.items() if v == "enter"} and {"FIGHT", "NEWX"}.isdisjoint(held)
    # подкладываем позиции во все монеты, AVAX — спред расширился (мягкое), и шагаем на том же снимке
    t, s = tick("AVAX", 10, 0.0004, t0 + 8 * H, turnover=3e8)
    t["bid1Price"], t["ask1Price"] = "9.98", "10.02"
    m.rows["AVAX"] = (t, s)
    for c in ("FIGHT", "NEWX", "AVAX"):
        d.st["pos"].setdefault(f"cash:{c}", {"sleeve": "cash", "coin": c, "t0": t0, "got": 0.0, "fee": 0.0,
                                             "legs": [{"leg": "spot", "side": 1, "qty": 10, "px": 10, "usd": 100},
                                                      {"leg": "perp", "side": -1, "qty": 10, "px": 10, "usd": 100}]})
    d.step(t0 + 60)
    verdict = {c: d.eligible(c)[0] for c in d.snap}
    assert verdict["AVAX"] == "hold" and verdict["FIGHT"] == verdict["NEWX"] == "out"
    left = {p["coin"] for p in d.st["pos"].values()}
    assert left == {c for c, v in verdict.items() if v != "out"}        # закрыты ровно «out»


def test_carry_data_gap_does_not_empty_book(tmp_path, monkeypatch):
    """Сбой данных (пустой спот, пустой список листингов) не выбивает позиции как «вне вселенной»."""
    monkeypatch.setenv("CARRY_DISP", "off")
    t0 = 1_800_000_000.0
    m = _sol_market(t0)
    d = cd.CarryDesk(tmp_path, market=m, capital=10000)
    d.step(t0)
    assert "cash:SOL" in d.st["pos"]
    m.rows = {c: (t, None) for c, (t, _) in m.rows.items()}             # спот-лента пустая
    d.step(t0 + 60)
    assert "cash:SOL" in d.st["pos"] and d.eligible("SOL")[0] == "hold"
