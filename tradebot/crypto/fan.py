"""Веер вариантов на живом рынке (01.12, Станислав: «уклон в реальное время, 10 вариантов развития, живая база»).

На каждый реальный вход (основной счёт и арена) мозг параллельно, без денег, ведёт на живых минутных ценах
веер вариантов той же сделки: не входить, другой стоп, другая цель, безубыток, частичная фиксация, скользящий
стоп, выход по времени, вход с подтверждением, вход на откате. Каждый вариант закрывается по своим правилам
(не дольше HORIZON_H = 24 часов). Когда закрылись и все варианты, и реальная позиция, запись уходит в живую базу
fan.csv: результат каждого варианта в % и в R, лучший вариант, итог реальной сделки, режим рынка.

Раз в сутки сводка (summary): по каждому боту средний итог каждого варианта с весом свежести (полураспад
HALF_LIFE_D суток — сегодняшний рынок весит больше вчерашнего) и разрыв «лучший вариант − как сделали».
Где разрыв устойчивый (≥ MIN_N сделок, вариант лучше в ≥ 60% случаев) — урок мозгу и Центру.

История не главный судья: она остаётся быстрой страховкой «не сломает ли правило счёт в обвал», а решения
учатся на этой живой базе. Выключатель FAN=off.
"""
from __future__ import annotations

import csv
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

HORIZON_H = 24
HALF_LIFE_D = 3.0
MIN_N = 10
MAX_OPEN = int(os.getenv("FAN_MAX_OPEN", "2000"))   # арена открывает тысячи сделок; держим в памяти не больше

# (код, описание). Все цены — в ATR(14) часовых свечей на момент входа.
VARIANTS = [
    ("skip", "не входить"),
    ("s1t2", "стоп 1 ATR, цель 2 ATR"),
    ("s2t4", "стоп 2 ATR, цель 4 ATR"),
    ("tight", "короткий стоп 0,5 ATR, цель 1,5 ATR"),
    ("be", "стоп 2 ATR, после +1 ATR стоп в безубыток, цель 3 ATR"),
    ("part", "половина на +1 ATR, остаток скользящим стопом 1 ATR"),
    ("trail", "скользящий стоп 1,5 ATR, без цели"),
    ("time6", "стоп 2 ATR, выход через 6 ч"),
    ("time24", "стоп 2 ATR, выход через 24 ч"),
    ("confirm", "вход через час, только если цена ушла в сторону сделки; стоп 1,5, цель 3 ATR"),
    ("pullback", "вход на откате 0,5 ATR в течение 6 ч; стоп 1,5, цель 3 ATR"),
]
NAMES = dict(VARIANTS)
HEAD = ["open_utc", "close_utc", "book", "bot", "coin", "side", "entry", "atr", "regime", "real_pct",
        "best", "best_pct", "gap_pct"] + [f"v_{k}" for k, _ in VARIANTS]


def _on() -> bool:
    return os.getenv("FAN", "on").lower() not in ("off", "no", "0", "false")


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t or 0, timezone.utc).isoformat(timespec="minutes")


def _new_variant(code: str) -> dict:
    v = {"st": "wait" if code in ("confirm", "pullback") else ("done" if code == "skip" else "open"),
         "pct": 0.0, "w": 1.0}
    return v


