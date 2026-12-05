"""Свод законов трейдинга (01.12): азбука жёстко в мозге, выходы не трогаем, аудит считает нарушения."""
import random

from tradebot.crypto import codex
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar

T0 = 1_764_000_000


def _trend(n=120, k=0.004, seed=5, start=100.0):
    rnd, px, out = random.Random(seed), start, []
    for i in range(n):
        px *= 1 + k + rnd.gauss(0, 0.002)
        out.append(Bar(T0 - (n - i) * 3600, px, px * 1.003, px * 0.997, px))
    return out


def _flat(n=120):
    return [Bar(T0 - (n - i) * 3600, 100, 100.5, 99.5, 100 + (i % 2) * 0.1) for i in range(n)]


def _eng(tmp_path, monkeypatch, sol):
    monkeypatch.setenv("MARKET_SIDE_GUARD", "off")      # проверяем свод отдельно от фильтра BTC (Т-1, test_guard.py)
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=False)
    e.hist["SOL"] = sol
    e.prices = {"SOL": sol[-1].close}
    e.now = T0
    return e


def test_t2_no_entry_against_coin_trend(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch, _trend())
    px = e.prices["SOL"]
    q, _, why = e.brain._check_open("trend", "SOL", -1.0, px, False, maker=True)
    assert q == 0 and "закон Т-2" in why and "SOL растёт" in why
    q, _, why = e.brain._check_open("trend", "SOL", 1.0, px, False, maker=True)
    assert "закон" not in why                                   # по тренду — можно
    q, _, why = e.brain._check_open("pairs", "SOL", -1.0, px, False, maker=True)
    assert "закон" not in why                                   # рыночно-нейтральная книга


def test_mean_reversion_only_blocked_in_strong_trend(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch, _trend())                   # сильный рост: >3 диапазонов за сутки
    px = e.prices["SOL"]
    assert codex.run_atr(e.hist["SOL"]) > codex.STRONG_ATR
    q, _, why = e.brain._check_open("grid", "SOL", -1.0, px, False, maker=True)
    assert q == 0 and "закон Т-2" in why
    e.hist["SOL"] = _trend(k=0.0004, seed=9)                    # слабый рост — сетка продаёт рост, это её работа
    if codex.side_of(e.hist["SOL"]) > 0 and abs(codex.run_atr(e.hist["SOL"])) < codex.STRONG_ATR:
        q, _, why = e.brain._check_open("grid", "SOL", -1.0, e.hist["SOL"][-1].close, False, maker=True)
        assert "закон Т-2" not in why


def test_s1_trend_bot_needs_trend(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch, _flat())
    q, _, why = e.brain._check_open("trend", "SOL", 1.0, 100.0, False, maker=True)
    assert q == 0 and "закон С-1" in why
    q, _, why = e.brain._check_open("grid", "SOL", 1.0, 100.0, False, maker=True)
    assert "закон" not in why


def test_p1_revenge_and_p2_day_stop_from_real_fills(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch, _flat())
    e.account.fill("grid", "SOL", 1.0, 100.0, True, "вход")
    e.account.fill("grid", "SOL", -1.0, 99.0, True, "стоп")      # убыток — час без повторного лонга
    q, _, why = e.brain._check_open("grid", "SOL", 1.0, 100.0, False, maker=True)
    assert 0 < q <= 0.5 + 1e-9 and "закон П-1" in why              # 05.12 правило 8: не отказ, а ×0,5 + тень
    monkeypatch.setenv("BRAIN_MODE", "careful")
    q, _, why = e.brain._check_open("grid", "SOL", 1.0, 100.0, False, maker=True)
    assert q == 0 and "закон П-1" in why                          # осторожный режим и живые деньги — отказ, как было
    monkeypatch.delenv("BRAIN_MODE", raising=False)
    q, _, why = e.brain._check_open("grid", "SOL", -1.0, 100.0, False, maker=True)
    assert "закон П-1" not in why                                # другая сторона — не месть
    e.now += 3700
    q, _, why = e.brain._check_open("grid", "SOL", 1.0, 100.0, False, maker=True)
    assert "закон П-1" not in why
    cap = e.account.sleeves["grid"].equity(e.prices)
    e.codex_day = {"grid": (codex._day(e.now), -0.03 * cap)}
    q, _, why = e.brain._check_open("grid", "SOL", 1.0, 100.0, False, maker=True)
    assert q == 0 and "закон П-2" in why


