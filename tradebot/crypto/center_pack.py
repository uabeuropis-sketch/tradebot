"""Мозг сам «стучится» к Центру (Станислав, 01.12 21:50): пакет сделок каждые 30 минут и срочный вызов по опасной сделке.

«Мозг должен стучаться к тебе: вот полчаса, работа такая. Ты должен видеть все сделки каждых полчаса, а опасные — сразу.
Чтобы не было шумом».

1. ПАКЕТ (build): каждые 30 минут (:00 и :30 UTC) мозг собирает center_pack.md/.json — все сделки основного за полчаса
   (вход/выход, сторона, цена, итог, обоснование мозга), сводку арены (сколько, итог, 5 худших), отказы мозга с причинами,
   открытые позиции основного (размер, итог, стоп, риск до стопа). Сторож кладёт center_pack.md в ветку heartbeat
   вместе с oversight.json — обход Центра (:04 и :34) начинается с него.
2. ОПАСНАЯ СДЕЛКА (danger): проверяется надзором каждую минуту после сделки; вызов Центру сразу (линия Центра,
   не Telegram-группа). Пороги подобраны, чтобы не шуметь:
   * позиция основного без стопа (ни своего, ни золотого) — всегда;
   * риск до стопа > 1% счёта основного (правило Р-9: сделка ≤ 1%);
   * открытый убыток позиции > 0,5% счёта основного;
   * позиция против BTC: BTC за сутки ≥ 2% в другую сторону и позиция в минусе;
   * арена — только позиция без стопа (остальное арена учит сама).
   Серии убытков, застревание и дневной лимит уже ловит надзор (oversight.py) — здесь не дублируем.
"""
from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

EVERY_S = 1800
RISK_MAX = 0.01            # риск до стопа, доля счёта основного
LOSS_MAX = 0.005           # открытый убыток позиции, доля счёта основного
BTC_AGAINST = 0.02         # BTC за сутки против позиции


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _ts(s: str) -> float:
    try:
        return datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError):
        return 0.0


_REC = re.compile(rb'^[^,"\r\n]{1,24},\d{4}-\d\d-\d\dT')    # начало записи trades.csv: номер, время


def _tail(path: Path, n: int = 3000, since: float | None = None) -> list[dict]:
    """Последние n записей CSV (у записей бывают многострочные поля), читая файл с конца кусками.
    03.12 скорость: раньше файл читался целиком — trades.csv арены 40+ МБ, пакет Центру стоил циклу 7 с.
    since — можно остановиться, как только самая ранняя прочитанная запись старше since."""
    try:
        with path.open("rb") as fh:
            head = fh.readline()
            size = fh.seek(0, 2)
            chunk = 1 << 20
            while True:
                off = max(len(head), size - chunk)
                fh.seek(off)
                data = fh.read(size - off)
                if off > len(head):
                    lines = data.split(b"\n")[1:]          # обрывок строки до границы куска
                    i = next((k for k, ln in enumerate(lines) if _REC.match(ln)), len(lines))
                    data = b"\n".join(lines[i:])
                rows = list(csv.DictReader(io.StringIO((head + data).decode("utf-8", "replace"), newline="")))
                if (off <= len(head) or len(rows) >= n
                        or (since is not None and rows and _ts(rows[0].get("time_utc", "")) < since)):
                    return rows[-n:]
                chunk *= 4
    except OSError:
        return []


def _btc_24h(eng) -> float | None:
    h = list(eng.hist.get("BTC") or [])
    px = eng.prices.get("BTC") or (h[-1].close if h else None)
    if len(h) < 25 or not px:
        return None
    return px / h[-25].close - 1


