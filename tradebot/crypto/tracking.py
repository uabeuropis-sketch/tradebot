"""Сверка «решение → исполнение» как постоянный контур (04.12, правило Станислава «чинить системно»).

Класс ошибок: бумажный счёт модели и счёт биржи-зеркала расходятся, и этого никто не видит. 04.12 после сброса
бумага +$47, Bybit −$103: разрыв $150 заметили только при ручном сравнении. Причины бывают разные (очередь заявок
после обнуления, добор по рынку, неттинг позиций, сверка закрывает «лишнее», биржа не приняла заявку), поэтому
сторож меряет не причину, а итог: ход капитала биржи против хода капитала бумаги с одной отправной точки.

Отправная точка (на диске, сервер перезапускается каждые 10 мин) — начало суток UTC или обнуление счёта.
gap_pct = (биржа / биржа0) − (бумага / бумага0). Модуль общий для всех зеркал (AutoScale: Bybit, Binance, Alpaca).
Порог TRACK_GAP_PCT (0,5%) — вызов Центра через надзор (oversight.extra_from) со списком монет-виновниц из TCA.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

GAP_PCT = float(os.getenv("TRACK_GAP_PCT", "0.005"))

# 05.12 (разрыв Bybit +$191 после выката #500): точка отсчёта хранит ex0 — капитал «своего» зеркала, посчитанный ТОЙ
# формулой, что работала в момент записи. Сутки начались под формулой #499 (минус полная стоимость опционов,
# ex0 = $9 850 при счёте $10 104), а через полчаса #500 стал вычитать только ход опционов с точки — старое ex0 и новое
# «сейчас» разной меры дали ложные +2,34%. Класс: сохранённая база производной величины переживает смену формулы.
# Правило: любая смена того, как считается капитал зеркала для сверки, — новая метка FORMULA; база с другой меткой
# не используется, сверка начинает новую точку с текущей пары (сторож tests/test_tracking.py).
FORMULA = "own-fv0-2026-12-05"


def _day(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


class Tracking:
    def __init__(self, state_dir: Path | str, name: str):
        self.path = Path(state_dir) / f"tracking_{name}.json"
        try:
            self.base = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.base = {}
        if not isinstance(self.base, dict):
            self.base = {}
        if self.base.get("ex0") and self.base.get("formula") != FORMULA:
            # точка записана другой формулой — её ex0 несравним с нынешним капиталом; новая точка при первом update
            self.base = {"stale": {k: self.base.get(k) for k in ("t0", "ex0", "ref0", "formula")}}

    def _save(self) -> None:
        try:
            self.path.write_text(json.dumps(self.base))
        except OSError:
            pass

    def rebase(self, ex_eq: float, ref_eq: float, now: float | None = None, why: str = "") -> None:
        now = time.time() if now is None else now
        self.base = {"t0": now, "day": _day(now), "ex0": float(ex_eq), "ref0": float(ref_eq), "why": why,
                     "formula": FORMULA}  # 05.12: какой формулой посчитан ex0 (свой капитал зеркала без чужих денег)
        self._save()

    def t0_for(self, now: float) -> float:
        """Отправная точка, от которой update(now) будет считать разрыв (новые сутки UTC — новая точка = now)."""
        if self.base.get("ex0") and self.base.get("day") == _day(now) and self.base.get("t0"):
            return float(self.base["t0"])
        return float(now)

    def update(self, ex_eq: float, ref_eq: float, now: float | None = None) -> dict:
        """Разрыв с отправной точки. Новые сутки UTC — новая отправная точка (вчерашний итог остаётся в 'prev')."""
        now = time.time() if now is None else now
        if not (ex_eq > 0 and ref_eq > 0):
            return {}
        if not self.base.get("ex0") or self.base.get("day") != _day(now):
            prev = self.last(ex_eq, ref_eq) if self.base.get("ex0") else None
            self.rebase(ex_eq, ref_eq, now, "новые сутки UTC")
            if prev:
                self.base["prev"] = prev
                self._save()
        return self.last(ex_eq, ref_eq)

    def last(self, ex_eq: float, ref_eq: float) -> dict:
        b = self.base
        ex_r, ref_r = ex_eq / b["ex0"] - 1, ref_eq / b["ref0"] - 1
        gap = ex_r - ref_r
        return {"since": b.get("t0"), "exchange_pct": round(ex_r, 5), "paper_pct": round(ref_r, 5),
                "gap_pct": round(gap, 5), "gap_usd": round(gap * b["ex0"], 2), "alarm": abs(gap) >= GAP_PCT}


def alarm_text(name: str, tr: dict, tca: dict | None = None) -> str:
    """Текст пункта надзора: сколько разошлись и где искать (монеты с наибольшей недостачей исполнения)."""
    since = datetime.fromtimestamp(tr.get("since") or 0, timezone.utc).strftime("%H:%M UTC")
    top = (tca or {}).get("shortfall_top") or {}
    where = (", больше всего недостачи исполнения: " + ", ".join(f"{k} ${v:+.2f}" for k, v in top.items())) if top else ""
    return (f"расхождение бумага → биржа {name}: с {since} биржа {tr['exchange_pct']:+.2%}, бумага "
            f"{tr['paper_pct']:+.2%}, разрыв {tr['gap_pct']:+.2%} (${tr['gap_usd']:+,.0f}){where}. "
            f"Найти причину (позиции, очередь, добор по рынку, сверка) и закрыть класс, а не случай")
