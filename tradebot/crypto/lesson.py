"""Урок недели (просьба Станислава 30.11.2026, пункт 6): раз в неделю короткий урок в группе по одной реальной сделке.

Цель — научить, а не отчитаться. Берём одну закрытую сделку прошедшей недели, на которой лучше всего видно
одно понятие трейдинга (стоп и риск R, защита прибыли, комиссия, вход против тренда, «убыток по правилам»),
и простыми словами разбираем: что сделал бот и почему, что сделал рынок, что было правильно, что нет,
какое понятие это показывает и что мы с этим делаем. С картинкой сделки, если она есть.

Выбор сделки: сначала основной портфель, потом арена; сделка с понятием, которого не было в последних уроках;
крупнее по модулю итога в R. Каждая сделка идёт в урок один раз (<state>/lessons_week.json).
Текст по шаблону; если подключён Claude (ANTHROPIC_API_KEY), он переписывает урок живым языком по тем же фактам.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

# понятие → (название, объяснение простыми словами). Порядок = приоритет, если у сделки несколько меток.
CONCEPTS = {
    "упустили_безубыток": ("Безубыток", "Когда сделка ушла в плюс, стоп переносят на цену входа. Тогда худший исход — "
                           "ноль, а не убыток. Это называется «перевести в безубыток»."),
    "отдали_прибыль": ("Защита прибыли (трейлинг-стоп)", "Трейлинг-стоп идёт за ценой на расстоянии: цена растёт — стоп "
                       "поднимается, цена падает — стоп стоит. Так часть прибыли остаётся, даже если рынок развернулся."),
    "съела_комиссия": ("Комиссия", "Каждый вход и выход стоит денег. Если цель сделки меньше комиссий туда и обратно, "
                       "сделка убыточна даже при верном прогнозе. Поэтому цель должна быть заметно больше издержек."),
    "против_тренда": ("Тренд", "Тренд — направление, куда рынок идёт последние дни. Входы по тренду чаще удачны: "
                      "плыть по течению легче, чем против."),
    "неудачный_вход": ("Стоп", "Стоп — заранее выбранная цена, где бот признаёт ошибку и выходит. Он не даёт маленькой "
                       "ошибке стать большой. Сработавший стоп — это защита, а не поломка."),
    "долгая_без_хода": ("Выход по времени", "Если цена долго стоит на месте, деньги заняты без пользы. "
                        "Выход по времени освобождает их для сделок, где рынок движется."),
    "хороший_выход": ("Риск к прибыли (R)", "R — сколько бот готов потерять в сделке. Если сделка принесла 2R, "
                      "заработано вдвое больше, чем было поставлено на кон. Важно не угадывать часто, "
                      "а чтобы выигрыши были больше проигрышей."),
    "по_правилам": ("Убыток по правилам", "Убыток бывает и при верных правилах: рынок не обязан идти за нами. "
                    "Ошибка — это нарушение правил, а не каждый минус. Судят систему по сотням сделок, а не по одной."),
}
SEEN = "lessons_week.json"


def _csv(p: Path) -> list[dict]:
    try:
        with p.open(newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _concept(tags: list[str]) -> str:
    for k in CONCEPTS:
        if k in tags:
            return k
    return "по_правилам"


def candidates(state_dir: Path, now: float, days: int = 7) -> list[dict]:
    """Сделки за неделю из основного портфеля и арены с разбором (запись tradedb)."""
    from .tradedb import _ts, path_for
    since = datetime.fromtimestamp(now, timezone.utc) - timedelta(days=days)
    out = []
    for label, d in (("основной портфель", Path(state_dir)), ("арена", Path(state_dir) / "arena")):
        for r in _csv(d / "tradedb" / "index.csv"):
            try:
                t = _ts(r["close_utc"])
            except (KeyError, ValueError, TypeError):
                continue
            if not t or datetime.fromtimestamp(t, timezone.utc) < since:
                continue
            p = path_for(d, r["id"], t)
            try:
                rec = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            les = rec.get("lesson") or {}
            out.append({"label": label, "path": str(p), "rec": rec, "tags": les.get("tags") or [],
                        "r": _f((rec.get("brain_review") or {}).get("r")), "key": f"{label}:{rec.get('id')}"})
    return out


def pick(state_dir: Path, now: float) -> dict | None:
    try:
        seen = json.loads((Path(state_dir) / SEEN).read_text())
    except (OSError, ValueError):
        seen = {"ids": [], "concepts": []}
    recent = seen.get("concepts", [])[-3:]
    cands = [c for c in candidates(state_dir, now) if c["key"] not in seen.get("ids", [])]
    if not cands:
        return None
    for c in cands:
        c["concept"] = _concept(c["tags"])
    cands.sort(key=lambda c: (c["label"] != "основной портфель", c["concept"] in recent, -abs(c["r"]),
                              -abs(_f(c["rec"].get("pnl")))))
    return cands[0]


def sent_today(state_dir: Path, now: float | None = None) -> bool:
    """Урок за сегодня уже ушёл (перезапуск бота в воскресенье не шлёт второй)."""
    day = datetime.fromtimestamp(now or datetime.now(timezone.utc).timestamp(), timezone.utc).strftime("%Y-%m-%d")
    try:
        return json.loads((Path(state_dir) / SEEN).read_text()).get("last_day") == day
    except (OSError, ValueError):
        return False


def remember(state_dir: Path, c: dict | None) -> None:
    f = Path(state_dir) / SEEN
    try:
        seen = json.loads(f.read_text())
    except (OSError, ValueError):
        seen = {"ids": [], "concepts": []}
    if c is not None:
        seen["ids"] = (seen.get("ids", []) + [c["key"]])[-200:]
        seen["concepts"] = (seen.get("concepts", []) + [c["concept"]])[-20:]
    seen["last_day"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    f.write_text(json.dumps(seen, ensure_ascii=False))


def facts(c: dict, names: dict | None = None) -> str:
    from .arena import ARENA_NAMES
    from .engine import NAMES
    names = names or {**NAMES, **ARENA_NAMES}
    rec, les = c["rec"], c["rec"].get("lesson") or {}
    side = rec.get("side", "лонг")
    pnl = _f(rec.get("pnl"))
    pct = rec.get("pnl_pct")
    br = rec.get("brain_review") or {}
    lines = [f"Сделка №{rec.get('id')} ({c['label']}): {names.get(rec.get('bot'), rec.get('bot'))}, "
             f"{rec.get('coin')} {side}, держали {_f(rec.get('hold_h')):.0f} ч.",
             f"Вход {_f(rec.get('avg_entry')):.6g} → выход {_f(rec.get('exit_price')):.6g}; итог {pnl:+.2f}$"
             + (f" ({_f(pct):+.2%})" if pct is not None else "") + (f", {c['r']:+.1f}R" if br else "")
             + f", комиссии {_f(rec.get('fees')):.2f}$.",
             f"Почему вошли: {rec.get('reason_in') or '—'}.", f"Почему вышли: {rec.get('reason_out') or '—'}."]
    for k, t in (("market", "Рынок"), ("entry", "Вход"), ("exit", "Выход"), ("lesson", "Вывод")):
        if les.get(k):
            lines.append(f"{t}: {les[k]}.")
    if br.get("verdict"):
        lines.append(f"Оценка мозга: {br['verdict']}.")
    if les.get("apply"):
        lines.append(f"Что делаем: {les['apply']}.")
    return "\n".join(lines)


def template(c: dict, names: dict | None = None) -> str:
    title, expl = CONCEPTS[c["concept"]]
    les = c["rec"].get("lesson") or {}
    good = "Процесс — " + (les.get("process") or "нормально") + ", итог — " + (les.get("outcome") or "—") + "."
    return "\n".join([f"📚 Урок недели: {title}", "", facts(c, names), "", good, "",
                      f"💡 Понятие: {expl}", "", "Вопросы по сделке можно задать здесь же, бот ответит."])


PROMPT = ("Ты наставник по трейдингу для человека, который не трейдер. По фактам одной реальной сделки напиши короткий "
          "урок для Telegram-группы, по-русски, на «ты», тепло, без жаргона и английских слов. До 1200 знаков. "
          "Структура: заголовок «📚 Урок недели: <понятие>»; что сделал бот и почему; что сделал рынок; что было "
          "правильно, что нет (процесс отдельно от итога); объяснение понятия на этом примере; что мы с этим делаем. "
          "Используй только данные ниже, ничего не выдумывай, цифры не меняй. Без советов покупать или продавать.")


def build(state_dir: Path, now: float | None = None, ai=None) -> tuple[str, bytes | None, dict | None]:
    """(текст, картинка или None, выбранная сделка). Нет сделок за неделю — текст об этом и None."""
    now = now or datetime.now(timezone.utc).timestamp()
    c = pick(state_dir, now)
    if c is None:
        return "📚 Урок недели: за неделю не было закрытых сделок с разбором — урок пропускаем.", None, None
    text = template(c)
    if ai is not None:
        title = CONCEPTS[c["concept"]][0]
        try:
            out = ai(f"{PROMPT}\n\nПонятие: {title} — {CONCEPTS[c['concept']][1]}\n\nФакты:\n{facts(c)}")
        except Exception as e:  # noqa: BLE001 — без ИИ урок всё равно уходит по шаблону
            print(f"lesson ai error: {type(e).__name__}", flush=True)
            out = None
        if out and len(out) > 200:
            text = out.strip()[:3500]
    png = None
    name = c["rec"].get("png")
    if name:
        try:
            png = (Path(c["path"]).parent / name).read_bytes()
        except OSError:
            png = None
    return text, png, c


def claude(text: str) -> str | None:
    """Переписать урок живым языком (Claude). None — ключа нет или не получилось: тогда урок по шаблону."""
    import os
    if not os.getenv("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic

        from .review import MODEL
        msg = anthropic.Anthropic().beta.messages.create(
            model=MODEL, max_tokens=2000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "medium"}, messages=[{"role": "user", "content": text}])
        from tradebot import llm_ledger
        llm_ledger.note("урок недели", llm_ledger.OTHER, MODEL, getattr(msg, "usage", None))
        if msg.stop_reason == "refusal":
            return None
        return "".join(b.text for b in msg.content if b.type == "text").strip() or None
    except Exception as e:  # noqa: BLE001
        print(f"lesson ai: {type(e).__name__}", flush=True)
        return None
