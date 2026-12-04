"""Сценарный риск-офис (1.12.2026, просьба Станислава: «отдел рисков считает, что будет, если пойти так или так»).

Перед решением «держать / урезать / закрыть / развернуть» риск-офис не гадает, а прогоняет тысячи путей цены:
  1. Похожие ситуации. По часовой истории движка (≈58 дней) для каждого часа считаем «портрет рынка»: BTC за 4 ч и
     за 24 ч, ширину рынка (доля монет в плюсе за 24 ч), волатильность BTC. Берём K часов, где портрет ближе всего
     к нынешнему, и у которых известно, что было дальше.
  2. Сценарии. Из того, что было после этих часов, собираем N путей на HORIZON часов кусками по BLOCK часов
     (бутстрэп). Кусок берётся сразу для ВСЕХ монет из одного и того же часа — так сохраняется то, что монеты
     ходят вместе; это и отвечает на вопрос «не стоят ли все боты на одном сценарии». Размах кусков подгоняется
     к нынешней волатильности.
  3. Оценка. Для позиции считаем итог каждого действия на каждом пути (со стопом бота, с комиссией) и отдаём:
     долю путей, где действие лучше «держать», средний итог и худший случай (среднее худших 5%) в % счёта.
     Для новой заявки — какой размер укладывается в «цену ошибки» 1% счёта; для портфеля — худшие 5% за сутки,
     вероятность потерять больше 2% и какое плечо укладывается в 5%.
Это модель, а не пророчество: история за 2 месяца, пути не знают новостей. Права «урезать и закрывать» у неё
только на арене (копии *_sc рядом с контролем orig_*), в основном портфеле — отчёт и цифры для решений Центра.
"""
from __future__ import annotations

import math

import numpy as np

HORIZON = 24
BLOCK = 6
N_PATHS = 2000
K = 60
MIN_HOURS = 24 * 10
TRADE_LIMIT = 0.01        # цена ошибки одной позиции (errcost.TRADE_LIMIT)
PORT_LIMIT = 0.05         # худшие 5% портфеля за сутки — не дороже 5% счёта
FEE = 0.0006 + 0.0005     # выход по рынку: комиссия тейкера + проскальзывание
TAIL = 0.05


class Scen:
    """Набор путей: r[n, h, c] — накопленная лог-доходность монеты c через h+1 часов на пути n."""

    def __init__(self, coins: list[str], r: np.ndarray, n_like: int, t: int):
        self.coins, self.r, self.n_like, self.t = coins, r, n_like, t
        self.idx = {c: i for i, c in enumerate(coins)}

    def path(self, coin: str) -> np.ndarray | None:
        i = self.idx.get(coin)
        return None if i is None else self.r[:, :, i]


def _features(lc: np.ndarray, bi: int) -> np.ndarray:
    """Портрет каждого часа: BTC за 4 ч, за 24 ч, ширина рынка за 24 ч, волатильность BTC за 24 ч."""
    T = lc.shape[0]
    f = np.full((T, 4), np.nan)
    b = lc[:, bi]
    f[4:, 0] = b[4:] - b[:-4]
    f[24:, 1] = b[24:] - b[:-24]
    f[24:, 2] = (lc[24:] - lc[:-24] > 0).mean(axis=1)
    rb = np.diff(b, prepend=b[0])
    for t in range(24, T):
        f[t, 3] = rb[t - 23:t + 1].std()
    return f


