"""Альтернативные данные «как у фондов» (03.12.2026, план «До фондов», пункты В-3…В-6).

Станислав, 03.12: «закачать полную базу данных для мозга, для работы по рынку, так как у крупных игроков».
Фонды (CTA, квант-команды мульти-менеджеров, крипто-маркетмейкеры) кроме цены смотрят:
  • ПОТОКИ ДЕНЕГ — притоки/оттоки спотовых ETF на BTC и ETH (Farside, по дням);
  • ПОЗИЦИОНИРОВАНИЕ — кого ликвидируют (лонги или шорты) и перекос счетов в лонг/шорт, изменение открытого
    интереса (OKX — история ликвидаций открыто, Bybit — соотношение счетов и открытый интерес);
  • «УМНЫЕ ДЕНЬГИ» — что держат сейчас лучшие живущие кошельки Hyperliquid (позиции открыты всем);
  • МАКРО — индекс доллара, доходность 10-летних облигаций США, S&P 500, Nasdaq, VIX, золото (Yahoo, запасной — FRED)
    и часы до ближайшей новости из календаря событий (config/events.csv).

Как устроено. Раз в час поток признаков (insight.Insight.refresh, вне замка движка) зовёт snapshot(): каждый источник
отдельно, с кэшем и паузой после отказа; сбой одного не трогает остальные и тем более торговлю. Итог — altdata.json
(уходит в отчёты), колонки в features.csv, справка мозгу (advisory_votes).

Уровень доверия (docs/BRAIN_DATA_RU.md): это ДАННЫЕ, уровень 4 «гипотеза». В подсчёт голосов отделов они не входят:
мозг видит справку «кошельки лучших / деривативы / потоки ETF», журнал доверия считает, правы ли они (прогноз → факт),
и только после ≥30 сделок с точностью ≥55% — карточкой Станиславу о переводе в голос (docs/STRATEGY_PROCESS_RU.md).
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

FARSIDE = {"btc": "https://farside.co.uk/btc/", "eth": "https://farside.co.uk/eth/"}
OKX = "https://www.okx.com/api/v5/public"
BYBIT = "https://api.bybit.com/v5/market"
HL_INFO = "https://api.hyperliquid.xyz/info"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/"
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="
UA = {"User-Agent": "Mozilla/5.0 (compatible; research-bot/1.0)", "Accept": "text/html,application/json"}
FILE = "altdata.json"

# макро: колонка → (символ Yahoo, ряд FRED для запасного пути или None)
MACRO = {"dxy": ("DX-Y.NYB", None), "us10y": ("^TNX", "DGS10"), "spx": ("^GSPC", "SP500"),
         "ndx": ("^IXIC", "NASDAQCOM"), "vix": ("^VIX", "VIXCLS"), "gold": ("GC=F", None)}
LIQ_COINS = ("BTC", "ETH", "SOL", "DOGE", "XRP")       # где ликвидации большие и есть на OKX
TTL = {"etf": 3 * 3600, "macro": 1800, "liq": 600, "ratio": 1800, "wallets": 1800, "ctval": 86400}
FAIL_BACKOFF_S = 600
WALLETS_MAX = 20

_cache: dict[str, tuple[float, object]] = {}
_failed: dict[str, float] = {}
STATS: dict = {"ok": {}, "fail": {}}


def _cached(key: str, ttl: float, fn):
    """Кэш + пауза после отказа: источник не долбим, старое значение лучше пустого."""
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    if now - _failed.get(key, 0.0) < FAIL_BACKOFF_S:
        return hit[1] if hit else None
    try:
        val = fn()
    except Exception as e:  # noqa: BLE001 — внешний источник не должен ломать ничего
        _failed[key] = now
        STATS["fail"][key.split(":")[0]] = f"{type(e).__name__}: {str(e)[:100]}"
        print(f"altdata {key}: {type(e).__name__}: {str(e)[:160]}", flush=True)
        return hit[1] if hit else None
    if val is not None:
        _cache[key] = (now, val)
        STATS["ok"][key.split(":")[0]] = int(now)
    return val


# ---------------- В-3: потоки спотовых ETF (Farside) ----------------
_DATE = re.compile(r"^\d{1,2} [A-Z][a-z]{2} \d{4}$")


def _num(s: str) -> float | None:
    s = (s or "").strip().replace(",", "").replace(" ", "")
    if s in ("", "-", "–", "—"):
        return 0.0
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def parse_farside(html: str) -> list[dict]:
    """Таблица Farside → [{day: 'YYYY-MM-DD', total: млн $}] по возрастанию дат. Скобки — отток, «-» — ноль.
    Строки без итога (праздник, день ещё не посчитан) пропускаем."""
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html or "", flags=re.S | re.I):
        cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S | re.I)]
        if len(cells) < 3 or not _DATE.match(cells[0]):
            continue
        tot = _num(cells[-1])
        if tot is None or all(c.strip() in ("", "-", "–", "—") for c in cells[1:]):
            continue                    # праздник или день ещё не посчитан
        try:
            day = datetime.strptime(cells[0], "%d %b %Y").strftime("%Y-%m-%d")
        except ValueError:
            continue
        out.append({"day": day, "total": tot})
    out.sort(key=lambda r: r["day"])
    return out


def etf_flows(session=None) -> dict:
    """{'btc': {'day', 'flow', 'sum5', 'streak'}, 'eth': {...}} — млн $; streak: дней подряд приток (+) / отток (−)."""
    s = session or requests
    out = {}
    for k, url in FARSIDE.items():
        def go(url=url):
            r = s.get(url, headers=UA, timeout=20)
            r.raise_for_status()
            rows = parse_farside(r.text)
            if not rows:
                raise ValueError("таблица не найдена")
            return rows[-30:]
        rows = _cached(f"etf:{k}", TTL["etf"], go)
        if not rows:
            continue
        last = rows[-1]
        streak = 0
        for r in reversed(rows):
            sg = (r["total"] > 0) - (r["total"] < 0)
            if not sg or (streak and (streak > 0) != (sg > 0)):
                break
            streak += sg
        out[k] = {"day": last["day"], "flow": last["total"], "sum5": round(sum(r["total"] for r in rows[-5:]), 1),
                  "streak": streak}
    return out


# ---------------- В-4: ликвидации и перекос позиций ----------------
def parse_okx_liq(payload: dict, ct_val: float, since_ms: int) -> dict:
    """Ответ OKX liquidation-orders → $ ликвидаций лонгов и шортов после since_ms (сумма sz × ctVal × цена банкротства)."""
    out = {"long": 0.0, "short": 0.0, "n": 0, "full": True}
    oldest = None
    for blk in payload.get("data") or []:
        for x in blk.get("details") or []:
            ts = int(x.get("ts") or 0)
            oldest = ts if oldest is None else min(oldest, ts)
            if ts < since_ms:
                continue
            usd = float(x.get("sz") or 0) * ct_val * float(x.get("bkPx") or 0)
            side = (x.get("posSide") or "").lower()
            if side not in ("long", "short"):                  # одностороннее: продажа закрывает лонг
                side = "long" if (x.get("side") or "").lower() == "sell" else "short"
            out[side] += usd
            out["n"] += 1
    if oldest is not None and oldest > since_ms and out["n"] >= 100:
        out["full"] = False            # страница кончилась раньше часа — это нижняя граница («≥»)
    return out


def okx_liquidations(coin: str, session=None, now: float | None = None) -> dict:
    s = session or requests
    now = now or time.time()

    def ctv():
        r = s.get(f"{OKX}/instruments", params={"instType": "SWAP", "instId": f"{coin}-USDT-SWAP"}, timeout=10)
        r.raise_for_status()
        return float(r.json()["data"][0]["ctVal"])
    ct = _cached(f"ctval:{coin}", TTL["ctval"], ctv)
    if not ct:
        return {}

    def go():
        r = s.get(f"{OKX}/liquidation-orders", timeout=10,
                  params={"instType": "SWAP", "uly": f"{coin}-USDT", "state": "filled", "limit": "100"})
        r.raise_for_status()
        j = r.json()
        if str(j.get("code", "0")) != "0":
            raise ValueError(f"OKX code {j.get('code')}: {j.get('msg')}")
        return parse_okx_liq(j, ct, int((now - 3600) * 1000))
    return _cached(f"liq:{coin}", TTL["liq"], go) or {}


def parse_bybit_ratio(payload: dict) -> float | None:
    lst = (payload.get("result") or {}).get("list") or []
    if not lst:
        return None
    b = float(lst[0].get("buyRatio") or 0)
    return round(b, 4) if b else None


def parse_bybit_oi(payload: dict) -> float | None:
    """Открытый интерес (новые первыми) → изменение за сутки."""
    lst = (payload.get("result") or {}).get("list") or []
    if len(lst) < 25:
        return None
    a, b = float(lst[0]["openInterest"]), float(lst[24]["openInterest"])
    return round(a / b - 1, 5) if b else None


def bybit_positioning(coin: str, session=None) -> dict:
    """Доля счетов Bybit в лонге (0–1) за последний час и изменение открытого интереса за 24 ч."""
    s = session or requests
    from .bybit_mirror import candidates

    def go():
        for sym, _m in candidates(coin)[:2]:
            r = s.get(f"{BYBIT}/account-ratio", params={"category": "linear", "symbol": sym, "period": "1h", "limit": 1},
                      timeout=10)
            r.raise_for_status()
            ratio = parse_bybit_ratio(r.json())
            if ratio is None:
                continue
            r2 = s.get(f"{BYBIT}/open-interest", timeout=10,
                       params={"category": "linear", "symbol": sym, "intervalTime": "1h", "limit": 25})
            r2.raise_for_status()
            return {"long_ratio": ratio, "oi_chg_24h": parse_bybit_oi(r2.json())}
        return {}
    return _cached(f"ratio:{coin}", TTL["ratio"], go) or {}


# ---------------- В-5: что держат лучшие кошельки (Hyperliquid) ----------------
def parse_positions(payload: dict) -> list[dict]:
    from .derivs import HL_ALIASES
    back = {v: k for k, v in HL_ALIASES.items()}
    out = []
    for ap in (payload or {}).get("assetPositions") or []:
        p = ap.get("position") or {}
        szi = float(p.get("szi") or 0)
        if not szi:
            continue
        out.append({"coin": back.get(p.get("coin"), p.get("coin")), "side": 1 if szi > 0 else -1,
                    "usd": abs(float(p.get("positionValue") or 0))})
    return out


def aggregate(wallet_positions: list[list[dict]]) -> dict:
    """Позиции кошельков → по монете: чистый $ (лонг − шорт), сколько кошельков в лонге и в шорте."""
    agg: dict[str, dict] = {}
    for poss in wallet_positions:
        for p in poss:
            a = agg.setdefault(p["coin"], {"net_usd": 0.0, "long": 0, "short": 0})
            a["net_usd"] += p["side"] * p["usd"]
            a["long" if p["side"] > 0 else "short"] += 1
    for a in agg.values():
        a["net_usd"] = round(a["net_usd"])
        n = a["long"] + a["short"]
        a["bias"] = round((a["long"] - a["short"]) / n, 2) if n else 0.0
    return dict(sorted(agg.items(), key=lambda kv: -abs(kv[1]["net_usd"])))


def _json_t(p: Path) -> float:
    """Время сборки списка лучших (поле t ночного пакета), 0 — нет файла."""
    try:
        return float(json.loads(p.read_text()).get("t") or 0)
    except (OSError, ValueError, TypeError):
        return 0.0


def wallets_hourly(state_dir: Path, session=None, pause: float = 0.2) -> dict:
    """Раз в час: позиции лучших кошельков из ночного списка (kb_wallets.json) — «учиться» первыми, до 20.
    Пишет в тот же kb_wallets.json блок positions и время t_pos (доказательство В-5: файл свежее 1 ч)."""
    p = Path(state_dir) / "kb_wallets.json"
    try:
        stale = time.time() - p.stat().st_mtime > 26 * 3600 and not json.loads(p.read_text()).get("t_pos")
    except (OSError, ValueError):
        stale = True
    if stale or time.time() - _json_t(p) > 26 * 3600:
        # список лучших собирает ночной пакет; если его нет или он старше суток — соберём сами (раз в сутки)
        def boot():
            from ..kb import wallets
            return wallets.nightly(state_dir, session)
        _cached("wallets_list", 24 * 3600, boot)
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return {}
    ws = sorted(d.get("wallets") or [], key=lambda w: (w.get("verdict") != "учиться", -float(w.get("pnl_all") or 0)))
    ws = [w for w in ws if w.get("verdict") != "антипример" and w.get("addr")][:WALLETS_MAX]
    if not ws:
        return {}
    s = session or requests.Session()

    def go():
        got, ok = [], 0
        for w in ws:
            try:
                r = s.post(HL_INFO, json={"type": "clearinghouseState", "user": w["addr"]}, timeout=15)
                r.raise_for_status()
                got.append(parse_positions(r.json()))
                ok += 1
            except (requests.RequestException, ValueError, TypeError):
                continue
            time.sleep(pause)
        if not ok:
            raise ValueError("ни один кошелёк не ответил")
        return {"by_coin": aggregate(got), "wallets": ok, "learn": sum(1 for w in ws if w.get("verdict") == "учиться")}
    res = _cached("wallets", TTL["wallets"] - 60, go)
    if not res:
        return {}
    d["positions"], d["t_pos"] = res, int(time.time())
    try:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1))
        tmp.replace(p)
    except OSError as e:
        print(f"kb_wallets write failed: {e}", flush=True)
    return res


# ---------------- В-6: макро ----------------
def parse_yahoo(payload: dict) -> dict:
    """Последняя цена и изменение к закрытию прошлого торгового дня. 03.12: на сервере все chg_1d были 0 — Yahoo
    после закрытия отдаёт последний день дважды (итоговая и живая свеча), и «вчера» совпадало с «сегодня».
    Теперь свечи сворачиваются по дате биржи, прошлое закрытие — последняя свеча с более ранней датой."""
    res = ((payload.get("chart") or {}).get("result") or [None])[0] or {}
    meta = res.get("meta") or {}
    raw = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    ts = res.get("timestamp") or []
    off = int(meta.get("gmtoffset") or 0)
    by_day: dict = {}
    for i, c in enumerate(raw):
        if c is None:
            continue
        day = (int(ts[i]) + off) // 86400 if i < len(ts) else i
        by_day[day] = c
    days = sorted(by_day)
    px = meta.get("regularMarketPrice") or (by_day[days[-1]] if days else None)
    if not px or len(days) < 2:
        return {}
    prev = by_day[days[-2]]
    return {"value": round(float(px), 4), "chg_1d": round(float(px) / prev - 1, 5) if prev else None}


def parse_fred(text: str) -> dict:
    vals = []
    for line in (text or "").splitlines()[1:]:
        parts = line.split(",")
        if len(parts) >= 2:
            try:
                vals.append(float(parts[1]))
            except ValueError:
                continue
    if len(vals) < 2:
        return {}
    return {"value": vals[-1], "chg_1d": round(vals[-1] / vals[-2] - 1, 5) if vals[-2] else None}


def macro(session=None) -> dict:
    s = session or requests
    out = {}
    for col, (ysym, fred) in MACRO.items():
        def go(ysym=ysym, fred=fred):
            try:
                r = s.get(YAHOO + ysym, params={"range": "10d", "interval": "1d"}, headers=UA, timeout=10)
                r.raise_for_status()
                v = parse_yahoo(r.json())
                if v:
                    return dict(v, src="yahoo")
            except (requests.RequestException, ValueError, KeyError, TypeError):
                if not fred:
                    raise
            if not fred:
                raise ValueError("нет данных")
            r = s.get(FRED + fred, headers=UA, timeout=15)
            r.raise_for_status()
            v = parse_fred(r.text)
            if not v:
                raise ValueError("FRED пуст")
            return dict(v, src="fred")
        v = _cached(f"macro:{col}", TTL["macro"], go)
        if v:
            out[col] = v
    return out


def next_event_h(now: float) -> tuple[float | None, str]:
    try:
        from . import events
        nxt = [e for e in events.load() if e["t"] >= now - 3600 and e["impact"] == "high"]
    except Exception:  # noqa: BLE001
        return None, ""
    if not nxt:
        return None, ""
    e = nxt[0]
    return round((e["t"] - now) / 3600, 1), e["name"]


# ---------------- всё вместе ----------------
def snapshot(state_dir: Path | None, coins: list[str], now: float | None = None, session=None) -> dict:
    """Один проход раз в час. Каждый источник отдельно; результат пишется в altdata.json."""
    now = now or time.time()
    out = {"t": int(now), "etf": {}, "liq": {}, "pos": {}, "wallets": {}, "macro": {}, "event": {}}
    for key, fn in (("etf", lambda: etf_flows(session)), ("macro", lambda: macro(session))):
        try:
            out[key] = fn() or {}
        except Exception as e:  # noqa: BLE001
            print(f"altdata {key}: {type(e).__name__}: {e}", flush=True)
    for c in LIQ_COINS:
        try:
            v = okx_liquidations(c, session, now)
            if v:
                out["liq"][c] = v
        except Exception as e:  # noqa: BLE001
            print(f"altdata liq {c}: {type(e).__name__}: {e}", flush=True)
    for c in sorted(set(coins) | {"BTC", "ETH"}):
        try:
            v = bybit_positioning(c, session)
            if v:
                out["pos"][c] = v
        except Exception as e:  # noqa: BLE001
            print(f"altdata pos {c}: {type(e).__name__}: {e}", flush=True)
    if state_dir is not None:
        try:
            out["wallets"] = wallets_hourly(state_dir, session) or {}
        except Exception as e:  # noqa: BLE001
            print(f"altdata wallets: {type(e).__name__}: {e}", flush=True)
    h, name = next_event_h(now)
    out["event"] = {"hours": h, "name": name}
    out["sources"] = {"ok": dict(STATS["ok"]), "fail": dict(STATS["fail"])}
    if state_dir is not None:
        try:
            p = Path(state_dir) / FILE
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1))
            tmp.replace(p)
        except OSError as e:
            print(f"altdata write failed: {e}", flush=True)
    return out


def feature_cols(alt: dict, coin: str) -> dict:
    """Колонки features.csv из снимка: общие (ETF, макро, событие) и по монете (ликвидации, перекос, кошельки)."""
    alt = alt or {}
    e, m = alt.get("etf") or {}, alt.get("macro") or {}
    row = {"etf_flow_btc": (e.get("btc") or {}).get("flow", ""), "etf_sum5_btc": (e.get("btc") or {}).get("sum5", ""),
           "etf_flow_eth": (e.get("eth") or {}).get("flow", ""), "etf_sum5_eth": (e.get("eth") or {}).get("sum5", "")}
    for col in MACRO:
        row[col] = (m.get(col) or {}).get("value", "")
        row[f"{col}_chg"] = (m.get(col) or {}).get("chg_1d", "")
    row["event_h"] = (alt.get("event") or {}).get("hours", "")
    lq = (alt.get("liq") or {}).get(coin) or (alt.get("liq") or {}).get("BTC") or {}
    row["liq_long"] = round(lq["long"]) if lq else ""
    row["liq_short"] = round(lq["short"]) if lq else ""
    ps = (alt.get("pos") or {}).get(coin) or {}
    row["long_ratio"] = ps.get("long_ratio", "")
    row["oi_chg_24h"] = ps.get("oi_chg_24h", "")
    w = ((alt.get("wallets") or {}).get("by_coin") or {}).get(coin) or {}
    row["wallets_net_usd"] = w.get("net_usd", "")
    row["wallets_bias"] = w.get("bias", "")
    return row


ALT_COLS = ["etf_flow_btc", "etf_sum5_btc", "etf_flow_eth", "etf_sum5_eth"] + [x for c in MACRO for x in (c, f"{c}_chg")] \
    + ["event_h", "liq_long", "liq_short", "long_ratio", "oi_chg_24h", "wallets_net_usd", "wallets_bias"]


# ---------------- справка мозгу (уровень 4, в подсчёт голосов не входит) ----------------
def load(state_dir: Path, max_age_s: float = 3 * 3600) -> dict:
    p = Path(state_dir) / FILE
    try:
        if time.time() - p.stat().st_mtime > max_age_s:
            return {}
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


_LOAD: dict = {}


def cached_load(state_dir: Path, ttl: float = 120) -> dict:
    """Мозг зовёт справку на каждом входе — файл читаем не чаще раза в 2 минуты."""
    now = time.time()
    if _LOAD.get("k") == str(state_dir) and now - _LOAD.get("t", 0) < ttl:
        return _LOAD["v"]
    v = load(state_dir)
    _LOAD.update(k=str(state_dir), t=now, v=v)
    return v


ADVISORY = ("кошельки лучших", "деривативы", "потоки ETF")


def advisory_votes(alt: dict, coin: str, sign: int) -> list[tuple[str, int, str]]:
    """[(источник, +1/−1/0, довод)] — что говорят альтернативные данные о входе. Пороги — как читают фонды:
    кошельки — перевес ≥ 60% кошельков в одну сторону и чистые ≥ $1 млн; деривативы — толпа ≥ 65% в одну сторону
    (против толпы) или ликвидации одной стороны ≥ 3× другой за час (по ходу каскада); ETF — сумма за 5 дней ≥ $300 млн
    (только BTC и ETH и монеты, которые с ними ходят)."""
    alt = alt or {}
    out = []
    w = ((alt.get("wallets") or {}).get("by_coin") or {}).get(coin)
    if w and (w.get("long", 0) + w.get("short", 0)) >= 3 and abs(w.get("bias", 0)) >= 0.6 and abs(w.get("net_usd", 0)) >= 1e6:
        d = 1 if w["net_usd"] > 0 else -1
        out.append(("кошельки лучших", d * sign, f"{coin}: лучшие кошельки {'в лонге' if d > 0 else 'в шорте'} "
                    f"({w['long']} против {w['short']}, чистые ${w['net_usd'] / 1e6:+.1f} млн)"))
    else:
        out.append(("кошельки лучших", 0, f"{coin}: у лучших кошельков явного перевеса нет"))
    ps = (alt.get("pos") or {}).get(coin) or {}
    lq = (alt.get("liq") or {}).get(coin) or {}
    v, why = 0, f"{coin}: толпа и ликвидации без перекоса"
    lr = ps.get("long_ratio")
    if lr is not None and lr >= 0.65:
        v, why = -sign, f"{coin}: {lr:.0%} счетов Bybit в лонге — толпа перегружена лонгами"
    elif lr is not None and lr <= 0.35:
        v, why = sign, f"{coin}: лишь {lr:.0%} счетов в лонге — толпа в шортах"
    if lq and (lq.get("long", 0) + lq.get("short", 0)) >= 5e5:
        a, b = lq.get("long", 0), lq.get("short", 0)
        if a >= 3 * max(b, 1):
            v, why = -sign, f"{coin}: за час ликвидировано лонгов ${a / 1e6:.1f} млн против шортов ${b / 1e6:.1f} млн — каскад вниз"
        elif b >= 3 * max(a, 1):
            v, why = sign, f"{coin}: за час ликвидировано шортов ${b / 1e6:.1f} млн против лонгов ${a / 1e6:.1f} млн — каскад вверх"
    out.append(("деривативы", v, why))
    e = alt.get("etf") or {}
    k = "eth" if coin == "ETH" else "btc"
    s5 = (e.get(k) or {}).get("sum5")
    if s5 is not None and abs(s5) >= 300:
        d = 1 if s5 > 0 else -1
        out.append(("потоки ETF", d * sign, f"ETF {k.upper()} за 5 дней {'приток' if d > 0 else 'отток'} ${abs(s5):,.0f} млн"))
    else:
        out.append(("потоки ETF", 0, "потоки ETF без перевеса"))
    return out


def advisory_text(vs: list[tuple[str, int, str]]) -> str:
    sym = {1: "за", -1: "против", 0: "воздерж."}
    return "; ".join(f"{d} {sym[v]} ({w})" for d, v, w in vs)


def text(alt: dict) -> str:
    """Человеческая сводка для /market и утреннего комитета."""
    if not alt:
        return "🌐 Альтернативные данные ещё не собраны (раз в час)."
    lines = ["🌐 Данные как у фондов (раз в час)"]
    e = alt.get("etf") or {}
    for k in ("btc", "eth"):
        x = e.get(k)
        if x:
            lines.append(f"  ETF {k.upper()} {x['day']}: {x['flow']:+,.0f} млн $, за 5 дней {x['sum5']:+,.0f} млн $"
                         + (f", {abs(x['streak'])} дн. подряд {'приток' if x['streak'] > 0 else 'отток'}" if x.get("streak") else ""))
    m = alt.get("macro") or {}
    if m:
        lines.append("  Макро: " + ", ".join(f"{k} {v['value']:,.2f} ({(v.get('chg_1d') or 0) * 100:+.1f}%)"
                                            for k, v in m.items()))
    ev = alt.get("event") or {}
    if ev.get("hours") is not None:
        lines.append(f"  Ближайшая новость: {ev['name']} через {ev['hours']:.0f} ч")
    for c, lq in (alt.get("liq") or {}).items():
        lines.append(f"  Ликвидации {c} за час: лонги ${lq['long'] / 1e6:.2f} млн, шорты ${lq['short'] / 1e6:.2f} млн"
                     + ("" if lq.get("full", True) else " (≥, страница короче часа)"))
    ps = alt.get("pos") or {}
    if ps:
        lines.append("  Доля счетов Bybit в лонге: " + ", ".join(f"{c} {v['long_ratio']:.0%}" for c, v in list(ps.items())[:8]
                                                                if v.get("long_ratio") is not None))
    w = (alt.get("wallets") or {}).get("by_coin") or {}
    if w:
        lines.append(f"  Лучшие кошельки ({(alt.get('wallets') or {}).get('wallets', 0)}): " + ", ".join(
            f"{c} {v['net_usd'] / 1e6:+.1f} млн" for c, v in list(w.items())[:6]))
    fail = (alt.get("sources") or {}).get("fail") or {}
    if fail:
        lines.append("  ⚠️ не ответили: " + ", ".join(fail))
    return "\n".join(lines)


def check(state_dir: Path, now: float | None = None) -> dict:
    """Для ежечасного чекапа: снимок свежий и в нём есть каждый из 4 разделов (ETF, ликвидации, кошельки, макро)."""
    now = now or time.time()
    p = Path(state_dir) / FILE
    try:
        d = json.loads(p.read_text())
        age = (now - p.stat().st_mtime) / 3600
    except (OSError, ValueError):
        return {"name": "данные как у фондов (ETF, ликвидации, кошельки, макро)", "ok": False,
                "detail": "altdata.json ещё нет"}
    miss = [n for k, n in (("etf", "ETF"), ("liq", "ликвидации"), ("pos", "перекос"), ("wallets", "кошельки"),
                           ("macro", "макро")) if not d.get(k)]
    ok = age <= 2 and len(miss) <= 1          # один источник может лежать (Farside бывает закрыт) — видно в detail
    return {"name": "данные как у фондов (ETF, ликвидации, кошельки, макро)", "ok": ok,
            "detail": f"снимок {age:.1f} ч назад" + (f"; нет: {', '.join(miss)}" if miss else "; все разделы на месте")
            + (f"; не ответили: {', '.join((d.get('sources') or {}).get('fail') or {})}"
               if (d.get('sources') or {}).get('fail') else "")}


def utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M")
