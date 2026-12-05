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

Чтобы каждый доллар давал глубокую проверку (Станислав 03.12: «не сливать бюджет, смотреть глубоко»):
  • отсев кодом без ИИ: меньше CRITIC_TRIVIAL_LINES (15) строк кода — «техправка»; законы, видные в тексте
    разницы (CAP > 0,5, живые деньги, выключение защиты, ключ в коде), — кодом всегда, бесплатно;
  • полный контекст: разница, описание PR с таблицей history-gate, законы, настройки, реестр экспериментов,
    открытые PR других веток, живые цифры сервера (reports/latest: summary, regime_accuracy, checkup, efficiency);
  • второе мнение GPT только на крупные правки (≥ 150 строк кода или файлы риска, книги, настроек); расхождение
    вердиктов — флаг ⚠. Пробная неделя GPT до 10.12 (решение Станислава), потом итог «оставить или убрать»;
  • бюджет проверяющего слоя $2/сутки отдельно от $4 мозга: разбор «прогноз → факт» на сервере $0,5 (fcheck.py),
    правки в GitHub CRITIC_PR_DAY_USD $1,5 — по скрытым меткам в комментариях; не хватает — сначала отпадает GPT,
    потом Claude (пропуск с пометкой);
  • 04.12 порядок трат: повторный пуш — только новые изменения с последней проверенной головы (метка head);
    механика — не больше CRITIC_MECH_SHARE (50%) бюджета суток, остаток — резерв правкам торговли;
    без бюджета — серый пропуск: любая правка с зелёными тестами и history-gate вливается сама (правило
    Станислава 04.12); красная только при ослаблении законов риска, живых деньгах, опционах (hard_checks);
  • польза: метка critic-value в каждом комментарии; scripts/critic_value.py считает за неделю «реальных проблем
    на $» — замечание, после которого автор доработал PR.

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
GPT_MODELS = [m for m in os.getenv("CRITIC_GPT_MODEL", "gpt-5,gpt-4o").split(",") if m]
GPT_PRICE = {"gpt-5": (1.25 / 1e6, 10 / 1e6), "gpt-4o": (2.5 / 1e6, 10 / 1e6)}
DAY_USD = float(os.getenv("CRITIC_PR_DAY_USD", "1.5"))
TRIVIAL_LINES = int(os.getenv("CRITIC_TRIVIAL_LINES", "15"))
BIG_LINES = int(os.getenv("CRITIC_BIG_LINES", "150"))
# 04.12: за полдня бюджет ушёл на повторы одних и тех же PR (310 — 6 раз, 313 — 5) и механику. Теперь: повторный
# пуш проверяется только по новым изменениям с последней проверенной головы; механика берёт не больше MECH_SHARE
# бюджета суток, остаток — резерв правкам торговли; правка торговли без бюджета — красная проверка, а не тихий пропуск.
MECH_SHARE = float(os.getenv("CRITIC_MECH_SHARE", "0.5"))
# 04.12 правило Станислава («Да конечно», 03:20 UTC): без бюджета критика правки арены, учебного кошелька и механики
# с зелёными тестами и историей вливаются сами; ждут критика или Станислава только правила торговли ядра
# (основной счёт крипты и счёт акций) — эти файлы.
RISK_FILES = ("config/settings.env", "tradebot/crypto/regime_book.py", "tradebot/crypto/brain.py",
              "tradebot/crypto/crane.py", "tradebot/crypto/pilot.py", "tradebot/crypto/riskoffice.py",
              "tradebot/risk.py", "tradebot/crypto/engine.py", "tradebot/crypto/budget.py", "tradebot/crypto/codex.py")
CORE_FILES = RISK_FILES + ("tradebot/crypto/strategies.py", "tradebot/crypto/regime_desk.py",
                           "tradebot/crypto/booktilt.py", "scripts/run_crypto.py")
CORE_PREFIXES = ("tradebot/stocks/",)
LIVE_FILES = ["latest/summary.md", "latest/regime_accuracy.json", "latest/checkup.json", "latest/efficiency.json",
              "latest/book_perf.json", "latest/settings.md"]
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


