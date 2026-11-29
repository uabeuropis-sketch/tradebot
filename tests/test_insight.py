"""Инструменты анализа (29.11): теханализ, матстатистика, деривативы, база признаков, /market и /ta."""
import csv
import math

import numpy as np
import pandas as pd

from tradebot import quant, ta
from tradebot.crypto import derivs, insight
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar

T0 = 1_764_000_000 - 1_764_000_000 % 3600


def _walk(n=400, drift=0.0, seed=1, start=100.0):
    rng = np.random.default_rng(seed)
    r = rng.normal(drift, 0.01, n)
    c = start * np.exp(np.cumsum(r))
    o = np.r_[start, c[:-1]]
    hi = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.003, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.003, n)))
    return [Bar(T0 + i * 3600, float(o[i]), float(hi[i]), float(lo[i]), float(c[i])) for i in range(n)]


def _df(bars):
    return ta.to_frame(bars)


# ---------------- теханализ ----------------
def test_indicators_are_sane_and_have_no_lookahead():
    df = _df(_walk(300, drift=0.002))
    full = ta.macd(df["close"])["macd"]
    cut = ta.macd(df["close"].iloc[:200])["macd"]
    assert np.allclose(full.iloc[:200].dropna(), cut.dropna())          # прошлое не меняется от будущего
    a = ta.adx(df).iloc[-1]
    assert 0 <= a["adx"] <= 100 and a["plus_di"] > a["minus_di"]       # рост → +DI сильнее
    assert ta.supertrend(df)["dir"].iloc[-1] in (1, -1)
    bb = ta.bollinger(df["close"]).dropna()
    assert (bb["upper"] >= bb["lower"]).all()
    st = ta.stochastic(df)["k"].dropna()
    assert st.between(0, 100).all()
    assert ta.efficiency_ratio(df["close"], 10).dropna().between(0, 1).all()
    assert not np.isnan(ta.kama(df["close"]).iloc[-1]) and not np.isnan(ta.hma(df["close"], 16).iloc[-1])
    assert ta.parabolic_sar(df).notna().sum() > 200
    ich = ta.ichimoku(df)
    assert ich["span_b"].notna().sum() > 100
    df["volume"] = 1000.0
    assert ta.vwap(df, 24).notna().sum() > 200 and ta.mfi(df).dropna().between(0, 100).all()
    assert ta.obv(df).iloc[-1] != 0


def test_candle_patterns_detect_textbook_cases():
    rows = [(100 - i, 100.5 - i, 99 - i, 99 - i) for i in range(6)]          # падение
    rows.append((94.0, 94.2, 91.0, 93.9))                                  # молот: длинная нижняя тень
    rows.append((93.5, 93.6, 92.5, 92.8))                                  # красная
    rows.append((92.6, 95.0, 92.5, 94.8))                                  # бычье поглощение
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"])
    c = ta.candles(df)
    assert c["hammer"].iloc[6]
    assert c["bull_engulf"].iloc[8]
    assert "bull_engulf" in ta.last_candles(df, 1)
    assert set(ta.CANDLE_NAMES) == set(c.columns)


def test_levels_double_bottom_and_channel():
    # два дна около 90 с горбом 100 между ними, затем пробой шеи вверх
    path = list(np.linspace(100, 90, 15)) + list(np.linspace(90, 100, 15)) + list(np.linspace(100, 90.3, 15)) + \
        list(np.linspace(90.3, 103, 15))
    df = pd.DataFrame({"open": path, "close": path, "high": [p * 1.001 for p in path], "low": [p * 0.999 for p in path]})
    assert ta.double_top_bottom(df) == "double_bottom"
    lv = ta.levels(df)
    assert any(abs(x["price"] - 90) < 1 and x["touches"] >= 2 for x in lv)
    ch = ta.regression_channel(pd.Series(np.exp(np.linspace(0, 0.48, 49)) * 100), 48)
    assert abs(ch["slope_pct"] - 1.005) < 0.01 and ch["r2"] > 0.999
    fib = ta.fibonacci(df)
    assert set(fib) == {"0.236", "0.382", "0.500", "0.618", "0.786"}


# ---------------- матстатистика ----------------
def test_metrics_psr_and_deflated_sharpe():
    rng = np.random.default_rng(3)
    good = rng.normal(0.002, 0.01, 500)
    noise = rng.normal(0.0, 0.01, 500)
    m = quant.metrics(good)
    assert m["sharpe"] > 2 and m["max_dd"] < 0 and m["n"] == 500
    assert quant.psr(good) > 0.99 and quant.psr(noise) < 0.95
    # тот же ряд, но выбран лучшим из 1000 попыток — уверенности меньше
    assert quant.deflated_sharpe(good, 1000) < quant.psr(good)
    assert abs(quant.norm_ppf(0.975) - 1.959964) < 1e-5 and abs(quant.norm_cdf(0) - 0.5) < 1e-12


