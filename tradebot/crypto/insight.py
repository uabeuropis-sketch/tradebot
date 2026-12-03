"""Аналитика рынка для людей и для общей базы (29.11.2026, просьба Станислава «подключить все инструменты»).

Что делает:
1. `features(coin, bars, btc_bars, d)` — ~40 признаков по монете из часовых свечей движка и данных деривативов:
   тренд (EMA, MACD, ADX, супертренд, канал регрессии), осцилляторы (RSI, стохастик, CCI, %B Боллинджера),
   волатильность (ATR, перцентиль, сжатие), свойства ряда (Хёрст, отношение дисперсий), режим рынка,
   свечные модели и фигуры (двойная вершина/дно, дивергенция RSI, уровни), бета/корреляция к BTC,
   фандинг/открытый интерес/премия (Hyperliquid), стакан Coinbase, DVOL и страх/жадность.
2. Раз в час строка по каждой монете пишется в state/crypto/features.csv — это та самая «одна база»
   для будущей общей стратегии и машинного обучения (выгружается в ветку reports).
3. `/market` в Telegram — короткая сводка по всем монетам, `/ta SOL` — подробный разбор с картинкой.

Важно: это подсказки и данные, а не сигналы. Боты торгуют по своим правилам; любое использование
признаков в торговле — только после проверки на истории (docs/STRATEGY_PROCESS_RU.md).
"""
from __future__ import annotations

import csv
import io
import math
import os
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .. import quant, ta

FEATURES_FILE = "features.csv"
INSIGHT = os.getenv("INSIGHT", "on").lower() not in ("off", "no", "0")
FEATURE_COLS = [
    "time_utc", "coin", "close", "chg_1h", "chg_24h", "chg_7d",
    "ema20_dist", "ema50_dist", "ema200_dist", "macd_hist", "adx", "plus_di", "minus_di", "supertrend_dir",
    "reg_slope", "reg_r2", "reg_z", "rsi", "stoch_k", "cci", "bb_pct_b", "bb_width", "squeeze",
    "atr_pct", "vol_pct", "rvol_ann", "er", "hurst", "var_ratio", "regime",
    "candles", "pattern", "divergence", "support", "resistance", "beta_btc", "corr_btc",
    "funding_1h", "funding_ann", "oi_usd", "premium", "vol_24h_usd", "spread_bps", "book_imb",
    "dvol_btc", "fng",
    # 03.12 «данные как у фондов» (altdata.py, план В-3…В-6): потоки ETF, макро, ликвидации, перекос, кошельки
    "etf_flow_btc", "etf_sum5_btc", "etf_flow_eth", "etf_sum5_eth", "dxy", "dxy_chg", "us10y", "us10y_chg",
    "spx", "spx_chg", "ndx", "ndx_chg", "vix", "vix_chg", "gold", "gold_chg", "event_h", "liq_long", "liq_short",
    "long_ratio", "oi_chg_24h", "wallets_net_usd", "wallets_bias",
    "fwd_ret_1h", "fwd_ret_4h", "fwd_ret_24h",
]


def _f(x, nd=6):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return ""
    return "" if math.isnan(v) or math.isinf(v) else round(v, nd)


def _try(row: dict, coin: str, key: str, fn) -> None:
    try:
        row[key] = fn()
    except Exception as e:  # noqa: BLE001 — один признак не должен ломать остальные
        import traceback
        where = traceback.extract_tb(e.__traceback__)[-1]
        print(f"insight {coin}.{key}: {type(e).__name__}: {e} ({Path(where.filename).name}:{where.lineno})", flush=True)
        row[key] = ""


