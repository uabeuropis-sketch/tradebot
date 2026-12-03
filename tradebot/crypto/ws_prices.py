"""Цены по WebSocket Coinbase (03.12, план дня: «WebSocket цен, опрос — запасной путь»).

Почему. После параллельного опроса (#197) медиана прохода цен 1–2 с, но хвост 27–83 с: один подвисший
запрос REST держит проход, и стоп/свеча доходят до мозга поздно. Поток сделок по WebSocket не зависит от REST.

Как. Один фоновый поток держит соединение с wss://advanced-trade-ws.coinbase.com (публичный, без ключей),
подписан на market_trades по всем монетам и на heartbeats (без них биржа рвёт соединение через 60–90 с тишины).
Из сделок собираем минутные свечи OHLC — так же, как их строит сама Coinbase (пустых минут нет и там, и тут).

Минута считается «покрытой», только если соединение было живым всю минуту и после её конца прошло WS_GRACE
секунд (поздние сделки). Непокрытые минуты и монеты, по которым поток молчит, берёт REST — как раньше.

Режимы WS_PRICES:
  shadow (по умолчанию) — свечи берёт REST, WebSocket собирает свои и сверяет с REST: совпало / расхождение /
                          нет в WS. Сводка — в speed.json → пульс. Включать «on» только после чистой сверки.
  on                    — покрытые минуты берём из WebSocket, остальное REST.
  off                   — поток не запускается.
"""
from __future__ import annotations

import json
import os
import threading
import time
from calendar import timegm
from collections import Counter

URL = os.getenv("WS_URL", "wss://advanced-trade-ws.coinbase.com")
GRACE = float(os.getenv("WS_GRACE", "2"))
KEEP_MIN = 30                       # минут свечей в памяти на монету


def mode() -> str:
    m = os.getenv("WS_PRICES", "shadow").lower()
    return m if m in ("on", "shadow", "off") else "shadow"


def parse_time(s: str) -> float:
    """RFC 3339 с любой долей секунды («…T20:42:27.265Z», «…27.123456789Z», «…27Z», «+00:00»)."""
    s = s.strip().replace("Z", "+00:00")
    main, _, tz = s.partition("+")
    if "-" in main[10:]:                                   # отрицательный сдвиг пояса (биржа шлёт UTC, но на всякий)
        main, tz = main[:main.rindex("-")], "-" + main[main.rindex("-") + 1:]
    frac = 0.0
    if "." in main:
        main, f = main.split(".", 1)
        frac = float("0." + "".join(ch for ch in f if ch.isdigit()) or "0")
    t = timegm(time.strptime(main, "%Y-%m-%dT%H:%M:%S")) + frac
    if tz and tz not in ("00:00",):
        sign = -1 if tz.startswith("-") else 1
        hh, mm = tz.lstrip("-").split(":")
        t -= sign * (int(hh) * 3600 + int(mm) * 60)
    return t


