"""Разбор каждой закрытой сделки с уроком (правило Станислава 29.11.2026).

«По итогу сделки всегда должен следовать вывод, чему мы научились»: на каждую закрытую позицию — разбор в два шага.
  1. Сразу при закрытии (по записи tradedb): правильно ли вошли (по тренду или против, не сразу ли цена пошла против),
     правильно ли вышли (сколько отдали от лучшей точки, была ли сделка в плюсе перед убытком, не съела ли всё комиссия),
     что сделал рынок, оценка «хорошо / нормально / плохо» — отдельно за ПРОЦЕСС и за ИТОГ
     (убыток по правилам — нормальная сделка, прибыль вопреки правилам — везение), урок и как он будет применён.
  2. Через 24 часа после выхода (когда tradedb дописал свечи «после»): не рано ли вышли и был ли выход вовремя.
Урок кладётся в запись сделки (`lesson` в JSON), строкой в <tradedb>/lessons.csv (оттуда — в brain.db таблица
trade_lessons и в отчёты GitHub), коротко — в подпись к картинке сделки в Telegram.
Метки (`tags`) копятся по ботам: центр обучения и совет смотрят, какие ошибки повторяются, и превращают
частые в гипотезы для арены (school.trade_lesson_stats). Правила ботов урок сам не меняет — только через проверку.
Всё на правилах и числах, без ИИ: разбор мгновенный и бесплатный; ИИ обобщает уроки раз в сутки в центре обучения.
"""
from __future__ import annotations

import csv
from pathlib import Path

HEADER = ["id", "stage", "close_utc", "bot", "base", "coin", "side", "pnl", "pnl_pct", "process", "outcome",
          "tags", "entry", "exit", "market", "lesson", "apply"]

# метка → как урок применяется (что проверим, если повторяется)
APPLY = {
    "против_тренда": "считаем входы против тренда по боту; если они чаще убыточны — гипотеза «фильтр по тренду» на арене",
    "неудачный_вход": "если у бота часто «сразу против» — гипотеза «ждать подтверждения входа» (вход после закрытия часа)",
    "отдали_прибыль": "если повторяется — совет заводит копию на арене с более тесным трейлингом или фиксацией части",
    "упустили_безубыток": "если повторяется — копия на арене с переносом стопа в безубыток после хода в плюс",
    "съела_комиссия": "если повторяется — поднять минимальную цель над комиссией или входить лимиткой",
    "рано_вышли": "если повторяется — копия на арене с более широким трейлингом или частичным выходом",
    "долгая_без_хода": "если повторяется — копия с выходом по времени, если цена не пошла (stall_h)",
    "выход_вовремя": "правило выхода работает — оставляем",
    "по_правилам": "убыток в рамках плана — ничего не меняем, копим статистику",
    "хороший_выход": "выход близко к лучшей точке — правило выхода оставляем",
}


