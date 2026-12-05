"""Зеркало сделок основного счёта на ДЕМО-счёт фьючерсов Binance (просьба Станислава 02.12.2026).

Зачем: дневник TradersDiaries (CScalp), которым пользуется Сергей, берёт сделки только с биржи по ключу «только чтение».
Наша крипта бумажная, поэтому каждую сделку основного счёта повторяем на демо-счёте Binance (виртуальные деньги):
TradersDiaries видит их по ключу «только чтение», а мы ставим метку в номер ордера: бот, номер сделки, монета.

Правила:
* Только демо. Адреса — демо и testnet Binance (`BINANCE_DEMO_URL`), ключи `BINANCE_DEMO_API_KEY`/`BINANCE_DEMO_SECRET`
  в .env (`tradebot-key binance`). Живого адреса в модуле нет вовсе.
* Зеркало не влияет на торговлю: заявки уходят из отдельного потока, ошибки только в журнал и mirror.json.
  Главный учёт — наш журнал; цены на демо отличаются, итог там примерный.
* Режим хеджа (длинные и короткие позиции отдельно), рыночные ордера, объём округляется к шагу биржи; остаток меньше
  шага или меньше минимальной суммы копится и уходит со следующей сделкой.
* MIRROR=off выключает. Масштаб (03.12, решение Станислава «вариант 1»): каждый счёт торгует на ВЕСЬ свой депозит —
  объём входа = объём основного × (капитал счёта биржи / капитал основного), пересчёт раз в 10 мин, пределы 0,1–20;
  закрытие — та же ДОЛЯ позиции биржи, что закрыл основной (закрыл целиком — вся позиция биржи), поэтому смена
  масштаба между входом и выходом хвостов не оставляет. <БИРЖА>_SCALE или MIRROR_SCALE = auto (по умолчанию) или число.
  Сравнение счетов с основным — в процентах.

03.12 (Станислав: «крипта должна быть на бирже», выбор — демо Binance Сергея + свой счёт на разрешённой в США площадке):
* Стоп-ордер у биржи на каждую позицию: STOP_MARKET с closePosition через Algo-сервис Binance (/fapi/v1/algoOrder;
  старый /fapi/v1/order стоп-ордера с 09.12.2025 не принимает, ошибка -4120). Уровень — САМЫЙ ДАЛЬНИЙ из стопов ботов
  по этой монете и стороне: в обычной работе позицию закрывает наш сервер, а стоп биржи срабатывает, только если сервер
  лёг (аварийная защита, условие живых денег). Сверка раз в минуту по позициям самой биржи (positionRisk): стопа нет —
  ставим, уровень сдвинулся больше 0,2% — снимаем и ставим новый (менять неисполненный условный ордер Binance не даёт),
  позиции нет — снимаем.
* Несколько счетов бирж одновременно, у каждого своё имя, свой файл состояния (mirror.json — Binance, mirror_<имя>.json —
  остальные) и своя сверка; итоги не смешиваются (MirrorSet). Второй счёт — бумажный крипто-счёт Alpaca (alpaca_mirror.py).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

DEMO_URLS = ("https://demo-fapi.binance.com", "https://testnet.binancefuture.com")
THOUSAND = {"PEPE", "SHIB", "BONK", "FLOKI", "LUNC", "XEC", "SATS", "RATS", "CAT"}   # на фьючерсах как 1000PEPEUSDT


def symbol_of(coin: str) -> tuple[str, float]:
    """Монета → (символ фьючерса Binance, множитель цены). PEPE → 1000PEPEUSDT: 1 контракт = 1000 монет."""
    c = coin.upper().split("-")[0]
    return (f"1000{c}USDT", 1000.0) if c in THOUSAND else (f"{c}USDT", 1.0)


def legs(f: dict) -> list[tuple[str, str, float]]:
    """Исполнение нашего счёта → ноги ордеров в режиме хеджа: (side BUY/SELL, positionSide LONG/SHORT, кол-во монет).
    Переворот (был лонг, стал шорт) — две ноги: закрыть старую сторону и открыть новую."""
    b, a = float(f.get("before_qty") or 0), float(f.get("after_qty") or 0)
    out = []
    if b > 0 and a < 0 or b < 0 and a > 0:
        out.append(("SELL" if b > 0 else "BUY", "LONG" if b > 0 else "SHORT", abs(b)))
        out.append(("BUY" if a > 0 else "SELL", "LONG" if a > 0 else "SHORT", abs(a)))
        return out
    q = float(f.get("qty") or 0)
    if not q:
        return out
    if a > 0 or (a == 0 and b > 0):          # лонговая сторона: покупка открывает/добирает, продажа сокращает
        out.append(("BUY" if q > 0 else "SELL", "LONG", abs(q)))
    else:
        out.append(("SELL" if q < 0 else "BUY", "SHORT", abs(q)))
    return out


def client_id(bot: str, tid: str, coin: str, tag: str = "", leg: int = 0) -> str:
    """Метка в номере ордера (видна на бирже и в выгрузке), до 36 знаков.
    Без метки: mrc-<бот>-<№сделки>-<монета>. С меткой (02.12, tags.order_tag): mrc-<№сделки>-<монета>-<метка>,
    например mrc-705-ADA-grd.in.half.flat (сетка, вход, мозг «половиной», боковик). Вторая нога переворота — «.2»."""
    raw = f"mrc-{tid}-{coin}-{tag}" if tag else f"mrc-{bot}-{tid}-{coin}"
    raw = re.sub(r"[^A-Za-z0-9._:/-]", "", raw.replace("А-", "A"))
    return raw[:34] + (f".{leg + 1}" if leg else "") if leg else raw[:36]


STOP_PREFIX = "mst"


def _decimals(step: float) -> int:
    """Знаков после запятой у шага цены/объёма: 0.01 → 2, 1e-7 → 7, 1 → 0 (без «1e-05» в заявке)."""
    return max(0, -int(f"{step:e}".split("e")[1])) if 0 < step < 1 else 0
STOP_MOVE = 0.002          # стоп переставляем, если уровень ушёл больше чем на 0,2%


EXCH_STOP_MAX = float(os.getenv("EXCH_STOP_MAX", "0.15"))   # стоп у биржи не дальше 15% от входа (ниже — ликвидация)


def farthest_stops(positions: list[dict]) -> dict[tuple[str, str], float]:
    """Снимок сторожа (bot, coin, qty, stop) → {(монета, LONG/SHORT): самый дальний стоп}. Стоп биржи закрывает всю
    сторону счёта, поэтому он не должен сработать раньше стопа любого бота: для лонга — самый низкий, для шорта — высокий."""
    out: dict[tuple[str, str], float] = {}
    for p in positions:
        q, st = float(p.get("qty") or 0), p.get("stop")
        if not q:
            continue
        avg = float(p.get("avg") or 0)
        if avg > 0:     # 03.12: золотой стоп мелкой позиции сетки уходил на −50…−100% (у PEPE ниже нуля) — биржа такой
            cap = avg * (1 - EXCH_STOP_MAX) if q > 0 else avg * (1 + EXCH_STOP_MAX)   # не ставит, позиция голая
            st = cap if not st else (max(float(st), cap) if q > 0 else min(float(st), cap))
        if not st:
            continue
        k = (str(p["coin"]).upper(), "LONG" if q > 0 else "SHORT")
        out[k] = min(out.get(k, st), st) if q > 0 else max(out.get(k, st), st)
    return out


def side_targets(positions: list[dict], prices: dict) -> dict[tuple[str, str], tuple[float, float]]:
    """Снимок сторожа → {(монета, LONG/SHORT): (позиция всех ботов в монетах, цена)} — что должно стоять на бирже."""
    out: dict[tuple[str, str], tuple[float, float]] = {}
    for p in positions:
        q = float(p.get("qty") or 0)
        if not q:
            continue
        c = str(p["coin"]).upper()
        k = (c, "LONG" if q > 0 else "SHORT")
        px = float(prices.get(p["coin"]) or prices.get(c) or p.get("avg") or 0)
        out[k] = (out.get(k, (0.0, px))[0] + abs(q), px)
    return out


SCALE_MIN, SCALE_MAX, EQUITY_EVERY_S = 0.1, 20.0, 600


def side_total_before(account, f: dict) -> float:
    """Позиция ВСЕГО основного счёта по монете и стороне закрываемой позиции до этой сделки (все боты вместе).

    На бирже позиция по монете одна на сторону (сумма ботов), а before_qty — позиция одного бота. Поэтому долю
    закрытия считаем от суммы: бот A закрыл свой лонг целиком, а лонг бота B по той же монете на бирже остаётся."""
    b, q = float(f.get("before_qty") or 0), float(f.get("qty") or 0)
    if not b or (b > 0) == (q > 0):
        return 0.0
    sign = 1 if b > 0 else -1
    after = 0.0
    for sl in getattr(account, "sleeves", {}).values():
        p = getattr(sl, "positions", {}).get(f["coin"])
        if p is not None and p.qty * sign > 0:
            after += abs(p.qty)
    return after + min(abs(q), abs(b))


def close_fraction(qty: float, f: dict) -> float:
    """Какую долю позиции биржи закрыть этой ногой (1.0 — целиком): от суммы всех ботов, если она известна."""
    before = abs(float(f.get("side_total_before") or f.get("before_qty") or 0))
    return 1.0 if before <= 0 else min(1.0, abs(qty) / before)


def scale_from_env(prefix: str) -> tuple[float, bool]:
    """(множитель, auto): <PREFIX>_SCALE, затем MIRROR_SCALE; по умолчанию auto — весь депозит счёта в работе."""
    raw = (os.getenv(f"{prefix}_SCALE") or os.getenv("MIRROR_SCALE") or "auto").strip().lower()
    if raw == "auto":
        return 1.0, True
    try:
        return max(0.0, float(raw)), False
    except ValueError:
        return 1.0, True


class AutoScale:
    """Масштаб счёта биржи под его баланс (03.12). Наследник даёт _exchange_equity() — капитал счёта в $."""
    auto = False
    scale = 1.0
    ref_eq = 0.0          # капитал основного счёта (из цикла раз в минуту)
    ex_eq = 0.0           # капитал счёта биржи (раз в 10 мин)
    ex_eq_t = 0.0

    ref_at_ex = 0.0       # 05.12: капитал бумаги в момент опроса биржи — сверка сравнивает одно и то же время
    foreign_eq = 0.0      # 05.12: ход денег других отделов на том же счёте биржи с отправной точки сверки
    foreign_since = None

    def _exchange_equity(self) -> float:
        raise NotImplementedError

    def side_report(self, what: str, fn, *a, **kw):
        """05.12 (критик пачки 496): учёт и отчёты зеркала (раскладка по монетам, сверка капитала, журнал заявок,
        цена бумаги для TCA) вызываются внутри пути заявок. Их ошибка (формат ответа биржи, диск) не должна
        останавливать заявки и стопы: всё, что только пишет отчёт, идёт через side_report — ошибка в
        stat['report_errors'][what], торговля дальше. Сторож — tests/test_mirror_reports_isolated.py."""
        try:
            return fn(*a, **kw)
        except Exception as e:  # noqa: BLE001 — отчёт никогда не валит торговлю
            st = getattr(self, "stat", None)
            if isinstance(st, dict):
                st.setdefault("report_errors", {})[what] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {type(e).__name__}: {e}"[:200]
            return None

    def _foreign_parts(self, since: float) -> tuple[float, float]:
        """Деньги других отделов на ТОМ ЖЕ счёте биржи (опционы и т.п.): (денежный поток с момента since, текущая
        стоимость их позиций). Наследник переопределяет, если счёт делят; по умолчанию счёт только у зеркала."""
        return 0.0, 0.0

    def _foreign_equity(self, since: float) -> float:
        """Ход денег других отделов с отправной точки: поток + (стоимость сейчас − стоимость на отправной точке).
        05.12 (первая версия считала поток + стоимость сейчас): позиции опционов, открытые ДО отправной точки, уже
        сидели в капитале биржи на ней — их стоимость вычиталась второй раз ($159 на 23:33 UTC вместо хода в десятки).
        Стоимость и поток на отправной точке пишутся в базу сверки при первом взгляде на эту точку."""
        cash, value = self._foreign_parts(since)
        tr = getattr(self, "_tracker", None)
        base = tr.base if tr is not None else {}
        if tr is not None and base.get("ex0") and "fv0" not in base:
            base["fv0"], base["fc0"] = float(value), float(cash)
            tr._save()
        return (cash - float(base.get("fc0", cash))) + (value - float(base.get("fv0", value)))

    def _own_eq(self) -> float:
        return self.ex_eq - self.foreign_eq

    def _update_foreign(self, now: float) -> None:
        tr = getattr(self, "_tracker", None)
        since = tr.t0_for(now) if tr is not None else now
        try:
            self.foreign_eq = float(self._foreign_equity(since) or 0.0)
            self.foreign_since = since
        except Exception as e:  # noqa: BLE001 — учёт не мешает торговле; прошлое значение остаётся
            self.stat["foreign_error"] = str(e)[:200]
        self.stat["equity_foreign"] = round(self.foreign_eq, 2)

    def set_ref_equity(self, eq: float) -> None:
        if eq and eq > 0:
            self.ref_eq = float(eq)
            self.stat["equity_main"] = round(self.ref_eq, 2)
            if self.ref_at_ex <= 0:
                self.ref_at_ex = self.ref_eq        # биржа пришла раньше бумаги (перезапуск) — пара с первой минуты
            # 04.12 (дежурство 14:22 NY): после перезапуска капитал биржи приходил раньше капитала бумаги — _track
            # выходил без ref_eq и сверка пропадала из пульса до следующего опроса биржи (10 мин; перезапусков до 6
            # в час). Сверка — по любому свежему капиталу: пульс видит её с первой минуты.
            self.side_report("track", self._track)

    def _refresh_equity(self, force: bool = False) -> None:
        if not self.auto or (not force and time.time() - self.ex_eq_t < EQUITY_EVERY_S):
            return
        v = float(self._exchange_equity() or 0)
        if v > 0:
            self.ex_eq = v
            self.stat["equity"] = round(v, 2)          # капитал счёта биржи — виден в mirror_<имя>.json
            self.ref_at_ex = self.ref_eq
            self.side_report("tracker", self._ensure_tracker)
            self.side_report("foreign", self._update_foreign, time.time())
            self.side_report("track", self._track)
        self.ex_eq_t = time.time()

    def full_book(self) -> bool:
        """Зеркало повторяет всю книгу основного (а не часть монет) — только тогда капитал сравним с бумагой."""
        return getattr(self, "only", None) is None

    def _track(self) -> None:
        """04.12: сверка «решение → исполнение» — ход капитала биржи против бумаги (tracking.py), в stat['track']."""
        sd = getattr(self, "sd", None)
        if sd is None or not (self.ex_eq > 0 and self.ref_eq > 0):
            return
        if not self.full_book():
            # 04.12 (вызов №628): зеркало «только монеты, которых нет на Bybit» (alpaca_only) держит 0 позиций, а его
            # счёт делят боты акций — ход его капитала против ВСЕЙ бумаги давал ложный «разрыв −0,63%». Сверка
            # капиталом верна только у зеркала всей книги; у частичного — сверка позиций (set_targets/recon).
            self.stat["track"] = {"skip": "частичное зеркало: сверка по позициям, не по капиталу", "alarm": False}
            return
        self._ensure_tracker()
        now = time.time()
        # 05.12 Т-разрыв Bybit −$62: отдел опционов торгует на том же демо-счёте Bybit (те же ключи, USDT-опционы), и
        # его премии, комиссии и переоценка попадали в «капитал зеркала» — разрыв без единой ошибки зеркала. Сверка
        # меряет только своё: капитал счёта минус ход денег других отделов с той же отправной точки.
        if self.foreign_since is not None and (self._tracker.t0_for(now) != self.foreign_since
                                               or "fv0" not in self._tracker.base):
            self._tracker.update(self.ex_eq, self.ref_at_ex or self.ref_eq, now)   # новые сутки — сначала новая точка
            self._update_foreign(now)               # новые сутки или обнуление — чужой ход считаем с новой точки
        try:
            # 05.12 (вызов №634, разрыв −$62 → −$100 за 6 мин): капитал биржи опрашивается раз в 10 мин, бумаги — раз в
            # минуту; на быстром рынке свежая бумага против биржи 10-минутной давности давала ложный разрыв. Сравниваем
            # пару одного момента: бумагу — на момент последнего опроса биржи.
            self.stat["track"] = self._tracker.update(self._own_eq(), self.ref_at_ex or self.ref_eq, now)
        except Exception as e:  # noqa: BLE001 — учёт не мешает торговле
            self.stat["track"] = {"error": str(e)[:200]}

    def rebase_tracking(self, why: str = "обнуление") -> None:
        """Обнуление счетов: новая отправная точка сверки с бумагой."""
        sd = getattr(self, "sd", None)
        if sd is None or not (self.ex_eq > 0 and self.ref_eq > 0):
            return
        from .tracking import Tracking
        self._tracker = Tracking(sd, getattr(self, "name", "mirror"))
        now = time.time()
        self.ref_at_ex = self.ref_eq
        self._tracker.rebase(self.ex_eq, self.ref_eq, now, why=why)
        self._update_foreign(now)                   # стоимость чужих позиций на новой точке — в базу (fv0)

    def _ensure_tracker(self) -> None:
        sd = getattr(self, "sd", None)
        if sd is not None and getattr(self, "_tracker", None) is None:
            from .tracking import Tracking
            self._tracker = Tracking(sd, getattr(self, "name", "mirror"))

    def current_scale(self) -> float:
        if self.auto and self.ref_eq > 0 and self.ex_eq > 0:
            return min(SCALE_MAX, max(SCALE_MIN, self.ex_eq / self.ref_eq))
        return self.scale

    def entry_scale(self) -> float:
        """Множитель для входа: свежий баланс биржи (не чаще раза в 10 мин), нет связи — прошлый масштаб."""
        try:
            self._refresh_equity()
        except Exception:  # noqa: BLE001
            pass
        k = self.current_scale()
        self.stat["scale"] = round(k, 3)
        return k

    def scale_text(self, who: str) -> str:
        if not self.stat.get("scale"):
            return ""
        if self.auto and self.ex_eq and self.ref_eq:
            return f", масштаб ×{self.stat['scale']:g} ({who} ${self.ex_eq:,.0f} / основной ${self.ref_eq:,.0f})"
        return f", масштаб ×{self.stat['scale']:g}"


class Mirror(AutoScale):
    name = "binance"
    title = "демо Binance"

    def __init__(self, state_dir: Path, key: str, secret: str, base: str | None = None, scale: float = 1.0,
                 session=None, name: str = "binance", auto: bool = False):
        import requests
        self.name = name
        self.auto = auto
        self.sd = Path(state_dir)
        self.key, self.secret, self.scale = key, secret, scale
        self.bases = [base] if base else list(DEMO_URLS)
        self.base = None
        self.http = session or requests.Session()
        self.q: queue.Queue = queue.Queue(maxsize=2000)
        self.rules: dict[str, dict] = {}
        self.rest: dict[tuple, float] = {}     # (символ, side, positionSide) -> недоотправленный остаток в контрактах
        self.stat = {"sent": 0, "errors": 0, "skipped": 0, "last_error": "", "last_order": "", "base": "",
                     "stops": 0, "stops_placed": 0, "stops_error": "", "unprotected": [], "stops_t": 0}
        self.stop_orders: dict[tuple[str, str], dict] = {}    # (символ, LONG/SHORT) -> {"price", "cid"}
        self.thread: threading.Thread | None = None

    # ---------- биржа ----------
    def _signed(self, method: str, path: str, params: dict) -> dict:
        p = dict(params, timestamp=int(time.time() * 1000), recvWindow=10000)
        q = urlencode(p)
        sig = hmac.new(self.secret.encode(), q.encode(), hashlib.sha256).hexdigest()
        r = self.http.request(method, f"{self.base}{path}?{q}&signature={sig}", headers={"X-MBX-APIKEY": self.key},
                              timeout=20)
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code in (403, 451):
            raise RuntimeError(f"Binance закрыт для страны сервера ({r.status_code})")
        if r.status_code != 200:
            raise RuntimeError(f"{r.status_code} {data.get('code', '')} {str(data.get('msg', ''))[:120]}")
        return data

    def connect(self) -> bool:
        last = ""
        for b in self.bases:
            self.base = b
            try:
                info = self.http.get(f"{b}/fapi/v1/exchangeInfo", timeout=20)
                if info.status_code != 200:
                    last = f"{b.split('//')[1]}: {info.status_code}"
                    continue
                for s in info.json().get("symbols", []):
                    flt = {x["filterType"]: x for x in s.get("filters", [])}
                    lot = flt.get("MARKET_LOT_SIZE") or flt.get("LOT_SIZE") or {}
                    pf = flt.get("PRICE_FILTER") or {}
                    self.rules[s["symbol"]] = {"step": float(lot.get("stepSize") or 0.001),
                                               "tick": float(pf.get("tickSize") or 0),
                                               "min_qty": float(lot.get("minQty") or 0),
                                               "min_usd": float((flt.get("MIN_NOTIONAL") or {}).get("notional") or 5)}
                try:
                    self._signed("POST", "/fapi/v1/positionSide/dual", {"dualSidePosition": "true"})
                except RuntimeError as e:
                    if "-4059" not in str(e):            # «уже в режиме хеджа» — это нормально
                        raise
                self.stat["base"] = b.split("//")[1]
                return True
            except Exception as e:  # noqa: BLE001
                last = f"{b.split('//')[1]}: {e}"
        self.stat["last_error"] = last
        self.base = None
        return False

    def _order(self, symbol: str, side: str, pos_side: str, contracts: float, price: float, cid: str) -> None:
        rule = self.rules.get(symbol)
        if rule is None:
            self.stat["skipped"] += 1
            self.stat["last_error"] = f"{symbol} нет на демо-бирже"
            return
        k = (symbol, side, pos_side)
        want = contracts + self.rest.get(k, 0.0)
        step = rule["step"]
        n = int(want / step + 1e-9) * step
        if n < rule["min_qty"] or n * price < rule["min_usd"]:
            self.rest[k] = want                     # мало для биржи — копим до следующей сделки
            self.stat["skipped"] += 1
            return
        self.rest[k] = want - n
        dec = max(0, -int(f"{step:e}".split("e")[1])) if step < 1 else 0
        self._signed("POST", "/fapi/v1/order", {"symbol": symbol, "side": side, "positionSide": pos_side,
                                                "type": "MARKET", "quantity": f"{n:.{dec}f}", "newClientOrderId": cid})
        self.stat["sent"] += 1
        self.stat["last_order"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {side} {pos_side} {n:g} {symbol} ({cid})"

    def _exchange_equity(self) -> float:
        return float(self._signed("GET", "/fapi/v2/account", {}).get("totalMarginBalance") or 0)

    def _pos_size(self, symbol: str, pos_side: str) -> float:
        for p in self._signed("GET", "/fapi/v2/positionRisk", {"symbol": symbol}) or []:
            if p.get("positionSide") == pos_side and abs(float(p.get("positionAmt") or 0)) > 0:
                return abs(float(p["positionAmt"]))
        return 0.0

    def _close(self, symbol: str, side: str, pos_side: str, frac: float, cid: str) -> None:
        """Закрыть ту же долю позиции биржи, что закрыл основной счёт."""
        rule = self.rules.get(symbol)
        size = self._pos_size(symbol, pos_side) if rule else 0.0
        if size <= 0:
            self.stat["skipped"] += 1
            return
        step = rule["step"]
        n = size if frac >= 0.999 else int(size * frac / step + 1e-6) * step
        if n <= 0:
            self.stat["skipped"] += 1
            return
        self.rest.pop((symbol, side, pos_side), None)
        self._signed("POST", "/fapi/v1/order", {"symbol": symbol, "side": side, "positionSide": pos_side,
                                                "type": "MARKET", "quantity": f"{n:.{_decimals(step)}f}",
                                                "newClientOrderId": cid})
        self.stat["sent"] += 1
        self.stat["last_order"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {side} {pos_side} {n:g} {symbol} ({cid})"

    # ---------- поток ----------
    def submit(self, f: dict, tid: str, tag: str = "") -> None:
        """Из _on_fill основного счёта: в очередь, без ожидания биржи. tag — метка сделки для номера ордера."""
        try:
            self.q.put_nowait((dict(f, _tag=tag), str(tid)))
        except queue.Full:
            self.stat["skipped"] += 1

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name="mirror", daemon=True)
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
            if tid == "__stops__":
                try:
                    self.sync_stops(f)
                except Exception as e:  # noqa: BLE001
                    self.stat["stops_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {e}"[:300]
                self._save()
                continue
            try:
                sym, mult = symbol_of(f["coin"])
                for i, (side, pos_side, qty) in enumerate(legs(f)):
                    cid = client_id(f.get("bot", ""), tid, f["coin"], f.get("_tag", ""), i)
                    if (side == "SELL") == (pos_side == "LONG"):     # закрытие: доля позиции основного
                        self._close(sym, side, pos_side, close_fraction(qty, f), cid)
                    else:
                        self._order(sym, side, pos_side, qty * self.entry_scale() / mult, float(f["price"]) * mult, cid)
                    self._log(tid, cid, sym, side, pos_side)
            except Exception as e:  # noqa: BLE001 — зеркало никогда не мешает торговле
                self.stat["errors"] += 1
                self.stat["last_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} №{tid}: {e}"[:300]
                print(f"mirror: {self.stat['last_error']}", flush=True)
            self._save()

    # ---------- стоп-ордера у биржи (03.12) ----------
    def set_stops(self, want: dict) -> None:
        """Раз в минуту из цикла: желаемые стопы {(монета, LONG/SHORT): цена}. Работа — в потоке зеркала."""
        try:
            self.q.put_nowait((dict(want), "__stops__"))
        except queue.Full:
            pass

    def _round_price(self, sym: str, px: float, pos_side: str) -> float:
        tick = (self.rules.get(sym) or {}).get("tick") or 0
        if not tick:
            return float(f"{px:.6g}")
        import math
        n = px / tick
        n = math.floor(n + 1e-6) if pos_side == "LONG" else math.ceil(n - 1e-6)   # лонг — вниз, шорт — вверх
        return round(n * tick, _decimals(tick))

    def sync_stops(self, want: dict) -> None:
        if self.base is None:
            return
        pos = {}
        for r in self._signed("GET", "/fapi/v2/positionRisk", {}):
            amt = float(r.get("positionAmt") or 0)
            if amt:
                ps = r.get("positionSide") or ("LONG" if amt > 0 else "SHORT")
                pos[(r["symbol"], ps)] = amt
        mine = {}
        for o in self._signed("GET", "/fapi/v1/openAlgoOrders", {}) or []:
            cid = str(o.get("clientAlgoId") or "")
            if cid.startswith(STOP_PREFIX):
                mine.setdefault((o.get("symbol"), o.get("positionSide")), []).append(o)
        target = {}
        for (coin, ps), px in want.items():
            sym, mult = symbol_of(coin)
            target[(sym, ps)] = self._round_price(sym, float(px) * mult, ps)
        unprotected = []
        for k, orders in list(mine.items()):           # позиции нет — стоп снимаем
            if k not in pos:
                for o in orders:
                    self._signed("DELETE", "/fapi/v1/algoOrder", {"symbol": k[0], "clientAlgoId": o["clientAlgoId"]})
                mine.pop(k)
        for k in pos:
            sym, ps = k
            px = target.get(k)
            have = mine.get(k, [])
            if px is None:
                if not have:
                    unprotected.append(f"{sym} {ps}")
                continue
            keep = [o for o in have if abs(float(o.get("triggerPrice") or 0) / px - 1) <= STOP_MOVE]
            for o in have:
                if o not in keep[:1]:
                    self._signed("DELETE", "/fapi/v1/algoOrder", {"symbol": sym, "clientAlgoId": o["clientAlgoId"]})
            if keep:
                self.stop_orders[k] = {"price": float(keep[0].get("triggerPrice") or px), "cid": keep[0]["clientAlgoId"]}
                continue
            cid = f"{STOP_PREFIX}-{sym}-{ps[0]}-{int(time.time()) % 10**7}"[:36]
            try:
                self._signed("POST", "/fapi/v1/algoOrder", {
                    "algoType": "CONDITIONAL", "symbol": sym, "side": "SELL" if ps == "LONG" else "BUY",
                    "positionSide": ps, "type": "STOP_MARKET", "triggerPrice": f"{px:.{_decimals((self.rules.get(sym) or {}).get('tick') or 1e-8)}f}", "closePosition": "true",
                    "workingType": "MARK_PRICE", "priceProtect": "true", "clientAlgoId": cid})
                self.stop_orders[k] = {"price": px, "cid": cid}
                self.stat["stops_placed"] += 1
            except RuntimeError as e:
                unprotected.append(f"{sym} {ps}")
                self.stat["stops_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {sym} {ps}: {e}"[:300]
        for k in list(self.stop_orders):
            if k not in pos:
                self.stop_orders.pop(k)
        self.stat["stops"] = len(self.stop_orders)
        self.stat["positions"] = len(pos)
        self.stat["unprotected"] = unprotected[:10]
        self.stat["stops_t"] = int(time.time())

    def _log(self, tid: str, cid: str, sym: str, side: str, pos_side: str) -> None:
        """mirror_orders.csv: номер ордера на демо → номер сделки у нас (по нему /find №… даёт все метки)."""
        try:
            p = self.sd / ("mirror_orders.csv" if self.name == "binance" else f"mirror_{self.name}_orders.csv")
            new = not p.exists()
            with p.open("a") as fh:
                if new:
                    fh.write("time_utc,trade_id,client_order_id,symbol,side,position_side\n")
                fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime())},{tid},{cid},{sym},{side},{pos_side}\n")
        except Exception:  # noqa: BLE001 — журнал заявок не валит заявку (05.12, side_report)
            pass

    def _save(self) -> None:
        try:
            fn = "mirror.json" if self.name == "binance" else f"mirror_{self.name}.json"
            (self.sd / fn).write_text(json.dumps(dict(self.stat, connected=self.base is not None, name=self.name,
                                                                 queue=self.q.qsize(), t=int(time.time())),
                                                            ensure_ascii=False))
        except Exception:  # noqa: BLE001 — отчёт зеркала не валит заявки (05.12)
            pass

    def text(self) -> str:
        s = self.stat
        return (f"🪞 Зеркало на демо Binance{self.scale_text('демо')}: {'связь есть' if self.base else 'нет связи'} ({s['base'] or '—'}), "
                f"ордеров {s['sent']}, пропущено мелких {s['skipped']}, ошибок {s['errors']}"
                + f"\n   🛡 стоп-ордеров у биржи {s.get('stops', 0)} из {s.get('positions', 0)} позиций"
                + (f", БЕЗ СТОПА: {', '.join(s['unprotected'])}" if s.get("unprotected") else "")
                + (f"\n   последний: {s['last_order']}" if s["last_order"] else "")
                + (f"\n   ошибка: {s['last_error']}" if s["last_error"] else ""))


def drain(m) -> int:
    """04.12 (карта конфликтов №10): у каждого счёта биржи своя очередь заявок в памяти (self.q). На обнулении и
    выключателе позиции закрывались, а заявки, уже стоявшие в очереди, уходили на биржу ПОСЛЕ закрытия и открывали
    старые позиции снова (ALGO/ARB лонг 04.12). Bybit чистил очередь сам, Binance и Alpaca — нет. Один механизм для
    всех: выбросить всё, что ещё не отправлено. Возвращает, сколько заявок выброшено."""
    q = getattr(m, "q", None)
    n = 0
    if q is None:
        return 0
    while True:
        try:
            q.get_nowait()
            n += 1
        except queue.Empty:
            break
    try:
        m.stat["dropped_on_kill"] = int(m.stat.get("dropped_on_kill") or 0) + n
    except Exception:  # noqa: BLE001 — счётчик не мешает закрытию
        pass
    return n


class MirrorSet:
    """Несколько счетов бирж сразу (03.12): каждая сделка основного — на каждый счёт, стопы — на каждый, учёт раздельный."""

    def __init__(self, mirrors: list):
        self.mirrors = list(mirrors)

    def submit(self, f: dict, tid: str, tag: str = "") -> None:
        for m in self.mirrors:
            m.submit(f, tid, tag)

    def set_stops(self, want: dict) -> None:
        for m in self.mirrors:
            m.set_stops(want)

    def set_targets(self, t: dict) -> None:
        """Позиции основного по монете и стороне — счета, которые умеют догонять (Bybit), сверяются с ними раз в минуту."""
        for m in self.mirrors:
            if hasattr(m, "set_targets"):
                m.set_targets(t)

    def set_ref_equity(self, eq: float) -> None:
        """Капитал основного счёта — для масштаба счетов, которые торгуют на весь свой депозит (03.12)."""
        for m in self.mirrors:
            if hasattr(m, "set_ref_equity"):
                m.set_ref_equity(eq)

    def close_all(self, why: str = "kill") -> dict:
        """Выключатель: закрыть всё на каждом счёте биржи, который это умеет. {имя счёта: заявок или текст ошибки}."""
        out = {}
        for m in self.mirrors:
            drain(m)                                     # очередь — у всех счетов, даже у тех, кто закрывать не умеет
            if hasattr(m, "close_all"):
                try:
                    out[getattr(m, "name", type(m).__name__)] = m.close_all(why)
                except Exception as e:  # noqa: BLE001
                    out[getattr(m, "name", type(m).__name__)] = f"ошибка: {type(e).__name__}: {e}"[:200]
        return out

    def text(self) -> str:
        return "\n".join(m.text() for m in self.mirrors)


def _binance_from_env(state_dir: Path) -> Mirror | None:
    key, sec = os.getenv("BINANCE_DEMO_API_KEY", ""), os.getenv("BINANCE_DEMO_SECRET", "")
    if not key or not sec:
        return None
    base = os.getenv("BINANCE_DEMO_URL", "") or None
    if base and not any(base.rstrip("/") == u for u in DEMO_URLS):
        print("mirror: BINANCE_DEMO_URL не демо-адрес Binance — зеркало выключено", flush=True)
        return None
    scale, auto = scale_from_env("BINANCE")
    return Mirror(state_dir, key, sec, base, scale, auto=auto)


def from_env(state_dir: Path) -> MirrorSet | None:
    """Счета включаются сами, когда на сервере есть ключи (tradebot-key binance / alpaca_crypto) и MIRROR не off."""
    if os.getenv("MIRROR", "on").lower() in ("off", "no", "0"):
        return None
    ms = []
    b = _binance_from_env(state_dir)
    if b is not None:
        ms.append(b)
    try:                                         # 03.12: демо Bybit (аккаунт Станислава, режим Demo Trading)
        from .bybit_mirror import from_env as _byb
        y = _byb(state_dir)
    except Exception as e:  # noqa: BLE001
        print(f"mirror: bybit не запущен: {e}", flush=True)
        y = None
    if y is not None:
        ms.append(y)
    try:
        from .alpaca_mirror import from_env as _alp
        a = _alp(state_dir)
    except Exception as e:  # noqa: BLE001 — второй счёт не должен ронять запуск
        print(f"mirror: alpaca_crypto не запущен: {e}", flush=True)
        a = None
    if a is not None:
        ms.append(a)
    if not ms:
        return None
    for m in ms:
        m.start()
    return MirrorSet(ms)
