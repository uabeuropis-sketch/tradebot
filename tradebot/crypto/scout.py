"""Отдел разведки: собственная безопасность + внешняя разведка (Mercury 2.0, 01.12.2026, просьба Станислава).

Станислав, 01.12: «отдел разведки должен заменить меня — чтобы не я всё проверял и ставил сомнения, почему сделки
так закрываются, правильно ли это, как у других… постоянно ковыряться, искать, улучшать, составлять отчёты
и представлять Центру или мозгу». Как это устроено у других (подробно — docs/SCOUT_RU.md):
  * Bridgewater — «believability» и обязательный разбор каждой ошибки по журналу (issue log);
  * Citadel / Millennium — независимый риск и комплаенс проверяют каждую книгу каждый день, не спрашивая трейдера;
  * Two Sigma / AQR — отдел исследований данных постоянно ищет новые источники и рынки (data scouting);
  * Jane Street / Jump — разбор исполнения после каждой сессии (post-trade / TCA): «рано вышли, отдали, переплатили»;
  * Man AHL — «red team»: отдельная команда атакует модели и ищет, где они врут;
  * Wintermute, GSR (крипто-маркетмейкеры) — ежедневный скан новых листингов, объёмов, фандинга;
  * Freqtrade / Jesse (боты) — гиперпоиск по журналу сделок: какой выход был бы лучше.
Выбор под нашу концепцию: две половины в одном отделе с полными правами на чтение и правом ставить вопросы.
  ВНУТРЕННЯЯ (собственная безопасность) — каждый день по закрытым сделкам основного и арены ищет сомнения:
    рано_вышли   — после выхода цена ушла дальше в нашу сторону;
    стоп_вернулась — стоп выбил в минус, а за 24 ч цена вернулась за точку выхода на весь убыток;
    отдали       — лучший ход ≥1%, отдали ≥60% его;
    держали_убыток — худший ход глубже −3% и сделка в минусе;
    комиссии     — комиссии больше половины результата.
    По каждому повтору (≥2 сделки у бота) — вопрос с доказательством и 5–7 вариантов «как у лучших» (BEST),
    плюс реестр ошибок модели (config/errors.csv) — карточка «как это лечат другие» по отделу.
  ВНЕШНЯЯ (разведка рынка) — Hyperliquid раз в сутки: новые ликвидные монеты не из арены (объём ≥ $20 млн, открытый
    интерес ≥ $10 млн, не мемкоины «k…» и не моложе 30 дней в наших глазах), всплески объёма (×2 к медиане 7 дней),
    перекос толпы по фандингу; тренды толпы CoinGecko — только справка.
Куда идёт: вопросы — в очередь тревог Центра (🕵, ответ за час; молчит Центр — автопилот); гипотезы — в реестр
центра обучения (school.sync_registry, источник «разведка») → мозг; новые монеты — на арену сами (до 3 в неделю,
не больше 12 всего, основной не трогаем); отчёт — <state_dir>/scout/ГГГГ-ММ-ДД.md и /scout.
Время: каждый день 6:00 UTC (9:00 Минск). Выключатель: SCOUT=off; авто-монеты на арену: SCOUT_ARENA=off.
"""
from __future__ import annotations

import csv
import json
import os
import re
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOUR_UTC = 6
MIN_VOL, MIN_OI = 20e6, 10e6
AGE_D = 30
WEEK_ADD, MAX_ADD = 3, 12
MEME = re.compile(r"^k[A-Z]|^(?:TRUMP|MELANIE|FARTCOIN|PNUT|GOAT|MOODENG|POPCAT|WIF|BRETT|MEW|TURBO|NEIRO|CHILLGUY|"
                  r"PENGU|SPX|BOME|MYRO|SLERF|PUMP|MOG|BABY|DOOD|FWOG|VINE|HPOS|JELLY|AI16Z|GRIFFAIN|ZEREBRO)$")

