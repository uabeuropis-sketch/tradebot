"""База трейдера для мозга (03.12.2026, этап 1): полки ситуаций, стратегии, игроки, риск, ловушки, справочник.

Главная ось — ситуация на рынке (Станислав 03.12): мозг сначала узнаёт ситуацию по данным модели (detect), берёт
её полку (brief) и видит оглавление всех полок (toc), потом думает сам. Как у профессионалов: полка даёт контекст,
капитал делится на несколько стратегий с весами по ситуации, а не одним переключателем.

Скорость: всё — данные Python в памяти, индекс строится один раз при импорте; поиск полки по id/метке < 1 мс,
файлы в торговом цикле не читаются. detect() считает признаки по уже загруженным свечам движка (e.hist) и кэшу
derivs без сетевых вызовов; результат кэшируется на час.

Это знания и подсказки. Правила ботов меняются только через docs/STRATEGY_PROCESS_RU.md (этап 2 — учить применять).
"""
from __future__ import annotations

import math
import re
import time

from .players import GROUPS as PLAYER_GROUPS, PLAYERS
from .reference import GLOSSARY, INDICATORS, SOURCES, STOCKS, TRENDS
from .rules import RISK, STYLES, TRAPS
from .shelves import GROUPS as SHELF_GROUPS, SHELVES
from .strategies import CATEGORIES, STRATEGIES
from .ours import OURS, SHELF_LINKS as _OUR_LINKS

if not any(s["cat"] == "ours" for s in STRATEGIES):    # наши стратегии (04.12) — в общий список один раз
    STRATEGIES.extend(OURS)

VERSION = "2026-12-04"
REGIMES = {"up": "рост", "down": "падение", "range": "боковик", "quiet": "тихий рынок", "high_vol": "высокая волатильность",
           "events": "события", "euphoria": "эйфория", "capitulation": "капитуляция", "illiquid": "тонкий рынок",
           "squeeze": "сжатие", "regime_shift": "смена режима", "weekend": "выходные"}
OUR = ["HFT и колокация (миллисекунды) — знать, но не соревноваться", "арбитраж между биржами и треугольный — знать",
       "MEV в блокчейне — знать", "наша скорость — секунды: стратегии на часах и днях"]

# ------------------------------------------------------------------ индекс
SHELF = {h["id"]: h for h in SHELVES}
STRAT = {s["id"]: s for s in STRATEGIES}
PLAYER = {p["id"]: p for p in PLAYERS}
for _p in PLAYERS:                       # ссылки игроков: стратегии отдельно, полки отдельно
    _p["shelves"] = [x for x in _p["strategies"] if x in SHELF]
    _p["strategies"] = [x for x in _p["strategies"] if x in STRAT]
for _sid, _hs in _OUR_LINKS.items():       # наши стратегии видны в полках своих ситуаций
    for _hid in _hs:
        _st = next(h for h in SHELVES if h["id"] == _hid)["strategies"]
        if _sid not in _st:
            _st.append(_sid)
STRAT_SHELVES: dict[str, list[str]] = {}
for _h in SHELVES:
    for _s in _h["strategies"]:
        STRAT_SHELVES.setdefault(_s, []).append(_h["id"])
STRAT_PLAYERS: dict[str, list[str]] = {}
for _p in PLAYERS:
    for _s in _p["strategies"]:
        STRAT_PLAYERS.setdefault(_s, []).append(_p["id"])
from . import sense  # noqa: E402 — органы чувств для полок без цифрового признака до 04.12
for _h in SHELVES:
    if not _h["detect"] and _h["id"] in sense.SHELF_KEY:
        _h["detect"] = _h["id"]
DETECT = {h["detect"]: h["id"] for h in SHELVES if h["detect"]}

_WORD = re.compile(r"[a-zа-яё0-9_]+", re.I)


def _words(t: str) -> set[str]:
    return {w[:6] for w in _WORD.findall(t.lower()) if len(w) > 2}   # грубая основа слова: первые 6 букв


def _doc_words(kind: str, d: dict) -> set[str]:
    if kind == "shelf":
        t = " ".join([d["id"], d["name"], d["signs"], " ".join(d["tags"]), " ".join(d["players"]), " ".join(d["rules"]),
                      " ".join(d["hacks"]), " ".join(d["traps"]), d["example"]])
    elif kind == "strat":
        t = " ".join(str(d[k]) for k in ("id", "name", "entry", "exit", "off", "traps", "who"))
    else:
        t = " ".join(str(d.get(k, "")) for k in ("id", "name", "what", "learn", "avoid"))
    return _words(t)


