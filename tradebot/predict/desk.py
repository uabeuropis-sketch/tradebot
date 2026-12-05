"""Капсула прогнозных рынков: контракты на события Kalshi на бумажном счёте Alpaca (04.12.2026).

Станислав 04.12 11:07 UTC: «все источники дополнительного дохода применяем, в том числе ситуативные — ставки, где ты
хорошо предсказываешь… но чтобы это не было шумом и не убило нашу модель: параллельно, кодом, аккуратно».

Как у лучших (маркет-мейкеры и квант-фонды на Kalshi/Polymarket — Susquehanna, Jump; исследование Bürgi, Deng, Whelan
2025 «Makers and Takers» по 300 тыс. рынков Kalshi):
  1. Ставка только там, где у нас есть МОДЕЛЬ вероятности, а не мнение. Наша сильная сторона — волатильность крипты:
     рынки «BTC/ETH выше K к сроку» — это бинарные опционы. Вероятность = логнормальная модель от реальной
     часовой волатильности за 7 дней (×1,15 на толстые хвосты — пессимист). Вход, если модель расходится с ценой
     ≥ 6 центов ПОСЛЕ комиссии $0,02 за контракт.
  2. Ловушка «дешёвых лотерей» (favorite–longshot bias): контракты дешевле 10 центов в среднем теряют больше 60%
     — их не покупаем никогда (цена входа 0,10–0,90).
  3. Размер — четверть Келли, не больше 1% капсулы на сделку, одно событие — одна позиция (страйки одного события
     связаны), на монету не больше EVENTS_COIN_CAP (15%) капсулы деньгами (05.12: было «3 события» — потолок
     6 ставок в день при цели 10). Риск ограничен уплаченной премией — это и есть стоп (как спред опционов).
  4. Выход: держим до исхода; продаём раньше, если рынок переплачивает (bid ≥ модель + 3 цента) или модель
     ушла против нас на 25 центов (модельный стоп).
  5. Калибровка — главное мерило: каждая ставка пишет прогноз и исход → Brier и log-loss (как у прогнозистов
     Metaculus/Good Judgment). Плохо откалиброванная модель — капсула сама ставит себя на паузу.

Изоляция (Станислав: «не шуметь и не убить модель»): своя служба tradebot-events (scripts/run_events.py, MemoryMax),
свой бумажный счёт (прежний Alpaca ~$10k, не счёт акций), свой капитал капсулы EVENTS_CAPITAL, свой стоп капсулы
−20% и дневной −$EVENTS_DAY_STOP, никаких вызовов из торгового цикла ядра, никаких тревог — только итог в вечернем
разборе (events.json). Падение службы ядро не задевает.
"""
from __future__ import annotations

import csv
import json
import math
import os
import time
from pathlib import Path

from .feeds import price, ts

FEE = 0.02                      # $ за контракт за сторону (Alpaca/Kalshi)
EDGE_MIN = 0.06                 # модель против цены после комиссии
TP_EDGE = 0.03                  # рынок переплачивает — фиксируем
MODEL_STOP = 0.25               # модель ушла против нас на 25 центов — выходим
PX_MIN, PX_MAX = 0.10, 0.90     # без «лотерей» и без «почти наверняка»
TAIL = 1.15                     # толстые хвосты крипты: σ × 1,15
T_MIN_H, T_MAX_H = 1.0, 48.0

# 05.12 (Станислав: «хотя бы 10 ставок в день, больше возможностей»): 10 — ЦЕЛЬ, не план. Слабыми не добираем —
# больше типов событий. Автопоиск крипто-серий Kalshi: только «цена к сроку» (бинарный опцион на закрытие), а не
# «коснётся/максимум/минимум» — у касания другая математика, модель закрытия там врёт.
BASE_SERIES = "KXBTCD:BTC,KXETHD:ETH,KXBTC:BTC,KXETH:ETH"
COIN_WORDS = {"bitcoin": "BTC", "ethereum": "ETH", "ether ": "ETH", "solana": "SOL", "xrp": "XRP", "ripple": "XRP",
              "dogecoin": "DOGE", "cardano": "ADA", "litecoin": "LTC", "bnb": "BNB", "avalanche": "AVAX",
              "chainlink": "LINK", "polkadot": "DOT", "shiba": "SHIB", "hyperliquid": "HYPE", "sui": "SUI"}
