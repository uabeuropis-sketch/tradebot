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
CONTEXT_FILES = ["config/settings.env", "config/experiments.csv"]   # что сейчас торгует и какие правки уже идут

SYSTEM = """Ты — независимый валидатор моделей в торговой фирме (отдел model risk фонда, стандарт SR 11-7:
независимость от автора, проверка концепции, данных, реализации и результатов, постоянный надзор).
Автор правки — другая модель; ты не защищаешь её, а ищешь, почему её НЕЛЬЗЯ вливать. Каждое замечание: файл и
строка, сценарий потерь и число (доля, %/мес, $, сделки). Общие слова без числа не принимаются.

Пройди ВСЕ 8 разделов и по каждому поставь оценку:
1. Законы риска (жёстко): ни одна стратегия ядра > 50% капитала (#282); стоп у каждой позиции (стоп бота или
   «золотой» ≤ 2% капитала бота); риск сделки ≤ 1%; дневной −3% → пауза; просадка от пика: демо −20%, живые −15%;
   риск-офис и стоп-кран (капсула −5% вдвое, −7,5% закрыть) нельзя ослаблять; выходы мозг не блокирует; нет новых
   сделок против рынка (фильтр BTC и ширина), кроме рыночно-нейтральных и учебного кошелька; Т-2 (не против тренда
   монеты), С-5 (минус за 7 дней на 20+ сделках — новых входов нет); встречные позиции по одной монете запрещены;
   живые деньги — только с двумя флагами; ключи не в коде и не в логах.
2. Подгонка под историю: сколько новых параметров и порогов; почему именно эти числа; сравни IS и OOS из
   таблицы history-gate (улучшение только на одном окне или расхождение окон больше 2 раз — подгонка); выигрыш
   < 1%/мес — шум; есть ли проверка на строгом исполнении.
3. Подглядывание в будущее: свеча ещё не закрыта, цена из будущего, время в разных часовых поясах, факт раньше
   прогноза.
4. Доказательства: history-gate не хуже main больше 0,2%/мес на IS и OOS; двойник ≥ 6 ч и ≥ 30 сделок для
   правил основного; одно изменение правил на стратегию за 24 ч; строка в config/experiments.csv с датой проверки.
5. Загрузка и риск: как правка меняет долю капитала в работе (норма ≥ 90%), число сделок, плечо, перекос в одну
   сторону, концентрацию на монете (≤ 25%), просадку. Оцени числом или скажи, что числа нет.
6. Конфликты: пересечение с открытыми PR других веток (список дан), с действующими настройками (settings.env)
   и уже идущими экспериментами — какая правка перезапишет или обесценит другую, что проверить после слияния.
7. Цели: ухудшает ли правка хоть одну цель — доход 10%/мес, просадку, загрузку ≥ 90%, скорость реакции ≤ 1 мин,
   обучение мозга (журналы, разборы), надёжность службы (память, время цикла).
8. Механика: деление на ноль, пустые данные, перезапуск службы и состояние в файлах, исключения, которые
   глушат торговлю, скорость цикла, тесты на новое поведение.
Если доказательств нет — ДОРАБОТАТЬ, а не ПРОПУСТИТЬ. ОТКЛОНИТЬ — за нарушение закона риска, подглядывание в
будущее или ошибку, которая теряет деньги. Пиши по-русски, просто, без англицизмов."""

SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["ПРОПУСТИТЬ", "ДОРАБОТАТЬ", "ОТКЛОНИТЬ"]},
        "summary": {"type": "string"},
        "laws": {"type": "string"},
        "sections": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "grade": {"type": "string", "enum": ["ок", "риск", "нарушение", "нет данных"]},
            "numbers": {"type": "string"}},
            "required": ["name", "grade", "numbers"], "additionalProperties": False}},
        "issues": {"type": "array", "items": {"type": "object", "properties": {
            "severity": {"type": "string", "enum": ["закон", "деньги", "доказательства", "мелочь"]},
            "where": {"type": "string"}, "what": {"type": "string"}, "fix": {"type": "string"}},
            "required": ["severity", "where", "what", "fix"], "additionalProperties": False}},
        "evidence_ok": {"type": "boolean"},
    },
    "required": ["verdict", "summary", "laws", "sections", "issues", "evidence_ok"],
    "additionalProperties": False,
}


def git(*a: str) -> str:
    return subprocess.run(["git", *a], capture_output=True, text=True, check=True).stdout


def diff(base: str, head: str) -> str:
    return git("diff", f"{base}...{head}", "--", *PATHS)


def open_prs(pr: str) -> str:
    """Открытые PR других веток и их торговые файлы (для раздела «конфликты»). Без gh/токена — пусто."""
    repo = os.getenv("GITHUB_REPOSITORY", "")
    if not repo:
        return ""
    try:
        out = subprocess.run(["gh", "api", f"repos/{repo}/pulls?state=open&per_page=50", "--jq",
                              '.[] | "\\(.number)\\t\\(.title)"'], capture_output=True, text=True, timeout=60).stdout
        rows = []
        for ln in out.splitlines():
            n, _, title = ln.partition("\t")
            if n == str(pr):
                continue
            files = subprocess.run(["gh", "api", f"repos/{repo}/pulls/{n}/files?per_page=100", "--jq", ".[].filename"],
                                   capture_output=True, text=True, timeout=60).stdout.split()
            files = [f for f in files if any(f.startswith(x) for x in PATHS)]
            if files:
                rows.append(f"#{n} {title}: {', '.join(files)}")
        return "\n".join(rows)
    except Exception as e:  # noqa: BLE001
        return f"(список не получен: {e})"


def build(d: str, body: str, laws: str, ctx: str = "", prs: str = "") -> str:
    shown = d[:MAX_CHARS]
    note = "" if len(d) <= MAX_CHARS else f"\n[показано {len(shown)} из {len(d)} символов разницы — проверь это]\n"
    return (f"<законы>\n{laws}\n</законы>\n\n<что_торгует_сейчас>\n{ctx or '(нет)'}\n</что_торгует_сейчас>\n\n"
            f"<открытые_PR_других_веток>\n{prs or '(нет данных)'}\n</открытые_PR_других_веток>\n\n"
            f"<описание_автора>\n{body or '(описания нет)'}\n</описание_автора>\n\n"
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
             f"**Законы риска:** {r['laws']}", f"**Доказательств достаточно:** {'да' if r['evidence_ok'] else 'нет'}", "",
             "| раздел | оценка | цифры |", "|---|---|---|"]
    mark = {"ок": "✅", "риск": "🟡", "нарушение": "🔴", "нет данных": "⚪"}
    for x in r.get("sections", []):
        lines.append(f"| {x['name']} | {mark.get(x['grade'], '')} {x['grade']} | {x['numbers']} |")
    lines.append("")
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
    cm = Path("CLAUDE.md").read_text(encoding="utf-8") if Path("CLAUDE.md").exists() else ""
    if "## Жёсткие правила" in cm:
        laws = cm[cm.index("## Жёсткие правила"):cm.index("## Структура")] + "\n\n" + laws
    ctx = "\n\n".join(f"{p}:\n" + "\n".join(Path(p).read_text(encoding="utf-8").splitlines()[-60:])
                       for p in CONTEXT_FILES if Path(p).exists())
    user = build(d, body, laws, ctx, open_prs(a.pr))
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