def positions(eng) -> list[dict]:
    """Открытые позиции книги: бот, монета, сторона, $, итог, стоп и риск до стопа (доля счёта книги)."""
    from . import pilot
    out = []
    eq = eng.account.equity(eng.prices) if eng.prices else 0.0
    bots = {b.name: b for b in getattr(eng, "bots", [])}
    for bot, sl in eng.account.sleeves.items():
        for coin, p in sl.positions.items():
            px = eng.prices.get(coin)
            if not p.qty or not px:
                continue
            b = bots.get(bot)
            stop = None
            if b is not None:
                try:
                    stop, _ = pilot.protective_stop(eng, b, coin, p.qty, p.avg)
                except Exception:  # noqa: BLE001 — стоп не посчитался = как будто его нет, это и проверяем
                    stop = None
            upnl = (px - p.avg) * p.qty
            # 05.12 (вызов №658, контролёр M2): закон «риск сделки ≤1%» — это УБЫТОК от цены входа до стопа. Отсчёт
            # от текущей цены прибавлял открытую прибыль (шорт пробоя SOL в плюсе: 0,58% от входа считался 1,06%) и
            # звал Центра на каждую прибыльную трендовую сделку. Отдачу прибыли до стопа показываем отдельно.
            risk = max(0.0, (p.avg - stop) * p.qty) if stop else None
            give = max(0.0, (px - stop) * p.qty - max(0.0, (p.avg - stop) * p.qty)) if stop else None
            out.append({"bot": bot, "name": getattr(eng, "names", {}).get(bot, bot), "coin": coin,
                        "side": "лонг" if p.qty > 0 else "шорт", "usd": round(abs(p.qty) * px, 2),
                        "avg": p.avg, "price": px, "upnl": round(upnl, 2), "stop": stop,
                        "risk_pct": round(risk / eq * 100, 2) if risk is not None and eq > 0 else None,
                        "giveback_pct": round(give / eq * 100, 2) if give is not None and eq > 0 else None,
                        "upnl_pct": round(upnl / eq * 100, 2) if eq > 0 else 0.0})
    return out


# Боты, которые в боковике работают от краёв в обе стороны: их лонг при падающем BTC — не «против рынка».
# 02.12: вызовы №136–139 весь день звали Центр на копеечные лонги сетки PEPE/BNB/DOGE ($0–6) в боковике.
NEUTRAL_IN_RANGE = ("grid", "ladder")


def danger(eng, book: str) -> list[tuple]:
    """Опасные позиции → [(уровень, книга, текст)] для надзора. Основной — вызов, арена — только позиция без стопа."""
    if eng is None or not eng.prices:
        return []
    out = []
    b24 = _btc_24h(eng)
    for p in positions(eng):
        tag = f"«{p['name']}» {p['coin']} {p['side']} ${p['usd']:,.0f}"
        if p["stop"] is None:
            out.append(("call", book, f"опасная сделка: {tag} без стопа (ни своего, ни золотого)"))
            continue
        if book != "основной":
            continue
        if p["risk_pct"] is not None and p["risk_pct"] > RISK_MAX * 100:
            out.append(("call", book, f"опасная сделка: {tag} — риск до стопа {p['risk_pct']:.1f}% счёта (правило ≤1%)"))
        if p["upnl_pct"] < -LOSS_MAX * 100:
            out.append(("call", book, f"опасная сделка: {tag} — открытый убыток {p['upnl_pct']:.1f}% счёта "
                                      f"(${p['upnl']:+,.0f}), стоп {p['stop']:.6g}"))
        sgn = 1 if p["side"] == "лонг" else -1
        if p["bot"] in NEUTRAL_IN_RANGE and getattr(getattr(eng, "desk", None), "state", None) == 0:
            continue    # 02.12: сетка/лесенка в боковике торгуют от краёв в обе стороны — рыночно-нейтральны (PR #121)
        if b24 is not None and sgn * b24 <= -BTC_AGAINST and p["upnl"] < 0:
            out.append(("call", book, f"опасная сделка: {tag} против BTC ({b24:+.1%} за сутки) и в минусе"))
    return out


def _book_trades(sd: Path, since: float) -> list[dict]:
    return [r for r in _tail(Path(sd) / "trades.csv", since=since) if _ts(r.get("time_utc", "")) >= since]


def _rejects(eng, since: float) -> tuple[int, int, list]:
    last = {}
    for r in getattr(getattr(eng, "brain", None), "recent", []) or []:
        if r[6] in ("одобрено", "урезано", "отклонено") and _ts(r[0]) >= since:
            last[(r[1], r[2], r[3])] = (r[6], r[7])
    rej = [w for v, w in last.values() if v == "отклонено"]
    return len(last), len(rej), Counter(w.split(":")[0].split(" (")[0] for w in rej).most_common(3)