INDEX: dict[str, set[tuple[str, str]]] = {}
for _k, _src in (("shelf", SHELVES), ("strat", STRATEGIES), ("player", PLAYERS)):
    for _d in _src:
        for _w in _doc_words(_k, _d):
            INDEX.setdefault(_w, set()).add((_k, _d["id"]))
TAGS: dict[str, list[str]] = {}
for _h in SHELVES:
    for _t in _h["tags"]:
        TAGS.setdefault(_t, []).append(_h["id"])


def shelf(sid: str) -> dict | None:
    return SHELF.get(sid)


def by_tag(tag: str) -> list[str]:
    return TAGS.get(tag.lower(), [])


def search(q: str, n: int = 8) -> list[tuple[str, str, int]]:
    """Поиск по всей базе: [(вид, id, балл)]. Точный id полки/стратегии/игрока — первым."""
    q = q.strip().lower()
    out: dict[tuple[str, str], int] = {}
    for kind, table in (("shelf", SHELF), ("strat", STRAT), ("player", PLAYER)):
        if q in table:
            out[(kind, q)] = 100
    for w in _words(q):
        for hit in INDEX.get(w, ()):
            out[hit] = out.get(hit, 0) + (3 if hit[0] == "shelf" else 2 if hit[0] == "strat" else 1)
    for t in q.split():
        for sid in TAGS.get(t, ()):
            out[("shelf", sid)] = out.get(("shelf", sid), 0) + 4
    return [(k, i, s) for (k, i), s in sorted(out.items(), key=lambda x: -x[1])[:n]]


# ------------------------------------------------------------------ тексты для мозга
def _cut(text: str, limit: int) -> str:
    b = text.encode("utf-8")
    if len(b) <= limit:
        return text
    return b[:limit - 4].decode("utf-8", "ignore").rstrip() + " …"


def proof_mark(sid: str, shelf_id: str = "") -> str:
    """Отметка проверки на истории для мозга: ✓ проверено, ◐ работает в ситуации (или внутри этой полки),
    ? гипотеза, ✗ не подтвердилось."""
    from .decide import proof
    pr = proof(sid)
    v = pr["verdict"]
    if shelf_id and v != "проверено" and shelf_id in (pr.get("in_shelf") or {}):
        return "◐"
    return "✓" if v == "проверено" else "◐" if v.startswith("работает") else "?" if v in ("гипотеза", "мало сделок") \
        else "≈" if v == "слабо" else "✗"


def strat_line(sid: str) -> str:
    s = STRAT.get(sid)
    if not s:
        return sid
    return f"{s['name']} [{sid}, {s['status']}, агр {s['aggr']}]"


def brief(sid: str, limit: int = 3000) -> str:
    """Полка ситуации для мозга, не больше limit байт: признаки → как работают игроки → стратегии → правила →
    лайфхаки → ловушки → пример → что выключать → соседи."""
    h = SHELF.get(sid)
    if not h:
        return ""
    from .decide import shelf_proof
    try:
        from .proven import SHELVES as _PH
    except ImportError:
        _PH = {}
    pv = _PH.get(sid) or {}
    parts = [f"ПОЛКА «{h['name']}» [{sid}, {SHELF_GROUPS[h['group']]}]",
             f"Проверка на истории 2020–2026: {shelf_proof(sid)}" + (f" ({pv['line']})" if pv.get("line") else "")
             + (" — ожидание полки историей НЕ подтверждено, опирайся на неё как на гипотезу"
                if shelf_proof(sid) == "не подтверждается" else ""),
             "Признаки: " + h["signs"],
             "Игроки: " + "; ".join(h["players"][:4]),
             "Стратегии (✓ проверено, ◐ в своей ситуации, ? гипотеза, ✗ история против): "
             + ", ".join(f"{proof_mark(s, sid)}{STRAT[s]['name']}{'·наша' if STRAT[s]['cat'] == 'ours' else ''} [{s}]" for s in h["strategies"][:8]),
             "Правила: " + " | ".join(h["rules"][:4]),
             "Лайфхаки: " + " | ".join(h["hacks"][:3]),
             "Ловушки: " + " | ".join(h["traps"][:3]),
             "Пример: " + h["example"],
             "Выключать: " + h["off"],
             "Похожие: " + " ".join(h["near"])]
    return _cut("\n".join(parts), limit)


