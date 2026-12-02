"""Метки сделок (02.12.2026, просьба Станислава: «у каждой сделки максимально подробные метки — стратегии, решения,
обучения, каждого отдела — чтобы нам с Сергеем контролировать, находить ошибки и общие паттерны»).

Метки не хранятся отдельной таблицей: они вычисляются из того, что уже записано в trades.csv при каждой сделке
(бот, причина бота, паспорт решения мозга). Поэтому метки есть и у ВСЕХ старых сделок, а новая метка (новый отдел,
новая глава учебника) сразу появляется у всей истории. Закрытие получает метки своего входа (решение мозга,
режим, отделы) плюс метки выхода (чем закрыли, плюс/минус).

Группы меток (ключ → примеры):
  рынок      крипта, акции            счёт       основной, арена
  стратегия  сетка, тренд, пробой, лесенка (и имя бота: grid, ladder_brain…)
  сторона    лонг, шорт               действие   вход, добор, частичный выход, выход
  итог       плюс, минус, ноль        выход      цель, стоп, золотой стоп, разворот рынка, мозг, Центр, время, защита счёта
  решение    номер решения мозга (М-0212-1901-grid-ADA) и вердикт: полный, половиной, урезано
  правило    чем урезал мозг: стоп-кран, перекос, азбука…   режим  боковик, рост, падение
  обучение   «неясно», «работает»…   отдел-за / отдел-против  кто голосовал
  учебник    У-6, У-9   директива  Ц-4   память  №А-70412 (похожая сделка, которую мозг вспомнил)

Поиск (/find и вопросы ИИ в группе): «сетка минус вчера», «золотой стоп 3 дня», «похожие на 705»,
«урезано боковик неделя», «М-0212-1901». Все слова — И; период по умолчанию 7 дней.

Номер ордера на демо-счёте Binance (дневник TradersDiaries): mrc-<№сделки>-<монета>-<стратегия>.<действие>.<вердикт>.<режим>
(order_tag), до 36 знаков — по номеру сделки любая строка кабинета находится у нас с полными метками.
"""
from __future__ import annotations

import csv
import io
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

FAMILY = {"grid": "сетка", "trend": "тренд", "breakout": "пробой", "ladder": "лесенка", "dca": "усреднение",
          "scalp": "скальп", "pairs": "пары", "relval": "пары", "fast": "быстрый", "meanrev": "возврат"}
SHORT = {"сетка": "grd", "тренд": "trd", "пробой": "brk", "лесенка": "lad"}
ACT_SHORT = {"вход": "in", "добор": "add", "частичный выход": "part", "выход": "out"}
VERDICT_SHORT = {"полный": "full", "половиной": "half", "урезано": "cut", "без мозга": "self"}
REGIME_SHORT = {"боковик": "flat", "рост": "up", "падение": "dn"}

EXIT_KINDS = (                      # (по каким словам в причине, метка) — порядок важен: золотой стоп раньше стопа
    (("золот",), "золотой стоп"), (("тормоз", "дневной стоп", "day stop", "стоп-кран"), "защита счёта"),
    (("центр",), "Центр"), (("мозг",), "мозг"), (("stop", "стоп"), "стоп"),
    (("take", "цель", "target", "tp "), "цель"), (("рынок повернул", "reversal", "разворот"), "разворот рынка"),
    (("врем", "time"), "время"), (("grid sell", "grid buy", "сетка"), "шаг сетки"), (("exit", "выход"), "правило бота"),
)
STOP = {"сделки", "сделка", "сделок", "сделку", "по", "покажи", "все", "всё", "какие", "были", "был", "была", "за", "мне",
        "найди", "дай", "выгрузи", "с", "со", "и", "на", "в", "во", "где", "что", "как", "почему", "это", "эти", "тот",
        "та", "те", "у", "из", "от", "для", "метки", "метка", "меткой", "метками", "меткам", "find", "tags", "бот", "боты",
        "бота", "ботов", "последние", "последних", "период", "только", "или", "а", "же", "ли", "мозг", "мозга", "сколько",
        "дней", "дня", "день", "сегодня", "вчера", "неделю", "неделя", "недели", "месяц", "месяца", "похожие", "похожих",
        "похожая", "на", "номер", "№"}


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _ts(s: str) -> datetime | None:
    try:
        t = datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def family(bot: str) -> str:
    b = (bot or "").lower()
    for k, v in FAMILY.items():
        if b == k or b.startswith(k + "_") or b.startswith(k):
            return v
    return b or "?"


