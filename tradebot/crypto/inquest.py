"""Разбор причин КАЖДОЙ закрытой сделки мозгом (правило Станислава 01.12.2026).

«Каждая убыточная сделка должна разбираться: кто из отделов не отработал, где недопонимание между ними, обрыв
стратегии, обрыв связи или обрыв принятия решения. Были ли шансы на плюс? Почему мы их не использовали? Что нужно
было сделать на этой конкретной сделке, чтобы она вышла в плюс? Модель должна сама анализировать и записывать».

Что делает (сразу при закрытии, по записи tradedb, без ИИ — мгновенно и бесплатно):
  1. Восстанавливает путь позиции по часам: средняя цена и размер НА ТОТ МОМЕНТ (с доборами и частичными
     выходами), нереализованный итог в $ с комиссиями на каждой свече.
  2. Шансы на плюс: лучший момент по закрытию часа (это реально можно было поймать решением раз в час), сколько $
     и когда; отдельно — лучший ход внутри часа.
  3. Проверка альтернатив на этом же пути цены («что надо было сделать»): не входить; стоп в безубыток после хода
     в плюс; фиксация половины на +1 ATR; без доборов; выход по первому сигналу разворота ширины рынка; выход по
     времени через 24 ч; размер под риск ≤1% счёта. У каждой — итог в $ вместо фактического.
  4. Цепочка ответственности: кто должен был сработать (бот: вход / добор / фиксация прибыли; отдел режима рынка;
     дежурная часть; мозг; риск-офис; отдел исполнения; отдел данных) и где обрыв:
       стратегия — правила на этот случай нет или оно плохое;
       связь     — сигнал в данных был, но до мозга/бота не дошёл (нет записи дозора, нет в справке мозга);
       решение   — сигнал дошёл (дозор записал, в справке мозга он был), а команды не было или вход одобрили;
       исполнение / данные — комиссия съела ход / нет записи входа;
       нет обрыва — все отделы отработали, рынок не дал хода (честно: это цена торговли).
  5. Вывод: главная причина (альтернатива, которая спасла бы больше всего $), что конкретно надо было сделать,
     какие факторы против сделки были видны заранее, урок.
Куда пишется:
  • в запись сделки (rec["inquest"]) и строкой в <tradedb>/inquest.csv — база разборов Центра обучения
    (полка «5. Обучение» библиотеки; метки: номер сделки, номер решения, бот, основа, монета, режим);
  • коротко — в подпись к сделке в Telegram (вместо старого «урока», который на убытках писал «ошибки нет»);
  • табель ответственности: счётчик причин по отделам (/inquest, вечерний разбор, сводка дня
    <tradedb>/inquest/ГГГГ-ММ-ДД.md — на совещание 22:00 NY).
Повтор одной причины у одного бота (основа) N раз за 7 дней → вызов Центра с ПРОВЕРКОЙ НА ИСТОРИИ: та же
альтернатива прогоняется по ВСЕМ сделкам этого бота за 30 дней (и прибыльным тоже — безубыток может срезать
прибыль). Помогает в целом — предложение совету (тень на арене); не помогает — «это не системная ошибка, правило не
трогаем». Правила ботов по одной сделке не меняются: это подгонка. Устав — docs/INQUEST_RU.md.
"""
from __future__ import annotations

import bisect
import csv
import re
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

HEADER = ["id", "close_utc", "book", "bot", "base", "coin", "side", "decision_id", "regime", "pnl", "acct_pct",
          "chance", "best_usd", "best_utc", "dept", "break", "cause", "gain_usd", "todo", "factors", "lesson",
          "causes", "confidence"]
REPEAT_N = {"основной": 3, "арена": 6}    # сколько раз одна причина у одной основы за 7 дней = повтор
REPEAT_DAYS = 7
TURN_SHARE = 0.6                          # как engine.market_turn: BTC и ≥60% монет в одну сторону
TURN_MA, TURN_BACK = 72, 24
CONFIRM_H = 24
ACCT_LIMIT = 0.01                         # цена ошибки: сделка ≤1% счёта
FEE_DEFAULT = 0.0004
# причина → (отдел, вид обрыва по умолчанию, коротко)
CAUSES = {
    "вход_против_рынка": ("Бот: вход", "стратегия", "вход против рынка"),
    "вход_не_вовремя": ("Бот: вход", "стратегия", "цена сразу пошла против"),
    "нет_безубытка": ("Бот: фиксация прибыли", "стратегия", "был плюс — не защитили"),
    "нет_фиксации": ("Бот: фиксация прибыли", "стратегия", "был плюс — не забрали часть"),
    "добор_против": ("Бот: добор", "стратегия", "доборы увеличили убыток"),
    "поздний_разворот": ("Отдел режима рынка", "стратегия", "разворот рынка увидели поздно"),
    "долгое_удержание": ("Бот: выход", "стратегия", "долго держали убыточную позицию"),
    "размер": ("Риск-офис", "стратегия", "убыток больше 1% счёта"),
    "комиссия": ("Отдел исполнения", "исполнение", "ход меньше комиссии"),
    "нет_данных": ("Отдел данных", "данные", "вход не записан"),
    "рынок": ("Рынок", "нет обрыва", "отделы отработали, рынок не дал хода"),
    "короткая": ("Разборы сделок", "данные", "сделка короче часа — разбор по минутам ещё не умеем"),
}
BREAKS = ("стратегия", "связь", "решение", "исполнение", "данные", "нет обрыва")


