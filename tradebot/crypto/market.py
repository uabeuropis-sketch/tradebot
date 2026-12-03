"""Рыночные данные крипты (публичные эндпоинты, ключи не нужны).

03.12 (решение Станислава 10:01–10:02 UTC: «работаем на Bybit — значит все данные с Bybit»): основной источник свечей —
Bybit (бессрочные контракты USDT, тот же рынок, где исполняются заявки и стоят стопы), Coinbase — тихий аварийный
запасной: монеты нет на Bybit или Bybit не ответил — свечи с Coinbase, счётчик в price_source.json, без тревог.
PRICE_SOURCE=bybit (по умолчанию) | coinbase. Раз в PRICE_COMPARE_S по каждой монете — сверка закрытий двух
источников (в б.п.), итог в price_source.json: так видно и переход, и расхождение спот/фьючерс.
"""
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


BYBIT_URL = "https://api.bybit.com/v5/market"      # публичные данные боевого рынка (демо-счёт торгует по тем же ценам)
BYBIT_INT = {60: "1", 300: "5", 900: "15", 3600: "60", 86400: "D"}
BYBIT_LIMIT = 1000
BYBIT_PACE = _Pace(float(os.getenv("BYBIT_PRICE_RPS", "20")))   # лимит Bybit — 600 запросов за 5 с с адреса
SYMBOLS_TTL = 6 * 3600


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


class NoSymbol(Exception):
    """Монеты нет на бирже-источнике: не сбой, запасной источник подхватит молча."""


_SYMS: dict = {"t": 0.0, "set": set()}
_SYMS_LOCK = threading.Lock()


class BybitMarket:
    """Свечи Bybit (category=linear). Монета → символ через bybit_mirror.candidates (1000PEPEUSDT и т.п.), цена
    делится на множитель символа, чтобы уровни совпадали с ценой одной монеты."""

    def __init__(self, session: requests.Session | None = None):
        self.s = session or requests.Session()

    def _get(self, path: str, params: dict) -> dict:
        for attempt in range(RETRY_429 + 1):
            BYBIT_PACE.wait()
            r = self.s.get(f"{BYBIT_URL}/{path}", params=params, timeout=TIMEOUT_S)
            if getattr(r, "status_code", 200) not in (429, 403) or attempt == RETRY_429:
                break
            time.sleep(0.5 * (attempt + 1))
        r.raise_for_status()
        j = r.json()
        if j.get("retCode", 0) != 0:
            raise RuntimeError(f"Bybit {path}: {j.get('retCode')} {j.get('retMsg')}")
        return j.get("result") or {}

    def symbols(self) -> set:
        with _SYMS_LOCK:
            if _SYMS["set"] and time.time() - _SYMS["t"] < SYMBOLS_TTL:
                return _SYMS["set"]
        got, cursor = set(), ""
        for _ in range(10):
            p = {"category": "linear", "limit": 1000}
            if cursor:
                p["cursor"] = cursor
            res = self._get("instruments-info", p)
            got |= {i["symbol"] for i in res.get("list", []) if i.get("status", "Trading") == "Trading"}
            cursor = res.get("nextPageCursor") or ""
            if not cursor:
                break
        with _SYMS_LOCK:
            _SYMS.update(t=time.time(), set=got)
        return got

    def resolve(self, coin: str) -> tuple[str, float]:
        from .bybit_mirror import candidates
        have = self.symbols()
        for sym, mult in candidates(coin):
            if sym in have:
                return sym, mult
        raise NoSymbol(coin)

    def candles(self, coin: str, seconds: int, start: int, end: int) -> list[Bar]:
        """Свечи [start, end) по возрастанию времени (Bybit отдаёт новые первыми, до 1000 за запрос)."""
        sym, mult = self.resolve(coin)
        out: dict[int, Bar] = {}
        step = seconds * BYBIT_LIMIT
        a = start
        while a < end:
            b = min(a + step, end)
            res = self._get("kline", {"category": "linear", "symbol": sym, "interval": BYBIT_INT[seconds],
                                      "start": a * 1000, "end": (b - 1) * 1000, "limit": BYBIT_LIMIT})
            for c in res.get("list", []):
                t = int(c[0]) // 1000
                if start <= t < end:
                    out[t] = Bar(t, float(c[1]) / mult, float(c[2]) / mult, float(c[3]) / mult, float(c[4]) / mult)
            a = b
        return [out[k] for k in sorted(out)]

    def closed_minutes(self, coin: str, since: int, now: int | None = None) -> list[Bar]:
        now = int(now or time.time())
        cur = now - now % 60
        if cur <= since + 60:
            return []
        return [b for b in self.candles(coin, 60, since + 60, cur) if since < b.t < cur]


COMPARE_S = float(os.getenv("PRICE_COMPARE_S", "300"))
STATS: dict = {"primary": 0, "backup": 0, "no_symbol": [], "errors": 0, "last_error": "", "compare": {}}
_STATS_LOCK = threading.Lock()
_LAST_CMP: dict = {}


def source() -> str:
    return "coinbase" if os.getenv("PRICE_SOURCE", "bybit").lower() == "coinbase" else "bybit"


