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
MIN_AV = 10_000.0          # шаг со счётом меньше — не мерка доходности
MIN_EQUITY = 100_000.0     # кандидат должен жить сейчас: счёт ≥ $100 тыс. (иначе позиций нет — голоса нет)
TOP = 100                  # сколько лучших держим в списке (Станислав 04.12: «100 реальных кошельков топовых»)


def parse_leaderboard(payload: dict, top: int | None = 40) -> list[dict]:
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
    return rows if top is None else rows[:top]


def candidates(rows: list[dict], n: int) -> list[dict]:
    """Кандидаты в «топ-100»: живой счёт ≥ MIN_EQUITY (вышедшие с биржи позиций не держат — голоса нет) и прибыль за
    всё время в плюсе; дальше — по прибыли. Фильтр выживших (срок жизни, просадка) — после истории счёта."""
    ok = [r for r in rows if r.get("equity", 0) >= MIN_EQUITY and r.get("pnl_all", 0) > 0 and r.get("addr")]
    return sorted(ok, key=lambda r: -r["pnl_all"])[:n]


def weight(w: dict) -> float:
    """Вес голоса кошелька 0…1: «учиться» — (1 − просадка) × срок жизни до 2 лет; «только сверка» — половина;
    антипример и без истории — 0. Один кит не перевешивает: вес не зависит от размера счёта."""
    v, dd = w.get("verdict"), w.get("dd")
    if dd is None or v not in ("учиться", "только сверка"):
        return 0.0
    k = (1.0 - dd) * min(float(w.get("life_d") or 0) / 730.0, 1.0)
    return round(k * (1.0 if v == "учиться" else 0.5), 3)


def parse_portfolio(payload: list) -> dict:
    """История счёта (окно allTime) → срок жизни в днях и худшая просадка.
    04.12: просадка по доходности, взвешенной по времени (как у фондов, TWR): шаг r = Δприбыли / счёт в начале шага,
    шаги со счётом < MIN_AV пропускаем. Прежний расчёт делил падение прибыли на ранний крошечный счёт и давал 100%
    у 23 из 30 лучших (ложный «антипример»); вводы и выводы денег на TWR не влияют."""
    win = {w: d for w, d in payload} if isinstance(payload, list) else {}
    d = win.get("allTime") or {}
    av = dict((int(t), float(v)) for t, v in d.get("accountValueHistory", []))
    pn = [(int(t), float(v)) for t, v in d.get("pnlHistory", [])]
    if not pn:
        return {"life_d": 0, "dd": None}
    life = (pn[-1][0] - pn[0][0]) / 86_400_000
    idx, peak, dd, steps = 1.0, 1.0, 0.0, 0
    for (t0, p0), (t1, p1) in zip(pn, pn[1:]):
        base = av.get(t0, 0.0)
        if base < MIN_AV:
            continue
        idx *= max(1.0 + (p1 - p0) / base, 0.0)
        steps += 1
        peak = max(peak, idx)
        dd = max(dd, 1.0 - idx / peak if peak > 0 else 1.0)
    if not steps:
        return {"life_d": round(life), "dd": None}
    return {"life_d": round(life), "dd": round(min(dd, 1.0), 3), "twr": round(idx - 1.0, 3)}


def verdict(life_d: float, dd: float | None) -> str:
    if dd is None:
        return "нет истории"
    if life_d >= LIFE_OK and dd < DD_OK:
        return "учиться"
    if dd >= 0.5:
        return "антипример"
    return "только сверка"


def nightly(state_dir: Path, session=None, top: int = TOP, pause: float = 1.1) -> str:
    """Раз в сутки: лидерборд → кандидаты (живые и в плюсе, до 1,5×top) → история счёта каждого → срок жизни,
    просадка, вердикт, вес. В списке — top лучших с ненулевым весом первыми. Пауза 1,1 с: запрос истории весит 20
    из 1200 в минуту у Hyperliquid, так укладываемся с запасом для торгового цикла."""
    import requests
    s = session or requests.Session()
    board = candidates(parse_leaderboard(s.get(LEADERBOARD, timeout=60).json(), None), int(top * 1.5))
    for w in board:
        try:
            pf = s.post(INFO, json={"type": "portfolio", "user": w["addr"]}, timeout=20).json()
            w.update(parse_portfolio(pf))
        except Exception:  # noqa: BLE001
            w.update(life_d=0, dd=None)
        w["verdict"] = verdict(w["life_d"], w["dd"])
        w["weight"] = weight(w)
        time.sleep(pause)
    board.sort(key=lambda w: (-w["weight"], -w["pnl_all"]))
    board = board[:top]
    out = {"t": int(time.time()), "source": "Hyperliquid leaderboard + portfolio (TWR)", "wallets": board}
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    p = Path(state_dir) / "kb_wallets.json"
    try:                                     # позиции часа не теряем при пересборке списка
        old = json.loads(p.read_text())
        out.update({k: old[k] for k in ("positions", "t_pos", "prev") if k in old})
    except (OSError, ValueError):
        pass
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    tmp.replace(p)
    ok = sum(1 for w in board if w["verdict"] == "учиться")
    chk = sum(1 for w in board if w["verdict"] == "только сверка")
    return (f"👛 Кошельки Hyperliquid: {len(board)} живых в плюсе, голосуют {ok + chk} "
            f"(учиться {ok}: живут {LIFE_OK}+ дн., просадка < {DD_OK:.0%}; сверка {chk} — полвеса).")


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
