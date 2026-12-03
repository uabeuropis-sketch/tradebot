"""Независимый ИИ-критик правок торговли (03.12, план «до фондов», пункт Д-1).

Как у фондов (стандарт проверки моделей SR 11-7): модель проверяет не автор, а независимая сторона. Автор правки —
Claude-сессия; критик — отдельный вызов модели с ролью скептика-валидатора, который видит только разницу кода,
описание PR (таблицу проверки на истории, цифры двойника) и свод законов риска, но не рассуждения автора.

Что проверяет: не нарушает ли правка законы (ни одна стратегия ядра > 50%, стоп у каждой позиции, риск-офис,
сделка ≤ 1%, дневной −3%, нет сделок против рынка), нет ли подглядывания в будущее, хватает ли выборки (≥30 сделок,
≥6 ч двойника), не подгонка ли под историю, есть ли откат и строка в config/experiments.csv. Вердикт:
ПРОПУСТИТЬ / ДОРАБОТАТЬ / ОТКЛОНИТЬ + список замечаний. «ОТКЛОНИТЬ» — красная проверка PR (вливание только
после ответа на замечания или «да» Станислава).

Включение: секрет ANTHROPIC_API_KEY в GitHub (workflow critic.yml); выключатель — переменная CRITIC=off.
Расход: модель CRITIC_MODEL (по умолчанию claude-opus-5-5, $4/$20 за 1 млн токенов); один разбор ≈ 25–40 тыс.
токенов на входе и ≈ 2–3 тыс. на выходе ≈ $0,15–0,25. Разница больше CRITIC_MAX_CHARS не режется молча —
критик получает её начало и явную пометку «показано X из Y», а в вердикте это замечание.

    python scripts/critic.py --base origin/main --head HEAD [--pr 123] [--body-file pr.md] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

PATHS = ["tradebot/crypto", "tradebot/desk", "config/settings.env", "scripts/run_crypto.py", "tradebot/stocks"]
MODEL = os.getenv("CRITIC_MODEL", "claude-opus-5-5")
MAX_CHARS = int(os.getenv("CRITIC_MAX_CHARS", "120000"))
PRICE_IN, PRICE_OUT = 4 / 1e6, 20 / 1e6
LAWS_DOCS = ["docs/CODEX_RU.md", "docs/STRATEGY_PROCESS_RU.md"]

SYSTEM = """Ты — независимый валидатор моделей в торговой фирме (как отдел model risk в фонде по стандарту SR 11-7).
Тебе дают правку кода торговой системы, описание правки от автора и законы риска. Ты не автор и не защищаешь правку:
твоя задача — найти, почему её НЕЛЬЗЯ вливать. Будь конкретен: файл, строка, сценарий потерь.

Проверь по пунктам:
1. Законы риска: ни одна стратегия ядра не больше 50% капитала; у каждой позиции стоп (бота или «золотой»);
   сделка ≤ 1% риска; дневной убыток −3% → пауза; просадка от пика (демо −20%, живые −15%); риск-офис и стоп-кран
   нельзя ослаблять; выходы мозг не блокирует; нет новых сделок против рынка (кроме нейтральных и учебного кошелька);
   живые деньги — только с двумя флагами.
2. Подглядывание в будущее (look-ahead), утечки данных, ошибки времени и часовых свечей.
3. Доказательства: проверка на истории (IS и OOS) не хуже main больше 0,2%/мес; двойник ≥ 6 ч и ≥ 30 сделок;
   выигрыш < 1%/мес — шум; подгонка порогов под историю.
