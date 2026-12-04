"""Единая база мозга (просьба Станислава 30.11.2026): все сделки, решения, признаки рынка, советы, гипотезы и уроки
в одном файле SQLite — state/crypto/brain.db. Её читают отдел обучения (school.py), разборы Центра и ИИ-помощник.

Два вида таблиц:
  * копии источников (пересобираются из CSV/JSON при каждой сборке, ничего не теряется — источники только дописываются):
    fills (исполнения: крипта основной портфель, арена, акции), closed (закрытые сделки из tradedb с контекстом),
    decisions (решения быстрого мозга), features (признаки рынка раз в час), council (решения совета),
    messages (идеи, вопросы, отзывы, голосования из Telegram), trade_lessons (разбор и урок каждой закрытой сделки);
  * собственные таблицы мозга (живут только здесь, пересборка их не трогает):
    hypotheses — реестр гипотез с жизненным циклом, lessons — журнал обучения (итоги каждого цикла).
Сохранность: файл пишется атомарно (сборка во временный файл → замена), раз в час уходит в отчёты GitHub
(brain/brain.db.gz + читаемые brain/hypotheses.csv и brain/lessons.md), то есть у базы всегда есть копия вне сервера.
Если файл базы пропал, собственные таблицы восстанавливаются из последней копии (restore_own).
"""
from __future__ import annotations

import csv
import gzip
import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

OWN = {
    "hypotheses": """CREATE TABLE IF NOT EXISTS hypotheses (
        id TEXT PRIMARY KEY, born TEXT, source TEXT, bot TEXT, base TEXT, kind TEXT, text TEXT,
        status TEXT, result TEXT, updated TEXT)""",
    "lessons": """CREATE TABLE IF NOT EXISTS lessons (
        day TEXT, source TEXT, found TEXT, understood TEXT, apply TEXT, next TEXT, missing TEXT, raw TEXT,
        PRIMARY KEY (day, source))""",
}
COPIES = {
    "fills": "source TEXT, time_utc TEXT, id TEXT, bot TEXT, symbol TEXT, action TEXT, side TEXT, usd REAL, price REAL, "
             "pnl REAL, fee REAL, reason TEXT, brain TEXT",
    "closed": "source TEXT, id TEXT, close_utc TEXT, bot TEXT, base TEXT, symbol TEXT, side TEXT, entries INTEGER, hold_h REAL, "
              "usd_max REAL, pnl REAL, fees REAL, pnl_pct REAL, mfe_pct REAL, mae_pct REAL, giveback_pct REAL, coin_24h REAL, "
              "coin_7d REAL, btc_24h REAL, btc_7d REAL, atr_pct REAL, regime INTEGER, reason_in TEXT, reason_out TEXT, "
              "brain_in TEXT, brain_out TEXT",
    "decisions": "source TEXT, time_utc TEXT, bot TEXT, coin TEXT, side TEXT, asked_usd REAL, approved_usd REAL, "
                 "verdict TEXT, why TEXT, bot_basis TEXT",
    "features": "time_utc TEXT, coin TEXT, data TEXT",
    "council": "day TEXT, text TEXT, decision TEXT",
    "messages": "time_utc TEXT, kind TEXT, author TEXT, ref TEXT, text TEXT, status TEXT",
    "trade_lessons": "source TEXT, id TEXT, stage TEXT, close_utc TEXT, bot TEXT, base TEXT, coin TEXT, side TEXT, "
                     "pnl REAL, pnl_pct REAL, process TEXT, outcome TEXT, tags TEXT, entry TEXT, exit TEXT, "
                     "market TEXT, lesson TEXT, apply TEXT",
    "health": "time_utc TEXT, check_name TEXT, status TEXT, detail TEXT",
    "trade_reviews": "source TEXT, id TEXT, close_utc TEXT, bot TEXT, base TEXT, coin TEXT, side TEXT, pnl REAL, "
                     "pnl_pct REAL, r REAL, regime TEXT, entry_kind TEXT, quality REAL, d_entry REAL, d_exit REAL, "
                     "d_risk REAL, d_regime REAL, d_costs REAL, d_quant REAL, total REAL, verdict TEXT, main TEXT",
    "virtual": "source TEXT, time_utc TEXT, bot TEXT, coin TEXT, side TEXT, price REAL, reason TEXT, atr_pct REAL, "
               "status TEXT, result_pct REAL, right_ TEXT",
    "history_trades": "close_utc TEXT, bot TEXT, base TEXT, coin TEXT, side TEXT, hold_h REAL, pnl_pct REAL, r REAL, "
                      "regime TEXT, entry_kind TEXT",
    "dossiers": "source TEXT, time_utc TEXT, bot TEXT, coin TEXT, side TEXT, asked_usd REAL, approved_usd REAL, "
                "verdict TEXT, why TEXT, learn_verdict TEXT, learn_n INTEGER, learn_src TEXT, learn_win REAL, "
                "learn_mean_pct REAL, learn_t REAL, situation TEXT, situation_reaction TEXT, situation_against TEXT, "
                "scen_worst5_pct REAL, scen_worst5_usd REAL, applied TEXT, decision_id TEXT, reasoning TEXT",
    "growth": "day TEXT, dept TEXT, metric TEXT, value REAL, n INTEGER",
    "turn_shadows": "n INTEGER, t INTEGER, dir INTEGER, signals TEXT, forecast TEXT, best0 TEXT, hit TEXT, hold24 REAL, "
                    "best24 REAL, best_branch TEXT",
    "risk": "time_utc TEXT, book TEXT, equity REAL, long_usd REAL, short_usd REAL, net_pct REAL, gross_x REAL, "
            "n_long INTEGER, n_short INTEGER, stress_down_pct REAL, stress_up_pct REAL, worst_coin TEXT",
}


