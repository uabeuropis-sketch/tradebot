"""Капсула «фандинг и базис» отдельной службой (04.12.2026, Станислав: «остальные виды торговли на Bybit — фандинг и
т.д. — запускаешь параллельно?» и «чтобы это не было шумом и не убило модель: параллельно, кодом, аккуратно»).

Как у фондов → что даёт наша скорость → наш гибрид:
  * cash-and-carry (Ethena, базисные фонды, Jump/Wintermute): спот в лонг + бессрочный фьючерс в шорт на ту же сумму,
    доход — фандинг, цена гасится. Фонды смотрят на фандинг раз в расчёт (8 ч) и держат неделями.
    Скорость: раз в минуту ОДНИМ запросом видим прогноз фандинга по всем перпам Bybit; выходим в ту же минуту, когда
    прогноз ушёл в минус, а не после двух расчётов. Гибрид `carry_cash`.
  * разброс фандинга («фактор кэрри», AQR/Koijen «Carry»): перп/перп, шорт монет с самым высоким фандингом, лонг с
    самым низким, ноги выровнены по бете к BTC. Пересмотр раз в минуту по прогнозу, стоп ноги −8% (золотое правило).
    Гибрид `carry_disp` (кандидат в рукав ядра основного, долю даёт ветка загрузки через regime_book).
Изоляция (просьба «не шуметь»): своя служба `tradebot-carry`, свой бюджет `CARRY_CAPITAL`, торговый цикл ядра её не
ждёт и не видит; в Telegram — ничего, кроме красного (стоп капсулы); итог — строка в отчётах (carry/status.json).
Законы: стоп у каждой ноги; день −3% → новых входов нет; капсула −5% от пика → размер вдвое, −7,5% → всё закрыть и
пауза 7 дней (crane). Только демо: живых адресов исполнения в модуле нет.

  * календарный базис (05.12, CME-basis хедж-фондов, базисные фонды): спот лонг + СРОЧНЫЙ фьючерс шорт, разница
    фиксируется при входе и не зависит от фандинга — работа капсуле, когда фандинг мейджоров ниже порога кэрри.
    Фонды держат до экспирации. Скорость: раз в минуту видим все срочные Bybit, входим, когда годовой базис после
    комиссий ≥ CARRY_BASIS_ENTER, и выходим раньше, когда забрали ≥75% базиса, — капитал сразу снова в работе.
    Гибрид `carry_basis`. Исполнение — только срочные USDC (срочные USDT закроет сверка зеркала основного).

Сейчас книга виртуальная на настоящих ценах и фандинге Bybit (bid/ask, комиссии Bybit). Исполнение на демо Bybit —
после проверки демо (`probe`): спот-нога — спот Bybit, шорт — USDC-перп (settleCoin USDC: сверка зеркала основного
трогает только USDT-позиции и не закроет наши). docs/CARRY_RU.md.
"""
from __future__ import annotations

import csv
import json
import math
import os
import time
from pathlib import Path

from . import pauses

PUBLIC_URL = "https://api.bybit.com"
DEMO_URL = "https://api-demo.bybit.com"
YEAR_H = 24 * 365
MIN_AGE_D = 30            # как у разведки (hunt.MIN_AGE_D): монета на бирже не меньше 30 дней

# Комиссии Bybit (не VIP), доля номинала за сторону
FEE_SPOT = float(os.getenv("CARRY_FEE_SPOT", "0.001"))
FEE_PERP_MAKER = float(os.getenv("CARRY_FEE_PERP", "0.0002"))
FEE_PERP_TAKER = 0.00055

MEMES = {"PEPE", "WIF", "BONK", "FLOKI", "SHIB", "DOGS", "MEME", "BOME", "TURBO", "NEIRO", "PNUT", "MOODENG", "POPCAT",
         "BRETT", "GOAT", "TRUMP", "PENGU", "FARTCOIN", "SPX"}


def _f(x, d=0.0) -> float:
    try:
        v = float(x)
        return v if math.isfinite(v) else d
    except (TypeError, ValueError):
        return d


def env_on(name: str, default: str = "on") -> bool:
    return os.getenv(name, default).lower() in ("on", "yes", "1", "true")


# ---------------------------------------------------------------- рынок
class BybitMarket:
    """Публичные данные Bybit: все перпы USDT (прогноз фандинга, интервал, bid/ask, оборот) и спот одним запросом."""

    def __init__(self, session=None, base: str = PUBLIC_URL):
        import requests
        self.http = session or requests.Session()
        self.base = base

    def _get(self, path: str, params: dict) -> dict:
        r = self.http.get(self.base + path, params=params, timeout=15)
        d = r.json()
        if r.status_code != 200 or d.get("retCode", 0) != 0:
            raise RuntimeError(f"{r.status_code} {d.get('retCode')} {str(d.get('retMsg'))[:100]}")
        return d.get("result") or {}

    def snapshot(self) -> dict:
        lin = self._get("/v5/market/tickers", {"category": "linear"}).get("list", [])
        spot = self._get("/v5/market/tickers", {"category": "spot"}).get("list", [])
        return parse_snapshot(lin, spot)

    def launch_times(self) -> dict[str, float]:
        """Время листинга перпов USDT (instruments-info launchTime), монета → секунды."""
        out, cursor = {}, ""
        for _ in range(5):
            p = {"category": "linear", "limit": 1000}
            if cursor:
                p["cursor"] = cursor
            res = self._get("/v5/market/instruments-info", p)
            for i in res.get("list", []):
                sym = i.get("symbol", "")
                if sym.endswith("USDT") and i.get("contractType") == "LinearPerpetual":
                    out[sym[:-4]] = _f(i.get("launchTime")) / 1000
            cursor = res.get("nextPageCursor") or ""
            if not cursor:
                break
        return out

    def funding_history(self, sym: str, limit: int = 30) -> list[tuple[float, float]]:
        res = self._get("/v5/market/funding/history", {"category": "linear", "symbol": sym, "limit": limit})
        return sorted((_f(x.get("fundingRateTimestamp")) / 1000, _f(x.get("fundingRate"))) for x in res.get("list", []))

    def closes_4h(self, sym: str, n: int = 180) -> list[float]:
        res = self._get("/v5/market/kline", {"category": "linear", "symbol": sym, "interval": "240", "limit": n})
        return [_f(x[4]) for x in sorted(res.get("list", []), key=lambda x: int(x[0]))]