class Fan:
    def __init__(self, state_dir: Path | None, book: str, persist: bool = False):
        self.dir = Path(state_dir) if state_dir else None
        self.book = book
        self.persist = persist and self.dir is not None
        self.open: dict[str, dict] = {}
        if self.persist:
            try:
                self.open = json.loads((self.dir / "fan.json").read_text()).get("open", {})
            except (OSError, ValueError):
                pass

    # ---------- открытие ----------
    def start(self, eng, bot: str, coin: str, side: int, price: float) -> None:
        """Реальный вход прошёл через мозг — разворачиваем веер."""
        if not _on() or not price:
            return
        from .pilot import atr_of
        a = atr_of(eng, coin)
        if a <= 0:
            return
        if len(self.open) >= MAX_OPEN:
            oldest = min(self.open, key=lambda k: self.open[k]["t0"])
            self.open.pop(oldest)
        reg = ""
        desk = getattr(eng, "desk", None)
        if desk is not None and getattr(desk, "state", None) is not None:
            reg = {1: "рост", -1: "падение", 0: "боковик"}.get(desk.state, "")
        t0 = int(eng.now or 0)
        self.open[f"{bot}|{coin}|{t0}"] = {
            "book": "арена" if hasattr(eng, "arena_names") else self.book, "bot": bot, "coin": coin, "side": side, "entry": price, "atr": a, "t0": t0, "regime": reg,
            "real": None, "peak": 0.0, "v": {k: _new_variant(k) for k, _ in VARIANTS}}

    # ---------- ведение ----------
    def on_bar(self, eng, coin: str, bar) -> None:
        if not self.open:
            return
        now = int(eng.now or bar.t)
        done = []
        for key, f in self.open.items():
            if f["coin"] != coin:
                continue
            if f["real"] is None:
                sl = eng.account.sleeves.get(f["bot"])
                if sl is not None and sl.pos(coin).qty * f["side"] <= 0:
                    f["real"] = round(f["side"] * (bar.close / f["entry"] - 1) * 100, 3)
            self._step(f, bar, now)
            if f["real"] is not None and all(v["st"] == "done" for v in f["v"].values()):
                done.append(key)
            elif now - f["t0"] >= HORIZON_H * 3600:
                for v in f["v"].values():
                    if v["st"] == "open":
                        self._close(f, v, bar.close)
                    elif v["st"] == "wait":
                        v["st"] = "done"
                if f["real"] is None:
                    f["real"] = round(f["side"] * (bar.close / f["entry"] - 1) * 100, 3)
                done.append(key)
        for key in done:
            self._finish(self.open.pop(key), now)

    def _close(self, f, v, px) -> None:
        e = v.get("e", f["entry"])
        v["pct"] = round(v.get("pct", 0.0) + v["w"] * f["side"] * (px / e - 1) * 100, 3)
        v["st"] = "done"

    def _step(self, f: dict, bar, now: int) -> None:
        s, e0, a = f["side"], f["entry"], f["atr"]
        hi = bar.high if s > 0 else bar.low          # лучшая цена бара по сделке
        lo = bar.low if s > 0 else bar.high          # худшая цена бара по сделке

        def fav(px, base):                           # ход в ATR в сторону сделки от base
            return s * (px - base) / a
        age = (now - f["t0"]) / 3600
        for code, v in f["v"].items():
            if v["st"] == "done":
                continue
            if v["st"] == "wait":
                if code == "confirm" and age >= 1:
                    if fav(bar.close, e0) > 0:
                        v.update(st="open", e=bar.close)
                    else:
                        v["st"] = "done"             # подтверждения нет — не вошли, 0
                    continue
                if code == "pullback":
                    want = e0 - s * 0.5 * a
                    if (s > 0 and bar.low <= want) or (s < 0 and bar.high >= want):
                        v.update(st="open", e=want)
                    elif age >= 6:
                        v["st"] = "done"
                continue
            e = v.get("e", e0)
            stop_atr, take_atr = {"s1t2": (1, 2), "s2t4": (2, 4), "tight": (0.5, 1.5), "be": (2, 3),
                                  "time6": (2, None), "time24": (2, None), "confirm": (1.5, 3),
                                  "pullback": (1.5, 3), "part": (None, None), "trail": (None, None)}[code]
            v["best"] = max(v.get("best", 0.0), fav(hi, e))
            if code in ("trail", "part"):
                width = 1.5 if code == "trail" else 1.0
                if code == "part" and not v.get("half") and v["best"] >= 1:
                    v["pct"] = round(0.5 * (a / e) * 100, 3)          # половина зафиксирована на +1 ATR
                    v["w"], v["half"] = 0.5, True
                stop_px = e + s * (v["best"] - width) * a
                if fav(lo, e) <= v["best"] - width:
                    self._close(f, v, stop_px)
                continue
            stop_level = -stop_atr
            if code == "be" and v["best"] >= 1:
                stop_level = 0.0
            if fav(lo, e) <= stop_level:
                self._close(f, v, e + s * stop_level * a)
            elif take_atr is not None and fav(hi, e) >= take_atr:
                self._close(f, v, e + s * take_atr * a)
            elif code == "time6" and age >= 6 or code == "time24" and age >= 24:
                self._close(f, v, bar.close)

    # ---------- запись ----------
    def _finish(self, f: dict, now: int) -> None:
        res = {k: f["v"][k]["pct"] for k, _ in VARIANTS}
        best = max(res, key=res.get)
        real = f["real"] or 0.0
        row = [_iso(f["t0"]), _iso(now), f.get("book", self.book), f["bot"], f["coin"], "лонг" if f["side"] > 0 else "шорт",
               f"{f['entry']:.6g}", f"{f['atr'] / f['entry'] * 100:.3f}", f["regime"], f"{real:.3f}",
               best, f"{res[best]:.3f}", f"{res[best] - real:.3f}"] + [f"{res[k]:.3f}" for k, _ in VARIANTS]
        self.rows_written = getattr(self, "rows_written", 0) + 1
        if not self.persist:
            self.last_row = dict(zip(HEAD, row))
            return
        p = self.dir / "fan.csv"
        try:
            new = not p.exists()
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(HEAD)
                w.writerow(row)
        except OSError as e:
            print(f"fan.csv write failed: {e}", flush=True)

    def save(self, force: bool = False) -> None:
        import time
        if not self.persist:
            return
        if not force and time.time() - getattr(self, "_saved", 0) < 600:
            return                                       # раз в 10 минут: на арене тысячи открытых вееров
        self._saved = time.time()
        try:
            tmp = self.dir / "fan.tmp"
            tmp.write_text(json.dumps({"open": self.open}, ensure_ascii=False))
            tmp.replace(self.dir / "fan.json")
        except OSError as e:
            print(f"fan.json write failed: {e}", flush=True)