def test_trade_stats_kelly_and_monte_carlo():
    pnl = [10, -5, 10, -5, -5, 10]
    s = quant.trade_stats(pnl)
    assert s["win_rate"] == 0.5 and s["profit_factor"] == 2.0 and s["payoff"] == 2.0 and s["max_loss_streak"] == 2
    assert abs(quant.kelly(0.5, 2.0) - 0.25) < 1e-12 and quant.kelly(0.3, 1.0) < 0
    mc = quant.monte_carlo([0.02, -0.01] * 50, n_paths=500)
    assert mc["median"] > 0 and mc["dd_p95"] <= mc["dd_median"] <= 0 and 0 <= mc["p_ruin"] <= 1
    assert quant.monte_carlo([])["median"] == 0.0


def test_hurst_variance_ratio_and_pairs():
    rng = np.random.default_rng(5)
    trend = np.exp(np.cumsum(np.abs(rng.normal(0.003, 0.002, 600)) + rng.normal(0, 0.001, 600)))
    x = np.zeros(600)
    for i in range(1, 600):                      # возврат к среднему (AR(1) с φ=0.5)
        x[i] = 0.5 * x[i - 1] + rng.normal(0, 0.01)
    mr = np.exp(x) * 100
    assert quant.hurst(trend) > quant.hurst(mr)
    assert quant.variance_ratio(mr) < 1
    assert quant.adf_stat(x) < -2.86                # стационарный ряд
    assert quant.adf_stat(np.cumsum(rng.normal(0, 1, 600))) > -2.86   # случайное блуждание — нет
    assert 0 < quant.half_life(x) < 5
    b, corr = quant.beta_corr(mr * 1.0, mr)
    assert abs(b - 1) < 1e-9 and abs(corr - 1) < 1e-9


def test_regime_and_walk_forward_and_logit():
    up = _df(_walk(400, drift=0.004, seed=2))
    assert quant.regime(up)["label"] in ("trend_up", "storm")
    assert quant.regime(up.head(20))["label"] == "unknown"
    sp = quant.walk_forward_splits(100, 50, 10)
    assert len(sp) == 5 and all(max(tr) < min(te) for tr, te in sp)
    rng = np.random.default_rng(0)
    X = rng.normal(size=(400, 2))
    y = (X[:, 0] + 0.1 * rng.normal(size=400) > 0).astype(float)
    model = quant.logit_fit(X, y)
    acc = ((quant.logit_predict(model, X) > 0.5) == y).mean()
    assert acc > 0.9


# ---------------- деривативы ----------------
def test_parse_hyperliquid_and_book():
    payload = [{"universe": [{"name": "BTC"}, {"name": "kPEPE"}]},
               [{"funding": "0.0000125", "openInterest": "1000", "markPx": "90000", "prevDayPx": "88000",
                 "premium": "0.0002", "dayNtlVlm": "5e9"},
                {"funding": "-0.00002", "openInterest": "5e8", "markPx": "0.01", "prevDayPx": "0.01",
                 "premium": "0", "dayNtlVlm": "1e7"}]]
    hl = derivs.parse_hyperliquid(payload)
    assert set(hl) == {"BTC", "PEPE"}
    assert math.isclose(hl["BTC"]["funding_ann"], 0.0000125 * 24 * 365) and hl["BTC"]["oi_usd"] == 9e7
    b = derivs.book_stats({"pricebook": {"bids": [{"price": "99.9", "size": "10"}, {"price": "90", "size": "999"}],
                                         "asks": [{"price": "100.1", "size": "5"}]}})
    assert 19 < b["spread_bps"] < 21 and b["imbalance"] > 0          # дальняя заявка 90 вне полосы ±0.5%


def test_derivs_network_errors_are_soft(monkeypatch):
    import requests

    def boom(*a, **k):
        raise requests.ConnectionError("нет сети")
    derivs._cache.clear()
    monkeypatch.setattr(derivs.requests, "post", boom)
    monkeypatch.setattr(derivs.requests, "get", boom)
    snap = derivs.snapshot(["SOL"])
    assert snap["hl"] == {} and snap["fng"] == {} and snap["books"] == {"SOL": {}}


# ---------------- признаки, база, Telegram ----------------
FAKE_D = {"hl": {"SOL": {"funding_1h": 0.00005, "funding_ann": 0.438, "oi_usd": 5e8, "premium": 0.0003,
                         "vol_24h": 1e9}},
          "books": {"SOL": {"spread_bps": 1.2, "imbalance": 0.5}}, "fng": {"value": 72, "label": "Greed"},
          "dvol": {"BTC": {"dvol": 48.0, "dvol_24h_ago": 45.0}}}