def exit_kind(reason: str) -> str:
    r = (reason or "").lower()
    for words, tag in EXIT_KINDS:
        if any(w in r for w in words):
            return tag
    return "другое"


def brain_tags(text: str) -> dict:
    """Метки из паспорта решения мозга (поле brain в trades.csv)."""
    t = " ".join((text or "").split())
    out: dict = {}
    m = re.search(r"решение ([^\s:]+):\s*([а-яё]+)", t)
    if m:
        out["решение"] = m.group(1)
        out["вердикт"] = {"одобрено": "полный", "урезано": "урезано", "отклонено": "отклонено"}.get(m.group(2), m.group(2))
    elif t.startswith("одобрено"):
        out["вердикт"] = "полный"
    elif t.startswith("урезано"):
        out["вердикт"] = "урезано"
    if "«войти половиной»" in t:
        out["вердикт"] = "половиной"
    elif "права урезать у этого бота нет" in t:
        out["вердикт"] = "без мозга"
    m = re.search(r"правила: ([^.:;]+)", t) or re.search(r"урезано: ([^.:;$]+)", t)
    if m and "в пределах" not in m.group(1):
        out["правило"] = m.group(1).strip()[:40]
    m = re.search(r"риск: рынок: ([^;(]+)", t)
    if m:
        r = m.group(1).strip().lower()
        out["режим"] = ("боковик" if r.startswith("боков") else "поворот ширины" if "ширина" in r
                        else "рост" if "рост" in r else "падение" if "паден" in r else "тренд" if "тренд" in r
                        else r.split()[0] if r else "")
    m = re.search(r"(?:лонг|шорт), ([а-яё]+), BTC ([а-яё]+)", t)
    if m:
        out["волатильность"] = m.group(1)
        out["BTC"] = "BTC " + m.group(2)
    m = re.search(r"режим «([а-яё ]+)»", t)
    if m and "режим" not in out:
        out["режим"] = m.group(1)
    m = re.search(r"обучение: «([^»]+)»", t)
    if m:
        out["обучение"] = m.group(1)
    votes = re.findall(r"(?:—|;|:)\s*([а-яё ]{4,30}?) (за|против) \(", t)
    out["отдел-за"] = sorted({v[0].strip() for v in votes if v[1] == "за"})
    out["отдел-против"] = sorted({v[0].strip() for v in votes if v[1] == "против"})
    out["учебник"] = sorted(set(re.findall(r"учебник (У-\d+)", t)))
    out["директива"] = sorted(set(re.findall(r"\b(Ц-\d+)", t)))
    out["закон"] = sorted(set(re.findall(r"закон (Р-\d+|[A-ZА-Я]-\d+)", t)))
    m = re.search(r"помню:.*?№(А?-?\d+)", t)
    if m:
        out["память"] = "№" + m.group(1)
    if "капсул" in t:
        out["капсула"] = True
    return out


def of(row: dict) -> dict:
    """Все метки одной строки trades.csv (у закрытия — плюс метки входа из row['_entry'])."""
    act = row.get("action", "")
    tid = str(row.get("id", ""))
    closing = act in ("закрыта", "частично закрыта")
    tg: dict = {"номер": tid, "рынок": "крипта", "счёт": "арена" if tid.startswith(("А-", "A-")) else "основной",
                "стратегия": family(row.get("bot", "")), "бот": row.get("bot", ""), "монета": row.get("coin", ""),
                "сторона": row.get("side", "")}
    reason = (row.get("reason") or "").lower()
    if act == "открыта":
        tg["действие"] = "добор" if "добор" in reason else "вход"
    elif act == "частично закрыта":
        tg["действие"] = "частичный выход"
    elif act == "закрыта":
        tg["действие"] = "выход"
    else:
        tg["действие"] = "добор" if "добор" in reason or "увелич" in act else act or "?"
    entry = row.get("_entry") if closing else row
    if entry:
        tg.update({k: v for k, v in brain_tags(entry.get("brain", "")).items() if v})
    if closing:
        res = _f(row.get("result_usd"))
        tg["итог"] = "плюс" if res > 0 else "минус" if res < 0 else "ноль"
        tg["выход"] = exit_kind(row.get("reason", ""))
        if tg["выход"] != "золотой стоп" and "золот" in (row.get("reason") or "").lower():
            tg["золотой стоп"] = True
    return tg