def toc(limit: int = 4000) -> str:
    """Оглавление всех полок по группам (id), мозг видит его всегда."""
    lines = [f"ОГЛАВЛЕНИЕ БАЗЫ ТРЕЙДЕРА ({len(SHELVES)} полок, {len(STRATEGIES)} стратегий, {len(PLAYERS)} игроков):"]
    for g, name in SHELF_GROUPS.items():
        ids = [h["id"] for h in SHELVES if h["group"] == g]
        lines.append(f"{name}: " + " ".join(ids))
    return _cut("\n".join(lines), limit)


def strategy_card(sid: str) -> str:
    s = STRAT.get(sid)
    if not s:
        return ""
    from .decide import proof
    _pr = proof(sid)
    return (f"СТРАТЕГИЯ «{s['name']}» [{sid}] — {CATEGORIES[s['cat']]}, агрессивность {s['aggr']}/5, {s['horizon']}, "
            f"у нас: {s['status']}\nРежимы: {', '.join(REGIMES.get(x, x) for x in sorted(s['sits']))}\n"
            f"Вход: {s['entry']}\nВыход: {s['exit']}\nСтоп: {s['stop']}\nРазмер: {s['size']}\nВыключать: {s['off']}\n"
            f"Ловушки: {s['traps']}\nКто: {s['who']}\nИсточник: {s['src']}\n"
            f"Полки: {' '.join(STRAT_SHELVES.get(sid, [])) or '—'}\n"
            f"Проверка на истории: {_pr['verdict']} — {_pr['line']}")


def player_card(pid: str) -> str:
    p = PLAYER.get(pid)
    if not p:
        return ""
    t = (f"ИГРОК «{p['name']}» [{pid}, {PLAYER_GROUPS[p['group']]}], горизонт {p['horizon']}, агрессивность {p['aggr']}/5\n"
         f"Как торгует: {p['what']}\nЧему учиться: {p['learn']}\nЧто не копировать: {p['avoid']}\n"
         f"Стратегии: {' '.join(p['strategies']) or '—'}")
    if p.get("life"):
        t += f"\nЖивёт: {p['life']}; просадка: {p['dd']}; вердикт: {p['verdict']}"
    return t


# ------------------------------------------------------------------ распознаватель ситуаций
def _ema(xs: list[float], n: int) -> float:
    k = 2 / (n + 1)
    e = xs[0]
    for x in xs[1:]:
        e = x + (e - x) * (1 - k)
    return e


def _rsi2(cl: list[float]) -> float:
    g = l_ = 0.0
    for a, b in zip(cl[-30:-1], cl[-29:]):
        d = b - a
        g = g * 0.5 + max(d, 0) * 0.5
        l_ = l_ * 0.5 + max(-d, 0) * 0.5
    return 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)


def _rng(bars) -> float:
    return sum((b.high - b.low) / b.close for b in bars) / max(len(bars), 1)


def _ret(cl: list[float], n: int) -> float:
    return cl[-1] / cl[-1 - n] - 1 if len(cl) > n else 0.0


HOLIDAYS = {"01-01", "07-04", "12-24", "12-25", "12-26", "12-31"}


