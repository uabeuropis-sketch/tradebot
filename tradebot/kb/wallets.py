"""Живой раздел «публичные кошельки» базы трейдера (03.12, Станислав: «успешные публичные кошельки; у каждого —
сколько живёт и какую просадку пережил, чтобы не учиться у выживших случайно»).

Ночной пакет (scripts/kb_wallets.py из ночного прогона scripts/lab.py), не торговый цикл: открытый API Hyperliquid —
лидерборд (stats-data.hyperliquid.xyz) и история счёта каждого из лучших (api.hyperliquid.xyz/info, type=portfolio).
Отбор «учиться»: живёт 365+ дней и худшая просадка < 30% (правило w_survivorship). Результат — kb_wallets.json в
папке состояния (уходит в отчёты), команда /kb кошельки.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

LEADERBOARD = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
INFO = "https://api.hyperliquid.xyz/info"
LIFE_OK, DD_OK = 365, 0.30


def parse_leaderboard(payload: dict, top: int = 40) -> list[dict]:
    """Лидерборд → лучшие по прибыли за всё время: адрес, счёт, прибыль и доходность за месяц и всё время."""
    rows = []
    for r in payload.get("leaderboardRows", []):
        perf = {w: p for w, p in r.get("windowPerformances", [])}
        at, mo = perf.get("allTime") or {}, perf.get("month") or {}
        rows.append({"addr": r.get("ethAddress", ""), "name": r.get("displayName") or "",
                     "equity": float(r.get("accountValue") or 0), "pnl_all": float(at.get("pnl") or 0),
                     "roi_all": float(at.get("roi") or 0), "pnl_month": float(mo.get("pnl") or 0),
                     "roi_month": float(mo.get("roi") or 0)})
    rows.sort(key=lambda x: -x["pnl_all"])
    return rows[:top]


def parse_portfolio(payload: list) -> dict:
    """История счёта (окно allTime) → срок жизни в днях и худшая просадка (по кривой прибыли к счёту на пике —
    оценка: вводы и выводы денег искажают «счёт», а кривая прибыли нет)."""
    win = {w: d for w, d in payload} if isinstance(payload, list) else {}
    d = win.get("allTime") or {}
    av = [(int(t), float(v)) for t, v in d.get("accountValueHistory", [])]
    pn = [(int(t), float(v)) for t, v in d.get("pnlHistory", [])]
    if not pn:
        return {"life_d": 0, "dd": None}
    life = (pn[-1][0] - pn[0][0]) / 86_400_000
    acc = dict(av)
    peak_p, peak_av, dd = pn[0][1], acc.get(pn[0][0], 0.0), 0.0
    for t, p in pn:
        if p > peak_p:
            peak_p, peak_av = p, acc.get(t, peak_av)
        base = max(peak_av, abs(peak_p), 1.0)
        dd = max(dd, (peak_p - p) / base)
    return {"life_d": round(life), "dd": round(min(dd, 1.0), 3)}


def verdict(life_d: float, dd: float | None) -> str:
    if dd is None:
        return "нет истории"
    if life_d >= LIFE_OK and dd < DD_OK:
        return "учиться"
    if dd >= 0.5:
        return "антипример"
    return "только сверка"


def nightly(state_dir: Path, session=None, top: int = 30, pause: float = 0.3) -> str:
    import requests
    s = session or requests.Session()
    board = parse_leaderboard(s.get(LEADERBOARD, timeout=30).json(), top)
    for w in board:
        try:
            pf = s.post(INFO, json={"type": "portfolio", "user": w["addr"]}, timeout=20).json()
            w.update(parse_portfolio(pf))
        except Exception:  # noqa: BLE001
            w.update(life_d=0, dd=None)
        w["verdict"] = verdict(w["life_d"], w["dd"])
        time.sleep(pause)
    out = {"t": int(time.time()), "source": "Hyperliquid leaderboard + portfolio", "wallets": board}
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    (Path(state_dir) / "kb_wallets.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    ok = sum(1 for w in board if w["verdict"] == "учиться")
    return f"👛 Кошельки Hyperliquid: {len(board)} лучших, учиться можно у {ok} (живут {LIFE_OK}+ дн., просадка < {DD_OK:.0%})."


def text(state_dir: Path, n: int = 15) -> str:
    p = Path(state_dir) / "kb_wallets.json"
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return "👛 Живой раздел кошельков ещё не собран (ночной пакет в 02:00 UTC)."
    ws = d.get("wallets", [])
    lines = [f"👛 Лучшие кошельки Hyperliquid ({time.strftime('%d.%m %H:%M UTC', time.gmtime(d.get('t', 0)))}). "
             f"Учиться — только у живущих {LIFE_OK}+ дней с просадкой < {DD_OK:.0%}:"]
    for w in sorted(ws, key=lambda x: (x.get("verdict") != "учиться", -x.get("pnl_all", 0)))[:n]:
        dd = "—" if w.get("dd") is None else f"{w['dd']:.0%}"
        lines.append(f"  {w['addr'][:8]}… {w.get('name') or ''} прибыль ${w['pnl_all'] / 1e6:,.1f} млн, "
                     f"живёт {w.get('life_d', 0)} дн., просадка {dd} — {w['verdict']}")
    return "\n".join(lines)
