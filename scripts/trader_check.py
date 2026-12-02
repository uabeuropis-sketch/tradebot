"""Торговый чекап Центра (02.12, правило Станислава): каждый час СНАЧАЛА свой расчёт «как бы торговал я», ПОТОМ как
торговала модель, сравнение, ошибки модели за час — и в код чинить.

Запуск по выгрузке ветки reports (папка с latest/ и market/1h/):
    python scripts/trader_check.py <reports_dir> [--hours 1] [--out файл.md]

Свой расчёт — простая независимая логика опытного трейдера, без правил модели:
  • режим монеты по 7 дням: коридор (ширина ≤ 15%, ход за 7 дней ≤ 4%) или тренд;
  • в коридоре: нижняя четверть — лонг от края, верхняя — шорт от края, середина — только сетка мелким лотом;
  • в тренде — по тренду, против — нет;
  • размер: риск 1% капитала, стоп за краем коридора на 1 часовой диапазон.
Потом — позиции модели по монетам, загрузка капитала, отказы мозга и тревоги за час, и сверка по каждой монете.
Это проверка Центра, а не правило торговли: в правила ботов — только через docs/STRATEGY_PROCESS_RU.md.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

WATCH = ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "AVAX", "LINK", "SUI", "PEPE", "LTC", "DOT")


def _bars(root: Path, coin: str) -> list[tuple]:
    p = root / "market" / "1h" / f"{coin}.csv"
    try:
        return [(int(r["t"]), float(r["high"]), float(r["low"]), float(r["close"])) for r in csv.DictReader(p.open())]
    except (OSError, ValueError, KeyError):
        return []


def view(b: list[tuple]) -> dict | None:
    """Мой взгляд на монету по 7 дням часовых свечей."""
    if len(b) < 170:
        return None
    w = b[-168:]
    hi, lo, px = max(x[1] for x in w), min(x[2] for x in w), b[-1][3]
    atr = sum((x[1] - x[2]) / x[3] for x in b[-24:]) / 24
    width, d7, d24 = hi / lo - 1, px / b[-169][3] - 1, px / b[-25][3] - 1
    pos = (px - lo) / (hi - lo) if hi > lo else 0.5
    if width <= 0.15 and abs(d7) <= 0.04:
        regime = "коридор"
        side = 1 if pos <= 0.25 else (-1 if pos >= 0.75 else 0)
        stop = lo * (1 - atr) if side > 0 else (hi * (1 + atr) if side < 0 else 0)
        plan = ("лонг от нижнего края" if side > 0 else "шорт от верхнего края" if side < 0
                else "середина коридора: только сетка мелким лотом в обе стороны")
    else:
        regime = "тренд вверх" if d7 > 0 else "тренд вниз"
        side = 1 if d7 > 0 and d24 > -0.02 else (-1 if d7 < 0 and d24 < 0.02 else 0)
        stop = px * (1 - 2 * atr) if side > 0 else (px * (1 + 2 * atr) if side < 0 else 0)
        plan = "по тренду" if side else "тренд выдохся за сутки — жду"
    return {"px": px, "hi": hi, "lo": lo, "pos": pos, "atr": atr, "width": width, "d7": d7, "d24": d24,
            "regime": regime, "side": side, "stop": stop, "plan": plan}


def model_positions(state: dict) -> tuple[dict, float]:
    acc = state.get("account", {})
    net: dict[str, dict[str, float]] = {}
    for bot, s in acc.items():
        for c, p in (s.get("positions") or {}).items():
            if p.get("qty"):
                net.setdefault(c, {})[bot] = p["qty"]
    eq = sum(float(s.get("capital", 0)) for s in acc.values())
    return net, eq


def run(root: Path, hours: float = 1.0) -> str:
    latest = root / "latest"
    state = json.loads((latest / "state.json").read_text())
    now = float(state.get("now") or 0)
    net, cap = model_positions(state)
    eq = float((state.get("equity_log") or [[0, cap]])[-1][1]) or cap or 1.0
    t0 = datetime.fromtimestamp(now - hours * 3600, timezone.utc).isoformat()
    when = datetime.fromtimestamp(now, timezone.utc).strftime("%d.%m %H:%M UTC")
    L = [f"# Торговый чекап Центра · {when}", "", "## 1. Как бы торговал я (до взгляда на модель)", ""]
    views, gross = {}, 0.0
    for c in WATCH:
        v = view(_bars(root, c))
        if not v:
            continue
        views[c] = v
        size = ""
        if v["side"]:
            risk = abs(v["px"] - v["stop"]) / v["px"]
            usd = min(0.01 * eq / max(risk, 0.005), 0.25 * eq)     # риск 1%, но не больше четверти счёта на монету
            size = f", размер ≈ ${usd:,.0f} (риск ≤1%, стоп {v['stop']:.6g})"
        L.append(f"- **{c}** {v['px']:.6g}: {v['regime']}, коридор 7 дн. {v['lo']:.6g}–{v['hi']:.6g} "
                 f"(место {v['pos']:.0%}), 24 ч {v['d24']:+.1%} → {v['plan']}{size}")
    btc = views.get("BTC")
    if btc:
        rng = sum(1 for v in views.values() if v["regime"] == "коридор")
        L += ["", f"Рынок: BTC {btc['regime']}, {rng} из {len(views)} монет в коридоре. "
                  + ("Манера: возврат к среднему от краёв, сетка в обе стороны, тренд и пробой ждут выхода из коридора; "
                     "депозит работает весь, но мелкими лотами и со стопами за краями."
                     if btc["regime"] == "коридор" else
                     "Манера: по тренду, против — нет; сетку сдвигать по тренду.")]
    L += ["", "## 2. Как торгует модель", ""]
    px = {c: v["px"] for c, v in views.items()}
    for c in net:
        if c not in px:
            b = _bars(root, c)
            if b:
                px[c] = b[-1][3]
    gross = sum(abs(q) * px.get(c, 0) for c, d in net.items() for q in d.values())
    L.append(f"- В рынке ${gross:,.0f} из ${eq:,.0f} ({gross / eq:.0%} капитала); монет в позиции {len(net)}")
    dec = [r for r in csv.DictReader((latest / "decisions.csv").open()) if r["time_utc"] >= t0]
    verdicts = Counter(r["verdict"] for r in dec)
    L.append("- Мозг за " + f"{hours:g} ч: " + (", ".join(f"{k} {v}" for k, v in verdicts.items()) or "заявок нет"))
    why = Counter(f"{r['bot']}: {re.sub(r'[0-9.,%$+−-]+', '#', r['why'].split('|')[0])[:70]}"
                  for r in dec if r["verdict"] == "отклонено")
    for k, v in why.most_common(5):
        L.append(f"  - отказ ×{v}: {k}")
    tr = [r for r in csv.DictReader((latest / "trades.csv").open()) if r["time_utc"] >= t0]
    closed = [r for r in tr if r["action"] in ("закрыта", "частично закрыта")]
    pnl = sum(float(r["result_usd"] or 0) for r in closed)
    L.append(f"- Сделок за час: {len(tr)}, закрыто {len(closed)} на ${pnl:+.2f}")
    L += ["", "## 3. Сверка: я против модели", ""]
    miss = 0
    for c, v in views.items():
        d = net.get(c, {})
        mside = sum(q * px.get(c, 0) for q in d.values())
        ms = "нет позиции" if not d else ", ".join(f"{b} {'лонг' if q > 0 else 'шорт'} ${abs(q) * px.get(c, 0):,.0f}"
                                                  for b, q in d.items())
        if d and any(q > 0 for q in d.values()) and any(q < 0 for q in d.values()):
            verdict, miss = "🔴 у модели встречные позиции по монете — двойная комиссия", miss + 1
        elif v["side"] and not d:
            verdict, miss = "🟡 я бы вошёл, модель стоит — простой", miss + 1
        elif v["side"] and mside * v["side"] < 0:
            verdict, miss = "🔴 модель против моего взгляда", miss + 1
        elif v["side"]:
            verdict = "🟢 совпало"
        else:
            verdict = "⚪ я жду" + (" — модель держит, проверь стоп" if d else "")
        L.append(f"- {c}: я — {v['plan']}; модель — {ms} → {verdict}")
    L += ["", "## 4. Ошибки модели за час", ""]
    try:
        aq = [r for r in json.loads((latest / "alert_queue.json").read_text())["rows"]
              if r["time_utc"] >= t0 and r.get("book") == "основной"]
    except (OSError, ValueError, KeyError):
        aq = []
    for r in aq[-8:]:
        L.append(f"- {r['id']} {r.get('sev', '')} {r['kind']}: {r['text'].splitlines()[0][:140]} ({r['status']})")
    bad = [r for r in closed if float(r["result_usd"] or 0) < 0]
    for r in bad:
        L.append(f"- убыток {r['bot']} {r['coin']} {r['side']} ${float(r['result_usd']):+.2f}: {r['reason'][:100]}")
    if not aq and not bad:
        L.append("- тревог основного и убыточных сделок нет")
    L += ["", "## 5. Вывод и что чинить", ""]
    acts = []
    if gross / eq < 0.5:
        acts.append(f"депозит работает на {gross / eq:.0%} (< 50%): главный отказ — "
                    f"{why.most_common(1)[0][0] if why else 'боты не просят входов'} → найти правило и починить")
    if miss:
        acts.append(f"расхождений со мной: {miss} — по каждому решить: прав я (чинить модель) или модель (урок мне)")
    L += [f"- {a}" for a in acts] or ["- расхождений нет, модель торгует как я"]
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    ap.add_argument("--hours", type=float, default=1.0)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    text = run(a.root, a.hours)
    if a.out:
        a.out.write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