def features(coin: str, bars: list, btc_bars: list | None = None, d: dict | None = None) -> dict:
    """Признаки по последней закрытой часовой свече. bars — список Bar по возрастанию времени."""
    df = ta.to_frame(bars)
    row: dict = {"coin": coin}
    if len(df) < 30:
        return row
    c = df["close"]
    px = float(c.iloc[-1])
    row["time_utc"] = df.index[-1].strftime("%Y-%m-%d %H:%M")
    row["close"] = px
    for k, n in (("chg_1h", 1), ("chg_24h", 24), ("chg_7d", 168)):
        row[k] = px / float(c.iloc[-1 - n]) - 1 if len(c) > n else ""
    for n in (20, 50, 200):
        e = ta.ema(c, n).iloc[-1]
        row[f"ema{n}_dist"] = px / e - 1 if pd.notna(e) else ""
    row["macd_hist"] = ta.macd(c)["hist"].iloc[-1] / px
    a = ta.adx(df).iloc[-1]
    row.update(adx=a["adx"], plus_di=a["plus_di"], minus_di=a["minus_di"])
    row["supertrend_dir"] = ta.supertrend(df)["dir"].iloc[-1]
    rc = ta.regression_channel(c, 48)
    row.update(reg_slope=rc["slope_pct"], reg_r2=rc["r2"], reg_z=rc["z"])
    row["rsi"] = ta.rsi(c).iloc[-1]
    row["stoch_k"] = ta.stochastic(df)["k"].iloc[-1]
    row["cci"] = ta.cci(df).iloc[-1]
    bb = ta.bollinger(c).iloc[-1]
    row.update(bb_pct_b=bb["pct_b"], bb_width=bb["width"])
    row["squeeze"] = int(bool(ta.squeeze(df).iloc[-1]))
    row["atr_pct"] = ta.atr(df).iloc[-1] / px
    rg = quant.regime(df)
    row.update(vol_pct=rg["vol_pct"], er=rg["er"], hurst=rg["hurst"], regime=rg["label"])
    row["rvol_ann"] = quant.realized_vol(c.tail(24 * 7).to_numpy())
    row["var_ratio"] = quant.variance_ratio(c.tail(24 * 14).to_numpy())
    # фигуры и связи с BTC — по отдельности: сбой одной не должен терять всю строку базы
    _try(row, coin, "candles", lambda: " ".join(ta.last_candles(df, 2)))
    _try(row, coin, "pattern", lambda: ta.double_top_bottom(df))
    _try(row, coin, "divergence", lambda: ta.rsi_divergence(df))

    def _levels():
        lv = ta.levels(df.tail(24 * 14))
        sup = [x["price"] for x in lv if x["price"] < px]
        res = [x["price"] for x in lv if x["price"] > px]
        row["resistance"] = min(res) if res else ""
        return max(sup) if sup else ""
    _try(row, coin, "support", _levels)
    if btc_bars and coin != "BTC" and len(btc_bars) > 50:
        bc = {b.t: b.close for b in btc_bars}
        common = list({b.t: b for b in bars[-24 * 14:] if b.t in bc}.values())
        if len(common) > 30:
            def _beta():
                beta, corr = quant.beta_corr([b.close for b in common], [bc[b.t] for b in common])
                row["corr_btc"] = corr
                return beta
            _try(row, coin, "beta_btc", _beta)
    d = d or {}
    hl = (d.get("hl") or {}).get(coin) or {}
    row.update(funding_1h=hl.get("funding_1h", ""), funding_ann=hl.get("funding_ann", ""), oi_usd=hl.get("oi_usd", ""),
               premium=hl.get("premium", ""), vol_24h_usd=hl.get("vol_24h", ""))
    bk = (d.get("books") or {}).get(coin) or {}
    row.update(spread_bps=bk.get("spread_bps", ""), book_imb=bk.get("imbalance", ""))
    row["dvol_btc"] = ((d.get("dvol") or {}).get("BTC") or {}).get("dvol", "")
    row["fng"] = (d.get("fng") or {}).get("value", "")
    if d.get("alt"):
        from .altdata import feature_cols
        _try(row, coin, "etf_flow_btc", lambda: row.update(feature_cols(d["alt"], coin)) or row.get("etf_flow_btc", ""))
    return row