# «Как у лучших»: на каждое сомнение — варианты решения у фондов, проф. ботов и трейдеров, затем наш выбор.
BEST = {
    "рано_вышли": (
        ["Man AHL / Winton: выход только по тренд-сигналу, без фиксированной цели — дают прибыли бежать",
         "Turtle (Деннис): выход по 10/20-дневному минимуму, а не по цели",
         "Jane Street: частичный выход — половина на цели, остаток с подтягиваемым стопом",
         "Freqtrade: ROI-таблица по времени (чем дольше держим, тем ниже цель) + трейлинг-стоп",
         "3Commas / Bitsgap: трейлинг тейк-профит — цель сдвигается, пока цена идёт",
         "Citadel: выход по модели ожидаемой доходности, цель пересчитывается каждый час"],
        "частичный выход 50% на цели + остаток трейлингом (копия на арене, решение по живым данным)"),
    "стоп_вернулась": (
        ["Renaissance / Two Sigma: стоп от волатильности (ATR), а не в процентах — шум не выбивает",
         "Turtle: стоп 2 ATR от входа, размер от стопа",
         "Jump / HFT: стоп по времени — не сработала идея за N часов, выходим без убытка от шума",
         "Hummingbot / Freqtrade: стоп по закрытию свечи, а не по касанию",
         "Millennium: стоп на уровне капсулы (просадка книги), а не каждой сделки",
         "Проф. трейдеры: стоп за уровень поддержки/сопротивления + запас 0,3 ATR"],
        "стоп по закрытию часовой свечи и не ближе 1,5 ATR (копия на арене)"),
    "отдали": (
        ["Jane Street: безубыток после хода на 1 ATR",
         "Turtle: выход по 10-дневному минимуму забирает часть отданной прибыли",
         "Freqtrade: trailing_stop_positive — трейлинг включается только после +X%",
         "3Commas: трейлинг тейк-профит с отступом",
         "Citadel / Point72: правило «не отдавать больше половины лучшего хода» на уровне риск-менеджера"],
        "после +1 ATR стоп в безубыток, после +2 ATR — трейлинг 50% лучшего хода (pilot.py, правило ведения)"),
    "держали_убыток": (
        ["Все фонды: жёсткий стоп до входа, размер от стопа (риск ≤1% капсулы)",
         "Millennium: капсула −5% от пика — размер вдвое, −7,5% — закрыть (у нас стоп-кран)",
         "Paul Tudor Jones: «усреднение проигрыша — для неудачников»: без доборов в минус без плана",
         "Freqtrade: stoploss обязателен в каждой стратегии, иначе бот не запустится",
         "Bridgewater: отчёт об ошибке при любом нарушении лимита"],
        "золотой стоп ≤2% капитала бота уже стоит; разведка проверяет, почему он не сработал раньше"),
    "комиссии": (
        ["Jane Street / Virtu: лимитные заявки (мейкер) вместо рыночных — комиссия ниже или ребейт",
         "Citadel: TCA — цена исполнения против цены решения каждый день",
         "Grid-боты (Pionex, Bitsgap): шаг сетки не меньше 3 комиссий",
         "AQR: порог сделки — ожидаемая выгода больше издержек ×2",
         "Freqtrade: минимальная цель ROI выше двух комиссий"],
        "порог входа: ожидаемый ход ≥ 3 комиссий; шаг сетки ≥ 3 комиссий (проверка на истории)"),
}