def own_delta(delta: str, full: str) -> str:
    """05.12 аудитор (PR 510): повторная проверка брала prev..head, а после слияния main в ветку туда попадали чужие
    правки main (ложное 🔴 «ослабление EVENTS_DAY_STOP» из #512). Оставляем только строки ± дельты, которые есть
    в полной правке PR (base...head — она чужого main не содержит); заголовки файлов и хунков сохраняем."""
    added = {ln[1:] for ln in full.splitlines() if ln.startswith("+") and not ln.startswith("+++")}
    removed = {ln[1:] for ln in full.splitlines() if ln.startswith("-") and not ln.startswith("---")}
    out, kept = [], 0
    for ln in delta.splitlines():
        if ln.startswith(("+++", "---", "diff ", "@@", "index ")):
            out.append(ln)
        elif ln.startswith("+"):
            if ln[1:] in added:
                out.append(ln)
                kept += 1
        elif ln.startswith("-"):
            if ln[1:] in removed:
                out.append(ln)
                kept += 1
        else:
            out.append(ln)
    return "\n".join(out) + "\n" if kept else ""


def code_lines(d: str) -> tuple[int, list[str]]:
    """Сколько изменённых строк КОДА (без пустых строк и комментариев) и какие файлы правки."""
    n, files = 0, []
    for ln in d.splitlines():
        if ln.startswith("+++ b/"):
            files.append(ln[6:])
            continue
        if not ln.startswith(("+", "-")) or ln.startswith(("+++", "---")):
            continue
        t = ln[1:].strip()
        if not t or t.startswith("#"):
            continue
        n += 1
    return n, files


# 04.12 правило Станислава: без него не вливается только то, что ослабляет законы риска (стопы, −3% в день, риск
# сделки, потолок 50%), живые деньги и опционы. Ключи законов риска: больше значение — слабее закон.
RISK_KEYS = {"DAY_STOP": 0.03, "DAILY_LOSS": 0.03, "RISK_PER_TRADE": 0.01, "TRADE_RISK": 0.01, "GOLDEN_RISK": 0.02,
             "BASKET_DD": 0.15, "MAIN_DD_PAUSE": 0.20, "CAP": 0.5, "MAX_LEV": 4.0, "LEVERAGE": 4.0}


def _risk_key(name: str) -> str:
    return next((k for k in RISK_KEYS if name == k or name.startswith(k + "_") or name.endswith("_" + k)), "")


def hard_checks(d: str) -> list[str]:
    """Законы, которые видно прямо в тексте разницы, — кодом, без ИИ и бесплатно."""
    import re
    out = []
    old = {}
    for ln in d.splitlines():
        m = re.match(r"-\s*([A-Z][A-Z0-9_]*)\s*=\s*([0-9.]+)\s*$", ln)
        if m and not ln.startswith("---"):
            old[m.group(1)] = float(m.group(2))
    for ln in d.splitlines():
        if ln.startswith("+") and not ln.startswith("+++"):
            m = re.match(r"\+\s*([A-Z][A-Z0-9_]*)\s*=\s*([0-9.]+)\s*$", ln)
            k = _risk_key(m.group(1)) if m else ""
            if k:
                new, was = float(m.group(2)), old.get(m.group(1), RISK_KEYS[k])
                if new > was:
                    out.append(f"ослабление закона риска {m.group(1)}: {was:g} → {new:g} — только с «да» Станислава")
            if re.search(r"\b(OPTIONS?_TRADING|asset_class\s*=\s*[\"']?(us_)?option)", ln, re.I):
                out.append(f"опционы: «{ln[1:].strip()[:80]}» — только с «да» Станислава")
    for ln in d.splitlines():
        if not ln.startswith("+") or ln.startswith("+++"):
            continue
        ln = ln[1:]
        m = re.search(r"\bCAP\s*=\s*([0-9.]+)", ln)
        if m and float(m.group(1)) > 0.5:
            out.append(f"потолок стратегии CAP={m.group(1)} > 0,5 (закон #282)")
        if re.search(r"ALPACA_PAPER\s*=\s*false|LIVE_TRADING_CONFIRMED\s*=\s*yes|CRYPTO_MODE\s*=\s*live", ln):
            out.append(f"включение живых денег: «{ln.strip()[:80]}»")
        if re.search(r"(GOLDEN|STOP|BRAKE|CRANE)[A-Z_]*\s*=\s*(off|0)\s*$", ln.strip()):
            out.append(f"выключение защиты: «{ln.strip()[:80]}»")
        if re.search(r"(sk-ant-[A-Za-z0-9]|sk-[A-Za-z0-9]{30,}|AKIA[0-9A-Z]{12,})", ln):
            out.append("похоже на ключ в коде")
    return out