def words(tg: dict) -> list[str]:
    """Метки одной строкой-списком (для показа и поиска): #сетка #шорт #ADA #М-0212-1901-grid-ADA …"""
    out = []
    for k, v in tg.items():
        if k == "номер" or v in ("", None, False, [], "?"):
            continue
        if v is True:
            out.append(k)
        elif isinstance(v, list):
            out += [f"{k}:{x}" if k in ("отдел-за", "отдел-против") else x for x in v]
        elif k == "обучение":
            out.append(f"обучение:{v}")
        elif k == "правило":
            out.append(f"правило:{v}")
        else:
            out.append(str(v))
    return out


def line(tg: dict) -> str:
    return " ".join("#" + w.replace(" ", "_") for w in words(tg))


def order_tag(bot: str, action: str, brain: str = "", reason: str = "") -> str:
    """Короткая метка для номера ордера на бирже: стратегия.действие.вердикт.режим (латиница, ≤ 18 знаков)."""
    b = brain_tags(brain)
    fam = family(bot)
    st = SHORT.get(fam, re.sub(r"[^a-z]", "", (bot or "x").lower())[:3] or "x")
    act = ACT_SHORT.get(action, "out" if action in ("закрыта", "частично закрыта") else "in")
    if action == "частично закрыта":
        act = "part"
    v = VERDICT_SHORT.get(b.get("вердикт", ""), "exit" if act in ("out", "part") else "na")
    if act in ("out", "part"):
        k = exit_kind(reason)
        v = {"цель": "tp", "стоп": "sl", "золотой стоп": "gsl", "разворот рынка": "rev", "мозг": "brain",
             "Центр": "ctr", "время": "time", "защита счёта": "risk", "шаг сетки": "step"}.get(k, "exit")
    rg = REGIME_SHORT.get(b.get("режим", ""), "na")
    return f"{st}.{act}.{v}.{rg}"


# ---------------- чтение и поиск ----------------

def _rows(p: Path):
    try:
        with Path(p).open(newline="", errors="replace") as fh:
            yield from csv.DictReader(fh)
    except OSError:
        return


def load(state_dir: Path, since: datetime, until: datetime | None = None, arena: bool = False) -> list[dict]:
    """Сделки за период с метками; файл читается построчно (служба живёт под потолком памяти)."""
    sd = Path(state_dir) / ("arena" if arena else "")
    opened: dict = {}
    out = []
    for r in _rows(sd / "trades.csv"):
        t = _ts(r.get("time_utc", ""))
        if t is None:
            continue
        key = (r.get("bot"), r.get("coin"))
        act = r.get("action", "")
        if act == "открыта":
            opened[key] = {"id": r.get("id"), "brain": r.get("brain", ""), "reason": r.get("reason", ""),
                           "time_utc": r.get("time_utc", "")}
        if until is not None and t > until:
            break
        if t >= since:
            row = {k: r.get(k, "") for k in ("id", "time_utc", "bot", "coin", "action", "side", "usd", "price",
                                              "result_usd", "fee", "reason")}
            row["brain"] = (r.get("brain") or "")[:1500] if act not in ("закрыта", "частично закрыта") else ""
            row["_entry"] = opened.get(key) if act != "открыта" else None
            row["_tags"] = of(dict(row, brain=r.get("brain", "")))
            out.append(row)
        if act == "закрыта":
            opened.pop(key, None)
    return out