def test_r2_no_averaging_into_strong_adverse_move(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch, _trend(k=-0.004))           # сильное падение
    px = e.prices["SOL"]
    e.account.sleeves["ladder"].pos("SOL").qty = 1.0            # лонг уже есть
    e.account.sleeves["ladder"].pos("SOL").avg = px * 1.1
    q, _, why = e.brain._check_open("ladder", "SOL", 1.0, px, False, maker=True)
    assert q == 0 and ("не усредняюсь" in why or "закон Т-2" in why)   # Р-2 — ADD_AGAINST_GUARD (#125)


def test_exits_never_blocked_and_switch(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch, _trend())
    px = e.prices["SOL"]
    monkeypatch.setenv("CODEX_HARD", "off")
    e.account.fill("trend", "SOL", -1.0, px, False, "шорт против роста (выключатель)")
    monkeypatch.setenv("CODEX_HARD", "on")
    e.account.fill("trend", "SOL", 1.0, px, False, "выход")       # закрытие шорта — выход, закон не держит
    assert e.account.sleeves["trend"].pos("SOL").qty == 0


def test_audit_counts_violations(tmp_path):
    import csv
    from tradebot.crypto import codex_audit as ca
    bars = _trend(n=200, start=100.0)
    shift = [Bar(b.t + 200 * 3600, b.open, b.high, b.low, b.close) for b in bars]
    from datetime import datetime, timezone
    t = datetime.fromtimestamp(shift[-1].t + 3600 + 60, timezone.utc).isoformat()
    t2 = datetime.fromtimestamp(shift[-1].t + 3600 + 120, timezone.utc).isoformat()
    f = tmp_path / "trades.csv"
    with f.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd", "fee",
                    "reason", "brain"])
        px = shift[-1].close
        w.writerow([1, t, "trend", "SOL", "открыта", "шорт", 100, px, px, 0, 0.05, "", ""])
        w.writerow([2, t2, "trend", "SOL", "закрыта", "шорт", 100, px * 1.01, px, -1.0, 0.05, "", ""])
    a = ca.audit([f], {"SOL": shift, "BTC": shift}, 24)
    b = a["books"]["основной"]
    assert b["entries"] == 1 and b["laws"]["Т-2"]["n"] == 1 and b["laws"]["Т-1"]["n"] == 1
    assert b["bad_usd"] == -1.0 and "Т-2" in ca.text(a)


def test_s4_negative_expectancy_blocks_entries(tmp_path, monkeypatch):
    """С-5 (02.12, аудит): мелкие тейки и крупные стопы дают минус за окно — новых входов нет; выходы не трогаем."""
    from types import SimpleNamespace
    from tradebot.crypto import codex
    from tradebot.crypto.paper import Sleeve
    monkeypatch.delenv("CODEX_HARD", raising=False)
    e = SimpleNamespace(now=1_000_000.0, prices={"ETH": 100.0}, hist={}, account=SimpleNamespace(sleeves={"ladder": Sleeve(100000.0)}, journal=None))
    brain = SimpleNamespace(eng=e)
    for i in range(18):
        codex.on_close(e, {"bot": "ladder", "coin": "ETH", "before_qty": 1.0, "qty": -1.0, "after_qty": 0.0, "pnl": 1.0, "fee": 0.1})
    assert codex.check(brain, "ladder", "ETH", 1.0, 100.0) is None or codex.check(brain, "ladder", "ETH", 1.0, 100.0)[0] != "С-5"
    e.now += 4000                                  # после месть-паузы
    for i in range(3):
        codex.on_close(e, {"bot": "ladder", "coin": "ETH", "before_qty": 1.0, "qty": -1.0, "after_qty": 0.5, "pnl": -15.0, "fee": 0.1})
    law = codex.check(brain, "ladder", "ETH", 1.0, 100.0)
    assert law and law[0] == "С-5" and "ожидание отрицательное" in law[1]
    e.now += 8 * 86400                             # минус ушёл из окна — снова можно
    assert codex.check(brain, "ladder", "ETH", 1.0, 100.0) is None


