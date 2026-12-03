"""Цены по WebSocket Bybit (03.12, решение координатора 10:00 UTC: основной источник цен крипты — Bybit,
Coinbase — запасной; исполнение и стопы на Bybit, у Coinbase нет части монет и лимит 10 запросов/с).

Как. Один фоновый поток держит wss://stream.bybit.com/v5/public/linear (публичный, без ключей), подписан на
kline.1.<символ> по всем монетам. Bybit сам шлёт закрытую минуту с confirm=true — свечу собирать из сделок не нужно,
она та же, что отдаёт REST /v5/market/kline. Пинг {"op":"ping"} каждые 20 с (без него биржа рвёт связь).

Символы: SOLUSDT, 1000PEPEUSDT и т. п. — множитель цены делим (как в bybit_mirror.candidates). Список инструментов —
публичный /v5/market/instruments-info при подключении.

Режим WS_BYBIT:
  shadow (по умолчанию) — торговля по прежним свечам; поток копит свои и сверяет: покрытие минут, задержка прихода
                          закрытой минуты (с от конца минуты), расхождение close с текущим источником (Coinbase спот
                          против бессрочного Bybit — ждём ~0,01–0,1%, не ноль). Сводка — speed.json → пульс → ws_bybit.
  off                   — поток не запускается.
Переключение основного источника — карточкой Станиславу после суток сверки (не здесь).
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import Counter

URL = os.getenv("WS_BYBIT_URL", "wss://stream.bybit.com/v5/public/linear")
REST = os.getenv("BYBIT_PUBLIC_URL", "https://api.bybit.com")
KEEP_MIN = 30
CHUNK = 10                                  # тем в одной заявке на подписку


def mode() -> str:
    m = os.getenv("WS_BYBIT", "shadow").lower()
    return m if m in ("shadow", "off") else "shadow"


def resolve(coins: list[str], listed: set[str]) -> dict[str, tuple[str, float]]:
    """монета → (символ Bybit, множитель цены) по списку торгуемых инструментов."""
    from .bybit_mirror import candidates
    out = {}
    for c in coins:
        for sym, mult in candidates(c):
            if sym in listed:
                out[c.upper()] = (sym, mult)
                break
    return out


def _listed() -> set[str]:
    import requests
    out, cursor = set(), ""
    for _ in range(10):
        p = {"category": "linear", "limit": 1000}
        if cursor:
            p["cursor"] = cursor
        r = requests.get(f"{REST}/v5/market/instruments-info", params=p, timeout=10)
        res = (r.json() or {}).get("result") or {}
        for s in res.get("list", []):
            if s.get("quoteCoin") == "USDT" and s.get("status", "Trading") == "Trading":
                out.add(s["symbol"])
        cursor = res.get("nextPageCursor") or ""
        if not cursor:
            break
    return out


def _q(xs: list, p: float):
    return sorted(xs)[min(len(xs) - 1, int(len(xs) * p))] if xs else None


class BybitWsBars:
    def __init__(self, coins: list[str], url: str = URL, start: bool = True, symbols: dict | None = None):
        self.coins = sorted({c.upper() for c in coins})
        self.url = url
        self.lock = threading.Lock()
        self.symbols: dict[str, tuple[str, float]] = dict(symbols or {})
        self.by_sym: dict[str, tuple[str, float]] = {s: (c, m) for c, (s, m) in self.symbols.items()}
        self.bars: dict[str, dict[int, list[float]]] = {}       # монета → {минута: [o, h, l, c]} только confirm
        self.up_since: float | None = None
        self.last_msg = 0.0
        self.reconnects = 0
        self.lag: list[float] = []                               # с от конца минуты до прихода confirm
        self.cmp: Counter = Counter()                            # ok (≤0,1%) / far / missing
        self.close_d: list[float] = []                           # |close ws − close REST| / close REST
        self.diffs: list = []
        self.errors: Counter = Counter()
        self.stop = threading.Event()
        self.ws = None
        if start:
            threading.Thread(target=self._run, name="ws-bybit", daemon=True).start()

    # --- поток -----------------------------------------------------------------------------------------
    def _run(self) -> None:
        try:
            import websocket
        except ImportError:
            print("ws bybit: нет библиотеки websocket-client", flush=True)
            return
        delay = 1.0
        while not self.stop.is_set():
            try:
                if not self.symbols:
                    self.set_symbols(resolve(self.coins, _listed()))
                self.ws = websocket.WebSocketApp(self.url, on_open=self._on_open, on_message=self._on_message,
                                                 on_error=lambda _w, e: self._err(e),
                                                 on_close=lambda *_: self._down())
                self.ws.run_forever()
            except Exception as e:  # noqa: BLE001
                self._err(e)
            self._down()
            self.reconnects += 1
            self.stop.wait(delay)
            delay = 1.0 if self.last_msg and time.time() - self.last_msg < 120 else min(delay * 2, 30.0)

    def _err(self, e) -> None:
        with self.lock:
            self.errors[type(e).__name__] += 1
        print(f"ws bybit: {type(e).__name__}: {e}", flush=True)

    def set_symbols(self, symbols: dict) -> None:
        with self.lock:
            self.symbols = dict(symbols)
            self.by_sym = {s: (c, m) for c, (s, m) in self.symbols.items()}

    def _on_open(self, ws) -> None:
        topics = [f"kline.1.{s}" for s, _ in sorted(self.symbols.values())]
        for i in range(0, len(topics), CHUNK):
            ws.send(json.dumps({"op": "subscribe", "args": topics[i:i + CHUNK]}))

        def ping():                                              # Bybit ждёт текстовый {"op":"ping"} раз в 20 с
            while self.ws is ws and not self.stop.wait(20):
                try:
                    ws.send(json.dumps({"op": "ping"}))
                except Exception:  # noqa: BLE001
                    return
        threading.Thread(target=ping, name="ws-bybit-ping", daemon=True).start()

    def _down(self) -> None:
        with self.lock:
            self.up_since = None

    def _on_message(self, _ws, raw: str) -> None:
        self.feed(raw, time.time())

    # --- разбор (отдельно от сети — для тестов) ---------------------------------------------------------
    def feed(self, raw: str, now: float) -> None:
        try:
            m = json.loads(raw)
        except ValueError:
            return
        with self.lock:
            self.last_msg = now
            if self.up_since is None and (m.get("op") == "subscribe" and m.get("success") or "topic" in m):
                self.up_since = now
            topic = str(m.get("topic") or "")
            if not topic.startswith("kline.1."):
                return
            hit = self.by_sym.get(topic[8:])
            if hit is None:
                return
            coin, mult = hit
            for k in m.get("data") or []:
                if not k.get("confirm"):
                    continue
                try:
                    t = int(k["start"]) // 1000
                    bar = [float(k[f]) / mult for f in ("open", "high", "low", "close")]
                except (KeyError, ValueError, TypeError):
                    continue
                b = self.bars.setdefault(coin, {})
                if t not in b:
                    self.lag.append(round(now - (t + 60), 2))
                    del self.lag[:-500]
                b[t] = bar
                if len(b) > KEEP_MIN + 5:
                    for x in sorted(b)[:-KEEP_MIN]:
                        del b[x]

    # --- выдача ---------------------------------------------------------------------------------------------
    def closed(self, coin: str, since: int, now: float):
        """Закрытые минуты после since из потока или None, если хоть одной минуты нет (тогда — REST).
        Bybit шлёт закрытую минуту по каждому контракту, и пустых минут у него нет, поэтому пропуск — это сбой связи."""
        from .market import Bar
        cur = int(now) - int(now) % 60
        if cur <= since + 60:
            return []
        with self.lock:
            b = self.bars.get(coin.upper())
            if not b or self.up_since is None or now - self.last_msg > 30:
                return None
            want = range(since + 60, cur, 60)
            if any(m not in b for m in want):
                return None
            return [Bar(m, *b[m]) for m in want]

    # --- сверка -----------------------------------------------------------------------------------------
    def compare(self, coin: str, rest_bars: list, now: float) -> None:
        """Тень: свечи текущего источника против закрытых минут Bybit. Сверяем только минуты, когда связь была."""
        c = coin.upper()
        with self.lock:
            if c not in self.symbols:
                self.cmp["nosym"] += 1
                return
            b = self.bars.get(c, {})
            for r in rest_bars:
                if self.up_since is None or self.up_since > r.t:
                    continue
                w = b.get(r.t)
                if w is None:
                    self.cmp["missing"] += 1
                    continue
                d = abs(w[3] - r.close) / r.close if r.close else 0.0
                self.close_d.append(d)
                del self.close_d[:-2000]
                far = d > 0.001
                self.cmp["far" if far else "ok"] += 1
                if far:
                    self.diffs.append([c, r.t, round(d, 5), r.close, round(w[3], 8)])
                    del self.diffs[:-10]

    def stats(self, now: float | None = None) -> dict:
        now = now or time.time()
        with self.lock:
            n = self.cmp["ok"] + self.cmp["far"] + self.cmp["missing"]
            return {"mode": mode(), "up": self.up_since is not None,
                    "up_s": round(now - self.up_since) if self.up_since else 0,
                    "quiet_s": round(now - self.last_msg) if self.last_msg else None,
                    "reconnects": self.reconnects, "coins": len(self.coins), "symbols": len(self.symbols),
                    "no_symbol": sorted(set(self.coins) - set(self.symbols))[:20],
                    "cmp": dict(self.cmp), "cover": round(1 - self.cmp["missing"] / n, 4) if n else None,
                    "lag_med": _q(self.lag, 0.5), "lag_p95": _q(self.lag, 0.95),
                    "close_d_med": _q(self.close_d, 0.5), "close_d_p95": _q(self.close_d, 0.95),
                    "errors": dict(self.errors), "last_diffs": list(self.diffs[-5:])}


_WS: BybitWsBars | None = None
_WS_LOCK = threading.Lock()


def get(coins: list[str]) -> BybitWsBars | None:
    global _WS
    if mode() == "off" or os.getenv("PYTEST_CURRENT_TEST"):
        return None
    with _WS_LOCK:
        want = sorted({c.upper() for c in coins})
        if _WS is None:
            _WS = BybitWsBars(want)
        elif not set(want) <= set(_WS.coins):
            _WS.coins = sorted(set(_WS.coins) | set(want))
            _WS.symbols = {}                                     # поток переразрешит символы и переподпишется
            if _WS.ws is not None:
                try:
                    _WS.ws.close()
                except Exception:  # noqa: BLE001
                    pass
        return _WS


def stats() -> dict | None:
    return _WS.stats() if _WS is not None else None
