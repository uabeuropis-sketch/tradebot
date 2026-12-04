"""Органы чувств мозга для полок, которые до 04.12 не узнавались (Станислав 04.12: «мозг не видит 87 тем, не читает
рынок, не видит ширину» — распознавалось 42 из 87).

Три источника, все без сетевых вызовов в торговом цикле:
  * данные, которые модель уже собирает: свечи всех монет (e.hist), кэш derivs (Hyperliquid: объём, OI, ход за сутки;
    Deribit: базис срочных фьючерсов; страх/жадность), снимок altdata.json (ETF, макро S&P/VIX/DXY, открытый интерес
    Bybit, ликвидации), календарь событий config/events.csv;
  * слова в календаре событий (разблокировка, листинг, ETF, хардфорк, SEC…) → своя полка;
  * ручные метки kb_tags.json: Центр, разведка или мозг (think.py, поле «shelf») ставят полку по новости на срок —
    так узнаются полки, у которых нет цифрового признака (взлом, война, банковский кризис).

Признак → полка: SHELF_KEY (ключ правила = id полки). Пороги — как у полок в shelves.py («признаки»).
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

TAGS_FILE = "kb_tags.json"
HALVINGS = (1336348800, 1468195200, 1589155200, 1713571200, 1839801600)   # 2012-05-28 … 2024-04-20, ≈2028-04

# полки, которые узнаются здесь (ключ правила = id полки)
SHELF_KEY = [
    "fear_extreme", "oi_build_up", "deleveraging", "basis_wide", "basis_negative", "etf_flows_big", "risk_off_macro",
    "stocks_vix_spike", "circuit_breaker", "stocks_bull", "stocks_bear", "stocks_earnings", "blowoff_top",
    "double_top", "double_bottom", "overextended", "coin_leverage_crash", "illiquid_alt", "cme_gap", "halving_cycle",
    "narrative_rotation", "token_unlock", "listing_pump", "regulation", "etf_launch_day", "network_upgrade",
    "delisting", "tge_airdrop", "fed_emergency", "index_inclusion", "exchange_outage", "adl_event",
]
# слова календаря событий → полка (регистр не важен)
EVENT_WORDS = [
    (r"разблок|unlock", "token_unlock"), (r"листинг|listing", "listing_pump"), (r"делистинг|delist", "delisting"),
    (r"\bETF\b", "etf_launch_day"), (r"хардфорк|hard ?fork|обновлен\w* сети|upgrade", "network_upgrade"),
    (r"\bTGE\b|airdrop|раздач", "tge_airdrop"), (r"\bSEC\b|закон|регулятор|CFTC", "regulation"),
    (r"экстренн|emergency", "fed_emergency"), (r"включени\w* в индекс|S&P 500 rebalanc", "index_inclusion"),
    (r"халвинг|halving", "halving_cycle"),
]
_OI: list[tuple[float, float]] = []      # (время, OI BTC на Hyperliquid) — своя история, раз в час из detect


def _ema(xs: list[float], n: int) -> float:
    k, v = 2 / (n + 1), xs[0]
    for x in xs[1:]:
        v = x * k + v * (1 - k)
    return v


def _sd(xs: list[float]) -> float:
    if len(xs) < 3:
        return 0.0
    m = sum(xs) / len(xs)
    return (sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) ** 0.5


def _pivots(h, w: int = 12) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    """Локальные максимумы и минимумы часовых свечей (окно ±w)."""
    hi, lo = [], []
    for i in range(w, len(h) - w):
        seg = h[i - w:i + w + 1]
        if h[i].high >= max(b.high for b in seg):
            hi.append((i, h[i].high))
        if h[i].low <= min(b.low for b in seg):
            lo.append((i, h[i].low))
    return hi, lo


def tags(state_dir, now: float) -> list[dict]:
    """Ручные метки полок с не истёкшим сроком: [{shelf, until, why, by}]."""
    if not state_dir:
        return []
    try:
        d = json.loads((Path(state_dir) / TAGS_FILE).read_text())
    except (OSError, ValueError):
        return []
    return [x for x in d if isinstance(x, dict) and float(x.get("until", 0)) > now and x.get("shelf")]


def add_tag(state_dir, shelf: str, hours: float, why: str, by: str = "мозг", now: float | None = None) -> str:
    """Поставить полку по новости на срок (≤ 72 ч). Возвращает текст для журнала."""
    from . import SHELF
    now = now or time.time()
    if shelf not in SHELF:
        return f"полки «{shelf}» нет в базе"
    hours = max(1.0, min(72.0, float(hours or 24)))
    p = Path(state_dir) / TAGS_FILE
    cur = [x for x in tags(state_dir, now) if x["shelf"] != shelf]
    cur.append({"shelf": shelf, "until": now + hours * 3600, "why": str(why)[:200], "by": by, "t": now})
    try:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False))
        tmp.replace(p)
    except OSError as e:
        return f"метка не записана: {e}"
    return f"полка «{SHELF[shelf]['name']}» на {hours:g} ч: {why}"


def features(e, f: dict, now: float) -> None:
    """Дописывает признаки в f (на месте). Ничего не роняет: каждый источник отдельно."""
    f["now"] = now
    hist = getattr(e, "hist", {}) or {}
    h = hist.get("BTC") or []
    if len(h) >= 250:
        hh = h[-240:]
        hi, lo = _pivots(hh)
        px = hh[-1].close
        # двойная вершина: два максимума в 1% друг от друга, между ними ≥ 24 ч и провал ≥ 3%, цена ушла ниже на 2%
        if len(hi) >= 2:
            (i1, p1), (i2, p2) = hi[-2], hi[-1]
            mid = min(b.low for b in hh[i1:i2 + 1])
            if i2 - i1 >= 24 and abs(p2 / p1 - 1) < 0.01 and mid < min(p1, p2) * 0.97 and px < min(p1, p2) * 0.98:
                f["double_top"] = round(px / max(p1, p2) - 1, 3)
        if len(lo) >= 2:
            (i1, p1), (i2, p2) = lo[-2], lo[-1]
            mid = max(b.high for b in hh[i1:i2 + 1])
            if i2 - i1 >= 24 and abs(p2 / p1 - 1) < 0.01 and mid > max(p1, p2) * 1.03 and px > max(p1, p2) * 1.02:
                f["double_bottom"] = round(px / min(p1, p2) - 1, 3)
        # кульминация роста: 3 дня +12% и верхняя тень ≥ 3% за сутки
        up_wick = max(((b.high - max(b.open, b.close)) / b.close for b in h[-24:]), default=0)
        f["up_wick"] = up_wick
        # гэп CME: в понедельник — разрыв между пятницей 21:00 UTC и воскресеньем 23:00 UTC
        tm = time.gmtime(now)
        if tm.tm_wday == 0:
            by_t = {b.t: b for b in h[-120:]}
            day0 = now - (now % 86400)
            fri = by_t.get(int(day0 - 3 * 86400 + 20 * 3600))
            sun = by_t.get(int(day0 - 3600))
            if fri and sun:
                f["cme_gap"] = round(sun.close / fri.close - 1, 4)
    # теханализ BTC (tradebot/ta.py): свечные модели последних 3 часов и дивергенция RSI — сигналы разворота
    if len(h) >= 120:
        try:
            from .. import ta
            df = ta.to_frame(h[-200:])
            f["ta_candles"] = ta.last_candles(df, 3)
            f["ta_div"] = ta.rsi_divergence(df)
        except Exception:  # noqa: BLE001
            pass
    # монеты: перерастяжение, обвал одной монеты, ротация
    over, crash, rel7 = [], [], {}
    btc24 = (h[-1].close / h[-25].close - 1) if len(h) >= 25 else 0.0
    for c, hh in hist.items():
        if c == "BTC" or "_" in c or len(hh) < 170:
            continue
        cl = [b.close for b in hh[-170:]]
        e48 = _ema(cl[-96:], 48)
        dev = [x / _ema(cl[max(0, i - 96):i + 1], 48) - 1 for i, x in enumerate(cl) if i >= 48][-120:]
        sd = _sd(dev)
        if sd > 0 and abs(cl[-1] / e48 - 1) > 3 * sd and abs(cl[-1] / e48 - 1) > 0.05:
            over.append(f"{c} {cl[-1] / e48 - 1:+.0%}")
        if cl[-1] / cl[-7] - 1 < -0.15 and btc24 > -0.03:
            crash.append(f"{c} {cl[-1] / cl[-7] - 1:+.0%} за 6 ч")
        rel7[c] = cl[-1] / cl[-169] - 1 - ((h[-1].close / h[-169].close - 1) if len(h) >= 169 else 0)
    if over:
        f["overextended"] = over[:5]
    if crash:
        f["coin_crash"] = crash[:5]
    if len(rel7) >= 8:
        top = sorted(rel7.values(), reverse=True)
        med = top[len(top) // 2]
        if top[2] > 0.20 and med < 0.05:
            f["rotation"] = [c for c, v in sorted(rel7.items(), key=lambda x: -x[1])[:3]]
    # derivs: Hyperliquid (объём, OI), Deribit (базис), страх/жадность — из кэша
    try:
        from ..crypto import derivs
        hl = (derivs._cache.get("hl") or (0, None))[1] or {}
        if hl.get("BTC"):
            oi = float(hl["BTC"].get("oi_usd") or 0)
            if oi > 0 and (not _OI or now - _OI[-1][0] >= 1800):
                _OI.append((now, oi))
                del _OI[:-60]
            old = [v for t, v in _OI if now - t >= 20 * 3600]
            if old:
                f["oi_chg_24h_hl"] = oi / old[-1] - 1
        thin = sorted(c for c, v in hl.items() if c in hist and "_" not in c and 0 < float(v.get("vol_24h") or 0) < 2e6)
        if thin:
            f["illiquid"] = thin[:6]
        fut = (derivs._cache.get("dbfut:BTC") or (0, None))[1] or []
        near = [x for x in fut if x.get("days", 0) >= 7]
        if near:
            f["basis_ann"] = near[0]["basis_ann"]
    except Exception:  # noqa: BLE001
        pass
    # altdata.json (раз в час на диске): ETF, макро, OI Bybit, ликвидации
    sd = getattr(getattr(e, "cfg", None), "state_dir", None)
    if sd:
        try:
            from ..crypto import altdata
            alt = altdata.cached_load(Path(sd), ttl=600) or {}
        except Exception:  # noqa: BLE001
            alt = {}
        etf = (alt.get("etf") or {}).get("btc") or {}
        if etf.get("flow") is not None:
            f["etf_flow"], f["etf_sum5"] = etf.get("flow"), etf.get("sum5")
        m = alt.get("macro") or {}
        for k in ("spx", "vix", "dxy", "ndx"):
            if (m.get(k) or {}).get("value") is not None:
                f[k] = m[k]["value"]
                f[k + "_chg"] = m[k].get("chg_1d")
        pos = (alt.get("pos") or {}).get("BTC") or {}
        if pos.get("oi_chg_24h") is not None:
            f["oi_chg_24h"] = pos["oi_chg_24h"]
        lq = (alt.get("liq") or {}).get("BTC") or {}
        if lq:
            f["liq_long"], f["liq_short"] = lq.get("long", 0), lq.get("short", 0)
        src = alt.get("sources") or {}
        f["feeds_fail"] = sorted(k for k, v in (src.get("fail") or {}).items() if v and not (src.get("ok") or {}).get(k))
        f["tags"] = tags(sd, now)
    # последняя свежая цена: стоит ли лента (сбой биржи / API)
    if h and now - h[-1].t > 3 * 3600:
        f["stale_h"] = round((now - h[-1].t) / 3600, 1)
    # календарь событий на 48 ч вперёд/24 ч назад: слова → полка
    try:
        from ..crypto import events
        near_ev = [x for x in events.load() if -24 * 3600 <= x["t"] - now <= 48 * 3600]
        f["ev_names"] = [x["name"] for x in near_ev]
    except Exception:  # noqa: BLE001
        pass


def _g(f, k, d=0.0):
    v = f.get(k)
    return d if v is None or v == "" else v


def rules(f: dict) -> dict[str, tuple[float, str]]:
    r: dict[str, tuple[float, str]] = {}
    if f.get("fng") is not None and f["fng"] < 20:
        r["fear_extreme"] = (0.6 + 0.2 * (f["fng"] < 10), f"страх/жадность {f['fng']:.0f}")
    oi = f.get("oi_chg_24h", f.get("oi_chg_24h_hl"))
    if oi is not None:
        if oi > 0.08 and abs(_g(f, "ret24")) < 0.02:
            r["oi_build_up"] = (0.6, f"открытый интерес BTC {oi:+.0%} за сутки при цене {_g(f, 'ret24'):+.1%}")
        if oi < -0.10:
            r["deleveraging"] = (0.6 + 0.1 * (_g(f, "ret24") < -0.03), f"открытый интерес BTC {oi:+.0%} за сутки")
    if f.get("liq_long", 0) and f.get("liq_long", 0) > 5 * max(1.0, f.get("liq_short", 0)) and f["liq_long"] > 5e6:
        r["adl_event"] = (0.5, f"ликвидации лонгов ${f['liq_long'] / 1e6:.0f} млн за час — риск авто-делевереджа")
    b = f.get("basis_ann")
    if b is not None:
        if b > 0.15:
            r["basis_wide"] = (0.6 + 0.2 * (b > 0.25), f"базис Deribit {b:.0%} годовых")
        if b < 0:
            r["basis_negative"] = (0.7, f"базис Deribit {b:.1%} годовых — бэквордация")
    if f.get("etf_flow") is not None and (abs(f["etf_flow"]) >= 500 or abs(_g(f, "etf_sum5")) >= 1500):
        r["etf_flows_big"] = (0.6, f"ETF BTC за день {f['etf_flow']:+.0f} млн $, 5 дней {_g(f, 'etf_sum5'):+.0f}")
    vix, vc, sc = f.get("vix"), _g(f, "vix_chg"), _g(f, "spx_chg")
    if vix is not None and (vix > 30 or vc > 0.20):
        r["stocks_vix_spike"] = (0.7, f"VIX {vix:.0f} ({vc:+.0%} за день)")
    if sc < -0.02 or (vix is not None and vix > 25 and _g(f, "dxy_chg") > 0.005):
        r["risk_off_macro"] = (0.6 + 0.1 * (sc < -0.03), f"S&P {sc:+.1%}, VIX {vix or 0:.0f}, DXY {_g(f, 'dxy_chg'):+.1%}")
    if sc < -0.07:
        r["circuit_breaker"] = (0.8, f"S&P {sc:+.1%} за день — уровень остановки торгов")
    if vix is not None:
        if vix < 16 and sc > -0.01:
            r["stocks_bull"] = (0.5, f"VIX {vix:.0f} — спокойный рынок акций")
        if vix > 28 and sc < 0:
            r["stocks_bear"] = (0.55, f"VIX {vix:.0f}, S&P {sc:+.1%}")
    if f.get("now"):
        tm = time.gmtime(f["now"])
        if (tm.tm_mon in (1, 4, 7, 10) and tm.tm_mday >= 10) or (tm.tm_mon in (2, 5, 8, 11) and tm.tm_mday <= 7):
            r["stocks_earnings"] = (0.5, "сезон отчётностей США")
    if _g(f, "ret72") > 0.12 and _g(f, "up_wick") > 0.03:
        r["blowoff_top"] = (0.6, f"3 дня {_g(f, 'ret72'):+.0%}, верхняя тень {_g(f, 'up_wick'):.1%}")
    if f.get("double_top") is not None:
        r["double_top"] = (0.6, f"двойная вершина BTC, цена {f['double_top']:+.1%} от неё")
    if f.get("double_bottom") is not None:
        r["double_bottom"] = (0.6, f"двойное дно BTC, цена {f['double_bottom']:+.1%} от него")
    if f.get("overextended"):
        r["overextended"] = (0.6, "перерастянуты от средней: " + ", ".join(f["overextended"]))
    if f.get("coin_crash"):
        r["coin_leverage_crash"] = (0.7, "обвал монеты без BTC: " + ", ".join(f["coin_crash"]))
    if f.get("illiquid"):
        r["illiquid_alt"] = (0.5, "тонкие монеты (< $2 млн за сутки): " + ", ".join(f["illiquid"]))
    if f.get("cme_gap") is not None and abs(f["cme_gap"]) > 0.01:
        r["cme_gap"] = (0.6, f"гэп CME {f['cme_gap']:+.1%} к пятнице")
    if f.get("rotation"):
        r["narrative_rotation"] = (0.6, "неделя: вперёд ушли " + ", ".join(f["rotation"]) + " при слабой середине")
    if f.get("now"):
        last = max((x for x in HALVINGS if x <= f["now"]), default=0)
        mo = (f["now"] - last) / (30.4 * 86400) if last else 99
        nxt = min((x for x in HALVINGS if x > f["now"]), default=0)
        to = (nxt - f["now"]) / (30.4 * 86400) if nxt else 99
        if mo <= 18 or 30 <= mo <= 40 or to <= 6:
            ph = "рост после халвинга" if mo <= 18 else ("медвежья фаза цикла" if to > 6 else "перед халвингом")
            r["halving_cycle"] = (0.5, f"{ph}: {mo:.0f} мес после халвинга")
    tc, dv = set(f.get("ta_candles") or []), f.get("ta_div", "")
    bull = tc & {"hammer", "bull_engulf", "morning_star", "bull_pin"}
    bear = tc & {"shooting_star", "bear_engulf", "evening_star", "bear_pin"}
    if dv == "bull" or (bull and _g(f, "ret24") < -0.02):
        r["turn_up"] = max(r.get("turn_up", (0, "")), (0.55 + 0.1 * bool(dv == "bull" and bull),
                           "теханализ BTC: " + ", ".join(sorted(bull) + (["бычья дивергенция RSI"] if dv == "bull" else []))))
    if dv == "bear" or (bear and _g(f, "ret24") > 0.02):
        r["turn_down"] = max(r.get("turn_down", (0, "")), (0.55 + 0.1 * bool(dv == "bear" and bear),
                             "теханализ BTC: " + ", ".join(sorted(bear) + (["медвежья дивергенция RSI"] if dv == "bear" else []))))
    if f.get("stale_h") is not None:
        r["exchange_outage"] = (0.8, f"цены BTC не обновлялись {f['stale_h']} ч")
    for nm in f.get("ev_names") or []:
        for pat, sid in EVENT_WORDS:
            if re.search(pat, nm, re.I):
                r[sid] = max(r.get(sid, (0, "")), (0.7, f"календарь: {nm}"))
    for t in f.get("tags") or []:
        r[t["shelf"]] = max(r.get(t["shelf"], (0, "")), (0.8, f"метка {t.get('by', '')}: {t.get('why', '')}"))
    return r


def coverage() -> dict:
    """Сколько полок мозг узнаёт сам (цифры и календарь); остальные — меткой по новости (add_tag)."""
    from . import DETECT, SHELVES
    return {"shelves": len(SHELVES), "auto": len(DETECT),
            "only_tag": sorted(h["id"] for h in SHELVES if not h["detect"])}


def enabled() -> bool:
    return os.getenv("KB_SENSE", "on").strip().lower() not in ("off", "no", "0")
