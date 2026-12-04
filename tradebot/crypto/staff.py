"""Штатное расписание модели и ежедневная перекличка (01.12.2026, Станислав: «отделы — не аллегория, а настоящая
организация: в каждый отдел — лучших специалистов, у каждого задание, план, отчётность, полная нагрузка»).

Для каждого отдела записано:
  • кого «наняли» — какой профессионал этот отдел изображает;
  • лучшие методы его профессии — каждый с отметкой, где он в коде («работает») или «вакансия» (метод ещё не внедрён);
  • ежедневные обязанности — с доказательством: файл, который отдел обязан обновить, и как давно (часов);
  • отчёт (куда) и показатели (табель роста growth.py).
Перекличка раз в сутки (вечерний разбор обучения) проверяет обязанности по файлам: кто отработал, кто простаивает.
Простой → вызов Центра через надзор, доля выполненных обязанностей — строка табеля роста («Штат»).
Полные должностные инструкции — docs/DEPARTMENTS_RU.md.

Здесь же — отдел исполнения (новый, 01.12): сколько стоит исполнение — эффективная комиссия от оборота и доля
комиссии в ходе цены. Лучшие трейдеры исполнения меряют это каждый день: на частых сделках комиссия решает всё.
"""
from __future__ import annotations

import csv
import io
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# (отдел, кто «нанят», методы [(метод, где в коде или "вакансия")], обязанности [(что, файл, книга, часов[, с какого дня])], отчёт)
# книга: "осн" — state/crypto, "арена" — state/crypto/arena, "оба" — хватит любого
ROSTER = [
    ("Мозг", "главный трейдер-контролёр (head of trading desk)",
     [("предторговая проверка лимитов каждой заявки", "brain._check_open"),
      ("справка: похожие сделки + сценарии + книга ситуаций", "advisor.Advisor"),
      ("номер решения и обоснование по пунктам", "advisor.explain"),
      ("сверка решения с итогом сделки, точность каждого отчёта", "advisor.check"),
      ("виртуальные сделки по отказам — проверка отказов", "virtual.VirtualBook"),
      ("надзор за ботами: аномалии и автопауза", "brain._anomaly")],
     [("решения по заявкам", "decisions.csv", "оба", 6), ("справки мозгу", "dossiers.csv", "оба", 6)],
     "Telegram (каждая сделка), /brain, dossiers.csv, вечерний разбор"),
    ("Отдел режима рынка", "макро-стратег (market strategist)",
     [("4 независимых голоса: EMA 3 и 10 дней, 50-дневный режим, ширина рынка", "regime_desk"),
      ("подтверждение смены режима 24 часа (защита от пилы)", "regime_desk.CONFIRM"),
      ("флаг шока: BTC за 4 ч больше 6 средних диапазонов", "regime_desk"),
      ("единое определение режима для всех отделов", "вакансия")],
     [("режим в состоянии портфеля", "state.json", "осн", 2)],
     "/status, summary.md"),
    ("Риск-офис", "главный риск-менеджер (CRO)",
     [("экспозиция, перекос, плечо по всему портфелю", "riskoffice"),
      ("стресс-тест BTC ±10%", "riskoffice"),
      ("ожидаемые потери в худших 5% (ES) по 2000 сценариям", "scenarios"),
      ("книга ситуаций с отработанной реакцией", "situations"),
      ("размер от волатильности, лимит связанных монет", "scenarios.vol_d / group_room"),
      ("цена ошибки: % счёта каждой убыточной сделки", "errcost"),
      ("ширина стопов в суточных размахах, издержки в риске, стопы выбитые шумом (04.12)", "stopcheck"),
      ("обратная проверка ES: пробои сценариев по факту", "advisor.check → brain_trust.json"),
      ("дневной стоп −3% и тормоз 15/30% (стратегия v2)", "engine / brain")],
     [("снимок риска раз в час", "risk.csv", "осн", 2), ("сценарии на сутки", "scenarios.json", "осн", 2),
      ("стопы и издержки", "stopcheck.json", "осн", 2),
      ("живые ситуации", "situations.csv", "осн", 2)],
     "/risk, тревоги в Telegram, вызовы Центра"),
    ("Центр обучения", "руководитель исследований (head of quant research)",
     [("база всех сделок с контекстом и свечами до/после", "tradedb"),
      ("ученик: разрез итогов по обстановке, t по дням", "learn.stats"),
      ("поправка на множественные проверки (Бенджамини—Хохберг)", "learn.find_rules"),
      ("правила проверяются вне выборки после рождения", "learn.evaluate"),
      ("реестр гипотез и журнал обучения", "school"),
      ("похожие сделки для мозга", "advisor.learning_report"),
      ("дефлированный Шарп для отбора стратегий", "quant.deflated_sharpe"),
      ("база знаний бот × режим и карта «режим → боты»", "desks.knowledge / playbook")],
     [("ученик за сутки", "learn/stats.csv", "оба", 30), ("единая база мозга", "brain.db", "осн", 30)],
     "вечерний разбор обучения, /model, brain.db"),
    ("Отделы-аналитики", "команда аналитиков сделок (trade analysts)",
     [("6 разборов каждой сделки: вход, выход, риск, режим, издержки, кванты", "desks.DESK_FN"),
      ("прогноз по прошлым сделкам своей корзины со сжатием к нулю", "desks._mean_forecast"),
      ("проверка каждого прогноза следующей сделкой", "desks.Pipeline.process")],
     [("рапорты отделов", "tradedb/reviews.csv", "оба", 24)],
     "/desks, подпись к каждой закрытой сделке"),
    ("Разборы сделок", "наставник трейдеров (performance coach)",
     [("разбор каждой сделки с уроком сразу и через 24 ч", "postmortem"),
      ("поиск повторяющихся ошибок", "postmortem.stats"),
      ("разбор причин каждой сделки: шанс на плюс, отдел, обрыв цепочки, что надо было сделать", "inquest.analyse"),
      ("табель ответственности отделов и проверка повторов на истории", "inquest.ledger / history_check"),
      ("разбор сделок короче часа по минутным свечам", "вакансия"),
      ("урок недели по одной реальной сделке", "lesson"),
      ("ревизия ВСЕХ сделок за сутки: независимый пересчёт из сырых свечей, проверки на здравый смысл", "audit")],
     [("уроки по сделкам", "tradedb/lessons.csv", "оба", 24),
      ("разбор причин каждой сделки", "tradedb/inquest.csv", "оба", 24, "2026-12-02"), ("ревизия всех сделок", "audit.json", "осн", 30, "2026-12-02")],
     "Telegram (урок к сделке), вечерний разбор"),
    ("Отдел развития", "исследователь стратегий (strategy R&D)",
     [("ночной прогон вариантов на году истории", "lab"),
      ("обучение 2/3 + проверка 1/3 (walk-forward)", "lab"),
      ("тренажёр: все сделки базовых ботов на истории", "lab.history_trades"),
      ("тени и двойники на арене против контроля orig_*", "arena.SHADOWS / twins")],
     [("кандидаты за ночь", "lab/candidates.json", "арена", 30)],
     "кандидаты совету, вечерний разбор"),
    ("Экзаменационная комиссия", "внешний аудитор (model validation)",
     [("воскресный экзамен на кризисах 2020–2025", "exam"),
      ("динамика «стали ли крепче» неделя к неделе", "exam.history"),
      ("табель роста всех отделов с нормами", "growth")],
     [("экзамен недели", "exam/latest.json", "арена", 8 * 24, "2026-12-07"), ("табель роста", "growth.csv", "осн", 30, "2026-12-02")],
     "/exam, табель роста"),
    ("Дежурная часть", "операционный дежурный (ops / SRE)",
     [("дежурный по данным и сбоям", "watchdog"), ("сторож раз в минуту, стоп-дублёр", "sentinel"),
      ("дозор раз в 5 минут: застряли против рынка", "lookout"), ("надзор Центра и вызовы Claude", "oversight"),
      ("контроль изменений: ежечасный чекап согласованности частей", "checkup"),
      ("«после обновления X» в вызове — связь сбоя с выкаткой и откат", "checkup.calls / selfupdate"),
      ("контрольные копии «как раньше» на арене для атрибуции изменений", "arena orig_*"),
      ("учебные тревоги каждую ночь: каждый сигнал — владелец, право и проверенное действие", "drills")],
     [("надзор раз в 5 минут", "oversight.json", "осн", 1), ("чекап раз в час", "checkup.json", "осн", 2),
      ("учебные тревоги", "drills.json", "осн", 30, "2026-12-02")],
     "/health, /center, вызовы Центра"),
    ("Отдел данных", "инженер данных и библиотекарь (data engineering)",
     [("каталог полок: владелец, описание и метки каждого файла", "library.SHELVES"),
      ("ежечасная проверка целостности: читается, метки, двойные номера, свежесть", "library.integrity"),
      ("дело по номеру сделки или решения со всех полок", "library.lookup → /case"),
      ("ежедневный бэкап таблиц и баз, 7 дней", "library.backup"),
      ("сверка цен со вторым источником", "вакансия")],
     [("каталог и проверка целостности", "library.json", "осн", 2)],
     "/case, чекап, сводка начальников"),
    ("Отдел исполнения", "трейдер исполнения (execution trader)",
     [("эффективная комиссия от оборота за 7 дней", "staff.execution"),
      ("доля комиссии в ходе цены закрытых сделок", "staff.execution"),
      ("лимитные заявки по умолчанию, рыночные при сильном движении", "strategies (v1.8)"),
      ("проскальзывание по факту против цены заявки", "вакансия"),
      ("доля исполнения лимитных заявок", "вакансия")],
     [("отчёт исполнения", "execution.json", "осн", 30, "2026-12-02")],
     "табель роста, вечерний разбор"),
    ("Отдел разведки", "служба собственной безопасности и внешняя разведка (red team + data scouting)",
     [("сомнения по каждой закрытой сделке: рано вышли, стоп вернулась, отдали, держали убыток, комиссии", "scout.internal"),
      ("вопрос Центру с 5–6 вариантами «как у лучших» и мнением отдела", "scout.question → очередь тревог"),
      ("карточка «как лечат другие» на каждую ошибку модели", "scout.error_cards"),
      ("новые ликвидные монеты, всплески объёма, перекос толпы", "scout.external"),
      ("гипотезы в реестр центра обучения, монеты на арену", "scout.run → school, arena")],
     [("ежедневный отчёт разведки", "scout/last.json", "осн", 30, "2026-12-02")],
     "утренний отчёт 9:00 Минск, /scout"),
]


