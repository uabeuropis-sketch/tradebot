"""Справка мозгу: отчёты Центра обучения и риск-офиса, номер решения и обоснование, доверие мозга, табель роста (01.12)."""
import csv
import json

from tradebot.crypto import advisor, growth
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine

from test_scenarios import _hist


def _mem(base="ladder", side="лонг", rg="средне, BTC боком", kind="лонг по тренду", xs=(), hist=()):
    m = advisor.Memory()
    for x in xs:
        m.add(base, side, rg, kind, x, "бумага")
    for x in hist:
        m.add(base, side, rg, kind, x, "история")
    return m


def test_learning_report_verdicts():
    k = ("ladder", "лонг", "средне, BTC боком", "лонг по тренду")
    assert advisor.learning_report(_mem(xs=[0.01] * 5), *k)["verdict"] == "мало опыта"
    bad = advisor.learning_report(_mem(xs=[-0.01, -0.02, 0.005] * 8), *k)
    assert bad["verdict"] == "против" and bad["src"] == "бумага" and bad["n"] == 24
    strong = advisor.learning_report(_mem(xs=[-0.01, -0.02, 0.003] * 15), *k)
    assert strong["verdict"] == "сильно против"
    good = advisor.learning_report(_mem(xs=[0.01, 0.02, -0.004] * 8), *k)
    assert good["verdict"] == "за"
    blind = advisor.learning_report(_mem(xs=[0.01, 0.02] * 12), *k)        # ни одного убытка — не хвалим вслепую
    assert blind["verdict"].startswith("неясно")
    hist = advisor.learning_report(_mem(hist=[-0.01, -0.02, 0.004] * 20), *k)   # 60 сделок истории ×0.5 = 30
    assert hist["src"] == "история" and hist["verdict"] in ("против", "сильно против")
    assert abs(hist["mean"] - (-0.026 / 3) * 0.5) < 1e-9


def test_memory_loads_paper_and_history_and_remembers_last(tmp_path):
    d = tmp_path / "tradedb"
    d.mkdir()
    with (d / "index.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "close_utc", "base", "coin", "side", "pnl_pct", "atr_pct", "btc_24h", "regime", "brain_in"])
        w.writerow(["7", "2026-11-30T10:00:00+00:00", "ladder", "SOL", "лонг", "-0.03", "0.01", "0.0", "1",
                    "решение АМ-3011-0900-ladder_kb-SOL: одобрено — в пределах всех лимитов"])
    h = tmp_path / "hist.csv"
    with h.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["base", "side", "regime", "entry_kind", "pnl_pct"])
        w.writerow(["ladder", "лонг", "средне, BTC боком", "лонг по тренду", "0.01"])
    m = advisor.Memory().load([d], h)
    g = m.groups[("ladder", "лонг", "средне, BTC боком", "лонг по тренду")]
    assert g["бумага"] == [-0.03] and g["история"] == [0.01]
    rep = advisor.learning_report(m, "ladder", "лонг", "средне, BTC боком", "лонг по тренду")
    rem = advisor.reminder_text(rep)
    assert "№7" in rem and "АМ-3011-0900-ladder_kb-SOL" in rem and "-3.00%" in rem
    full, short = advisor.explain("М-0112-0600-ladder-SOL", "одобрено", "в пределах всех лимитов", rep, None,
                                  False, False)
    assert "помню: в прошлый раз" in full and "вывод: прошлый раз был минус" in full
    assert short.startswith("М-0112-0600-ladder-SOL — одобрено") and "💭 помню:" in short and "✅ вывод:" in short


def _engine(tmp_path, persist=False):
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=persist)
    h = _hist(tuple(e.all_coins), hours=1400)
    for c in e.all_coins:
        e.seed_history(c, h[c])
    e.prices = {c: h[c][-1].close for c in e.all_coins}
    e.now = h["BTC"][-1].t + 3600
    e.day_start_equity = e.account.equity(e.prices)
    return e