def _f(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _pct(x: float) -> str:
    return f"{x * 100:+.1f}%"


def instant(rec: dict) -> dict:
    """Разбор сразу после закрытия по записи tradedb.build."""
    sgn = 1 if rec.get("side") == "лонг" else -1
    ins, ctx = rec.get("inside") or {}, rec.get("context") or {}
    pnl = _f(rec.get("pnl"))
    pct = _f(rec.get("pnl_pct"))
    fees = _f(rec.get("fees"))
    mfe, mae, give = _f(ins.get("mfe_pct")), _f(ins.get("mae_pct")), _f(ins.get("giveback_pct"))
    atr = _f(ctx.get("atr_pct")) or 0.01
    reg = int(_f(ctx.get("regime")))
    hold = _f(rec.get("hold_h"))
    from .paper import is_dust_trade
    if is_dust_trade(rec):                   # закрытие пыли — не сделка: без меток-ошибок и без урока (Д-18, 04.12)
        return {"stage": "сразу", "process": "нормально", "outcome": "хорошо" if pnl > 0 else "плохо", "tags": ["пыль"],
                "entry": "закрытие остатка меньше минимальной заявки", "exit": "пыль, не нога",
                "market": "", "lesson": "Пыль: не сделка, урока нет.", "apply": "копим статистику"}
    tags: list[str] = []
    # --- вход
    if reg == sgn:
        entry = "вход по тренду"
    elif reg == -sgn:
        entry = "вход против тренда"
        tags.append("против_тренда")
    else:
        entry = "рынок без явного направления"
    if mae <= -1.5 * atr and mfe < 0.5 * atr:
        entry += f"; цена сразу пошла против (до {_pct(mae)}, в плюс почти не выходила)"
        tags.append("неудачный_вход")
    elif mfe >= atr:
        entry += f"; после входа цена шла в нашу сторону до {_pct(mfe)}"
    # --- выход
    gross = pnl + fees
    if pnl > 0:
        if mfe > 2 * atr and give > 0.5 * mfe:
            exit_ = f"в плюс, но отдали {_pct(give)} от лучшей точки {_pct(mfe)} — больше половины"
            tags.append("отдали_прибыль")
        else:
            exit_ = f"в плюс {_pct(pct)}, близко к лучшей точке ({_pct(mfe)})"
            tags.append("хороший_выход")
    else:
        if gross > 0:
            exit_ = f"по цене в плюс, но комиссия {fees:.2f}$ перевела в минус"
            tags.append("съела_комиссия")
        elif mfe >= max(atr, abs(pct)):
            exit_ = f"была в плюсе {_pct(mfe)}, а закрыли в минус {_pct(pct)} — не перенесли стоп в безубыток"
            tags.append("упустили_безубыток")
        else:
            exit_ = f"убыток {_pct(pct)} по правилу выхода, сделка в плюс почти не выходила"
    if hold >= 24 and abs(mfe) < atr and abs(mae) < atr:
        exit_ += f"; {hold:.0f} ч цена стояла на месте"
        tags.append("долгая_без_хода")
    # --- рынок
    c24, b24 = ctx.get("coin_24h"), ctx.get("btc_24h")
    market = ("перед входом: монета " + (_pct(_f(c24)) if c24 is not None else "н/д") + " за сутки, BTC "
              + (_pct(_f(b24)) if b24 is not None else "н/д") + f", волатильность {atr * 100:.1f}% в час")
    # --- оценка: процесс отдельно от итога
    bad = {"против_тренда", "неудачный_вход", "отдали_прибыль", "упустили_безубыток", "съела_комиссия"} & set(tags)
    if pnl > 0:
        outcome = "хорошо"
        process = "нормально" if bad else "хорошо"
    else:
        outcome = "плохо"
        process = "плохо" if bad else "нормально"
        if not bad:
            tags.append("по_правилам")
    lesson = _lesson(tags, pnl, mfe, give, pct)
    apply = "; ".join(APPLY[t] for t in tags if t in APPLY and t not in ("по_правилам", "хороший_выход"))[:400] \
        or APPLY.get(tags[-1] if tags else "по_правилам", "копим статистику")
    return {"stage": "сразу", "process": process, "outcome": outcome, "tags": tags, "entry": entry, "exit": exit_,
            "market": market, "lesson": lesson, "apply": apply}


def _lesson(tags, pnl, mfe, give, pct) -> str:
    if "упустили_безубыток" in tags:
        return f"Сделка была в плюсе {_pct(mfe)}, но кончилась убытком: прибыльную сделку надо защищать раньше."
    if "отдали_прибыль" in tags:
        return f"Заработали, но отдали {_pct(give)} от пика: выход опаздывает, есть место для фиксации части."
    if "съела_комиссия" in tags:
        return "Ход был слишком мал для комиссии: такие входы не окупаются, цель должна быть больше издержек."
    if "неудачный_вход" in tags and "против_тренда" in tags:
        return "Вошли против тренда, и цена сразу пошла против: против тренда входить только с подтверждением."
    if "неудачный_вход" in tags:
        return "Цена сразу пошла против: вход был не вовремя, стоп отработал как надо."
    if "против_тренда" in tags:
        return ("Вход против тренда сработал — это везение, а не правило; смотрим статистику." if pnl > 0 else
                "Вход против тренда не сработал: проверяем, не убыточны ли такие входы у бота систематически.")
    if "долгая_без_хода" in tags:
        return "Деньги долго стояли без движения: стоит проверить выход по времени."
    if pnl > 0:
        return "Сделка по плану: вход и выход сработали, правило оставляем."
    return "Убыток в рамках плана: правила соблюдены, рынок не дал хода. Ошибки нет, это цена торговли."


def after(rec: dict) -> dict | None:
    """Второй шаг через 24 ч: что сделала цена после выхода (tradedb.fill_after → rec['after_exit'])."""
    ae = rec.get("after_exit")
    if not ae:
        return None
    best, c24 = _f(ae.get("best_pct")), _f(ae.get("close_24h_pct"))
    atr = _f((rec.get("context") or {}).get("atr_pct")) or 0.01
    pnl = _f(rec.get("pnl"))
    tags = []
    if best > max(3 * atr, 0.01) and c24 > 0:
        tags.append("рано_вышли")
        text = f"после выхода цена ушла ещё на {_pct(best)} в нашу сторону и через сутки была {_pct(c24)}: вышли рано"
        lesson = ("Выход был ранним: часть позиции стоило держать дольше." if pnl > 0 else
                  "Стоп выбил перед движением в нашу сторону: возможно, стоп слишком близко.")
    elif c24 < -max(atr, 0.005):
        tags.append("выход_вовремя")
        text = f"через сутки цена была {_pct(c24)} против нашей стороны: выход вовремя"
        lesson = "Выход спас от дальнейшего хода против нас — правило выхода работает."
    else:
        text = f"после выхода цена почти не ушла (лучшее {_pct(best)}, через сутки {_pct(c24)})"
        lesson = "После выхода ничего важного не произошло: выход нейтральный."
    return {"stage": "через 24ч", "process": "", "outcome": "", "tags": tags, "entry": "", "exit": text, "market": "",
            "lesson": lesson, "apply": APPLY.get(tags[0], "копим статистику") if tags else "копим статистику"}


def caption_lines(les: dict) -> str:
    """Коротко для подписи к картинке сделки в Telegram."""
    return (f"\n   разбор: процесс — {les['process']}, итог — {les['outcome']}; {les['entry']}; {les['exit']}"
            f"\n   🎓 урок: {les['lesson']}")


def save(tradedb_dir: Path, rec: dict, les: dict) -> None:
    """Строка в <tradedb>/lessons.csv. Сбой диска не мешает торговле."""
    try:
        p = Path(tradedb_dir) / "lessons.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        new = not p.exists()
        with p.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(HEADER)
            w.writerow([rec.get("id"), les["stage"], rec.get("close_utc"), rec.get("bot"), rec.get("base"),
                        rec.get("coin"), rec.get("side"), rec.get("pnl"), rec.get("pnl_pct"), les["process"],
                        les["outcome"], ";".join(les["tags"]), les["entry"], les["exit"], les["market"],
                        les["lesson"], les["apply"]])
    except OSError as e:
        print(f"lessons.csv write failed: {e}", flush=True)


def load(tradedb_dir: Path) -> list[dict]:
    try:
        with (Path(tradedb_dir) / "lessons.csv").open(newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


REPEAT_N = 20        # сколько разборов у бота нужно, чтобы говорить о повторяющейся ошибке
REPEAT_SHARE = 0.30  # доля сделок с одной меткой, начиная с которой это «повторяется»
PROBLEMS = ("против_тренда", "неудачный_вход", "отдали_прибыль", "упустили_безубыток", "съела_комиссия",
            "рано_вышли", "долгая_без_хода")


def stats(rows: list[dict]) -> list[dict]:
    """Повторяемость меток по ботам (по основе: копии считаются вместе с базой — их правила входа те же).
    rows — строки lessons.csv / trade_lessons. Возвращает метки, по убыванию доли."""
    by: dict[str, dict] = {}
    for r in rows:
        b = r.get("base") or r.get("bot") or "?"
        d = by.setdefault(b, {"now": 0, "after": 0, "tags": {}, "pnl": {}})
        st = r.get("stage")
        d["now" if st == "сразу" else "after"] += 1
        for t in filter(None, (r.get("tags") or "").split(";")):
            d["tags"][t] = d["tags"].get(t, 0) + 1
            d["pnl"][t] = d["pnl"].get(t, 0.0) + _f(r.get("pnl"))
    out = []
    for b, d in by.items():
        for t, k in d["tags"].items():
            n = d["after"] if t in ("рано_вышли", "выход_вовремя") else d["now"]
            if not n:
                continue
            out.append({"bot": b, "tag": t, "k": k, "n": n, "share": round(k / n, 3), "pnl": round(d["pnl"][t], 2),
                        "repeat": t in PROBLEMS and n >= REPEAT_N and k / n >= REPEAT_SHARE})
    out.sort(key=lambda e: (-e["repeat"], -e["share"]))
    return out


def summary_text(rows: list[dict], label: str = "") -> str:
    """Строки для Telegram: сколько разборов, что повторяется."""
    if not rows:
        return ""
    now = [r for r in rows if r.get("stage") == "сразу"]
    good = sum(1 for r in now if r.get("process") == "хорошо")
    rep = [e for e in stats(rows) if e["repeat"]]
    line = (f"Разборы сделок{label}: {len(now)} закрытых, процесс «хорошо» у {good}, "
            f"проверено через сутки {len(rows) - len(now)}.")
    if rep:
        line += " Повторяется: " + "; ".join(f"{e['bot']} — {e['tag'].replace('_', ' ')} в {e['k']} из {e['n']}"
                                             for e in rep[:4]) + "."
    return line