def db_path(state_dir: Path) -> Path:
    return Path(state_dir) / "brain.db"


def connect(state_dir: Path) -> sqlite3.Connection:
    con = sqlite3.connect(db_path(state_dir))
    for sql in OWN.values():
        con.execute(sql)
    return con


def _csv(p: Path):
    """Строки CSV по одной (04.12: раньше весь файл читался в память — база мозга 150+ МБ собиралась в памяти целиком)."""
    try:
        fh = p.open(newline="")
    except OSError:
        return
    with fh:
        yield from csv.DictReader(fh)


class _Sink:
    """Таблица-приёмник: строки пишутся в базу пачками по BATCH, в памяти не копятся."""
    BATCH = 5000

    def __init__(self, con, name: str):
        self.con, self.name, self.buf, self.n = con, name, [], 0

    def append(self, row: tuple) -> None:
        self.buf.append(row)
        self.n += 1
        if len(self.buf) >= self.BATCH:
            self.flush()

    def flush(self) -> None:
        if self.buf:
            ph = ",".join("?" * len(self.buf[0]))
            self.con.executemany(f"INSERT INTO {self.name} VALUES ({ph})", self.buf)
            self.buf = []


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _rows(state_dir: Path, out: dict | None = None) -> dict:
    """Строки всех копий-источников. out — приёмники по таблицам (build пишет сразу в базу); без него — списки."""
    sd = Path(state_dir)
    if out is None:
        out = {k: [] for k in COPIES}
    for src, d in (("main", sd), ("arena", sd / "arena")):
        for r in _csv(d / "trades.csv"):
            out["fills"].append((src, r.get("time_utc"), r.get("id"), r.get("bot"), r.get("coin"), r.get("action"),
                                 r.get("side"), _num(r.get("usd")), _num(r.get("price")), _num(r.get("result_usd")),
                                 _num(r.get("fee")), r.get("reason"), r.get("brain")))
        for r in _csv(d / "tradedb" / "index.csv"):
            out["closed"].append((src, r.get("id"), r.get("close_utc"), r.get("bot"), r.get("base"), r.get("coin"),
                                  r.get("side"), _num(r.get("entries")), _num(r.get("hold_h")), _num(r.get("usd_max")),
                                  _num(r.get("pnl")), _num(r.get("fees")), _num(r.get("pnl_pct")), _num(r.get("mfe_pct")),
                                  _num(r.get("mae_pct")), _num(r.get("giveback_pct")), _num(r.get("coin_24h")),
                                  _num(r.get("coin_7d")), _num(r.get("btc_24h")), _num(r.get("btc_7d")),
                                  _num(r.get("atr_pct")), _num(r.get("regime")), r.get("reason_in"), r.get("reason_out"),
                                  r.get("brain_in"), r.get("brain_out")))
        for r in _csv(d / "tradedb" / "lessons.csv"):    # разбор каждой закрытой сделки с уроком (postmortem.py)
            out["trade_lessons"].append((src, r.get("id"), r.get("stage"), r.get("close_utc"), r.get("bot"),
                                         r.get("base"), r.get("coin"), r.get("side"), _num(r.get("pnl")),
                                         _num(r.get("pnl_pct")), r.get("process"), r.get("outcome"), r.get("tags"),
                                         r.get("entry"), r.get("exit"), r.get("market"), r.get("lesson"),
                                         r.get("apply")))
        for r in _csv(d / "tradedb" / "reviews.csv"):   # рапорты отделов и сводка мозга по сделке (desks.py)
            out["trade_reviews"].append((src, r.get("id"), r.get("close_utc"), r.get("bot"), r.get("base"),
                                         r.get("coin"), r.get("side"), _num(r.get("pnl")), _num(r.get("pnl_pct")),
                                         _num(r.get("r")), r.get("regime"), r.get("entry_kind"), _num(r.get("quality")),
                                         *(_num(r.get(f"d_{k}")) for k in ("вход", "выход", "риск", "режим",
                                                                           "издержки", "кванты")),
                                         _num(r.get("total")), r.get("verdict"), r.get("main")))
        for r in _csv(d / "virtual.csv"):              # несыгранные сделки по отказам мозга (virtual.py)
            out["virtual"].append((src, r.get("time_utc"), r.get("bot"), r.get("coin"), r.get("side"),
                                   _num(r.get("price")), r.get("reason"), _num(r.get("atr_pct")), r.get("status"),
                                   _num(r.get("result_pct")), r.get("right")))
        for r in _csv(d / "dossiers.csv"):             # справки мозгу: отчёты обучения и риска, номер и обоснование
            out["dossiers"].append((src, r.get("time_utc"), r.get("bot"), r.get("coin"), r.get("side"),
                                    _num(r.get("asked_usd")), _num(r.get("approved_usd")), r.get("verdict"), r.get("why"),
                                    r.get("learn_verdict"), _num(r.get("learn_n")), r.get("learn_src"),
                                    _num(r.get("learn_win")), _num(r.get("learn_mean_pct")), _num(r.get("learn_t")),
                                    r.get("situation"), r.get("situation_reaction"), r.get("situation_against"),
                                    _num(r.get("scen_worst5_pct")), _num(r.get("scen_worst5_usd")), r.get("applied"),
                                    r.get("decision_id"), r.get("reasoning")))
        for r in _csv(d / "decisions.csv"):
            out["decisions"].append((src, r.get("time_utc"), r.get("bot"), r.get("coin"), r.get("side"),
                                     _num(r.get("asked_usd")), _num(r.get("approved_usd")), r.get("verdict"),
                                     r.get("why"), r.get("bot_basis")))
    for r in _csv(sd / "growth.csv"):                     # табель роста отделов (growth.py)
        out["growth"].append((r.get("day"), r.get("dept"), r.get("metric"), _num(r.get("value")), _num(r.get("n"))))
    for r in _csv(sd / "turn_shadows.csv"):             # тени разворота (turnshadow.py, v2)
        out["turn_shadows"].append((_num(r.get("n")), _num(r.get("t")), _num(r.get("dir")), r.get("signals"),
                                    r.get("forecast"), r.get("best0"), r.get("hit"), _num(r.get("hold24")),
                                    _num(r.get("best24")), r.get("best_branch")))
    for r in _csv(sd / "stocks" / "trades.csv"):           # акции: строка на исполнение, итог в pnl у закрытий
        q = _num(r.get("qty")) or 0
        px = _num(r.get("price")) or 0
        out["fills"].append(("stocks", r.get("time_utc"), "", r.get("bot"), r.get("symbol"),
                             "закрыта" if (_num(r.get("pnl")) or 0) != 0 else "сделка", "лонг" if q > 0 else "шорт",
                             abs(q) * px, px, _num(r.get("pnl")), 0.0, r.get("reason"), ""))
    for r in _csv(sd / "arena" / "lab" / "history_trades.csv"):   # тренажёр на истории (lab.py)
        out["history_trades"].append((r.get("close_utc"), r.get("bot"), r.get("base"), r.get("coin"), r.get("side"),
                                      _num(r.get("hold_h")), _num(r.get("pnl_pct")), _num(r.get("r")), r.get("regime"),
                                      r.get("entry_kind")))
    for r in _csv(sd / "health.csv"):                   # дежурный по данным и сбоям (watchdog.py)
        out["health"].append((r.get("time_utc"), r.get("check"), r.get("status"), r.get("detail")))
    for r in _csv(sd / "risk.csv"):                     # риск-офис (riskoffice.py), строка в час на счёт
        out["risk"].append((r.get("time_utc"), r.get("book"), _num(r.get("equity")), _num(r.get("long_usd")),
                            _num(r.get("short_usd")), _num(r.get("net_pct")), _num(r.get("gross_x")),
                            _num(r.get("n_long")), _num(r.get("n_short")), _num(r.get("stress_down_pct")),
                            _num(r.get("stress_up_pct")), r.get("worst_coin")))
    for r in _csv(sd / "features.csv"):
        out["features"].append((r.pop("time_utc", ""), r.pop("coin", ""), json.dumps(r, ensure_ascii=False)))
    for p in sorted((sd / "arena" / "council").glob("*.md")):
        text = p.read_text(errors="replace")
        dec = text.split("## Решение (после проверки)")[-1] if "## Решение (после проверки)" in text else ""
        out["council"].append((p.stem, text.split("## Доклады отделов")[0].strip(), dec.strip().strip("`json\n")))
    for r in _csv(sd / "requests.csv"):
        out["messages"].append((r.get("time_utc"), "заявка/" + r.get("kind", ""), r.get("from", ""), r.get("id", ""),
                                r.get("text", ""), r.get("status", "")))
    for r in _csv(sd / "questions.csv"):
        out["messages"].append((r.get("time_utc"), "вопрос", r.get("from", ""), r.get("id", ""), r.get("text", ""),
                                r.get("status", "")))
    for r in _csv(sd / "feedback.csv"):
        out["messages"].append((r.get("time_utc"), "отзыв", r.get("from", ""), "", r.get("text", ""), ""))
    for r in _csv(sd / "votes.csv"):
        out["messages"].append((r.get("time_utc"), "голос", r.get("from", ""), r.get("id", ""), r.get("vote", ""),
                                r.get("status", "")))
    return out