def _dir(state_dir: Path, book: str) -> list[Path]:
    sd = Path(state_dir)
    return {"осн": [sd], "арена": [sd / "arena"], "оба": [sd, sd / "arena"]}[book]


def roll_call(state_dir: Path, now: float | None = None) -> list[dict]:
    """Перекличка: по каждому отделу — какие обязанности выполнены (файл обновлён вовремя), какие нет."""
    now = now or time.time()
    out = []
    for dept, who, methods, duties, report in ROSTER:
        done, missed = [], []
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        for what, rel, book, hours, *start in duties:
            if start and day < start[0]:
                continue                                  # обязанность ещё не началась (первый экзамен 06.12)
            ages = []
            for d in _dir(state_dir, book):
                try:
                    ages.append((now - (d / rel).stat().st_mtime) / 3600)
                except OSError:
                    continue
            (done if ages and min(ages) <= hours else missed).append(
                what + (f" (последний раз {min(ages):.0f} ч назад)" if ages else " (файла нет)"))
        vac = [m for m, where in methods if where == "вакансия"]
        out.append({"dept": dept, "who": who, "done": done, "missed": missed, "methods": len(methods),
                    "vacancies": vac, "report": report})
    return out


def roll_text(rc: list[dict]) -> str:
    n = sum(len(r["done"]) + len(r["missed"]) for r in rc)
    ok = sum(len(r["done"]) for r in rc)
    lines = [f"🏢 Перекличка отделов: обязанностей выполнено {ok} из {n}"]
    for r in rc:
        mark = "✅" if not r["missed"] else "⚠️"
        s = f"{mark} {r['dept']} ({r['who']}): методов {r['methods']}"
        if r["vacancies"]:
            s += f", вакансий {len(r['vacancies'])}"
        if r["missed"]:
            s += "; не сделано: " + "; ".join(r["missed"])
        lines.append(s)
    return "\n".join(lines)