def _period(q: str, now: datetime) -> tuple[datetime, datetime | None, str]:
    s = q.lower()
    if "вчера" in s:
        d0 = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
        return d0, d0 + timedelta(days=1), "вчера (UTC)"
    if "сегодня" in s:
        return now.replace(hour=0, minute=0, second=0, microsecond=0), None, "сегодня (с 00:00 UTC)"
    m = re.search(r"(\d+)\s*(дн|день|дня|сут|час|ч\b)", s)
    if m:
        n = int(m.group(1))
        if m.group(2).startswith(("час", "ч")):
            return now - timedelta(hours=n), None, f"{n} ч"
        return now - timedelta(days=min(n, 60)), None, f"{min(n, 60)} дн."
    if "месяц" in s:
        return now - timedelta(days=30), None, "30 дн."
    return now - timedelta(days=7), None, "7 дн."


def _match(word: str, tg: dict) -> bool:
    """Слово запроса совпадает с меткой: точно, началом, частью или по корню («сетке» → «сетка»)."""
    w = word.lower().replace("_", " ").lstrip("#")
    stem = w[:max(4, len(w) - 2)] if len(w) >= 5 and re.fullmatch(r"[а-яё]+", w) else None
    for x in words(tg) + [tg.get("номер", "")]:
        x = str(x).lower()
        if w == x or (len(w) >= 3 and (x.startswith(w) or w in x)):
            return True
        if stem and any(p.startswith(stem) for p in re.split(r"[ :]", x)):
            return True
    return False


def _similar_key(tg: dict) -> tuple:
    return (tg.get("стратегия"), tg.get("сторона"), tg.get("режим"), tg.get("вердикт"))


def search(state_dir: Path, query: str, now: float | None = None) -> dict:
    """Разбор запроса и найденные сделки: {'rows', 'period', 'terms', 'ignored', 'similar_to'}."""
    now_dt = datetime.fromtimestamp(now, timezone.utc) if now else datetime.now(timezone.utc)
    q = " ".join((query or "").split())
    since, until, plabel = _period(q, now_dt)
    arena = "арен" in q.lower()
    similar_to = None
    m = re.search(r"похож\w*\s+(?:на\s+)?(?:сделк\w*\s+)?№?\s*(А?-?\d+)", q, re.I)
    if m:
        similar_to = m.group(1).upper().replace("A", "А")
        arena = arena or similar_to.startswith("А")
        since = min(since, now_dt - timedelta(days=30))
        plabel = "30 дн."
    rows = load(state_dir, since, until, arena=arena)
    if similar_to:
        base = next((r for r in rows if str(r["id"]).lstrip("№") == similar_to.lstrip("№")), None)
        if base is None:
            return {"rows": [], "period": plabel, "terms": [], "ignored": [], "similar_to": similar_to,
                    "missing": True, "arena": arena}
        key = _similar_key(base["_tags"])
        rows = [r for r in rows if _similar_key(r["_tags"]) == key and r["id"] != base["id"]
                and r["_tags"].get("действие") == base["_tags"].get("действие")]
        return {"rows": rows, "period": plabel, "terms": [x for x in key if x], "ignored": [], "similar_to": similar_to,
                "base": base, "arena": arena}
    ids = re.findall(r"№\s*(А?-?\d+)", q)
    if ids:
        want = {i.replace(" ", "") for i in ids}
        rows = [r for r in rows if str(r["id"]) in want or (r.get("_entry") or {}).get("id") in want]
        return {"rows": rows, "period": plabel, "terms": ["№" + i for i in ids], "ignored": [], "similar_to": None,
                "arena": arena}
    terms, ignored = [], []
    pool = rows                     # слово — метка, если оно есть хоть у одной сделки периода (даже если после
    tokens = re.findall(r"[#\wа-яёА-ЯЁ\-:«»]+", q)
    for tok in tokens:
        w = tok.strip("«»").lower()
        if not w or w in STOP or w.isdigit() or re.fullmatch(r"\d+(дн|ч)?", w) or w.startswith("арен"):
            continue
        alias = {"минус": "минус", "минусовые": "минус", "убыточные": "минус", "убыток": "минус", "убытки": "минус",
                 "плюс": "плюс", "плюсовые": "плюс", "прибыльные": "плюс", "прибыль": "плюс", "лонги": "лонг",
                 "шорты": "шорт", "входы": "вход", "выходы": "выход", "закрытия": "выход", "стопы": "стоп",
                 "сеткой": "сетка", "сетки": "сетка", "лесенки": "лесенка", "тренда": "тренд", "пробоя": "пробой",
                 "урезанные": "урезано", "половина": "половиной"}.get(w, w)
        if alias in VOCAB or any(_match(alias, r["_tags"]) for r in pool):   # других слов совпадений не осталось — честный ноль)
            terms.append(alias)
            rows = [r for r in rows if _match(alias, r["_tags"])]
        else:
            ignored.append(tok)
    return {"rows": rows, "period": plabel, "terms": terms, "ignored": ignored, "similar_to": None, "arena": arena}