def test_s4_seeds_from_journal(tmp_path):
    from types import SimpleNamespace
    from tradebot.crypto import codex
    j = tmp_path / "journal.csv"
    rows = ["time_utc,bot,coin,side,qty,price,notional,fee,realized_pnl,reason"]
    rows += [f"2026-12-01T10:{i:02d}:00+00:00,grid,ETH,sell,1,100,100,0.1,{'1.00' if i < 15 else '-20.00'},x" for i in range(22)]
    rows += ["2026-12-01T09:00:00+00:00,grid,ETH,buy,1,100,100,0.1,0.00,вход"]
    j.write_text("\n".join(rows) + "\n")
    from datetime import datetime
    e = SimpleNamespace(now=datetime.fromisoformat("2026-12-02T00:00:00+00:00").timestamp(), account=SimpleNamespace(journal=j))
    n, net, aw, al = codex.expectancy(e, "grid")
    assert n == 22 and net < 0 and aw > 0 and al < -19


def test_audit_btc_boundary_is_noise_and_hourly_report(tmp_path):
    """02.12: против BTC у самой средней (±0.2%) — шум расхождения часовых свечей и живых цен, не нарушение Т-1."""
    import csv
    from datetime import datetime, timezone
    from tradebot.crypto import codex_audit as ca
    flat = [Bar(1_700_000_000 + i * 3600, 100, 100.2, 99.8, 100.0 + (0.05 if i % 2 else -0.05) + i * 0.0005)
            for i in range(200)]
    mk = tmp_path / "market"
    mk.mkdir()
    for c in ("BTC", "ETH"):
        with (mk / f"{c}.csv").open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["t", "open", "high", "low", "close"])
            for b in flat:
                w.writerow([b.t, b.open, b.high, b.low, b.close])
    latest = tmp_path / "latest"
    latest.mkdir()
    t = datetime.fromtimestamp(flat[-1].t + 3600 + 60, timezone.utc).isoformat()
    with (latest / "trades.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd", "fee",
                    "reason", "brain"])
        w.writerow([1, t, "grid", "ETH", "открыта", "шорт", 100, 100, 100, 0, 0, "", ""])
    msg = ca.write_reports(latest, mk)
    import json
    sm = json.loads((latest / "codex_audit.json").read_text())
    assert "Т-1" not in sm["day"]["основной"]["violations"]
    assert sm["day"]["основной"]["clean_pct"] == 1.0 and "чистых 100%" in msg
    assert (latest / "codex_audit.md").exists()


def test_inquest_names_law(tmp_path):
    from tradebot.crypto import inquest
    up = _trend(n=200, start=100.0)
    hist = {"ETH": up, "BTC": up}
    t_in = up[-1].t + 3600 + 60
    laws = inquest.laws_at(hist, "ETH", "trend", -1, t_in)
    ids = [x for x, _ in laws]
    assert "Т-2" in ids and "Т-1" in ids
    assert inquest.laws_at(hist, "ETH", "pairs", -1, t_in) == []


