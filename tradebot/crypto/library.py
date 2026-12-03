"""Библиотека данных модели (01.12.2026, Станислав: «больше папок, больше полок, но чтобы данные не мешались,
не было шума; данные по рискам в одной папке, по закрытиям в другой, по мозгу в третьей… мозг получает уже
обработанное, а ты при конфликте можешь проверить данные напрямую»).

Как устроено (так делают отделы данных в крупных фондах: каталог + владелец + метки + проверка качества):
  • ПОЛКИ — каждый файл модели приписан ровно к одной полке (рынок, заявки и сделки, решения мозга, риск, обучение,
    тени и эксперименты, экзамены и табели, надзор и дежурство, люди и переписка). У файла есть отдел-владелец,
    описание и обязательные метки (колонки), по которым его связывают с остальными.
  • Файлы физически НЕ переносим: десятки модулей и сервер пишут их по старым путям, перенос сломал бы торговлю ради
    красоты. Полки — это каталог поверх файлов (library.json) и порядок в отчётах.
  • ЕДИНЫЕ МЕТКИ: номер сделки (id: 123 / А-123), номер решения мозга (М-ДДММ-ЧЧММ-бот-монета, на арене АМ-…),
    бот, монета, время UTC. По любой из них /case собирает всё, что о ней знает модель, со всех полок.
  • ЦЕЛОСТНОСТЬ раз в час (чекап): файл читается, обязательные метки на месте, номера сделок не задваиваются,
    файл свежий. Битый файл или пропавшая метка — вызов Центра.
  • БЭКАП раз в сутки: все таблицы и базы в один архив, хранится 7 последних дней.
Мозг сюда не ходит: он получает только обработанные справки (advisor) и сводки начальников отделов (heads.py).
Схема — docs/DATA_LIBRARY_RU.md.
"""
from __future__ import annotations

import csv
import json
import re
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path