SKIP_WORDS = ("high", "low", "max", "min", "reach", "hit", "touch", "all-time", "ath", "dominance", "etf", "reserve",
              "market cap", "flip", "15 min", "15-min", "volatility", "gas", "fee", "halving", "airdrop", "listing",
              "up or down", "launch", "approval", "staking", "hack", "supply", "close above previous")
DISCOVER_H = 6
FOUND_VER = 2                   # поднять при смене фильтра серий: сервер пересоберёт список сразу, не через 6 ч
EDGE_PROVEN = 0.04              # порог перевеса у типа, где модель доказала точность лучше рынка
TYPE_MIN_N = 15                 # исходов на тип, после которых ему верим по его собственной калибровке
REENTRY_EXTRA = 2 * FEE         # повторный вход в событие, из которого вышли сегодня: перевес + двойная комиссия


SKIP_STEMS = ("hit", "reach", "touch", "high", "max", "min", "low", "peak", "bottom")   # и любые формы: hits, highest
SKIP_TICKER = ("HIT", "MAX", "MIN", "HIGH", "LOW", "ATH", "TOUCH", "REACH")


def coin_of_series(title: str, ticker: str = "") -> str:
    """Монета серии по названию или '' (не наш тип: касание, максимум, ETF и т.п.).
    05.12: первый живой поиск взял KXBTCHITBY («hits by» — касание): формы слов и тикер серии проверяются тоже."""
    import re
    t = f" {str(title or '').lower()} "
    if "price" not in t or any(re.search(rf"\b{re.escape(w)}\b", t) for w in SKIP_WORDS):
        return ""
    if any(re.search(rf"\b{w}", t) for w in SKIP_STEMS) or any(x in str(ticker or "").upper() for x in SKIP_TICKER):
        return ""
    for w, c in COIN_WORDS.items():
        if re.search(rf"\b{re.escape(w.strip())}\b", t):
            return c
    return ""


def series_of(ticker: str) -> str:
    return str(ticker or "").split("-")[0]


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def p_above(spot: float, k: float, sigma_y: float, t_y: float) -> float:
    """P(S_T > K) — логнормаль без сноса."""
    if spot <= 0 or k <= 0:
        return 0.5
    if t_y <= 0 or sigma_y <= 0:
        return 1.0 if spot > k else 0.0
    s = sigma_y * math.sqrt(t_y)
    return ncdf((math.log(spot / k) - 0.5 * s * s) / s)


def model_p(m: dict, spot: float, sigma_y: float, now: float) -> float | None:
    """Вероятность «да» по типу страйка рынка Kalshi."""
    t_y = (ts(m.get("close_time") or m.get("expiration_time")) - now) / (365 * 24 * 3600)
    st = str(m.get("strike_type") or "").lower()
    lo, hi = m.get("floor_strike"), m.get("cap_strike")
    sg = sigma_y * TAIL
    if st in ("greater", "greater_or_equal") and lo is not None:
        return p_above(spot, _f(lo), sg, t_y)
    if st in ("less", "less_or_equal") and hi is not None:
        return 1 - p_above(spot, _f(hi), sg, t_y)
    if st == "between" and lo is not None and hi is not None:
        return max(0.0, p_above(spot, _f(lo), sg, t_y) - p_above(spot, _f(hi), sg, t_y))
    return None


def realized_sigma(closes: list[float]) -> float | None:
    """Годовая волатильность из часовых закрытий."""
    r = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes)) if closes[i - 1] > 0 and closes[i] > 0]
    if len(r) < 48:
        return None
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(24 * 365)


