"""Выгрузка отчётов ботов в закрытый GitHub-репозиторий (с v1.6).

Раз в час (systemd-таймер tradebot-export.timer) копирует журнал сделок, решения мозга,
состояние счёта и короткую сводку в отдельный git-репозиторий и отправляет его на GitHub.
Так Claude видит результаты сам, без пересылки отчётов вручную.

Безопасность:
- копируются только файлы из белого списка (EXPORT_FILES), .env не копируется никогда;
- во всём выгружаемом тексте значения из .env и всё, похожее на токены/ключи, заменяется на ***;
- торговый процесс не трогается: выгрузка только читает папку state/crypto.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import repo_settings

EXPORT_FILES = ("journal.csv", "decisions.csv", "state.json",
                "chat.csv", "requests.csv", "feedback.csv", "survey.csv", "trades.csv", "questions.csv", "votes.csv",
                "features.csv", "virtual.csv", "oversight.json", "oversight.csv", "lookout.csv", "scenarios.json", "situations.csv", "dossiers.csv", "growth.csv", "brain_trust.json", "turn_shadows.csv", "turn_shadows.json", "execution.json", "heads.json", "checkup.json", "library.json", "audit.json", "audit.csv", "drills.json", "promises.json", "alert_queue.json", "roster.json", "scoreboard.json", "passport.json", "debate.csv", "fast_rules.json", "fast_log.csv", "plans.json", "pilot_log.csv", "think.csv", "think.json", "playbook_journal.csv", "chronicle.csv", "brain_reports.csv", "efficiency.csv", "efficiency.json", "center_feed.log", "fan.csv", "center_pack.json", "center_pack.md", "center_report.json", "directives.json", "brain_proc.json", "brain_calls.json", "mirror.json", "mirror_bybit.json", "mirror_bybit_orders.csv", "scout/pool.json", "scout/last.json", "speed.json", "benchmarks.json", "benchmarks_log.csv", "llm_ledger.csv", "kb_wallets.json", "kb_outcomes.json", "kb_hours.csv", "kb_decisions.csv", "kb_decide.json", "kb_live.json", "price_source.json", "regime_accuracy.json", "regime_log.csv", "book_perf.json", "honest.json", "pipeline.json", "utilization.json", "autocheck.json", "autocheck.md", "kb_select.json", "kb_tags.json", "wisdom_learned.json", "pessimist.csv", "pessimist.json", "pulse.json", "pulse_log.csv", "fast_bets.csv", "rights.json", "rights_log.csv", "exits.csv")   # переписка Telegram, заявки и отзывы партнёра (v1.11); features.csv — база признаков рынка (29.11)
# 03.12 (В-3…В-6, Е-1): данные как у фондов и качество исполнения — отдельной строкой, чтобы не спорить
# с другими ветками за длинный кортеж выше
EXPORT_FILES += ("altdata.json", "execq.csv")
EXPORT_FILES += ("checkup_inbox.csv",)   # 04.12 папка чекапа: тихие тревоги надзора
EXPORT_FILES += ("launch_watch.json",)   # 04.12 минутный сторож запуска модели
EXPORT_FILES += ("controller.json",)     # 05.12 контролёр модели: три уровня и срезы служб (controller.py)
EXPORT_FILES += ("rulebook.json", "fixes.csv")   # 04.12 живой свод правил: ворота жёстко/мягко по теням (rulebook.py)
# 04.12 капсула «фандинг и базис» (tradebot-carry): состояние книги, сделки, проверка демо Bybit
EXPORT_FILES += ("carry/status.json", "carry/trades.csv", "carry/probe.json",
                 "carry/exec.json", "carry/exec_orders.csv")
# 04.12 отдел опционов (tradebot/options): счёт, рынок, решения мозга, сделки, проверка доступности бирж
EXPORT_FILES += ("options/status.json", "options/market.json", "options/decisions.csv", "options/trades.csv",
                 "options/probe.json", "options/events.log", "options/bybit.json", "options/bybit_orders.csv")
EXPORT_FILES += ("hunt.json", "hunt_trades.csv")   # 04.12 разведка трендов и охотники лонг/шорт (папка арены)
EXPORT_FILES += ("events/events.json", "events/trades.csv", "events/calib.csv")   # 04.12 капсула событий Kalshi
EXPORT_FILES += ("kb/scam_cache.json",)   # 04.12 скам-фильтр: флаги токеномики (scamguard), проверка, что кэш живой
EXPORT_FILES += ("venues.json", "mirror_alpaca_only.json", "mirror_alpaca_only_orders.csv")   # 04.12 монеты «только Alpaca» в крипто-книге
# 03.12 (Д-1в): вечерний разбор «прогноз → факт» ИИ-критика
EXPORT_FILES += ("critic_daily.md",)
LOG_LINES = 400

# Telegram-токен, ключи Anthropic/OpenAI/GitHub, PEM-ключи, токен в адресе api.telegram.org/bot...
_PATTERNS = [
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"(api\.telegram\.org/bot)[^/\s]+"),
]
# Значения этих полей .env не секретны и нужны в отчёте как есть.
_PUBLIC_ENV = {"CRYPTO_MODE", "CRYPTO_LEVERAGE", "CRYPTO_PAPER_CAPITAL", "BRAKE_HALF_DD", "BRAKE_STOP_DD",
               "REPORT_HOUR_UTC", "REPORT_TIME_UTC", "FEEDBACK_TIME_UTC", "TRADE_ALERTS",
               "STALE_ALERT_MINUTES", "AI_DAILY_LIMIT", "ALPACA_PAPER", "LIVE_TRADING_CONFIRMED", "REPORTS_REPO",
               "BUDGET_S1", "BUDGET_S2", "BUDGET_S3", "BUDGET_S4", "BUDGET_S5",
               # Id партнёров, зрителей и группы нужны Claude для config/settings.env (Id владельца по-прежнему скрыт)
               "TELEGRAM_PARTNER_CHAT_IDS", "TELEGRAM_VIEWER_CHAT_IDS", "TELEGRAM_GROUP_CHAT_ID",
               "AUTO_UPDATE", "AUTO_UPDATE_LIVE"}


def env_secrets(env_file: Path) -> list[str]:
    """Значения из .env, которые нельзя выпускать наружу (всё, кроме явно публичных настроек)."""
    out = []
    if not env_file.exists():
        return out
    for line in env_file.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.split(" #")[0].strip().strip('"').strip("'")
        if (k in _PUBLIC_ENV or k in repo_settings.applied()) and not repo_settings.is_secret(k) or len(v) < 6:
            continue
        out.append(v)
    return sorted(set(out), key=len, reverse=True)


def scrub(text: str, secrets: list[str]) -> str:
    for s in secrets:
        text = text.replace(s, "***")
    for p in _PATTERNS:
        text = p.sub(lambda m: (m.group(1) + "***") if p.groups else "***", text)
    return text


def summary(state_dir: Path, now: float | None = None) -> str:
    """Короткая сводка для человека и для Claude: баланс, просадка, паузы, позиции, сутки сделок."""
    from .review import digest

    now = now or time.time()
    stamp = datetime.fromtimestamp(now, timezone.utc)
    lines = [f"# Сводка ботов, {stamp:%Y-%m-%d %H:%M} UTC", ""]
    f = state_dir / "state.json"
    if not f.exists():
        lines.append("Файла state.json нет: боты ещё не сохраняли состояние.")
        return "\n".join(lines)
    d = json.loads(f.read_text())
    eq = d.get("equity_log") or []
    # 05.12: живой баланс на момент сохранения; почасовая точка — запасной (она бывает часовой давности, и после правки
    # капиталов сводка показывала старый завышенный баланс выше пика)
    last = d.get("equity_now") or (eq[-1][1] if eq else None)
    peak = d.get("peak") or last
    age_min = (now - d.get("now", now)) / 60
    lines.append(f"- Состояние сохранено {age_min:.0f} мин назад" + ("  ⚠️ боты, похоже, стоят" if age_min > 30 else ""))
    if last is not None:
        dd = (last / peak - 1) * 100 if peak else 0.0
        day_ago = [v for t, v in eq if t <= d.get("now", now) - 86400]
        chg = f", за сутки {((last / day_ago[-1]) - 1) * 100:+.2f}%" if day_ago else ""
        lines.append(f"- Баланс ${last:,.2f}, пик ${max(peak, last):,.2f}, просадка от пика {min(dd, 0.0):.1f}%{chg}")
    procs = running_copies()
    if procs is not None:
        warn = "  ⚠️ должна быть ровно одна" if len(procs) != 1 else ""
        if not procs and age_min <= 5:            # 02.12 (Р-8): снимок попал на перезапуск службы (обновление)
            warn = "  (служба перезапускается: состояние свежее, проверю в следующем отчёте)"
        lines.append(f"- Запущено копий ботов: {len(procs)}" + warn)
    lines.append(f"- Плечо: множитель {d.get('mult')}, цель {d.get('lev_target')}, тормоз уровень {d.get('brake_level')}")
    paused = [k for k, v in (d.get("bot_paused") or {}).items() if v]
    lines.append(f"- Пауза всего: {'да' if d.get('paused') else 'нет'}; боты на паузе: {', '.join(paused) or 'нет'}")
    if d.get("book_key"):
        # 02.12 (Р-8): доли основного задаёт книга режимов; стратегия с долей 0 отдаёт свободный капитал подходящим
        try:
            from .regime_book import REGIME_NAMES, main_weights
            w = main_weights(d["book_key"])
            lines.append(f"- Книга режимов: рынок — {REGIME_NAMES.get(d['book_key'], d['book_key'])}, доли основного: "
                         + ", ".join(f"{b} {v:.0%}" for b, v in w.items()))
        except Exception:  # noqa: BLE001 — сводка не должна падать
            pass
    # 02.12 (Р-8): «капитал» в state — выданная сумма до прибыли/убытка; деньги бота = выдано + P&L − комиссии − фандинг
    lines += ["", "## Боты", "| бот | деньги бота (без открытых) | выдано | закрыто P&L | комиссии | фандинг | плюс/минус | позиции |",
              "|---|---|---|---|---|---|---|---|"]
    for b, s in (d.get("account") or {}).items():
        pos = ", ".join(f"{c} {'лонг' if p['qty'] > 0 else 'шорт'} {abs(p['qty']):.6g} по {p['avg']:.6g}"
                        for c, p in (s.get("positions") or {}).items()) or "—"
        own = s["capital"] + s["realized"] - s["fees"] - s["funding"]
        lines.append(f"| {b} | {own:,.2f} | {s['capital']:,.2f} | {s['realized']:+,.2f} | {s['fees']:,.2f} | {s['funding']:+,.2f} "
                     f"| {s.get('wins', 0)}/{s.get('losses', 0)} | {pos} |")
    since = (stamp - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    lines += ["", "## Сутки", "```", digest(state_dir, since), "```"]
    return "\n".join(lines)


def running_copies() -> list[str] | None:
    """Процессы run_crypto.py на сервере. None, если посмотреть нельзя (нет pgrep)."""
    try:
        r = subprocess.run(["pgrep", "-f", "scripts/run_crypto.py"], capture_output=True, text=True, timeout=10)
    except Exception:  # noqa: BLE001
        return None
    return [x for x in r.stdout.split() if x.strip() and x.strip() != str(os.getpid())]


def service_log(unit: str = "tradebot-crypto", n: int = LOG_LINES) -> str:
    try:
        r = subprocess.run(["journalctl", "-u", unit, "-n", str(n), "--no-pager", "-o", "short-iso"],
                           capture_output=True, text=True, timeout=60)
        return r.stdout or r.stderr or "(журнал службы пуст)"
    except Exception as e:  # noqa: BLE001 — нет journalctl на Маке/в тестах
        return f"(журнал службы недоступен: {type(e).__name__})"


def service_logs() -> str:
    """Журнал торговой службы + журнал сторожа (02.12: кто убивал службу — сторож или память, видно только по обоим)."""
    return (service_log() + "\n\n===== tradebot-sentinel (сторож) =====\n"
            + service_log("tradebot-sentinel", 150)
            + "\n\n===== tradebot-brain (мозг-процесс, 03.12) =====\n" + service_log("tradebot-brain", 150))


def server_status(env_file: Path) -> str:
    """Настройки (источник каждой) и версия кода на сервере. Значения секретов не показываются."""
    home = Path.home()
    deployed = (home / ".tradebot_deployed").read_text().strip()[:12] if (home / ".tradebot_deployed").exists() else "нет"
    bad = (home / ".tradebot_bad").read_text().split() if (home / ".tradebot_bad").exists() else []
    helper = Path("/usr/local/sbin/tradebot-apply-units").exists()
    keytool = Path("/usr/local/bin/tradebot-key").exists()
    return "\n".join([
        "# Сервер: версия и настройки", "",
        f"- Стоит версия: {deployed}; отклонённых версий: {len(bad)}",
        f"- Службы и таймеры из репозитория ставятся сами: {'да' if helper else 'нет (не выполнен tradebot-setup)'}",
        f"- Команда замены ключей tradebot-key: {'есть' if keytool else 'нет'}",
        "", "```", repo_settings.describe(env_file), "```"])


# 03.12: arena/dossiers.csv дорос до 101 МБ, GitHub отклонил весь отчёт (предел 100 МБ на файл) — 1,5 часа без отчётов.
# Один большой файл больше никогда не блокирует выгрузку: длинные журналы режем до хвоста, прочее крупное пропускаем.
EXPORT_MAX_BYTES = int(os.getenv("EXPORT_MAX_MB", "40")) * 1024 * 1024
GITHUB_HARD_BYTES = 95 * 1024 * 1024
TAIL_SUFFIXES = (".csv", ".log", ".txt", ".md")


def cap_text(text: str, name: str, limit: int | None = None) -> str | None:
    """Текст не больше limit байт: журнал (csv/log/txt/md) — заголовок + последние строки, остальное — None (пропуск)."""
    limit = EXPORT_MAX_BYTES if limit is None else limit
    data = text.encode("utf-8", errors="replace")
    if len(data) <= limit:
        return text
    if not name.endswith(TAIL_SUFFIXES):
        print(f"export: {name} {len(data) / 1e6:.1f} МБ — больше предела, пропущен", flush=True)
        return None
    head = text.split("\n", 1)[0] + "\n" if name.endswith(".csv") else ""
    keep = max(0, limit - len(head.encode()) - 8)
    tail = data[-keep:].decode("utf-8", errors="ignore") if keep else ""
    tail = tail.split("\n", 1)[1] if "\n" in tail else tail          # без обрезанной первой строки
    print(f"export: {name} {len(data) / 1e6:.1f} МБ — в отчёт только хвост {limit / 1e6:.0f} МБ", flush=True)
    return head + tail


def _put(path: Path, text: str, name: str) -> bool:
    t = cap_text(text, name)
    if t is None:
        if path.exists():
            path.unlink()
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(t)
    return True


def guard_sizes(repo: Path, limit: int | None = None) -> list[str]:
    """Последний рубеж перед git add: файл больше предела GitHub режем до хвоста (журналы) или убираем из отчёта."""
    limit = GITHUB_HARD_BYTES if limit is None else limit
    fixed = []
    for f in repo.rglob("*"):
        if ".git" in f.parts or not f.is_file() or f.stat().st_size <= limit:
            continue
        rel = str(f.relative_to(repo))
        t = cap_text(f.read_text(errors="replace"), rel, limit) if f.suffix in TAIL_SUFFIXES else None
        if t is None:
            f.unlink()
        else:
            f.write_text(t)
        fixed.append(rel)
    return fixed


def build(state_dir: Path, out_dir: Path, env_file: Path, log_text: str | None = None) -> list[str]:
    """Собирает папку latest/ в репозитории. Возвращает список записанных файлов."""
    secrets = env_secrets(env_file)
    dst = out_dir / "latest"
    dst.mkdir(parents=True, exist_ok=True)
    written = []
    for name in EXPORT_FILES:
        src = state_dir / name
        if src.exists() and _put(dst / name, scrub(src.read_text(errors="replace"), secrets), name):
            written.append(f"latest/{name}")
    for src in sorted(state_dir.glob("reset_*.json")):   # 04.12: доказательство обнуления счетов (reset.py)
        if _put(dst / src.name, scrub(src.read_text(errors="replace"), secrets), src.name):
            written.append(f"latest/{src.name}")
    arena = state_dir / "arena"                    # арена агрессивных ботов (с 28.11.2026), те же файлы
    if arena.is_dir():
        (dst / "arena").mkdir(exist_ok=True)
        for name in EXPORT_FILES:
            src = arena / name
            if src.exists() and _put(dst / "arena" / name, scrub(src.read_text(errors="replace"), secrets), name):
                written.append(f"latest/arena/{name}")
    stocks = state_dir / "stocks"                  # боты на акциях, бумага Alpaca (с 29.11.2026)
    if stocks.is_dir():
        (dst / "stocks").mkdir(exist_ok=True)
        # 01.12: решения мозга, планы, тени и база сделок с разборами — как у крипты (общий каркас, docs/MARKETS_RU.md)
        for name in ("state.json", "trades.csv", "decisions.csv", "plans.json", "shadows.csv",
                     "tradedb/index.csv", "tradedb/lessons.csv", "epoch.json"):
            src = stocks / name
            if src.exists() and _put(dst / "stocks" / name, scrub(src.read_text(errors="replace"), secrets), name):
                written.append(f"latest/stocks/{name}")
    (dst / "summary.md").write_text(scrub(summary(state_dir), secrets))
    written.append("latest/summary.md")
    (dst / "settings.md").write_text(scrub(server_status(env_file), secrets))   # v1.16: что откуда взято, без секретов
    written.append("latest/settings.md")
    written += copy_tradedb(state_dir, out_dir)
    from .braindb import backup                    # единая база мозга: копия вне сервера (30.11)
    try:
        written += backup(state_dir, out_dir)
    except Exception as e:  # noqa: BLE001
        print(f"brain backup failed: {type(e).__name__}", flush=True)
    ulog = Path.home() / ".tradebot_update_log"    # попытки самообновления с хвостом ошибок (01.12)
    if ulog.exists():
        (dst / "update_log.txt").write_text(scrub(ulog.read_text(errors="replace"), secrets))
        written.append("latest/update_log.txt")
    if log_text is not None:
        (dst / "service_log.txt").write_text(scrub(log_text, secrets))
        written.append("latest/service_log.txt")
    (out_dir / "README.md").write_text(
        "# Отчёты торговых ботов (paper)\n\nОбновляется сервером раз в час. Ключей и .env здесь нет.\n"
        "- `latest/summary.md` — сводка\n- `latest/journal.csv` — сделки\n- `latest/decisions.csv` — решения мозга\n"
        "- `latest/chat.csv` — переписка с ботом в Telegram, `latest/requests.csv` — заявки партнёра, "
        "`latest/feedback.csv` — его вечерние отзывы, `latest/survey.csv` — его ответы о стратегиях\n"
        "- `latest/state.json` — состояние счёта\n- `latest/service_log.txt` — последние строки журнала службы\n"
        "- `tradedb/{main,arena}/` — база закрытых сделок: `index.csv` (строка на сделку) и `ГГГГ-ММ/<№>.json` "
        "(исполнения, причины, слово мозга, свечи до и после, контекст рынка, разбор с уроком), `<№>.png` — картинка, "
        "`lessons.csv` — урок по каждой сделке (сразу и через 24 ч), `reviews.csv` — рапорты отделов и сводка мозга, "
        "`knowledge.json` — база знаний бот × режим, `playbook.json` — карта «режим → боты», `coins.json` — база поведения монет (арена)\n"
        "- `learn/{main,arena}/` — ученик: разрез по обстановке, правила, выходы, гипотезы, конспект `notes.md`\n"
        "- `exam/` — воскресный экзамен ботов на кризисах истории: `latest.json`, динамика `history.json`\n"
        "- `lab/` — отдел развития: ночные прогоны вариантов на истории `ГГГГ-ММ-ДД.md`, кандидаты `candidates.json`\n"
        "- `brain/` — единая база мозга `brain.db.gz` (SQLite), реестр гипотез `hypotheses.csv`, журнал обучения `lessons.md`\n"
        "- `council/` — совет Центра принятия решений: доклады отделов и решение за каждый день, `council.json`\n")
    (out_dir / ".gitignore").write_text(".env\n*.env\n*.pem\nid_*\n")
    return written


def copy_tradedb(state_dir: Path, out_dir: Path) -> list[str]:
    """База закрытых сделок (tradedb.py), выводы ученика (learn.py) и журнал совета (council.py) копятся в отчётах:
    копируем только новые и изменённые файлы."""
    import shutil
    written = []
    pairs = [("tradedb/main", state_dir / "tradedb"), ("tradedb/arena", state_dir / "arena" / "tradedb"),
             ("learn/main", state_dir / "learn"), ("learn/arena", state_dir / "arena" / "learn"),
             ("council", state_dir / "arena" / "council"), ("lab", state_dir / "arena" / "lab"),
             ("exam", state_dir / "arena" / "exam"),    # воскресный экзамен ботов (30.11)
             ("journal/main", state_dir / "journal"), ("journal/arena", state_dir / "arena" / "journal"),   # обоснования мозга (01.12)
             ("feed", state_dir / "feed")]   # 02.12 архив дня: сделки и подробные отчёты отделов, ушедшие из группы
    for name, src in pairs:
        if not src.is_dir():
            continue
        for f in src.rglob("*"):
            if not f.is_file() or f.suffix not in (".json", ".png", ".csv", ".md"):
                continue
            to = out_dir / name / f.relative_to(src)
            st = f.stat()
            if to.exists() and to.stat().st_size == st.st_size and to.stat().st_mtime >= st.st_mtime:
                continue
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, to)
            written.append(str(to.relative_to(out_dir)))
    cj = state_dir / "arena" / "council.json"
    if cj.exists():
        (out_dir / "council").mkdir(parents=True, exist_ok=True)
        shutil.copy2(cj, out_dir / "council" / "council.json")
        written.append("council/council.json")
    return written


MARKET = {"1h": (3600, 365 * 86400, None), "1m": (60, 3 * 86400, 3 * 86400)}  # шаг, глубина первой загрузки, хранить


def update_market(out_dir: Path, coins: list[str], mkt=None, now: int | None = None, hourly_only: list[str] = ()) -> str:
    """Свечи с Coinbase для проверки улучшений на свежих данных (с v1.8): market/1h/*.csv копятся с запасом
    в год, market/1m/*.csv — последние 3 дня. Догружается только новое, ошибка сети выгрузку не ломает."""
    import csv

    if mkt is None:
        from .market import CoinbaseMarket
        mkt = CoinbaseMarket()
    now = int(now or time.time())
    done, errs = 0, []
    for name, (sec, depth, keep) in MARKET.items():
        d = out_dir / "market" / name
        d.mkdir(parents=True, exist_ok=True)
        end = now - now % sec
        for c in list(coins) + (list(hourly_only) if name == "1h" else []):   # минутки — только основным монетам
            f = d / f"{c}.csv"
            rows = {}
            if f.exists():
                with f.open() as fh:
                    for r in csv.reader(fh):
                        if r and r[0] != "t":
                            rows[int(r[0])] = r
            start = (max(rows) + sec) if rows else end - depth
            try:
                for b in mkt.candles(c, sec, start, end):
                    if b.t < end:
                        rows[b.t] = [str(b.t), f"{b.open:.10g}", f"{b.high:.10g}", f"{b.low:.10g}", f"{b.close:.10g}"]
            except Exception as e:  # noqa: BLE001
                errs.append(f"{name} {c}: {type(e).__name__}")
            if keep:
                rows = {t: r for t, r in rows.items() if t >= end - keep}
            with f.open("w", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["t", "open", "high", "low", "close"])
                w.writerows(rows[t] for t in sorted(rows))
            done += 1
    return f"свечи: {done} файлов" + (f", ошибки: {', '.join(errs)}" if errs else "")


# 02.12: сервер 1 ГБ без подкачки; в 04:57, 05:58 и 06:58 UTC — ровно во время часовой выгрузки — ядро убивало по
# нехватке памяти торговую службу (самый большой процесс). git при push/gc упаковывает объекты в несколько потоков
# с окном без предела. Ограничиваем упаковку: один поток, окно и кэш дельт в мегабайтах, большие файлы без дельт.
GIT_LOW_MEM = ("-c", "pack.threads=1", "-c", "pack.windowMemory=32m", "-c", "pack.deltaCacheSize=8m",
               "-c", "core.bigFileThreshold=4m", "-c", "core.packedGitLimit=64m", "-c", "core.packedGitWindowSize=16m")


def _git(repo: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *GIT_LOW_MEM, "-C", str(repo), *args], capture_output=True, text=True, env=env,
                          timeout=300)


def push(repo: Path, remote: str, key: Path | None, branch: str = "reports") -> str:
    """Отправляет папку в ветку `branch` (по умолчанию reports; код живёт в main и сюда не смешивается)."""
    env = git_env(key)
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        _git(repo, "init", "-q", "-b", branch)
        _git(repo, "config", "user.name", "tradebot-server")
        _git(repo, "config", "user.email", "tradebot@localhost")
        _git(repo, "remote", "add", "origin", remote)
        if _git(repo, "fetch", "-q", "origin", branch, env=env).returncode == 0:
            _git(repo, "reset", "-q", "--soft", f"origin/{branch}")
    _git(repo, "remote", "set-url", "origin", remote)
    for rel in guard_sizes(repo):
        print(f"export: {rel} больше предела GitHub — урезан или убран", flush=True)
    stuck = _ahead(repo, branch, env)
    if stuck:   # 03.12: прошлые выгрузки не ушли (в них мог остаться файл >100 МБ) — не шлём их историю заново,
        _git(repo, "reset", "-q", "--soft", f"origin/{branch}")   # а сворачиваем в один коммит: быстро и без старых блобов
        print(f"export: {stuck} неотправленных коммитов свёрнуто в один", flush=True)
    _git(repo, "add", "-A")
    if _git(repo, "diff", "--cached", "--quiet").returncode == 0:
        return "нет изменений"
    _git(repo, "commit", "-q", "-m", f"отчёт {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC")
    r = _git(repo, "push", "-q", "origin", f"HEAD:{branch}", env=env)
    if r.returncode == 0:
        return "отправлено"
    # 03.12: отказ (большой файл в неотправленном коммите, переезд сервера, чужой коммит в ветке) — не копим
    # отказы час за часом: все неотправленные коммиты сворачиваем в один поверх ветки на GitHub и шлём заново.
    first = scrub(r.stderr.strip()[-300:], [])
    if _git(repo, "fetch", "-q", "origin", branch, env=env).returncode != 0:
        raise RuntimeError("git push не удался: " + first)
    _git(repo, "reset", "-q", "--soft", f"origin/{branch}")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"отчёт {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC (после отказа)")
    r = _git(repo, "push", "-q", "origin", f"HEAD:{branch}", env=env)
    if r.returncode != 0:
        raise RuntimeError("git push не удался: " + scrub(r.stderr.strip()[-500:], []))
    return "отправлено (неотправленные коммиты свёрнуты в один после отказа: " + first[-120:] + ")"


def _ahead(repo: Path, branch: str, env: dict) -> int:
    """Сколько локальных коммитов ещё не на GitHub (по последнему известному origin/<ветка>)."""
    r = _git(repo, "rev-list", "--count", f"origin/{branch}..HEAD")
    try:
        return int(r.stdout.strip()) if r.returncode == 0 else 0
    except ValueError:
        return 0


def git_env(key: Path | None) -> dict:
    env = dict(os.environ)
    if key:
        env["GIT_SSH_COMMAND"] = f"ssh -i {key} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
    return env


INBOX_BRANCH = "inbox"


def push_inbox(work: Path, remote: str, key: Path | None, name: str, text: str) -> str:
    """Вопрос в Центр принятия решений: файл inbox/<name>.md в ветку inbox.
    На этой ветке GitHub Action пишет комментарий в черновой PR «Входящие», и поток Claude просыпается сразу,
    без ожидания часовой выгрузки. Секреты из текста вычищаются."""
    env = git_env(key)
    if not (work / ".git").exists():
        work.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["git", *GIT_LOW_MEM, "clone", "-q", "--depth", "3", "--branch", INBOX_BRANCH, remote, str(work)],
                           capture_output=True, text=True, env=env, timeout=300)
        if r.returncode != 0:
            raise RuntimeError("git clone inbox не удался: " + scrub(r.stderr.strip()[-300:], []))
        _git(work, "config", "user.name", "tradebot-server")
        _git(work, "config", "user.email", "tradebot@localhost")
    _git(work, "remote", "set-url", "origin", remote)
    _git(work, "fetch", "-q", "--depth", "3", "origin", INBOX_BRANCH, env=env)
    _git(work, "reset", "-q", "--hard", f"origin/{INBOX_BRANCH}")
    f = work / "inbox" / f"{name}.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(scrub(text, env_secrets(Path(__file__).resolve().parents[2] / ".env")) + "\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", f"вопрос {name}")
    r = _git(work, "push", "-q", "origin", f"HEAD:{INBOX_BRANCH}", env=env)
    if r.returncode != 0:
        raise RuntimeError("git push inbox не удался: " + scrub(r.stderr.strip()[-300:], []))
    return "отправлено"