def build(state_dir: Path) -> dict[str, int]:
    """Пересобирает копии источников; свои таблицы (гипотезы, уроки) переносит как есть. Атомарно."""
    sd = Path(state_dir)
    final = db_path(sd)
    tmp = final.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    for sql in OWN.values():
        con.execute(sql)
    if final.exists():
        con.execute("ATTACH DATABASE ? AS old", (str(final),))
        for t in OWN:
            try:
                con.execute(f"INSERT OR REPLACE INTO {t} SELECT * FROM old.{t}")
            except sqlite3.Error:
                pass
        con.commit()
        con.execute("DETACH DATABASE old")
    counts = {}
    sinks = {}
    for name in COPIES:
        con.execute(f"CREATE TABLE {name} ({COPIES[name]})")
        sinks[name] = _Sink(con, name)
    _rows(sd, sinks)                             # 04.12: потоком в базу — память не растёт с историей сделок
    for name, sk in sinks.items():
        sk.flush()
        counts[name] = sk.n
    con.execute("CREATE INDEX IF NOT EXISTS closed_bot ON closed(bot)")
    con.execute("CREATE INDEX IF NOT EXISTS fills_bot ON fills(bot)")
    con.commit()
    for t in OWN:
        counts[t] = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    con.close()
    tmp.replace(final)
    return counts


