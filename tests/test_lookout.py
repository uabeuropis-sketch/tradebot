"""Дозор (1.12.2026): портфель против рынка, заблокированный переворот тренда, дневной убыток — зовём Центр."""
from types import SimpleNamespace

from tradebot.crypto.lookout import Lookout
from tradebot.crypto.paper import PaperAccount


def _eng(prices, short_usd=4000.0):
    acc = PaperAccount({"trend": 10_000.0}, 0.0004, 0.0012, 0.0)
    acc.fill("trend", "BTC", -short_usd / prices["BTC"], prices["BTC"], True, "шорт")
    return SimpleNamespace(account=acc, prices=prices, brain=SimpleNamespace(recent=[]), day_start_equity=10_000.0)


def test_against_market_calls_center_once(tmp_path):
    calls = []
    lk = Lookout(tmp_path, call_center=lambda *a: calls.append(a))
    e = _eng({"BTC": 100.0})
    assert lk.tick(e, 1_000_000) is None
    e.prices["BTC"] = 103.0                                       # +3% за 10 минут против шорта на 40% счёта
    msg = lk.tick(e, 1_000_600)
    assert msg and "против" in msg and calls and calls[0][1] == "дозор"
    assert lk.tick(e, 1_001_200) is None                          # тот же признак не повторяем 6 часов
    assert (tmp_path / "lookout.csv").exists()


def test_blocked_trend_reversal_and_day_loss(tmp_path):
    lk = Lookout(tmp_path)
    e = _eng({"BTC": 100.0}, short_usd=100.0)
    e.brain.recent = [["2026-11-30T00:01:00+00:00", "trend", "DOGE", "buy", "1013", "0", "отклонено",
                       "конфликт: другие боты держат шорт по DOGE", "тренд: EMA20 выше EMA50 на 4ч, лонг"]]
    e.day_start_equity = 10_400.0                                 # −3.8% за день
    msg = lk.tick(e, 2_000_000)
    assert "не дал тренду перевернуться по DOGE" in msg and "убыток за день" in msg


def test_extra_feeds_oversight_as_calls(tmp_path):
    lk = Lookout(tmp_path)
    e = _eng({"BTC": 100.0})
    assert lk.extra(e, 1_000_000) == []
    e.prices["BTC"] = 103.0
    items = lk.extra(e, 1_000_300)
    assert items and items[0][0] == "call" and items[0][1] == "основной" and "дозор:" in items[0][2]
    from tradebot.crypto.oversight import Oversight
    ov = Oversight(tmp_path)
    msg = ov.tick([], 1_000_300, extra=items)
    assert msg and "дозор" in msg                                 # надзор звонит Центру по признаку дозора


def test_scenarios_attached_as_watch_not_call():
    import inspect
    from tradebot.crypto import lookout
    src = inspect.getsource(lookout.Lookout.extra) if hasattr(lookout, "Lookout") else open(lookout.__file__).read()
    assert '("call", "основной", scenarios.text' not in src
    assert '("watch", "основной", scenarios.text' in src


def test_repeat_small_error_is_logged_not_called(tmp_path, monkeypatch):
    """04.12 дебюрократизация: повтор мелкой ошибки — в журнал для обучения, не вызов Центра; дорогая сделка — вызов."""
    from datetime import datetime, timezone
    from tradebot.crypto import errcost
    now = 3_000_000
    t = datetime.fromtimestamp(now - 60, timezone.utc).isoformat(timespec="seconds")
    rows = [{"time": t, "bot": "grid", "coin": "SUI", "pct": -0.002, "repeats": 5, "kind": "grid: защита",
             "reason": "защита"},
            {"time": t, "bot": "trend", "coin": "BTC", "pct": -0.015, "repeats": 0, "kind": "trend: стоп",
             "reason": "стоп"}]
    monkeypatch.setattr(errcost, "losses", lambda *_a, **_k: rows)
    lk = Lookout(tmp_path)
    sig = lk._cost(SimpleNamespace(), now)
    assert [k for k, _ in sig] == ["big_loss:trend:BTC"]
    assert "повтор 6-й" in (tmp_path / "lookout.csv").read_text()


def test_alarm_carries_top_wallets_snapshot(tmp_path, monkeypatch):
    """04.12: тревога дозора несёт строку «что делают лучшие кошельки» — справка, не правило."""
    from tradebot.crypto import altdata
    (tmp_path / "kb_wallets.json").write_text("{}")
    monkeypatch.setattr(altdata, "flash", lambda sd: {"by_coin": {"BTC": {"long": 2, "short": 9, "bias": -0.7}},
                                                       "wallets": 11, "voters": 12, "age_s": 0})
    lk = Lookout(tmp_path)
    e = _eng({"BTC": 100.0})
    lk.tick(e, 1_000_000)
    e.prices["BTC"] = 103.0
    msg = lk.tick(e, 1_000_600)
    assert "лучшие кошельки (11 из 12" in msg and "BTC 2 в лонге / 9 в шорте" in msg
