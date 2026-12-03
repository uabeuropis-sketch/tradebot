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