def test_codex_day_survives_restart(tmp_path):
    """02.12: после перезапуска стоп-день П-2 и пауза П-1 берут сегодняшние убытки из журнала."""
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from tradebot.crypto.paper import Sleeve
    now = datetime(2026, 12, 2, 5, 0, tzinfo=timezone.utc).timestamp()
    j = tmp_path / "journal.csv"
    j.write_text("time_utc,bot,coin,side,qty,price,notional,fee,realized_pnl,reason\n"
                 "2026-12-02T04:30:00+00:00,grid,ETH,sell,1,100,100,0.1,-30.00,стоп\n")
    e = SimpleNamespace(now=now, prices={"ETH": 100.0, "SOL": 10.0}, hist={},
                        account=SimpleNamespace(sleeves={"grid": Sleeve(1000.0)}, journal=j))
    brain = SimpleNamespace(eng=e)
    law = codex.check(brain, "grid", "SOL", 1.0, 10.0)
    assert law and law[0] == "П-2"
    e2 = SimpleNamespace(now=now, prices={"ETH": 100.0}, hist={},
                         account=SimpleNamespace(sleeves={"grid": Sleeve(100000.0)}, journal=j))
    law = codex.check(SimpleNamespace(eng=e2), "grid", "ETH", 1.0, 100.0)
    assert law and law[0] == "П-1"


def test_s5_judges_only_current_rules_on_main(tmp_path, monkeypatch):
    """Вызов №202 (02.12): лесенку основного v2 (с 02.12) не судим по минусу старой лесенки v1; арену — как прежде."""
    from datetime import datetime
    from types import SimpleNamespace
    j = tmp_path / "journal.csv"
    rows = ["time_utc,bot,coin,side,qty,price,notional,fee,realized_pnl,reason"]
    rows += [f"2026-12-01T10:{i:02d}:00+00:00,ladder,ETH,sell,1,100,100,0.1,-15.00,старая лесенка" for i in range(25)]
    rows += [f"2026-12-02T10:{i:02d}:00+00:00,ladder,ETH,sell,1,100,100,0.1,1.00,новая лесенка" for i in range(10)]
    j.write_text("\n".join(rows) + "\n")
    now = datetime.fromisoformat("2026-12-02T22:00:00+00:00").timestamp()
    main = SimpleNamespace(now=now, account=SimpleNamespace(journal=j))
    arena = SimpleNamespace(now=now, account=SimpleNamespace(journal=j), arena_names=["ladder"])
    monkeypatch.setenv("CODEX_EXP_SINCE_MAIN", "trend=2026-12-01T00:00,ladder=2026-12-02T00:00")
    assert codex.expectancy(main, "ladder")[0] == 10 and codex.expectancy(main, "ladder")[1] > 0
    assert codex.expectancy(arena, "ladder")[0] == 35                    # арена: настройка основного её не трогает
    monkeypatch.delenv("CODEX_EXP_SINCE_MAIN")
    main2 = SimpleNamespace(now=now, account=SimpleNamespace(journal=j))
    assert codex.expectancy(main2, "ladder")[0] == 35


def test_t2_lets_school_counter_trend_pass(tmp_path):
    """03.12 (вызов №319): «лонг после капитуляции» учебного кошелька 3 ч отклонялся законом Т-2 — по паспорту он
    против рынка. Свод его не держит; обычный направленный бот — по-прежнему держит."""
    class B:
        pass
    b = B()
    b.eng = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=False)
    bars = [Bar(x.t, 200 - x.open, 200 - x.low, 200 - x.high, 200 - x.close) for x in _trend()]   # падение
    b.eng.hist["SOL"], b.eng.prices, b.eng.now = bars, {"SOL": bars[-1].close}, T0
    assert codex.check(b, "trend", "SOL", 1.0, bars[-1].close)[0] == "Т-2"
    assert codex.check(b, "sch_capit_bounce", "SOL", 1.0, bars[-1].close) is None


