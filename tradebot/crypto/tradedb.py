"""База закрытых сделок для разборов и обучения моделей (просьба Станислава 29.11.2026).

На каждую закрытую позицию — одна запись JSON в <state_dir>/tradedb/ГГГГ-ММ/<id>.json:
  * сделка: бот (и его основа для копий), монета, сторона, все исполнения (вход, доборы, выход),
    обоснование бота и слово мозга на входе и выходе, итог, комиссии, длительность;
  * свечи по часам: за 48 ч до входа и до выхода (`before`), потом 24 ч после выхода (`after`,
    дописывается позже) — чтобы видеть, не рано ли вышли;
  * контекст рынка на входе: изменение монеты и BTC за 24 ч и 7 дней, волатильность (ATR 14 ч, %),
    режим монеты (+1 рост / −1 падение / 0 неясно);
  * что было внутри сделки: лучший и худший ход цены (MFE/MAE, %), сколько отдали от лучшей точки;
  * `<id>.png` рядом — картинка, если её рисовали для Telegram.
Плюс одна строка на сделку в <state_dir>/tradedb/index.csv — для быстрых таблиц и моделей.
Свечи храним числами, картинку всегда можно перерисовать (charts.render) — так база не распухает.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

BEFORE_H = 48
AFTER_H = 24
INDEX_HEADER = ["id", "close_utc", "bot", "base", "coin", "side", "entries", "hold_h", "usd_max", "pnl", "fees",
                "pnl_pct", "mfe_pct", "mae_pct", "giveback_pct", "coin_24h", "coin_7d", "btc_24h", "btc_7d",
                "atr_pct", "regime", "reason_in", "reason_out", "brain_in", "brain_out", "png"]


def _ts(s: str) -> int:
    try:
        return int(datetime.fromisoformat(s).timestamp())
    except (TypeError, ValueError):
        return 0


def _bars(bars: list) -> list[list]:
    return [[b.t, b.open, b.high, b.low, b.close] for b in bars]


def with_fills(bars: list, fills: list[dict]) -> list:
    """04.12 (ревизия, 71 сделка арены «лучший момент ложный»): часовые свечи в памяти обновляются не каждую минуту —
    последняя свеча (час выхода, ещё не закрыт) бывает снята раньше исполнения и не содержит его цену (выход сетки по
    цели 0.06951 при свече 0.07028–0.07095). Цена исполнения — настоящая цена рынка в этот момент, поэтому свечу
    этого часа расширяем ценами исполнений. Тогда свечи записи и сделка согласованы для всех разборов и ревизии."""
    if not bars or not fills:
        return bars
    px_by_t: dict = {}
    for f in fills:
        t, px = _ts(f.get("time_utc")), float(f.get("price") or 0)
        if t and px > 0:
            px_by_t.setdefault(t - t % 3600, []).append(px)
    b = bars[-1]                 # только текущий (неполный) час: полные свечи — факт рынка, их не правим
    ps = px_by_t.get(b.t - b.t % 3600)
    if ps and (max(ps) > b.high or min(ps) < b.low):
        bars = bars[:-1] + [type(b)(b.t, b.open, max(b.high, *ps), min(b.low, *ps), b.close)]
    return bars


def _chg(bars: list, t: int, hours: int) -> float | None:
    past = [b for b in bars if b.t <= t]
    if len(past) <= hours:
        return None
    return round(past[-1].close / past[-1 - hours].close - 1, 5)


def _atr_pct(bars: list, t: int, n: int = 14) -> float | None:
    past = [b for b in bars if b.t <= t][-(n + 1):]
    if len(past) < n + 1:
        return None
    tr = [max(b.high - b.low, abs(b.high - a.close), abs(b.low - a.close)) for a, b in zip(past, past[1:])]
    return round(sum(tr) / n / past[-1].close, 5)


def _regime(bars: list, t: int) -> int:
    from .strategies import market_regime
    return market_regime([b for b in bars if b.t <= t])


def _decision_id(brain: str) -> str:
    """Номер решения мозга на входе (с 01.12 у каждого решения свой номер, advisor.explain)."""
    from .advisor import _decision_id as did
    return did(brain)


def folder(state_dir: Path) -> Path:
    return Path(state_dir) / "tradedb"


def path_for(state_dir: Path, tid: str, close_ts: int) -> Path:
    month = datetime.fromtimestamp(close_ts, timezone.utc).strftime("%Y-%m")
    return folder(state_dir) / month / f"{tid}.json"


def _excursions(bars: list, fills: list[dict], sgn: int, avg_final: float) -> tuple[float, float]:
    """Лучший и худший нереализованный результат позиции, % от средней цены НА ТОТ МОМЕНТ.
    1.12 (сделка А-8667): раньше всё мерили от итоговой средней. У лесенки первые свечи до доборов (цена у старта)
    выглядели «плюсом +7%» против средней после 6 доборов, хотя позиция ни минуты не была в плюсе. Отсюда ложные
    уроки «отдали прибыль / не перенесли в безубыток» у всех сделок с доборами."""
    marks = []                                   # (время, средняя после этого исполнения)
    for f in fills:
        t = _ts(f.get("time_utc"))
        a = float(f.get("avg_entry") or 0) or float(f.get("price") or 0)
        if t and a and f.get("action") in ("открыта", "добор", None, ""):
            marks.append((t, a))
    marks.sort()
    t_out = max((_ts(f.get("time_utc")) for f in fills), default=0)
    exit_px = float((fills[-1] if fills else {}).get("price") or 0)
    best = worst = None
    for b in bars:
        a = next((x for t, x in reversed(marks) if t <= b.t), None)
        if a is None:                            # свеча, на которой вошли: средняя = цена первого входа
            a = marks[0][1] if marks else avg_final
        up, down = sgn * (b.high / a - 1), sgn * (b.low / a - 1)
        hi, lo = max(up, down), min(up, down)
        # 01.12 22:30 (ревизия, Т-62): часовая свеча, в которой были вход/добор или выход, могла дать пик ДО входа или
        # ПОСЛЕ выхода — порядок внутри часа неизвестен. У быстрых копий (сделка внутри одного часа) так рождался
        # ложный «лучший момент» +1.6% там, где позиция в плюсе не была. Для таких свечей «лучшее» — только
        # закрытие часа (от средней после исполнений) или цена выхода; «худшее» оставляем по всей свече (осторожно).
        a_after = next((x for t, x in reversed(marks) if t < b.t + 3600), a)
        filled_inside = any(b.t < t < b.t + 3600 for t, _ in marks)
        exit_inside = b.t <= t_out < b.t + 3600
        if filled_inside or exit_inside:
            px = exit_px if exit_inside and exit_px else b.close
            hi = min(sgn * (px / a_after - 1), sgn * (px / a - 1))   # средняя до/после добора — берём худшее из двух
        best = hi if best is None else max(best, hi)
        worst = lo if worst is None else min(worst, lo)
    return round(best or 0.0, 5), round(worst or 0.0, 5)


def drop_lost_closes(fills: list[dict]) -> list[dict]:
    """02.12 (ревизия, 435 случаев на арене): служба убита по SIGKILL после записи закрытия в trades.csv, но до
    сохранения состояния — после перезапуска счёт снова видит позицию и закрывает её второй раз. В счёте одно закрытие
    (последнее), а в журнале два — итог сделки удваивался. Оставляем только последнее «закрыта» позиции."""
    idx = [i for i, f in enumerate(fills) if f.get("action") == "закрыта"]
    lost = set(idx[:-1])

    def avg(f):          # тот же SIGKILL теряет и добор: следующая строка снова несёт среднюю цену ДО добора
        try:
            return float(f.get("avg_entry") or 0)
        except ValueError:
            return 0.0
    for i, f in enumerate(fills):
        if f.get("action") != "добор" or i == 0:
            continue
        before, after = avg(fills[i - 1]), avg(f)
        if not before or abs(after - before) <= 1e-9 * before:
            continue
        nxt = next((avg(g) for g in fills[i + 1:] if avg(g)), 0.0)
        if nxt and abs(nxt - before) <= 1e-6 * before and abs(nxt - after) > 1e-6 * before:
            lost.add(i)
    return [f for i, f in enumerate(fills) if i not in lost] if lost else fills


def pnl_of(fills: list[dict]) -> float:
    """Итог позиции: результаты выходов (там уже минус комиссия выхода) минус комиссии входов и доборов."""
    return (sum(float(f.get("result_usd") or 0) for f in fills if f.get("action") not in ("открыта", "добор"))
            - sum(float(f.get("fee") or 0) for f in fills if f.get("action") in ("открыта", "добор")))


def build(tid: str, bot: str, base: str, coin: str, fills: list[dict], hist: dict, now: int,
          levels: dict | None = None) -> dict:
    """Запись о закрытой сделке. fills — строки trades.csv позиции (от «открыта» до «закрыта»)."""
    fills = drop_lost_closes(fills)
    bars = with_fills(list(hist.get(coin, [])), fills)
    btc = list(hist.get("BTC", []))
    first, last = fills[0], fills[-1]
    t_in = _ts(first.get("time_utc")) or now
    t_out = _ts(last.get("time_utc")) or now
    side = first.get("side", "лонг")
    sgn = 1 if side == "лонг" else -1
    avg = float(last.get("avg_entry") or first.get("price") or 0)
    inside = [b for b in bars if t_in - 3600 < b.t <= t_out]
    mfe = mae = giveback = None
    if inside and avg:
        mfe, mae = _excursions(inside, fills, sgn, avg)
        exit_px = float(last.get("price") or avg)
        giveback = round(mfe - sgn * (exit_px / avg - 1), 5)
    # аудит 01.12: в trades.csv итог строки выхода = ход цены − комиссия ВЫХОДА; комиссии входов (у сетки и лесенки
    # их много) не вычитались, и разбор писал «хороший выход» сделкам, которые с учётом всех комиссий в минусе.
    pnl = pnl_of(fills)
    fees = sum(float(f.get("fee") or 0) for f in fills)
    usd_max = max((float(f.get("usd") or 0) for f in fills if f.get("action") in ("открыта", "добор")), default=0)
    entries = sum(1 for f in fills if f.get("action") in ("открыта", "добор"))
    usd_in = sum(float(f.get("usd") or 0) for f in fills if f.get("action") in ("открыта", "добор"))
    if not usd_in:      # аудит 01.12: позиция открыта до начала trades.csv (27.11) — размер берём по закрытию,
        usd_in = sum(float(f.get("usd") or 0) for f in fills)   # иначе разбор писал «убыток +0.0%» на −$55
        usd_max = usd_max or usd_in
    return {
        "id": tid, "bot": bot, "base": base, "coin": coin, "side": side,
        "open_utc": first.get("time_utc"), "close_utc": last.get("time_utc"),
        "hold_h": round((t_out - t_in) / 3600, 2), "entries": entries, "usd_max": usd_max,
        "pnl": round(pnl, 2), "fees": round(fees, 4), "pnl_pct": round(pnl / usd_in, 5) if usd_in else None,
        "avg_entry": avg, "exit_price": float(last.get("price") or 0),
        "stop": (levels or {}).get("stop"), "target": (levels or {}).get("target"),
        "reason_in": first.get("reason", ""), "brain_in": first.get("brain", ""),
        "decision_id": _decision_id(first.get("brain", "")),
        "reason_out": last.get("reason", ""), "brain_out": last.get("brain", ""),
        "inside": {"mfe_pct": mfe, "mae_pct": mae, "giveback_pct": giveback},
        "context": {"coin_24h": _chg(bars, t_in, 24), "coin_7d": _chg(bars, t_in, 168),
                    "btc_24h": _chg(btc, t_in, 24), "btc_7d": _chg(btc, t_in, 168),
                    "atr_pct": _atr_pct(bars, t_in), "regime": _regime(bars, t_in)},
        "fills": fills,
        "bars_1h": {"before": _bars([b for b in bars if t_in - BEFORE_H * 3600 <= b.t <= t_out]), "after": None},
        "png": None,
    }


def save(state_dir: Path, rec: dict) -> Path | None:
    """Пишет запись и строку в index.csv. Сбой диска не мешает торговле — просто None."""
    try:
        p = path_for(state_dir, rec["id"], _ts(rec["close_utc"]))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rec, ensure_ascii=False, separators=(",", ":")))
        idx = folder(state_dir) / "index.csv"
        new = not idx.exists()
        with idx.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(INDEX_HEADER)
            w.writerow([rec["id"], rec["close_utc"], rec["bot"], rec["base"], rec["coin"], rec["side"], rec["entries"],
                        rec["hold_h"], rec["usd_max"], rec["pnl"], rec["fees"], rec["pnl_pct"],
                        rec["inside"]["mfe_pct"], rec["inside"]["mae_pct"], rec["inside"]["giveback_pct"],
                        *(rec["context"][k] for k in ("coin_24h", "coin_7d", "btc_24h", "btc_7d", "atr_pct", "regime")),
                        rec["reason_in"], rec["reason_out"], rec["brain_in"], rec["brain_out"], ""])
        return p
    except OSError as e:
        print(f"tradedb write failed: {e}", flush=True)
        return None


def save_png(json_path: Path, png: bytes) -> None:
    """Картинку из Telegram — рядом с записью, и отметка в записи."""
    try:
        png_path = json_path.with_suffix(".png")
        png_path.write_bytes(png)
        rec = json.loads(json_path.read_text())
        rec["png"] = png_path.name
        json_path.write_text(json.dumps(rec, ensure_ascii=False, separators=(",", ":")))
    except (OSError, ValueError) as e:
        print(f"tradedb png failed: {e}", flush=True)


def pending_after(state_dir: Path, months: int = 2) -> list[Path]:
    """Записи, которым ещё не дописали свечи после выхода (для перезапуска службы)."""
    base = folder(state_dir)
    if not base.is_dir():
        return []
    out = []
    for d in sorted(p for p in base.iterdir() if p.is_dir())[-months:]:
        for p in d.glob("*.json"):
            try:
                if json.loads(p.read_text()).get("bars_1h", {}).get("after") is None:
                    out.append(p)
            except (OSError, ValueError):
                continue
    return out


def fill_after(paths: list[Path], hist: dict, now: int) -> list[Path]:
    """Дописывает 24 часа свечей после выхода тем записям, у которых они уже прошли. Возвращает недописанные."""
    left = []
    for p in paths:
        try:
            rec = json.loads(p.read_text())
            t_out = _ts(rec["close_utc"])
            if now < t_out + AFTER_H * 3600:
                left.append(p)
                continue
            after = [b for b in hist.get(rec["coin"], []) if t_out < b.t <= t_out + AFTER_H * 3600]
            rec["bars_1h"]["after"] = _bars(after)
            if after and rec.get("avg_entry"):
                sgn = 1 if rec["side"] == "лонг" else -1
                ex = rec["exit_price"]
                best = max(b.high for b in after) if sgn > 0 else min(b.low for b in after)
                rec["after_exit"] = {"best_pct": round(sgn * (best / ex - 1), 5),
                                     "close_24h_pct": round(sgn * (after[-1].close / ex - 1), 5)}
                from . import postmortem               # второй шаг разбора: не рано ли вышли (правило 29.11)
                les = postmortem.after(rec)
                if les:
                    rec["lesson_after"] = les
                    postmortem.save(p.parent.parent, rec, les)
            p.write_text(json.dumps(rec, ensure_ascii=False, separators=(",", ":")))
        except (OSError, ValueError, KeyError) as e:
            print(f"tradedb after failed: {p.name}: {e}", flush=True)
    return left