class SourceMarket:
    """Основной источник + тихий запасной (тот же интерфейс, что у CoinbaseMarket)."""

    def __init__(self, primary=None, backup=None, clock=time.time):
        if primary is None:
            primary, backup = ((CoinbaseMarket(), BybitMarket()) if source() == "coinbase"
                               else (BybitMarket(), CoinbaseMarket()))
        self.primary, self.backup, self.clock = primary, backup, clock

    def candles(self, coin: str, seconds: int, start: int, end: int) -> list[Bar]:
        try:
            bars = self.primary.candles(coin, seconds, start, end)
        except Exception as e:  # noqa: BLE001 — запасной источник подхватывает молча, счётчик для надзора
            if self.backup is None:
                raise
            with _STATS_LOCK:
                STATS["backup"] += 1
                if isinstance(e, NoSymbol):
                    if coin not in STATS["no_symbol"]:
                        STATS["no_symbol"].append(coin)
                else:
                    STATS["errors"] += 1
                    STATS["last_error"] = f"{coin}: {type(e).__name__} {str(e)[:120]}"
            return self.backup.candles(coin, seconds, start, end)
        with _STATS_LOCK:
            STATS["primary"] += 1
        if seconds == 60 and bars and self.backup is not None:
            self._compare(coin, bars)
        return bars

    def _compare(self, coin: str, bars: list[Bar]) -> None:
        now = self.clock()
        if now - _LAST_CMP.get(coin, 0) < COMPARE_S:
            return
        _LAST_CMP[coin] = now
        try:
            other = {b.t: b.close for b in self.backup.candles(coin, 60, bars[0].t, bars[-1].t + 60)}
        except Exception:  # noqa: BLE001 — сверка не мешает ценам
            return
        diffs = [abs(b.close / other[b.t] - 1) * 1e4 for b in bars if other.get(b.t)]
        with _STATS_LOCK:
            c = STATS["compare"].setdefault(coin, {"n": 0, "sum_bp": 0.0, "max_bp": 0.0, "miss": 0})
            c["n"] += len(diffs)
            c["sum_bp"] = round(c["sum_bp"] + sum(diffs), 2)
            c["max_bp"] = round(max([c["max_bp"]] + diffs), 2)
            c["miss"] += len(bars) - len(diffs)

    def closed_minutes(self, coin: str, since: int, now: int | None = None) -> list[Bar]:
        now = int(now or time.time())
        cur = now - now % 60
        if cur <= since + 60:
            return []
        return [b for b in self.candles(coin, 60, since + 60, cur) if since < b.t < cur]


def make_market() -> SourceMarket:
    return SourceMarket()


def write_stats(state_dir) -> None:
    """Итог источника цен для надзора и отчётов: доля запасного, монеты без Bybit, расхождение в б.п."""
    import json
    from pathlib import Path
    with _STATS_LOCK:
        cmp_ = {c: {"n": v["n"], "avg_bp": round(v["sum_bp"] / v["n"], 2) if v["n"] else None,
                    "max_bp": v["max_bp"], "miss": v["miss"]} for c, v in STATS["compare"].items()}
        out = {k: v for k, v in STATS.items() if k != "compare"} | {"source": source(), "compare": cmp_,
                                                                      "t": int(time.time())}
    p = Path(state_dir) / "price_source.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    tmp.replace(p)


_tls = threading.local()


def _thread_market() -> "SourceMarket":
    m = getattr(_tls, "mkt", None)
    if m is None:
        m = _tls.mkt = make_market()
    return m


def closed_minutes_many(coins: list[str], last: dict, workers: int | None = None,
                        fetch=None, now: int | None = None, deadline: float | None = None) -> dict:
    """03.12 (журнал 00:12–00:55: «цикл 71–102 с — цены 55–99 с»): ~50 монет опрашивались по очереди, и свеча
    доходила до мозга через 1–1,5 мин. Теперь параллельно пулом из 4 потоков (сеть, а не процессор; 4 — с запасом к лимиту Coinbase 10 запросов/с): {монета: свечи
    или исключение}. Порядок обработки задаёт вызывающий — как раньше. PRICE_WORKERS=1 — по очереди."""
    workers = int(workers or os.getenv("PRICE_WORKERS", "4"))
    now = int(now or time.time())
    if fetch is None:
        got = _with_ws(coins, last, workers, now, deadline)
        _bybit_shadow(coins, got)
        return got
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


def _bybit_shadow(coins: list[str], got: dict, ws=None, clock=None) -> None:
    """03.12 (решение 10:00 UTC: основной источник цен — Bybit): поток Bybit в тени сверяет свои закрытые минуты
    с теми, по которым сейчас торгуем. Ошибка тени торговлю не трогает."""
    try:
        from . import ws_bybit
        ws = ws or ws_bybit.get(coins)
        if ws is None:
            return
        t = (clock or time.time)()
        for c, bars in got.items():
            if isinstance(bars, list) and bars:
                ws.compare(c, bars, t)
    except Exception as e:  # noqa: BLE001
        print(f"ws bybit shadow: {type(e).__name__}: {e}", flush=True)


def _with_ws(coins: list[str], last: dict, workers: int, now: int, deadline: float | None,
             ws=None, rest=None, clock=None) -> dict:
    """03.12: WebSocket — основной путь, REST — запасной (ws_prices.py). shadow: всё по REST + сверка с потоком."""
    from . import ws_prices
    clock = clock or time.time
    if ws is None:
        ws = ws_prices.get(coins) if source() == "coinbase" else None   # поток Coinbase — только при ценах Coinbase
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