4. Откат: есть ли выключатель и строка в config/experiments.csv с датой проверки вперёд.
5. Механика: деление на ноль, пустые данные, перезапуск службы, состояние в файлах, скорость цикла.
Если доказательств нет — так и скажи, это ДОРАБОТАТЬ, а не ПРОПУСТИТЬ.
ОТКЛОНИТЬ — только за нарушение закона риска, подглядывание в будущее или ошибку, которая теряет деньги.
Пиши по-русски, просто, без англицизмов."""

SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["ПРОПУСТИТЬ", "ДОРАБОТАТЬ", "ОТКЛОНИТЬ"]},
        "summary": {"type": "string"},
        "laws": {"type": "string"},
        "issues": {"type": "array", "items": {"type": "object", "properties": {
            "severity": {"type": "string", "enum": ["закон", "деньги", "доказательства", "мелочь"]},
            "where": {"type": "string"}, "what": {"type": "string"}, "fix": {"type": "string"}},
            "required": ["severity", "where", "what", "fix"], "additionalProperties": False}},
        "evidence_ok": {"type": "boolean"},
    },
    "required": ["verdict", "summary", "laws", "issues", "evidence_ok"],
    "additionalProperties": False,
}


def git(*a: str) -> str:
    return subprocess.run(["git", *a], capture_output=True, text=True, check=True).stdout


def diff(base: str, head: str) -> str:
    return git("diff", f"{base}...{head}", "--", *PATHS)


def build(d: str, body: str, laws: str) -> str:
    shown = d[:MAX_CHARS]
    note = "" if len(d) <= MAX_CHARS else f"\n[показано {len(shown)} из {len(d)} символов разницы — проверь это]\n"
    return (f"<законы>\n{laws}\n</законы>\n\n<описание_автора>\n{body or '(описания нет)'}\n</описание_автора>\n\n"
            f"<разница_кода>{note}\n{shown}\n</разница_кода>")


def call(user: str) -> tuple[dict, float]:
    import anthropic
    msg = anthropic.Anthropic().beta.messages.create(
        model=MODEL, max_tokens=16000, system=SYSTEM, output_config={"effort": "high", "format": {
            "type": "json_schema", "schema": SCHEMA}},
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        messages=[{"role": "user", "content": user}])
    if msg.stop_reason == "refusal":
        raise RuntimeError("критик отказался отвечать")
    text = next(b.text for b in msg.content if b.type == "text")
    u = msg.usage
    return json.loads(text), (u.input_tokens or 0) * PRICE_IN + (u.output_tokens or 0) * PRICE_OUT


def render(r: dict, pr: str, cost: float) -> str:
    icon = {"ПРОПУСТИТЬ": "✅", "ДОРАБОТАТЬ": "🟡", "ОТКЛОНИТЬ": "🔴"}[r["verdict"]]
    lines = [f"## {icon} ИИ-критик: {r['verdict']}" + (f" (PR #{pr})" if pr else ""), "", r["summary"], "",
             f"**Законы риска:** {r['laws']}", f"**Доказательств достаточно:** {'да' if r['evidence_ok'] else 'нет'}", ""]
    for i, x in enumerate(r["issues"], 1):
        lines.append(f"{i}. [{x['severity']}] `{x['where']}` — {x['what']} → {x['fix']}")
    lines += ["", f"_Модель {MODEL}, расход ≈ ${cost:.2f}. Критик независим от автора правки (Д-1 плана «до фондов»)._"]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--pr", default="")
    ap.add_argument("--body-file", default="")
    ap.add_argument("--out", default="critic")
    ap.add_argument("--dry-run", action="store_true", help="собрать запрос без вызова модели")
    a = ap.parse_args()
    d = diff(a.base, a.head)
    if not d.strip():
        print("правок торговли нет — критик не нужен")
        return 0
    body = Path(a.body_file).read_text(encoding="utf-8") if a.body_file and Path(a.body_file).exists() else ""
    laws = "\n\n".join(Path(p).read_text(encoding="utf-8")[:20000] for p in LAWS_DOCS if Path(p).exists())
    user = build(d, body, laws)
    if a.dry_run:
        print(f"запрос: {len(user)} символов ≈ {len(user) // 3} токенов, ≈ ${len(user) / 3 * PRICE_IN + 3000 * PRICE_OUT:.2f}")
        return 0
    r, cost = call(user)
    md = render(r, a.pr, cost)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    (out / f"{day}-pr{a.pr or 'local'}.md").write_text(md, encoding="utf-8")
    print(md)
    return 1 if r["verdict"] == "ОТКЛОНИТЬ" else 0


if __name__ == "__main__":
    sys.exit(main())