# ---------------- человеческий текст ----------------
def _pct(x, nd=1):
    return f"{x * 100:+.{nd}f}%" if isinstance(x, (int, float)) and x != "" else "—"


def hints(r: dict) -> list[str]:
    """Простые слова: что видно по признакам. Без советов купить/продать."""
    out = []
    rs = r.get("rsi")
    if isinstance(rs, (int, float)):
        if rs >= 70:
            out.append(f"RSI {rs:.0f}: перегрев вверх, часто бывает откат")
        elif rs <= 30:
            out.append(f"RSI {rs:.0f}: перепроданность, часто бывает отскок")
    fa = r.get("funding_ann")
    if isinstance(fa, (int, float)):
        if fa >= 0.30:
            out.append(f"фандинг {fa * 100:.0f}% годовых: толпа в лонгах с плечом, риск пролива вниз")
        elif fa <= -0.10:
            out.append(f"фандинг {fa * 100:.0f}% годовых: толпа в шортах, возможен вынос шортов вверх")
    if r.get("squeeze"):
        out.append("сжатие волатильности: впереди обычно сильное движение (направление неизвестно)")
    if r.get("pattern") == "double_top":
        out.append("двойная вершина пробита вниз")
    elif r.get("pattern") == "double_bottom":
        out.append("двойное дно пробито вверх")
    if r.get("divergence") == "bull":
        out.append("бычья дивергенция RSI: продавцы слабеют")
    elif r.get("divergence") == "bear":
        out.append("медвежья дивергенция RSI: покупатели слабеют")
    bi = r.get("book_imb")
    if isinstance(bi, (int, float)) and abs(bi) >= 0.35:
        out.append(f"стакан перекошен в сторону {'покупателей' if bi > 0 else 'продавцов'} ({bi * 100:+.0f}%)")
    cs = [ta.CANDLE_NAMES[k] for k in (r.get("candles") or "").split() if k in ta.CANDLE_NAMES and k != "inside_bar"]
    if cs:
        out.append("свечи: " + ", ".join(cs[:2]))
    return out


def line(r: dict) -> str:
    if "close" not in r:
        return f"{r.get('coin')}: мало свечей"
    reg = quant.REGIME_NAMES.get(r.get("regime", ""), "?")
    fund = r.get("funding_ann")
    fs = f", фандинг {fund * 100:+.0f}%/год" if isinstance(fund, (int, float)) else ""
    rs = r.get("rsi")
    return (f"{r['coin']} {r['close']:.6g} ({_pct(r.get('chg_24h'))} за сутки) · {reg} · "
            f"RSI {rs:.0f}{fs}" if isinstance(rs, (int, float)) else f"{r['coin']} {r['close']:.6g} · {reg}")


def market_text(rows: list[dict], d: dict | None = None) -> str:
    d = d or {}
    head = ["📊 Рынок сейчас (часовые свечи Coinbase + деривативы)"]
    fng = (d.get("fng") or {})
    dv = ((d.get("dvol") or {}).get("BTC") or {})
    extra = []
    if fng:
        extra.append(f"страх/жадность {fng['value']} ({fng.get('label', '')})")
    if dv:
        extra.append(f"DVOL BTC {dv['dvol']:.0f} (сутки назад {dv['dvol_24h_ago']:.0f})")
    if extra:
        head.append(" · ".join(extra))
    body = []
    for r in rows:
        body.append("• " + line(r))
        for h in hints(r)[:2]:
            body.append("   ↳ " + h)
    tail = "\nПодробно по монете: /ta SOL. Это данные и подсказки, а не сигналы: боты торгуют по своим проверенным правилам."
    return "\n".join(head + [""] + body) + tail