# ---------- сводка ----------
def load(state_dir: Path) -> list[dict]:
    p = Path(state_dir) / "fan.csv"
    try:
        with p.open() as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def summary(rows: list[dict], now: float, label: str = "") -> tuple[str, list[dict]]:
    """Сводка живой базы: по каждому боту — вариант с лучшим средним (вес свежести) против «как сделали».
    Возвращает текст и список уроков (бот, вариант, разрыв, доля случаев, где вариант лучше)."""
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r["bot"], []).append(r)
    lines, lessons = [], []
    for bot, rs in sorted(by.items(), key=lambda kv: -len(kv[1])):
        wsum, acc, real = 0.0, {k: 0.0 for k, _ in VARIANTS}, 0.0
        for r in rs:
            try:
                age_d = max(0.0, (now - datetime.fromisoformat(r["close_utc"]).timestamp()) / 86400)
            except ValueError:
                continue
            w = math.pow(0.5, age_d / HALF_LIFE_D)
            wsum += w
            real += w * float(r["real_pct"])
            for k, _ in VARIANTS:
                acc[k] += w * float(r[f"v_{k}"])
        if not wsum:
            continue
        avg = {k: acc[k] / wsum for k in acc}
        real /= wsum
        best = max(avg, key=avg.get)
        wins = sum(1 for r in rs if float(r[f"v_{best}"]) > float(r["real_pct"]))
        share = wins / len(rs)
        lines.append(f"• {bot}: сделок {len(rs)}, как сделали {real:+.2f}%/сд, лучший вариант «{NAMES[best]}» "
                     f"{avg[best]:+.2f}%/сд (лучше в {share:.0%})")
        if len(rs) >= MIN_N and avg[best] - real > 0.1 and share >= 0.6:
            lessons.append({"bot": bot, "variant": best, "gap": round(avg[best] - real, 3), "share": round(share, 2),
                            "n": len(rs)})
    head = f"🌬 Веер вариантов{(' (' + label + ')') if label else ''}: живая база {len(rows)} сделок"
    if lessons:
        lines.append("Уроки (устойчиво лучше, чем сделали):")
        lines += [f"  — {x['bot']}: «{NAMES[x['variant']]}» на {x['gap']:+.2f}%/сд, в {x['share']:.0%} из {x['n']}"
                  for x in lessons]
    return "\n".join([head] + lines[:25]), lessons