class WsBars:
    def __init__(self, coins: list[str], url: str = URL, start: bool = True):
        self.coins = sorted({c.upper() for c in coins})
        self.url = url
        self.lock = threading.Lock()
        self.bars: dict[str, dict[int, list[float]]] = {}       # монета → {минута: [o, h, l, c]}
        self.up_since: float | None = None                      # соединение живо с этого момента (подписка подтверждена)
        self.last_msg = 0.0
        self.reconnects = 0
        self.seq: int | None = None
        self.cmp: Counter = Counter()                            # сверка с REST: ok / diff / missing / extra
        self.cmp_max = 0.0                                       # худшее относительное расхождение close
        self.used: Counter = Counter()                           # режим on: ws / rest
        self.other: Counter = Counter()                          # сделки не той котировки (например -USDC)
        self.fields: Counter = Counter()                         # какие поля расходятся: o h l c
        self.age: dict = {"ok": [], "diff": []}                  # возраст свечи при сверке, с
        self.diffs: list = []                                    # последние 10 расхождений целиком
        self.stop = threading.Event()
        self.ws = None
        if start:
            threading.Thread(target=self._run, name="ws-prices", daemon=True).start()

    # --- поток -----------------------------------------------------------------------------------------
    def _run(self) -> None:
        try:
            import websocket                                     # websocket-client
        except ImportError:
            print("ws prices: нет библиотеки websocket-client — работаем по REST", flush=True)
            return
        delay = 1.0
        while not self.stop.is_set():
            try:
                self.ws = websocket.WebSocketApp(self.url, on_open=self._on_open, on_message=self._on_message,
                                                 on_error=lambda _w, e: print(f"ws prices error: {e}", flush=True),
                                                 on_close=lambda *_: self._down())
                self.ws.run_forever(ping_interval=20, ping_timeout=10)
            except Exception as e:  # noqa: BLE001
                print(f"ws prices: {type(e).__name__}: {e}", flush=True)
            self._down()
            self.reconnects += 1
            self.stop.wait(delay)
            delay = min(delay * 2, 30.0)
            if self.last_msg and time.time() - self.last_msg < 120:
                delay = 1.0

    def _on_open(self, ws) -> None:
        ws.send(json.dumps({"type": "subscribe", "channel": "heartbeats"}))
        ws.send(json.dumps({"type": "subscribe", "channel": "market_trades",
                            "product_ids": [f"{c}-USD" for c in self.coins]}))

    def _down(self) -> None:
        with self.lock:
            self.up_since = None
            self.seq = None

    def _on_message(self, _ws, raw: str) -> None:
        self.feed(raw, time.time())

    # --- разбор (отдельно от сети — для тестов) ---------------------------------------------------------
    def feed(self, raw: str, now: float) -> None:
        try:
            m = json.loads(raw)
        except ValueError:
            return
        ch = m.get("channel")
        with self.lock:
            self.last_msg = now
            seq = m.get("sequence_num")
            if isinstance(seq, int):
                if self.seq is not None and seq != self.seq + 1:
                    self.up_since = None                         # пропуск сообщений — покрытие начинаем заново
                self.seq = seq
            if ch == "subscriptions" or (ch in ("heartbeats", "market_trades") and self.up_since is None):
                if self.up_since is None:
                    self.up_since = now
            if ch != "market_trades":
                return
            for ev in m.get("events") or []:
                for tr in ev.get("trades") or []:
                    try:
                        pid = str(tr["product_id"]).upper()
                        coin, _, quote = pid.partition("-")
                        px = float(tr["price"])
                        t = parse_time(tr["time"])
                        tid = str(tr.get("trade_id", ""))
                    except (KeyError, ValueError, TypeError):
                        continue
                    if quote != "USD":                           # 03.12 (сверка 08:15): сделки USDC-книги в свечах -USD
                        self.other[pid] += 1                     # REST не учитывает — их хаи/лои давали расхождения
                        continue
                    # порядок внутри одной метки времени — по номеру сделки, как у биржи (сверка 08:15: открытие и
                    # закрытие расходились на сделках с одинаковым временем)
                    key = (t, int(tid) if tid.isdigit() else 0)
                    mnt = int(t) - int(t) % 60
                    b = self.bars.setdefault(coin, {})
                    cur = b.get(mnt)
                    if cur is None:
                        b[mnt] = [px, px, px, px, key, key]      # o h l c, первая и последняя сделка (время, номер)
                    else:
                        if key < cur[4]:
                            cur[0], cur[4] = px, key
                        if key >= cur[5]:
                            cur[3], cur[5] = px, key
                        cur[1] = max(cur[1], px)
                        cur[2] = min(cur[2], px)
                    if len(b) > KEEP_MIN + 5:
                        for k in sorted(b)[:-KEEP_MIN]:
                            del b[k]

    # --- выдача -----------------------------------------------------------------------------------------
    def covered(self, mnt: int, now: float) -> bool:
        """Соединение было живым всю минуту и после её конца прошла пауза на поздние сделки."""
        up = self.up_since
        return up is not None and up <= mnt and now >= mnt + 60 + GRACE and now - self.last_msg < 10

    def closed(self, coin: str, since: int, now: float):
        """Закрытые минуты после since из потока или None, если хоть одна минута не покрыта."""
        from .market import Bar
        cur = int(now) - int(now) % 60
        if cur <= since + 60:
            return []
        with self.lock:
            for mnt in range(since + 60, cur, 60):
                if not self.covered(mnt, now):
                    return None
            b = self.bars.get(coin.upper(), {})
            return [Bar(mnt, *b[mnt][:4]) for mnt in sorted(b) if since < mnt < cur]

    def compare(self, coin: str, rest_bars: list, now: float) -> None:
        """Режим shadow: сверка свечей REST со свечами потока по покрытым минутам."""
        with self.lock:
            b = self.bars.get(coin.upper(), {})
            for r in rest_bars:
                if not self.covered(r.t, now):
                    continue
                w = b.get(r.t)
                if w is None:
                    self.cmp["missing"] += 1
                    continue
                ds = [abs(w[i] - x) / x if x else 0.0 for i, x in enumerate((r.open, r.high, r.low, r.close))]
                d = max(ds)
                self.cmp_max = max(self.cmp_max, d)
                ok = d < 1e-6
                self.cmp["ok" if ok else "diff"] += 1
                age = now - (r.t + 60)                           # сколько секунд прошло от конца минуты до сверки
                self.age["ok" if ok else "diff"].append(round(age, 1))
                if not ok:
                    for name, x in zip("ohlc", ds):
                        if x >= 1e-6:
                            self.fields[name] += 1
                    self.diffs.append([coin, r.t, round(age, 1), [round(v, 6) for v in ds],
                                       [r.open, r.high, r.low, r.close], [round(v, 8) for v in w[:4]]])
                    del self.diffs[:-10]
                for k in self.age:
                    del self.age[k][:-200]

    def stats(self, now: float | None = None) -> dict:
        now = now or time.time()
        with self.lock:
            n = sum(self.cmp.values())
            return {"mode": mode(), "up": self.up_since is not None,
                    "up_s": round(now - self.up_since) if self.up_since else 0,
                    "quiet_s": round(now - self.last_msg) if self.last_msg else None,
                    "reconnects": self.reconnects, "coins": len(self.coins),
                    "cmp": dict(self.cmp), "match": round(self.cmp["ok"] / n, 4) if n else None,
                    "max_diff": round(self.cmp_max, 6), "used": dict(self.used), "fields": dict(self.fields),
                    "other": dict(self.other.most_common(5)),
                    "age_ok_med": _med(self.age["ok"]), "age_diff_med": _med(self.age["diff"]),
                    "last_diffs": list(self.diffs[-5:])}


def _med(xs: list):
    return sorted(xs)[len(xs) // 2] if xs else None


_WS: WsBars | None = None
_WS_LOCK = threading.Lock()


def get(coins: list[str]) -> WsBars | None:
    """Один поток на процесс; новые монеты — переподписка (пересоздание соединения)."""
    global _WS
    if mode() == "off" or os.getenv("PYTEST_CURRENT_TEST"):
        return None
    with _WS_LOCK:
        want = sorted({c.upper() for c in coins})
        if _WS is None:
            _WS = WsBars(want)
        elif not set(want) <= set(_WS.coins):
            _WS.coins = sorted(set(_WS.coins) | set(want))
            if _WS.ws is not None:
                try:
                    _WS.ws.close()                               # поток переподключится и подпишется на всё
                except Exception:  # noqa: BLE001
                    pass
        return _WS


def stats() -> dict | None:
    return _WS.stats() if _WS is not None else None