# полка -> [(файл, книга, отдел-владелец, что лежит, обязательные метки, свежесть в часах или None)]
# книга: "осн" — state/crypto, "арена" — state/crypto/arena, "оба"
SHELVES: dict[str, list[tuple]] = {
    "1. Рынок и признаки": [
        ("features.csv", "осн", "Отдел режима рынка", "признаки рынка раз в час: тренд, RSI, фандинг, ширина", ["time_utc"], 3),
        ("tradedb/coins.json", "арена", "Отдел развития", "поведение монет арены", [], 30),
        ("altdata.json", "осн", "Отдел данных", "данные как у фондов раз в час: потоки ETF, ликвидации, перекос, "
         "кошельки лучших, макро", [], 3),
        ("kb_wallets.json", "осн", "Отдел разведки", "лучшие кошельки Hyperliquid и их позиции раз в час", [], 3),
    ],
    "2. Заявки и сделки": [
        ("trades.csv", "оба", "Отдел исполнения", "каждое исполнение: номер сделки, цена, комиссия, решение мозга",
         ["id", "time_utc", "bot", "coin", "action", "brain"], None),
        ("tradedb/index.csv", "оба", "Центр обучения", "закрытые сделки с контекстом (одна строка на позицию)",
         ["id", "close_utc", "bot", "coin", "side", "pnl"], None),
        ("execution.json", "осн", "Отдел исполнения", "цена исполнения за 7 дней", [], 30),
        ("execq.csv", "оба", "Отдел исполнения", "качество исполнения каждой сделки: мейкер, проскальзывание, комиссия",
         ["id", "time_utc", "bot", "coin", "maker", "slip_bps"], None),
        ("journal.csv", "оба", "Мозг", "журнал событий счёта", [], None),
    ],
    "3. Решения мозга": [
        ("decisions.csv", "оба", "Мозг", "каждая заявка бота: одобрено / урезано / отклонено и почему",
         ["time_utc", "bot", "coin", "verdict", "why"], None),
        ("dossiers.csv", "оба", "Мозг", "справки перед входом: номер решения, отчёты обучения и риска, обоснование",
         ["time_utc", "bot", "coin", "decision_id", "reasoning"], None),
        ("brain_trust.json", "оба", "Мозг", "сверка решений с итогом: точность каждого источника", [], None),
        ("virtual.csv", "оба", "Мозг", "виртуальные сделки по отказам: был ли отказ прав", ["time_utc", "bot", "coin", "right"], None),
    ],
    "4. Риск": [
        ("risk.csv", "осн", "Риск-офис", "снимок риска раз в час: экспозиция, перекос, стресс BTC ±10%",
         ["time_utc", "book", "gross_x", "net_pct"], 2),
        ("scenarios.json", "осн", "Риск-офис", "2000 сценариев на сутки, худшие 5%", [], 2),
        ("situations.csv", "осн", "Риск-офис", "книга ситуаций: что сейчас и отработанная реакция", [], 2),
        ("lookout.csv", "осн", "Дежурная часть", "дозор: застряли против рынка", ["time_utc", "kind"], None),
    ],
    "5. Обучение": [
        ("learn/stats.csv", "оба", "Центр обучения", "ученик: итоги по обстановке", [], 30),
        ("tradedb/reviews.csv", "оба", "Отделы-аналитики", "рапорты 6 отделов по каждой сделке", ["id", "bot", "coin"], None),
        ("tradedb/lessons.csv", "оба", "Разборы сделок", "урок по каждой сделке", ["id", "stage"], None),
        ("tradedb/inquest.csv", "оба", "Разборы сделок", "разбор причин каждой сделки: шанс на плюс, отдел, обрыв, "
         "что надо было сделать", ["id", "close_utc", "bot", "base", "coin", "decision_id", "regime", "dept", "break",
                                   "cause"], None),
        ("tradedb/inquest_proposals.csv", "оба", "Разборы сделок", "повторы причин с проверкой на истории",
         ["time_utc", "base", "cause"], None),
        ("audit.csv", "осн", "Разборы сделок", "ревизия всех сделок за сутки: независимый пересчёт и расхождения",
         ["book", "id", "net", "problems"], 30),
        ("brain.db", "осн", "Центр обучения", "единая база мозга (SQLite)", [], 30),
        ("tradedb/knowledge.json", "арена", "Отделы-аналитики", "база знаний бот × режим", [], None),
    ],
    "6. Тени и эксперименты": [
        ("lab/candidates.json", "арена", "Отдел развития", "кандидаты отдела развития за ночь", [], 30),
        ("turn_shadows.csv", "осн", "Риск-офис", "тени разворота: 24 ветки на каждый разворот", [], None),
        ("lab/twins.json", "арена", "Отдел развития", "двойники ботов на арене", [], None),
    ],
    "7. Экзамены и табели": [
        ("exam/latest.json", "арена", "Экзаменационная комиссия", "последний экзамен на кризисах", [], None),
        ("growth.csv", "осн", "Экзаменационная комиссия", "табель роста отделов", ["day", "dept", "metric", "value"], 30),
        ("heads.json", "осн", "Центр", "сводка начальников отделов", [], 2),
    ],
    "8. Надзор и дежурство": [
        ("oversight.json", "осн", "Дежурная часть", "надзор Центра раз в 5 минут", [], 1),
        ("checkup.json", "осн", "Дежурная часть", "ежечасный чекап согласованности", [], 2),
        ("drills.json", "осн", "Дежурная часть", "учебные тревоги: видит — значит действует", ["drills"], 30),
        ("promises.json", "осн", "Центр", "реестр договорённостей с живым доказательством", ["rows"], 2),
        ("roster.json", "осн", "Центр", "опись ботов: роль, правила, звенья новой модели", ["rows"], 2),
        ("alert_queue.json", "осн", "Центр", "очередь тревог: каждое уведомление — номер, отдел, ответ Центра", ["rows"], None),
        ("library.json", "осн", "Отдел данных", "каталог библиотеки и находки проверки целостности", [], 2),
        ("state.json", "оба", "Мозг", "состояние счёта: позиции, режим, паузы", [], 1),
    ],
    "9. Люди и переписка": [
        ("chat.csv", "осн", "Центр", "переписка Telegram", [], None),
        ("requests.csv", "осн", "Центр", "заявки партнёров", [], None),
        ("questions.csv", "осн", "Центр", "вопросы к Центру", [], None),
    ],
}

# 03.12 (В-1): файлы, которые появляются только по событию (первый экзамен, первая заявка партнёра, первый
# двойник). Пока события не было, их отсутствие — не дыра. Остальные пропавшие файлы — находка «нет файла».
OPTIONAL = {"exam/latest.json", "requests.csv", "lab/twins.json", "questions.csv", "chat.csv"}

DECISION_RE = re.compile(r"А?М-\d{4}-\d{4}-[^\s:;,)]+", re.IGNORECASE)
ID_COLS = ("id",)
BACKUP_KEEP = 7
BACKUP_EXT = (".csv", ".json", ".db", ".md")


def _dirs(state_dir: Path, book: str) -> list[tuple[str, Path]]:
    sd = Path(state_dir)
    return {"осн": [("основной", sd)], "арена": [("арена", sd / "arena")],
            "оба": [("основной", sd), ("арена", sd / "arena")]}[book]


def _read_csv(p: Path) -> tuple[list[str], list[dict]]:
    with p.open(newline="", errors="replace") as fh:
        r = csv.DictReader(fh)
        rows = list(r)
        return list(r.fieldnames or []), rows


