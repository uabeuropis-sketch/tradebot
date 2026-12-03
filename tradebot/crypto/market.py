"""Рыночные данные Coinbase Advanced Trade (публичные эндпоинты, ключи не нужны)."""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass

import requests

BASE = "https://api.coinbase.com/api/v3/brokerage/market/products"
GRAN = {60: "ONE_MINUTE", 300: "FIVE_MINUTE", 900: "FIFTEEN_MINUTE", 3600: "ONE_HOUR", 86400: "ONE_DAY"}
MAX_CANDLES = 350


@dataclass
class Bar:
    t: int        # начало свечи, unix-секунды UTC
    open: float
    high: float
    low: float
    close: float


def product_id(coin: str) -> str:
    return f"{coin.upper()}-USD"


class _Pace:
    """03.12 (дежурный 03:27: «ошибок за час 113: цены 56, цены арены 57», в журнале 429 Too Many Requests): после
    параллельного опроса (#197) 4 потока вместе превышали лимит Coinbase 10 запросов/с, и каждый 429 по монете
    основного обрывал весь проход цен. Общий для всех потоков темп: не чаще PRICE_RPS запросов в секунду (по умолчанию 8)."""

    def __init__(self, rps: float):
        self.gap = 1.0 / max(rps, 0.1)
        self.lock = threading.Lock()
        self.next_t = 0.0

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next_t)
            self.next_t = t + self.gap
        if t > now:
            time.sleep(t - now)


PACE = _Pace(float(os.getenv("PRICE_RPS", "8")))
RETRY_429 = int(os.getenv("PRICE_RETRY_429", "2"))
# 03.12 (замер #202 в 04:50: медиана прохода 1,3 с, но пики 24–83 с): один подвисший запрос с timeout=20 держал весь
# проход. Короткий срок на запрос и общий срок на проход; монета, что не успела, догоняет в следующем цикле.
TIMEOUT_S = float(os.getenv("PRICE_TIMEOUT", "5"))
DEADLINE_S = float(os.getenv("PRICE_DEADLINE", "15"))


class PriceLate(Exception):
    """Монета не успела в срок прохода цен: не ошибка биржи, догонит в следующем цикле (last не сдвинут)."""


class CoinbaseMarket:
    def __init__(self, session: requests.Session | None = None):
        self.s = session or requests.Session()

    def candles(self, coin: str, seconds: int, start: int, end: int) -> list[Bar]:
        """Свечи [start, end) по возрастанию времени, с разбивкой на запросы по 350 штук."""
        out: dict[int, Bar] = {}
        step = seconds * (MAX_CANDLES - 1)
        a = start
        while a < end:
            b = min(a + step, end)
            for attempt in range(RETRY_429 + 1):
                PACE.wait()
                r = self.s.get(f"{BASE}/{product_id(coin)}/candles",
                               params={"start": str(a), "end": str(b), "granularity": GRAN[seconds]},
                               timeout=TIMEOUT_S)
                if getattr(r, "status_code", 200) != 429 or attempt == RETRY_429:
                    break
                time.sleep(0.5 * (attempt + 1))         # 429: короткая пауза и повтор (лимит Coinbase — на секунду)
            r.raise_for_status()
            for c in r.json().get("candles", []):
                bar = Bar(int(c["start"]), float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"]))
                out[bar.t] = bar
            a = b
        return [out[k] for k in sorted(out)]

    def closed_minutes(self, coin: str, since: int, now: int | None = None) -> list[Bar]:
        """Закрытые минутные свечи после since (не включая текущую незакрытую)."""
        now = int(now or time.time())
        cur = now - now % 60
        if cur <= since + 60:
            return []
        return [b for b in self.candles(coin, 60, since + 60, cur) if since < b.t < cur]


_tls = threading.local()


def _thread_market() -> "CoinbaseMarket":
    m = getattr(_tls, "mkt", None)
    if m is None:
        m = _tls.mkt = CoinbaseMarket()
    return m


def closed_minutes_many(coins: list[str], last: dict, workers: int | None = None,
                        fetch=None, now: int | None = None, deadline: float | None = None) -> dict:
    """03.12 (журнал 00:12–00:55: «цикл 71–102 с — цены 55–99 с»): ~50 монет опрашивались по очереди, и свеча
    доходила до мозга через 1–1,5 мин. Теперь параллельно пулом из 4 потоков (сеть, а не процессор; 4 — с запасом к лимиту Coinbase 10 запросов/с): {монета: свечи
    или исключение}. Порядок обработки задаёт вызывающий — как раньше. PRICE_WORKERS=1 — по очереди."""
    workers = int(workers or os.getenv("PRICE_WORKERS", "4"))
    now = int(now or time.time())
    if fetch is None:
        return _with_ws(coins, last, workers, now, deadline)
    fetch = fetch or (lambda c: _thread_market().closed_minutes(c, last[c], now))

    def one(c):
        try:
            return c, fetch(c)
        except Exception as e:  # noqa: BLE001 — решает вызывающий: основной — ошибка цикла, арена — пропуск
            return c, e
    if workers <= 1 or len(coins) <= 1:
        return dict(one(c) for c in coins)
    from concurrent.futures import ThreadPoolExecutor, wait
    ex = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="prices")
    futs = {c: ex.submit(one, c) for c in coins}
    wait(futs.values(), timeout=deadline if deadline is not None else DEADLINE_S)
    ex.shutdown(wait=False, cancel_futures=True)     # опоздавшие не держат проход: их свечи — в следующем цикле
    return {c: (f.result()[1] if f.done() and not f.cancelled() else PriceLate(f"{c}: не успела за срок прохода"))
            for c, f in futs.items()}


def _with_ws(coins: list[str], last: dict, workers: int, now: int, deadline: float | None,
             ws=None, rest=None, clock=None) -> dict:
    """03.12: WebSocket — основной путь, REST — запасной (ws_prices.py). shadow: всё по REST + сверка с потоком."""
    from . import ws_prices
    clock = clock or time.time
    if ws is None:
        ws = ws_prices.get(coins)
    rest = rest or (lambda c: _thread_market().closed_minutes(c, last[c], now))
    if ws is None:
        return closed_minutes_many(coins, last, workers, fetch=rest, now=now, deadline=deadline)
    t = clock()
    if ws_prices.mode() == "on":
        if 0 <= t - (int(t) - int(t) % 60) < ws_prices.GRACE:   # только что закрылась минута — ждём поздние сделки
            time.sleep(ws_prices.GRACE - (t - (int(t) - int(t) % 60)))
            t = clock()
        out, need = {}, []
        for c in coins:
            got = ws.closed(c, last[c], t)
            if got is None:
                need.append(c)
            else:
                out[c] = got
        ws.used["ws"] += len(out)
        ws.used["rest"] += len(need)
        if need:
            out.update(closed_minutes_many(need, last, workers, fetch=rest, now=now, deadline=deadline))
        return {c: out[c] for c in coins}
    got = closed_minutes_many(coins, last, workers, fetch=rest, now=now, deadline=deadline)
    t = clock()
    for c, bars in got.items():
        if isinstance(bars, list) and bars:
            ws.compare(c, bars, t)
    return got
