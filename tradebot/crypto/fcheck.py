"""Вечерний разбор критика «прогноз → факт» (03.12, Станислав выбрал «Оба»: ИИ-критик правок + GPT + разбор).

Как у фондов (SR 11-7, постоянный надзор): независимая сторона каждый день сверяет, что модель обещала и что вышло.
Раз в сутки, после вечернего разбора мозга, собираем числа без ИИ (бесплатно):
  • режим рынка: точность за сутки и 7 дней, преимущество (ход BTC в сторону режима), базовый против широкого
    (regime_accuracy.json);
  • табель отчётов мозга: кто сколько раз попал (brain_trust.json);
  • сделки основного за сутки: число, итог, плюсовых, худшая (tradedb/index.csv, боты без «·» — основной).
Потом одна модель-скептик пишет короткий разбор: где модель ошиблась, что повторяется, какой вопрос Центру.

Бюджет проверяющего слоя (решение 03.12): $2 в сутки на всё — разбор, Claude-критик правок, GPT на крупные
правки; отдельно от $4 мозга. Разбор идёт первым и всегда: ему зарезервировано CRITIC_REVIEW_USD ($0,5).
Перерасход невозможен: перед вызовом смотрим llm_ledger за сутки по src «критик». Нет денег — разбор без ИИ
(только числа) и пометка «бюджет» в файле. Выключатель: CRITIC_REVIEW=off.
Результат: <state_dir>/critic_daily/ГГГГ-ММ-ДД.md и строка в события.
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timezone
from pathlib import Path

SRC = "критик: разбор"
MODEL = os.getenv("CRITIC_REVIEW_MODEL", "claude-opus-5-5")
DAY_USD = float(os.getenv("CRITIC_REVIEW_USD", "0.5"))

SYSTEM = """Ты — независимый проверяющий торговой модели (как отдел контроля моделей в фонде). Тебе дают числа за
сутки: что обещал режим рынка и отделы мозга и что вышло. Не хвали. Найди: 1) где прогноз разошёлся с фактом
(с цифрами); 2) что повторяется не первый день; 3) какой один вопрос задать Центру завтра утром; 4) не пора ли
урезать или снять какой-то источник (точность хуже монетки на ≥20 проверках, преимущество ≤ 0 неделю).
Не больше 12 строк, по-русски, без англицизмов. Чисел не выдумывай: нет числа — так и пиши."""


def on() -> bool:
    return os.getenv("CRITIC_REVIEW", "on").lower() not in ("off", "no", "0")


def _json(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def trades_day(sd: Path, day: str) -> dict:
    rows = []
    try:
        with (sd / "tradedb" / "index.csv").open(newline="") as f:
            rows = [r for r in csv.DictReader(f) if (r.get("close_utc") or "").startswith(day)
                    and "·" not in (r.get("bot") or "") and "_" not in (r.get("bot") or "")]
    except OSError:
        pass
    pnl = [float(r.get("pnl") or 0) for r in rows]
    worst = min(rows, key=lambda r: float(r.get("pnl") or 0), default=None)
    return {"n": len(rows), "pnl": round(sum(pnl), 2), "wins": sum(p > 0 for p in pnl),
            "worst": (f"{worst['bot']} {worst['coin']} {float(worst['pnl']):+.2f}$" if worst else "—")}


def facts(sd: Path, day: str) -> str:
    sd = Path(sd)
    lines = [f"Сутки {day} (UTC)."]
    ra = _json(sd / "regime_accuracy.json") or {}
    d = ra.get("desk") or {}
    if d:
        lines.append("Режим: " + str(d.get("text", "")))
    if ra.get("24h"):
        lines.append(f"Режим (6 ч, ±1%): за сутки {ra['24h']}, за 7 дней {ra.get('7d')}, по режимам {ra.get('by_state')}")
    bt = _json(sd / "brain_trust.json") or {}
    if bt:
        lines.append("Табель отчётов мозга (попал/промах): " + ", ".join(
            f"{k} {v.get('hit', 0)}/{v.get('miss', 0)}" for k, v in bt.items() if isinstance(v, dict)))
    t = trades_day(sd, day)
    lines.append(f"Сделки основного: {t['n']}, итог {t['pnl']:+.2f}$, в плюс {t['wins']}, худшая {t['worst']}")
    bp = _json(sd / "book_perf.json")
    if isinstance(bp, dict) and bp:
        lines.append("Наклон долей (двойник Б-2): " + json.dumps(bp, ensure_ascii=False)[:600])
    return "\n".join(lines)


def spent_today(sd: Path) -> float:
    try:
        from tradebot import llm_ledger
        s = llm_ledger.summary(sd)
        return sum(v["by_src"].get(SRC, [0, 0.0])[1] for v in s.values())
    except Exception:  # noqa: BLE001
        return 0.0


def _claude(user: str, sd: Path) -> str:
    import anthropic
    msg = anthropic.Anthropic().beta.messages.create(
        model=MODEL, max_tokens=4000, system=SYSTEM, output_config={"effort": "medium"},
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        messages=[{"role": "user", "content": user}])
    try:
        from tradebot import llm_ledger
        llm_ledger.note(SRC, llm_ledger.OTHER, MODEL, getattr(msg, "usage", None), state_dir=sd)
    except Exception:  # noqa: BLE001
        pass
    if msg.stop_reason == "refusal":
        return "(модель отказалась отвечать)"
    return "\n".join(b.text for b in msg.content if b.type == "text").strip()


def run(sd: Path, now: float, call=None) -> str:
    """Один разбор за сутки. Возвращает строку для событий (пусто — уже был или выключен)."""
    if not on():
        return ""
    sd = Path(sd)
    day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    out = sd / "critic_daily" / f"{day}.md"
    if out.exists():
        return ""
    txt = facts(sd, day)
    note = ""
    if spent_today(sd) >= DAY_USD:
        ai, note = "", "бюджет разбора исчерпан — только числа"
    else:
        try:
            ai = (call or (lambda u: _claude(u, sd)))(txt)
        except Exception as e:  # noqa: BLE001
            ai, note = "", f"модель недоступна: {type(e).__name__}"
    out.parent.mkdir(parents=True, exist_ok=True)
    body = (f"# Разбор критика «прогноз → факт», {day}\n\n## Числа\n{txt}\n\n## Критик\n"
                   f"{ai or '(без ИИ: ' + note + ')'}\n")
    out.write_text(body, encoding="utf-8")
    try:
        (sd / "critic_daily.md").write_text(body, encoding="utf-8")   # последний — в выгрузку отчётов
    except OSError:
        pass
    first = (ai.splitlines() or [""])[0][:200] if ai else note
    return f"🔎 Критик: разбор «прогноз → факт» за {day} — {first}"