def check_file(p: Path, labels: list[str], fresh_h: float | None, now: float) -> dict:
    """Одна проверка целостности: читается ли, на месте ли метки, нет ли двойных номеров, свежий ли."""
    out = {"path": str(p), "exists": p.exists(), "issues": []}
    if not p.exists():
        return out
    st = p.stat()
    out["size"] = st.st_size
    out["age_h"] = round((now - st.st_mtime) / 3600, 1)
    if fresh_h is not None and out["age_h"] > fresh_h:
        out["issues"].append(f"устарел: {out['age_h']:.0f} ч (норма {fresh_h} ч)")
    try:
        if p.suffix == ".csv":
            # 02.12: построчно, а не весь файл в память — досье арены 57 МБ давали +150 МБ раз в час, и на сервере
            # 1 ГБ службу убивал OOM. Номера сделок храним только сами номера.
            with p.open(newline="", errors="replace") as fh:
                rd = csv.DictReader(fh)
                head = list(rd.fieldnames or [])
                want_id = "id" in labels and "id" in head and "stage" not in head
                n_rows, ids, dup = 0, set(), 0
                for r in rd:
                    n_rows += 1
                    if want_id and r.get("id"):
                        if r["id"] in ids:
                            dup += 1                              # номер сделки уникален в своей книге
                        else:
                            ids.add(r["id"])
            out["rows"] = n_rows
            miss = [c for c in labels if c not in head]
            if miss:
                out["issues"].append("нет меток: " + ", ".join(miss))
            if dup:
                out["issues"].append(f"двойных номеров: {dup}")
        elif p.suffix == ".json":
            json.loads(p.read_text(errors="replace") or "null")
    except Exception as e:  # noqa: BLE001 — битый файл — это и есть находка
        out["issues"].append(f"не читается: {type(e).__name__}")
    return out