def backup(state_dir: Path, out_dir: Path) -> list[str]:
    """Копия базы в отчёты: сжатый файл + читаемые таблицы гипотез и уроков."""
    src = db_path(state_dir)
    if not src.exists():
        return []
    d = Path(out_dir) / "brain"
    d.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as fi, gzip.open(d / "brain.db.gz", "wb", compresslevel=6) as fo:
        shutil.copyfileobj(fi, fo)
    con = sqlite3.connect(src)
    try:
        rows = con.execute("SELECT * FROM hypotheses ORDER BY born, id").fetchall()
        cols = [c[0] for c in con.execute("SELECT * FROM hypotheses LIMIT 0").description]
        with (d / "hypotheses.csv").open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(cols)
            w.writerows(rows)
        lines = ["# Журнал обучения мозга\n"]
        for day, source, found, und, app, nxt, miss, _raw in con.execute(
                "SELECT * FROM lessons ORDER BY day DESC, source"):
            lines.append(f"## {day} · {source}\n\n**Что выяснили:** {found}\n\n**Что поняли:** {und}\n\n"
                         f"**Что применяем:** {app}\n\n**Что проверяем дальше:** {nxt}\n\n**Чего не хватает:** {miss}\n")
        (d / "lessons.md").write_text("\n".join(lines))
    finally:
        con.close()
    return ["brain/brain.db.gz", "brain/hypotheses.csv", "brain/lessons.md"]


def restore_own(state_dir: Path, backup_gz: Path) -> int:
    """Если brain.db пропал, вернуть гипотезы и уроки из копии (brain.db.gz из отчётов)."""
    tmp = Path(state_dir) / "brain_restore.db"
    with gzip.open(backup_gz, "rb") as fi, tmp.open("wb") as fo:
        shutil.copyfileobj(fi, fo)
    con = connect(state_dir)
    con.execute("ATTACH DATABASE ? AS b", (str(tmp),))
    n = 0
    for t in OWN:
        n += con.execute(f"INSERT OR IGNORE INTO {t} SELECT * FROM b.{t}").rowcount
    con.commit()
    con.close()
    tmp.unlink()
    return n


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