def parse_snapshot(lin: list, spot: list) -> dict:
    """{монета: {perp, bid, ask, mark, rate (прогноз за интервал), iv_h, next_t, turnover, spot_bid, spot_ask}}.
    Берём только USDT-перпы вида XXXUSDT (без 1000-множителей — у них и спот другой)."""
    sp = {}
    for s in spot:
        sym = s.get("symbol", "")
        if sym.endswith("USDT"):
            sp[sym[:-4]] = (_f(s.get("bid1Price")), _f(s.get("ask1Price")))
    out = {}
    for t in lin:
        sym = t.get("symbol", "")
        if not sym.endswith("USDT") or "-" in sym or sym[0].isdigit():
            continue
        c = sym[:-4]
        bid, ask = _f(t.get("bid1Price")), _f(t.get("ask1Price"))
        if bid <= 0 or ask <= 0 or t.get("fundingRate") in (None, ""):
            continue
        iv = _f(t.get("fundingIntervalHour"), 8.0) or 8.0
        row = {"perp": sym, "bid": bid, "ask": ask, "mark": _f(t.get("markPrice"), (bid + ask) / 2),
               "rate": _f(t.get("fundingRate")), "iv_h": iv, "next_t": _f(t.get("nextFundingTime")) / 1000,
               "turnover": _f(t.get("turnover24h"))}
        if c in sp and sp[c][0] > 0 and sp[c][1] > 0:
            row["spot_bid"], row["spot_ask"] = sp[c]
        out[c] = row
    for t in lin:                                   # срочные: BTCUSDT-26DEC26 (USDT) и BTC-26DEC26 (USDC)
        sym = t.get("symbol", "")
        if "-" not in sym:
            continue
        base, _, tail = sym.partition("-")
        settle = "USDT" if base.endswith("USDT") else "USDC"
        c = base[:-4] if settle == "USDT" else base
        bid, ask = _f(t.get("bid1Price")), _f(t.get("ask1Price"))
        exp = _f(t.get("deliveryTime")) / 1000 or exp_from(tail)
        if c not in out or bid <= 0 or ask <= 0 or not exp:
            continue
        out[c].setdefault("dated", []).append({"sym": sym, "settle": settle, "bid": bid, "ask": ask, "exp": exp,
                                               "mark": _f(t.get("markPrice"), (bid + ask) / 2)})
    return out


def exp_from(tail: str) -> float:
    """«26DEC26» → время экспирации (08:00 UTC), 0 — не разобрали."""
    import calendar
    try:
        d, mon, y = int(tail[:-5]), tail[-5:-2].upper(), 2000 + int(tail[-2:])
        m = [x.upper() for x in calendar.month_abbr].index(mon)
        return float(calendar.timegm((y, m, d, 8, 0, 0)))
    except (ValueError, IndexError):
        return 0.0


def ann(rate: float, iv_h: float) -> float:
    """Ставка за интервал → годовых."""
    return rate * YEAR_H / max(iv_h, 1.0)