def features(e) -> dict:
    """Признаки ситуации из данных модели. Без сетевых вызовов: свечи движка, отдел режима, кэш derivs, календарь."""
    f: dict = {}
    hist = getattr(e, "hist", {}) or {}
    h = hist.get("BTC") or []
    now = getattr(e, "now", 0) or (h[-1].t if h else time.time())
    tm = time.gmtime(now)
    f.update(hour=tm.tm_hour, wday=tm.tm_wday, md=time.strftime("%m-%d", tm))
    last_fri = tm.tm_wday == 4 and tm.tm_mday + 7 > _days_in_month(tm.tm_year, tm.tm_mon)
    f["opex"] = bool(last_fri and 5 <= tm.tm_hour <= 10)
    if len(h) >= 250:
        cl = [b.close for b in h[-800:]]
        px = cl[-1]
        f.update(px=px, ema72=_ema(cl[-400:], 72), ema240=_ema(cl, 240), ret6=_ret(cl, 6), ret24=_ret(cl, 24),
                 ret48=_ret(cl, 48), ret72=_ret(cl, 72), ret168=_ret(cl, 168), ret720=_ret(cl, min(720, len(cl) - 1)),
                 rsi2=_rsi2(cl))
        a24, a240, a6 = _rng(h[-24:]), _rng(h[-240:]), _rng(h[-6:])
        f.update(atr24=a24, atr_ratio=a24 / a240 if a240 else 1.0, atr6_24=a6 / a24 if a24 else 1.0)
        hi72, lo72 = max(b.high for b in h[-72:]), min(b.low for b in h[-72:])
        f["width72"] = (hi72 - lo72) / px
        f["width24"] = (max(b.high for b in h[-24:]) - min(b.low for b in h[-24:])) / px
        prev_hi = max(b.high for b in h[-78:-6])
        f["bo_real"] = px > prev_hi and min(b.close for b in h[-2:]) > prev_hi
        f["bo_fake"] = max(b.high for b in h[-6:]) > prev_hi * 1.003 and px < prev_hi
        f["wick"] = max(((min(b.open, b.close) - b.low) / b.close for b in h[-24:]), default=0)
        ch = [cl[-1 - 6 * i] / cl[-7 - 6 * i] - 1 for i in range(8)]
        f["flips"] = sum(1 for a, b in zip(ch, ch[1:]) if a * b < 0)
        f["max_drop1h"] = min((b.close / b.open - 1 for b in h[-6:]), default=0)
        rel, rel24, corr = [], {}, []
        r_btc = [cl[i] / cl[i - 1] - 1 for i in range(len(cl) - 48, len(cl))]
        for c, hh in hist.items():
            if c == "BTC" or len(hh) < 200 or "_" in c:
                continue
            cc = [b.close for b in hh[-200:]]
            rel.append(_ret(cc, 168) - f["ret168"])
            rel24[c] = _ret(cc, 24) - f["ret24"]
            r = [cc[i] / cc[i - 1] - 1 for i in range(len(cc) - 48, len(cc))]
            corr.append(_corr(r_btc, r))
        if rel:
            f["alts_rel168"] = sum(rel) / len(rel)
            f["corr"] = sum(corr) / len(corr)
            f["decoupled"] = sorted(c for c, v in rel24.items() if abs(v) > 0.15)
    d = None
    try:
        from ..crypto import regime_book
        d = regime_book.desk_of(e)
    except Exception:  # noqa: BLE001
        pass
    if d is not None and getattr(d, "t", None):
        f.update(state=d.state, cand=d.cand, breadth=d.breadth, shock=bool(d.shock_until and d.shock_until > now))
    try:
        from ..crypto import derivs
        hl = (derivs._cache.get("hl") or (0, None))[1] or {}
        if "BTC" in hl:
            f["funding_ann"] = hl["BTC"]["funding_ann"]
        fng = (derivs._cache.get("fng") or (0, None))[1] or {}
        if fng.get("value") is not None:
            f["fng"] = float(fng["value"])
    except Exception:  # noqa: BLE001
        pass
    try:
        from ..crypto import events
        w = events.window(now)
        if w:
            f["event"] = w.get("name") or w.get("title") or "событие"
    except Exception:  # noqa: BLE001
        pass
    if sense.enabled():
        try:
            sense.features(e, f, now)
        except Exception:  # noqa: BLE001 — база знаний не должна ронять торговлю
            pass
    return f


def _days_in_month(y: int, m: int) -> int:
    return [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]