def _f(x, default=0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def _ts(s) -> int:
    try:
        return int(datetime.fromisoformat(str(s)).timestamp())
    except (TypeError, ValueError):
        return 0


def _iso(t: int) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _hm(t: int) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%d.%m %H:%M")


def _usd(x: float) -> str:
    return f"{'+' if x >= 0 else '−'}${abs(x):,.2f}"


# ---------- путь позиции ----------
class Path_:
    """Позиция по часам: на каждой свече — размер, средняя на тот момент, уже зафиксированное и уплаченные комиссии."""

    def __init__(self, rec: dict, hist: dict | None = None):
        self.sgn = 1 if rec.get("side") == "лонг" else -1
        fills = rec.get("fills") or []
        self.t_in = _ts(rec.get("open_utc")) or (_ts(fills[0].get("time_utc")) if fills else 0)
        self.t_out = _ts(rec.get("close_utc"))
        usd = sum(_f(f.get("usd")) for f in fills)
        self.fee_rate = (sum(_f(f.get("fee")) for f in fills) / usd) if usd else FEE_DEFAULT
        self.fee_rate = min(max(self.fee_rate, 0.0), 0.003) or FEE_DEFAULT
        self.events = []                              # (t, action, qty_coins, price, fee, brain)
        for f in fills:
            px = _f(f.get("price"))
            if px <= 0:
                continue
            self.events.append((_ts(f.get("time_utc")), f.get("action") or "", _f(f.get("usd")) / px, px,
                                _f(f.get("fee")), f.get("brain") or ""))
        self.events.sort(key=lambda e: e[0])
        self.opens = [e for e in self.events if e[1] in ("открыта", "добор")]
        raw = (rec.get("bars_1h") or {}).get("before") or []
        if self.opens and hist and (not raw or raw[0][0] > self.opens[0][0] - 3600):
            raw = [[b.t, b.open, b.high, b.low, b.close] for b in hist.get(rec.get("coin"), [])]
        self.bars = [b for b in raw if self.t_in - 3600 < b[0] <= self.t_out]
        self.ok = bool(self.opens) and bool(self.bars) and self.t_out > 0
        self.atr = _f((rec.get("context") or {}).get("atr_pct")) or 0.01
        self.steps = self._walk() if self.ok else []

    def _walk(self) -> list[dict]:
        qty = avg = realized = fees = 0.0
        ev = list(self.events)
        out = []
        for b in self.bars:
            t, _o, h, lo, c = b[:5]
            while ev and ev[0][0] < t + 3600 and ev[0][1] != "закрыта":
                et, act, q, px, fee, _br = ev.pop(0)
                fees += fee
                if act in ("открыта", "добор"):
                    avg = (avg * qty + px * q) / (qty + q) if qty + q else px
                    qty += q
                elif act == "частично закрыта":
                    q = min(q, qty)
                    realized += self.sgn * q * (px - avg)
                    qty -= q
            if qty <= 0:
                continue
            out.append({"t": t, "qty": qty, "avg": avg, "realized": realized, "fees": fees,
                        "close": c, "fav": h if self.sgn > 0 else lo, "adv": lo if self.sgn > 0 else h,
                        "first": t <= self.t_in})
        return out

    def pnl_at(self, s: dict, px: float) -> float:
        """Итог, если закрыть всё по цене px на этом шаге: зафиксированное + открытое − все комиссии (с выходом)."""
        return s["realized"] + self.sgn * s["qty"] * (px - s["avg"]) - s["fees"] - s["qty"] * px * self.fee_rate

    def usd_at(self, s: dict) -> float:
        return s["qty"] * s["avg"]


# ---------- ширина рынка задним числом (как engine.market_turn) ----------
def _index(hist: dict) -> dict:
    return {c: ([b.t for b in h], h) for c, h in hist.items() if h}


def turn_at(idx: dict, t: int) -> tuple[int, float]:
    """Поворот ширины рынка на закрытии часа t: (+1/−1/0, доля монет вместе с BTC)."""
    regs = {}
    for c, (ts, h) in idx.items():
        k = bisect.bisect_right(ts, t)
        if k <= TURN_MA:
            continue
        px = h[k - 1].close
        ma = sum(b.close for b in h[k - TURN_MA:k]) / TURN_MA
        ago = h[k - 1 - TURN_BACK].close
        regs[c] = 1 if px > ma and px > ago else (-1 if px < ma and px < ago else 0)
    b = regs.get("BTC", 0)
    if not b or not regs:
        return 0, 0.0
    share = sum(1 for r in regs.values() if r == b) / len(regs)
    return (b, share) if share >= TURN_SHARE else (0, share)


# ---------- что знала система ----------
_TAIL: dict = {}


TAIL_FIRST_BYTES = 4 << 20     # 03.12: при первом чтении — только последние 4 МБ файла
TAIL_KEEP = 5000               # строк в памяти на файл
_REC_START = re.compile(rb"^\d{4}-\d\d-\d\dT")     # строка-запись начинается со времени (в полях бывают переводы строк)


def read_tail(p: Path, pos: int | None, header: list | None, first_bytes: int | None = None):
    """Записи CSV после байта pos (None — только хвост first_bytes файла), без чтения файла целиком.
    Поля с переводами строк (обоснования мозга) разбираются верно; недописанная запись остаётся на следующий раз.
    Возвращает (header, записи-списки, новый pos)."""
    with p.open("rb") as fh:
        first = fh.readline()
        if header is None:
            header = next(csv.reader([first.decode("utf-8", "replace")]), [])
        if pos is None:
            size = fh.seek(0, 2)
            first_bytes = TAIL_FIRST_BYTES if first_bytes is None else first_bytes
            off = max(len(first), size - first_bytes)
            fh.seek(off)
            if off > len(first):
                fh.readline()                                   # обрывок строки до границы
                while True:                                     # до начала записи (не середина многострочного поля)
                    at = fh.tell()
                    ln = fh.readline()
                    if not ln or _REC_START.match(ln):
                        fh.seek(at)
                        break
        else:
            fh.seek(pos)
        pos = fh.tell()
        got = [pos]

        def lines():
            for raw in fh:
                if not raw.endswith(b"\n"):
                    return                                      # недописанная строка
                got[0] += len(raw)
                yield raw.decode("utf-8", "replace")
        rows, done = [], pos
        rd = csv.reader(lines())
        while True:
            try:
                r = next(rd)
            except StopIteration:
                break
            except csv.Error:
                break
            done = got[0]
            rows.append(r)
    return header, rows, done


def _tail_rows(p: Path, keep_s: int = 10 * 86400) -> list[dict]:
    """Дочитывает CSV с прошлого места (dossiers.csv арены растёт на тысячи строк в день).
    03.12 ошибка: первый вызов читал файл ЦЕЛИКОМ и держал каждую строку словарём. dossiers.csv арены на сервере
    100+ МБ → больше 1 ГБ памяти на первом же закрытии сделки после запуска; служба падала по памяти (OOM)
    каждые ~90 с с 06:54 UTC. Теперь: заголовок + хвост TAIL_FIRST_BYTES, в памяти не больше TAIL_KEEP строк."""
    from collections import deque
    try:
        size = p.stat().st_size
    except OSError:
        return []
    st = _TAIL.get(p)
    if st is None or (st["pos"] is not None and size < st["pos"]):
        st = _TAIL[p] = {"pos": None, "header": None, "rows": deque(maxlen=TAIL_KEEP)}
    if st["pos"] is None or size > st["pos"]:
        try:
            st["header"], rows, st["pos"] = read_tail(p, st["pos"], st["header"])
        except OSError:
            rows = []
        h = st["header"]
        for r in rows:
            if len(r) == len(h) and r != h:
                st["rows"].append(dict(zip(h, r)))
    return list(st["rows"])                         # память ограничена TAIL_KEEP строками (keep_s — для совместимости)


def knowledge(dirs: list[Path], t0: int, t1: int, coin: str, against: int) -> dict:
    """Что знали мозг и дежурная часть в окне [t0, t1]: дозор (lookout.csv) и справки мозга (dossiers.csv)."""
    a, b = _iso(t0), _iso(t1)
    look, dos = [], []
    for d in dirs:
        for r in _tail_rows(Path(d) / "lookout.csv"):
            if a <= r.get("time_utc", "") <= b and (r.get("kind", "").startswith(("turn", "against"))):
                look.append(r)
        for r in _tail_rows(Path(d) / "dossiers.csv"):
            if a <= r.get("time_utc", "") <= b and "повернул" in (r.get("situation") or ""):
                word = "вверх" if against > 0 else "вниз"
                if word in r["situation"] or not against:
                    dos.append(r)
    return {"lookout": look[:3], "dossiers": dos[:3]}


def dossier(dirs: list[Path], did: str) -> dict | None:
    if not did:
        return None
    for d in dirs:
        for r in reversed(_tail_rows(Path(d) / "dossiers.csv")):
            if r.get("decision_id") == did:
                return r
    return None


def journal_fills(dirs: list[Path], rec: dict) -> list[dict]:
    """Позиция открыта до начала trades.csv (27.11): входы берём из journal.csv (qty, цена, комиссия)."""
    t_out = rec.get("close_utc") or ""
    open_side = "buy" if rec.get("side") == "лонг" else "sell"
    last = (rec.get("fills") or [{}])[-1]
    q_close = _f(last.get("usd")) / _f(last.get("price"), 1.0) if _f(last.get("price")) else 0.0
    for d in dirs:
        p = Path(d) / "journal.csv"
        if not p.exists():
            continue
        rows = [r for r in _tail_rows(p, keep_s=60 * 86400)
                if r.get("bot") == rec.get("bot") and r.get("coin") == rec.get("coin") and r.get("time_utc", "") < t_out]
        opens: list[dict] = []
        for r in rows:
            if r.get("side") == open_side and abs(_f(r.get("realized_pnl"))) < 1e-9:
                opens.append(r)
            else:
                opens = []
        if not opens:
            continue
        keep, q = [], 0.0
        for r in reversed(opens):                  # с конца: столько входов, сколько закрыли
            if q_close and q >= q_close * 0.97:
                break
            keep.insert(0, r)
            q += _f(r.get("qty"))
        out = [{"time_utc": r["time_utc"], "action": "открыта" if i == 0 else "добор", "side": rec.get("side"),
                "usd": r.get("notional"), "price": r.get("price"), "fee": r.get("fee"), "reason": r.get("reason", ""),
                "brain": ""} for i, r in enumerate(keep)]
        return out + [last]
    return []


# ---------- разбор ----------
def laws_at(hist: dict | None, coin: str, bot: str, sgn: int, t_in: int) -> list[tuple[str, str]]:
    """Законы свода (codex.py), которые вход нарушал по закрытым часовым свечам на момент входа: Т-1, Т-2, С-1 — азбука,
    Т-3 «догонял» — спорный. Мозг азбуку не пускает, так что здесь ловятся входы мимо мозга (контроли, сбой) и Т-3."""
    if not hist or not coin or not t_in:
        return []
    from . import codex
    fam = codex.family(str(bot).split("·")[0])
    if codex.is_neutral(str(bot).split("·")[0]) or fam in codex.CONTROL:
        return []
    cut = lambda bs: [b for b in (bs or []) if b.t + 3600 <= t_in]  # noqa: E731 — только закрытые до входа часы
    h, btc = cut(hist.get(coin)), cut(hist.get("BTC"))
    out = []
    bs = codex.side_of(btc)
    if bs and bs != sgn and coin != "BTC":
        ma = sum(b.close for b in btc[-codex.MA_H:]) / codex.MA_H
        if abs(btc[-1].close / ma - 1) >= codex.NEAR_MA:
            out.append(("Т-1", f"вход против рынка: BTC {'растёт' if bs > 0 else 'падает'}"))
    cs, run = codex.side_of(h), codex.run_atr(h)
    if codex.against_trend(fam, cs, run, sgn):
        out.append(("Т-2", f"против тренда монеты: {coin} {'растёт' if cs > 0 else 'падает'}"))
    if fam in codex.TREND_FAMILY and cs != sgn and len(h) > codex.MA_H:
        out.append(("С-1", "трендовый бот без тренда монеты"))
    if run is not None and run * sgn >= codex.STRONG_ATR:
        out.append(("Т-3", f"догонял: {coin} уже прошла {abs(run):.1f} диапазона за сутки в сторону входа"))
    return out


def analyse(rec: dict, hist: dict | None = None, dirs: list[Path] | None = None, equity: float | None = None,
            book: str = "основной", idx: dict | None = None) -> dict:
    """Разбор причин одной закрытой сделки. rec — запись tradedb.build (с fills и свечами)."""
    pnl = _f(rec.get("pnl"))
    dirs = [Path(d) for d in (dirs or [])]
    restored = False
    if not any((f.get("action") in ("открыта", "добор")) for f in rec.get("fills") or []) and dirs:
        jf = journal_fills(dirs, rec)
        if len(jf) > 1:
            rec = dict(rec, fills=jf, open_utc=jf[0]["time_utc"])
            restored = True
    p = Path_(rec, hist)
    sgn = p.sgn
    idx = idx if idx is not None else (_index(hist) if hist else {})
    ctx = rec.get("context") or {}
    causes: list[dict] = []
    alts: dict = {}
    out = {"id": rec.get("id"), "close_utc": rec.get("close_utc"), "book": book, "bot": rec.get("bot"),
           "base": rec.get("base") or rec.get("bot"), "coin": rec.get("coin"), "side": rec.get("side"),
           "decision_id": rec.get("decision_id") or "", "pnl": round(pnl, 2), "confidence": "высокая"}
    try:
        from .desks import regime_bucket
        out["regime"] = regime_bucket(ctx.get("atr_pct"), ctx.get("btc_24h"))
    except Exception:  # noqa: BLE001
        out["regime"] = ""
    out["acct_pct"] = round(pnl / equity, 5) if equity else None
    if restored:
        out["confidence"] = "средняя (вход из journal.csv)"

    def add(code, gain, text, brk=None, dept=None, alt=None):
        d, b, short = CAUSES[code]
        causes.append({"code": code, "dept": dept or d, "break": brk or b, "short": short, "gain": round(gain, 2),
                       "text": text, "alt": None if alt is None else round(alt, 2)})

    if not p.ok:
        out.update(chance="н/д", best_usd=None, best_utc="", confidence="низкая")
        out["factors_list"] = []
        if pnl < 0 and not p.opens:
            add("нет_данных", 0.0, "в журнале нет входа этой позиции (открыта до начала записи) — путь не восстановить; "
                                   "разбор только по итогу")
        elif pnl < 0:
            gross = pnl + _f(rec.get("fees"))
            if gross > 0:
                add("комиссия", -pnl, f"по цене сделка в плюсе ({_usd(gross)}), комиссии перевели в минус")
            else:
                add("короткая", 0.0, "сделка короче часовой свечи — путь внутри не восстановить; разбор по минутным "
                                     "свечам — вакансия отдела разборов")
        return _finish(out, causes, alts, rec, p, pnl)

    steps = p.steps
    fees_rt = 2 * p.fee_rate
    if (p.t_out - p.t_in) < 3600:
        out["confidence"] = "низкая (сделка короче часа, разбор по часовым свечам грубый)"
    # --- шансы на плюс
    later = [s for s in steps if not s["first"]] or steps
    best = max(later, key=lambda s: p.pnl_at(s, s["close"]))
    best_usd = p.pnl_at(best, best["close"])
    best_in = max(sgn * (s["fav"] / s["avg"] - 1) for s in later)
    trig = max(p.atr, 3 * fees_rt)
    out.update(chance="да" if best_usd > 0 else "нет", best_usd=round(best_usd, 2), best_utc=_iso(best["t"]))
    alts["лучший_момент"] = {"pnl": best_usd, "t": best["t"]}

    # --- альтернативы на этом же пути
    # 1) безубыток: после закрытия часа в плюсе ≥ trig — стоп на средней + комиссии
    be = None
    armed = False
    for s in steps:
        if not armed and not s["first"] and sgn * (s["close"] / s["avg"] - 1) >= trig:
            armed = True
            arm_t = s["t"]
            continue
        if armed:
            be_px = s["avg"] * (1 + sgn * fees_rt)
            if sgn * (s["adv"] - be_px) <= 0:
                be = (p.pnl_at(s, be_px), arm_t, s["t"])
                break
    if be:
        alts["безубыток"] = {"pnl": be[0], "t": be[1]}
    # 2) половина на +1 ATR
    part = next((s for s in later if sgn * (s["fav"] / s["avg"] - 1) >= max(p.atr, 2 * fees_rt)), None)
    if part:
        tp = s_px = part["avg"] * (1 + sgn * max(p.atr, 2 * fees_rt))
        half = 0.5 * (p.sgn * part["qty"] * (s_px - part["avg"]) - part["qty"] * tp * p.fee_rate)
        alts["половина"] = {"pnl": half + 0.5 * pnl, "t": part["t"]}
    # 3) без доборов: только первый вход, тот же выход
    o0 = p.opens[0]
    adds = [e for e in p.opens[1:]]
    exit_px = _f(rec.get("exit_price")) or steps[-1]["close"]
    if adds:
        q0 = o0[2]
        alt0 = sgn * q0 * (exit_px - o0[3]) - o0[4] - q0 * exit_px * p.fee_rate
        alts["без_доборов"] = {"pnl": alt0, "t": adds[0][0]}
    # 4) разворот ширины рынка против позиции
    turn = None
    if idx:
        t_entry_turn, sh0 = turn_at(idx, p.t_in)
        out["turn_at_entry"] = t_entry_turn
        run = 0
        for s in steps:
            tt = s["t"] + 3600                         # решение на закрытии часа
            if tt > p.t_out:
                break
            d, sh = turn_at(idx, tt)
            if d == -sgn:
                run += 1
                if turn is None:
                    turn = {"t": tt, "share": sh, "pnl": p.pnl_at(s, s["close"])}
                if run >= CONFIRM_H and "t_conf" not in turn:
                    turn.update(t_conf=tt, pnl_conf=p.pnl_at(s, s["close"]))
            else:
                run = 0
        if turn:
            alts["разворот"] = turn
    else:
        t_entry_turn, sh0 = 0, 0.0
    # 5) выход по времени через 24 ч
    hold = (p.t_out - p.t_in) / 3600
    if hold > 30:
        s24 = next((s for s in steps if s["t"] >= p.t_in + 24 * 3600), None)
        if s24 and p.pnl_at(s24, s24["close"]) <= 0:      # правило «сутки без плюса — закрыть», не «угадать пик»
            alts["время_24ч"] = {"pnl": p.pnl_at(s24, s24["close"]), "t": s24["t"]}

    # --- что знали заранее: справка мозга на входе
    dos = dossier(dirs, out["decision_id"]) if dirs else None
    brain_in = (rec.get("brain_in") or "")
    reg = int(_f(ctx.get("regime")))
    btc24 = _f(ctx.get("btc_24h"))
    factors = []
    if t_entry_turn == -sgn:
        factors.append(f"при входе ширина рынка уже повернула {'вверх' if sgn < 0 else 'вниз'} ({sh0:.0%} монет с BTC)")
    if reg == -sgn:
        factors.append("медленный режим монеты против стороны сделки")
    if btc24 * sgn < -0.015:
        factors.append(f"BTC за сутки до входа {btc24:+.1%} — против сделки")
    c24 = _f(ctx.get("coin_24h"))
    if c24 * sgn < -0.04:
        factors.append(f"монета за сутки {c24:+.1%} против стороны — вход в рывок")
    if dos:
        sit = dos.get("situation") or ""
        if sit and ("против" in sit or "повернул" in sit):
            factors.append(f"в справке мозга на входе: «{sit}»")
        lv = dos.get("learn_verdict") or ""
        if lv and lv not in ("мало опыта", "—") and ("убыт" in lv or "хуже" in lv or "против" in lv):
            factors.append(f"Центр обучения на входе: «{lv}» (похожих {dos.get('learn_n')})")
    laws = laws_at(hist, rec.get("coin"), out.get("base") or out.get("bot") or "", sgn, p.t_in)
    out["laws"] = ", ".join(x for x, _ in laws)
    factors[:0] = [f"закон {x}: {why}" for x, why in laws]   # 02.12: номер нарушенного закона свода — первым
    out["factors_list"] = factors

    if pnl >= 0:
        return _finish(out, causes, alts, rec, p, pnl)

    # ---------- причины убытка ----------
    loss = -pnl
    gross = pnl + _f(rec.get("fees"))
    if gross > 0:
        add("комиссия", loss, f"по цене сделка в плюсе ({_usd(gross)}), комиссии {_usd(-_f(rec.get('fees')))} "
                              "перевели в минус: цель меньше издержек")
    # вход против рынка: знали ли
    entry_against = t_entry_turn == -sgn or (reg == -sgn and btc24 * sgn < -0.015)
    if entry_against:
        knew = bool(dos and ("против" in (dos.get("situation") or "") or "повернул" in (dos.get("situation") or "")))
        if knew:
            add("вход_против_рынка", loss, f"мозг знал («{dos['situation']}»), но одобрил вход "
                                           f"({brain_in[:60] or 'одобрено'}) — правильно было отказать",
                brk="решение", dept="Мозг")
        else:
            add("вход_против_рынка", loss, "вход против рынка: " + "; ".join(factors[:2]) +
                " — фильтра у бота нет, " + ("в справке мозга этого не было" if dos else
                                             "справки мозга по этому входу нет"),
                brk="стратегия" if dos else "связь")
    # не было шанса и цена сразу против
    first3 = later[:3]
    if best_usd <= 0 and first3 and min(sgn * (s["adv"] / s["avg"] - 1) for s in first3) <= -1.5 * p.atr \
            and not entry_against:
        add("вход_не_вовремя", min(loss, loss * 0.5), f"в плюс по закрытию часа не выходила ни разу (лучший ход внутри "
                                                      f"часа {best_in:+.1%}), за первые 3 часа цена ушла против "
                                                      "больше 1.5 ATR — вход в начало встречного движения")
    # был плюс — не защитили
    if best_usd > 0:
        if be and be[0] > pnl:
            note, brk = "", None
            if book == "основной" and (out["base"] or "").startswith("trend"):
                import os
                if not float(os.getenv("MAIN_GUARD_BE_TREND", "0") or 0):
                    note = ("; правило безубытка тренда уже написано (PR #86), но на основном выключено "
                            "(MAIN_GUARD_BE_TREND=0) — ждёт решения")
                    brk = "решение"
            add("нет_безубытка", be[0] - pnl,
                f"в {_hm(be[1])} позиция была в плюсе ≥{trig:.1%} (лучший момент {_hm(best['t'])}: {_usd(best_usd)}); "
                f"стоп в безубыток закрыл бы её в {_hm(be[2])} с {_usd(be[0])} вместо {_usd(pnl)}" + note,
                brk=brk, alt=be[0])
        elif "половина" in alts and alts["половина"]["pnl"] > pnl:
            add("нет_фиксации", alts["половина"]["pnl"] - pnl,
                f"цена дошла до +1 ATR в {_hm(alts['половина']['t'])}; фиксация половины дала бы "
                f"{_usd(alts['половина']['pnl'])} вместо {_usd(pnl)}", alt=alts["половина"]["pnl"])
    # доборы
    if "без_доборов" in alts:
        a0 = alts["без_доборов"]["pnl"]
        if a0 - pnl > max(1.0, 0.2 * loss):
            add_brk, add_dept, extra = "стратегия", None, ""
            if idx:
                bad = [e for e in adds if turn_at(idx, e[0])[0] == -sgn]
                if bad:
                    add_brk, add_dept = "решение", "Мозг"
                    extra = (f"; {len(bad)} из {len(adds)} доборов — когда ширина рынка уже повернула против, "
                             f"мозг их одобрил ({bad[0][5][:50] or 'одобрено'})")
            add("добор_против", a0 - pnl, f"{len(adds)} добор(а) против движения: без них итог {_usd(a0)} вместо "
                                          f"{_usd(pnl)}" + extra, brk=add_brk, dept=add_dept, alt=a0)
    # разворот рынка
    if turn and turn["pnl"] > pnl + max(1.0, 0.1 * loss) and p.t_out - turn["t"] >= 2 * 3600:
        k = knowledge(dirs, turn["t"], p.t_out, rec.get("coin"), -sgn) if dirs else {"lookout": [], "dossiers": []}
        wait = (p.t_out - turn["t"]) / 3600
        base = (f"ширина рынка повернула против позиции в {_hm(turn['t'])} ({turn['share']:.0%} монет с BTC), позиция "
                f"закрыта через {wait:.0f} ч; выход по первому сигналу — {_usd(turn['pnl'])} вместо {_usd(pnl)}")
        if "рынок повернул" in (rec.get("reason_out") or ""):
            add("поздний_разворот", turn["pnl"] - pnl, base + "; правило разворота сработало, но после подтверждения "
                                                              f"через {wait:.0f} ч — это цена подтверждения",
                alt=turn["pnl"])
        elif k["lookout"] or k["dossiers"]:
            src = ("дозор записал «" + k["lookout"][0]["text"][:70] + "»") if k["lookout"] else \
                  ("в справке мозга было «" + k["dossiers"][0]["situation"][:70] + "»")
            add("поздний_разворот", turn["pnl"] - pnl, base + f"; {src}, но команды на выход не было",
                brk="решение", dept="Мозг", alt=turn["pnl"])
        else:
            add("поздний_разворот", turn["pnl"] - pnl, base + "; ни дозор, ни справка мозга этот сигнал не передали",
                brk="связь", dept="Дежурная часть / отдел режима", alt=turn["pnl"])
    # долгое удержание
    if "время_24ч" in alts and alts["время_24ч"]["pnl"] > pnl + max(1.0, 0.2 * loss):
        a = alts["время_24ч"]["pnl"]
        add("долгое_удержание", a - pnl, f"держали {hold:.0f} ч; выход через сутки дал бы {_usd(a)} вместо {_usd(pnl)}",
            alt=a)
    # размер
    if equity and loss / equity > ACCT_LIMIT:
        ok_usd = _f(rec.get("usd_max")) * ACCT_LIMIT * equity / loss
        add("размер", loss - ACCT_LIMIT * equity, f"убыток {loss / equity:.2%} счёта (норма ≤1%): при том же пути размер "
                                                  f"должен был быть ≤ ${ok_usd:,.0f} вместо ${_f(rec.get('usd_max')):,.0f}",
            alt=-ACCT_LIMIT * equity)
    if not causes and (p.t_out - p.t_in) < 3600:
        add("короткая", 0.0, f"сделка короче часа (лучший момент по часовым свечам {_usd(best_usd)}); что было внутри, "
                             "по часовым свечам не видно — разбор по минутным свечам пока вакансия")
    if not causes:
        add("рынок", 0.0, (f"плюса по закрытию часа не было (лучший момент {_usd(best_usd)}), вход не против "
                           "повернувшего рынка" + (", доборы не ухудшили итог" if adds else "") +
                           (" (отдельные признаки против: " + "; ".join(factors[:2]) + ", но не системные)"
                            if factors else "") + " — это цена торговли"))
    return _finish(out, causes, alts, rec, p, pnl)


TODO = {
    "вход_против_рынка": "не входить: вход против повернувшего рынка",
    "вход_не_вовремя": "ждать подтверждения входа (закрытие часа в сторону сделки)",
    "нет_безубытка": "перенести стоп в безубыток после хода в плюс",
    "нет_фиксации": "забрать половину на +1 ATR",
    "добор_против": "не доливать против движения",
    "поздний_разворот": "закрыть по первому сигналу разворота ширины рынка",
    "долгое_удержание": "закрыть по времени через сутки, раз позиция не вышла в плюс",
    "размер": "взять меньший размер — риск до стопа ≤1% счёта",
    "комиссия": "не входить, если цель меньше двойной комиссии",
    "нет_данных": "записывать вход каждой позиции",
    "рынок": "ничего — правила отработали",
    "короткая": "разобрать по минутным свечам (вакансия)",
}


def _finish(out: dict, causes: list, alts: dict, rec: dict, p: Path_, pnl: float) -> dict:
    causes.sort(key=lambda c: -c["gain"])
    main = causes[0] if causes else None
    out["causes"] = causes
    out["alts"] = {k: {"pnl": round(v.get("pnl", 0.0), 2), "utc": _iso(v["t"]) if v.get("t") else ""}
                   for k, v in alts.items()}
    out["factors"] = "; ".join(out.pop("factors_list", []))
    if pnl >= 0:
        out.update(dept="", **{"break": ""}, cause="", gain_usd=0.0)
        cap = ""
        if out.get("best_usd") and out["best_usd"] > pnl > 0:
            cap = f"забрали {pnl / out['best_usd']:.0%} лучшего момента ({_usd(out['best_usd'])} в {_hm(_ts(out['best_utc']))})"
        out["todo"] = ""
        out["lesson"] = "прибыль" + (f": {cap}" if cap else "")
        return out
    out.update(dept=main["dept"], **{"break": main["break"]}, cause=main["code"], gain_usd=main["gain"])
    out["todo"] = TODO.get(main["code"], "") + (f" → {_usd(main['alt'])} вместо {_usd(pnl)}"
                                                 if main.get("alt") is not None else "")
    if main["code"] == "короткая":
        out["lesson"] = "Разбор грубый: " + main["text"] + "."
    elif main["code"] == "рынок":
        out["lesson"] = "Ошибки отделов нет: " + main["text"] + "."
    else:
        chance = (f"Шанс на плюс был: {_usd(out['best_usd'])} в {_hm(_ts(out['best_utc']))}. "
                  if out.get("chance") == "да" else "Шанса на плюс по закрытию часа не было. ")
        out["lesson"] = (chance + f"Главная причина — {main['short']} ({main['dept']}, обрыв: {main['break']}): "
                         + main["text"] + ".")
    return out


def merge(les: dict, iq: dict) -> dict:
    """Урок postmortem → урок мозга. На убытке старый текст «ошибки нет, это цена торговли» верен, только если разбор
    причин не нашёл ни одного отдела, который мог спасти сделку. Метки postmortem остаются (их считают совет и школа)."""
    les = dict(les, inquest=iq)
    if _f(iq.get("pnl")) >= 0:
        return les
    les["lesson"] = iq.get("lesson") or les.get("lesson", "")
    if iq.get("todo") and iq.get("cause") not in ("рынок", "короткая"):
        les["apply"] = "надо было: " + iq["todo"]
        tags = [t for t in les.get("tags", []) if t != "по_правилам"]
        if iq.get("cause") and iq["cause"] not in tags:
            tags.append(iq["cause"])
        les["tags"] = tags
        les["process"] = "плохо"
    return les


# ---------- запись, база разборов ----------
def row(out: dict) -> list:
    return [out.get(k) if k != "causes" else
            " | ".join(f"{c['dept']}/{c['break']}/{c['code']}/{c['gain']}" for c in out.get("causes", []))
            for k in HEADER]


def save(tradedb_dir: Path, out: dict) -> None:
    try:
        p = Path(tradedb_dir) / "inquest.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        new = not p.exists()
        with p.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(HEADER)
            w.writerow(row(out))
    except OSError as e:
        print(f"inquest.csv write failed: {e}", flush=True)


def backfill(state_dir: Path, hist: dict | None, equity: float | None, book: str, now: float,
             days: float = 2.0, cap: int = 60) -> int:
    """Разобрать закрытые сделки, у которых нет разбора причин (01.12 обход 22:04: на основном 15 сделок закрыты в 07:00,
    до включения разбора, и /promises весь день красный «разобрано 0 из 15»). Не больше cap за раз."""
    import json
    from . import tradedb
    d = tradedb.folder(state_dir)
    since = _iso(int(now - days * 86400))
    try:
        with (d / "index.csv").open(newline="", errors="replace") as fh:
            idx = [r for r in csv.DictReader(fh) if (r.get("close_utc") or "") >= since]
    except OSError:
        return 0
    try:                                     # 03.12: только номера, построчно (inquest.csv арены — десятки МБ)
        with (d / "inquest.csv").open(newline="", errors="replace") as fh:
            done = {r.get("id") for r in csv.DictReader(fh)}
    except OSError:
        done = set()
    dirs = [Path(state_dir)] + ([Path(state_dir).parent] if book == "арена" else [])
    n = 0
    for r in idx:
        if r.get("id") in done or n >= cap:
            continue
        p = tradedb.path_for(state_dir, r["id"], _ts(r.get("close_utc")))
        try:
            rec = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        try:
            save(d, analyse(rec, hist, dirs, equity, book))
            n += 1
        except Exception as e:  # noqa: BLE001 — одна битая запись не должна мешать остальным
            print(f"inquest backfill {r.get('id')}: {type(e).__name__}: {e}", flush=True)
    return n


def load(tradedb_dir: Path) -> list[dict]:
    try:
        with (Path(tradedb_dir) / "inquest.csv").open(newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def caption(out: dict) -> str:
    """Подпись к сделке в Telegram (заменяет старый «урок»)."""
    if _f(out.get("pnl")) >= 0:
        return f"\n   🎓 {out['lesson']}" if out.get("lesson") and out["lesson"] != "прибыль" else ""
    s = f"\n   🔍 разбор мозга: {out['lesson']}"
    if out.get("todo") and out.get("cause") not in ("рынок", "короткая"):
        s += f"\n   ✅ надо было: {out['todo']}"
    more = [c for c in (out.get("causes") or [])[1:3] if isinstance(c, dict) and c.get("gain", 0) > 0]
    if more:
        s += "\n   ➕ ещё: " + "; ".join(f"{c['short']} ({c['dept']}, {_usd(c['gain'])})" for c in more)
    if out.get("factors"):
        s += f"\n   ⚠️ видно заранее: {out['factors'][:200]}"
    return s


def line(out: dict) -> str:
    """Одна строка на убыточную сделку для итога дня."""
    tid = out.get("id")
    return (f"№{tid} {out.get('bot')} {out.get('coin')} {out.get('side')} {_usd(_f(out.get('pnl')))}: "
            f"{CAUSES.get(out.get('cause'), ('', '', out.get('cause')))[2]} — {out.get('dept')}, обрыв: {out.get('break')}"
            + (f"; надо было: {out['todo']}" if out.get("todo") and out.get("cause") not in ("рынок", "короткая")
               else ""))


# ---------- табель ответственности ----------
def ledger(rows: list[dict], since_iso: str = "") -> dict:
    """Счётчик причин убытков: по отделам и видам обрыва, по (основа, причина). Только убыточные сделки."""
    dept: dict = {}
    brk: dict = {}
    pair: dict = {}
    for r in rows:
        if _f(r.get("pnl")) >= 0 or (since_iso and (r.get("close_utc") or "") < since_iso):
            continue
        d = dept.setdefault(r.get("dept") or "?", {"n": 0, "usd": 0.0, "gain": 0.0})
        d["n"] += 1
        d["usd"] += _f(r.get("pnl"))
        d["gain"] += _f(r.get("gain_usd"))
        b = brk.setdefault(r.get("break") or "?", {"n": 0, "usd": 0.0})
        b["n"] += 1
        b["usd"] += _f(r.get("pnl"))
        k = (r.get("base") or r.get("bot"), r.get("cause"))
        e = pair.setdefault(k, {"n": 0, "usd": 0.0, "gain": 0.0, "ids": []})
        e["n"] += 1
        e["usd"] += _f(r.get("pnl"))
        e["gain"] += _f(r.get("gain_usd"))
        e["ids"].append(r.get("id"))
    return {"dept": dept, "break": brk, "pair": pair}


def repeats(rows: list[dict], book: str, now: float) -> list[dict]:
    since = _iso(int(now - REPEAT_DAYS * 86400))
    led = ledger(rows, since)
    n = REPEAT_N.get(book, 3)
    out = []
    for (base, cause), e in led["pair"].items():
        if cause in ("рынок", "нет_данных", "короткая", "", None) or e["n"] < n:
            continue
        out.append({"base": base, "cause": cause, "n": e["n"], "usd": round(e["usd"], 2),
                    "gain": round(e["gain"], 2), "ids": e["ids"][-5:]})
    out.sort(key=lambda x: x["usd"])
    return out


def ledger_text(rows: list[dict], since_iso: str, label: str = "") -> str:
    led = ledger(rows, since_iso)
    if not led["dept"]:
        return ""
    lines = [f"📋 Табель ответственности{label} (убыточные сделки с {since_iso[:10]}):"]
    for d, v in sorted(led["dept"].items(), key=lambda kv: kv[1]["usd"]):
        lines.append(f"  {d}: {v['n']} сделок, {_usd(v['usd'])}; можно было спасти {_usd(v['gain'])}")
    lines.append("  обрывы: " + ", ".join(f"{b} {v['n']}" for b, v in
                                         sorted(led["break"].items(), key=lambda kv: -kv[1]["n"])))
    return "\n".join(lines)


# ---------- проверка причины на истории (не по одной сделке) ----------
ALT_OF = {"нет_безубытка": "безубыток", "нет_фиксации": "половина", "добор_против": "без_доборов",
          "поздний_разворот": "разворот", "долгое_удержание": "время_24ч", "вход_против_рынка": "не_входить"}


def history_check(tradedb_dir: Path, base: str, cause: str, hist: dict | None = None, days: int = 30,
                  now: float | None = None, limit: int = 400, dirs: list[Path] | None = None) -> dict | None:
    """Та же альтернатива на ВСЕХ сделках основы за `days` дней, прибыльных тоже. None — нельзя проверить."""
    key = ALT_OF.get(cause)
    if not key:
        return None
    now = now or time.time()
    since = _iso(int(now - days * 86400))
    try:
        with (Path(tradedb_dir) / "index.csv").open(newline="") as fh:
            ids = [(r["id"], r["close_utc"]) for r in csv.DictReader(fh)
                   if (r.get("base") or r.get("bot")) == base and r.get("close_utc", "") >= since]
    except OSError:
        return None
    ids = ids[-limit:]
    idx = _index(hist) if hist and key in ("разворот", "не_входить") else {}
    n = better = worse = 0
    delta = 0.0
    for tid, cu in ids:
        p = Path(tradedb_dir) / cu[:7] / f"{tid}.json"
        try:
            rec = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        res = analyse(rec, hist=hist, idx=idx, dirs=dirs) if key != "не_входить" else None
        pnl = _f(rec.get("pnl"))
        if key == "не_входить":
            if not idx:
                return None
            pp = Path_(rec)
            if not pp.ok or turn_at(idx, pp.t_in)[0] != -pp.sgn:
                continue
            alt = 0.0
        else:
            a = (res.get("alts") or {}).get(key)
            if a is None:
                n += 1
                continue                                # правило не сработало бы — итог тот же
            alt = a["pnl"]
        n += 1
        d = alt - pnl
        delta += d
        better += d > 0.01
        worse += d < -0.01
    if not n:
        return None
    return {"n": n, "delta": round(delta, 2), "better": better, "worse": worse,
            "helps": delta > 0 and better > worse}


def _side_guard_on() -> bool:
    from .brain import _on_env
    return _on_env("MARKET_SIDE_GUARD")


# причины, которые закрыты жёстким правилом мозга (не тень): включено ли правило и что оно делает
HARD_RULES = {
    "вход_против_рынка": (_side_guard_on, "с 01.12 (#121) мозг не пускает вход и добор против направления BTC"),
}


def proposal_text(rep: dict, chk: dict | None, book: str) -> str:
    alt = TODO.get(rep["cause"], rep["cause"])
    s = (f"🔁 Повтор причины ({book}): {rep['base']} — «{CAUSES[rep['cause']][2]}» {rep['n']} раз за {REPEAT_DAYS} дней, "
         f"{_usd(rep['usd'])}, на этих сделках можно было спасти {_usd(rep['gain'])} (№ {', '.join(map(str, rep['ids']))}). "
         f"Отдел: {CAUSES[rep['cause']][0]}.")
    hard = HARD_RULES.get(rep["cause"])
    if hard and hard[0]():
        # 01.12 Станислав: азбука торговли — жёсткое правило сразу, а не «тень на арене»
        return s + f" Это азбука, правило уже жёсткое: {hard[1]}. Повтор после включения — ошибка мозга, разбирает Центр."
    if chk is None:
        s += f" Проверка на истории для «{alt}» пока недоступна — Центр разбирает вручную."
    elif chk["helps"]:
        s += (f" Проверка на истории: «{alt}» на {chk['n']} сделках бота за 30 дней дал бы {_usd(chk['delta'])} "
              f"(лучше в {chk['better']}, хуже в {chk['worse']}). Предложение совету: тень с этим правилом на арене.")
    else:
        s += (f" Проверка на истории: «{alt}» на {chk['n']} сделках бота за 30 дней дал бы {_usd(chk['delta'])} "
              f"(лучше в {chk['better']}, хуже в {chk['worse']}) — в целом не помогает, это не системная ошибка "
              "правила; правило не трогаем, ищем другую причину.")
    return s


class Book:
    """Разборы одной книги в памяти движка: повторы → вызов Центра (не чаще раза в сутки на пару основа × причина)."""

    def __init__(self, tradedb_dir: Path, book: str):
        self.dir = Path(tradedb_dir)
        self.book = book
        self.rows = load(self.dir)[-3000:]
        self.called: dict = {}
        self.pending: list[dict] = []

    def add(self, out: dict, now: float) -> None:
        self.rows.append({k: (str(v) if v is not None else "") for k, v in zip(HEADER, row(out))})
        self.rows = self.rows[-3000:]
        if _f(out.get("pnl")) >= 0:
            return
        for rep in repeats(self.rows, self.book, now):
            k = (rep["base"], rep["cause"])
            if k[0] == (out.get("base") or out.get("bot")) and k[1] == out.get("cause") \
                    and now - self.called.get(k, -1e18) >= 86400:
                self.called[k] = now
                self.pending.append(rep)
                try:                      # 04.12: повтор ошибки → строка «не повторяй» в памятке мозга (wisdom)
                    from ..kb import wisdom
                    wisdom.learn(self.dir.parent, dict(rep, book=self.book), now)
                except Exception:  # noqa: BLE001
                    pass

    def take(self) -> list[dict]:
        p, self.pending = self.pending, []
        return p


# ---------- итог дня (совещание 22:00 NY, вечерний разбор) ----------
def day_text(rows: list[dict], since_iso: str, label: str = "", limit: int = 15) -> str:
    day = [r for r in rows if (r.get("close_utc") or "") >= since_iso]
    if not day:
        return ""
    neg = [r for r in day if _f(r.get("pnl")) < 0]
    lines = [f"🔍 Разбор каждой сделки{label}: закрыто {len(day)}, убыточных {len(neg)} "
             f"({_usd(sum(_f(r.get('pnl')) for r in neg))}). У каждой убыточной — причина, отдел и вид обрыва:"]
    for r in sorted(neg, key=lambda r: _f(r.get("pnl")))[:limit]:
        lines.append("  • " + line(r))
    if len(neg) > limit:
        lines.append(f"  … ещё {len(neg) - limit} (мелкие) — в базе разборов inquest.csv")
    ch = sum(1 for r in neg if r.get("chance") == "да")
    if neg:
        lines.append(f"  Шанс на плюс был у {ch} из {len(neg)} убыточных; можно было спасти "
                     f"{_usd(sum(_f(r.get('gain_usd')) for r in neg if r.get('cause') != 'размер'))}.")
    t = ledger_text(rows, since_iso, label)
    return "\n".join(lines) + ("\n" + t if t else "")


def write_day(tradedb_dir: Path, now: float, label: str = "") -> Path | None:
    """Сводка дня в <tradedb>/inquest/ГГГГ-ММ-ДД.md (уходит в отчёты GitHub → совещание 22:00 NY)."""
    try:
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        rows = load(tradedb_dir)
        txt = day_text(rows, day + "T00:00:00", label, limit=60)
        week = ledger_text(rows, _iso(int(now - 7 * 86400)), label + " за 7 дней")
        reps = repeats(rows, "арена" if "арена" in label else "основной", now)
        p = Path(tradedb_dir) / "inquest" / f"{day}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        body = f"# Разбор сделок {day}{label}\n\n{txt or 'Закрытых сделок нет.'}\n\n{week}\n"
        if reps:
            body += "\n## Повторы причин (7 дней)\n" + "\n".join(
                f"- {r['base']}: {CAUSES[r['cause']][2]} ×{r['n']}, {_usd(r['usd'])}" for r in reps) + "\n"
        p.write_text(body)
        return p
    except OSError as e:
        print(f"inquest day write failed: {e}", flush=True)
        return None


def save_proposal(tradedb_dir: Path, rep: dict, chk: dict | None, text: str, now: float) -> None:
    """Повтор причины и итог проверки на истории — в <tradedb>/inquest_proposals.csv (совет читает его вечером)."""
    try:
        p = Path(tradedb_dir) / "inquest_proposals.csv"
        new = not p.exists()
        with p.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(["time_utc", "base", "cause", "n", "usd", "gain", "hist_n", "hist_delta", "hist_better",
                            "hist_worse", "helps", "text"])
            w.writerow([_iso(int(now)), rep["base"], rep["cause"], rep["n"], rep["usd"], rep["gain"],
                        *((chk["n"], chk["delta"], chk["better"], chk["worse"], chk["helps"]) if chk else ("",) * 5),
                        text])
    except OSError as e:
        print(f"inquest proposal write failed: {e}", flush=True)


def proposals(tradedb_dir: Path, days: int = 7, now: float | None = None) -> list[dict]:
    since = _iso(int((now or time.time()) - days * 86400))
    try:
        with (Path(tradedb_dir) / "inquest_proposals.csv").open(newline="") as fh:
            return [r for r in csv.DictReader(fh) if r.get("time_utc", "") >= since]
    except OSError:
        return []


def status_text(main_dir: Path, arena_dir: Path | None, now: float | None = None) -> str:
    """/inquest: убыточные сделки за сутки по причинам, табель за 7 дней, повторы с проверкой на истории."""
    now = now or time.time()
    day = _iso(int(now - 86400))
    week = _iso(int(now - 7 * 86400))
    out = []
    for d, lab in ((main_dir, " (основной)"), (arena_dir, " (арена)")):
        if d is None:
            continue
        rows = load(d)
        t = day_text(rows, day, lab, limit=10 if "основной" in lab else 6)
        out.append(t or f"🔍 Разбор сделок{lab}: за сутки закрытых нет.")
        w = ledger_text(rows, week, lab + " за 7 дней")
        if w:
            out.append(w)
        for r in proposals(d, 7, now)[-4:]:
            out.append("  " + r["text"][:400])
    return "\n\n".join(out)


# 05.12 (Станислав: «если бот плохо отработал, не надо его ставить на паузу и наказывать — вопросы к тому, кто
# открывал сделку и кто впускал бота»): серия убытков сначала ищет виновный слой по разборам inquest.csv.
# Размер бота режется (правило 8, ×0,5 + тень) только когда обрыв в самой стратегии. Обрыв решения, исполнения,
# данных или связи — вопрос к этому слою (повторы → предложение Центру, repeats/proposals), «нет обрыва» — рынок
# не дал хода, это цена торговли. Нет разборов — как раньше (×0,5): незнание не ослабляет правило.
_CULPRIT_CACHE: dict = {}
SERIES_MIN_ROWS = 3


def cached_rows(tradedb_dir) -> list[dict]:
    """inquest.csv с кэшем по времени изменения: серия и цикл исправления читают его на каждой заявке."""
    try:
        p = Path(tradedb_dir) / "inquest.csv"
        mt = p.stat().st_mtime
    except (OSError, TypeError):
        return []
    c = _CULPRIT_CACHE.get(str(p))
    if not c or c[0] != mt:
        c = (mt, load(p.parent))
        _CULPRIT_CACHE[str(p)] = c
    return c[1]


def series_culprit(tradedb_dir, bot: str, n: int) -> dict | None:
    """Виновный слой последних n убыточных сделок бота: {"break", "dept", "share", "rows"} или None (мало разборов
    или нет большинства). Чтение кэшируется по времени изменения файла: вызов идёт на каждой заявке."""
    try:
        p = Path(tradedb_dir) / "inquest.csv"
        mt = p.stat().st_mtime
    except (OSError, TypeError):
        return None
    neg = [r for r in cached_rows(p.parent) if r.get("bot") == bot and _f(r.get("pnl")) < 0][-max(1, int(n)):]
    if len(neg) < SERIES_MIN_ROWS:
        return None
    cnt: dict = {}
    for r in neg:
        cnt[r.get("break") or ""] = cnt.get(r.get("break") or "", 0) + 1
    brk, k = max(cnt.items(), key=lambda kv: kv[1])
    if not brk or k * 2 <= len(neg):
        return None
    dept = next((r.get("dept") for r in reversed(neg) if r.get("break") == brk), "")
    return {"break": brk, "dept": dept, "share": k / len(neg), "rows": len(neg)}


def series_not_bot(c: dict | None) -> bool:
    """Серия — не вина стратегии бота: большинство обрывов в другом слое или рынок не дал хода."""
    return bool(c) and c["break"] != "стратегия" and os.getenv("SERIES_CULPRIT", "on").lower() not in ("off", "no", "0")