def share_done(rc: list[dict]) -> tuple[float, int] | None:
    n = sum(len(r["done"]) + len(r["missed"]) for r in rc)
    return (sum(len(r["done"]) for r in rc) / n, n) if n else None


def calls(rc: list[dict]) -> list[tuple]:
    """Отдел не выполнил обязанность — вызов Центра (надзор держит его, пока перекличка не обновится)."""
    return [("call", "модель", f"перекличка: {r['dept']} не выполнил — {'; '.join(r['missed'])}")
            for r in rc if r["missed"]]


# ---------- отдел исполнения ----------
def _rows(p: Path) -> list[dict]:
    try:
        with Path(p).open(newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def execution(state_dir: Path, now: float | None = None, days: int = 7) -> dict:
    """Цена исполнения за days дней по обоим счетам: эффективная комиссия от оборота и доля комиссии в ходе цены."""
    now = now or time.time()
    since = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    out = {}
    for name, d in (("основной", Path(state_dir)), ("арена", Path(state_dir) / "arena")):
        rows = [r for r in _rows(d / "trades.csv") if (r.get("time_utc") or "") >= since]
        turn = sum(abs(float(r.get("usd") or 0)) for r in rows)
        fees = sum(float(r.get("fee") or 0) for r in rows)
        closed = [r for r in rows if r.get("action") in ("закрыта", "частично закрыта")]
        net = sum(float(r.get("result_usd") or 0) for r in closed)
        cfees = sum(float(r.get("fee") or 0) for r in closed)
        gross = abs(net + cfees)
        out[name] = {"fills": len(rows), "turnover": round(turn, 2), "fees": round(fees, 2),
                     "fee_rate": round(fees / turn, 6) if turn else None,
                     "fee_share": round(cfees / (gross + cfees), 4) if gross + cfees else None}
    return out


EXECQ_HEAD = ["id", "time_utc", "bot", "coin", "maker", "decided", "price", "usd", "slip_bps", "fee_bps"]


def log_execq(state_dir: Path, tid: str, t_iso: str, f: dict) -> None:
    """03.12 (план Е-1, как в отчётах исполнения фондов — TCA): по каждой сделке мейкер или тейкер, цена решения,
    цена исполнения, проскальзывание в б.п. (против нас — плюс) и комиссия в б.п. Файл маленький, читается с конца."""
    px, dec = float(f.get("price") or 0), float(f.get("decided") or f.get("price") or 0)
    usd = abs(float(f.get("qty") or 0)) * px
    sgn = 1 if float(f.get("qty") or 0) > 0 else -1
    slip = sgn * (px / dec - 1) * 1e4 if dec else 0.0
    fee_bps = float(f.get("fee") or 0) / usd * 1e4 if usd else 0.0
    p = Path(state_dir) / "execq.csv"
    new = not p.exists()
    with p.open("a", newline="") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(EXECQ_HEAD)
        w.writerow([tid, t_iso, f.get("bot"), f.get("coin"), int(bool(f.get("maker"))), f"{dec:.8g}", f"{px:.8g}",
                    f"{usd:.2f}", f"{slip:.2f}", f"{fee_bps:.2f}"])


def _tail_rows(p: Path, since: str, max_bytes: int = 8_000_000) -> list[dict]:
    """Строки CSV не старше since, читая файл с конца (не больше max_bytes) — память сервера бережём."""
    try:
        with Path(p).open("rb") as fh:
            head = fh.readline().decode(errors="replace")
            fh.seek(0, 2)
            size = fh.tell()
            start = max(len(head), size - max_bytes)
            fh.seek(start)
            body = fh.read().decode(errors="replace")
    except OSError:
        return []
    if start > len(head):
        body = body.split("\n", 1)[1] if "\n" in body else ""
    return [r for r in csv.DictReader(io.StringIO(head + body)) if (r.get("time_utc") or "") >= since]


def execq(state_dir: Path, now: float | None = None, days: int = 7) -> dict:
    """Сводка качества исполнения: доля мейкера, среднее проскальзывание и комиссия в б.п. по ботам и в целом."""
    now = now or time.time()
    since = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    out = {}
    for name, d in (("основной", Path(state_dir)), ("арена", Path(state_dir) / "arena")):
        rows = _tail_rows(d / "execq.csv", since)
        if not rows:
            continue
        def agg(rs):
            usd = sum(float(r["usd"] or 0) for r in rs) or 1.0
            return {"fills": len(rs), "maker_share": round(sum(float(r["usd"] or 0) for r in rs if r["maker"] == "1") / usd, 3),
                    "slip_bps": round(sum(float(r["slip_bps"] or 0) * float(r["usd"] or 0) for r in rs) / usd, 2),
                    "fee_bps": round(sum(float(r["fee_bps"] or 0) * float(r["usd"] or 0) for r in rs) / usd, 2),
                    "slip_usd": round(sum(float(r["slip_bps"] or 0) * float(r["usd"] or 0) for r in rs) / 1e4, 2)}
        by: dict[str, list] = {}
        for r in rows:
            by.setdefault(r["bot"], []).append(r)
        out[name] = dict(agg(rows), bots={b: agg(rs) for b, rs in sorted(by.items(), key=lambda kv: -len(kv[1]))[:15]})
    return out


def save_execution(state_dir: Path, now: float | None = None) -> dict:
    ex = execution(state_dir, now)
    try:
        q = execq(state_dir, now)
        for k, v in q.items():
            ex.setdefault(k, {}).update(quality=v)
    except Exception as e:  # noqa: BLE001
        print(f"execq summary failed: {type(e).__name__}: {e}", flush=True)
    try:
        (Path(state_dir) / "execution.json").write_text(json.dumps(ex, ensure_ascii=False, indent=1))
    except OSError as e:
        print(f"execution.json write failed: {e}", flush=True)
    return ex


def execution_text(ex: dict) -> str:
    parts = []
    for name, v in ex.items():
        if not v["fills"]:
            continue
        q = v.get("quality") or {}
        parts.append(f"{name}: исполнений {v['fills']}, оборот ${v['turnover']:,.0f}, комиссии ${v['fees']:,.2f}"
                     + (f" ({v['fee_rate']:.3%} оборота)" if v["fee_rate"] is not None else "")
                     + (f", комиссия съела {v['fee_share']:.0%} хода закрытых сделок" if v["fee_share"] is not None else "")
                     + (f"; мейкером {q['maker_share']:.0%} оборота, проскальзывание {q['slip_bps']:+.1f} б.п. "
                        f"(${q['slip_usd']:,.2f}), комиссия {q['fee_bps']:.1f} б.п." if q else ""))
    return "⚙️ Отдел исполнения за 7 дней: " + ("; ".join(parts) if parts else "исполнений не было")