def test_s5_judges_bot_in_current_regime(tmp_path, monkeypatch):
    """04.12 «нет плохих ботов — есть плохое назначение»: С-5 по режиму рынка. В режиме, где бот доказал плюс,
    он работает при общем минусе; в режиме, где доказал минус, стоит; мало сделок в режиме — общий итог."""
    from types import SimpleNamespace
    from tradebot.crypto import codex
    now = 2_000_000_000.0
    rows = [(now - 3600 - i, -10.0, "down") for i in range(25)] + [(now - 7200 - i, 2.0, "range") for i in range(25)]
    e = SimpleNamespace(now=now, codex_exp={"grid": list(rows)})
    assert codex.expectancy(e, "grid")[1] < 0                          # в целом минус
    assert codex.expectancy(e, "grid", "range")[0] == 25 and codex.expectancy(e, "grid", "range")[1] > 0
    assert codex.expectancy(e, "grid", "down")[1] < 0
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    monkeypatch.setenv("CRYPTO_MODE", "paper")
    monkeypatch.setenv("ALPACA_PAPER", "true")
    eng = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    eng.now = now
    eng.codex_exp = {"grid": list(rows)}
    coin = next(b for b in eng.bots if b.name == "grid").coins[0]
    monkeypatch.setattr(codex, "_key", lambda e: "range")
    r = codex.check(eng.brain, "grid", coin, 1.0, 100.0)
    assert not r or r[0] != "С-5"
    monkeypatch.setattr(codex, "_key", lambda e: "down")
    r = codex.check(eng.brain, "grid", coin, 1.0, 100.0)
    assert r and r[0] == "С-5" and "в режиме «down»" in r[1]
    monkeypatch.setattr(codex, "_key", lambda e: "up")                 # в росте сделок нет — общий итог (минус)
    r = codex.check(eng.brain, "grid", coin, 1.0, 100.0)
    assert r and r[0] == "С-5" and "в режиме" not in r[1]

def test_noc5_twin_skips_only_c5(monkeypatch):
    """04.12: двойник арены *_noc5 не попадает под С-5, остальные счета и копии — попадают."""
    from types import SimpleNamespace
    from tradebot.crypto import codex, arena
    from tradebot.crypto.paper import Sleeve
    monkeypatch.delenv("CODEX_HARD", raising=False)
    monkeypatch.delenv("CODEX_OFF", raising=False)
    assert "grid_noc5" in arena.SHADOWS and "ladder_noc5" in arena.SHADOWS
    assert codex.no_c5("grid_noc5") and not codex.no_c5("grid") and not codex.no_c5("sch_grid_noc5")
    for bot in ("ladder", "ladder_noc5"):
        e = SimpleNamespace(now=1_000_000.0, prices={"ETH": 100.0}, hist={},
                            account=SimpleNamespace(sleeves={bot: Sleeve(100000.0)}, journal=None))
        brain = SimpleNamespace(eng=e)
        for i in range(18):
            codex.on_close(e, {"bot": bot, "coin": "ETH", "before_qty": 1.0, "qty": -1.0, "after_qty": 0.0, "pnl": 1.0, "fee": 0.1})
        e.now += 4000
        for i in range(3):
            codex.on_close(e, {"bot": bot, "coin": "ETH", "before_qty": 1.0, "qty": -1.0, "after_qty": 0.5, "pnl": -15.0, "fee": 0.1})
        law = codex.check(brain, bot, "ETH", 1.0, 100.0)
        if bot == "ladder":
            assert law and law[0] == "С-5"
        else:
            assert not law or law[0] != "С-5"


def test_school_sleeve_family_and_flush_is_mean_reversion():
    """04.12 вызов №613: рукав sch_<бот> — семья бота; выкуп пролива — возврат к среднему (Т-2 только против сильного тренда)."""
    from tradebot.crypto import codex
    assert codex.family("sch_flush") == "flush" and codex.family("sch_grid_short") == "grid"
    assert codex.family("v1_trend") == "trend" and codex.family("trend·v1") == "trend"
    assert not codex.against_trend(codex.family("sch_flush"), 1, 1.0, -1)       # слабый тренд против — можно
    assert codex.against_trend(codex.family("sch_flush"), 1, 99.0, -1)          # сильный — нельзя
    assert codex.against_trend(codex.family("sch_rally_short"), 1, 1.0, -1)     # направленный — как раньше