def _bucket_mem(e, bot, coin, side, xs):
    from tradebot.crypto.advisor import Advisor, Memory
    adv = e.brain.advisor = Advisor(e)
    reg, atr, btc = adv.context(coin)
    s, rg, kind = advisor.bucket(side, reg, atr, btc)
    m = Memory()
    for x in xs:
        m.add(bot.name, s, rg, kind, x, "бумага")
    adv.mem = m
    m.loaded = e.now                                     # не перечитывать с диска в течение часа
    return adv


def _with_movement(monkeypatch):
    """Эти тесты проверяют голос обучения; книга ситуаций на синтетике видит «ширина повернула вниз», и с 01.12 22:06
    лонг против движения получает от неё голос против (раньше — ложное «за»). Здесь вход по движению, как задумано тестом."""
    orig = advisor.risk_report
    monkeypatch.setattr(advisor, "risk_report", lambda *a, **k: {**orig(*a, **k), "contra": False, "dir": a[3]})


def test_brain_listens_to_learning_only_on_gated_bots(tmp_path, monkeypatch):
    _with_movement(monkeypatch)
    monkeypatch.setenv("CODEX_HARD", "off")     # проверяем другой механизм на искусственном рынке; свод — tests/test_codex.py
    monkeypatch.setenv("TEXTBOOK_VOICE", "off")  # голоса учебника — tests/test_textbook.py; здесь точный размер от обучения
    monkeypatch.setenv("BRAIN_MAIN_GATES", "off")          # право выключено: справка только пишется
    e = _engine(tmp_path, persist=True)
    bot = next(b for b in e.bots if b.name == "ladder")
    coin = bot.coins[0]
    px = e.prices[coin]
    _bucket_mem(e, bot, coin, "лонг", [-0.01, -0.02, 0.005] * 8)
    q = 50 / px
    assert e.brain.review("ladder", coin, q, px, True, "тест") == q            # право выключено: справка только пишется
    dec = e.brain.last_decision[("ladder", coin)]
    assert dec["id"].startswith("М-") and "обучение: «против»" in dec["full"] and "BRAIN_MAIN_GATES" in dec["full"]
    assert "\n      📚 обучение:" in dec["short"]
    bot.learn_gate = True                                                       # право включено (основной с 01.12, *_kb)
    got = e.brain.review("ladder", coin, q, px, True, "тест")
    assert abs(got - q / 2) < 1e-12
    assert "учёл" in e.brain.last_decision[("ladder", coin)]["full"]
    e.brain.advisor.trust.st["обучение"] = {"hit": 10, "miss": 60}             # плохой экзамен не глушит голос (01.12)
    assert abs(e.brain.review("ladder", coin, q, px, True, "тест") - q / 2) < 1e-12


def test_decision_passport_and_trust_learning(tmp_path, monkeypatch):
    _with_movement(monkeypatch)
    monkeypatch.setenv("CODEX_HARD", "off")     # проверяем другой механизм на искусственном рынке; свод — tests/test_codex.py
    e = _engine(tmp_path, persist=True)
    e.trade_alerts = "off"
    coin = "ETH"
    px = e.prices[coin]
    e.account.fill("ladder", coin, 100 / px, px, True, "тест: вход")
    row = list(csv.DictReader((tmp_path / "trades.csv").open()))[-1]
    assert row["brain"].startswith("решение М-") and "обучение" in row["brain"] and "вывод:" in row["brain"]
    assert "риск:" in row["brain"] and "ближе всего к краю" in row["brain"]
    did = e.brain.last_decision[("ladder", coin)]["id"]
    dz = list(csv.DictReader((tmp_path / "dossiers.csv").open()))
    assert dz[-1]["decision_id"] == did and dz[-1]["reasoning"].startswith("решение М-")
    e.account.fill("ladder", coin, -100 / px, px * 0.97, False, "тест: стоп")
    out = e.account.sleeves["ladder"].pos(coin).qty
    assert out == 0
    recs = [p for p in (tmp_path / "tradedb").rglob("*.json") if p.parent.name != "tradedb"]
    rec = json.loads(recs[0].read_text())
    assert rec["decision_id"] == did and "решения мозга" in rec.get("decision_check", "")
    t = json.loads((tmp_path / "brain_trust.json").read_text())
    assert t["решения мозга"]["miss"] == 1
    exit_row = list(csv.DictReader((tmp_path / "trades.csv").open()))[-1]
    assert exit_row["brain"].startswith("выход разрешён")


