"""Фильтр толпы по фандингу (01.12.2026, решение Станислава: «фильтр толпы по фандингу я бы включил»).

Идея (крипто-фонды, базисные и маркет-мейкеры): когда ставка финансирования фьючерса высокая, лонги платят
шортам — толпа уже в лонгах, и откат «выбивает» их каскадом. Покупать в этот момент — покупать на верхах.
Зеркально для шортов при сильно отрицательном фандинге.

Правило (только для ботов с атрибутом crowd_filter, сейчас — копии *_crowd на арене рядом с контрольными):
  • лонг, фандинг ≥ HI годовых → размер вдвое; если ещё и открытый интерес за ~сутки вырос ≥ OI_JUMP → не входим;
  • шорт, фандинг ≤ −LO годовых → то же зеркально.
Данные: Hyperliquid (derivs.hyperliquid), раз в час, только в живом цикле. В прогонах истории фильтр молчит
(исторического фандинга по монетам у нас нет) — честно: проверка только вживую на арене.
"""
from __future__ import annotations

import os
import time

HI = float(os.getenv("CROWD_FUND_HI", "0.30"))       # +30% годовых ≈ втрое выше обычного фона
LO = float(os.getenv("CROWD_FUND_LO", "0.10"))       # −10% годовых — шорты уже платят
OI_JUMP = float(os.getenv("CROWD_OI_JUMP", "0.10"))  # открытый интерес +10% за сутки
REFRESH_S = 3600

_snap: dict = {}
_oi_hist: dict = {}       # монета → [(время, oi_usd)]
_f_hist: dict = {}        # монета → [(время, фандинг годовых)] — для капсулы арбитража фандинга (carry)
_t = 0.0


def update(data: dict, now: float) -> None:
    """data: {монета: {funding_ann, oi_usd}} (формат derivs.parse_hyperliquid)."""
    global _snap, _t
    _snap, _t = dict(data), now
    for c, d in data.items():
        h = _oi_hist.setdefault(c, [])
        h.append((now, float(d.get("oi_usd") or 0)))
        del h[:-48]
        fh = _f_hist.setdefault(c, [])
        fh.append((now, float(d.get("funding_ann") or 0)))
        del fh[:-96]


def funding_avg(coin: str, now: float, hours: float) -> tuple[float | None, int]:
    """Средний фандинг (годовых) за последние hours часов и сколько замеров в нём."""
    xs = [f for t, f in _f_hist.get(coin, []) if now - t <= hours * 3600]
    return (sum(xs) / len(xs) if xs else None), len(xs)


def funding_1h(coin: str) -> float | None:
    d = _snap.get(coin)
    return float(d["funding_1h"]) if d and d.get("funding_1h") is not None else None


def refresh(now: float | None = None) -> None:
    now = now or time.time()
    if now - _t < REFRESH_S or os.getenv("CROWD_LIVE", "on").lower() == "off":
        return
    try:
        from . import derivs
        data = derivs.hyperliquid()
        update(data, now)
        archive("funding", [{"coin": c, **d} for c, d in data.items()], now)
    except Exception as e:  # noqa: BLE001 — нет данных: фильтр молчит, торговлю не держим
        print(f"crowd refresh failed: {type(e).__name__}: {e}", flush=True)


ARCHIVE_COLS = {"funding": ["coin", "funding_1h", "funding_ann", "oi_usd", "premium", "vol_24h"],
                "basis": ["currency", "instrument", "days", "basis", "basis_ann"]}


def archive(kind: str, rows: list[dict], now: float, folder=None) -> None:
    """01.12 (разбор «фонды против Mercury»): свой архив фандинга и базиса раз в час. Исторических данных по монетам у
    нас нет, поэтому carry и basis нельзя проверить на истории; с этого дня архив копится и станет историей.
    Файлы <state_dir>/archive/funding.csv и basis.csv."""
    import csv
    from datetime import datetime, timezone
    from pathlib import Path
    if not rows or os.getenv("DERIVS_ARCHIVE", "on").lower() in ("off", "no", "0"):
        return
    try:
        if folder is None:
            from .config import STATE_DIR
            folder = STATE_DIR
        p = Path(folder) / "archive" / f"{kind}.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        cols = ARCHIVE_COLS[kind]
        new = not p.exists()
        t = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
        with p.open("a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time_utc"] + cols)
            for r in rows:
                w.writerow([t] + [r.get(c, "") for c in cols])
    except OSError as e:
        print(f"archive {kind} failed: {e}", flush=True)


def oi_change(coin: str, now: float) -> float | None:
    h = _oi_hist.get(coin) or []
    old = [v for t, v in h if now - t >= 20 * 3600]
    if not old or not h or old[-1] <= 0:
        return None
    return h[-1][1] / old[-1] - 1


def verdict(coin: str, side: int, now: float) -> tuple[float, str]:
    """Множитель размера (1 — без изменений, 0.5 — вдвое, 0 — не входим) и объяснение."""
    d = _snap.get(coin)
    if not d:
        return 1.0, ""
    f = float(d.get("funding_ann") or 0)
    crowded = (side > 0 and f >= HI) or (side < 0 and f <= -LO)
    if not crowded:
        return 1.0, ""
    oi = oi_change(coin, now)
    who = "лонги платят шортам" if f > 0 else "шорты платят лонгам"
    if oi is not None and oi >= OI_JUMP:
        return 0.0, (f"толпа: фандинг {coin} {f:+.0%} годовых ({who}) и открытый интерес +{oi:.0%} за сутки — "
                     f"в {'лонг' if side > 0 else 'шорт'} за толпой не входим")
    return 0.5, f"толпа: фандинг {coin} {f:+.0%} годовых ({who}) — размер вдвое"