def live_metrics() -> str:
    """Живые цифры сервера из ветки reports (что модель делает прямо сейчас)."""
    try:
        git("fetch", "-q", "origin", "reports")
    except Exception:  # noqa: BLE001
        return "(ветка reports недоступна)"
    parts = []
    for f in LIVE_FILES:
        try:
            parts.append(f"--- {f} ---\n{git('show', f'origin/reports:{f}')[:6000]}")
        except Exception:  # noqa: BLE001
            continue
    return "\n".join(parts) or "(нет файлов)"


def spent_today(repo: str) -> float:
    """$ критика за сутки UTC — по скрытым меткам в комментариях PR (у CI нет своей памяти между запусками)."""
    import re
    if not repo:
        return 0.0
    day = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")
    tot, page = 0.0, 1
    try:
        while page <= 5:
            out = subprocess.run(["gh", "api", f"repos/{repo}/issues/comments?since={day}&per_page=100&page={page}",
                                  "--jq", ".[].body"], capture_output=True, text=True, timeout=60).stdout
            tot += sum(float(x) for x in re.findall(r'critic-value \{"usd": ([0-9.]+)', out))
            if out.count("\n") < 100:
                break
            page += 1
    except Exception:  # noqa: BLE001
        pass
    return tot


def _key(name: str) -> str:
    """04.12: ключ из секрета GitHub с пробелом/переводом строки/кавычками в конце давал «Illegal header value»
    (критик упал на PR 314). Чистим края; значение не печатаем никогда."""
    return (os.getenv(name) or "").strip().strip("\"'").strip()


def call_gpt(user: str) -> tuple[dict | None, float, str]:
    """Второе мнение другой модели (OpenAI) — тот же JSON. Нет ключа/модели — (None, 0, причина)."""
    key = _key("OPENAI_API_KEY")
    if not key:
        return None, 0.0, "нет ключа OpenAI"
    import requests
    for m in GPT_MODELS:
        try:
            r = requests.post("https://api.openai.com/v1/chat/completions", timeout=600,
                              headers={"Authorization": f"Bearer {key}"},
                              json={"model": m, "messages": [{"role": "system", "content": SYSTEM},
                                                             {"role": "user", "content": user}],
                                    "response_format": {"type": "json_schema", "json_schema": {
                                        "name": "verdict", "strict": True, "schema": SCHEMA}}})
            if r.status_code in (400, 404):
                continue
            r.raise_for_status()
            j = r.json()
            u = j.get("usage") or {}
            pi, po = GPT_PRICE.get(m, (5 / 1e6, 15 / 1e6))
            return (json.loads(j["choices"][0]["message"]["content"]),
                    u.get("prompt_tokens", 0) * pi + u.get("completion_tokens", 0) * po, m)
        except Exception as e:  # noqa: BLE001
            return None, 0.0, f"{m}: {type(e).__name__}"
    return None, 0.0, "модель GPT недоступна"


def value_mark(usd: float, verdicts: dict, issues: list, kind: str, gpt: list | None = None,
               gpt_usd: float = 0.0, head: str = "") -> str:
    def sev(xs):
        d: dict = {}
        for x in xs:
            d[x["severity"]] = d.get(x["severity"], 0) + 1
        return d
    return "<!-- critic-value " + json.dumps({"usd": round(usd, 4), "kind": kind, "verdicts": verdicts,
                                              "issues": sev(issues), "gpt_issues": sev(gpt or []),
                                              "gpt_usd": round(gpt_usd, 4), "head": head}, ensure_ascii=False) + " -->"


