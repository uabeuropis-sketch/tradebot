"""Счёт биржи для крипты: ДЕМО-счёт фьючерсов Bybit (03.12.2026, решение Станислава: его аккаунт Bybit, режим Demo Trading).

Каждая сделка основного счёта повторяется на демо Bybit (виртуальные USDT, настоящие цены Bybit), подсчёт свой.
Ключи BYBIT_DEMO_API_KEY / BYBIT_DEMO_SECRET (`tradebot-key bybit`), созданные ВНУТРИ режима Demo Trading.

Правила:
* Только демо: адрес api-demo.bybit.com зашит, живого адреса в модуле нет. Ключ от живого счёта демо-адрес не примет.
* Бессрочные контракты USDT (category=linear), режим хеджа (mode=3): лонг — positionIdx 1, шорт — 2; закрытие — reduceOnly.
* Объём к шагу биржи (qtyStep), остаток меньше минимума копится и уходит со следующей сделкой — как у Binance.
* Стоп у биржи: стоп-лосс самой позиции (/v5/position/trading-stop, tpslMode=Full, по цене маркировки) на самом
  дальнем стопе ботов по монете и стороне. Сверка раз в минуту по позициям биржи: нет стопа или уровень ушёл
  больше 0,2% — ставим заново (новый стоп позиции заменяет старый). Позиция без нашего уровня и без стопа — «БЕЗ СТОПА».
* Запросы с адресов США Bybit отклоняет (403) — сервер должен стоять вне США (Франкфурт).
* Масштаб (03.12, решение Станислава «вариант 1»: весь депозит демо в работе): объём входа = объём основного ×
  (капитал демо Bybit / капитал основного счёта), пересчёт раз в 10 минут, пределы 0,1–20. BYBIT_SCALE=auto (по
  умолчанию) или число. Закрытие — ТА ЖЕ ДОЛЯ позиции на бирже, что закрыл основной (закрыл целиком — закрываем всю
  позицию биржи), поэтому смена масштаба между входом и выходом не оставляет хвостов. Сравнение с основным — в %.
* Сверка позиций (03.12, Станислав: «почему на Bybit только 2 позиции?»): зеркало повторяло только сделки после
  подключения, а позиции основного, открытые раньше, на бирже не появлялись. Раз в минуту позиция биржи по каждой
  монете и стороне сравнивается с позицией всех ботов основного × масштаб: нет или меньше половины — докупаем,
  больше полутора — урезаем, на бирже есть, а у основного нет — закрываем. Отклонение должно продержаться две сверки
  подряд, и 3 минуты после нашей сделки по символу не трогаем (не гоняться за своими же заявками). BYBIT_SYNC=off.
* Ошибки не мешают торговле: отдельный поток, итог — в mirror_bybit.json, каждая заявка — в mirror_bybit_orders.csv.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import queue
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

from .mirror import STOP_MOVE, AutoScale, _decimals, client_id, close_fraction, legs, scale_from_env

PX_KEEP = 3000


NEED_AGREEMENT = "110126"     # Bybit: «You must sign the required agreement before trading this contract»


def _base_cid(cid: str) -> str:
    """Номер заявки без хвостов перевыставления и добора по рынку (-r1, -mkt)."""
    for tail in ("-mkt",):
        if cid.endswith(tail):
            cid = cid[: -len(tail)]
    if len(cid) > 3 and cid[-3:-1] == "-r" and cid[-1].isdigit():
        cid = cid[:-3]
    return cid[:30]                                     # биржевые хвосты режут номер до 30–32 знаков


def shortfall(side: str, paper_px: float, exec_px: float, qty: float) -> float:
    """Недостача исполнения в $ (implementation shortfall, как у фондов): плюс — биржа исполнила хуже бумаги.
    Покупка дороже бумаги — потеря, продажа дешевле — потеря."""
    sgn = 1.0 if side.lower().startswith("b") else -1.0
    return sgn * (exec_px - paper_px) * qty

DEMO_URL = "https://api-demo.bybit.com"
RECV = "10000"
# Золотое правило на бирже (03.12): позиция без стопа ботов (сетка) всё равно получает аварийный стоп у биржи
FALLBACK_STOP = float(os.environ.get("BYBIT_FALLBACK_STOP_PCT", "15")) / 100


def candidates(coin: str) -> list[tuple[str, float]]:
    """Символы Bybit для монеты: SOLUSDT, 1000PEPEUSDT, SHIB1000USDT, 10000…USDT (множитель цены и объёма)."""
    c = coin.upper().split("-")[0]
    return [(f"{c}USDT", 1.0), (f"1000{c}USDT", 1000.0), (f"{c}1000USDT", 1000.0), (f"10000{c}USDT", 10000.0),
            (f"1000000{c}USDT", 1_000_000.0)]


class BybitDemoMirror(AutoScale):
    title = "демо Bybit"

    def __init__(self, state_dir: Path, key: str, secret: str, scale: float = 1.0, session=None, name: str = "bybit",
                 auto: bool = False):
        import requests
        self.name = name
        self.auto = auto
        self.sd = Path(state_dir)
        self.key, self.secret, self.scale = key, secret, scale
        self.http = session or requests.Session()
        self.base = None
        self.q: queue.Queue = queue.Queue(maxsize=2000)
        self.rules: dict[str, dict] = {}
        self.agreement: set[str] = set()          # символы, где биржа требует подписать соглашение (110126)
        self.rest: dict[tuple, float] = {}
        self.targets: dict | None = None     # (монета, сторона) -> (позиция всех ботов основного, цена); None — ещё не знаем
        self.drift: dict[tuple, int] = {}    # (символ, сторона) -> сколько сверок подряд позиция не та
        self.last_fill: dict[str, float] = {}
        self.sync = os.getenv("BYBIT_SYNC", "on").strip().lower() not in ("off", "no", "0")
        # 03.12: сделки, которые модель считает maker (сетка, тейки лесенки), — лимиткой PostOnly по лучшей цене стакана;
        # не исполнилась за BYBIT_MAKER_WAIT_S или биржа отклонила (цена ушла) — остаток по рынку. Стопы — всегда рынок.
        self.maker_mode = os.getenv("BYBIT_MAKER", "on").strip().lower() not in ("off", "no", "0")
        self.maker_wait = float(os.getenv("BYBIT_MAKER_WAIT_S", "60"))
        # 04.12 (Станислав: «комиссии съедают сетку»): по журналу Bybit 81 из 164 лимиток PostOnly биржа отклонила
        # (цена шла через наш уровень) и они сразу ушли по рынку — половина «maker» платила taker + проскальзывание.
        # Теперь отклонённую лимитку сразу (через maker_check_s) переставляем по свежему стакану, до maker_retries раз;
        # рынок — только если все попытки отклонены или лимитка не исполнилась за maker_wait.
        self.maker_retries = int(os.getenv("BYBIT_MAKER_RETRIES", "3"))
        self.maker_check_s = float(os.getenv("BYBIT_MAKER_CHECK_S", "0.3"))
        # Несрочные заявки (вход, добор, тейк, шаг сетки) — лимиткой maker даже у ботов, которые в модели входят
        # по рынку (тренд, CTA, учебный кошелёк). Срочные (стопы, защита, разворот, мозг, Центр, время) — всегда рынок.
        # Быстрые пробойные (brk/fbo) — по рынку: у них лимитка ловит худшие сделки (отбор против нас). BYBIT_MAKER_FIRST=off.
        self.maker_first = os.getenv("BYBIT_MAKER_FIRST", "on").strip().lower() not in ("off", "no", "0")
        self.taker_only = {x.strip() for x in os.getenv("BYBIT_TAKER_ONLY", "brk,fbo").split(",") if x.strip()}
        self.pending: dict[str, dict] = {}   # orderLinkId -> лимитка, ждущая исполнения
        self.stat = {"sent": 0, "errors": 0, "skipped": 0, "no_coin": 0, "last_error": "", "last_order": "",
                     "base": "", "stops": 0, "positions": 0, "stops_placed": 0, "stops_error": "",
                     "unprotected": [], "stops_t": 0, "maker_sent": 0, "maker_market": 0,
                     "maker_requote": 0, "maker_first": 0, "tca": {}}
        self.tca_t = 0.0                     # последний разбор исполнений биржи (настоящие комиссии)
        self.thread: threading.Thread | None = None

    # ---------- биржа ----------
    def _req(self, method: str, path: str, params: dict | None = None):
        ts = str(int(time.time() * 1000))
        if method == "GET":
            payload = urlencode(params or {})
            url = f"{DEMO_URL}{path}" + (f"?{payload}" if payload else "")
            body = None
        else:
            payload = json.dumps(params or {}, separators=(",", ":"))
            url, body = f"{DEMO_URL}{path}", payload
        sig = hmac.new(self.secret.encode(), (ts + self.key + RECV + payload).encode(), hashlib.sha256).hexdigest()
        r = self.http.request(method, url, data=body, timeout=20, headers={
            "X-BAPI-API-KEY": self.key, "X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": RECV, "X-BAPI-SIGN": sig,
            "Content-Type": "application/json"})
        if r.status_code == 403:
            raise RuntimeError("Bybit закрыт для страны сервера (403) — сервер должен быть вне США")
        try:
            d = r.json()
        except ValueError:
            d = {}
        if r.status_code != 200 or d.get("retCode", 0) != 0:
            raise RuntimeError(f"{r.status_code} {d.get('retCode', '')} {str(d.get('retMsg', ''))[:120]}")
        return d.get("result") or {}

    def connect(self) -> bool:
        try:
            cursor = ""
            while True:
                p = {"category": "linear", "limit": 1000}
                if cursor:
                    p["cursor"] = cursor
                res = self._req("GET", "/v5/market/instruments-info", p)
                for s in res.get("list", []):
                    if (s.get("quoteCoin") != "USDT" or s.get("status", "Trading") != "Trading"
                            or s["symbol"] in self.agreement):
                        continue
                    lot, pf = s.get("lotSizeFilter") or {}, s.get("priceFilter") or {}
                    self.rules[s["symbol"]] = {"step": float(lot.get("qtyStep") or 0.001),
                                               "min_qty": float(lot.get("minOrderQty") or 0),
                                               "min_usd": float(lot.get("minNotionalValue") or 5),
                                               "tick": float(pf.get("tickSize") or 0)}
                cursor = res.get("nextPageCursor") or ""
                if not cursor:
                    break
            try:
                self._req("POST", "/v5/position/switch-mode", {"category": "linear", "coin": "USDT", "mode": 3})
            except RuntimeError as e:
                if "110025" not in str(e):           # «режим уже такой» — это нормально
                    raise
            self.base = DEMO_URL
            self.stat["base"] = "api-demo.bybit.com"
            return True
        except Exception as e:  # noqa: BLE001
            self.stat["last_error"] = f"нет связи: {e}"[:300]
            self.base = None
            return False

    # ---------- масштаб ----------
    def _exchange_equity(self) -> float:
        """Капитал в USDT (03.12): totalEquity единого счёта демо включает выданные Bybit BTC/ETH/USDC
        (на демо Станислава $160 904 при 50 000 USDT) — масштаб вышел ×16,7 вместо ×5,2. Торгуем USDT-контрактами,
        поэтому считаем только USDT: equity монеты (с нереализованным результатом позиций)."""
        res = self._req("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED", "coin": "USDT"})
        for acc in res.get("list", []):
            for c in acc.get("coin") or []:
                if c.get("coin") == "USDT":
                    v = float(c.get("equity") or c.get("walletBalance") or 0)
                    if v > 0:
                        return v
        return 0.0

    def _foreign_parts(self, since: float) -> tuple[float, float]:
        """05.12: отдел опционов (tradebot/options/bybit_exec.py) торгует на этом же демо-счёте теми же ключами,
        USDT-опционами. Их вклад в капитал USDT с момента since = денежный поток опционов по журналу счёта
        (премии, комиссии, расчёт) и текущая стоимость опционных позиций по mark. Ход с отправной точки — AutoScale."""
        val = 0.0
        res = self._req("GET", "/v5/position/list", {"category": "option"})
        for p in res.get("list", []) or []:
            size, mark = float(p.get("size") or 0), float(p.get("markPrice") or 0)
            val += (size if p.get("side") == "Buy" else -size) * mark
        cash, cursor = 0.0, ""
        for _ in range(20):
            q = {"accountType": "UNIFIED", "category": "option", "currency": "USDT",
                 "startTime": int(since * 1000), "limit": 50}
            if cursor:
                q["cursor"] = cursor
            res = self._req("GET", "/v5/account/transaction-log", q)
            for x in res.get("list", []) or []:
                cash += float(x.get("change") or 0)
            cursor = res.get("nextPageCursor") or ""
            if not cursor:
                break
        return cash, val

    def _pos_size(self, sym: str, pos_side: str) -> float:
        res = self._req("GET", "/v5/position/list", {"category": "linear", "symbol": sym})
        for p in res.get("list", []):
            if (p.get("side") == "Buy") == (pos_side == "LONG") and float(p.get("size") or 0) > 0:
                return float(p["size"])
        return 0.0

    def _close(self, sym: str, side: str, pos_side: str, frac: float, cid: str, maker: bool = False) -> None:
        """Закрыть ту же долю позиции биржи, что закрыл основной счёт."""
        size = self._pos_size(sym, pos_side)
        if size <= 0:
            self.stat["skipped"] += 1
            self._log(cid, sym, side, pos_side, 0, "пропуск: на бирже нет позиции этой стороны")
            return
        step = self.rules[sym]["step"]
        n = size if frac >= 0.999 else math.floor(size * frac / step + 1e-6) * step
        if n <= 0:
            self.stat["skipped"] += 1
            self._log(cid, sym, side, pos_side, size * frac, "пропуск: доля меньше шага биржи")
            return
        kind = self._send(sym, side, pos_side, n, True, cid, maker)
        self.stat["sent"] += 1
        self.stat["last_order"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {side} {pos_side} {n:g} {sym} ({cid})"
        self._log(cid, sym, side, pos_side, n, f"отправлен{kind} (закрытие {frac:.0%} позиции биржи)")

    def resolve(self, coin: str) -> tuple[str, float] | None:
        for sym, mult in candidates(coin):
            if sym in self.rules:
                return sym, mult
        return None

    def _order(self, sym: str, side: str, pos_side: str, contracts: float, price: float, cid: str,
               maker: bool = False) -> None:
        rule = self.rules[sym]
        k = (sym, side, pos_side)
        want = contracts + self.rest.get(k, 0.0)
        step = rule["step"]
        n = math.floor(want / step + 1e-6) * step
        if n <= 0 or n < rule["min_qty"] or n * price < rule["min_usd"]:
            self.rest[k] = want                         # мало для биржи — копим до следующей сделки
            self.stat["skipped"] += 1
            self._log(cid, sym, side, pos_side, want, "пропуск: меньше минимума биржи, остаток копится")
            return
        self.rest[k] = want - n
        closing = (side == "SELL") == (pos_side == "LONG")
        self.side_report("paper_px", self._remember_px, cid, price)
        try:
            kind = self._send(sym, side, pos_side, n, closing, cid, maker)
        except RuntimeError as e:
            if NEED_AGREEMENT not in str(e):
                raise
            # 05.12: контракт требует подписанного соглашения биржи (TradFi Bybit: золото, нефть, валюта, индексы —
            # «110126 You must sign the required agreement»). Корень: ошибка сверки прерывала цикл reconcile на этом
            # символе, и остальные монеты не догонялись; заявка повторялась каждую минуту. Символ снимается с зеркала
            # до перезапуска (основной на бумаге его держит), причина — в mirror_*.json → agreement.
            self.rules.pop(sym, None)
            self.agreement.add(sym)
            self.stat["agreement"] = sorted(self.agreement)
            self.stat["skipped"] += 1
            self._log(cid, sym, side, pos_side, n, "пропуск: биржа требует подписать соглашение по контракту")
            return
        self.stat["sent"] += 1
        self.stat["last_order"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {side} {pos_side} {n:g} {sym} ({cid})"
        self._log(cid, sym, side, pos_side, n, "отправлен" + kind)

    def _best(self, sym: str, side: str) -> float:
        """Лучшая цена своей стороны стакана: покупка — лучший бид, продажа — лучший аск (так лимитка встаёт maker)."""
        ob = self._req("GET", "/v5/market/orderbook", {"category": "linear", "symbol": sym, "limit": 1})
        row = (ob.get("b") if side == "BUY" else ob.get("a")) or []
        return float(row[0][0]) if row else 0.0

    def _send(self, sym: str, side: str, pos_side: str, n: float, reduce: bool, cid: str, maker: bool) -> str:
        """Одна заявка на биржу. maker — лимитка PostOnly по лучшей цене (запоминается в pending), иначе рынок."""
        step = self.rules[sym]["step"]
        body = {"category": "linear", "symbol": sym, "side": "Buy" if side == "BUY" else "Sell",
                "qty": f"{n:.{_decimals(step)}f}", "positionIdx": 1 if pos_side == "LONG" else 2,
                "reduceOnly": reduce, "orderLinkId": cid}
        if maker and self.maker_mode:
            try:
                px = self._best(sym, side)
            except Exception:  # noqa: BLE001 — нет стакана: по рынку
                px = 0.0
            tick = (self.rules[sym] or {}).get("tick") or 0
            for attempt in range(max(1, self.maker_retries)):
                if px <= 0:
                    break
                lid = cid if attempt == 0 else (cid[:32] + f"-r{attempt}")[:36]
                self._req("POST", "/v5/order/create", dict(body, orderLinkId=lid, orderType="Limit",
                                                           timeInForce="PostOnly",
                                                           price=f"{px:.{_decimals(tick) if tick else 8}f}"))
                self.stat["maker_sent"] += 1
                if attempt:
                    self.stat["maker_requote"] += 1
                if self.maker_retries > 1 and self._postonly_rejected(sym, lid):
                    try:                                 # цена прошла через уровень — встаём по свежему стакану
                        px = self._best(sym, side)
                    except Exception:  # noqa: BLE001
                        px = 0.0
                    continue
                self.pending[lid] = {"sym": sym, "side": side, "pos_side": pos_side, "qty": n, "reduce": reduce,
                                     "t": time.time()}
                return f" лимиткой maker {px:g}" + (f" (попытка {attempt + 1})" if attempt else "")
            if px > 0 and self.maker_retries > 1:
                self.stat["maker_market"] += 1
                self._req("POST", "/v5/order/create", dict(body, orderLinkId=(cid[:30] + "-mkt")[:36], orderType="Market"))
                return " по рынку: лимитки maker отклонены биржей (цена шла через уровень)"
        self._req("POST", "/v5/order/create", dict(body, orderType="Market"))
        return ""

    def _postonly_rejected(self, sym: str, lid: str) -> bool:
        """Через maker_check_s после постановки: биржа отменила PostOnly (пересёк бы цену) и ничего не исполнилось."""
        if self.maker_check_s > 0:
            time.sleep(self.maker_check_s)
        try:
            lst = self._req("GET", "/v5/order/realtime", {"category": "linear", "symbol": sym,
                                                           "orderLinkId": lid}).get("list", [])
        except Exception:  # noqa: BLE001 — не знаем: пусть решит check_pending через минуту
            return False
        if not lst:
            return False
        return lst[0].get("orderStatus", "") in ("Cancelled", "Rejected") and not float(lst[0].get("cumExecQty") or 0)

    def _px_path(self) -> Path:
        return self.sd / f"mirror_{self.name}_px.json"

    def _paper_px(self) -> dict:
        try:
            return json.loads(self._px_path().read_text())
        except (OSError, ValueError):
            return {}

    def _remember_px(self, cid: str, price: float) -> None:
        """Цена бумаги на каждую заявку (на диск: сервер перезапускается каждые 10 мин) — для недостачи исполнения."""
        if not cid or not price or price <= 0:
            return
        d = self._paper_px()
        d[_base_cid(cid)] = float(price)
        if len(d) > PX_KEEP:
            d = dict(list(d.items())[-PX_KEEP:])
        try:
            self._px_path().write_text(json.dumps(d))
        except OSError:
            pass

    def tca(self, now: float | None = None, hours: float = 24.0) -> dict:
        """Разбор исполнений биржи (TCA, как у фондов): настоящие комиссии, доля maker, ставка — за последние сутки.
        Модель на бумаге считает сетку maker всегда; здесь видно, сколько на деле ушло по рынку и во что обошлось."""
        now = time.time() if now is None else now
        start = int((now - hours * 3600) * 1000)
        fees = notional = 0.0
        n = n_maker = 0
        by: dict[str, dict] = {}
        paper = self._paper_px()
        gap_usd = gap_val = 0.0                         # 04.12: недостача исполнения против цены бумаги
        gap_by: dict[str, float] = {}
        cursor = ""
        for _ in range(10):
            q = {"category": "linear", "startTime": start, "limit": 100}
            if cursor:
                q["cursor"] = cursor
            res = self._req("GET", "/v5/execution/list", q)
            for x in res.get("list", []) or []:
                if str(x.get("execType", "Trade")) != "Trade":
                    continue
                fee, val = float(x.get("execFee") or 0), float(x.get("execValue") or 0)
                mk = str(x.get("isMaker")).lower() in ("true", "1")
                fees += fee
                notional += val
                pp = paper.get(_base_cid(str(x.get("orderLinkId") or "")))
                ex, qx = float(x.get("execPrice") or 0), float(x.get("execQty") or 0)
                if pp and ex > 0 and qx > 0:
                    g = shortfall(str(x.get("side") or ""), pp, ex, qx)
                    gap_usd += g
                    gap_val += ex * qx
                    sym = str(x.get("symbol") or "?")
                    gap_by[sym] = gap_by.get(sym, 0.0) + g
                n += 1
                n_maker += mk
                fam = (str(x.get("orderLinkId") or "").split("-")[3:4] or ["?"])[0].split(".")[0] or "?"
                b = by.setdefault(fam, {"fills": 0, "maker": 0, "fees": 0.0, "notional": 0.0})
                b["fills"] += 1
                b["maker"] += mk
                b["fees"] += fee
                b["notional"] += val
            cursor = res.get("nextPageCursor") or ""
            if not cursor:
                break
        out = {"hours": hours, "fills": n, "maker_share": round(n_maker / n, 3) if n else None,
               "fees": round(fees, 2), "notional": round(notional, 2),
               "fee_rate_bp": round(fees / notional * 1e4, 2) if notional else None,
               "by": {k: dict(v, fees=round(v["fees"], 2), notional=round(v["notional"], 2)) for k, v in by.items()},
               "shortfall_usd": round(gap_usd, 2),
               "shortfall_bp": round(gap_usd / gap_val * 1e4, 2) if gap_val else None,
               "shortfall_top": dict(sorted(((k, round(v, 2)) for k, v in gap_by.items()), key=lambda kv: -kv[1])[:5]),
               "t": int(now)}
        self.stat["tca"] = out
        return out

    def wants_maker(self, f: dict) -> bool:
        """Лимиткой maker: модель так считает (сетка, тейк лесенки) или заявка несрочная (по метке ордера)."""
        if f.get("maker"):
            return True
        if not self.maker_first:
            return False
        tag = str(f.get("_tag") or "")
        parts = tag.split(".")
        if len(parts) < 3 or parts[0] in self.taker_only:
            return False
        act, kind = parts[1], parts[2]
        if act in ("in", "add") or (act in ("out", "part") and kind in ("tp", "step")):
            self.stat["maker_first"] += 1
            return True
        return False

    def check_pending(self, now: float | None = None) -> int:
        """Лимитки maker: исполнилась — забыть; отклонена (PostOnly пересёк цену) или ждёт дольше maker_wait —
        снять и добрать остаток по рынку. Возвращает число заявок, добранных по рынку."""
        now = time.time() if now is None else now
        n_mkt = 0
        for cid, o in list(self.pending.items()):
            try:
                lst = self._req("GET", "/v5/order/realtime", {"category": "linear", "symbol": o["sym"],
                                                               "orderLinkId": cid}).get("list", [])
            except Exception:  # noqa: BLE001 — попробуем через минуту
                continue
            if not lst:
                if now - o["t"] > 600:                    # биржа уже не помнит — сверка позиций доделает
                    self.pending.pop(cid, None)
                continue
            st = lst[0].get("orderStatus", "")
            done = float(lst[0].get("cumExecQty") or 0)
            left = max(0.0, o["qty"] - done)
            if st == "Filled" or left <= 0:
                self.pending.pop(cid, None)
                continue
            live = st in ("New", "PartiallyFilled", "Untriggered", "Created")
            if live and now - o["t"] < self.maker_wait:
                continue
            if live:
                try:
                    self._req("POST", "/v5/order/cancel", {"category": "linear", "symbol": o["sym"], "orderLinkId": cid})
                except Exception:  # noqa: BLE001 — уже исполнилась между запросами: в следующий раз увидим Filled
                    continue
            self.pending.pop(cid, None)
            step = self.rules[o["sym"]]["step"]
            mcid = (cid[:30] + "-mkt")[:36]
            if o["reduce"]:
                # 05.12 (дежурство, 110017 «current position is zero»): пока лимитка закрытия ждала, позицию закрыл
                # стоп биржи или сверка — остаток закрытия не больше живой позиции, как в _close.
                try:
                    have = self._pos_size(o["sym"], o["pos_side"])
                except Exception:  # noqa: BLE001 — не знаем позицию: сверка позиций доделает
                    continue
                if have < left:
                    self.stat["skipped"] += 1
                    self._log(mcid, o["sym"], o["side"], o["pos_side"], left - have,
                              "лимитка закрытия: позицию уже закрыли (стоп биржи/сверка) — остаток не добираю")
                left = min(left, have)
            left = math.floor(left / step + 1e-6) * step
            if left <= 0:
                continue
            try:
                self._send(o["sym"], o["side"], o["pos_side"], left, o["reduce"], mcid, False)
            except RuntimeError as e:      # одна заявка не останавливает разбор остальных лимиток
                self.stat["last_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} лимитки: {e}"[:300]
                continue
            self.last_fill[o["sym"]] = now
            self.stat["maker_market"] += 1
            self._log(mcid, o["sym"], o["side"], o["pos_side"], left,
                      f"лимитка {'не исполнилась' if live else 'отклонена (' + st + ')'} — остаток по рынку")
            n_mkt += 1
        return n_mkt

    def handle(self, f: dict, tid: str) -> None:
        r = self.resolve(f["coin"])
        for i, (side, pos_side, qty) in enumerate(legs(f)):
            cid = client_id(f.get("bot", ""), tid, f["coin"], f.get("_tag", ""), i)
            if r is None:
                self.stat["skipped"] += 1
                self.stat["no_coin"] += 1
                agr = any(sym in self.agreement for sym, _ in candidates(f["coin"]))
                self._log(cid, f["coin"], side, pos_side, qty, "пропуск: " + (
                    "биржа требует подписать соглашение по контракту" if agr else "монеты нет на Bybit"))
                continue
            sym, mult = r
            self.last_fill[sym] = time.time()
            if (side == "SELL") == (pos_side == "LONG"):           # закрытие: доля позиции основного
                self._close(sym, side, pos_side, close_fraction(qty, f), cid, self.wants_maker(f))
                continue
            k = self.entry_scale()
            self._order(sym, side, pos_side, qty * k / mult, float(f["price"]) * mult, cid, self.wants_maker(f))

    # ---------- стопы у биржи ----------
    def set_stops(self, want: dict) -> None:
        try:
            self.q.put_nowait((dict(want), "__stops__"))
        except queue.Full:
            pass

    def set_targets(self, t: dict) -> None:
        self.targets = dict(t)

    def reconcile(self, pos_list: list[dict]) -> int:
        """Позиции биржи к позициям основного × масштаб (см. шапку). Возвращает число отправленных заявок."""
        if not self.sync or not self.ref_eq:
            return 0
        k = self.entry_scale()
        want: dict[tuple, tuple[float, float]] = {}
        for (coin, ps), (q, px) in self.targets.items():
            r = self.resolve(coin)
            if r:
                sym, mult = r
                want[(sym, ps)] = (q * k / mult, px * mult)
        have: dict[tuple, tuple[float, float]] = {}
        for p in pos_list:
            sz = float(p.get("size") or 0)
            if sz > 0:
                have[(p["symbol"], "LONG" if p.get("side") == "Buy" else "SHORT")] = (sz, float(p.get("markPrice") or 0))
        self.side_report("coins", self._coins_breakdown, want, pos_list)
        sent, now = 0, time.time()
        for key in set(want) | set(have):
            sym, ps = key
            t, px = want.get(key, (0.0, 0.0))
            sz, mark = have.get(key, (0.0, 0.0))
            # 05.12 (вызов №671, разрыв −$90): полоса ±50% оставляла шорты биржи на 6–10% больше бумаги на всех монетах
            # (масштаб счёта сместился после входа), на отскоке биржа теряла больше. Полоса — SYNC_BAND (10%) и
            # не меньше SYNC_MIN_USD ($10) расхождения, чтобы не дёргать мелочь.
            band = float(os.getenv("BYBIT_SYNC_BAND", "0.10"))
            gap_usd = abs(sz - t) * (px or mark)
            off = sz > 0 if t <= 0 else (not ((1 - band) * t <= sz <= (1 + band) * t)
                                         and gap_usd >= float(os.getenv("BYBIT_SYNC_MIN_USD", "10")))
            if not off or now - self.last_fill.get(sym, 0) < 180 or sym not in self.rules:
                self.drift.pop(key, None)
                continue
            self.drift[key] = self.drift.get(key, 0) + 1
            if self.drift[key] < 2:                              # отклонение держится две сверки подряд
                continue
            self.drift.pop(key, None)
            cid = f"sync-{sym}-{ps[0]}-{int(now)}"[:36]
            if t > sz:
                self._order(sym, "BUY" if ps == "LONG" else "SELL", ps, t - sz, px or mark, cid)
                note = f"догон: на бирже {sz:g}, нужно {t:g}"
            else:
                self._close(sym, "SELL" if ps == "LONG" else "BUY", ps, 1.0 if t <= 0 else (sz - t) / sz, cid)
                note = f"урезано: на бирже {sz:g}, нужно {t:g}"
            self.last_fill[sym] = now
            self.stat["synced"] = self.stat.get("synced", 0) + 1
            self.stat["last_sync"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {sym} {ps} {note}"
            self._log(cid, sym, "SYNC", ps, abs(t - sz), note)
            sent += 1
        return sent

    def _coins_breakdown(self, want: dict, pos_list: list[dict]) -> None:
        """05.12 (разрыв бумага → Bybit −$264 на обвале BTC −7% за полчаса): сверка капиталом видела только итог.
        Раскладка по монетам раз в минуту — в mirror_bybit.json: объём бумаги × масштаб против биржи, цена бумаги против
        mark биржи (оценка), вход и нереализованное биржи. Разрыв делится на три части: состав (объём не тот),
        оценка (mark ≠ цена бумаги: на обвале mark отстаёт от последней сделки) и вход (недостача исполнения, TCA)."""
        rows: dict[str, dict] = {}
        val_gap = size_gap = 0.0
        ex = {}
        for p in pos_list:
            sz = float(p.get("size") or 0)
            if sz > 0:
                ex[(p["symbol"], "LONG" if p.get("side") == "Buy" else "SHORT")] = p
        for key in set(want) | set(ex):
            sym, ps = key
            sg = 1.0 if ps == "LONG" else -1.0
            t, px = want.get(key, (0.0, 0.0))
            p = ex.get(key) or {}
            sz = float(p.get("size") or 0)
            mark = float(p.get("markPrice") or 0)
            if px > 0 and mark > 0 and sz > 0:
                val_gap += sg * sz * (mark - px)          # биржа оценивает по mark, бумага — по своей цене
            if px > 0 or mark > 0:
                size_gap += sg * (sz - t) * (px or mark)  # экспозиция биржи минус бумаги ×масштаб, $ со знаком
            rows[f"{sym} {ps[0]}"] = {"paper_qty": round(t, 8), "ex_qty": sz, "paper_px": px, "mark": mark,
                                     "ex_avg": float(p.get("avgPrice") or 0),
                                     "ex_upnl": round(float(p.get("unrealisedPnl") or 0), 2)}
        self.stat["coins"] = rows
        self.stat["gap_parts"] = {"valuation_usd": round(val_gap, 2), "size_usd": round(size_gap, 2),
                                  "t": int(time.time())}

    def close_all(self, why: str = "kill") -> int:
        """Аварийно закрыть ВСЕ позиции на демо-счёте (выключатель /kill, учение). Рыночные reduceOnly, без сверки и
        задержек; после — цель «пусто», чтобы сверка не догоняла закрытое. Возвращает число отправленных заявок."""
        if self.base is None:
            return 0
        self.targets = {}
        dropped = 0                                     # 04.12: заявки из очереди после обнуления открывали старые
        while True:                                     # позиции (ALGO/ARB лонг), сверка закрывала их по рынку
            try:
                self.q.get_nowait()
                dropped += 1
            except queue.Empty:
                break
        self.stat["dropped_on_kill"] = dropped
        res = self._req("GET", "/v5/position/list", {"category": "linear", "settleCoin": "USDT", "limit": 200})
        n = 0
        for p in res.get("list", []):
            if float(p.get("size") or 0) <= 0:
                continue
            sym = p["symbol"]
            ps = "LONG" if p.get("side") == "Buy" else "SHORT"
            try:
                self._close(sym, "SELL" if ps == "LONG" else "BUY", ps, 1.0, f"kill-{sym}-{ps[0]}-{int(time.time())}"[:36])
                self.last_fill[sym] = time.time()
                n += 1
            except Exception as e:  # noqa: BLE001 — одна монета не останавливает закрытие остальных
                self.stat["last_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {why} {sym}: {e}"[:300]
        self._save()
        return n

    def cancel_all(self) -> int:
        """Обнуление (04.12): снять все заявки на демо — обычные и условные (отдельные стоп-заявки). Сколько снято."""
        if self.base is None:
            return 0
        n = 0
        for flt in (None, "StopOrder", "tpslOrder"):
            p = {"category": "linear", "settleCoin": "USDT"}
            if flt:
                p["orderFilter"] = flt
            try:
                res = self._req("POST", "/v5/order/cancel-all", p)
                n += len((res or {}).get("list", []) or [])
            except RuntimeError as e:
                self.stat["last_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} reset cancel {flt}: {e}"[:300]
        self._save()
        return n

    def _sl_orders(self) -> set:
        """Стоп-заявки, которые биржа держит отдельно от поля stopLoss позиции (частичный режим TP/SL)."""
        out = set()
        try:
            res = self._req("GET", "/v5/order/realtime", {"category": "linear", "settleCoin": "USDT",
                                                          "orderFilter": "StopOrder", "limit": 50})
        except RuntimeError:
            return out
        for o in res.get("list", []):
            if str(o.get("stopOrderType", "")) in ("StopLoss", "PartialStopLoss") and o.get("reduceOnly", True):
                out.add((o.get("symbol"), int(o.get("positionIdx") or 0)))
        return out

    def _place_stop(self, sym: str, ps: str, idx: int, px: float, tick: float, size: float) -> str:
        """Стоп позиции у биржи. Ответ 34040 «not modified» (03.12: PEPE, BNB, SUI без стопа) не считаем успехом:
        сдвигаем уровень на тик дальше и повторяем, а если и так нет — ставим частичный стоп на весь объём."""
        d = _decimals(tick)
        base = {"category": "linear", "symbol": sym, "positionIdx": idx, "slTriggerBy": "MarkPrice"}
        try:
            self._req("POST", "/v5/position/trading-stop", dict(base, tpslMode="Full", stopLoss=f"{px:.{d}f}"))
            return ""
        except RuntimeError as e:
            if "34040" not in str(e):
                return str(e)
        far = px - tick if ps == "LONG" else px + tick
        try:
            self._req("POST", "/v5/position/trading-stop", dict(base, tpslMode="Full", stopLoss=f"{far:.{d}f}"))
            return ""
        except RuntimeError:
            pass
        step = (self.rules.get(sym) or {}).get("step") or 0
        try:
            self._req("POST", "/v5/position/trading-stop", dict(
                base, tpslMode="Partial", stopLoss=f"{px:.{d}f}", slOrderType="Market",
                slSize=f"{size:.{_decimals(step) if step else 8}f}"))
            return ""
        except RuntimeError as e:
            return f"34040 и повторы не прошли: {e}"

    def sync_stops(self, want: dict) -> None:
        if self.base is None:
            return
        if self.pending:
            try:
                self.check_pending()
            except Exception as e:  # noqa: BLE001 — лимитки не мешают стопам
                self.stat["last_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} лимитки: {e}"[:300]
        if time.time() - self.tca_t > 900:
            self.tca_t = time.time()
            try:
                self.tca()
            except Exception as e:  # noqa: BLE001 — разбор исполнений не мешает стопам
                self.stat["tca"] = dict(self.stat.get("tca") or {}, error=str(e)[:200])
        if self.targets is not None:         # пустой словарь — основной без позиций: всё лишнее на бирже закрыть
            try:
                lst = self._req("GET", "/v5/position/list", {"category": "linear", "settleCoin": "USDT", "limit": 200})
                self.reconcile(lst.get("list", []))
            except Exception as e:  # noqa: BLE001 — сверка не мешает стопам
                self.stat["last_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} сверка: {e}"[:300]
        target = {}
        for (coin, ps), px in want.items():
            r = self.resolve(coin)
            if r:
                sym, mult = r
                tick = (self.rules.get(sym) or {}).get("tick") or 0
                v = float(px) * mult
                if tick:
                    n = v / tick
                    v = round((math.floor(n + 1e-6) if ps == "LONG" else math.ceil(n - 1e-6)) * tick, _decimals(tick))
                target[(sym, ps)] = v
        res = self._req("GET", "/v5/position/list", {"category": "linear", "settleCoin": "USDT", "limit": 200})
        sl_orders = self._sl_orders()
        unprotected, n_ok, n_pos = [], 0, 0
        for p in res.get("list", []):
            if float(p.get("size") or 0) <= 0:
                continue
            n_pos += 1
            sym = p["symbol"]
            ps = "LONG" if p.get("side") == "Buy" else "SHORT"
            have = float(p.get("stopLoss") or 0)
            idx = 1 if ps == "LONG" else 2
            px = target.get((sym, ps))
            tick = (self.rules.get(sym) or {}).get("tick") or 1e-8
            if px is None:
                if have or (sym, idx) in sl_orders:
                    n_ok += 1
                    continue
                # у ботов стопа нет (сетка) — аварийный стоп у биржи, ни одной позиции без стопа
                mark = float(p.get("markPrice") or p.get("avgPrice") or 0)
                if mark <= 0:
                    unprotected.append(f"{sym} {ps}")
                    continue
                v = mark * (1 - FALLBACK_STOP) if ps == "LONG" else mark * (1 + FALLBACK_STOP)
                n = v / tick
                px = round((math.floor(n + 1e-6) if ps == "LONG" else math.ceil(n - 1e-6)) * tick, _decimals(tick))
            elif have and abs(have / px - 1) <= STOP_MOVE:
                n_ok += 1
                continue
            elif not have and (sym, idx) in sl_orders:
                n_ok += 1                                # стоп уже стоит отдельной заявкой (частичный режим)
                continue
            mark = float(p.get("markPrice") or 0)
            if mark > 0 and (px >= mark if ps == "LONG" else px <= mark):
                # 05.12 (дежурство, 10001 «StopLoss … should lower than base_price»): марка уже прошла стоп бота —
                # стоп по смыслу сработал. Как у фондов: закрыть по рынку сразу (reduceOnly), а не переставлять стоп
                # дальше; бумага закроется своим стопом, сверка подождёт (last_fill).
                cid = f"stop-{sym}-{ps}-{int(time.time())}"[:36]
                try:
                    self._close(sym, "SELL" if ps == "LONG" else "BUY", ps, 1.0, cid, False)
                    self.last_fill[sym] = time.time()
                    self.stat["stops_hit_market"] = self.stat.get("stops_hit_market", 0) + 1
                    n_ok += 1
                except RuntimeError as e:
                    unprotected.append(f"{sym} {ps}")
                    self.stat["stops_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {sym} {ps}: стоп пройден, закрытие: {e}"[:300]
                continue
            err = self._place_stop(sym, ps, idx, px, tick, float(p.get("size") or 0))
            if err:
                unprotected.append(f"{sym} {ps}")
                self.stat["stops_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {sym} {ps}: {err}"[:300]
            else:
                n_ok += 1
                self.stat["stops_placed"] += 1
        self.stat.update(stops=n_ok, positions=n_pos, unprotected=unprotected[:10], stops_t=int(time.time()))

    def set_balance(self, usd: float) -> str:
        """Обнуление (04.12): выставить на демо ровно usd USDT (добавить или убрать виртуальные деньги)."""
        res = self._req("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED", "coin": "USDT"})
        have = 0.0
        for acc in res.get("list", []):
            for c in acc.get("coin", []):
                if c.get("coin") == "USDT":
                    have = float(c.get("walletBalance") or 0)
        diff = round(usd - have, 2)
        if abs(diff) < 1:
            return f"на демо уже {have:.2f} USDT"
        left = abs(diff)
        while left >= 1:
            part = min(left, 100000)
            self._req("POST", "/v5/account/demo-apply-money", {
                "adjustType": 0 if diff > 0 else 1, "utaDemoApplyMoney": [{"coin": "USDT", "amountStr": f"{part:.2f}"}]})
            left -= part
            if left >= 1:
                time.sleep(61)                          # не чаще раза в минуту
        return f"было {have:.2f} USDT, стало {usd:.2f}"

    # ---------- поток ----------
    def submit(self, f: dict, tid: str, tag: str = "") -> None:
        try:
            self.q.put_nowait((dict(f, _tag=tag), str(tid)))
        except queue.Full:
            self.stat["skipped"] += 1

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name=f"mirror-{self.name}", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while self.base is None:
            if self.connect():
                break
            self._save()
            time.sleep(600)
        try:                                     # баланс счёта сразу после связи — в mirror_<имя>.json
            self._refresh_equity(force=True)
        except Exception:  # noqa: BLE001
            pass
        self._save()
        while True:
            f, tid = self.q.get()
            try:
                if tid == "__stops__":
                    self.sync_stops(f)
                else:
                    self.handle(f, tid)
            except Exception as e:  # noqa: BLE001 — счёт биржи никогда не мешает торговле
                key = "stops_error" if tid == "__stops__" else "last_error"
                if tid != "__stops__":
                    self.stat["errors"] += 1
                self.stat[key] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} №{tid}: {e}"[:300]
                print(f"mirror {self.name}: {self.stat[key]}", flush=True)
            self._save()

    def _log(self, cid: str, sym: str, side: str, pos_side: str, qty: float, note: str) -> None:
        try:
            p = self.sd / f"mirror_{self.name}_orders.csv"
            new = not p.exists()
            with p.open("a") as fh:
                if new:
                    fh.write("time_utc,client_order_id,symbol,side,position_side,qty,note\n")
                fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime())},{cid},{sym},{side},{pos_side},{qty:g},{note}\n")
        except Exception:  # noqa: BLE001 — журнал заявок не валит заявку (05.12, side_report)
            pass

    def _save(self) -> None:
        try:
            (self.sd / f"mirror_{self.name}.json").write_text(json.dumps(
                dict(self.stat, connected=self.base is not None, name=self.name, queue=self.q.qsize(),
                     t=int(time.time())), ensure_ascii=False))
        except Exception:  # noqa: BLE001 — отчёт зеркала не валит заявки (05.12)
            pass

    def text(self) -> str:
        s = self.stat
        sc = self.scale_text("демо")
        sy = f"\n   🔄 сверка позиций: {s.get('synced', 0)} заявок" + (f", последняя {s['last_sync']}" if s.get("last_sync") else "")
        if s.get("maker_sent"):
            sy += f"\n   💸 лимитками maker: {s['maker_sent']}, добрано по рынку {s.get('maker_market', 0)}"
        tc = s.get("tca") or {}
        if tc.get("fills"):
            sy += (f"\n   🧾 биржа за {tc['hours']:g} ч: {tc['fills']} исполнений, maker {tc['maker_share']:.0%}, "
                   f"комиссии ${tc['fees']:,.2f} ({tc['fee_rate_bp']} б.п. оборота)")
            if tc.get("shortfall_bp") is not None:
                sy += (f"\n   📉 недостача исполнения против бумаги: ${tc['shortfall_usd']:+,.2f} "
                       f"({tc['shortfall_bp']:+} б.п.)")
        return (f"🪞 Демо Bybit{sc}: {'связь есть' if self.base else 'нет связи'}, ордеров {s['sent']}, пропущено "
                f"{s['skipped']} (монет нет на Bybit {s['no_coin']}), ошибок {s['errors']}"
                f"\n   🛡 стопов у биржи {s.get('stops', 0)} из {s.get('positions', 0)} позиций"
                + (f", БЕЗ СТОПА: {', '.join(s['unprotected'])}" if s.get("unprotected") else "")
                + (f"\n   последний: {s['last_order']}" if s["last_order"] else "") + sy
                + (f"\n   ошибка: {s['last_error']}" if s["last_error"] else ""))


def from_env(state_dir: Path) -> BybitDemoMirror | None:
    key, sec = os.getenv("BYBIT_DEMO_API_KEY", ""), os.getenv("BYBIT_DEMO_SECRET", "")
    if not key or not sec:
        return None
    scale, auto = scale_from_env("BYBIT")
    return BybitDemoMirror(state_dir, key, sec, scale, auto=auto)
