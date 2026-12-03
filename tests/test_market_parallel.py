"""03.12: минутные свечи ~50 монет — параллельно, ошибка монеты возвращается, а не роняет весь проход."""
import threading
import time

from tradebot.crypto.market import closed_minutes_many


def test_parallel_fetch_is_faster_and_keeps_errors():
    seen = set()

    def fetch(c):
        seen.add(threading.current_thread().name)
        time.sleep(0.1)
        if c == "BAD":
            raise TimeoutError("coinbase")
        return [c]
    coins = [f"C{i}" for i in range(12)] + ["BAD"]
    t = time.time()
    got = closed_minutes_many(coins, {}, workers=6, fetch=fetch)
    assert time.time() - t < 0.6                       # по очереди было бы 1,3 с
    assert got["C3"] == ["C3"] and isinstance(got["BAD"], TimeoutError)
    assert len(seen) > 1
    assert closed_minutes_many(["A", "B"], {}, workers=1, fetch=lambda c: [c]) == {"A": ["A"], "B": ["B"]}


class _Resp:
    def __init__(self, code, candles=()):
        self.status_code = code
        self._c = list(candles)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"{self.status_code} Client Error")

    def json(self):
        return {"candles": self._c}


def test_429_is_retried_and_pace_is_shared(monkeypatch):
    """03.12 (дежурный: 113 ошибок цен за час, в журнале 429 Too Many Requests после #197): 429 — повтор после
    паузы, а не обрыв прохода; общий темп всех потоков не выше PRICE_RPS."""
    from tradebot.crypto import market
    calls = []

    class S:
        def get(self, url, params=None, timeout=None):
            calls.append(time.monotonic())
            if len(calls) == 1:
                return _Resp(429)
            return _Resp(200, [{"start": "120", "open": "1", "high": "1", "low": "1", "close": "1"}])
    monkeypatch.setattr(market, "PACE", market._Pace(50))
    bars = market.CoinbaseMarket(S()).closed_minutes("BTC", 60, now=240)
    assert [b.t for b in bars] == [120] and len(calls) == 2
    pace = market._Pace(20)
    t = time.monotonic()
    threads = [threading.Thread(target=pace.wait) for _ in range(6)]
    [th.start() for th in threads]
    [th.join() for th in threads]
    assert time.monotonic() - t >= 0.2                 # 6 запросов при 20/с — не быстрее 0,25 с (с запасом)


def test_slow_coin_does_not_hold_the_pass():
    """03.12 (#202: пики прохода цен 24–83 с при медиане 1,3 с): монета, что не успела за срок, возвращается
    как PriceLate (догонит в следующем цикле), остальные — сразу."""
    from tradebot.crypto.market import PriceLate

    def fetch(c):
        time.sleep(1.5 if c == "SLOW" else 0.01)
        return [c]
    t = time.time()
    got = closed_minutes_many(["A", "B", "SLOW"], {}, workers=4, fetch=fetch, deadline=0.3)
    assert time.time() - t < 1.0
    assert got["A"] == ["A"] and isinstance(got["SLOW"], PriceLate)
