"""Защита от скам-монет и гэпов (04.12, Станислав после разбора OM 13.04.2025: «фильтр не должен удлинять решение,
нужен компромисс — меньше размер, а не запрет»). Документ: docs/SCAMGUARD_RU.md.

Как у фондов (Galaxy, Wintermute, мульти-менеджеры): монету не запрещают, а 1) ставят флаг токеномики (свободная доля
в обороте, тонкий оборот против капитализации, «накачанный» рост), 2) считают стресс «монета −90%» поверх VaR и режут
позицию так, чтобы обвал стоил счёту ≤1–2%, 3) основной объём держат на мейджорах.
Наша скорость: флаг считается фоновым потоком раз в 12 ч и читается торговым циклом за O(1) из памяти; нет кэша —
торгуем по умолчанию (уровень 0), ничего не ждём.

Уровни: 0 — чисто, 1 — внимание, 2 — высокий риск. Итог = max(токеномика здесь, поле "scam" разведки в hunt.json).
Разведка (hunt.py) считает свои признаки сама (возраст листинга, оборот, накачка, спред) — её юрисдикция по решению
Станислава 04.12; токеномику и гэп-стресс размера ведёт риск-офис (этот модуль).

Гэп-стресс (только основной счёт, A — мейджоры не трогаем, их стресс — BTC −10% риск-офиса):
  глубина обвала: B чистая −40%, уровень 1 −60%, уровень 2 или монета уровня C −90%;
  вся позиция счёта в монете × глубина ≤ GAP_STRESS_COIN (2%) счёта → позиция ≤ 5% / 3,3% / 2,2% счёта.
  Было: только монеты C ≤10% счёта (обвал −90% = −9% счёта). OM-сценарий теперь стоит ≤2%.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

DEPTH = {0: 0.40, 1: 0.60, 2: 0.90}
REFRESH_S = 12 * 3600
NOT_LISTED_OK = {"XAU", "XAG", "CL", "BZ", "EURUSD", "GBPUSD", "USDJPY", "QQQ", "SPY", "STONK"}
GAP_MAX = 0.03                      # потолок кода: настройкой больше 3% счёта на обвал одной монеты не поднять

_MEM: dict = {"m": 0.0, "coins": {}, "checked": 0.0, "busy": False, "path": None}
_LOCK = threading.Lock()


def on() -> bool:
    return os.getenv("SCAMGUARD", "on").strip().lower() not in ("off", "no", "0")


def budget() -> float:
    try:
        v = float(os.getenv("GAP_STRESS_COIN", "") or 0.02)
    except ValueError:
        v = 0.02
    return max(0.005, min(GAP_MAX, v))


def _state_dir() -> Path | None:
    try:
        from . import toolkit
        sd = toolkit._SD[0]
    except Exception:  # noqa: BLE001
        sd = None
    return Path(sd) if sd else None


def cache_path(state_dir: Path | None = None) -> Path | None:
    sd = state_dir or _state_dir()
    return (Path(sd) / "kb" / "scam_cache.json") if sd else None


# ---------------- признаки токеномики (чистые функции, тест без сети) ----------------
def assess(m: dict) -> tuple[int, list[str]]:
    """Строка CoinGecko /coins/markets → (уровень, причины). Пороги — как у фильтров фондов, без запретов."""
    why, score = [], 0
    mcap = float(m.get("market_cap") or 0)
    fdv = float(m.get("fully_diluted_valuation") or 0)
    circ, total = float(m.get("circulating_supply") or 0), float(m.get("total_supply") or m.get("max_supply") or 0)
    vol = float(m.get("total_volume") or 0)
    y1 = m.get("price_change_percentage_1y_in_currency")
    fl = (mcap / fdv) if mcap and fdv else ((circ / total) if circ and total else None)
    if fl is not None and fl < 0.15:
        score += 2
        why.append(f"в обороте {fl:.0%} монет (впереди разлоки)")
    elif fl is not None and fl < 0.30:
        score += 1
        why.append(f"в обороте {fl:.0%} монет")
    turn = vol / mcap if mcap else None
    if turn is not None and turn < 0.01:
        score += 1
        why.append(f"оборот {turn:.1%} капитализации в сутки — цену легко рисовать")
    if y1 is not None and float(y1) > 300 and turn is not None and turn < 0.03:
        score += 1
        why.append(f"рост {float(y1):+.0f}% за год при тонком обороте (как OM в 2024)")
    if mcap and mcap < 100e6:
        score += 1
        why.append(f"капитализация ${mcap / 1e6:.0f} млн")
    return (2 if score >= 2 else score), why


def build(markets: list[dict], now: float) -> dict:
    coins: dict = {}
    for m in markets:
        s = str(m.get("symbol") or "").upper()
        if not s:
            continue
        if s in coins:
            continue                     # одинаковый тикер: CoinGecko отдаёт по убыванию капитализации — берём первую
                                         # (04.12: TON получил флаг «капитализация $13 млн» от мелкого тёзки)
        lv, why = assess(m)
        coins[s] = {"level": lv, "why": why, "t": now, "mcap": float(m.get("market_cap") or 0)}
    return {"t": now, "src": "coingecko markets top-1000", "coins": coins}


def fetch(session=None, pages: int = 4) -> list[dict]:
    import requests
    s = session or requests.Session()
    out: list[dict] = []
    for p in range(1, pages + 1):
        r = s.get("https://api.coingecko.com/api/v3/coins/markets",
                  params={"vs_currency": "usd", "per_page": 250, "page": p, "price_change_percentage": "1y"},
                  timeout=20)
        r.raise_for_status()
        out += r.json()
        time.sleep(2.5)                  # бесплатный тариф ~30 запросов в минуту
    return out


def refresh(state_dir: Path | None = None, session=None, now: float | None = None) -> dict | None:
    p = cache_path(state_dir)
    if p is None:
        return None
    d = build(fetch(session), now or time.time())
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False))
    tmp.replace(p)
    return d


def _bg_refresh(p: Path) -> None:
    try:
        refresh(p.parent.parent)
        print(f"🛡 скам-фильтр: токеномика обновлена ({p})", flush=True)
    except Exception as ex:  # noqa: BLE001
        print(f"scamguard refresh error: {type(ex).__name__}: {ex}", flush=True)
    finally:
        _MEM["busy"] = False


def _load(now: float) -> dict:
    """Кэш в памяти; файл перечитываем только при смене времени изменения, не чаще раза в минуту."""
    if now - _MEM["checked"] < 60 and _MEM["path"] is not None:
        return _MEM["coins"]
    _MEM["checked"] = now
    p = cache_path()
    _MEM["path"] = p
    if p is None:
        return _MEM["coins"]
    try:
        m = p.stat().st_mtime
    except OSError:
        m = 0.0
    if m and m != _MEM["m"]:
        try:
            _MEM.update(m=m, coins=json.loads(p.read_text()).get("coins", {}))
        except (OSError, ValueError):
            pass
    stale = (not m) or (time.time() - m > REFRESH_S)
    auto = "off" if os.getenv("PYTEST_CURRENT_TEST") else "on"          # в тестах в сеть не ходим
    if stale and os.getenv("SCAMGUARD_FETCH", auto).lower() not in ("off", "no", "0"):
        with _LOCK:
            if not _MEM["busy"]:
                _MEM["busy"] = True
                threading.Thread(target=_bg_refresh, args=(p,), daemon=True, name="scamguard").start()
    return _MEM["coins"]


def _hunt_level(coin: str) -> tuple[int, list[str]]:
    try:
        from . import hunt
        for c in hunt.view().get("candidates", []):
            if c.get("coin") == coin and c.get("scam") is not None:
                w = c.get("scam_why") or []
                return int(c.get("scam") or 0), (w if isinstance(w, list) else [str(w)])
    except Exception:  # noqa: BLE001
        pass
    return 0, []


def level(coin: str, hunt_level: int | None = None, now: float | None = None) -> tuple[int, list[str]]:
    """Итоговый уровень риска монеты за O(1). Нет данных — 0 (торгуем по умолчанию)."""
    c = (coin or "").upper()
    base = _load(now or time.time())
    d = base.get(c) or {}
    lv, why = int(d.get("level") or 0), list(d.get("why") or [])
    if base and not d and c not in NOT_LISTED_OK:
        lv, why = 1, ["нет в топ-1000 по капитализации"]
    if hunt_level is None:
        hl, hw = _hunt_level(c)
    else:
        hl, hw = int(hunt_level), []
    if hl > lv:
        lv = hl
    why += [f"разведка: {w}" for w in hw]
    return min(lv, 2), why


def depth(tier: str, lv: int) -> float:
    return DEPTH[2] if tier == "C" else DEPTH[max(0, min(2, lv))]


def gap_cap(eng, coin: str, sign: int) -> tuple[float, str] | None:
    """Гэп-стресс для Brain._check_open: (запас $, причина) или None (не ограничиваем)."""
    if not on() or getattr(eng, "arena_names", None) is not None:
        return None
    from . import riskdial, tradfi
    tg = tradfi.gap_depth(coin) if tradfi.is_tradfi(coin) else 0.0
    tr = riskdial.tier(eng, coin) if not tg else "TradFi"
    if tr == "A":
        return None
    lv, why = level(coin) if not tg else (0, [])
    # 04.12 аудитор: золото, валюта, нефть — сценарий гэпа на открытии после выходных, а не обвала монеты
    dp = tg or depth(tr, lv)
    if sign < 0 and not tg:
        # 05.12 прогон 04.12 (аудитор): сценарий «обвал −90% / скам» резал ШОРТЫ (breakout DOGE 1533→286, NEAR 1665→197,
        # INJ →368 в обвале BTC) — для шорта обвал монеты — прибыль, его риск — сквиз вверх. Как в риск-офисах фондов:
        # стресс по стороне позиции. Глубина сквиза шорта — GAP_SQUEEZE (60%) для флага/C, B — та же −40%→+40%.
        try:
            sq = min(max(float(os.getenv("GAP_SQUEEZE", "0.6") or 0.6), 0.3), 0.9)
        except ValueError:
            sq = 0.6
        dp = min(dp, max(DEPTH[0], sq))
    p = eng.prices or {}
    acc = eng.account.equity(p)
    px = p.get(coin) or 0.0
    have = 0.0
    for sl in eng.account.sleeves.values():
        q = getattr(sl.positions.get(coin), "qty", 0) or 0
        if q * sign > 0:
            have += abs(q) * px
    # 04.12 аудитор (DOGE на истории 5,0% счёта при входе → 6,1% через сутки: шорт, цена против нас): потолок держится
    # только на входе, а позиция дорожает вместе с ценой. Входим до GAP_STRESS_ENTRY (85%) потолка — запас на ход
    # цены против позиции примерно 17%; дальше позицию ведёт стоп.
    try:
        ent = min(1.0, max(0.5, float(os.getenv("GAP_STRESS_ENTRY", "") or 0.85)))
    except ValueError:
        ent = 0.85
    lim = budget() * acc / dp * ent
    tag = ("гэп выходных TradFi" if tg else f"уровень {tr}") + (f", флаг скама {lv}" if lv else "") + (f" ({'; '.join(why[:2])})" if why else "")
    return max(0.0, lim - have), (f"гэп-стресс {coin}: {'обвал −' if sign > 0 or tg else 'сквиз +'}{dp:.0%} ≤ {budget():.0%} счёта → позиция ≤ "
                                  f"{lim / max(acc, 1):.1%} счёта [{tag}]")


def text(coins: list[str] | None = None) -> str:
    d = _load(time.time())
    flagged = sorted(((k, v) for k, v in d.items() if v.get("level") and (not coins or k in coins)),
                     key=lambda kv: (-kv[1]["level"], -(kv[1].get("mcap") or 0)))
    lines = [f"🛡 Скам-фильтр и гэп-стресс: монет в базе {len(d)}, с флагом {len(flagged)}; обвал одной монеты ≤ "
             f"{budget():.0%} счёта (B −40%, флаг 1 −60%, флаг 2 или C −90%)"]
    for k, v in flagged[:12]:
        lines.append(f"  {k}: {'🔴' if v['level'] >= 2 else '🟡'} {'; '.join(v.get('why', []))}")
    return "\n".join(lines)
