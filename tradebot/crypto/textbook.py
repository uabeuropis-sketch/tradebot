"""Учебник трейдера (docs/TEXTBOOK_RU.md): мозг подтягивает нужные главы под каждую сделку (01.12, Станислав:
«загрузи в мозг всю базу знаний для трейдинга, чтобы он стал профессиональным трейдером»).

consult() смотрит на сделку глазами учебника и возвращает голоса глав для decide.py:
  [("учебник У-9 (режимы)", +1/0/−1, довод)]. Голос весит по правоте главы в прошлых спорах (как отдел).
Права — только урезать или отказать (через решение мозга), выходы не трогает. Данные — только закрытые часовые
свечи движка, без сети: решение мозга не должно ждать внешних сервисов.
Выключатель: TEXTBOOK_VOICE=off (глав нет в решении; текст учебника остаётся в размышлениях и обучении).
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path

DOC = Path(__file__).resolve().parents[2] / "docs" / "TEXTBOOK_RU.md"
DIRECTIONAL = ("trend", "pyramid", "breakout", "fastbo", "flush")
BREAKOUT = ("breakout", "fastbo")
MEAN_REV = ("grid", "ladder", "dca")
NEUTRAL = ("pairs", "hedge", "coin")
TITLES = {"У-1": "структура", "У-2": "пробой", "У-6": "относительная сила", "У-7": "сессии", "У-9": "режимы",
          "У-10": "волатильность", "У-11": "добор", "У-15": "дисциплина", "У-5": "деривативы", "У-14": "риск и ожидание",
          "У-17": "типовые ошибки", "У-19": "горизонт месяцев"}
MONTH_H = 720                                               # У-19: месяц часовых свечей
MONTH_TREND = float(os.getenv("TEXTBOOK_MONTH_TREND", "0.10"))   # BTC за 30 дней ±10% и больше — месячный тренд
RANGE_DAYS = int(os.getenv("TEXTBOOK_RANGE_DAYS", "5"))          # коридор BTC столько дней — долгий боковик
RANGE_WIDTH = float(os.getenv("TEXTBOOK_RANGE_WIDTH", "0.08"))   # ширина коридора от середины не больше 8%
CROWD_HI = float(os.getenv("TEXTBOOK_FUND_HI", "0.30"))    # У-5: +30% годовых — толпа в лонгах с плечом
CROWD_LO = float(os.getenv("TEXTBOOK_FUND_LO", "0.10"))    # −10% годовых — толпа в шортах
SAME_SIDE_MAX = int(os.getenv("TEXTBOOK_SAME_SIDE", "4"))  # У-17: столько позиций бота в одну сторону — уже одна ставка
_CACHE: dict = {}


def _on() -> bool:
    return os.getenv("TEXTBOOK_VOICE", "on").lower() not in ("off", "no", "0", "false")


def chapters() -> dict[str, tuple[str, str]]:
    """{«У-9»: (заголовок, текст главы)} из docs/TEXTBOOK_RU.md (кэш по времени изменения файла)."""
    try:
        m = DOC.stat().st_mtime
    except OSError:
        return {}
    if _CACHE.get("m") != m:
        out = {}
        for blk in re.split(r"\n## ", DOC.read_text(encoding="utf-8"))[1:]:
            head, _, body = blk.partition("\n")
            mm = re.match(r"(У-\d+)\s+(.*)", head.strip())
            if mm:
                out[mm.group(1)] = (mm.group(2).strip(), body.split("\n---")[0].strip())
        _CACHE.update(m=m, ch=out)
    return _CACHE["ch"]


def brief(limit: int = 12000) -> str:
    """Учебник целиком (с потолком) — для размышлений мозга, отдела обучения и ИИ-помощника."""
    ch = chapters()
    t = "Учебник трейдера Mercury (docs/TEXTBOOK_RU.md):\n" + "\n".join(
        k + " " + v[0] + ": " + re.sub(r"\s+", " ", v[1]) for k, v in ch.items())
    return t if len(t) <= limit else t[:limit] + "…"


def _family(e, bot: str) -> str:
    base = (getattr(e, "desk_base", {}).get(bot) or getattr(e, "bot_base", {}).get(bot, bot)).split("·")[0]
    p = base.split("_")
    return p[1] if p[0] in ("orig", "v1") and len(p) > 1 else p[0]


def _atr(bars) -> float:
    if len(bars) < 2:
        return 0.0
    tr = [max(b.high - b.low, abs(b.high - a.close), abs(b.low - a.close)) for a, b in zip(bars[:-1], bars[1:])]
    return sum(tr) / len(tr)


def _structure(bars) -> int:
    """+1 — за сутки максимум и минимум выше, чем за прошлые сутки; −1 — оба ниже; 0 — нет структуры."""
    if len(bars) < 48:
        return 0
    a, b = bars[-48:-24], bars[-24:]
    hh, hl = max(x.high for x in b) > max(x.high for x in a), min(x.low for x in b) > min(x.low for x in a)
    lh, ll = max(x.high for x in b) < max(x.high for x in a), min(x.low for x in b) < min(x.low for x in a)
    return 1 if hh and hl else (-1 if lh and ll else 0)


def _ret(bars, n: int) -> float | None:
    return bars[-1].close / bars[-1 - n].close - 1 if len(bars) > n and bars[-1 - n].close else None


def horizon(e, sign: int, directional: bool, mean_rev: bool) -> list[tuple[str, int, str]]:
    """У-19: голос длинного горизонта по BTC (ведущая монета). Месячный тренд ±10%: направленный вход по нему — «за»,
    против — «против» (в медвежий месяц лонги только короткие и меньше). Долгий коридор (RANGE_DAYS дней в ±8%):
    сетка/лесенка — «за», весь депозит должен работать от краёв коридора. Пусто — истории мало или сигнала нет."""
    btc = list((getattr(e, "hist", None) or {}).get("BTC") or [])
    out = []
    m = _ret(btc, MONTH_H)
    if directional and m is not None and abs(m) >= MONTH_TREND:
        mt = 1 if m > 0 else -1
        out.append(("У-19", 1 if mt == sign else -1,
                    f"BTC за 30 дней {m:+.0%} — {'бычий' if mt > 0 else 'медвежий'} месяц: "
                    + ("вход по месячному тренду" if mt == sign else "вход против месячного тренда — короче и меньше")))
    n = RANGE_DAYS * 24
    if mean_rev and len(btc) > n:
        w = btc[-n:]
        hi, lo = max(b.high for b in w), min(b.low for b in w)
        mid = (hi + lo) / 2
        if mid > 0 and (hi - lo) / 2 / mid <= RANGE_WIDTH:
            out.append(("У-19", 1, f"BTC {RANGE_DAYS} дней в коридоре {lo:,.0f}–{hi:,.0f}: долгий боковик — сетка и "
                                   "лесенка от краёв, депозит должен работать"))
    return out


def consult(e, bot: str, coin: str, q: float, price: float) -> list[tuple[str, int, str]]:
    """Голоса глав учебника по этой заявке (только применимые главы)."""
    if not _on() or not q:
        return []
    fam = _family(e, bot)
    if fam.startswith(NEUTRAL):
        return []
    sign = 1 if q > 0 else -1
    word = "лонг" if q > 0 else "шорт"
    bars = list((getattr(e, "hist", None) or {}).get(coin) or [])
    out: list[tuple[str, int, str]] = []

    def add(cid: str, v: int, why: str) -> None:
        out.append((f"учебник {cid} ({TITLES[cid]})", v, why))

    directional = fam.startswith(DIRECTIONAL)
    mean_rev = fam.startswith(MEAN_REV)
    # У-1 структура рынка
    st = _structure(bars)
    if directional and st:
        add("У-1", 1 if st == sign else -1,
            f"за сутки {'максимумы и минимумы выше' if st > 0 else 'максимумы и минимумы ниже'} прошлых — {word} "
            + ("по структуре" if st == sign else "против структуры"))
    # У-2 и У-10 волатильность: сутки против недели
    ratio = None
    if len(bars) >= 170:
        a24, a168 = _atr(bars[-25:]), _atr(bars[-169:])
        ratio = a24 / a168 if a168 > 0 else None
    if ratio is not None and fam.startswith(BREAKOUT):
        if ratio < 0.8:
            add("У-2", 1, f"пробой после сжатия: суточный диапазон {ratio:.2f} от недельного — такие пробои надёжнее")
        elif ratio > 1.5:
            add("У-2", -1, f"пробой в раздутой волатильности ({ratio:.1f}× недельной) — чаще ложный")
    if ratio is not None and ratio >= 1.8:
        if mean_rev:
            add("У-10", -1, f"шторм: волатильность {ratio:.1f}× недельной — шаг сетки/лесенки ломается, размер вдвое")
        else:
            add("У-10", 0, f"осторожно: волатильность {ratio:.1f}× недельной — стопы ловят шум")
    # У-6 относительная сила против BTC за 7 дней
    if coin != "BTC":
        btc = list((getattr(e, "hist", None) or {}).get("BTC") or [])
        rc, rb = _ret(bars, 168), _ret(btc, 168)
        if rc is not None and rb is not None:
            d = rc - rb
            if d * sign > 0.02:
                add("У-6", 1, f"{coin} {'сильнее' if d > 0 else 'слабее'} BTC за 7 дней на {d:+.1%} — {word} по потоку денег")
            elif d * sign < -0.02:
                add("У-6", -1, f"{coin} {'сильнее' if d > 0 else 'слабее'} BTC за 7 дней на {d:+.1%} — {word} против "
                               "потока денег")
    # У-7 сессии: пробой в тонкий рынок
    now = datetime.fromtimestamp(float(getattr(e, "now", 0) or 0), timezone.utc)
    if fam.startswith(BREAKOUT) and (now.weekday() >= 5 or now.hour >= 21):
        add("У-7", -1, ("выходные" if now.weekday() >= 5 else "поздний вечер UTC")
            + " — ликвидность тонкая, пробои чаще ложные")
    # У-9 режим рынка и плейбук
    desk = getattr(e, "desk", None)
    reg = getattr(desk, "state", None) if desk is not None and getattr(e, "v2", False) else None
    if reg is None:
        from . import codex
        reg = codex.side_of(bars)
    reg_word = {1: "рост", -1: "падение", 0: "боковик"}.get(reg, "?")
    if fam.startswith(("trend", "pyramid")):
        add("У-9", 1 if reg == sign else -1, f"режим «{reg_word}»: " + ("плейбук тренда — по стороне режима"
                                                                       if reg == sign else "трендовому боту здесь не место"))
    elif fam.startswith(BREAKOUT) and reg:
        add("У-9", 1 if reg == sign else -1, f"режим «{reg_word}»: пробой " + ("по стороне режима" if reg == sign
                                                                               else "против режима"))
    elif mean_rev and reg == 0:
        add("У-9", 1, "режим «боковик»: плейбук боковика — сетка и возврат к среднему")
    # У-19 длинный горизонт (Станислав 02.12 21:30: «закладывай знание на месяцы и годы вперёд»): месяц BTC и долгий коридор
    for cid, v, why in horizon(e, sign, directional, mean_rev):
        add(cid, v, why)
    # У-11 добор
    sl = e.account.sleeves.get(bot) if hasattr(e, "account") else None
    pos = sl.pos(coin) if sl is not None else None
    if pos is not None and pos.qty * q > 0 and directional and pos.avg:
        pnl = (price - pos.avg) / pos.avg * sign
        add("У-11", 1 if pnl > 0 else -1, (f"добор к прибыльной позиции ({pnl:+.1%}) — так доливают профессионалы"
                                           if pnl > 0 else f"добор к убыточной позиции ({pnl:+.1%}) — убыток не доливают"))
    # У-5 деривативы: фандинг (Hyperliquid, раз в час, только в живом цикле; на истории глава молчит)
    try:
        from . import crowd
        f = (crowd._snap.get(coin) or {}).get("funding_ann")
    except Exception:  # noqa: BLE001 — нет данных: глава молчит
        f = None
    if f is not None:
        f = float(f)
        if (sign > 0 and f >= CROWD_HI) or (sign < 0 and f <= -CROWD_LO):
            add("У-5", -1, f"фандинг {coin} {f:+.0%} годовых — толпа уже в {word}ах с плечом, вход за толпой")
        elif (sign > 0 and f <= -CROWD_LO) or (sign < 0 and f >= CROWD_HI):
            add("У-5", 1, f"фандинг {coin} {f:+.0%} годовых — толпа на другой стороне, её выбивание толкает цену к нам")
    # У-14 ожидание, а не доля плюсов: много плюсовых сделок, а итог бота в минусе — редкий убыток съедает тейки
    if sl is not None:
        n_tr = int(getattr(sl, "wins", 0) or 0) + int(getattr(sl, "losses", 0) or 0)
        net = float(getattr(sl, "realized", 0) or 0) - float(getattr(sl, "fees", 0) or 0)
        if n_tr >= 20 and net < 0 and getattr(sl, "wins", 0) / n_tr >= 0.6:
            add("У-14", -1, f"у бота {sl.wins} плюсов из {n_tr}, но итог {net:+,.0f}$ — средний убыток съедает тейки, "
                            "размер меньше, пока ожидание не станет плюсовым")
    # У-17 типовая ошибка: много позиций по связанным монетам в одну сторону — это одна большая ставка
    if sl is not None and coin != "BTC":
        same = sum(1 for c, p in getattr(sl, "positions", {}).items()
                   if c != coin and getattr(p, "qty", 0) * sign > 0)
        if same >= SAME_SIDE_MAX:
            add("У-17", -1, f"у бота уже {same} позиций в {word} по связанным монетам — ещё одна только увеличит ту же ставку")
    # У-15 дисциплина после серии убытков
    lr = (getattr(e, "loss_run", None) or {}).get(bot, 0)
    if lr >= 2:
        add("У-15", -1, f"{lr} убытка подряд — после серии входят меньшим размером, не отыгрываются")
    return out