def test_trust_check_marks_each_source():
    tr = advisor.Trust(None)
    lines = advisor.check(tr, {"verdict": "одобрено", "learn": "против", "against": True, "worst5_usd": -50.0}, -80.0)
    assert tr.st["обучение"]["hit"] == 1 and tr.st["книга ситуаций"]["hit"] == 1
    assert tr.st["сценарии"]["miss"] == 1 and tr.st["решения мозга"]["miss"] == 1
    assert any("ПРОБИТО" in x for x in lines)
    tr.st["обучение"] = {"hit": 5, "miss": 60}
    assert not tr.trusted("обучение") and "к Центру" in tr.text()


def test_growth_trend_and_alarm(tmp_path):
    rows = []
    for i, v in enumerate([0.60, 0.58, 0.56, 0.55, 0.53, 0.52, 0.50, 0.48]):
        rows.append({"day": f"2026-12-{i + 1:02d}", "dept": "Отделы-аналитики", "metric": "средняя точность прогнозов",
                     "value": v, "n": 100 + 10 * i})
        rows.append({"day": f"2026-12-{i + 1:02d}", "dept": "Мозг", "metric": "одобренные входы в плюс",
                     "value": 0.55, "n": 100 + 10 * i})
    ass = growth.assess(rows, "2026-12-08")
    acc = next(e for e in ass if e["dept"] == "Отделы-аналитики")
    assert acc["trend"] == "падает" and acc["alarm"] and acc["below"]
    br = next(e for e in ass if e["dept"] == "Мозг")
    assert br["trend"] == "стоит" and not br["alarm"]                       # стоит, но выше нормы — не застой
    calls = growth.calls(ass)
    assert len(calls) == 1 and calls[0][0] == "call" and "Отделы-аналитики" in calls[0][2]
    assert "📉" in growth.text(ass)
    out = growth.record(tmp_path, 1_764_547_200)                             # пустая модель не ломает табель
    assert isinstance(out, list)


def test_arena_limits_count_from_bot_account(tmp_path, monkeypatch):
    from tradebot.crypto.arena import ArenaEngine
    # синтетика случайная по списку монет: закрепляем список (03.12 из арены убраны TRX/XMR/KAS — без этого BTC «падал»)
    monkeypatch.setenv("ARENA_EXTRA_COINS", "XRP,ADA,AVAX,LINK,LTC,SUI,DOT,BCH,NEAR,APT,UNI,AAVE,ATOM,ARB,OP,FIL,ICP,ETC,"
                       "HBAR,XLM,INJ,TIA,RENDER,ALGO,CRV,SHIB,SEI,FET,TRX,XMR,QNT,SKY,PAXG,JASMY,COMP,GRT,KAS,STX,DASH,"
                       "ZEC,POL,XTZ,HYPE,ONDO")
    e = ArenaEngine(CryptoConfig(state_dir=tmp_path), persist=False, bots=["orig_ladder", "ladder_kb"])
    h = _hist(tuple(e.all_coins), hours=300)
    for c in e.all_coins:
        e.seed_history(c, h[c])
    e.prices = {c: h[c][-1].close for c in e.all_coins}
    e.now = h["BTC"][-1].t + 3600
    e.day_start_equity = e.account.equity(e.prices)
    px = e.prices["ETH"]
    cap = 0.10 * e.mult * 10_000                       # размер одной сделки — от счёта бота, не от всей арены
    got = e.brain.review("orig_ladder", "ETH", 3 * cap / px, px, True, "тест")
    assert abs(got * px - cap) < 1.0