def test_guard_t2_respects_strategy_horizon():
    """04.12 карта конфликтов №3: медленный тренд (CTA, окно недель) Т-2 по 72 ч режет только при сильном ходе против.
    Сторож класса: каждая семья из SLOW_TREND и MEAN_REV — слабый ход против можно, сильный — нельзя; направленные — как раньше."""
    for fam in codex.SLOW_TREND + codex.MEAN_REV:
        assert not codex.against_trend(fam, 1, 1.0, -1), fam
        assert codex.against_trend(fam, 1, 99.0, -1), fam
    assert codex.family("sch_cta_trend") in codex.SLOW_TREND and codex.family("cta") in codex.SLOW_TREND
    assert codex.against_trend(codex.family("trend"), 1, 1.0, -1)


def _c5_blocked(now=2_000_000_000.0, bot="ladder"):
    from types import SimpleNamespace
    from tradebot.crypto.paper import Sleeve
    rows = [(now - 3600 * 30 - i, -10.0, "") for i in range(25)]
    e = SimpleNamespace(now=now, prices={"ETH": 100.0}, hist={}, codex_exp={bot: list(rows)}, events=[],
                        account=SimpleNamespace(sleeves={bot: Sleeve(100000.0)}, journal=None))
    return e, SimpleNamespace(eng=e)


def test_guard_c5_lifts_by_condition_not_timer(monkeypatch):
    """04.12 (правила №10/11, сверка торговли с правилами): С-5 снимался только тем, что минус уходил из 7-дневного окна,
    а заблокированный бот новых закрытий не даёт — выход был только по таймеру. Сторож класса «запрет снимается только
    временем»: свежие доказательства после запрета (тень бота или настоящие закрытия) в плюсе — запрет снят сразу,
    в минусе или мало — стоит; после снятия бота судят с чистого листа."""
    from types import SimpleNamespace
    monkeypatch.delenv("CODEX_HARD", raising=False)
    monkeypatch.delenv("CODEX_OFF", raising=False)
    monkeypatch.setattr(codex, "_key", lambda e: "")
    e, brain = _c5_blocked()
    law = codex.check(brain, "ladder", "ETH", 1.0, 100.0)
    assert law and law[0] == "С-5" and "тень бота" in law[1]
    since = e.codex_c5["ladder"]["since"]

    def vrow(dt, res, reason="закон С-5"):
        from datetime import datetime, timezone
        return {"time_utc": datetime.fromtimestamp(since + dt, timezone.utc).isoformat(), "bot": "ladder", "coin": "ETH",
                "reason": reason, "status": "закрыта", "result_pct": str(res)}
    # тень в минусе или мало теней — запрет стоит
    e.virtual = SimpleNamespace(rows=[vrow(60 * i, -0.02) for i in range(10)] + [vrow(60, 0.05) for _ in range(3)])
    e.now += 3600
    assert (codex.check(brain, "ladder", "ETH", 1.0, 100.0) or ("",))[0] == "С-5"
    # чужие причины и отказы до запрета не считаются
    e.virtual.rows = [vrow(60, 0.02, "нет места") for _ in range(10)] + [vrow(-3600, 0.02) for _ in range(10)]
    assert (codex.check(brain, "ladder", "ETH", 1.0, 100.0) or ("",))[0] == "С-5"
    # тень в плюсе — снят по условию, задолго до конца окна
    e.virtual.rows = [vrow(60 * i, 0.01) for i in range(codex.C5_LIFT_N)]
    law = codex.check(brain, "ladder", "ETH", 1.0, 100.0)
    assert not law or law[0] != "С-5"
    assert e.codex_c5["ladder"].get("lift") and any("С-5 снят" in x for x in e.events)
    assert codex.expectancy(e, "ladder")[0] == 0               # старый минус больше не судит
    # настоящие закрытия после запрета снимают только там, где бот входит учебной ставкой (демо), и плюс больше
    # среднего стопа окна: на основном счёте после запрета закрываются лишь старые мелкие тейки сетки
    from tradebot.crypto import fastmode
    e2, brain2 = _c5_blocked()
    assert codex.check(brain2, "ladder", "ETH", 1.0, 100.0)[0] == "С-5"
    s2 = e2.codex_c5["ladder"]["since"]
    e2.codex_exp["ladder"] += [(s2 + 60 * (i + 1), 3.0, "") for i in range(codex.C5_LIFT_N)]
    e2.now = s2 + 3600
    assert codex.check(brain2, "ladder", "ETH", 1.0, 100.0)[0] == "С-5"     # основной счёт: тейки старых позиций
    monkeypatch.setattr(fastmode, "applies", lambda e, b: True)
    e2, brain2 = _c5_blocked()
    assert codex.check(brain2, "ladder", "ETH", 1.0, 100.0)[0] == "С-5"
    s2 = e2.codex_c5["ladder"]["since"]
    e2.codex_exp["ladder"] += [(s2 + 60 * (i + 1), 1.0, "") for i in range(codex.C5_LIFT_N)]
    e2.now = s2 + 3600
    assert codex.check(brain2, "ladder", "ETH", 1.0, 100.0)[0] == "С-5"     # +8$ не покрывают средний стоп 10$
    e2, brain2 = _c5_blocked()
    assert codex.check(brain2, "ladder", "ETH", 1.0, 100.0)[0] == "С-5"
    s2 = e2.codex_c5["ladder"]["since"]
    e2.codex_exp["ladder"] += [(s2 + 60 * (i + 1), 3.0, "") for i in range(codex.C5_LIFT_N)]
    e2.now = s2 + 3600
    r = codex.check(brain2, "ladder", "ETH", 1.0, 100.0)
    assert not r or r[0] != "С-5"