def build(hist: dict, now_t: int | None = None, seed: int | None = None, coins: list[str] | None = None) -> Scen | None:
    """hist: монета → список часовых свечей (Bar). None, если истории мало."""
    coins = [c for c in (coins or list(hist)) if hist.get(c)]
    if "BTC" not in coins:
        return None
    common = set(b.t for b in hist["BTC"])
    for c in coins:
        common &= {b.t for b in hist[c]}
    ts = sorted(common)
    if len(ts) < MIN_HOURS:
        return None
    pos = {t: i for i, t in enumerate(ts)}
    lc = np.empty((len(ts), len(coins)))
    for j, c in enumerate(coins):
        for b in hist[c]:
            i = pos.get(b.t)
            if i is not None:
                lc[i, j] = math.log(max(b.close, 1e-300))
    bi = coins.index("BTC")
    f = _features(lc, bi)
    T = len(ts)
    cand = np.arange(24, T - HORIZON - 1)             # у этих часов известно, что было дальше
    cand = cand[~np.isnan(f[cand]).any(axis=1)]
    if len(cand) < 30:
        return None
    sd = np.nanstd(f[cand], axis=0)
    sd[sd == 0] = 1.0
    d = np.sqrt((((f[cand] - f[-1]) / sd) ** 2).sum(axis=1))
    like = cand[np.argsort(d)[:K]]
    ret = np.diff(lc, axis=0)                          # ret[t] — доходность часа t → t+1
    vol_now = max(f[-1, 3], 1e-6)
    rng = np.random.default_rng(seed if seed is not None else int(ts[-1] // 3600))
    nb = math.ceil(HORIZON / BLOCK)
    pick = rng.choice(like, size=(N_PATHS, nb))
    scale = np.clip(vol_now / np.maximum(f[pick, 3], 1e-6), 0.5, 2.0)
    off = np.arange(BLOCK)
    # кусок k пути берёт BLOCK часов после «похожего часа» со сдвигом k·BLOCK (продолжение той же истории)
    rows = pick[:, :, None] + (np.arange(nb) * BLOCK)[None, :, None] + off[None, None, :]
    rows = np.minimum(rows, ret.shape[0] - 1)
    blocks = ret[rows] * scale[:, :, None, None]       # [n, nb, BLOCK, c]
    r = blocks.reshape(N_PATHS, nb * BLOCK, len(coins))[:, :HORIZON].cumsum(axis=1)
    return Scen(coins, r, len(like), int(ts[-1]))


# ---------- оценка ----------
def _tail(x: np.ndarray) -> float:
    k = max(1, int(len(x) * TAIL))
    return float(np.sort(x)[:k].mean())


def hold_pnl(sc: Scen, coin: str, qty: float, price: float, stop: float | None = None) -> np.ndarray | None:
    """Итог позиции qty (монет) за HORIZON часов на каждом пути; со стопом — выход на уровне стопа."""
    p = sc.path(coin)
    if p is None or not qty or price <= 0:
        return None
    px = price * np.exp(p)                             # [n, h]
    end = qty * (px[:, -1] - price)
    if stop:
        hit = (px <= stop).any(axis=1) if qty > 0 else (px >= stop).any(axis=1)
        end = np.where(hit, qty * (stop - price) - abs(qty) * stop * FEE, end)
    return end - abs(qty) * price * FEE


def actions(sc: Scen, coin: str, qty: float, price: float, eq: float, stop: float | None = None) -> dict | None:
    """Держать / урезать вдвое / закрыть / развернуть: доля путей лучше «держать», средний итог, худшие 5% (% счёта)."""
    h = hold_pnl(sc, coin, qty, price, stop)
    if h is None or eq <= 0:
        return None
    fee = abs(qty) * price * FEE
    flip = hold_pnl(sc, coin, -qty, price, None)
    variants = {"держать": h, "урезать": 0.5 * h - 0.5 * fee, "закрыть": np.full_like(h, -fee),
                "развернуть": flip - fee}
    out = {}
    for k, v in variants.items():
        out[k] = {"better": float((v > h + 1e-9).mean()) if k != "держать" else 0.0,
                  "mean": float(v.mean() / eq), "worst": _tail(v) / eq}
    out["совет"] = advise(out)
    return out


def advise(a: dict) -> str:
    """Правило записано заранее: закрыть, если в 60%+ путей это лучше и держать в среднем в минус; развернуть — 65%+
    и в среднем плюс; урезать, если худшие 5% «держать» дороже цены ошибки (1% счёта)."""
    h = a["держать"]
    if a["развернуть"]["better"] >= 0.65 and a["развернуть"]["mean"] > 0:
        return "развернуть"
    if a["закрыть"]["better"] >= 0.60 and h["mean"] < 0:
        return "закрыть"
    if h["worst"] < -TRADE_LIMIT:
        return "урезать"
    return "держать"


def max_order_usd(sc: Scen, coin: str, side: int, price: float, base: float, have_qty: float = 0.0,
                  stop_frac: float | None = None, limit: float = TRADE_LIMIT) -> float | None:
    """Сколько долларов можно добавить в сторону side, чтобы худшие 5% всей позиции по монете укладывались в
    limit·base. None — нет сценариев по монете."""
    if sc.path(coin) is None or price <= 0 or base <= 0:
        return None
    unit = 1.0 / price                                  # $1 позиции
    stop = price * (1 - side * stop_frac) if stop_frac else None
    one = hold_pnl(sc, coin, side * unit, price, stop)
    cur = hold_pnl(sc, coin, have_qty, price, None) if have_qty else np.zeros_like(one)
    lo, hi = 0.0, base * 10
    if _tail(cur + one * 0) <= -limit * base:
        return 0.0
    for _ in range(30):                                 # худшие 5% растут с размером монотонно — делим пополам
        mid = (lo + hi) / 2
        if _tail(cur + one * mid) > -limit * base:
            lo = mid
        else:
            hi = mid
    return lo


def portfolio(sc: Scen, positions: dict, prices: dict, eq: float, gross: float,
              legs: list | None = None) -> dict | None:
    """positions: монета → чистое количество по всем ботам. Итог портфеля за сутки на каждом пути.
    legs: [(монета, количество, стоп)] — позиции по ботам со стопами (04.12): у каждой позиции есть стоп (золотое
    правило), поэтому хвост портфеля считается с выходом по стопу, а не «держим сутки без стопа» — иначе худшие 5%
    завышены в разы и Р-17 зря режет входы вдвое."""
    if eq <= 0:
        return None
    tot = np.zeros(sc.r.shape[0])
    used = 0
    coins = set()
    items = legs if legs is not None else [(c, q, None) for c, q in positions.items()]
    for c, q, stop in items:
        x = hold_pnl(sc, c, q, prices.get(c, 0.0), stop)
        if x is not None:
            tot += x
            coins.add(c)
    used = len(coins)
    if not used:
        return {"n": 0}
    btc = sc.path("BTC")[:, -1]
    corr = float(np.corrcoef(tot, btc)[0, 1]) if tot.std() > 0 and btc.std() > 0 else 0.0
    worst = _tail(tot) / eq
    lev_ok = gross / eq * PORT_LIMIT / -worst if worst < 0 else None
    return {"n": used, "mean": float(tot.mean() / eq), "worst": worst, "p_loss2": float((tot < -0.02 * eq).mean()),
            "corr_btc": corr, "one_bet": abs(corr) >= 0.8 and worst < -0.02, "gross_x": gross / eq,
            "lev_ok_x": lev_ok, "like": sc.n_like, "paths": sc.r.shape[0]}


# ---------- кэш на движок ----------
def get(eng, coins: list[str] | None = None) -> Scen | None:
    """Сценарии движка, пересчёт раз в час (по последней закрытой часовой свече)."""
    last = max((h[-1].t for h in eng.hist.values() if h), default=None)
    if last is None:
        return None
    c = getattr(eng, "_scen_cache", None)
    if c and c[0] == last:
        return c[1]
    try:
        sc = build(eng.hist, coins=coins)
    except Exception as e:  # noqa: BLE001 — сценарии не должны мешать торговле
        print(f"scenarios error: {type(e).__name__}: {e}", flush=True)
        sc = None
    eng._scen_cache = (last, sc)
    return sc


def _stop_of(eng, b, coin: str, qty: float, avg: float) -> float | None:
    """Защитный уровень позиции: стоп бота или золотой стоп мозга (pilot.protective_stop), что ближе к цене."""
    if b is None:
        return None
    try:
        from .pilot import protective_stop
        return protective_stop(eng, b, coin, qty, avg)[0]
    except Exception:  # noqa: BLE001 — сценарии не должны мешать торговле
        try:
            return b.guard_stop(coin, qty)
        except Exception:  # noqa: BLE001
            return None


def book_report(eng, name: str) -> dict | None:
    """Сценарии для счёта целиком и по каждой позиции (бот × монета) — для риск-офиса, /risk и вечернего разбора."""
    sc = get(eng)
    if sc is None:
        return None
    prices = dict(eng.prices)
    eq = eng.account.equity(prices)
    net: dict = {}
    legs: list = []
    rows = []
    bots = {b.name: b for b in eng.bots}
    for bn, s in eng.account.sleeves.items():
        for c, p in s.positions.items():
            if not p.qty or c not in prices:
                continue
            net[c] = net.get(c, 0.0) + p.qty
            stop = _stop_of(eng, bots.get(bn), c, p.qty, getattr(p, "avg", None) or prices[c])
            legs.append((c, p.qty, stop))
            a = actions(sc, c, p.qty, prices[c], eq, stop)
            if a:
                rows.append({"bot": bn, "coin": c, "usd": p.qty * prices[c], "advice": a["совет"],
                             "worst": a["держать"]["worst"], "close_better": a["закрыть"]["better"],
                             "flip_better": a["развернуть"]["better"]})
    gross = sum(abs(q) * prices[c] for c, q in net.items())
    port = portfolio(sc, net, prices, eq, gross, legs)
    return {"book": name, "portfolio": port, "positions": rows}


def text(rep: dict | None) -> str:
    if not rep or not rep.get("portfolio"):
        return "🎲 Сценарии: мало истории для расчёта."
    p = rep["portfolio"]
    if not p.get("n"):
        return f"🎲 Сценарии ({rep['book']}): позиций нет."
    lines = [f"🎲 Сценарии на сутки ({rep['book']}): {p['paths']} путей из {p['like']} похожих часов истории.",
             f"   в среднем {p['mean']:+.2%} счёта; худшие 5% путей {p['worst']:+.2%}; потерять больше 2% — "
             f"{p['p_loss2']:.0%} путей"]
    if p["one_bet"]:
        lines.append(f"   ⚠️ все позиции — одна ставка на BTC (связь {p['corr_btc']:+.2f}): разворот BTC бьёт по всем сразу")
    if p.get("lev_ok_x") is not None and p["worst"] < -PORT_LIMIT:
        lines.append(f"   ⚠️ худшие 5% дороже 5% счёта: плечо {p['gross_x']:.2f}x, в лимит укладывается {p['lev_ok_x']:.2f}x")
    act = [r for r in rep["positions"] if r["advice"] != "держать"]
    for r in sorted(act, key=lambda r: r["worst"])[:6]:
        lines.append(f"   {r['bot']} {r['coin']} ${r['usd']:+,.0f}: совет «{r['advice']}» (худшие 5% {r['worst']:+.2%}, "
                     f"закрыть лучше в {r['close_better']:.0%} путей, развернуть — в {r['flip_better']:.0%})")
    return "\n".join(lines)


# ---------- риск-офис для заявок: волатильность и связанные монеты (1.12, арена) ----------
VOL_H = 72


def _rets(eng, coin: str) -> list[float]:
    h = eng.hist.get(coin) or []
    xs = [b.close for b in h[-VOL_H - 1:] if b.close > 0]
    return [math.log(b / a) for a, b in zip(xs, xs[1:])]


def vol_d(eng, coin: str) -> float | None:
    """Дневная волатильность монеты по часовым свечам за 3 дня (доля цены)."""
    r = _rets(eng, coin)
    if len(r) < 24:
        return None
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / len(r) * 24)


def corr(eng, a: str, b: str) -> float:
    """Связь часовых движений двух монет за 3 дня (кэш на час)."""
    if a == b:
        return 1.0
    hour = max((h[-1].t for h in eng.hist.values() if h), default=0)
    cache = eng.__dict__.setdefault("_corr_cache", {})
    if cache.get("hour") != hour:
        cache.clear()
        cache["hour"] = hour
    k = tuple(sorted((a, b)))
    if k not in cache:
        x, y = _rets(eng, a), _rets(eng, b)
        n = min(len(x), len(y))
        x, y = x[-n:], y[-n:]
        if n < 24:
            cache[k] = 0.0
        else:
            mx, my = sum(x) / n, sum(y) / n
            sx = math.sqrt(sum((v - mx) ** 2 for v in x))
            sy = math.sqrt(sum((v - my) ** 2 for v in y))
            cache[k] = sum((u - mx) * (v - my) for u, v in zip(x, y)) / (sx * sy) if sx > 0 and sy > 0 else 0.0
    return cache[k]


CORR_LINK = 0.7


def beta(eng, coin: str) -> float | None:
    """Зависимость монеты от BTC (бета) по часовым свечам за 3 дня: на сколько % монета ходит на 1% BTC."""
    if coin == "BTC":
        return 1.0
    vc, vb = vol_d(eng, coin), vol_d(eng, "BTC")
    if not vc or not vb:
        return None
    return corr(eng, coin, "BTC") * vc / vb


def beta_room(eng, positions: dict, coin: str, side: int, cap_usd: float) -> float | None:
    """01.12 лимит зависимости от BTC: чистая «бета-позиция» книги (Σ доллары × бета монеты) не больше cap_usd по
    модулю. Возвращает, сколько долларов ещё можно добавить в сторону side; None — бету монеты не посчитать или
    монета почти не зависит от BTC (такие сделки лимит не ограничивает)."""
    b = beta(eng, coin)
    if b is None or b < 0.1:
        return None
    net = 0.0
    for c, (q, px) in positions.items():
        bc = beta(eng, c)
        if q and bc:
            net += q * px * bc
    return max(0.0, (cap_usd - side * net) / b)


def group_room(eng, positions: dict, coin: str, side: int, price: float, unit_usd: float, n_units: float) -> float | None:
    """Лимит риска на группу сильно связанных монет (связь ≥ CORR_LINK) в одну сторону: не больше n_units «обычных
    позиций» unit_usd по риску (доллары × дневная волатильность). Возвращает, сколько долларов ещё можно добавить."""
    v = vol_d(eng, coin)
    if not v:
        return None
    used = 0.0
    for c, (q, px) in positions.items():
        if not q or (q > 0) != (side > 0) or corr(eng, coin, c) < CORR_LINK:
            continue
        used += abs(q) * px * (vol_d(eng, c) or v)
    return max(0.0, (n_units * unit_usd * v - used) / v)