def _hm(r: dict) -> str:
    return (r.get("time_utc") or "")[5:16].replace("T", " ")


def text(res: dict, limit: int = 12) -> str:
    rows = res["rows"]
    head = "🔖 Поиск по меткам"
    if res.get("similar_to"):
        if res.get("missing"):
            return f"🔖 Сделку №{res['similar_to']} за 30 дней не нашёл (номер с «А-» — арена)."
        b = res["base"]
        head = (f"🔖 Похожие на №{res['similar_to']} ({b['_tags'].get('стратегия')} {b['_tags'].get('сторона')} "
                f"{b.get('coin')}): та же стратегия, сторона, режим и решение мозга")
    head += f" · {'арена' if res.get('arena') else 'основной счёт'} · период {res['period']}"
    if res["terms"]:
        head += "\nметки: " + " ".join("#" + t.replace(" ", "_") for t in res["terms"])
    if res["ignored"]:
        head += "\nне нашёл таких меток (пропустил): " + ", ".join(res["ignored"][:6])
    if not rows:
        return head + "\n\nСделок не нашлось. Метки: /find метки — список всех меток за неделю."
    closes = [r for r in rows if r.get("action") in ("закрыта", "частично закрыта")]
    res_usd = [_f(r.get("result_usd")) for r in closes]
    plus = [x for x in res_usd if x > 0]
    minus = [x for x in res_usd if x < 0]
    lines = [head, "", f"Найдено {len(rows)}: входов и доборов {len(rows) - len(closes)}, закрытий {len(closes)}"]
    if closes:
        lines.append(f"Закрытия: в плюс {len(plus)} ({sum(plus):+.2f}$), в минус {len(minus)} ({sum(minus):+.2f}$), "
                     f"итог {sum(res_usd):+.2f}$, в среднем {sum(res_usd) / len(closes):+.2f}$ на сделку")
        by = Counter()
        usd: dict = {}
        for r in closes:
            k = r["_tags"].get("выход", "?")
            by[k] += 1
            usd[k] = usd.get(k, 0.0) + _f(r.get("result_usd"))
        lines.append("Чем закрывались: " + "; ".join(f"{k} ×{n} ({usd[k]:+.2f}$)" for k, n in by.most_common(6)))
    for fam in ("стратегия", "вердикт", "режим"):
        c = Counter(r["_tags"].get(fam) for r in rows if r["_tags"].get(fam))
        if len(c) > 1:
            lines.append(f"{fam.capitalize()}: " + ", ".join(f"{k} ×{n}" for k, n in c.most_common(5)))
    lines.append("")
    show = sorted(rows, key=lambda r: -abs(_f(r.get("result_usd")))) if len(rows) > limit else rows
    for r in show[:limit]:
        tg = r["_tags"]
        res_s = f" {_f(r.get('result_usd')):+.2f}$" if r.get("action") in ("закрыта", "частично закрыта") else ""
        ent = (r.get("_entry") or {}).get("id")
        lines.append(f"№{r['id']} {_hm(r)} {tg.get('стратегия')} {tg.get('сторона')} {r.get('coin')} "
                     f"{tg.get('действие')}{res_s}" + (f" (вход №{ent})" if ent else ""))
        lines.append("   " + " ".join("#" + w.replace(" ", "_") for w in words(tg)
                                      if w not in (tg.get("стратегия"), tg.get("сторона"), tg.get("монета"),
                                                   tg.get("действие"), "крипта", "основной"))[:400])
    if len(rows) > limit:
        lines.append(f"… ещё {len(rows) - limit}: все — CSV-файлом ниже")
    lines.append("\nЛюбую сделку целиком: «дело сделки №…», картинкой: «скрин сделки №…»")
    return "\n".join(lines)