def _corr(a: list[float], b: list[float]) -> float:
    n = min(len(a), len(b))
    if n < 3:
        return 0.0
    a, b = a[-n:], b[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((x - mb) ** 2 for x in b)
    if not va or not vb:
        return 0.0
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def _g(f: dict, k: str, d=0.0):
    v = f.get(k)
    return d if v is None else v


# Правила распознавания: ключ detect → (балл 0..1, причина) по признакам. Порог узнавания — 0,5.
def _rules(f: dict) -> dict[str, tuple[float, str]]:
    r: dict[str, tuple[float, str]] = {}
    px, e72, e240 = f.get("px"), f.get("ema72"), f.get("ema240")
    st, br = f.get("state"), _g(f, "breadth", 0.5)
    r7, r24, r48 = _g(f, "ret168"), _g(f, "ret24"), _g(f, "ret48")
    ar = _g(f, "atr_ratio", 1.0)
    if px:
        if px > e72 > e240 and r7 > 0.08:
            r["up_strong"] = (0.6 + 0.4 * (br > 0.7), f"BTC выше EMA 72/240, неделя {r7:+.0%}, ширина {br:.0%}")
        if px > e240 and 0 < r7 <= 0.08 and ar < 1:
            r["up_slow"] = (0.6, f"BTC выше EMA 240, неделя {r7:+.1%}, волатильность ниже средней")
        if (st == 1 or px > e240) and r24 < -0.03 and _g(f, "rsi2", 50) < 15:
            r["pullback_in_up"] = (0.7, f"рост, но сутки {r24:+.1%}, RSI(2) {_g(f, 'rsi2'):.0f}")
        if px < e72 < e240 and r7 < -0.08:
            r["down_strong"] = (0.6 + 0.4 * (br < 0.3), f"BTC ниже EMA 72/240, неделя {r7:+.0%}")
        if px < e240 and -0.08 <= r7 < 0 and ar < 1:
            r["down_slow"] = (0.6, f"BTC ниже EMA 240, неделя {r7:+.1%}, сползание на тихой волатильности")
        if (st == -1 or px < e240) and r48 > 0.05:
            r["bear_rally"] = (0.7, f"падение, но 48 ч {r48:+.1%}")
        if px > e240 and r7 > 0.15 and r48 < 0:
            r["exhaustion"] = (0.6, f"неделя {r7:+.0%}, а 48 ч {r48:+.1%} — выдох")
    if px and (st == 0 or (st is None and abs(r7) < 0.05)):
        w72 = _g(f, "width72", 1)
        if w72 < 0.04:
            r["range_tight"] = (0.7, f"боковик, диапазон 72 ч {w72:.1%}")
        if w72 > 0.08:
            r["range_wide"] = (0.6, f"боковик, диапазон 72 ч {w72:.1%}")
        if _g(f, "ret720") > 0.15:
            r["range_after_rally"] = (0.6, f"боковик после роста {_g(f, 'ret720'):+.0%} за месяц")
        if _g(f, "ret720") < -0.15:
            r["range_after_drop"] = (0.6, f"боковик после падения {_g(f, 'ret720'):+.0%} за месяц")
        if ar > 1.4 and abs(_g(f, "ret72")) < 0.03:
            r["high_vol_range"] = (0.6, f"волатильность ×{ar:.1f} без направления")
    if f.get("flips", 0) >= 5 and abs(r48) < 0.02:
        r["chop"] = (0.6, f"{f['flips']} смен направления за 48 ч")
    if "atr_ratio" in f:
        if ar < 0.6:
            r["quiet"] = (0.6, f"волатильность ×{ar:.2f} к средней")
        if ar < 0.5 and _g(f, "width24", 1) < 0.015:
            r["squeeze"] = (0.7, f"сжатие: сутки {_g(f, 'width24'):.1%}")
        if ar > 1.8:
            r["vol_expansion"] = (0.7, f"волатильность ×{ar:.1f}")
        if ar > 1.3 and _g(f, "atr6_24", 1) < 0.5:
            r["vol_crush"] = (0.6, "волатильность гаснет после всплеска")
    if f.get("bo_real"):
        r["breakout_real"] = (0.6, "BTC закрылся выше максимума 72 ч две свечи подряд")
    if f.get("bo_fake"):
        r["breakout_fake"] = (0.7, "пробой максимума 72 ч не удержан")
    if _g(f, "wick") > max(0.04, 5 * _g(f, "atr24", 0.01)):
        r["flash_crash"] = (0.7, f"прокол вниз {_g(f, 'wick'):.1%} за сутки")
    if _g(f, "ret6") < -0.06 or _g(f, "max_drop1h") < -0.03 or f.get("shock"):
        r["liq_cascade_long"] = (0.7, f"6 ч {_g(f, 'ret6'):+.1%}" + (", шок по отделу режима" if f.get("shock") else ""))
    fa = f.get("funding_ann")
    if _g(f, "ret6") > 0.06 and (fa is not None and fa < 0 or st == -1):
        r["short_squeeze"] = (0.7, f"6 ч {_g(f, 'ret6'):+.1%} против шортов")
    if fa is not None:
        if fa > 0.30:
            r["funding_high"] = (0.6 + 0.3 * (fa > 0.6), f"фандинг BTC {fa:.0%} годовых")
        if fa < -0.05 and r7 < 0:
            r["funding_neg"] = (0.6, f"фандинг BTC {fa:.0%} в падении")
    if r7 > 0.20 or _g(f, "fng", 50) > 80:
        r["euphoria"] = (0.6, f"неделя {r7:+.0%}, страх/жадность {_g(f, 'fng', 0):.0f}")
    if (_g(f, "ret72") < -0.12 and _g(f, "rsi2", 50) < 5) or _g(f, "fng", 50) < 15:
        r["capitulation"] = (0.6, f"3 дня {_g(f, 'ret72'):+.0%}, страх {_g(f, 'fng', 50):.0f}")
    if st == 1 and f.get("cand") == -1:
        r["turn_down"] = (0.7, "отдел режима: рост, кандидат — падение")
    elif px and st == 1 and px < e72 and r24 < -0.03:
        r["turn_down"] = (0.55, "рост по отделу, но BTC под EMA 72 и сутки в минусе")
    if st == -1 and f.get("cand") == 1:
        r["turn_up"] = (0.7, "отдел режима: падение, кандидат — рост")
    if "alts_rel168" in f:
        if f["alts_rel168"] < -0.05:
            r["btc_dom_up"] = (0.6, f"альты к BTC за неделю {f['alts_rel168']:+.1%}")
        if f["alts_rel168"] > 0.08 and br > 0.6:
            r["alt_season"] = (0.7, f"альты сильнее BTC на {f['alts_rel168']:+.1%} за неделю")
        if _g(f, "corr") > 0.85 and abs(r24) > 0.03:
            r["corr_one"] = (0.6, f"связь альтов с BTC {_g(f, 'corr'):.2f}")
        if f.get("decoupled"):
            r["decoupled"] = (0.6, "отвязались от BTC: " + ", ".join(f["decoupled"][:5]))
    hr, wd = f.get("hour", 12), f.get("wday", 2)
    if wd >= 5:
        r["weekend"] = (0.6, "выходные")
    if 3 <= hr <= 6:
        r["night"] = (0.5, "ночь США")
    if 0 <= hr <= 7:
        r["asia"] = (0.5, "азиатская сессия")
    if wd < 5 and 14 <= hr <= 15:
        r["us_open"] = (0.6, "открытие США")
    if f.get("md") in HOLIDAYS:
        r["holiday"] = (0.6, "праздник США/Европы")
    if f.get("opex"):
        r["options_expiry"] = (0.6, "последняя пятница месяца — экспирация Deribit 08:00 UTC")
    if f.get("event"):
        r["events"] = (0.7, f"окно события: {f['event']}")
        if abs(_g(f, "ret6")) > 3 * _g(f, "atr24", 1):
            r["news_whipsaw"] = (0.6, "резкое движение в окне события")
    if _g(f, "depth_ratio", 1) < 0.5:
        r["mm_retreat"] = (0.6, "глубина стакана вдвое ниже обычной")
    if sense.enabled():
        for k, v in sense.rules(f).items():
            if v[0] > r.get(k, (0, ""))[0]:
                r[k] = v
    return r


TIME_KEYS = {"weekend", "night", "asia", "us_open", "holiday", "options_expiry"}
# фон, а не рынок: сами по себе не говорят, что делать (полка «не знаю» остаётся)
BACKGROUND = TIME_KEYS | {"halving_cycle", "stocks_earnings", "stocks_bull", "illiquid_alt"}
_DET_CACHE: dict = {}


def detect_features(f: dict, n: int = 6) -> list[dict]:
    """Действующие полки по признакам: [{id, score, why}] по убыванию балла; если ничего, кроме времени суток,
    не узнано — полка «не знаю, что делать» (no_shelf): нейтральная часть работает, направленные ставки ×0,5."""
    hits = [{"id": DETECT.get(k, k), "score": round(s, 2), "why": why} for k, (s, why) in _rules(f).items()
            if s >= 0.5 and (k in DETECT or k in SHELF)]     # метка по новости — сразу id полки
    if not any(DETECT_KEY.get(x["id"], x["id"]) not in BACKGROUND for x in hits):
        hits.append({"id": "no_shelf", "score": 0.5, "why": "ни одна рыночная полка не узнана"})
    hits.sort(key=lambda x: (-x["score"], DETECT_KEY.get(x["id"]) in TIME_KEYS))
    return hits[:n]


DETECT_KEY = {v: k for k, v in DETECT.items()}


def detect(e, n: int = 6) -> list[dict]:
    """Распознаватель для мозга: раз в час на движок (кэш), без чтения файлов и сети, кроме календаря событий."""
    now = int(getattr(e, "now", 0) or time.time())
    btc = (getattr(e, "hist", {}) or {}).get("BTC") or []
    # id(e) мог достаться новому движку после сборки мусора — в ключе и последняя свеча BTC
    key = (id(e), now // 3600, len(btc), btc[-1].close if btc else 0)
    hit = _DET_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        out = detect_features(features(e), n)
    except Exception:  # noqa: BLE001 — база знаний не должна ронять торговлю
        out = []
    if len(_DET_CACHE) > 32:
        _DET_CACHE.clear()
    _DET_CACHE[key] = out
    return out


def context(e, limit: int = 3000) -> str:
    """Короткая справка мозгу: действующие полки с причинами и первая полка целиком (до limit байт)."""
    hits = detect(e)
    if not hits:
        return ""
    head = "СИТУАЦИЯ ПО БАЗЕ: " + "; ".join(f"{SHELF[h['id']]['name']} ({h['score']:.1f}: {h['why']})" for h in hits)
    head = _cut(head, limit // 2)
    sd = getattr(getattr(e, "cfg", None), "state_dir", None)
    tip = _wisdom_tip(hits[0]["id"], sd)
    room = limit - len(head.encode("utf-8")) - len(tip.encode("utf-8")) - 2
    return head + "\n" + brief(hits[0]["id"], max(room, 200)) + ("\n" + tip if tip else "")


def _wisdom_tip(shelf: str, sd=None, n: int = 4) -> str:
    """04.12: к справке перед входом — 4 правила памятки по ведению и риску + последнее выученное на наших сделках."""
    try:
        from . import wisdom
        rules = [r for c, r in wisdom.RULES if c in ("вход", "ведение", "риск")][:n]
        lr = sorted(wisdom._load(sd, both=True), key=lambda x: -float(x.get("t", 0)))[:2]
        return "ПАМЯТКА: " + " | ".join(rules + [x["text"] for x in lr])
    except Exception:  # noqa: BLE001
        return ""


def plan_line(e) -> str:
    hits = detect(e)
    if not hits:
        return ""
    return "📖 Полки: " + ", ".join(f"{SHELF[h['id']]['name']} [{h['id']}]" for h in hits[:4]) + " — /shelf id"


def for_question(q: str, limit: int = 6000) -> str:
    """Для помощника в Telegram: найденные по вопросу полки/стратегии/игроки, до limit байт."""
    parts, used = [], 0
    for kind, i, _ in search(q, 6):
        t = brief(i, 2500) if kind == "shelf" else strategy_card(i) if kind == "strat" else player_card(i)
        b = len(t.encode("utf-8"))
        if used + b > limit:
            break
        parts.append(t)
        used += b
    return ("БАЗА ТРЕЙДЕРА (найдено по вопросу):\n" + "\n\n".join(parts)) if parts else ""


# ------------------------------------------------------------------ счётчики (отчёт «N из N»)
def stats() -> dict:
    from collections import Counter
    return {
        "shelves": len(SHELVES), "shelf_groups": dict(Counter(h["group"] for h in SHELVES)),
        "detectable": len(DETECT), "strategies": len(STRATEGIES),
        "strategy_cats": dict(Counter(s["cat"] for s in STRATEGIES)), "players": len(PLAYERS),
        "player_groups": dict(Counter(p["group"] for p in PLAYERS)), "styles": len(STYLES), "risk": len(RISK),
        "traps": len(TRAPS), "trends": len(TRENDS), "indicators": len(INDICATORS),
        "indicators_have": sum(1 for i in INDICATORS if _has(i)), "stocks": len(STOCKS), "glossary": len(GLOSSARY),
        "sources": len(SOURCES),
    }


def _has(ind) -> bool:
    if isinstance(ind, dict):
        return bool(ind.get("has"))
    return any(x is True for x in ind)


# ------------------------------------------------------------------ основной счёт: последняя ситуация
LAST: dict = {"t": 0, "hits": [], "text": ""}


def note_main(e) -> None:
    """Раз в час из движка основного счёта: запомнить ситуацию для размышлений мозга (think.py) и /kb."""
    hits = detect(e)
    t = int(getattr(e, "now", 0) or time.time())
    LAST.update(t=t, hits=hits, text=context(e))
    e._kb_hits = hits                        # этап 2: учебный кошелёк делит долю по полкам (toolkit.weights)
    sd = getattr(getattr(e, "cfg", None), "state_dir", None)
    if sd and getattr(e, "persist", True) and LAST.get("logged") != t // 3600:
        from . import learn
        try:
            learn.log_hour(sd, t, hits)
            LAST["logged"] = t // 3600
        except OSError:
            pass
        e._kb_table = learn.load(sd)
    if LAST.get("decided") != t // 3600:      # механизм решения (kb/decide.py): журнал и сверка прогноза раз в час
        from . import decide
        try:
            e._kb_decision = LAST["decision"] = decide.hour(e, hits)
            LAST["decided"] = t // 3600
        except Exception:  # noqa: BLE001 — база знаний не должна мешать торговле
            pass
    from . import select
    if select.enabled() and LAST.get("selected") != t // 3600:   # 04.12 отборщик: полки → стратегии → книга
        try:
            LAST["select"] = select.hour(e, hits)
            LAST["selected"] = t // 3600
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------ команды Telegram
def kb_command(arg: str, e=None) -> str:
    """/kb — что сейчас на рынке по базе и оглавление; /kb <слова> — поиск по полкам, стратегиям и игрокам."""
    arg = (arg or "").strip()
    if arg.lower() in ("итоги", "опыт", "outcomes"):
        from . import learn
        return learn.text(learn.load(getattr(getattr(e, "cfg", None), "state_dir", None)))
    if arg.lower() in ("живое", "live"):          # 03.12 А-7: живой статус стратегий базы по режимам
        from . import live
        return live.text(getattr(getattr(e, "cfg", None), "state_dir", None))
    if arg.lower() in ("решение", "decision"):
        from . import decide
        return decide.text(getattr(e, "_kb_decision", None) or LAST.get("decision"))
    if arg.lower() in ("кошельки", "wallets"):
        from . import wallets
        sd = getattr(getattr(e, "cfg", None), "state_dir", None)
        return wallets.text(sd) if sd else "👛 Нет папки состояния."
    if not arg:
        hits = detect(e) if e is not None else LAST["hits"]
        s = stats()
        head = (f"📖 База трейдера: {s['shelves']} полок ситуаций ({s['detectable']} узнаются по данным), "
                f"{s['strategies']} стратегий, {s['players']} игроков.\n")
        now = ("Сейчас: " + "; ".join(f"{SHELF[h['id']]['name']} [{h['id']}] — {h['why']}" for h in hits)) if hits \
            else "Сейчас: ситуация ещё не посчитана."
        return head + now + "\n\n" + toc() + "\n\nПолка: /shelf id. Поиск: /kb слова. Стратегия или игрок: /shelf id."
    res = search(arg, 10)
    if not res:
        return "📖 По базе ничего не нашёл. Оглавление — /kb."
    kinds = {"shelf": "полка", "strat": "стратегия", "player": "игрок"}
    names = {"shelf": lambda i: SHELF[i]["name"], "strat": lambda i: STRAT[i]["name"], "player": lambda i: PLAYER[i]["name"]}
    return "📖 Найдено:\n" + "\n".join(f"  {kinds[k]} «{names[k](i)}» — /shelf {i}" for k, i, _ in res)


def shelf_command(arg: str) -> str:
    """/shelf id — полка ситуации целиком, карточка стратегии или игрока."""
    i = (arg or "").strip().lower()
    if not i:
        return "Напиши id: /shelf capitulation. Оглавление — /kb."
    h = SHELF.get(i)
    if h:
        full = brief(i, 20000)
        extra = []
        if len(h["rules"]) > 4 or len(h["hacks"]) > 3 or len(h["traps"]) > 3:
            extra.append("Все правила: " + " | ".join(h["rules"]))
            extra.append("Все лайфхаки: " + " | ".join(h["hacks"]))
            extra.append("Все ловушки: " + " | ".join(h["traps"]))
        return "📖 " + full + ("\n" + "\n".join(extra) if extra else "") + "\nМетки: " + " ".join(h["tags"])
    if i in STRAT:
        return "📖 " + strategy_card(i)
    if i in PLAYER:
        return "📖 " + player_card(i)
    res = search(i, 5)
    return "Такого id нет." + (" Похоже: " + ", ".join(x for _, x, _ in res) if res else " Оглавление — /kb.")