# Реестр ошибок модели: отдел → как такие ошибки лечат у других (карточка «как у лучших»).
ERR_BEST = {
    "мозг": ["Citadel: правила риска — отдельный сервис с тестом на каждое правило",
             "Two Sigma: каждое правило модели — с A/B на бумаге до боя",
             "Bridgewater: ошибка → issue log → правка принципа",
             "Freqtrade: защиты (protections) настраиваются и тестируются отдельно от стратегии",
             "Knight Capital (урок): выключатель на каждое новое правило"],
    "самообновление": ["Google SRE: выкатка по ступеням (canary) и автоматический откат",
                       "Jane Street: два ключа на выкатку торгового кода",
                       "Citadel: заморозка выкаток в часы риска",
                       "Knight Capital (урок): проверка, что на всех серверах одна версия",
                       "GitHub Flow: в main только зелёные тесты (у нас уже так)"],
    "стратегия": ["Man AHL: изменение правила только после walk-forward и живой тени",
                  "Renaissance: малые изменения, много проверок, жёсткая статистика (дефлированный Шарп)",
                  "Millennium: новая стратегия идёт лестницей тень → малый капитал → полный",
                  "AQR: публикуют, почему стратегия не работала (честный разбор)",
                  "Freqtrade: hyperopt + обязательная проверка вне выборки"],
    "риск": ["Millennium: стоп-кран капсулы −5%/−7,5%",
             "Citadel: стресс-тест портфеля каждый день",
             "Two Sigma: лимит беты и корреляции",
             "Jane Street: лимит позиции от ликвидности",
             "Bridgewater: риск-паритет между книгами"],
    "обучение": ["Two Sigma: обучение на свежих данных весит больше (взвешивание по времени)",
                 "Renaissance: каждая гипотеза — в реестре с итогом",
                 "DeepMind / RL-практика: оценка вне выборки до применения",
                 "Man AHL: исследования отделены от боя, в бой только через комитет",
                 "Jesse: бэктест с издержками + проверка на бумаге"],
    "данные": ["Two Sigma: две независимые цены и сверка",
               "Citadel: сверка счёта с брокером каждый час (у нас recon.py)",
               "Jump: тревога при задержке данных > N секунд",
               "Hummingbot: переподключение и пропуск свечей помечается",
               "AQR: журнал всех правок данных"],
    "связь": ["PagerDuty / Google SRE: цепочка дежурных с эскалацией",
              "Citadel: тревоги по уровням С1/С2/С3",
              "Bridgewater: каждая тревога — запись с владельцем",
              "Jane Street: разбор тревоги на утренней планёрке",
              "Ops-практика: одинаковые тревоги склеиваются"],
}


def _err_cat(dept: str) -> str:
    d = (dept or "").lower()
    for key, cat in (("мозг", "мозг"), ("самообнов", "самообновление"), ("стратег", "стратегия"), ("сетк", "стратегия"),
                     ("тренд", "стратегия"), ("риск", "риск"), ("обучен", "обучение"), ("разбор", "обучение"),
                     ("движ", "данные"), ("арена", "стратегия"), ("telegram", "связь"), ("надзор", "связь"),
                     ("центр", "связь"), ("начальник", "связь")):
        if key in d:
            return cat
    return "мозг"


def _on(name: str) -> bool:
    return os.getenv(name, "on").strip().lower() not in ("off", "no", "0")


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _ts(s: str) -> float:
    try:
        return datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError):
        return 0.0


def folder(state_dir: Path) -> Path:
    return Path(state_dir) / "scout"


def due(now: float, state_dir: Path) -> bool:
    d = datetime.fromtimestamp(now, timezone.utc)
    return _on("SCOUT") and d.hour >= HOUR_UTC and not (folder(state_dir) / f"{d:%Y-%m-%d}.md").exists()


# ---------------- внутренняя: собственная безопасность ----------------
def doubts_of(rec: dict) -> list[tuple[str, str]]:
    """Сомнения по одной закрытой сделке: [(вид, доказательство)]."""
    out = []
    pnl = float(rec.get("pnl") or 0)
    pp = rec.get("pnl_pct")
    ins = rec.get("inside") or {}
    mfe, mae, gb = ins.get("mfe_pct"), ins.get("mae_pct"), ins.get("giveback_pct")
    ae = rec.get("after_exit") or {}
    best, c24 = ae.get("best_pct"), ae.get("close_24h_pct")
    stop_exit = re.search(r"стоп", rec.get("reason_out") or "", re.I)
    if best is not None and c24 is not None and not (pnl < 0 and stop_exit) and best >= 0.015 and c24 >= 0.01:
        out.append(("рано_вышли", f"после выхода цена ушла ещё на {best:+.1%} в нашу сторону, через сутки {c24:+.1%}"))
    if pnl < 0 and stop_exit and c24 is not None and pp is not None and c24 >= abs(pp):
        out.append(("стоп_вернулась", f"стоп выбил на {pp:+.1%}, а через сутки цена {c24:+.1%} от выхода — убыток отыгран"))
    if mfe is not None and gb is not None and mfe >= 0.01 and gb >= 0.6 * mfe:
        out.append(("отдали", f"лучший ход {mfe:+.1%}, отдали {gb:.1%} ({gb / mfe:.0%} хода)"))
    if mae is not None and mae <= -0.03 and pnl < 0:
        out.append(("держали_убыток", f"худший ход {mae:+.1%}, итог {pnl:+.0f}$"))
    fees = float(rec.get("fees") or 0)
    if fees > 0 and abs(pnl) > 0 and fees > 0.5 * abs(pnl + fees):
        out.append(("комиссии", f"комиссии ${fees:.2f} при результате до комиссий ${pnl + fees:+.2f}"))
    return out