def catalog(state_dir: Path, now: float | None = None, days: int = 7) -> str:
    """Какие метки вообще есть за неделю и сколько раз — подсказка, о чём можно спрашивать."""
    now_dt = datetime.fromtimestamp(now, timezone.utc) if now else datetime.now(timezone.utc)
    rows = load(state_dir, now_dt - timedelta(days=days))
    groups: dict[str, Counter] = {}
    for r in rows:
        for k, v in r["_tags"].items():
            if k in ("номер", "бот", "монета", "решение", "память", "рынок", "счёт"):
                continue
            for x in (v if isinstance(v, list) else [v]):
                if x not in ("", None, False):
                    groups.setdefault(k, Counter())[k if x is True else str(x)] += 1
    lines = [f"🔖 Метки сделок основного счёта за {days} дн. ({len(rows)} сделок). Спрашивай любыми сочетаниями: "
             "«/find сетка минус вчера», «/find золотой стоп 3 дня», «/find похожие на 705», «/find урезано боковик»."]
    for k, c in groups.items():
        lines.append(f"• {k}: " + ", ".join(f"{x} ×{n}" for x, n in c.most_common(8)))
    lines.append("Плюс номер решения мозга (М-ДДММ-ЧЧММ-бот-монета), номер сделки, монета и имя бота.")
    return "\n".join(lines)


def csv_bytes(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["номер", "время_utc", "стратегия", "бот", "монета", "действие", "сторона", "сумма_usd", "результат_usd",
                "выход", "решение_мозга", "вердикт", "режим", "метки", "номер_входа", "причина_бота"])
    for r in rows:
        tg = r["_tags"]
        w.writerow([r["id"], (r.get("time_utc") or "")[:19].replace("T", " "), tg.get("стратегия"), r.get("bot"),
                    r.get("coin"), tg.get("действие"), tg.get("сторона"), r.get("usd"), r.get("result_usd"),
                    tg.get("выход", ""), tg.get("решение", ""), tg.get("вердикт", ""), tg.get("режим", ""), line(tg),
                    (r.get("_entry") or {}).get("id", ""), " ".join((r.get("reason") or "").split())])
    return ("﻿" + buf.getvalue()).encode("utf-8")


VOCAB = ({w for _, w in EXIT_KINDS} | set(FAMILY.values()) | {"плюс", "минус", "ноль", "лонг", "шорт", "вход", "добор",
         "выход", "полный", "половиной", "урезано", "боковик", "рост", "падение", "тренд", "капсула", "арена"})

HINT = re.compile(r"похож|метк|#|№\s*\d|сделк\w*\s+(по|с|где|на)\b|(минус|плюс|убыточн|прибыльн)\w*\s+сделк", re.I)


def maybe(state_dir: Path, question: str, now: float | None = None) -> str:
    """Для ИИ в группе: если вопрос похож на поиск сделок по меткам — готовый ответ поиска в контекст."""
    q = question or ""
    if not HINT.search(q):
        return ""
    try:
        res = search(state_dir, q, now)
    except Exception as e:  # noqa: BLE001 — подсказка ИИ не должна ронять ответ
        print(f"tags search error: {type(e).__name__}: {e}", flush=True)
        return ""
    if not res["terms"] and not res.get("similar_to"):
        return ""
    return "Поиск по меткам сделок (готовые цифры из базы, используй их):\n" + text(res, limit=15)