def units_ok(markets: list[dict], spot: float) -> bool:
    """05.12: страйки серии в тех же единицах, что наша цена (SHIB за 1 млн, «1000PEPE» и т.п. — модель дала бы
    вероятность ~0/1 и ложный перевес). Медиана страйков должна лежать в 0,5–2 цены монеты."""
    ks = sorted(_f(m.get("floor_strike") or m.get("cap_strike")) for m in markets
                if (m.get("floor_strike") or m.get("cap_strike")) is not None)
    ks = [k for k in ks if k > 0]
    if not ks or spot <= 0:
        return True
    r = ks[len(ks) // 2] / spot
    return 0.5 <= r <= 2.0


def pick(markets: list[dict], spot: float, sigma_y: float, now: float, edge_min: float = EDGE_MIN) -> list[dict]:
    """Лучшая ставка на каждое событие: сторона, цена, модель, перевес."""
    best: dict[str, dict] = {}
    if not units_ok(markets, spot):
        return []
    for m in markets:
        if str(m.get("status", "")).lower() not in ("open", "active"):
            continue
        hrs = (ts(m.get("close_time")) - now) / 3600
        if not (T_MIN_H <= hrs <= T_MAX_H):
            continue
        p = model_p(m, spot, sigma_y, now)
        if p is None:
            continue
        for side, ask, pm in (("yes", price(m, "yes_ask"), p), ("no", price(m, "no_ask"), 1 - p)):
            if ask is None or not (PX_MIN <= ask <= PX_MAX):
                continue
            edge = pm - ask - FEE
            if edge < edge_min:
                continue
            ev = str(m.get("event_ticker") or m.get("ticker"))
            if ev not in best or edge > best[ev]["edge"]:
                best[ev] = {"ticker": m["ticker"], "event": ev, "side": side, "ask": ask, "p": pm, "edge": edge,
                            "close": ts(m.get("close_time")), "title": str(m.get("title") or "")[:120]}
    return sorted(best.values(), key=lambda x: -x["edge"])


def kelly_qty(bank: float, p: float, ask: float, cap_usd: float) -> int:
    """Четверть Келли для бинарного контракта по цене ask (выигрыш 1−ask, проигрыш ask), не больше cap_usd."""
    cost = ask + FEE
    if cost >= 1 or p <= cost:
        return 0
    f = (p - cost) / (1 - cost) * 0.25
    usd = min(bank * f, cap_usd)
    return max(int(usd // cost), 0)


class EventsDesk:
    def __init__(self, state_dir: Path, kalshi, alpaca, spot_fn, notify=None):
        self.sd = Path(state_dir)
        self.sd.mkdir(parents=True, exist_ok=True)
        self.k, self.a, self.spot_fn = kalshi, alpaca, spot_fn
        self.capital = _f(os.getenv("EVENTS_CAPITAL", "2000"), 2000)
        self.per_trade = _f(os.getenv("EVENTS_PER_TRADE", "0.01"), 0.01)
        self.day_stop = _f(os.getenv("EVENTS_DAY_STOP", "100"), 100)
        self.max_open = _f(os.getenv("EVENTS_MAX_OPEN", "0.5"), 0.5)
        self.coin_cap = _f(os.getenv("EVENTS_COIN_CAP", "0.15"), 0.15)
        self.target = int(_f(os.getenv("EVENTS_TARGET_DAY", "10"), 10))
        self.base = [tuple(x.split(":")) for x in os.getenv("EVENTS_SERIES", BASE_SERIES).split(",") if ":" in x]
        self.discover_on = os.getenv("EVENTS_DISCOVER", "on").lower() in ("on", "yes", "1")
        self.st = {"realized": 0.0, "fees": 0.0, "pos": {}, "paused": "", "day": "", "day_pnl": 0.0, "errors": 0,
                   "last_error": "", "scans": 0, "seen": 0, "found": {}, "found_t": 0, "bets_day": 0, "exited": {},
                   "no_coin": []}
        self._load()

    # ---------- состояние ----------
    def _load(self) -> None:
        try:
            self.st.update(json.loads((self.sd / "state.json").read_text()))
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        tmp = self.sd / "state.tmp"
        tmp.write_text(json.dumps(self.st, ensure_ascii=False))
        tmp.replace(self.sd / "state.json")
        (self.sd / "events.json").write_text(json.dumps(self.summary(), ensure_ascii=False))

    def _csv(self, name: str, row: dict) -> None:
        p = self.sd / name
        new = not p.exists()
        with p.open("a", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)

    def open_cost(self) -> float:
        return sum(x["qty"] * (x["px"] + FEE) for x in self.st["pos"].values())

    def equity(self) -> float:
        return self.capital + self.st["realized"]

    # ---------- типы событий ----------
    @property
    def series(self) -> list[tuple[str, str]]:
        base = {s for s, _ in self.base}
        return list(self.base) + [(s, c) for s, c in sorted(self.st.get("found", {}).items()) if s not in base]

    def discover(self, now: float) -> None:
        """Раз в DISCOVER_H часов: крипто-серии Kalshi с ценой к сроку по монете, для которой есть часовые цены."""
        if not self.discover_on or (now - self.st.get("found_t", 0) < DISCOVER_H * 3600
                                    and self.st.get("found_ver") == FOUND_VER):
            return
        self.st["found_t"], self.st["found_ver"] = now, FOUND_VER     # новый фильтр — список пересобираем сразу
        try:
            lst = self.k.series_list("Crypto")
        except Exception as e:  # noqa: BLE001
            self._err(f"Kalshi серии: {e}")
            return
        found = {}
        for x in lst:
            tk = str(x.get("ticker") or "")
            c = coin_of_series(x.get("title") or "", tk)
            if tk and c:
                found[tk] = c
        self.st["found"], self.st["no_coin"] = found, []     # монеты без цен — проверим заново

    def _rows(self) -> list[tuple[float, int, float, str]]:
        try:
            with (self.sd / "calib.csv").open() as fh:
                return [(_f(r["p"]), int(r["won"]), _f(r["px"]), series_of(r.get("ticker"))) for r in csv.DictReader(fh)]
        except (OSError, KeyError, ValueError):
            return []

    def type_mult(self, series: str) -> float:
        """Размер по калибровке типа (фильтр уменьшает размер, а не запрещает): новый тип вне базы — ×0,5, пока не
        наберёт TYPE_MIN_N исходов; тип, где модель на ≥TYPE_MIN_N исходах хуже рынка по Brier, — ×0,5."""
        rows = [r for r in self._rows() if r[3] == series]
        base = {s for s, _ in self.base}
        if len(rows) < TYPE_MIN_N:
            return 1.0 if series in base else 0.5
        b = sum((p - y) ** 2 for p, y, _, _ in rows) / len(rows)
        m = sum((px - y) ** 2 for _, y, px, _ in rows) / len(rows)
        return 0.5 if b > m + 0.02 else 1.0

    def edge_min(self, series: str) -> float:
        """05.12 (правило №11, порог живой): тип, где модель на ≥TYPE_MIN_N исходах точнее рынка по Brier на 0,01+,
        получает порог перевеса EDGE_PROVEN (4 ц.) вместо 6 ц. Без доказательства — 6 ц."""
        rows = [r for r in self._rows() if r[3] == series]
        if len(rows) < TYPE_MIN_N:
            return EDGE_MIN
        b = sum((p - y) ** 2 for p, y, _, _ in rows) / len(rows)
        m = sum((px - y) ** 2 for _, y, px, _ in rows) / len(rows)
        return EDGE_PROVEN if b < m - 0.01 else EDGE_MIN

    def calib_by_type(self) -> dict:
        out: dict = {}
        for p, y, px, s in self._rows():
            d = out.setdefault(s, [0, 0.0, 0.0])
            d[0] += 1
            d[1] += (p - y) ** 2
            d[2] += (px - y) ** 2
        return {s: {"n": n, "brier": round(b / n, 4), "brier_market": round(m / n, 4), "mult": self.type_mult(s),
                    "edge_min": self.edge_min(s)}
                for s, (n, b, m) in out.items()}

    # ---------- калибровка ----------
    def calibration(self) -> dict:
        rows = []
        try:
            with (self.sd / "calib.csv").open() as fh:
                rows = [(_f(r["p"]), int(r["won"]), _f(r["px"])) for r in csv.DictReader(fh)]
        except (OSError, KeyError, ValueError):
            rows = []
        n = len(rows)
        if not n:
            return {"n": 0}
        brier = sum((p - y) ** 2 for p, y, _ in rows) / n
        mkt = sum((px - y) ** 2 for _, y, px in rows) / n
        ll = -sum(math.log(min(max(p if y else 1 - p, 1e-6), 1)) for p, y, _ in rows) / n
        return {"n": n, "brier": round(brier, 4), "brier_market": round(mkt, 4), "logloss": round(ll, 4),
                "hit": round(sum(y for _, y, _ in rows) / n, 3), "p_avg": round(sum(p for p, _, _ in rows) / n, 3)}

    # ---------- шаг ----------
    def step(self, now: float | None = None) -> None:
        now = now or time.time()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if self.st["day"] != day:
            self.st.update(day=day, day_pnl=0.0, bets_day=0, exited={}, diag={})
        self.discover(now)
        self.settle(now)
        self.manage(now)
        if not self.st["paused"] and self.equity() <= self.capital * 0.8:
            self.st["paused"] = f"капсула −20% (${self.equity() - self.capital:+,.0f})"
        cal = self.calibration()
        if not self.st["paused"] and cal.get("n", 0) >= 30 and cal["brier"] > cal["brier_market"] + 0.02:
            self.st["paused"] = f"модель хуже рынка: Brier {cal['brier']} против {cal['brier_market']} на {cal['n']}"
        if not self.st["paused"] and self.st["day_pnl"] > -self.day_stop:
            self.enter(now)
        self.st["scans"] += 1
        self.save()

    def _spot_sigma(self, coin: str) -> tuple[float, float] | None:
        try:
            closes = self.spot_fn(coin)
        except Exception as e:  # noqa: BLE001
            self._err(f"цены {coin}: {e}")
            return None
        sg = realized_sigma(closes) if closes else None
        return (closes[-1], sg) if sg else None

    def _err(self, msg: str) -> None:
        self.st["errors"] += 1
        self.st["last_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {msg}"[:300]

    def enter(self, now: float) -> None:
        bank = self.equity()
        room = bank * self.max_open - self.open_cost()
        held_ev = {x["event"] for x in self.st["pos"].values()}
        base = set(self.base)
        for series, coin in self.series:
            if (series, coin) not in base and coin in self.st.get("no_coin", []):
                continue
            dg = self.st.setdefault("diag", {}).setdefault(series, {"edge": 0, "not_listed": 0, "no_price": 0,
                                                                     "bets": 0})
            ss = self._spot_sigma(coin)
            if not ss:
                dg["no_price"] += 1
                if (series, coin) not in base and coin not in self.st.setdefault("no_coin", []):
                    self.st["no_coin"].append(coin)     # нет часовых цен — тип не берём (до перезапуска поиска)
                continue
            try:
                mk = self.k.markets(series)
            except Exception as e:  # noqa: BLE001
                self._err(f"Kalshi {series}: {e}")
                continue
            self.st["seen"] += len(mk)
            dg["markets"] = max(dg.get("markets", 0), len(mk))
            dg["units_ok"] = units_ok(mk, ss[0])
            dg["in_window"] = max(dg.get("in_window", 0), sum(1 for m in mk if T_MIN_H <= (ts(m.get("close_time")) - now) / 3600 <= T_MAX_H))
            coin_used = sum(x["qty"] * (x["px"] + FEE) for x in self.st["pos"].values() if x["coin"] == coin)
            tm = self.type_mult(series)
            cands = pick(mk, ss[0], ss[1], now, self.edge_min(series))
            dg["edge"] = max(dg["edge"], len(cands))         # 05.12: почему ставок меньше цели — видно по типам
            for c in cands:
                coin_room = bank * self.coin_cap - coin_used
                if coin_room <= 0 or room <= 0:
                    break
                if c["event"] in held_ev:
                    continue
                mult = tm
                if c["event"] in self.st.setdefault("exited", {}):
                    # 05.12 (координатор): повторный вход в событие, из которого вышли сегодня, — не пауза, а условие:
                    # перевес покрывает двойную комиссию, размер вдвое
                    if c["edge"] < EDGE_MIN + REENTRY_EXTRA:
                        continue
                    mult *= 0.5
                q = int(kelly_qty(bank, c["p"], c["ask"], min(bank * self.per_trade, room, coin_room)) * mult)
                if q < 1:
                    continue
                try:
                    lst = self.a.listed(c["event"])
                    if lst and c["ticker"] not in lst:
                        dg["not_listed"] += 1
                        continue                            # у Alpaca нет этого контракта
                    done, px = self.a.order(c["ticker"], c["side"], "buy", q, c["ask"])
                except Exception as e:  # noqa: BLE001
                    self._err(f"заявка {c['ticker']}: {e}")
                    continue
                if done < 1:
                    continue
                px = px or c["ask"]
                self.st["pos"][c["ticker"]] = {"event": c["event"], "coin": coin, "side": c["side"], "qty": done,
                                               "px": px, "p": c["p"], "t": now, "close": c["close"], "title": c["title"]}
                self.st["fees"] += done * FEE
                held_ev.add(c["event"])
                coin_used += done * (px + FEE)
                room -= done * (px + FEE)
                self.st["bets_day"] = self.st.get("bets_day", 0) + 1
                dg["bets"] += 1
                self._csv("trades.csv", {"time": int(now), "ticker": c["ticker"], "side": c["side"], "action": "buy",
                                         "qty": done, "px": round(px, 2), "p_model": round(c["p"], 3),
                                         "edge": round(c["edge"], 3), "pnl": "", "why": c["title"]})

    def manage(self, now: float) -> None:
        """Ранний выход: рынок переплачивает или модель ушла против нас."""
        for tk, x in list(self.st["pos"].items()):
            if x["close"] - now < 600:
                continue                                  # перед исходом не дёргаем — ждём расчёта
            try:
                m = self.k.market(tk)
            except Exception as e:  # noqa: BLE001
                self._err(f"Kalshi {tk}: {e}")
                continue
            bid = price(m, f"{x['side']}_bid")
            ss = self._spot_sigma(x["coin"])
            if bid is None or not ss:
                continue
            p = model_p(m, ss[0], ss[1], now)
            if p is None:
                continue
            pm = p if x["side"] == "yes" else 1 - p
            why = ("рынок переплачивает" if bid >= pm + TP_EDGE else
                   "модельный стоп" if pm <= x["p"] - MODEL_STOP else "")
            if not why or bid < 0.01:
                continue
            try:
                done, px = self.a.order(tk, x["side"], "sell", x["qty"], bid)
            except Exception as e:  # noqa: BLE001
                self._err(f"продажа {tk}: {e}")
                continue
            if done >= 1:
                self._close(tk, done, px or bid, now, why, pm)

    def settle(self, now: float) -> None:
        """Исход рынка: $1 за угаданный контракт, 0 — за неугаданный (расчёт не сделка, комиссии нет)."""
        for tk, x in list(self.st["pos"].items()):
            if now < x["close"]:
                continue
            try:
                m = self.k.market(tk)
            except Exception as e:  # noqa: BLE001
                self._err(f"исход {tk}: {e}")
                continue
            res = str(m.get("result") or "").lower()
            if res not in ("yes", "no"):
                continue
            won = res == x["side"]
            self._close(tk, x["qty"], 1.0 if won else 0.0, now, "исход: " + ("угадали" if won else "не угадали"),
                        None, settled=True, won=won)

    def _close(self, tk: str, qty: int, px: float, now: float, why: str, p_now, settled: bool = False,
               won: bool | None = None) -> None:
        x = self.st["pos"][tk]
        if not settled:
            self.st.setdefault("exited", {})[x["event"]] = int(now)
        fee = 0.0 if settled else qty * FEE
        pnl = qty * (px - x["px"]) - qty * FEE - fee          # комиссия входа (учтена в fees при покупке) и выхода
        self.st["fees"] += fee
        self.st["realized"] += pnl
        self.st["day_pnl"] += pnl
        x["qty"] -= qty
        if x["qty"] <= 0:
            del self.st["pos"][tk]
        self._csv("trades.csv", {"time": int(now), "ticker": tk, "side": x["side"], "action": "settle" if settled else "sell",
                                 "qty": qty, "px": round(px, 2), "p_model": round(p_now, 3) if p_now is not None else "",
                                 "edge": "", "pnl": round(pnl, 2), "why": why})
        if settled:
            self._csv("calib.csv", {"time": int(now), "ticker": tk, "p": round(x["p"], 4), "px": round(x["px"], 4),
                                    "won": int(bool(won))})

    # ---------- итог ----------
    def summary(self) -> dict:
        return {"t": int(time.time()), "capital": self.capital, "equity": round(self.equity(), 2),
                "realized": round(self.st["realized"], 2), "fees": round(self.st["fees"], 2),
                "open": len(self.st["pos"]), "open_cost": round(self.open_cost(), 2), "paused": self.st["paused"],
                "day_pnl": round(self.st["day_pnl"], 2), "calibration": self.calibration(),
                "errors": self.st["errors"], "last_error": self.st["last_error"], "scans": self.st["scans"],
                "markets_seen": self.st["seen"], "bets_day": self.st.get("bets_day", 0), "target_day": self.target,
                "series": [s for s, _ in self.series], "by_type": self.calib_by_type(),
                "diag": self.st.get("diag", {})}


def evening_text(state_dir) -> str:
    """Строка для вечернего разбора (читает только файл — службу не трогает)."""
    try:
        d = json.loads((Path(state_dir) / "events" / "events.json").read_text())
    except (OSError, ValueError):
        return ""
    c = d.get("calibration") or {}
    cal = (f", калибровка на {c['n']}: Brier {c['brier']} (рынок {c['brier_market']}), попадание {c['hit']:.0%}"
           if c.get("n") else ", исходов ещё нет")
    return (f"🎲 Капсула событий (Kalshi на бумаге Alpaca): ${d.get('equity', 0):,.0f} из ${d.get('capital', 0):,.0f} "
            f"({d.get('realized', 0):+,.2f}$, комиссии {d.get('fees', 0):.2f}$), открыто {d.get('open', 0)} на "
            f"${d.get('open_cost', 0):,.0f}{cal}; ставок сегодня {d.get('bets_day', 0)} (цель {d.get('target_day', 10)}, "
            f"слабыми не добираем), типов событий {len(d.get('series') or [])}"
            + (f". ПАУЗА: {d['paused']}" if d.get("paused") else ""))