def detail_text(r: dict) -> str:
    if "close" not in r:
        return f"По {r.get('coin')} пока мало свечей."
    g = lambda k, nd=2: (f"{r[k]:.{nd}f}" if isinstance(r.get(k), (int, float)) else "—")  # noqa: E731
    pc = lambda k, nd=1: (f"{r[k] * 100:.{nd}f}%" if isinstance(r.get(k), (int, float)) else "—")  # noqa: E731
    lines = [f"🔎 {r['coin']} · {r['close']:.6g} $ · {r.get('time_utc', '')} UTC",
             f"Изменение: час {_pct(r.get('chg_1h'), 2)}, сутки {_pct(r.get('chg_24h'))}, неделя {_pct(r.get('chg_7d'))}",
             f"Режим: {quant.REGIME_NAMES.get(r.get('regime', ''), '?')} (ADX {g('adx', 0)}, эффективность {g('er')}, "
             f"Хёрст {g('hurst')}; волатильность выше, чем в {pc('vol_pct', 0)} часов за месяц)",
             f"Тренд: до EMA20 {_pct(r.get('ema20_dist'))}, EMA50 {_pct(r.get('ema50_dist'))}, EMA200 {_pct(r.get('ema200_dist'))}; "
             f"супертренд {'вверх' if r.get('supertrend_dir', 0) > 0 else 'вниз'}; наклон канала {g('reg_slope', 3)}%/ч (R² {g('reg_r2')})",
             f"Осцилляторы: RSI {g('rsi', 0)}, стохастик {g('stoch_k', 0)}, CCI {g('cci', 0)}, %B {g('bb_pct_b')}",
             f"Средний ход за час (ATR): {pc('atr_pct', 2)}, годовая волатильность {pc('rvol_ann', 0)}"]
    if r.get("support") or r.get("resistance"):
        lines.append(f"Уровни: поддержка {r['support']:.6g}" if r.get("support") else "Уровни: поддержки рядом нет")
        if r.get("resistance"):
            lines[-1] += f", сопротивление {r['resistance']:.6g}"
    if isinstance(r.get("beta_btc"), (int, float)):
        lines.append(f"К биткоину: бета {g('beta_btc')}, корреляция {g('corr_btc')}")
    if isinstance(r.get("funding_ann"), (int, float)):
        oi = r.get("oi_usd")
        ois = f"{oi / 1e6:,.0f}".replace(",", " ") if isinstance(oi, (int, float)) else "—"
        lines.append(f"Перпы (Hyperliquid): фандинг {r['funding_ann'] * 100:+.1f}% годовых, открытый интерес "
                     f"{ois} млн $, премия {r['premium'] * 100:+.3f}%")
    if isinstance(r.get("spread_bps"), (int, float)):
        lines.append(f"Стакан Coinbase: спред {r['spread_bps']:.1f} б.п., перекос {r['book_imb'] * 100:+.0f}% (±0.5% от цены)")
    hs = hints(r)
    if hs:
        lines.append("\nЧто видно:\n" + "\n".join("• " + h for h in hs))
    lines.append("\nЭто подсказки, а не сигнал к сделке.")
    return "\n".join(lines)