# ---------------------------------------------------------------- книга
class CarryDesk:
    """Виртуальная книга двух рукавов на живых ценах Bybit. Шаг — раз в минуту (step)."""

    def __init__(self, folder: Path, market=None, capital: float | None = None, notify=None, executor=None):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.mkt = market
        self.notify = notify
        self.ex = executor                                   # carry_exec.CarryExec (демо Bybit) или None — виртуально
        self.need_exec = os.getenv("CARRY_EXEC", "off").lower() == "demo"
        cap = capital if capital is not None else _f(os.getenv("CARRY_CAPITAL", "10000"), 10000)
        self.enter_cash = _f(os.getenv("CARRY_CASH_ENTER", "0.15"), 0.15)       # годовых
        self.cash_n = int(_f(os.getenv("CARRY_CASH_N", "6"), 6))
        self.disp_k = int(_f(os.getenv("CARRY_DISP_K", "4"), 4))
        self.disp_keep = int(_f(os.getenv("CARRY_DISP_KEEP", "8"), 8))
        self.disp_gross = _f(os.getenv("CARRY_DISP_GROSS", "2.0"), 2.0)          # доля капитала рукава, обе стороны
        self.leg_stop = _f(os.getenv("CARRY_LEG_STOP", "0.08"), 0.08)
        self.min_turnover = _f(os.getenv("CARRY_MIN_TURNOVER", "20000000"), 2e7)
        self.b_turnover = _f(os.getenv("CARRY_B_TURNOVER", "50000000"), 5e7)
        self.split = {"cash": _f(os.getenv("CARRY_SHARE_CASH", "0.5"), 0.5)}
        self.split["disp"] = 1 - self.split["cash"]
        self.split["basis"] = _f(os.getenv("CARRY_SHARE_BASIS", "1.0"), 1.0)
        self.enter_basis = _f(os.getenv("CARRY_BASIS_ENTER", "0.08"), 0.08)    # годовых после комиссий туда-обратно
        self.basis_n = int(_f(os.getenv("CARRY_BASIS_N", "4"), 4))
        self.basis_take = _f(os.getenv("CARRY_BASIS_TAKE", "0.75"), 0.75)      # забрали эту долю базиса — выходим
        self.st = {"capital": cap, "cash": 0.0, "peak": cap, "day": "", "day_eq": cap, "paused_until": 0.0,
                   "half": False, "pos": {}, "fund_hist": {}, "betas": {}, "last_settle": {}, "n_trades": 0,
                   "fees": 0.0, "funding": 0.0, "made": time.time()}
        self.snap: dict = {}
        self.now = time.time()
        self.last_err = ""
        self._load()

    # ---------- состояние
    def _load(self) -> None:
        p = self.dir / "state.json"
        if p.exists():
            try:
                self.st.update(json.loads(p.read_text()))
            except (OSError, ValueError):
                pass

    def save(self) -> None:
        p = self.dir / "state.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.st, ensure_ascii=False))
        tmp.replace(p)

    # ---------- данные
    def _record_funding(self, now: float) -> None:
        """Когда прошло время расчёта — последний прогноз монеты стал фактом: пишем в историю (последние ~3 суток)."""
        fh, last = self.st["fund_hist"], self.st["last_settle"]
        for c, r in self.snap.items():
            prev = last.get(c)
            h = fh.setdefault(c, [])
            if prev and now >= prev[0] > 0 and (not h or h[-1][0] < prev[0]):
                h.append([prev[0], prev[1], r["iv_h"]])
                del h[:-80]
            if not prev or r["next_t"] > prev[0] or now < prev[0]:
                last[c] = [r["next_t"], r["rate"]]

    def warm(self, coins: list[str]) -> int:
        """Подтянуть историю фандинга с биржи для монет без неё (после старта)."""
        n = 0
        for c in coins:
            if len(self.st["fund_hist"].get(c, [])) >= 6 or c not in self.snap:
                continue
            try:
                hist = self.mkt.funding_history(self.snap[c]["perp"], 30)
            except Exception as e:  # noqa: BLE001
                self.last_err = f"история {c}: {e}"[:200]
                continue
            self.st["fund_hist"][c] = [[t, r, self.snap[c]["iv_h"]] for t, r in hist]
            n += 1
        return n

    def avg_ann(self, c: str, now: float, hours: float) -> tuple[float | None, int]:
        xs = [ann(r, iv) for t, r, iv in self.st["fund_hist"].get(c, []) if now - t <= hours * 3600]
        return (sum(xs) / len(xs) if xs else None), len(xs)

    def universe(self) -> list[str]:
        return [c for c, r in self.snap.items()
                if r["turnover"] >= self.min_turnover and c not in MEMES and (r["ask"] - r["bid"]) / r["bid"] < 0.0015]

    def tier(self, c: str, now: float | None = None) -> str:
        """Уровень монеты для кэрри (как у базисных фондов: основной объём — мейджоры). A — список riskdial.TIER_A,
        C — riskdial.TIER_C, TradFi-перпы, листинг моложе 30 дней или неизвестен; остальное B."""
        from . import riskdial, tradfi
        try:
            if tradfi.market_of(c) != "crypto":
                return "C"
        except Exception:  # noqa: BLE001
            pass
        t = riskdial.tier(None, c)
        if t != "B":
            return t
        launch = self.st.get("launch", {}).get(c)
        if not launch or (now or self.now) - launch < MIN_AGE_D * 86400:
            return "C"
        return "B"

    # Жёсткие причины: монета вне вселенной кэрри — выходим и не входим. Мягкие: только не входим (держим, гистерезис).
    HARD = ("монеты нет в данных", "нет спота", "монета уровня C", "мемкоин", "нет пары на демо")

    def eligible(self, c: str) -> tuple[str, str, str]:
        """ЕДИНСТВЕННЫЙ владелец вселенной кэрри для входа И выхода (04.12, после FIGHT: вход и выход фильтровали
        по-разному). Возвращает (вердикт, причина, уровень): «enter» — можно входить; «hold» — новую не открываем,
        открытую держим (мягкое: оборот, спред, базис — как у фондов, порог входа строже порога выхода);
        «out» — монета вне вселенной: открытую закрываем, новую не открываем. Других фильтров вселенной в рукаве нет
        (сторож test_carry_universe_single_owner)."""
        r = self.snap.get(c)
        if not r:                                   # пустой ответ биржи — сбой данных, а не выход монеты
            return ("out" if self.snap else "hold"), "монеты нет в данных", ""
        if not r.get("spot_bid"):
            alive = any(x.get("spot_bid") for x in self.snap.values())
            return ("out" if alive else "hold"), "нет спота", ""
        if c in MEMES:
            return "out", "мемкоин", ""
        t = self.tier(c)
        if t == "C":
            return "out", "монета уровня C (мелкая, новая или TradFi)", t
        if self.ex and not self.ex.supports(c):                         # на демо: только где есть спот и USDC-перп
            return "out", "нет пары на демо (спот + USDC-перп)", t
        if r["turnover"] < self.min_turnover:
            return "hold", "оборот ниже порога кэрри", t
        if t == "B" and r["turnover"] < self.b_turnover:
            return "hold", "оборот мал для уровня B", t
        if (r["ask"] - r["bid"]) / r["bid"] >= 0.0015:
            return "hold", "спред перпа ≥ 0,15%", t
        mid_s = (r["spot_bid"] + r["spot_ask"]) / 2
        if abs(r["mark"] / mid_s - 1) > 0.005:
            return "hold", "перп и спот разошлись > 0,5%", t
        return "enter", t, t

    def beta(self, c: str, now: float) -> float:
        b = self.st["betas"].get(c)
        if b and now - b[0] < 12 * 3600:
            return b[1]
        val = 1.0
        try:
            if self.mkt and c != "BTC" and "BTC" in self.snap:
                x, y = self.mkt.closes_4h(self.snap[c]["perp"]), self.mkt.closes_4h(self.snap["BTC"]["perp"])
                m = min(len(x), len(y))
                rx = [x[i] / x[i - 1] - 1 for i in range(len(x) - m + 1, len(x)) if x[i - 1] > 0]
                ry = [y[i] / y[i - 1] - 1 for i in range(len(y) - m + 1, len(y)) if y[i - 1] > 0]
                m = min(len(rx), len(ry))
                if m > 60:
                    rx, ry = rx[-m:], ry[-m:]
                    mx, my = sum(rx) / m, sum(ry) / m
                    vy = sum((v - my) ** 2 for v in ry)
                    if vy > 0:
                        val = min(3.0, max(0.3, sum((a - mx) * (b_ - my) for a, b_ in zip(rx, ry)) / vy))
        except Exception as e:  # noqa: BLE001
            self.last_err = f"бета {c}: {e}"[:200]
        self.st["betas"][c] = [now, val]
        return val

    # ---------- оценка
    def _fut(self, c: str, sym: str | None) -> dict | None:
        r = self.snap.get(c) or {}
        return next((d for d in r.get("dated", []) if d["sym"] == sym), None)

    def _px(self, c: str, leg: str, side: int, exit_: bool = False, sym: str | None = None,
            exp: float = 0.0) -> float | None:
        """Цена исполнения: покупка по ask, продажа по bid (честно, без надежды на мейкер-заливку)."""
        r = self.snap.get(c)
        if not r:
            return None
        buy = (side > 0) != exit_
        if leg == "spot":
            return r.get("spot_ask") if buy else r.get("spot_bid")
        if leg == "fut":
            d = self._fut(c, sym)
            if d:
                return d["ask"] if buy else d["bid"]
            if exp and self.now >= exp and r.get("spot_bid"):           # исполнен: расчёт по споту
                return (r["spot_bid"] + r["spot_ask"]) / 2
            return None
        return r["ask"] if buy else r["bid"]

    def _mark(self, c: str, leg: str, sym: str | None = None, exp: float = 0.0) -> float | None:
        r = self.snap.get(c)
        if not r:
            return None
        if leg == "spot":
            return (r["spot_bid"] + r["spot_ask"]) / 2 if r.get("spot_bid") else None
        if leg == "fut":
            d = self._fut(c, sym)
            if d:
                return d["mark"]
            return self._px(c, "fut", 1, sym=sym, exp=exp)
        return r["mark"]

    @staticmethod
    def _fee(leg: str) -> float:
        return FEE_SPOT if leg == "spot" else (FEE_PERP_TAKER if leg == "fut" else FEE_PERP_MAKER)

    def open_pnl(self) -> float:
        s = 0.0
        for p in self.st["pos"].values():
            for lg in p["legs"]:
                m = self._mark(p["coin"], lg["leg"], lg.get("sym"), lg.get("exp", 0.0)) or lg["px"]
                s += lg["side"] * lg["qty"] * (m - lg["px"])
        return s

    def equity(self) -> float:
        return self.st["capital"] + self.st["cash"] + self.open_pnl()

    # ---------- сделки
    def _log(self, now: float, sleeve: str, coin: str, action: str, usd: float, pnl: float, why: str) -> None:
        p = self.dir / "trades.csv"
        new = not p.exists()
        with p.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(["time_utc", "sleeve", "coin", "action", "usd", "pnl", "equity", "why"])
            w.writerow([time.strftime("%Y-%m-%d %H:%M", time.gmtime(now)), sleeve, coin, action, round(usd, 2),
                        round(pnl, 2), round(self.equity(), 2), why])

    def _open(self, now, sleeve, coin, legs: list[tuple], why: str, extra: dict | None = None) -> bool:
        """legs: (нога spot|perp|fut, сторона ±1, номинал $[, символ срочного]). Комиссии сразу в кэш."""
        out = []
        fee = 0.0
        fsym = None
        for leg, side, usd, *rest in legs:
            sym = rest[0] if rest else None
            d = self._fut(coin, sym) if leg == "fut" else None
            px = self._px(coin, leg, side, sym=sym)
            if not px or usd <= 0 or (leg == "fut" and not d):
                return False
            r = self.snap[coin]
            out.append({"leg": leg, "side": side, "qty": usd / px, "px": px, "usd": usd,
                        **({"next_t": r["next_t"], "rate": r["rate"]} if leg == "perp" else {}),
                        **({"sym": sym, "exp": d["exp"], "settle": d["settle"]} if d else {})})
            fee += usd * self._fee(leg)
            fsym = sym or fsym
        key = f"{sleeve}:{coin}"
        info = None
        virt = False
        if self.ex and sleeve == "cash":
            info = self.ex.open(coin, legs[0][2], self.snap[coin]["mark"])
            if not info:
                return False
        elif self.ex and sleeve == "basis":
            if self.ex.has(fsym):                                       # срочный USDC на демо — исполняем
                info = self.ex.open(coin, legs[0][2], self.snap[coin]["mark"], sym=fsym)
                if not info:
                    return False
            else:                                                       # нет на демо — только книга (видно в статусе)
                virt = True
        self.st["pos"][key] = {"sleeve": sleeve, "coin": coin, "legs": out, "t0": now, "got": 0.0, "fee": fee,
                               **(extra or {})}
        if info:
            self.st["pos"][key]["ex"] = info
        if virt:
            self.st["pos"][key]["virt"] = True
        self.st["cash"] -= fee
        self.st["fees"] += fee
        self.st["n_trades"] += 1
        self._log(now, sleeve, coin, "open", sum(x[2] for x in legs), -fee, why)
        return True

    def _close(self, now, key: str, why: str) -> float:
        p = self.st["pos"][key]
        if p.get("ex"):
            if not self.ex:
                return 0.0                                   # биржа не на связи — повторим через минуту
            try:
                self.ex.close(p["coin"], p["ex"], why)
            except Exception as e:  # noqa: BLE001 — позиция остаётся в книге, повтор в следующую минуту
                self.last_err = f"выход {p['coin']} на демо: {e}"[:200]
                return 0.0
        self.st["pos"].pop(key)
        pnl, fee = 0.0, 0.0
        for lg in p["legs"]:
            px = self._px(p["coin"], lg["leg"], lg["side"], exit_=True, sym=lg.get("sym"),
                          exp=lg.get("exp", 0.0)) or lg["px"]
            pnl += lg["side"] * lg["qty"] * (px - lg["px"])
            fee += lg["qty"] * px * self._fee(lg["leg"])
        self.st["cash"] += pnl - fee
        self.st["fees"] += fee
        net = pnl - fee + p["got"] - p["fee"]
        self._log(now, p["sleeve"], p["coin"], "close", sum(lg["usd"] for lg in p["legs"]), net,
                  f"{why}; фандинг ${p['got']:.2f}, комиссии ${p['fee'] + fee:.2f}")
        return net

    def _accrue(self, now: float) -> None:
        """Фандинг в момент расчёта: перп-нога в лонг платит ставку × номинал, в шорт получает. Ставка — последний
        прогноз биржи перед расчётом (он и становится фактом)."""
        for p in self.st["pos"].values():
            r = self.snap.get(p["coin"])
            if not r:
                continue
            for lg in p["legs"]:
                if lg["leg"] != "perp":
                    continue
                due = lg.get("next_t", 0)
                if due and now >= due:
                    got = -lg["side"] * lg["qty"] * r["mark"] * lg.get("rate", 0.0)
                    p["got"] += got
                    self.st["cash"] += got
                    self.st["funding"] += got
                    lg["next_t"] = r["next_t"] if r["next_t"] > due else due + 3600 * r["iv_h"]
                    lg["rate"] = r["rate"]
                elif r["next_t"] == due or not due:
                    lg["next_t"], lg["rate"] = r["next_t"], r["rate"]

    # ---------- рукава
    def _sleeve_cap(self, sleeve: str) -> float:
        k = 0.5 if self.st.get("half") else 1.0
        return max(self.equity(), 0.0) * self.split[sleeve] * k

    def _free(self) -> float:
        """Свободный капитал капсулы под новые пары: 75% счёта (спот целиком + маржа шорта) минус уже купленный спот.
        Рукава делят один капитал — перелив туда, где есть сигнал (законы перелива 04.12)."""
        k = 0.5 if self.st.get("half") else 1.0
        used = sum(lg["usd"] for p in self.st["pos"].values() for lg in p["legs"] if lg["leg"] == "spot")
        return max(self.equity() * 0.75 * k - used, 0.0)

    def basis_board(self, now: float) -> list[dict]:
        """Все срочные монет вселенной: годовой базис после комиссий туда-обратно, лучший контракт монеты первым."""
        fee_rt = 2 * (FEE_SPOT + FEE_PERP_TAKER)
        out = []
        for c, r in self.snap.items():
            if not r.get("dated") or not r.get("spot_ask"):
                continue
            for d in r["dated"]:
                left = (d["exp"] - now) / 86400
                if left <= 0:
                    continue
                b = d["bid"] / r["spot_ask"] - 1
                out.append({"coin": c, "sym": d["sym"], "settle": d["settle"], "days": round(left, 1),
                            "basis": b, "net_ann": (b - fee_rt) * 365 / left,
                            "spread": (d["ask"] - d["bid"]) / d["bid"],
                            "demo": bool(self.ex and self.ex.has(d["sym"]))})
        return sorted(out, key=lambda x: -x["net_ann"])

    def _basis_sleeve(self, now: float, can_open: bool) -> None:
        """Календарный базис: спот лонг + срочный шорт. Вселенная — eligible (тот же владелец, что у кэрри)."""
        for key in [k for k, p in self.st["pos"].items() if p["sleeve"] == "basis"]:
            p = self.st["pos"][key]
            c = p["coin"]
            fut = next(lg for lg in p["legs"] if lg["leg"] == "fut")
            r = self.snap.get(c) or {}
            d = self._fut(c, fut["sym"])
            left = (fut["exp"] - now) / 86400
            verdict, u_why, _ = self.eligible(c)
            why = None
            if verdict == "out":
                why = u_why
            elif left <= 1:
                why = f"до экспирации {left * 24:.0f} ч — закрываем до поставки"
            elif d and r.get("spot_bid"):
                cur = d["ask"] / r["spot_bid"] - 1                             # базис при выходе (откуп по ask)
                if cur <= (1 - self.basis_take) * p.get("b0", fut["px"] / p["legs"][0]["px"] - 1):
                    why = f"базис сжался до {cur:+.2%}: забрали ≥{self.basis_take:.0%} — капитал снова в работу"
                elif d["mark"] >= fut["px"] * 1.20:
                    why = "цена +20% от входа: страховка шорт-ноги от ликвидации"
            if why:
                self._close(now, key, f"базис: выход — {why}")
        if not can_open:
            return
        held = {p["coin"] for p in self.st["pos"].values() if p["sleeve"] == "basis"}
        room = self.basis_n - len(held)
        if room <= 0:
            return
        best: dict[str, dict] = {}
        tiers = {}
        for x in self.basis_board(now):
            c = x["coin"]
            if c in held or not (7 <= x["days"] <= 200) or x["spread"] > 0.002 or x["net_ann"] < self.enter_basis:
                continue
            if self.need_exec and x["settle"] != "USDC":
                # на демо исполняем только USDC; USDT-срочный — только книгой, если USDC-контракта у монеты нет
                if any(y["coin"] == c and y["settle"] == "USDC" for y in self.basis_board(now)):
                    continue
            verdict, _, tiers[c] = self.eligible(c)
            if verdict != "enter":
                continue
            cur = best.get(c)
            if cur is None or (x["demo"], x["net_ann"]) > (cur["demo"], cur["net_ann"]):
                best[c] = x
        slot = max(self.equity(), 0.0) * 0.75 * self.split["basis"] / max(self.basis_n, 1) * \
            (0.5 if self.st.get("half") else 1.0)
        for x in sorted(best.values(), key=lambda x: -x["net_ann"])[:room]:
            usd = min(slot * (1.0 if tiers[x["coin"]] == "A" else 0.5), self._free())
            if usd < 20:
                break
            self._open(now, "basis", x["coin"], [("spot", 1, usd), ("fut", -1, usd, x["sym"])],
                       f"базис: спот лонг + {x['sym']} шорт, {x['days']:.0f} дн., базис {x['basis']:+.2%}, "
                       f"годовых после комиссий {x['net_ann']:+.1%}" + ("" if x["demo"] else " (только книга)"),
                       extra={"b0": x["basis"]})

    def _cash_sleeve(self, now: float, can_open: bool) -> None:
        ex = self.enter_cash / 3
        for key in [k for k, p in self.st["pos"].items() if p["sleeve"] == "cash"]:
            c = self.st["pos"][key]["coin"]
            r = self.snap.get(c)
            a24, n24 = self.avg_ann(c, now, 24)
            pred = ann(r["rate"], r["iv_h"]) if r else 0.0
            p = self.st["pos"][key]
            perp = next(lg for lg in p["legs"] if lg["leg"] == "perp")
            m = r["mark"] if r else perp["px"]
            why = None
            verdict, u_why, _ = self.eligible(c)
            if verdict == "out":
                why = u_why
            elif pred < 0 and (a24 is not None and a24 < ex):           # скорость: прогноз в минусе — выходим сейчас
                why = f"прогноз фандинга {pred:+.0%} годовых и сутки {a24:+.0%}"
            elif a24 is not None and n24 >= 2 and a24 < ex and pred < ex:
                why = f"фандинг за сутки {a24:+.0%} < {ex:.0%}"
            elif m >= perp["px"] * 1.20:                                # шорт-нога: до ликвидации при плече 3 ещё ~13%
                why = "цена +20% от входа: страховка шорт-ноги от ликвидации"
            if why:
                self._close(now, key, f"кэрри: выход — {why}")
        if not can_open:
            return
        held = [p for p in self.st["pos"].values() if p["sleeve"] == "cash"]
        room = self.cash_n - len(held)
        if room <= 0:
            return
        cand = []
        tiers = {}
        for c in list(self.snap):
            r = self.snap[c]
            verdict, _, tiers[c] = self.eligible(c)
            if f"cash:{c}" in self.st["pos"] or verdict != "enter":
                continue
            a72, n72 = self.avg_ann(c, now, 72)
            pred = ann(r["rate"], r["iv_h"])
            if a72 is not None and n72 >= 6 and a72 >= self.enter_cash and pred >= self.enter_cash:
                cand.append((a72, c))
        cap = self._sleeve_cap("cash")
        usd = cap * 0.75 / self.cash_n                                   # спот целиком + маржа шорта при плече 3
        for a72, c in sorted(cand, reverse=True)[:room]:
            k = 1.0 if tiers[c] == "A" else 0.5                      # B — половина (гэп и делистинг)
            if self._free() < usd * k:                                   # перелив: фандинг ≥ порога важнее базиса
                worst = min((p for p in self.st["pos"].values() if p["sleeve"] == "basis"),
                            key=lambda p: p.get("b0", 0.0), default=None)
                if worst:
                    self._close(now, f"basis:{worst['coin']}", f"базис: перелив капитала в кэрри {c} ({a72:+.0%})")
            if self._free() < usd * k * 0.5:
                break
            self._open(now, "cash", c, [("spot", 1, min(usd * k, self._free())), ("perp", -1, min(usd * k, self._free()))],
                       f"кэрри: спот лонг + перп шорт, фандинг 3 дня {a72:+.0%} годовых, прогноз "
                       f"{ann(self.snap[c]['rate'], self.snap[c]['iv_h']):+.0%}")

    def _disp_sleeve(self, now: float, can_open: bool) -> None:
        score = {}
        for c in self.universe():
            a72, n72 = self.avg_ann(c, now, 72)
            if a72 is None or n72 < 6:
                continue
            r = self.snap[c]
            score[c] = 0.5 * a72 + 0.5 * ann(r["rate"], r["iv_h"])       # история + прогноз (скорость)
        mine = {k: p for k, p in self.st["pos"].items() if p["sleeve"] == "disp"}
        # стоп ноги и выход из восьмёрки
        order = sorted(score, key=lambda c: score[c])
        lo_keep, hi_keep = set(order[: self.disp_keep]), set(order[-self.disp_keep:])
        for key, p in mine.items():
            lg = p["legs"][0]
            m = self._mark(p["coin"], "perp") or lg["px"]
            move = lg["side"] * (m / lg["px"] - 1)
            why = None
            if move <= -self.leg_stop:
                why = f"стоп ноги {move:+.1%}"
            elif lg["side"] > 0 and p["coin"] not in lo_keep:
                why = "фандинг больше не в нижней восьмёрке"
            elif lg["side"] < 0 and p["coin"] not in hi_keep:
                why = "фандинг больше не в верхней восьмёрке"
            if why:
                self._close(now, key, f"разброс фандинга: выход — {why}")
                self.st.setdefault("disp_cool", {})[p["coin"]] = pauses.until(now)   # 04.12: было 8 ч, паузы ≤ 1 мин
        if not can_open or len(score) < 2 * self.disp_k + 2:
            return
        cool = self.st.setdefault("disp_cool", {})
        mine = {p["coin"]: p for p in self.st["pos"].values() if p["sleeve"] == "disp"}
        longs = [c for c, p in mine.items() if p["legs"][0]["side"] > 0]
        shorts = [c for c, p in mine.items() if p["legs"][0]["side"] < 0]
        add_l = [c for c in order if c not in mine and cool.get(c, 0) < now][: max(0, self.disp_k - len(longs))]
        add_s = [c for c in reversed(order) if c not in mine and c not in add_l and cool.get(c, 0) < now][
            : max(0, self.disp_k - len(shorts))]
        if not add_l and not add_s:
            return
        side_usd = self._sleeve_cap("disp") * self.disp_gross / 2 / self.disp_k
        bl = sum(self.beta(c, now) for c in longs + add_l) or 1.0
        bs = sum(self.beta(c, now) for c in shorts + add_s) or 1.0
        kl, ks = min(1.0, bs / bl), min(1.0, bl / bs)                    # ногу с большей бетой уменьшаем
        for c in add_l:
            self._open(now, "disp", c, [("perp", 1, side_usd * kl)],
                       f"разброс фандинга: лонг перпа, фандинг {score[c]:+.0%} годовых (нижние {self.disp_k})")
        for c in add_s:
            self._open(now, "disp", c, [("perp", -1, side_usd * ks)],
                       f"разброс фандинга: шорт перпа, фандинг {score[c]:+.0%} годовых (верхние {self.disp_k})")

    # ---------- законы
    def _laws(self, now: float) -> bool:
        """Дневной −3%, стоп капсулы −5% / −7,5% от пика. Возвращает «можно открывать»."""
        eq = self.equity()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if self.st["day"] != day:
            self.st["day"], self.st["day_eq"] = day, eq
        self.st["peak"] = max(self.st["peak"], eq)
        dd = eq / self.st["peak"] - 1 if self.st["peak"] else 0.0
        if dd <= -0.075 and self.st["pos"]:
            for key in list(self.st["pos"]):
                self._close(now, key, "стоп-кран капсулы −7,5% от пика")
            self.st["paused_until"] = now + 7 * 86400
            self.st["peak"] = self.equity()
            if self.notify:
                self.notify(f"🔴 Кэрри: стоп-кран капсулы −7,5% от пика, всё закрыто, пауза 7 дней. Счёт ${self.equity():,.0f}")
        self.st["half"] = dd <= -0.05
        day_ok = eq / self.st["day_eq"] - 1 > -0.03 if self.st["day_eq"] else True
        exec_ok = self.ex is not None or not self.need_exec   # исполнение на демо задумано, но не на связи — не входим
        return day_ok and exec_ok and now >= self.st["paused_until"] and env_on("CARRY_OPEN", "on")

    # ---------- шаг
    def step(self, now: float | None = None) -> None:
        now = now or time.time()
        self.now = now
        try:
            self.snap = self.mkt.snapshot()
        except Exception as e:  # noqa: BLE001
            self.last_err = f"рынок: {e}"[:200]
            self.write_status(now)
            return
        self._record_funding(now)
        self._accrue(now)
        if self.ex:
            book = {k: {"coin": p["coin"], **p["ex"]} for k, p in self.st["pos"].items() if p.get("ex")}
            for k in self.ex.reconcile(book):
                if k in self.st["pos"]:
                    self._close(now, k, "шорта на бирже нет (стоп у биржи) — спот продан")
        if hasattr(self.mkt, "launch_times") and now - self.st.get("launch_t", 0) > 12 * 3600:
            try:
                lt = self.mkt.launch_times()
                if lt:                                  # пустой список не превращает все монеты в C (и не закрывает их)
                    self.st["launch"] = lt
                    self.st["launch_t"] = now
            except Exception as e:  # noqa: BLE001 — нет списка: все не-A монеты считаются C (строже)
                self.last_err = f"листинги: {e}"[:200]
        if not self.st.get("warmed") or now - self.st.get("warmed", 0) > 6 * 3600:
            uni = sorted(self.universe(), key=lambda c: -self.snap[c]["turnover"])[:80]
            self.warm(uni)
            self.st["warmed"] = now
        can_open = self._laws(now)
        if env_on("CARRY_CASH"):
            self._cash_sleeve(now, can_open)
        if env_on("CARRY_DISP"):
            self._disp_sleeve(now, can_open)
        if env_on("CARRY_BASIS"):
            self._basis_sleeve(now, can_open)
        self.save()
        self.write_status(now)

    def status(self, now: float | None = None) -> dict:
        now = now or time.time()
        eq = self.equity()
        legs = [(p["coin"], lg) for p in self.st["pos"].values() for lg in p["legs"]]
        gross = sum(lg["qty"] * (self._mark(c, lg["leg"], lg.get("sym"), lg.get("exp", 0.0)) or lg["px"]) for c, lg in legs)
        net_beta = sum(lg["side"] * lg["qty"] * (self._mark(c, lg["leg"], lg.get("sym"), lg.get("exp", 0.0)) or lg["px"]) *
                       (1.0 if c == "BTC" else self.st["betas"].get(c, [0, 1.0])[1]) for c, lg in legs)
        top = sorted(((ann(r["rate"], r["iv_h"]), c) for c, r in self.snap.items() if c in set(self.universe())),
                     reverse=True)
        return {"time_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime(now)), "equity": round(eq, 2),
                "capital": self.st["capital"], "pnl_pct": round(100 * (eq / self.st["capital"] - 1), 3),
                "peak_dd_pct": round(100 * (eq / self.st["peak"] - 1), 2), "half": self.st.get("half"),
                "paused": now < self.st["paused_until"], "positions": len(self.st["pos"]),
                "by_sleeve": {s: sum(1 for p in self.st["pos"].values() if p["sleeve"] == s) for s in ("cash", "disp", "basis")},
                "book_only": sum(1 for p in self.st["pos"].values() if p.get("virt")),
                "gross_pct": round(100 * gross / eq, 1) if eq else 0, "net_beta_pct": round(100 * net_beta / eq, 1) if eq else 0,
                "funding_usd": round(self.st["funding"], 2), "fees_usd": round(self.st["fees"], 2),
                "trades": self.st["n_trades"], "universe": len(self.universe()),
                "top_funding": [[c, round(100 * a, 1)] for a, c in top[:5]],
                "bottom_funding": [[c, round(100 * a, 1)] for a, c in top[-5:]],
                "basis_board": [[x["coin"], x["sym"], x["days"], round(100 * x["net_ann"], 1), x["demo"]]
                                for x in self.basis_board(now)[:8]],
                "basis_enter_pct": round(100 * self.enter_basis, 1),
                "exec": ("demo" if self.ex else ("ждёт связи с демо" if self.need_exec else "виртуально")),
                "error": self.last_err}

    def write_status(self, now: float | None = None) -> None:
        s = self.status(now)
        (self.dir / "status.json").write_text(json.dumps(s, ensure_ascii=False, indent=1))

    def text(self) -> str:
        s = self.status()
        return (f"Кэрри: счёт ${s['equity']:,.0f} ({s['pnl_pct']:+.2f}%), позиций {s['positions']} "
                f"(кэрри {s['by_sleeve']['cash']}, базис {s['by_sleeve']['basis']}, разброс {s['by_sleeve']['disp']}), экспозиция {s['gross_pct']}%, "
                f"чистая бета {s['net_beta_pct']}%, фандинг ${s['funding_usd']:+.2f}, комиссии ${s['fees_usd']:.2f}")


