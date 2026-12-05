"""Память движка, которая переживает перезапуск (04.12, дежурство Центра).

Класс ошибок «перезапуск ломает состояние»: сервер ставит новую версию до 6 раз в час, и всё, что движок держал
только в памяти процесса, обнулялось. Среди этого были законы: серия убытков бота (мозг перекрывает входы на 5-м),
«не отыгрываться» после убытка (codex_cool), дневной итог бота для свода законов, лучшая цена подтягивающегося стопа,
предохранитель сетки в шоке, урезания по сценариям и книге ситуаций «раз в сутки». После перезапуска закон забывал,
что уже сработал, — то есть ослабевал сам по себе.

Правило: каждое поле, которое модули заводят на движке через `eng.__dict__.setdefault("имя", …)`, — либо в PERSIST
(сохраняется в state.json и поднимается при запуске), либо в EPHEMERAL (кэш, который честно пересчитывается).
Сторож: tests/test_memstore.py находит каждое такое поле в коде и падает на новом поле без решения.
"""
from __future__ import annotations

from collections import deque

# сохраняются в state.json["mem"]
PERSIST = (
    "remedy_seen",       # 05.12 цикл исправления: какие правки корня уже обнулили серию бота (иначе повтор после перезапуска)
    "loss_run",          # серия убытков бота подряд — мозг перекрывает входы на 5-м (engine, brain, oversight)
    "codex_day",         # дневной итог бота для свода законов (codex)
    "codex_cool",
    "codex_c5",          # С-5: начало запрета бота и снятие по условию (codex.c5_lift) — иначе отсчёт доказательств с нуля        # «не отыгрываться»: пауза входа после убыточного закрытия (codex, REVENGE_MIN)
    "_trail_best",       # лучшая цена подтягивающегося стопа (engine) — иначе стоп отходит назад
    "grid_shock_fuse",   # предохранитель сетки в шоке (regime_book) — минус сетки с начала шока
    "_scen_cut",         # урезание по сценариям риск-офиса — не чаще раза в сутки на позицию
    "_situ_done",        # реакция книги ситуаций — не чаще раза в сутки на позицию
    "_starve_alert",     # тревога «капитал простаивает» — не чаще раза в 6 ч на бота
    "_orphan_since",     # с какого времени нога нейтральной пары без пары (factor) — отсчёт льготы
    "_dial_lent",        # сколько займа пула бот реально взял (riskdial) — займ против просадки лимита
)

# пересчитываются сами: кэши и счётчики одного прохода
EPHEMERAL = (
    "mind_st",           # 05.12 мышление мозга (mind.py): лестница разгона пересчитывается каждый час от рынка
    "_avg",              # 05.12 средняя цена позиции пробоя для пола люстры — пересчитывается каждую свечу
    "_corr_cache",       # корреляции сценариев — кэш
    "_ts_memo",          # сила тренда — кэш
    "_tf_memo",          # «монета — TradFi?» для своего режима (engine._own_market) — кэш
    "_pess_rows",        # строки пессимиста — кэш чтения файла
    "series_owner",      # виновный слой серии (05.12) — пересчитывается из inquest.csv при следующей заявке
    "_book_full",        # «книга бота полна» — пересчитывается на следующей заявке
    "_dial_up",          # увеличения размера за проход — отчёт прохода
    "grid_shock_keep",   # статистика жизни сетки в шоке — только для отчёта
    "school_st",         # учебный кошелёк — уже сохраняется отдельно (state.json["school_st"])
    "_reflow_said",      # перелив — уже сохраняется отдельно (state.json["reflow_said"])
)


def _enc(v):
    if isinstance(v, dict):
        if all(isinstance(k, str) for k in v):
            return {k: _enc(x) for k, x in v.items()}
        return {"__d": [[_enc(k), _enc(x)] for k, x in v.items()]}
    if isinstance(v, tuple):
        return {"__t": [_enc(x) for x in v]}
    if isinstance(v, (set, frozenset)):
        return {"__s": [_enc(x) for x in v]}
    if isinstance(v, (list, deque)):
        return [_enc(x) for x in v]
    return v


def _dec(v):
    if isinstance(v, dict):
        if set(v) == {"__d"}:
            return {_dec(k): _dec(x) for k, x in v["__d"]}
        if set(v) == {"__t"}:
            return tuple(_dec(x) for x in v["__t"])
        if set(v) == {"__s"}:
            return {_dec(x) for x in v["__s"]}
        return {k: _dec(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_dec(x) for x in v]
    return v


# Память мозга (Brain), которая держит закон или тревогу людям (аудитор, 04.12 19:26 UTC)
BRAIN_PERSIST = (
    "opens",             # время одобренных открытий по ботам — лимит открытий в час (_too_frequent)
    "anomalies",         # «3 странных действия за час → автопауза»
    "_scen_half",        # гистерезис Р-17: входы вдвое до выхода из зоны сценариев
    "crowd_log",         # Р-20: не больше N копий в монету за час — кто уже вошёл
    "streak_block",      # начало перекрытия по серии убытков — иначе перекрытие продлевается каждым перезапуском
    "starve",            # доля отказов по боту за 6 ч — простой капитала, чекап
    "trail",             # поминутный след заявок для перелива доли
    "last_alert",        # тревога «бот X: …» людям — не чаще раза в час
    "day",               # счётчики решений за день
    "day_reasons",       # причины урезаний и отказов за день
)
BRAIN_EPHEMERAL = (
    "recent", "room_seen", "conflict_logged", "_debate_logged", "last_decision", "_btc_side_memo",
    "_breadth_cache", "_conv", "_hard_q", "_corr", "_cuts", "_last_votes",
    "_cut_notes", "_decision", "_last_laws",   # одно решение — заново на каждой заявке
    "advisor",           # справка мозгу — объект, сам читает свои файлы при запуске
)


def _brain_fix(k: str, v):
    """Вернуть типы, которые код мозга ждёт: очереди и счётчики."""
    from collections import Counter
    if k in ("opens", "anomalies"):
        return {b: deque(x) for b, x in v.items()}
    if k == "trail":
        return {b: deque((tuple(r) for r in x), maxlen=200) for b, x in v.items()}
    if k in ("day", "day_reasons"):
        return Counter(v)
    if k == "starve":
        return {b: {h: [c[0], c[1], Counter(c[2])] for h, c in w.items()} for b, w in v.items()}
    return v


def dump_brain(brain) -> dict:
    out = {}
    if brain is None:
        return out
    for k in BRAIN_PERSIST:
        v = brain.__dict__.get(k)
        if v:
            try:
                out[k] = _enc(v)
            except Exception:  # noqa: BLE001
                pass
    return out


def restore_brain(brain, d: dict | None) -> None:
    if brain is None:
        return
    for k, v in (d or {}).items():
        if k in BRAIN_PERSIST:
            try:
                brain.__dict__[k] = _brain_fix(k, _dec(v))
            except Exception:  # noqa: BLE001
                pass


def dump(eng) -> dict:
    out = {}
    for k in PERSIST:
        v = eng.__dict__.get(k)
        if v:
            try:
                out[k] = _enc(v)
            except Exception:  # noqa: BLE001 — память не должна ломать сохранение счёта
                pass
    return out


def restore(eng, d: dict | None) -> None:
    for k, v in (d or {}).items():
        if k in PERSIST:
            try:
                eng.__dict__[k] = _dec(v)
            except Exception:  # noqa: BLE001
                pass
