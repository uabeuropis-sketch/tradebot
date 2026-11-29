"""Картинка закрытой сделки для Telegram (В-2, просьба Станислава 29.11.2026).

Свечи по часам, вход (время и средняя цена), доборы, выход, стоп и цель, если бот их передал
(ключи stop/target в заявке), и подпись: обоснование бота, слово мозга, итог.
Рисуем без экрана (Agg). Если matplotlib не установлен, картинок нет, а текстовый микроотчёт идёт как раньше.
"""
from __future__ import annotations

import csv
import io
import os
from datetime import datetime, timezone
from pathlib import Path

# Порог для арены: картинка, если итог сделки больше этой доли счёта бота (основной портфель — всегда).
ARENA_CHART_SHARE = float(os.getenv("ARENA_CHART_SHARE", "0.01"))
TRADE_CHARTS = os.getenv("TRADE_CHARTS", "on").lower() not in ("off", "no", "0")
CAPTION_MAX = 1000          # подпись к фото в Telegram — до 1024 символов


def available() -> bool:
    try:
        import matplotlib  # noqa: F401
        return True
    except ImportError:
        return False


def _ts(s: str) -> float:
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0


def position_fills(trades_csv: Path, bot: str, coin: str) -> list[dict]:
    """Строки trades.csv текущей позиции бота по монете: от последнего «открыта» до конца."""
    try:
        with trades_csv.open(newline="") as fh:
            rows = [r for r in csv.DictReader(fh) if r.get("bot") == bot and r.get("coin") == coin]
    except OSError:
        return []
    start = max((i for i, r in enumerate(rows) if r.get("action") == "открыта"), default=None)
    return rows[start:] if start is not None else rows[-1:]


def render(bars: list, coin: str, title: str, fills: list[dict], side: str,
           stop: float | None = None, target: float | None = None) -> bytes:
    """PNG: свечи + отметки сделок. bars — список Bar (t, open, high, low, close)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    t0 = min((_ts(f["time_utc"]) for f in fills), default=bars[-1].t if bars else 0) - 12 * 3600
    view = [b for b in bars if b.t >= t0][-120:] or bars[-48:]
    fig, ax = plt.subplots(figsize=(8, 4.2), dpi=110)
    w = 0.6 / 24
    for b in view:
        x = b.t / 86400
        up = b.close >= b.open
        col = "#2e7d32" if up else "#c62828"
        ax.vlines(x, b.low, b.high, color=col, linewidth=0.8)
        ax.add_patch(plt.Rectangle((x - w / 2, min(b.open, b.close)), w, abs(b.close - b.open) or b.close * 1e-5,
                                   color=col))
    for f in fills:
        x = _ts(f["time_utc"]) / 86400
        px = float(f["price"])
        act = f.get("action", "")
        if act == "открыта":
            ax.scatter([x], [px], marker="^" if side == "лонг" else "v", s=90, color="#1565c0", zorder=5, label="вход")
        elif act == "добор":
            ax.scatter([x], [px], marker="o", s=40, color="#1565c0", zorder=5)
        else:
            ax.scatter([x], [px], marker="X", s=90, color="#000000", zorder=6, label="выход")
    avg = next((float(f["avg_entry"]) for f in reversed(fills) if f.get("avg_entry")), None)
    if avg:
        ax.axhline(avg, color="#1565c0", linestyle=":", linewidth=1, label=f"средняя входа {avg:.6g}")
    if stop:
        ax.axhline(stop, color="#c62828", linestyle="--", linewidth=1, label=f"стоп {stop:.6g}")
    if target:
        ax.axhline(target, color="#2e7d32", linestyle="--", linewidth=1, label=f"цель {target:.6g}")
    ticks = ax.get_xticks()
    ax.set_xticks(ticks)
    ax.set_xticklabels([datetime.fromtimestamp(t * 86400, timezone.utc).strftime("%d.%m %H:%M") for t in ticks],
                       fontsize=7)
    ax.set_title(title, fontsize=10)
    ax.set_ylabel(f"{coin}, $", fontsize=8)
    ax.tick_params(axis="y", labelsize=7)
    ax.grid(alpha=0.25)
    h, lab = ax.get_legend_handles_labels()
    seen = {}
    for hh, ll in zip(h, lab):
        seen.setdefault(ll, hh)
    if seen:
        ax.legend(seen.values(), seen.keys(), fontsize=7, loc="best")
    fig.text(0.99, 0.01, "свечи по 1 ч, UTC, бумажный счёт", ha="right", fontsize=6, color="#777")
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def caption(text: str, fills: list[dict]) -> str:
    """Подпись: микроотчёт о закрытии + обоснование входа."""
    first = fills[0] if fills else {}
    why_in = first.get("reason", "")
    brain_in = first.get("brain", "")
    extra = ""
    if why_in and first.get("action") == "открыта":
        extra = f"\n   вход: {why_in}" + (f"\n   мозг на входе: {brain_in}" if brain_in else "")
    out = text + extra
    return out if len(out) <= CAPTION_MAX else out[:CAPTION_MAX - 1] + "…"


def trade_fills(trades_csv: Path, tid: str) -> list[dict]:
    """Все строки позиции, в которую входит сделка №tid: от её «открыта» до закрытия (или до конца)."""
    try:
        with trades_csv.open(newline="") as fh:
            rows = list(csv.DictReader(fh))
    except OSError:
        return []
    idx = next((i for i, r in enumerate(rows) if r.get("id", "").lower() == tid.lower()), None)
    if idx is None:
        return []
    bot, coin = rows[idx]["bot"], rows[idx]["coin"]
    same = [i for i, r in enumerate(rows) if r["bot"] == bot and r["coin"] == coin]
    start = max((i for i in same if i <= idx and rows[i]["action"] == "открыта"), default=idx)
    end = next((i for i in same if i >= idx and rows[i]["action"] == "закрыта"), same[-1])
    return [rows[i] for i in same if start <= i <= end]