# ---------------------------------------------------------------- проверка демо
def probe(folder: Path, orders: bool | None = None) -> dict:
    """Что принимает демо Bybit для капсулы: спот, USDC-перпы, срочные фьючерсы (и пробная заявка $10 туда-обратно,
    если CARRY_PROBE_ORDERS=on). Итог — carry/probe.json. Только адрес демо."""
    import hashlib
    import hmac

    import requests
    key, sec = os.getenv("BYBIT_DEMO_API_KEY", ""), os.getenv("BYBIT_DEMO_SECRET", "")
    orders = env_on("CARRY_PROBE_ORDERS", "on") if orders is None else orders
    http = requests.Session()
    rep: dict = {"time_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime()), "base": DEMO_URL}

    def req(method, path, params):
        ts, rw = str(int(time.time() * 1000)), "10000"
        if method == "GET":
            from urllib.parse import urlencode
            payload = urlencode(params)
            r = http.get(f"{DEMO_URL}{path}?{payload}", timeout=15, headers=_h(ts, rw, payload))
        else:
            payload = json.dumps(params, separators=(",", ":"))
            r = http.post(DEMO_URL + path, data=payload, timeout=15, headers=_h(ts, rw, payload))
        d = r.json()
        if d.get("retCode", 0) != 0:
            raise RuntimeError(f"{d.get('retCode')} {str(d.get('retMsg'))[:120]}")
        return d.get("result") or {}

    def _h(ts, rw, payload):
        sig = hmac.new(sec.encode(), (ts + key + rw + payload).encode(), hashlib.sha256).hexdigest()
        return {"X-BAPI-API-KEY": key, "X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": rw, "X-BAPI-SIGN": sig,
                "Content-Type": "application/json"}

    def check(name, fn):
        try:
            rep[name] = {"ok": True, **(fn() or {})}
        except Exception as e:  # noqa: BLE001
            rep[name] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}

    check("public", lambda: {"perps": len(BybitMarket(http).snapshot())})
    if not key or not sec:
        rep["keys"] = {"ok": False, "error": "нет BYBIT_DEMO_API_KEY"}
    else:
        def wallet():
            res = req("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
            a = (res.get("list") or [{}])[0]
            return {"equity": _f(a.get("totalEquity")), "coins": [c.get("coin") for c in a.get("coin", [])][:12]}
        check("wallet", wallet)
        check("spot_instruments", lambda: {"n": len(req("GET", "/v5/market/instruments-info",
                                                         {"category": "spot", "limit": 1000}).get("list", []))})

        def usdc():
            lst, cursor = [], ""
            for _ in range(5):                       # все страницы: срочные USDC бывают на второй
                p = {"category": "linear", "limit": 1000, **({"cursor": cursor} if cursor else {})}
                res = req("GET", "/v5/market/instruments-info", p)
                lst += res.get("list", [])
                cursor = res.get("nextPageCursor") or ""
                if not cursor:
                    break
            perps = [s["symbol"] for s in lst if s.get("settleCoin") == "USDC" and s.get("contractType") == "LinearPerpetual"]
            futs = [s["symbol"] for s in lst if s.get("contractType") == "LinearFutures"]
            usdc_f = [s["symbol"] for s in lst if s.get("contractType") == "LinearFutures" and s.get("settleCoin") == "USDC"]
            return {"usdc_perps": len(perps), "sample": perps[:8], "dated_futures": futs[:10],
                    "dated_total": len(futs), "usdc_dated": usdc_f[:40]}
        check("usdc_perps", usdc)
        if orders:
            def spot_order():
                r1 = req("POST", "/v5/order/create", {"category": "spot", "symbol": "BTCUSDT", "side": "Buy",
                                                      "orderType": "Market", "qty": "12", "marketUnit": "quoteCoin"})
                time.sleep(2)
                bal = req("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED", "coin": "BTC"})
                coins = (bal.get("list") or [{}])[0].get("coin", [])
                q = next((_f(c.get("walletBalance")) for c in coins if c.get("coin") == "BTC"), 0.0)
                out = {"buy_id": r1.get("orderId"), "btc_after": q}
                if q > 0:
                    sell = math.floor(min(q, 12 / 50000) * 1e6) / 1e6
                    if sell > 0:
                        r2 = req("POST", "/v5/order/create", {"category": "spot", "symbol": "BTCUSDT", "side": "Sell",
                                                              "orderType": "Market", "qty": f"{sell:.6f}"})
                        out["sell_id"] = r2.get("orderId")
                return out
            check("spot_order", spot_order)
    (Path(folder) / "probe.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    return rep