# ---------------- база признаков ----------------
def add_forward_returns(path: Path) -> int:
    """Дописать в старые строки, что было с ценой через 1/4/24 часа (метка для обучения). Возвращает число строк."""
    if not path.exists():
        return 0
    with path.open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    by = {}
    for r in rows:
        by.setdefault(r["coin"], {})[r["time_utc"]] = r
    changed = 0
    for coin, m in by.items():
        for t, r in m.items():
            try:
                base = float(r["close"])
                t0 = datetime.strptime(t, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp()
            except (ValueError, KeyError):
                continue
            for k, h in (("fwd_ret_1h", 1), ("fwd_ret_4h", 4), ("fwd_ret_24h", 24)):
                if r.get(k):
                    continue
                later = m.get(datetime.fromtimestamp(t0 + h * 3600, timezone.utc).strftime("%Y-%m-%d %H:%M"))
                if later and later.get("close"):
                    r[k] = round(float(later["close"]) / base - 1, 6)
                    changed += 1
    if changed:
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=FEATURE_COLS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        tmp.replace(path)
    return changed


def _migrate_header(path: Path) -> None:
    """03.12: новые колонки (altdata) — заголовок старого файла переписываем один раз, иначе строки съедут."""
    try:
        with path.open(newline="") as fh:
            head = next(csv.reader(fh), [])
    except OSError:
        return
    if head == FEATURE_COLS:
        return
    with path.open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FEATURE_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    tmp.replace(path)


def log_features(state_dir: Path, rows: list[dict]) -> int:
    path = Path(state_dir) / FEATURES_FILE
    have = set()
    if path.exists():
        _migrate_header(path)
        with path.open(newline="") as fh:
            have = {(r["time_utc"], r["coin"]) for r in csv.DictReader(fh)}
    new = [r for r in rows if r.get("time_utc") and (r["time_utc"], r["coin"]) not in have]
    if not new:
        return 0
    first = not path.exists()
    with path.open("a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FEATURE_COLS, extrasaction="ignore")
        if first:
            w.writeheader()
        for r in new:
            w.writerow({k: (_f(v) if isinstance(v, (int, float, np.floating)) else v) for k, v in r.items()})
    add_forward_returns(path)
    return len(new)


class Insight:
    """Держит последний снимок для /market и раз в час пишет базу признаков. Сеть — вне замка движка."""

    def __init__(self, eng, fetch=None, alt=None):
        from . import derivs
        self.eng = eng
        self.fetch = fetch or (lambda coins: derivs.snapshot(coins))
        if alt is None and fetch is None:      # подменённый fetch (тесты) — без сети и к альтернативным данным
            from .altdata import snapshot as alt
        self.alt = alt
        self.rows: list[dict] = []
        self.d: dict = {}
        self.last_hour = 0

    def _bars(self) -> dict:
        with self.eng.lock:
            return {c: list(v) for c, v in self.eng.hist.items()}

    def refresh(self, log: bool = True) -> list[dict]:
        hist = self._bars()
        coins = sorted(hist)
        try:
            self.d = self.fetch(coins) or {}
        except Exception as e:  # noqa: BLE001 — аналитика не должна мешать торговле
            print(f"insight fetch: {type(e).__name__}: {e}", flush=True)
            self.d = {}
        try:                                   # 03.12 (В-3…В-6): потоки ETF, ликвидации, кошельки, макро
            if self.alt is not None:
                sd = self.eng.cfg.state_dir if getattr(self.eng, "persist", True) else None
                self.d["alt"] = self.alt(sd, list(getattr(self.eng.cfg, "coins", []) or coins))
        except Exception as e:  # noqa: BLE001 — аналитика не должна мешать торговле
            print(f"insight altdata: {type(e).__name__}: {e}", flush=True)
        btc = hist.get("BTC")
        rows = []
        for c in coins:
            try:
                rows.append(features(c, hist[c], btc, self.d))
            except Exception as e:  # noqa: BLE001
                import traceback
                where = traceback.extract_tb(e.__traceback__)[-1]
                print(f"insight {c}: {type(e).__name__}: {e} ({Path(where.filename).name}:{where.lineno})", flush=True)
                rows.append({"coin": c})
        self.rows = rows
        if log:
            log_features(self.eng.cfg.state_dir, rows)
        return rows

    def tick(self, now: float) -> None:
        """Раз в час, через 3 минуты после закрытия часа."""
        hour = int(now) - int(now) % 3600
        if hour > self.last_hour and now - hour >= 180:
            self.last_hour = hour
            self.refresh()

    def market(self) -> str:
        if not self.rows:
            self.refresh(log=False)
        return market_text(self.rows, self.d)

    def detail(self, coin: str) -> tuple[str, bytes | None]:
        coin = coin.upper()
        hist = self._bars()
        if coin not in hist:
            return f"Монеты {coin} нет у ботов. Есть: {', '.join(sorted(hist))}.", None
        if not self.d:
            self.refresh(log=False)
        r = features(coin, hist[coin], hist.get("BTC"), self.d)
        png = None
        try:
            png = chart(hist[coin], coin)
        except Exception as e:  # noqa: BLE001
            print(f"ta chart: {type(e).__name__}: {e}", flush=True)
        return detail_text(r), png


def chart(bars: list, coin: str, hours: int = 168) -> bytes | None:
    """PNG: свечи + EMA20/50 + полосы Боллинджера + уровни; ниже RSI и MACD. None, если нет matplotlib."""
    try:
        import matplotlib
    except ImportError:
        return None
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    df = ta.to_frame(bars)
    if len(df) < 30:
        return None
    full = df
    e20, e50 = ta.ema(full["close"], 20), ta.ema(full["close"], 50)
    bb = ta.bollinger(full["close"])
    r = ta.rsi(full["close"])
    m = ta.macd(full["close"])
    view = slice(max(0, len(df) - hours), len(df))
    x = np.arange(len(df))[view]
    v = df.iloc[view]
    fig, (ax, ax2, ax3) = plt.subplots(3, 1, figsize=(8, 6), dpi=110, sharex=True,
                                       gridspec_kw={"height_ratios": [3, 1, 1]})
    up = v["close"] >= v["open"]
    col = np.where(up, "#2e7d32", "#c62828")
    ax.vlines(x, v["low"], v["high"], color=col, linewidth=0.6)
    body = np.maximum((v["close"] - v["open"]).abs().to_numpy(), v["close"].to_numpy() * 1e-5)
    ax.bar(x, body, bottom=np.minimum(v["open"], v["close"]),
           color=col, width=0.7)
    ax.plot(x, e20.iloc[view], color="#1565c0", linewidth=1, label="EMA20")
    ax.plot(x, e50.iloc[view], color="#ef6c00", linewidth=1, label="EMA50")
    ax.fill_between(x, bb["lower"].iloc[view], bb["upper"].iloc[view], color="#90a4ae", alpha=0.15, label="Боллинджер")
    for lv in ta.levels(df.tail(24 * 14), max_levels=4):
        ax.axhline(lv["price"], color="#6a1b9a", linestyle=":", linewidth=0.8)
    ax.set_title(f"{coin} · свечи по 1 ч · {df.index[-1].strftime('%d.%m %H:%M')} UTC", fontsize=10)
    ax.legend(fontsize=7, loc="upper left")
    ax.grid(alpha=0.2)
    ax2.plot(x, r.iloc[view], color="#5d4037", linewidth=1)
    ax2.axhline(70, color="#c62828", linewidth=0.6, linestyle="--")
    ax2.axhline(30, color="#2e7d32", linewidth=0.6, linestyle="--")
    ax2.set_ylabel("RSI", fontsize=8)
    ax2.set_ylim(0, 100)
    h = m["hist"].iloc[view]
    ax3.bar(x, h, color=np.where(h >= 0, "#2e7d32", "#c62828"), width=0.8)
    ax3.plot(x, m["macd"].iloc[view], color="#1565c0", linewidth=0.8)
    ax3.plot(x, m["signal"].iloc[view], color="#ef6c00", linewidth=0.8)
    ax3.set_ylabel("MACD", fontsize=8)
    ticks = x[:: max(1, len(x) // 7)]
    ax3.set_xticks(ticks)
    ax3.set_xticklabels([df.index[i].strftime("%d.%m %H") for i in ticks], fontsize=7)
    for a in (ax, ax2, ax3):
        a.tick_params(axis="y", labelsize=7)
    fig.text(0.99, 0.005, "бумажный счёт · подсказка, не сигнал", ha="right", fontsize=6, color="#777")
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()
