"""04.12 таргет загрузки (loadtarget.py): дефицит «ступень − факт» раздаётся множителем капитала тем, кто торгует."""
from tradebot.crypto import drills, loadtarget, pilot


def test_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("LOAD_TARGET", raising=False)
    e = drills._engine(tmp_path, persist=False)
    assert loadtarget.tick(e) == {}
    assert all(getattr(b, "load_k", 1.0) == 1.0 for b in e.bots)


def test_active_bot_gets_multiplier(tmp_path, monkeypatch):
    monkeypatch.setenv("LOAD_TARGET", "1.0")
    monkeypatch.setenv("LOAD_K_MAX", "2")
    e = drills._engine(tmp_path, persist=False)
    b = e.bots[0]
    coin = next(c for c in e.prices)
    sl = e.account.sleeves[b.name]
    eq = e.account.equity(e.prices)
    sl.positions[coin] = type(sl.pos(coin))(qty=eq * 0.05 / e.prices[coin], avg=e.prices[coin])
    out = loadtarget.tick(e)
    assert out.get(b.name) == 2.0 and b.load_k == 2.0
    assert all(x.load_k == 1.0 for x in e.bots if x.name != b.name and not any(
        p.qty for p in e.account.sleeves[x.name].positions.values()))
    assert loadtarget.k_of(e, b.name) == 2.0
    monkeypatch.setenv("LOAD_K_MAX", "50")
    assert loadtarget.k_max() == loadtarget.K_CEIL


def test_no_multiplier_when_target_met(tmp_path, monkeypatch):
    monkeypatch.setenv("LOAD_TARGET", "0.01")
    e = drills._engine(tmp_path, persist=False)
    b = e.bots[0]
    coin = next(c for c in e.prices)
    sl = e.account.sleeves[b.name]
    eq = e.account.equity(e.prices)
    sl.positions[coin] = type(sl.pos(coin))(qty=eq * 0.5 / e.prices[coin], avg=e.prices[coin])
    loadtarget.tick(e)
    assert b.load_k == 1.0


def test_multiplier_capped_by_trade_risk_1pct(tmp_path, monkeypatch):
    """Аудитор 04.12: ×2 не поднимает риск одной сделки выше 1% счёта."""
    monkeypatch.setenv("GOLDEN_BOOK_RISK", "0.5")             # книга бота не мешает — упираемся именно в 1%
    e = drills._engine(tmp_path, persist=False)
    b = e.bots[0]
    coin = next(c for c in e.prices)
    px = e.prices[coin]
    monkeypatch.setattr(pilot, "gold_floor", lambda eng, c, bot=None: 0.10 * px)   # стоп 10% от цены ($ на монету)
    acc = e.account.equity(e.prices)
    q = acc * 0.5 / px                                      # заявка 50% счёта → риск 5% счёта
    b.load_k = 2.0
    k, why = pilot.risk_room(e, b.name, coin, q, px)
    assert abs(k * abs(q) * px * 0.10 - 0.01 * acc) < 1e-6 * acc and "1%" in why
    b.load_k = 1.0
    k1, why1 = pilot.risk_room(e, b.name, coin, q, px)
    assert "множитель загрузки" not in why1                 # без множителя правило не вмешивается


def test_multiplier_does_not_bypass_gap_cap(tmp_path, monkeypatch):
    """Аудитор 04.12: потолок монеты gap_cap — от счёта, множитель загрузки его не раздвигает."""
    from tradebot.crypto import riskdial, scamguard
    e = drills._engine(tmp_path, persist=False)
    coin = next(c for c in e.prices if c not in ("BTC", "ETH"))
    monkeypatch.setattr(riskdial, "tier", lambda eng, c: "C")
    monkeypatch.setattr(scamguard, "level", lambda c, hunt_level=None, now=None: (0, []))
    room1, _ = scamguard.gap_cap(e, coin, 1)
    for b in e.bots:
        b.load_k = 2.0
    room2, _ = scamguard.gap_cap(e, coin, 1)
    assert room1 == room2
    acc = e.account.equity(e.prices)
    assert abs(room2 * 0.9 - 0.02 * acc * 0.85) < 1e-6        # обвал −90% на входе стоит ≤1,7% счёта
    b = e.bots[0]
    q, verdict, why = e.brain._check_open(b.name, coin, acc * 0.5 / e.prices[coin], e.prices[coin], False)
    assert abs(q) * e.prices[coin] <= room2 + 1e-6            # мозг урезал заявку ×2 до потолка монеты


def test_exit_frees_capital_to_active_same_minute(tmp_path, monkeypatch):
    """Аудитор п. 5: выход мозга освобождает деньги — в ту же минуту множитель получают те, кто прислал заявки."""
    monkeypatch.setenv("LOAD_TARGET", "0.3")
    monkeypatch.setenv("LOAD_K_MAX", "2")
    e = drills._engine(tmp_path, persist=False)
    a, b = e.bots[0], e.bots[1]
    coin = next(c for c in e.prices)
    sl = e.account.sleeves[a.name]
    eq = e.account.equity(e.prices)
    sl.positions[coin] = type(sl.pos(coin))(qty=eq * 0.5 / e.prices[coin], avg=e.prices[coin])
    e.brain.opens.setdefault(b.name, __import__("collections").deque()).append(e.now)   # b прислал заявку
    loadtarget.tick(e)
    assert b.load_k == 1.0                                   # ступень выполнена — множителя нет
    e.account.close(a.name, coin, e.prices[coin], "выход мозга")
    loadtarget.tick(e)                                       # следующая минута (end_of_slice)
    assert b.load_k == 2.0 and a.load_k == 1.0              # освобождённое — тому, кто торгует; a без позиции и заявок


def test_losing_sleeve_gets_half_extra(tmp_path, monkeypatch):
    """Аудитор п. 2: дефицит делится по честному итогу — рукав в минусе (с переоценкой) получает половину добавки."""
    monkeypatch.setenv("LOAD_TARGET", "1.0")
    monkeypatch.setenv("LOAD_K_MAX", "2")
    e = drills._engine(tmp_path, persist=False)
    b = e.bots[0]
    coin = next(c for c in e.prices)
    sl = e.account.sleeves[b.name]
    px = e.prices[coin]
    sl.positions[coin] = type(sl.pos(coin))(qty=e.account.equity(e.prices) * 0.05 / px, avg=px * 1.2)  # в минусе
    loadtarget.tick(e)
    assert b.load_k == 1.5