def build(eng, arena, now: float, minutes: int = 30) -> tuple[dict, str]:
    """Пакет для обхода Центра за последние `minutes` минут."""
    since = (eng.now or now) - minutes * 60
    main_tr = _book_trades(eng.cfg.state_dir, since)
    pos = positions(eng)
    n, nr, why = _rejects(eng, since)
    pack = {"time_utc": _iso(now), "minutes": minutes, "main": {
        "trades": [{k: r.get(k) for k in ("id", "time_utc", "bot", "coin", "action", "side", "usd", "price",
                                          "result_usd", "reason", "brain")} for r in main_tr],
        "positions": pos, "asks": n, "rejected": nr, "reject_top": why,
        "equity": round(eng.account.equity(eng.prices), 2) if eng.prices else None}}
    from . import expectancy                 # 02.12: четыре цифры по каждому боту — первая строка обхода
    lines = [f"# Пакет мозга для Центра · {_iso(now)[:16]} UTC · за {minutes} мин", "",
             expectancy.report(eng, "основной", now)]
    if arena is not None:
        lines.append(expectancy.report(arena, "арена", now))
    lines += ["", f"## Основной (счёт ${pack['main']['equity'] or 0:,.0f})"]
    if main_tr:
        for r in main_tr:
            res = f" итог ${float(r.get('result_usd') or 0):+,.2f}" if "закрыта" in (r.get("action") or "") else ""
            lines.append(f"- №{r.get('id')} {r.get('time_utc', '')[11:16]} {r.get('bot')} {r.get('coin')} "
                         f"{r.get('action')} {r.get('side')} ${float(r.get('usd') or 0):,.0f}{res} — "
                         f"{(r.get('reason') or '')[:80]} · мозг: {(r.get('brain') or '')[:100]}")
    else:
        lines.append("- сделок не было")
    lines.append(f"- заявок мозгу {n}, отклонено {nr}" + (": " + ", ".join(f"{w} ×{k}" for w, k in why) if why else ""))
    lines.append("### Открытые позиции")
    for p in pos or []:
        st = "НЕТ" if p["stop"] is None else f"{p['stop']:.6g}"
        lines.append(f"- {p['name']} {p['coin']} {p['side']} ${p['usd']:,.0f}, итог ${p['upnl']:+,.0f} "
                     f"({p['upnl_pct']:+.2f}% счёта), стоп {st}"
                     + (f", риск до стопа {p['risk_pct']:.2f}%" if p["risk_pct"] is not None else ""))
    if not pos:
        lines.append("- нет")
    if arena is not None:
        at = _book_trades(arena.cfg.state_dir, since)
        closed = [r for r in at if r.get("action") == "закрыта"]
        tot = sum(float(r.get("result_usd") or 0) for r in closed)
        worst = sorted(closed, key=lambda r: float(r.get("result_usd") or 0))[:5]
        an, anr, awhy = _rejects(arena, since)
        pack["arena"] = {"opened": sum(1 for r in at if r.get("action") == "открыта"), "closed": len(closed),
                         "result_usd": round(tot, 2), "worst": [{k: r.get(k) for k in ("id", "bot", "coin", "side",
                                                                                         "result_usd", "reason")}
                                                                for r in worst],
                         "asks": an, "rejected": anr, "reject_top": awhy}
        lines += ["", "## Арена",
                  f"- открыто {pack['arena']['opened']}, закрыто {len(closed)}, итог закрытых ${tot:+,.0f}; "
                  f"заявок {an}, отклонено {anr}" + (": " + ", ".join(f"{w} ×{k}" for w, k in awhy) if awhy else "")]
        for r in worst:
            lines.append(f"- худшая №{r.get('id')} {r.get('bot')} {r.get('coin')} {r.get('side')} "
                         f"${float(r.get('result_usd') or 0):+,.2f} — {(r.get('reason') or '')[:80]}")
    d = danger(eng, "основной") + (danger(arena, "арена") if arena is not None else [])
    pack["danger"] = [t for _, _, t in d]
    lines += ["", "## Опасное сейчас"] + ([f"- {b}: {t}" for _, b, t in d] or ["- нет"])
    try:                                        # 03.12 эталоны: где топ-кошельки Hyperliquid стоят против нас
        from . import benchmarks
        bm = benchmarks.load(eng.cfg.state_dir)
        if bm:
            lines += ["", "## Эталоны", benchmarks.text(bm)]
            pack["benchmarks"] = [x for x in bm.get("vs_main", []) if x.get("flag")]
    except Exception:  # noqa: BLE001
        pass
    return pack, "\n".join(lines) + "\n"


def write(eng, arena, now: float) -> bool:
    """Раз в 30 минут (по часам UTC :00 и :30) — пакет в state_dir. True, если записан."""
    sd = Path(eng.cfg.state_dir)
    slot = int(now // EVERY_S)
    mark = sd / "center_pack.json"
    try:
        if json.loads(mark.read_text()).get("slot") == slot:
            return False
    except (OSError, ValueError):
        pass
    with eng.lock:
        if arena is not None:
            with arena.lock:
                pack, md = build(eng, arena, now)
        else:
            pack, md = build(eng, None, now)
    pack["slot"] = slot
    mark.write_text(json.dumps(pack, ensure_ascii=False, indent=1, default=str))
    (sd / "center_pack.md").write_text(md)
    return True