def _records(state_dir: Path, since: float, until: float) -> list[dict]:
    base = Path(state_dir) / "tradedb"
    if not base.is_dir():
        return []
    out = []
    months = {datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m") for t in (since, until)}
    for m in sorted(months):
        for p in (base / m).glob("*.json") if (base / m).is_dir() else []:
            try:
                rec = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            if since <= _ts(rec.get("close_utc") or "") < until:
                out.append(rec)
    return out


def internal(state_dir: Path, now: float, days: float = 2.0) -> list[dict]:
    """Сомнения по закрытым сделкам за последние сутки, у которых уже есть 24 ч после выхода (окно 24–72 ч назад)."""
    rows = []
    for book, d in (("основной", Path(state_dir)), ("арена", Path(state_dir) / "arena")):
        for rec in _records(d, now - (days + 1) * 86400, now - 86400 + 3600):
            for kind, ev in doubts_of(rec):
                rows.append({"book": book, "bot": rec.get("base") or rec.get("bot"), "copy": rec.get("bot"),
                             "coin": rec.get("coin"), "id": rec.get("id"), "kind": kind, "pnl": float(rec.get("pnl") or 0),
                             "evidence": ev})
    return rows


def group(rows: list[dict], min_n: int = 2) -> list[dict]:
    """Повторы: книга × бот × вид, ≥ min_n сделок. Сортировка: основной выше, потом по $."""
    g: dict = {}
    for r in rows:
        k = (r["book"], r["bot"], r["kind"])
        x = g.setdefault(k, {"book": r["book"], "bot": r["bot"], "kind": r["kind"], "n": 0, "pnl": 0.0, "ids": [],
                             "evidence": r["evidence"]})
        x["n"] += 1
        x["pnl"] += r["pnl"]
        x["ids"].append(r["id"])
    out = [x for x in g.values() if x["n"] >= min_n]
    return sorted(out, key=lambda x: (x["book"] != "основной", -x["n"], x["pnl"]))


def question(g: dict) -> str:
    variants, ours = BEST[g["kind"]]
    lines = [f"🕵 Разведка спрашивает Центр ({g['book']}, «{g['bot']}»): «{g['kind'].replace('_', ' ')}» в {g['n']} "
             f"сделках, их итог {g['pnl']:+,.0f}$. Пример: {g['evidence']}. Сделки: {', '.join(map(str, g['ids'][:4]))}.",
             "Как это решают другие:"]
    lines += [f"  {i}. {v}" for i, v in enumerate(variants, 1)]
    lines.append(f"Мнение разведки: {ours}. Центр, подтверди или выбери другой вариант (!ack Т-N …).")
    return "\n".join(lines)


def error_cards(repo_root: Path) -> list[dict]:
    p = Path(repo_root) / "config" / "errors.csv"
    try:
        with p.open(newline="") as f:
            rows = list(csv.DictReader(f))
    except OSError:
        return []
    out = []
    for r in rows:
        cat = _err_cat(r.get("dept", ""))
        out.append({"found": (r.get("found_utc") or "")[:10], "dept": r.get("dept", ""), "cat": cat,
                    "sev": r.get("severity", ""), "text": r.get("text", ""), "fixed": bool(r.get("fixed_utc") or r.get("pr")),
                    "best": ERR_BEST.get(cat, [])})
    return out


# ---------------- внешняя: разведка рынка ----------------
def _hl() -> dict:
    try:
        from .derivs import hyperliquid
        return hyperliquid() or {}
    except Exception:  # noqa: BLE001 — нет сети: разведка рынка пропускает день, внутренняя работает
        return {}


def _trending() -> list[str]:
    try:
        import requests
        r = requests.get("https://api.coingecko.com/api/v3/search/trending", timeout=8)
        return [c["item"]["symbol"].upper() for c in r.json().get("coins", [])][:10]
    except Exception:  # noqa: BLE001
        return []


def external(state_dir: Path, now: float, arena_coins: set, hl: dict | None = None,
             trending: list[str] | None = None) -> dict:
    f = folder(state_dir)
    f.mkdir(parents=True, exist_ok=True)
    hl = _hl() if hl is None else hl
    if not hl:
        return {"ok": False, "new": [], "surge": [], "crowd": [], "trending": trending or []}
    seen_p = f / "seen.json"
    try:
        seen = json.loads(seen_p.read_text())
    except (OSError, ValueError):
        seen = {}
    boot = not seen
    day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    for c in hl:
        seen.setdefault(c, "до 2026-12-01" if boot else day)
    seen_p.write_text(json.dumps(seen, ensure_ascii=False))
    # история объёмов для всплесков
    vp = f / "vol.csv"
    hist: dict = {}
    try:
        with vp.open(newline="") as fh:
            for r in csv.DictReader(fh):
                if r["day"] != day:
                    hist.setdefault(r["coin"], []).append(float(r["vol"]))
    except (OSError, ValueError, KeyError):
        pass
    with vp.open("a", newline="") as fh:
        w = csv.writer(fh)
        if fh.tell() == 0:
            w.writerow(["day", "coin", "vol", "chg", "funding_ann", "oi"])
        for c, d in hl.items():
            w.writerow([day, c, round(d.get("vol_24h") or 0), round(d.get("chg_24h") or 0, 4),
                        round(d.get("funding_ann") or 0, 4), round(d.get("oi_usd") or 0)])

    def old(c):
        s = seen.get(c, day)
        return s.startswith("до") or (_ts(s + "T00:00:00+00:00") and now - _ts(s + "T00:00:00+00:00") >= AGE_D * 86400)

    new = sorted(((c, d) for c, d in hl.items()
                  if c not in arena_coins and not MEME.search(c) and old(c)
                  and (d.get("vol_24h") or 0) >= MIN_VOL and (d.get("oi_usd") or 0) >= MIN_OI),
                 key=lambda kv: -(kv[1].get("vol_24h") or 0))[:8]
    surge = []
    for c, d in hl.items():
        h = hist.get(c, [])[-7:]
        if len(h) >= 3 and (d.get("vol_24h") or 0) >= MIN_VOL:
            med = statistics.median(h) or 1
            if d["vol_24h"] >= 2 * med:
                surge.append((c, d["vol_24h"] / med, d.get("chg_24h") or 0))
    surge.sort(key=lambda x: -x[1])
    crowd = sorted(((c, d.get("funding_ann") or 0) for c, d in hl.items()
                    if abs(d.get("funding_ann") or 0) >= 0.5 and (d.get("oi_usd") or 0) >= MIN_OI),
                   key=lambda x: -abs(x[1]))[:6]
    return {"ok": True, "new": [(c, d.get("vol_24h"), d.get("oi_usd")) for c, d in new], "surge": surge[:6],
            "crowd": crowd, "trending": _trending() if trending is None else trending}


def arena_coins(state_dir: Path) -> list[str]:
    """Монеты, которые разведка сама поставила на арену (их берёт ArenaEngine при запуске)."""
    if not _on("SCOUT") or not _on("SCOUT_ARENA"):
        return []
    try:
        return list(json.loads((folder(state_dir) / "arena_add.json").read_text()).get("coins", {}))
    except (OSError, ValueError):
        return []


def _add_to_arena(state_dir: Path, now: float, new: list) -> list[str]:
    if not _on("SCOUT_ARENA"):
        return []
    p = folder(state_dir) / "arena_add.json"
    try:
        st = json.loads(p.read_text())
    except (OSError, ValueError):
        st = {"coins": {}}
    week = sum(1 for t in st["coins"].values() if now - _ts(t) < 7 * 86400)
    added = []
    for c, _, _ in new:
        if c in st["coins"] or len(st["coins"]) >= MAX_ADD or week >= WEEK_ADD:
            continue
        st["coins"][c] = _iso(now)
        added.append(c)
        week += 1
    if added:
        p.write_text(json.dumps(st, ensure_ascii=False))
    return added


# ---------------- отчёт ----------------
def run(state_dir: Path, repo_root: Path, now: float, arena: set | None = None, hl: dict | None = None,
        trending: list[str] | None = None) -> tuple[str, list[str]]:
    """Ежедневная работа отдела. Возвращает (текст в Telegram, вопросы Центру)."""
    f = folder(state_dir)
    f.mkdir(parents=True, exist_ok=True)
    day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    rows = internal(state_dir, now)
    reps = group(rows)
    with (f / "doubts.csv").open("a", newline="") as fh:
        w = csv.writer(fh)
        if fh.tell() == 0:
            w.writerow(["day", "book", "bot", "copy", "coin", "id", "kind", "pnl", "evidence"])
        for r in rows:
            w.writerow([day, r["book"], r["bot"], r["copy"], r["coin"], r["id"], r["kind"], round(r["pnl"], 2), r["evidence"]])
    ext = external(state_dir, now, arena or set(), hl, trending)
    added = _add_to_arena(state_dir, now, ext["new"]) if ext["ok"] else []
    cards = error_cards(repo_root)
    # гипотезы → реестр центра обучения (school.sync_registry читает <dir>/scout/hypotheses.csv)
    hp = f / "hypotheses.csv"
    have = set()
    try:
        with hp.open(newline="") as fh:
            have = {r["text"] for r in csv.DictReader(fh)}
    except OSError:
        pass
    hyp = [(g["bot"], "сомнение разведки", f"{g['bot']} ({g['book']}): «{g['kind'].replace('_', ' ')}» повторяется — "
                                          f"проверить: {BEST[g['kind']][1]}") for g in reps[:6]]
    hyp += [(c, "новая монета", f"{c}: ликвидная монета не из арены (объём ${v / 1e6:,.0f} млн) — "
                               + ("поставлена на арену разведкой" if c in added else "кандидат на арену"))
            for c, v, _ in ext["new"][:5]]
    with hp.open("a", newline="") as fh:
        w = csv.writer(fh)
        if fh.tell() == 0:
            w.writerow(["born", "bot", "kind", "text"])
        for b, k, t in hyp:
            if t not in have:
                w.writerow([day, b, k, t])
    qs = [question(g) for g in reps[:3]]
    # протокол
    md = [f"# Отдел разведки — {day}", "", "## Собственная безопасность: сомнения по сделкам", ""]
    md += ([f"- {g['book']} · {g['bot']}: «{g['kind'].replace('_', ' ')}» ×{g['n']}, итог {g['pnl']:+,.0f}$ — {g['evidence']}"
            for g in reps] or ["- повторяющихся сомнений нет"])
    md += ["", "### Вопросы Центру (как у лучших)", ""] + [q + "\n" for q in qs]
    md += ["## Ошибки модели и как их лечат у других", ""]
    for c in cards[-15:]:
        md.append(f"- {c['found']} · {c['dept']} ({c['sev']}): {c['text']}")
        md += [f"    - {b}" for b in c["best"][:5]]
    md += ["", "## Внешняя разведка рынка", ""]
    if not ext["ok"]:
        md.append("- Hyperliquid не ответил — разведка рынка пропускает день")
    else:
        md += [f"- новая ликвидная монета {c}: объём ${v / 1e6:,.0f} млн, открытый интерес ${o / 1e6:,.0f} млн"
               + (" → поставлена на арену" if c in added else "") for c, v, o in ext["new"]]
        md += [f"- всплеск объёма {c}: ×{k:.1f} к медиане недели, за сутки {ch:+.1%}" for c, k, ch in ext["surge"]]
        md += [f"- перекос толпы {c}: фандинг {fa:+.0%} годовых" for c, fa in ext["crowd"]]
        if ext["trending"]:
            md.append("- в тренде у толпы (CoinGecko, только справка): " + ", ".join(ext["trending"]))
    (f / f"{day}.md").write_text("\n".join(md), encoding="utf-8")
    (f / "last.json").write_text(json.dumps({"day": day, "doubts": len(rows), "repeats": len(reps), "questions": len(qs),
                                             "hypotheses": len(hyp), "arena_added": added, "market_ok": ext["ok"]},
                                            ensure_ascii=False))
    txt = [f"🕵 Отдел разведки ({day}): сомнений по сделкам {len(rows)}, повторов {len(reps)}, "
           f"вопросов Центру {len(qs)}, гипотез в обучение {len(hyp)}"]
    if ext["ok"]:
        if added:
            txt.append("На арену поставлены новые монеты: " + ", ".join(added))
        if ext["surge"]:
            txt.append("Всплеск объёма: " + ", ".join(f"{c} ×{k:.1f}" for c, k, _ in ext["surge"][:4]))
        if ext["crowd"]:
            txt.append("Перекос толпы: " + ", ".join(f"{c} {fa:+.0%}" for c, fa in ext["crowd"][:4]))
    txt.append(f"Протокол: scout/{day}.md, /scout")
    return "\n".join(txt), qs


def text(state_dir: Path) -> str:
    f = folder(state_dir)
    files = sorted(f.glob("20*.md")) if f.is_dir() else []
    if not files:
        return "🕵 Отдел разведки: первый отчёт — сегодня в 9:00 Минск."
    body = files[-1].read_text(encoding="utf-8")
    return body[:3500]


# ---------------- 02.12: каждый час — карта пула для основного ----------------
MIN_VOL = float(os.getenv("SCOUT_MIN_VOL", "20000000"))   # тоньше $20 млн за сутки — сетке не годится (проскальзывание)


def pool_scan(hist: dict, now: float, state_dir: Path | None = None, days: int = 14) -> list[dict]:
    """Станислав 02.12: «почему разведка молчит; ищите монеты, независимые от биткоина, с качелями — мы маркетмейкер».
    Для каждой монеты пула: связь часовых ходов с BTC за 14 дней, средний ход свечи за 7 дней, место в коридоре 7 дней.
    Балл качелей = ход свечи × (1 − связь с BTC): чем выше, тем больше проходов сетке и тем меньше одна ставка на BTC."""
    import math
    b = [x.close for x in (hist.get("BTC") or [])][-(days * 24 + 1):]
    rb = [b[i] / b[i - 1] - 1 for i in range(1, len(b)) if b[i - 1]]
    out = []
    for c, h in hist.items():
        if c == "BTC" or len(h) < 200 or len(rb) < 100:
            continue
        cl = [x.close for x in h][-(days * 24 + 1):]
        r = [cl[i] / cl[i - 1] - 1 if cl[i - 1] else 0.0 for i in range(1, len(cl))]
        n = min(len(r), len(rb))
        x, y = r[-n:], rb[-n:]
        mx, my = sum(x) / n, sum(y) / n
        sx = math.sqrt(sum((q - mx) ** 2 for q in x)) or 1.0
        sy = math.sqrt(sum((q - my) ** 2 for q in y)) or 1.0
        corr = sum((q - mx) * (w - my) for q, w in zip(x, y)) / sx / sy
        w7 = h[-168:]
        swing = sum((k.high - k.low) / k.close for k in w7 if k.close) / len(w7)
        hi, lo = max(k.high for k in w7), min(k.low for k in w7)
        vol = None
        try:                                   # 02.12: ликвидность — суточный объём фьючерса Hyperliquid (crowd/budget)
            from . import budget
            vol = budget.vol24(c)
        except Exception:  # noqa: BLE001
            vol = None
        thin = vol is not None and vol < MIN_VOL
        out.append({"coin": c, "corr": round(corr, 2), "swing": round(swing, 4),
                    "pos7": round((h[-1].close - lo) / (hi - lo), 2) if hi > lo else 0.5,
                    "vol24": round(vol) if vol else None, "thin": thin,
                    "score": 0.0 if thin else round(swing * (1 - max(0.0, corr)), 5)})
    out.sort(key=lambda d: -d["score"])
    if state_dir is not None:
        try:
            f = folder(state_dir)
            f.mkdir(parents=True, exist_ok=True)
            (f / "pool.json").write_text(json.dumps({"t": now, "rows": out}, ensure_ascii=False))
        except OSError:
            pass
    return out


def pool_text(rows: list[dict], n: int = 6) -> str:
    if not rows:
        return "карта пула: мало истории"
    good = [d for d in rows if not d.get("thin")]
    thin = [d["coin"] for d in rows if d.get("thin")]
    return ("лучшие качели при слабой связи с BTC: " + ", ".join(
        f"{d['coin']} (связь {d['corr']:.2f}, ход {d['swing']:.1%}/ч, место {d['pos7']:.0%}"
        + (f", объём ${d['vol24'] / 1e6:,.0f} млн" if d.get("vol24") else "") + ")" for d in good[:n])
        + (f"; тонкие, не для сетки: {', '.join(thin[:6])}" if thin else ""))
