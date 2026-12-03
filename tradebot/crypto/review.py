"""Ежедневный разбор: сводка журнала сделок и решений мозга за сутки.

Без ключа: в Telegram приходит короткая сводка цифрами.
С ключом ANTHROPIC_API_KEY в .env: сводку дополнительно читает Claude и пишет разбор по-русски:
что бот делал странного, где правила сработали не так, какие гипотезы проверить.
Claude ничего не меняет в ботах сам: любые правки идут по docs/STRATEGY_PROCESS_RU.md.
"""
from __future__ import annotations

import csv
import os
from collections import Counter, defaultdict
from pathlib import Path

MODEL = os.getenv("REVIEW_MODEL", "claude-opus-5-5")

PROMPT = """Ты проверяешь работу торговых ботов на бумажном счёте (крипто-фьючерсы, плечо до 4x).
Ниже сводка за последние сутки: сделки по ботам, решения контролёра (одобрено/урезано/отклонено) и
последние записи журнала. Напиши разбор по-русски, коротко (до 15 строк), простыми словами для человека, который не трейдер:
1) всё ли работало по правилам; 2) что выглядит странно или похоже на ошибку кода (с примерами строк);
3) цена ошибок: самая дорогая сделка в % счёта, были ли повторы одной ошибки, нарушены ли пороги
(сделка ≤1% счёта, бот за день ≤2%, разворот BTC на 10% ≤5%); 4) 1–3 гипотезы, что стоит проверить на истории. Не советуй менять правила сразу: только «проверить».
Если всё спокойно, так и скажи в двух строках."""


def _rows(path: Path, since_iso: str) -> list[dict]:
    if not path.exists():
        return []
    with path.open() as f:
        return [r for r in csv.DictReader(f) if r.get("time_utc", "") >= since_iso]


def digest(state_dir: Path, since_iso: str) -> str:
    trades = _rows(state_dir / "journal.csv", since_iso)
    dec = _rows(state_dir / "decisions.csv", since_iso)
    lines = [f"Сутки с {since_iso[:16]} UTC: сделок {len(trades)}, решений мозга {len(dec)}."]
    by = defaultdict(lambda: [0, 0.0, 0.0])
    for r in trades:
        b = by[r["bot"]]
        b[0] += 1
        b[1] += float(r["realized_pnl"])
        b[2] += float(r["fee"])
    for bot, (n, pnl, fee) in sorted(by.items()):
        lines.append(f"  {bot}: сделок {n}, закрыто P&L {pnl:+.2f}, комиссии {fee:.2f}")
    verdicts = Counter(r["verdict"] for r in dec)
    lines.append("  мозг: " + ", ".join(f"{k} {v}" for k, v in verdicts.most_common()))
    why = Counter((r["bot"], r["why"].split(":")[0]) for r in dec if r["verdict"] in ("урезано", "отклонено"))
    # повторы одной заявки (бот шлёт её каждую минуту, пока места нет) считаем как «монето-часы простоя»
    idle = defaultdict(set)
    for r in dec:
        if r["verdict"] == "отклонено":
            idle[(r["bot"], r["why"].split(":")[0])].add((r["coin"], r["time_utc"][:13]))
    for (bot, w), n in why.most_common(6):
        hrs = idle.get((bot, w))
        if hrs and len(hrs) < n:
            coins = len({c for c, _ in hrs})
            lines.append(f"  {bot}: {w} — {coins} монет, {len(hrs)} монето-часов простоя (записей {n})")
        else:
            lines.append(f"  {bot}: {w} ×{n}")
    try:
        from .errcost import block
        lines.append(block(state_dir, since_iso))
    except Exception as e:  # noqa: BLE001 — разбор не должен падать из-за блока
        lines.append(f"  цена ошибок: не посчитано ({type(e).__name__})")
    tail = [r for r in dec if r["verdict"] != "выход"][-15:]
    if tail:
        lines.append("Последние заявки:")
        lines += [f"  {r['time_utc'][5:16]} {r['bot']} {r['coin']} {r['side']} ${float(r['asked_usd']):.0f}"
                  f" → {r['verdict']}: {r['why']} | {r['bot_basis']}" for r in tail]
    return "\n".join(lines)


def ai_review(text: str) -> str | None:
    """Разбор от Claude. None, если ключа нет или запрос не удался (боты от этого не зависят)."""
    if not os.getenv("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic
    except ImportError:
        return None
    try:
        client = anthropic.Anthropic()
        msg = client.beta.messages.create(
            model=MODEL, max_tokens=4000,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "medium"},
            system=PROMPT,
            messages=[{"role": "user", "content": text}],
        )
        from tradebot import llm_ledger
        llm_ledger.note("вечерний разбор", llm_ledger.OTHER, MODEL, getattr(msg, "usage", None))
        if msg.stop_reason == "refusal":
            return None
        return "".join(b.text for b in msg.content if b.type == "text").strip() or None
    except anthropic.APIConnectionError as e:
        print(f"ai review: нет связи ({type(e).__name__})", flush=True)
    except anthropic.APIStatusError as e:
        print(f"ai review: ошибка API {e.status_code}", flush=True)
    return None