def test_c5_is_probe_on_demo_and_refusal_otherwise(tmp_path, monkeypatch):
    """На демо С-5 — учебная ставка ×0,25 (fastmode), иначе бот не даст закрытий и не выйдет из запрета по условию;
    где быстрый режим не действует (основной счёт без карточки, живые деньги) — отказ, как был."""
    from tradebot.crypto import fastmode
    monkeypatch.setenv("CRYPTO_MODE", "paper")
    monkeypatch.setenv("ALPACA_PAPER", "true")
    monkeypatch.delenv("CODEX_HARD", raising=False)
    monkeypatch.delenv("CODEX_OFF", raising=False)
    eng = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    now = 2_000_000_000.0
    eng.now = now
    eng.codex_exp = {"grid": [(now - 3600 - i, -10.0, "") for i in range(25)]}
    monkeypatch.setattr(codex, "_key", lambda e: "")
    coin = next(b for b in eng.bots if b.name == "grid").coins[0]
    calls = []
    real = codex.check

    def spy(brain, bot, c, q, px, skip=()):
        calls.append(skip)
        return real(brain, bot, c, q, px, skip=skip)
    monkeypatch.setattr(codex, "check", spy)
    monkeypatch.setenv("BRAIN_MODE", "careful")             # осторожный режим / живые деньги — отказ, как было
    q, verdict, why = eng.brain._check_open("grid", coin, 1.0, 100.0, False, maker=True)
    assert q == 0 and "закон С-5" in why
    monkeypatch.setenv("BRAIN_MODE", "fast")                # 05.12 правило 8: демо, ядро тоже — ×0,5 + тень
    calls.clear()
    q, verdict, why = eng.brain._check_open("grid", coin, 1.0, 100.0, False, maker=True)
    assert "закон С-5" not in why or "учебная ставка" in why
    assert ("С-5",) in calls                                  # остальные законы азбуки проверены и при пробе
