"""Дежурный по данным и сбоям (29.11.2026)."""
import csv

from tradebot.crypto import braindb, watchdog
from tradebot.crypto.market import Bar
from tests.test_tradedb import _eng


def test_candles_clean_then_broken(tmp_path):
    e, t0 = _eng(tmp_path)
    now = e.hist["SOL"][-1].t + 3600
    assert watchdog.candle_issues(e.hist, now) == []
    h = e.hist["SOL"]
    h.append(Bar(h[-1].t, 1, 2, 0.5, 1.5))                       # дубль часа
    h.append(Bar(h[-1].t + 5 * 3600, 150, 151, 149, 150))          # дыра 4 часа и скачок
    out = " ".join(watchdog.candle_issues(e.hist, now + 6 * 3600))
    assert "дубли" in out and "пропущено" in out and "скачок" in out


def test_tick_alerts_once_and_recovers(tmp_path):
    e, t0 = _eng(tmp_path)
    wd = watchdog.Watchdog(tmp_path, {"цикл цен": 600})
    now = e.hist["SOL"][-1].t + 3600
    assert wd.tick([e, None], now) is None                         # всё чисто — молчим
    watchdog.beat("цикл цен", now)
    msg = wd.tick([e, None], now + 3600 + 700)
    assert "новые проблемы" in msg and "цикл цен: не работает" in msg
    assert wd.tick([e, None], now + 2 * 3600 + 700) is None        # та же беда час спустя — без повтора
    assert "не работает" in wd.status()
    watchdog.beat("цикл цен", now + 3 * 3600 + 600)
    msg = wd.tick([e, None], now + 3 * 3600 + 700)
    assert msg.startswith("✅") and wd.status() == "🩺 Дежурный: всё в порядке."
    rows = list(csv.DictReader((tmp_path / "health.csv").open()))
    assert [r["status"] for r in rows] == ["проблема", "починилось"]
    assert braindb.build(tmp_path)["health"] == 2


def test_errors_counted():
    for _ in range(watchdog.ERRORS_ALERT):
        watchdog.note_error("цены", 1000.0)
    assert watchdog.error_issues(1500.0) and not watchdog.error_issues(10_000.0)


def test_zero_sleeve_from_regime_book_is_not_negative():
    """02.12 (Р-8): книга режимов отдала весь свободный капитал тренда — у него ~$0, это не «отрицательный капитал»."""
    from types import SimpleNamespace
    from tradebot.crypto import watchdog
    from tradebot.crypto.paper import Sleeve
    dust = Sleeve(133.0); dust.realized, dust.fees, dust.funding = -132.0, 6.0, -4.6     # −0.4$
    neg = Sleeve(10.0); neg.realized = -60.0
    eng = SimpleNamespace(account=SimpleNamespace(sleeves={"trend": dust, "x": neg}), prices={})
    out = watchdog.account_issues(eng)
    assert len(out) == 1 and out[0].startswith("x:")


def test_school_sleeve_is_judged_by_the_whole_wallet():
    """05.12 вызов №646: рукав кошелька торгует от кошелька, его бухгалтерский капитал — центы; минус $1 у одного
    рукава — не сбой. Сбой — минус всего кошелька. Небучебный рукав в минусе — тревога, как раньше."""
    from types import SimpleNamespace
    from tradebot.crypto import watchdog
    from tradebot.crypto.paper import Sleeve
    pairs = Sleeve(0.16); pairs.realized = -1.4                    # −1,2$ у рукава
    rev = Sleeve(40.0)                                             # кошелёк целиком в плюсе
    eng = SimpleNamespace(account=SimpleNamespace(sleeves={"sch_pairs": pairs, "sch_pairs_rev": rev}), prices={})
    assert watchdog.account_issues(eng) == []
    rev.realized = -45.0                                           # кошелёк целиком ушёл в минус
    out = watchdog.account_issues(eng)
    assert len(out) == 1 and out[0].startswith("учебный кошелёк")
    core = Sleeve(1.0); core.realized = -5.0
    eng.account.sleeves = {"trend": core}
    assert watchdog.account_issues(eng)[0].startswith("trend:")