def integrity(state_dir: Path, now: float | None = None) -> dict:
    """Проверка всей библиотеки. Возвращает каталог с находками; пишет library.json."""
    now = now or time.time()
    shelves = {}
    problems = []
    for shelf, items in SHELVES.items():
        lst = []
        for rel, book, owner, what, labels, fresh in items:
            for bname, d in _dirs(state_dir, book):
                if bname == "арена" and not d.exists():
                    continue
                c = check_file(d / rel, labels, fresh, now)
                c.update({"file": rel, "book": bname, "owner": owner, "what": what, "labels": labels})
                if not c["exists"]:
                    if rel in OPTIONAL:
                        c["optional"] = True
                    else:
                        c["issues"].append("нет файла")
                lst.append(c)
                for i in c["issues"]:
                    problems.append({"shelf": shelf, "file": rel, "book": bname, "owner": owner, "issue": i})
        shelves[shelf] = lst
    res = {"time_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
           "shelves": shelves, "problems": problems,
           "files": sum(1 for v in shelves.values() for c in v if c["exists"])}
    try:
        (Path(state_dir) / "library.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    except OSError as e:
        print(f"library catalog write failed: {e}", flush=True)
    return res


def serious(problems: list[dict]) -> list[dict]:
    """Что зовёт Центр: битый файл, пропавшие метки, двойные номера. Устаревание — забота переклички отделов."""
    return [p for p in problems if not p["issue"].startswith("устарел")]


def text(res: dict) -> str:
    lines = [f"📚 Библиотека данных: полок {len(res['shelves'])}, файлов {res['files']}"]
    for shelf, lst in res["shelves"].items():
        have = [c for c in lst if c["exists"]]
        bad = [c for c in have if c["issues"]]
        rows = sum(c.get("rows", 0) for c in have)
        lines.append(f"{'✅' if not bad else '⚠️'} {shelf}: файлов {len(have)}" + (f", строк {rows:,}" if rows else "")
                     + (f"; замечания: " + "; ".join(f"{c['file']} ({c['book']}): {', '.join(c['issues'])}" for c in bad)
                        if bad else ""))
    return "\n".join(lines)


# ---------- поиск по номеру: всё о сделке или решении со всех полок ----------
def _norm(s: str) -> str:
    return (s or "").strip().upper().replace("A-", "А-").replace("AM-", "АМ-").replace("M-", "М-")


def lookup(state_dir: Path, key: str) -> dict:
    """key — номер сделки (123, А-123) или номер решения (М-0112-0930-grid-BTC). Возвращает {полка/файл: [строки]}."""
    key = _norm(key)
    arena = key.startswith("А")
    sd = Path(state_dir) / "arena" if arena else Path(state_dir)
    found: dict[str, list[dict]] = {}
    is_dec = bool(DECISION_RE.fullmatch(key))
    trade_rows = []
    try:
        _, trade_rows = _read_csv(sd / "trades.csv")
    except OSError:
        pass
    bot = coin = None
    t_from = t_to = None
    if is_dec:
        hit = [r for r in trade_rows if key in _norm(r.get("brain", ""))]
        m = re.match(r"А?М-(\d{2})(\d{2})-(\d{2})(\d{2})-(.+)-([^-]+)$", key)
        if m:
            bot, coin = m.group(5).lower(), m.group(6)
    else:
        hit = [r for r in trade_rows if _norm(r.get("id", "")) == key]
    if hit:
        found["2. Заявки и сделки / trades.csv"] = hit
        bot = bot or hit[0].get("bot")
        coin = coin or hit[0].get("coin")
        t_from, t_to = hit[0].get("time_utc", ""), hit[-1].get("time_utc", "")
        if not is_dec:
            m = DECISION_RE.search(hit[0].get("brain", ""))
            if m:
                found["3. Решения мозга / номер решения"] = [{"decision_id": m.group(0)}]
                key_dec = _norm(m.group(0))
            else:
                key_dec = ""
        else:
            key_dec = key
    else:
        key_dec = key if is_dec else ""
    # справка мозга по номеру решения
    try:
        _, dos = _read_csv(sd / "dossiers.csv")
        rows = [r for r in dos if key_dec and _norm(r.get("decision_id", "")) == key_dec]
        if rows:
            found["3. Решения мозга / dossiers.csv"] = rows
            bot = bot or rows[0].get("bot")
            coin = coin or rows[0].get("coin")
            t_from = t_from or rows[0].get("time_utc", "")
    except OSError:
        pass
    # закрытая сделка, рапорты отделов и уроки — по номеру сделки
    tids = {_norm(r.get("id", "")) for r in hit} if hit else ({key} if not is_dec else set())
    for shelf, rel in (("2. Заявки и сделки", "tradedb/index.csv"), ("5. Обучение", "tradedb/reviews.csv"),
                       ("5. Обучение", "tradedb/lessons.csv")):
        try:
            _, rows = _read_csv(sd / rel)
        except OSError:
            continue
        rows = [r for r in rows if _norm(r.get("id", "")) in tids]
        if rows:
            found[f"{shelf} / {rel}"] = rows
    # решения мозга по этому боту и монете в окне сделки (±5 минут)
    if bot and coin and t_from:
        try:
            _, dec = _read_csv(sd / "decisions.csv")
            lo, hi = _shift(t_from, -300), _shift(t_to or t_from, 300)
            rows = [r for r in dec if r.get("bot", "").lower() == str(bot).lower() and r.get("coin") == coin
                    and lo <= r.get("time_utc", "") <= hi]
            if rows:
                found["3. Решения мозга / decisions.csv"] = rows[-10:]
        except OSError:
            pass
    return found


def _shift(iso: str, sec: int) -> str:
    try:
        t = datetime.fromisoformat(iso).timestamp() + sec
        return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")
    except ValueError:
        return iso


def case_text(state_dir: Path, key: str, limit: int = 3500) -> str:
    if not key:
        return "Напиши номер: /case 123 (сделка), /case А-45 (сделка арены) или /case М-0112-0930-grid-BTC (решение мозга)."
    found = lookup(state_dir, key)
    if not found:
        return f"По номеру {key} в библиотеке ничего нет."
    out = [f"🗂 Дело {_norm(key)}: всё, что модель знает, по полкам"]
    for where, rows in found.items():
        out.append(f"\n📁 {where} ({len(rows)})")
        for r in rows[:5]:
            s = "; ".join(f"{k}={v}" for k, v in r.items() if v not in (None, "") and k != "reasoning")
            out.append("• " + s[:400])
            if r.get("reasoning"):
                out.append("  обоснование: " + r["reasoning"][:600])
    t = "\n".join(out)
    return t if len(t) <= limit else t[:limit] + "\n…(обрезано; полностью — в отчётах)"


# ---------- бэкап ----------
def backup(state_dir: Path, now: float | None = None, keep: int = BACKUP_KEEP) -> Path | None:
    """Раз в сутки: все таблицы и базы обоих счетов в один архив рядом с состоянием (state/backups), 7 последних."""
    now = now or time.time()
    sd = Path(state_dir)
    bdir = sd.parent / "backups"
    day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    target = bdir / f"crypto-{day}.tar.gz"
    if target.exists():
        return target
    try:
        bdir.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".part")
        with tarfile.open(tmp, "w:gz") as tar:
            for p in sorted(sd.rglob("*")):
                if p.is_file() and p.suffix in BACKUP_EXT and "cache" not in p.parts and p.stat().st_size < 200e6:
                    tar.add(p, arcname=str(p.relative_to(sd.parent)))
        tmp.rename(target)
        olds = sorted(bdir.glob("crypto-*.tar.gz"))
        for p in olds[:-keep]:
            p.unlink()
        return target
    except OSError as e:
        print(f"backup failed: {e}", flush=True)
        return None