def build(d: str, body: str, laws: str, ctx: str = "", prs: str = "", live: str = "") -> str:
    shown = d[:MAX_CHARS]
    note = "" if len(d) <= MAX_CHARS else f"\n[показано {len(shown)} из {len(d)} символов разницы — проверь это]\n"
    return (f"<законы>\n{laws}\n</законы>\n\n<что_торгует_сейчас>\n{ctx or '(нет)'}\n</что_торгует_сейчас>\n\n"
            f"<открытые_PR_других_веток>\n{prs or '(нет данных)'}\n</открытые_PR_других_веток>\n\n"
            f"<живые_цифры_сервера>\n{live or '(нет)'}\n</живые_цифры_сервера>\n\n"
            f"<описание_автора>\n{body or '(описания нет)'}\n</описание_автора>\n\n"
            f"<разница_кода>{note}\n{shown}\n</разница_кода>")


def call(user: str) -> tuple[dict, float]:
    import anthropic
    msg = anthropic.Anthropic(api_key=_key("ANTHROPIC_API_KEY") or None).beta.messages.create(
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


def is_trade(files: list[str], n_code: int = 0) -> bool:
    """Правило торговли ядра (приоритет бюджета и красная проверка без него): основной счёт и акции.
    Арена, учебный кошелёк, отчёты и механика — нет, сколько бы строк ни было."""
    return any(f in CORE_FILES or f.startswith(CORE_PREFIXES) for f in files)


def last_head(repo: str, pr: str) -> str:
    """Голова, которую критик уже проверил ИИ в этом PR (по меткам), — чтобы повторный пуш не платил за всё заново."""
    import re
    if not (repo and pr):
        return ""
    try:
        out = subprocess.run(["gh", "api", f"repos/{repo}/issues/{pr}/comments?per_page=100", "--jq", ".[].body"],
                             capture_output=True, text=True, timeout=60).stdout
    except Exception:  # noqa: BLE001
        return ""
    heads = [h for usd, h in re.findall(r'critic-value \{"usd": ([0-9.]+).*?"head": "([0-9a-f]*)"', out)
             if float(usd) > 0 and h]
    return heads[-1] if heads else ""


def budget_gate(spent: float, est: float, trade: bool) -> tuple[bool, float]:
    """Можно ли звать ИИ: механика — только в своей доле суток, торговля — до конца бюджета. → (можно, осталось)."""
    cap = DAY_USD if trade else DAY_USD * MECH_SHARE
    left = cap - spent
    # запас ×1,3: параллельные проверки не видят расход друг друга (04.12 вышло $1,62 при лимите $1,5)
    return left >= est * 1.3, left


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
    repo = os.getenv("GITHUB_REPOSITORY", "")
    # в CI HEAD — коммит слияния с main, он меняется на каждый пуш; помним голову ветки PR
    head_sha = os.getenv("PR_HEAD_SHA") or git("rev-parse", a.head).strip()
    full_files = code_lines(d)[1]
    prev = last_head(repo, a.pr)
    delta_note = ""
    full_d = d
    if prev and prev != head_sha and subprocess.run(["git", "merge-base", "--is-ancestor", prev, head_sha],
                                                    capture_output=True).returncode == 0:
        nd = own_delta(git("diff", f"{prev}..{head_sha}", "--", *PATHS), d)
        delta_note = (f"ПОВТОРНАЯ ПРОВЕРКА: всё до {prev[:8]} уже проверено ИИ в этом PR. Ниже только новые "
                      f"изменения {prev[:8]}..{head_sha[:8]}; оценивай их и их связь с остальной правкой.\n\n")
        full_d, d = d, (nd if nd.strip() else "")
        if not d:
            print("новых изменений торговли с прошлой проверки нет — ИИ не нужен")
            return 0
    elif prev == head_sha:
        print("эта голова уже проверена — ИИ не нужен")
        return 0
    body = Path(a.body_file).read_text(encoding="utf-8") if a.body_file and Path(a.body_file).exists() else ""
    laws = "\n\n".join(Path(p).read_text(encoding="utf-8")[:20000] for p in LAWS_DOCS if Path(p).exists())
    cm = Path("CLAUDE.md").read_text(encoding="utf-8") if Path("CLAUDE.md").exists() else ""
    if "## Жёсткие правила" in cm:
        laws = cm[cm.index("## Жёсткие правила"):cm.index("## Структура")] + "\n\n" + laws
    ctx = "\n\n".join(f"{p}:\n" + "\n".join(Path(p).read_text(encoding="utf-8").splitlines()[-60:])
                       for p in CONTEXT_FILES if Path(p).exists())
    n_code, files = code_lines(d)
    hard = hard_checks(full_d if delta_note else d)     # законы — по всей правке PR, без чужого main
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    dest = out / f"{day}-pr{a.pr or 'local'}.md"
    head_md = ("### 🔴 Проверка кодом (без ИИ)\n" + "\n".join(f"- {h}" for h in hard) + "\n\n") if hard else ""
    if n_code < TRIVIAL_LINES and not hard:
        what = "новых строк кода с прошлой проверки" if delta_note else "строк кода"
        md = (f"## ⚪ ИИ-критик: техправка ({n_code} {what}), проверка кодом пройдена, ИИ не звали\n\n"
              + value_mark(0.0, {}, [], "техправка", head=head_sha))
        dest.write_text(md, encoding="utf-8")
        print(md)
        return 0
    user = delta_note + build(d, body, laws, ctx, open_prs(a.pr), live_metrics())
    big = n_code >= BIG_LINES or any(f in RISK_FILES for f in files)
    trade = is_trade(full_files, n_code)
    spent = spent_today(repo)
    est = len(user) / 2.5 * PRICE_IN + 4000 * PRICE_OUT
    ok, left = budget_gate(spent, est, trade)
    if a.dry_run:
        print(f"кода {n_code} строк, крупная: {big}, торговля: {trade}, запрос {len(user)} символов ≈ ${est:.2f}, "
              f"осталось ${left:.2f}")
        return 0
    if not ok:
        if hard:
            md = (head_md + f"## 🔴 Правка задевает законы риска / живые деньги / опционы, а ИИ не проверил: бюджет "
                  f"суток ${DAY_USD:g} исчерпан (потрачено ${spent:.2f}). Не вливать без «да» Станислава — "
                  "или перезапустить проверку после 00:00 UTC (Re-run в Actions).\n\n" + value_mark(0.0, {}, [], "бюджет-торговля"))
        else:
            who = "правило ядра" if trade else "арена/механика"
            md = (head_md + f"## ⚪ ИИ-критик пропущен ({who}): бюджет суток исчерпан. Законы риска проверены кодом — "
                  "ослаблений, живых денег и опционов нет. По правилу Станислава 04.12 с зелёными тестами и "
                  "history-gate вливается без критика и без карточки.\n\n" + value_mark(0.0, {}, [], "бюджет"))
        dest.write_text(md, encoding="utf-8")
        print(md)
        return 1 if hard else 0
    r, cost = call(user)
    verdicts = {"claude": r["verdict"]}
    issues = list(r["issues"])
    gpt_issues, gpt_usd = [], 0.0
    md = head_md + render(r, a.pr, cost)
    if big and left - cost >= est * 0.7:
        g, gc, gm = call_gpt(user)
        cost += gc
        gpt_usd = gc
        if g:
            verdicts["gpt"] = g["verdict"]
            gpt_issues = list(g["issues"])
            if g["verdict"] != r["verdict"]:
                md += (f"\n\n### ⚠ Расхождение: Claude — {r['verdict']}, GPT ({gm}) — {g['verdict']}. "
                       "Решает Центр или Станислав.")
            md += ("\n\n<details><summary>Второе мнение GPT</summary>\n\n"
                   + render(g, a.pr, gc).replace(f"Модель {MODEL}", f"Модель {gm}") + "\n</details>")
        else:
            md += f"\n\n_Второе мнение GPT не получено: {gm}._"
    elif big:
        md += "\n\n_Правка крупная, но на второе мнение GPT не хватило бюджета суток._"
    md += "\n\n" + value_mark(cost, verdicts, issues, "крупная" if big else "обычная", gpt_issues, gpt_usd,
                             head=head_sha)
    dest.write_text(md, encoding="utf-8")
    print(md)
    return 1 if ("ОТКЛОНИТЬ" in verdicts.values() or hard) else 0


if __name__ == "__main__":
    sys.exit(main())