def _eng(tmp_path):
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL", "BTC"], state_dir=tmp_path), persist=True)
    e.hist["SOL"] = _walk(400, drift=0.001, seed=4)
    e.hist["BTC"] = _walk(400, drift=0.001, seed=4, start=90000)
    return e


def test_features_text_and_database(tmp_path):
    e = _eng(tmp_path)
    r = insight.features("SOL", e.hist["SOL"], e.hist["BTC"], FAKE_D)
    assert set(r) <= set(insight.FEATURE_COLS)
    for k in ("rsi", "adx", "regime", "funding_ann", "book_imb", "beta_btc", "fng", "dvol_btc"):
        assert r.get(k) not in (None, ""), k
    assert any("фандинг" in h for h in insight.hints(r)) and any("стакан" in h for h in insight.hints(r))
    txt = insight.detail_text(r)
    assert "SOL" in txt and "Hyperliquid" in txt and "не сигнал" in txt
    mt = insight.market_text([r], FAKE_D)
    assert "страх/жадность 72" in mt and "DVOL BTC 48" in mt

    ins = insight.Insight(e, fetch=lambda coins: FAKE_D)
    ins.refresh()
    path = tmp_path / insight.FEATURES_FILE
    rows = list(csv.DictReader(path.open()))
    assert len(rows) == 2 and rows[0]["fwd_ret_1h"] == ""
    ins.refresh()
    assert len(list(csv.DictReader(path.open()))) == 2                       # без повторов за тот же час
    # через час у прошлой строки появляется «что было дальше»
    for c in ("SOL", "BTC"):
        b = e.hist[c][-1]
        e.hist[c].append(Bar(b.t + 3600, b.close, b.close * 1.02, b.close, b.close * 1.01))
    ins.refresh()
    rows = list(csv.DictReader(path.open()))
    assert len(rows) == 4
    assert abs(float(rows[0]["fwd_ret_1h"]) - 0.01) < 1e-6


def test_insight_tick_runs_hourly(tmp_path):
    e = _eng(tmp_path)
    calls = []
    ins = insight.Insight(e, fetch=lambda coins: calls.append(1) or {})
    ins.tick(T0 + 100)          # меньше 3 минут после часа — ждём
    assert not calls
    ins.tick(T0 + 200)
    ins.tick(T0 + 400)          # тот же час — второй раз не считаем
    assert len(calls) == 1


def test_market_and_ta_commands_in_telegram(tmp_path, monkeypatch):
    from tradebot.crypto import panel as P
    e = _eng(tmp_path)
    e.insight = insight.Insight(e, fetch=lambda coins: FAKE_D)
    p = P.CryptoPanel(e, token="x", chat_id="1", partner_ids="2", viewer_ids="3", group_id="-100")
    p._call = lambda method, **kw: {}
    sent = []

    class R:
        ok = True
    monkeypatch.setattr(P.requests, "post", lambda url, **kw: sent.append(url.rsplit("/", 1)[-1]) or R())
    ans = p.reply({"chat": {"id": 3, "type": "private"}, "from": {"id": 3, "first_name": "Зритель"},
                   "text": "/market", "message_id": 1})
    assert "Рынок сейчас" in (ans or "") or any(s == "sendMessage" for s in sent)
    p.reply({"chat": {"id": 1, "type": "private"}, "from": {"id": 1, "first_name": "Стас"},
             "text": "/ta sol", "message_id": 2})
    assert "sendPhoto" in sent
    txt, png = e.insight.detail("XRP")
    assert "нет у ботов" in txt and png is None
    assert "/market" in P.HELP and "/market" in P.VIEW_CMDS and "/ta" in P.VIEW_CMDS


def test_duplicate_hours_do_not_break_features():
    """Сервер 29.11: повтор часа в истории давал «truth value of a Series is ambiguous» и терял строку базы."""
    bars = _walk(400, drift=0.001, seed=9)
    dup = []
    for b in bars:
        dup.append(b)
        if b.t % (3 * 3600) == 0:
            dup.append(b)                                  # тот же час ещё раз
    df = ta.to_frame(dup)
    assert df.index.is_unique and len(df) == 400
    r = insight.features("BNB", dup, dup, FAKE_D)
    assert r.get("rsi") not in (None, "") and "divergence" in r and "support" in r
    # фигуры на прямом индексе с повторами тоже не падают
    raw = pd.DataFrame([{"open": b.open, "high": b.high, "low": b.low, "close": b.close} for b in dup],
                       index=pd.to_datetime([b.t for b in dup], unit="s", utc=True))
    assert ta.rsi_divergence(raw) in ("", "bull", "bear")
