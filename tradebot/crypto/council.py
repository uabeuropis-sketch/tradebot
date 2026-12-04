"""Совет Центра принятия решений (просьба Станислава 29.11.2026): отделы спорят, председатель решает.

Раз в сутки (вместе с ежедневным разбором), не на каждую сделку: каждая сделка по-прежнему идёт через быстрый мозг
(brain.py, без ИИ, мгновенно). Совет работает с базой закрытых сделок (tradedb) и выводами ученика (learn).

Отделы (каждый пишет доклад с цифрами и своим предложением):
  * Аналитик — что случилось: итоги ботов, выборки, разрез по обстановке на входе.
  * Защитник — бережёт деньги и прибыль: убыточные ячейки (правила «урезать»), просадки, отдача прибыли от пика.
  * Стратег — ищет прибыль: гипотезы ученика, недобранная прибыль после выхода, сильные ячейки → новые копии.
  * Трейдер — исполнение: комиссии против итога, частые отказы мозга.
  * Ревизор — проверяет прошлые решения совета: что дали копии и правила после своего рождения.
Председатель выслушивает всех и выносит решение. С ключом ANTHROPIC_API_KEY — модель Claude (одна просьба в сутки),
без ключа или при сбое — по встроенным правилам. Решение проверяется по белому списку, лишнее отбрасывается.

Что совет делает САМ (только арена, бумага, в рамках):
  * включает/выключает выученные правила «урезать» (×0.5, только уменьшают размер) — после проверки вне выборки;
  * заводит копии ботов с другими параметрами ВЫХОДА (trail_r, stall_h, stall_min_r, take_r) в узких рамках,
    не больше MAX_COPIES живых; риск на сделку, плечо и лимиты мозга не трогает никогда;
    новые копии начинают торговать после ближайшего перезапуска службы (самообновление, /restart);
  * снимает свои копии, которые после ≥30 сделок хуже своей базы (позиции закрывает, бот на паузу).
Основной портфель совет не меняет: предлагает голосованием (кнопки Да/Нет), правку делает Центр по «да».
Журнал совета: <state>/arena/council/ГГГГ-ММ-ДД.md, состояние: <state>/arena/council.json.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from . import learn

MAX_COPIES = int(os.getenv("COUNCIL_MAX_COPIES", "8"))
MIN_TRADES = 30
OOS_MIN = 20               # правило включаем, если вне выборки ≥ 20 сделок и польза > 0
# параметры выхода, которые совет может менять сам, и их рамки
COPY_KEYS = {"trail_r": (0.5, 3.0), "stall_h": (2.0, 48.0), "stall_min_r": (0.3, 2.0), "take_r": (1.0, 5.0)}
MODEL = os.getenv("COUNCIL_MODEL", os.getenv("REVIEW_MODEL", "claude-opus-5-5"))


def state_path(arena_dir: Path) -> Path:
    return Path(arena_dir) / "council.json"


def load_state(arena_dir: Path) -> dict:
    p = state_path(arena_dir)
    try:
        d = json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        d = {}
    d.setdefault("copies", {})
    d.setdefault("retired", [])
    d.setdefault("active_rules", [])
    d.setdefault("proposals", 0)
    return d


def main_frozen(now: float | None = None) -> str:
    """Р-5: до какой даты (включительно) основной портфель заморожен; "" — не заморожен."""
    until = os.getenv("MAIN_FREEZE_UNTIL", "").strip()
    if not until:
        return ""
    day = datetime.fromtimestamp(now or datetime.now(timezone.utc).timestamp(), timezone.utc).strftime("%Y-%m-%d")
    return until if day <= until else ""


def park_proposal(arena_dir: Path, text: str, now: float | None = None) -> None:
    """Предложение для основного портфеля во время заморозки — в список к её окончанию, без голосования."""
    p = Path(arena_dir) / "council" / "frozen_proposals.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    day = datetime.fromtimestamp(now or datetime.now(timezone.utc).timestamp(), timezone.utc).strftime("%Y-%m-%d")
    with p.open("a") as fh:
        fh.write(f"- {day}: {text}\n")


def save_state(arena_dir: Path, st: dict) -> None:
    p = state_path(arena_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1))
    tmp.replace(p)


def clean_params(base: str, params: dict) -> dict | None:
    """Только параметры выхода из белого списка и в рамках. Иначе None."""
    out = {}
    for k, v in (params or {}).items():
        if k not in COPY_KEYS:
            return None
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        lo, hi = COPY_KEYS[k]
        if not lo <= v <= hi:
            return None
        out[k] = v
    return out or None


def copy_name(base: str, params: dict) -> str:
    short = {"trail_r": "tr", "stall_h": "st", "stall_min_r": "sm", "take_r": "tk"}
    tail = "_".join(f"{short[k]}{str(v).rstrip('0').rstrip('.').replace('.', 'p')}" for k, v in sorted(params.items()))
    return f"c_{base}_{tail}"


def register_copies(arena_dir: Path) -> list[str]:
    """Вызывается арены при старте: регистрирует копии совета как тени. Возвращает их имена (кроме снятых)."""
    from .arena import ARENA_BOTS, MAIN_BOTS, register_shadow
    st = load_state(arena_dir)
    names = []
    for name, c in st["copies"].items():
        if c["base"] not in ARENA_BOTS and c["base"] not in MAIN_BOTS:
            continue
        p = clean_params(c["base"], c.get("params"))
        if not p:
            continue
        register_shadow(name, c["base"], "совет · " + c.get("label", name), p)
        if name not in st["retired"]:
            names.append(name)
    return names


# ---------- отделы ----------
def _bots(rows: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in rows:
        b = out.setdefault(r["bot"], {"n": 0, "pnl": 0.0, "fees": 0.0, "base": r.get("base", r["bot"])})
        b["n"] += 1
        b["pnl"] += learn._f(r.get("pnl")) or 0
        b["fees"] += learn._f(r.get("fees")) or 0
    return out


def departments(arena_dir: Path, arena=None, today: str | None = None) -> dict:
    arena_dir = Path(arena_dir)
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rows = learn.load_index(arena_dir / "tradedb")
    st = learn.stats(rows)
    rules = learn.evaluate(learn.merge_rules(_old_rules(arena_dir), learn.find_rules(st, today)), rows)
    ex = learn.exits(rows, learn.load_after(arena_dir / "tradedb"))
    hyp = learn.hypotheses(st, ex, today)
    bots = _bots(rows)
    cst = load_state(arena_dir)
    eq = {}
    if arena is not None:
        with arena.lock:
            p = arena.prices
            for b, s in arena.account.sleeves.items():
                eq[b] = round(s.equity(p) / arena.capital_each - 1, 4)
    rep = {"today": today, "trades": len(rows)}
    rep["аналитик"] = {
        "bots": {b: {"n": v["n"], "pnl": round(v["pnl"], 2), "ret": eq.get(b)} for b, v in sorted(bots.items())},
        "strong": [s for s in st if s["feature"] != "все" and s["n"] >= MIN_TRADES and s["t"] >= 2.5][:10],
    }
    rep["защитник"] = {
        "rules": rules,
        "drawdown": {b: r for b, r in eq.items() if r <= -0.15},
        "giveback": [e for e in ex if e["n"] >= MIN_TRADES and e["give_share"] and e["give_share"] > learn.GIVEBACK_WARN],
    }
    rep["стратег"] = {
        "hypotheses": hyp[:15],
        "early_exit": [e for e in ex if e["after_n"] >= MIN_TRADES and e["after_24h"] and e["after_24h"] > learn.AFTER_WARN],
    }
    rep["трейдер"] = {"fees_eat": {b: {"pnl": round(v["pnl"], 2), "fees": round(v["fees"], 2)}
                                   for b, v in bots.items() if v["n"] >= 10 and v["fees"] > abs(v["pnl"])}}
    audit = {}
    for name, c in cst["copies"].items():
        mine = bots.get(name, {"n": 0, "pnl": 0.0})
        base = bots.get(_control(c["base"]), {"n": 0, "pnl": 0.0})
        audit[name] = {"base": c["base"], "params": c["params"], "born": c["born"], "n": mine["n"],
                       "pnl": round(mine["pnl"], 2), "base_n": base["n"], "base_pnl": round(base["pnl"], 2),
                       "retired": name in cst["retired"]}
    rep["ревизор"] = {"copies": audit, "active_rules": cst["active_rules"]}
    from . import postmortem                      # разборы каждой сделки: какие ошибки повторяются (правило 29.11)
    from . import lab                             # отдел развития: честные кандидаты с ночного прогона на истории
    rep["развитие"] = lab.candidates(arena_dir)
    from . import riskoffice                      # риск-офис: худший стресс и перекос за сутки
    rep["риск-офис"] = riskoffice.council_report(arena_dir.parent)
    rep["уроки сделок"] = [e for e in postmortem.stats(postmortem.load(arena_dir / "tradedb")) if e["n"] >= 10][:12]
    from . import inquest                         # разбор причин (01.12): повторы причин с проверкой на истории
    rep["разбор причин"] = {"повторы": inquest.repeats(inquest.load(arena_dir / "tradedb"), "арена", time.time())[:10],
                            "проверки": inquest.proposals(arena_dir / "tradedb")[-10:]}
    from . import desks, virtual                  # отделы-аналитики, база знаний, карта «режим → боты», отказы мозга
    kb = desks.write_knowledge(arena_dir / "tradedb", arena_dir)
    try:
        acc = desks.Pipeline(arena_dir / "tradedb").accuracy_table()
    except Exception:  # noqa: BLE001
        acc = {}
    rep["отделы"] = {"точность": acc, "знания": [e for e in kb if e["status"] != "мало данных"][:20],
                     "карта": desks.playbook(kb), "отказы мозга": virtual.stats(virtual.load(arena_dir))[:8]}
    from . import coinbook                        # база поведения монет: какими торговать, как себя ведут
    try:
        hist = {c: list(b) for c, b in arena.hist.items()} if arena is not None else {}
        rep["монеты"] = [r for r in coinbook.write(arena_dir, hist) if not r["verdict"].startswith("мало")][:20]
    except Exception as e:  # noqa: BLE001
        print(f"coinbook error: {type(e).__name__}: {e}", flush=True)
    from . import school                          # память: что центр обучения уже выяснил за неделю
    rep["память"] = school.memory(arena_dir.parent)
    frozen = main_frozen()                        # 04.12: заморозка Р-5 снята 01.12 — председатель не должен считать иначе
    rep["основной портфель"] = (f"заморожен до {frozen} (Р-5): правки основного копятся" if frozen else
                                "НЕ заморожен (Р-5 снята 01.12): конкретные правки основного можно предлагать в propose_main")
    return rep


def _control(base: str) -> str:
    from .arena import MAIN_BOTS
    return f"orig_{base}" if base in MAIN_BOTS else base


def _old_rules(arena_dir: Path) -> list[dict]:
    p = Path(arena_dir) / "learn" / "rules.json"
    try:
        return json.loads(p.read_text()) if p.exists() else []
    except ValueError:
        return []


# ---------- председатель ----------
def rule_chairman(rep: dict) -> dict:
    """Решение по встроенным правилам (без ИИ или при сбое)."""
    acts = {"rules_on": [], "rules_off": [], "add_copies": [], "retire": [], "propose_main": [], "why": []}
    for r in rep["защитник"]["rules"]:
        key = [r["bot"], r["feature"], r["value"]]
        if r["oos_n"] >= OOS_MIN and r["oos_gain"] > 0:
            acts["rules_on"].append(key)
        elif r["oos_n"] >= OOS_MIN and r["oos_gain"] <= 0:
            acts["rules_off"].append(key)
    for name, a in rep["ревизор"]["copies"].items():
        if not a["retired"] and a["n"] >= MIN_TRADES and a["base_n"] >= MIN_TRADES and a["pnl"] < a["base_pnl"]:
            acts["retire"].append(name)
            acts["why"].append(f"{name}: после {a['n']} сделок {a['pnl']:+.0f}$ против базы {a['base_pnl']:+.0f}$ — снимаю")
    for c in rep.get("развитие", []):              # прошли обучение и проверку на невиданной истории — первыми
        acts["add_copies"].append({"base": c["base"], "params": c["params"],
                                   "why": f"отдел развития: на проверке {c['test_m']:+.1%}/мес против {c['base_test_m']:+.1%}"})
    for e in rep["защитник"]["giveback"]:
        acts["add_copies"].append({"base": _base_of(rep, e["bot"]), "params": {"trail_r": 1.0},
                                   "why": f"{e['bot']} отдаёт {e['give_share']:.0%} лучшего хода"})
    for e in rep["стратег"]["early_exit"]:
        acts["add_copies"].append({"base": _base_of(rep, e["bot"]), "params": {"stall_h": 24.0, "stall_min_r": 1.0},
                                   "why": f"{e['bot']}: после выхода цена ещё {e['after_24h']:+.1%} в нашу сторону"})
    return acts


def _base_of(rep: dict, bot: str) -> str:
    from .arena import ARENA_BOTS
    return getattr(ARENA_BOTS.get(bot), "base", bot)


CHAIR_PROMPT = """Ты председатель совета Центра принятия решений торговых ботов (бумажный счёт, крипто-фьючерсы до 4x).
Перед тобой доклады отделов в JSON: аналитик (итоги), защитник (убыточные ячейки и проверка правил вне выборки,
просадки, отдача прибыли), стратег (гипотезы, ранние выходы), трейдер (комиссии), ревизор (что дали прошлые решения совета), память (уроки центра обучения за неделю — не повторяй уже отклонённое),
уроки сделок (разбор каждой закрытой сделки: какие ошибки повторяются по ботам — «отдали прибыль», «упустили безубыток», «рано вышли» и т.д.; repeat=true — повторяется в 30%+ из 20+ сделок, это прямой повод для копии с параметрами выхода),
риск-офис (худший стресс-тест BTC ±10% за сутки и максимум позиций в одну сторону по счетам),
развитие (кандидаты ночного прогона на году истории: лучше базы и на обучении, и на невиданной проверке — самый сильный довод для копии),
отделы (точность отделов-аналитиков: как часто их оценка сделки угадала следующую такую же; база знаний бот × режим рынка с ожиданием в R и вероятностью, что ожидание > 0; карта «режим → какие боты работают»; отказы мозга — спасали ли они от убытка по несыгранным виртуальным сделкам). Выводы с пометкой «история» — тренажёр, вес вдвое меньше бумаги.
Выслушай все стороны и прими решение. Будь скептиком: выборка меньше 30 сделок — не вывод; правило включай только
при проверке вне выборки (oos_n ≥ 20 и oos_gain > 0); не плоди копии без причины.
Ответь ОДНИМ JSON без пояснений вокруг:
{"rules_on": [[бот, признак, значение], ...], "rules_off": [[...]],
 "add_copies": [{"base": "база", "params": {"trail_r"|"stall_h"|"stall_min_r"|"take_r": число}, "why": "..."}],
 "retire": ["имя копии совета c_..."],
 "propose_main": ["ТОЛЬКО конкретная правка основного портфеля: что поменять, на что и почему (уйдёт на голосование кнопками). Нет конкретной правки — пустой список; «ничего не менять», «наблюдать» сюда не писать"],
 "why": ["2–6 строк: аргументы отделов и почему решил так, по-русски, для человека, который не трейдер"]}
Рамки: trail_r 0.5–3, stall_h 2–48, stall_min_r 0.3–2, take_r 1–5. Риск, плечо и лимиты менять нельзя."""


def ai_chairman(rep: dict) -> dict | None:
    if not os.getenv("ANTHROPIC_API_KEY") or os.getenv("COUNCIL_AI", "on").lower() in ("off", "no", "0"):
        return None
    try:
        import anthropic
        client = anthropic.Anthropic()
        msg = client.beta.messages.create(
            model=MODEL, max_tokens=4000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "medium"}, system=CHAIR_PROMPT,
            messages=[{"role": "user", "content": json.dumps(rep, ensure_ascii=False)[:60000]}])
        from tradebot import llm_ledger
        llm_ledger.note("совет отделов", llm_ledger.OTHER, MODEL, getattr(msg, "usage", None))
        text = "".join(b.text for b in msg.content if b.type == "text")
        m = re.search(r"\{.*\}", text, re.S)
        return json.loads(m.group(0)) if m else None
    except Exception as e:  # noqa: BLE001 — совет не должен мешать торговле
        print(f"council ai: {type(e).__name__}", flush=True)
        return None


def validate(acts: dict, rep: dict, cst: dict) -> dict:
    """Белый список: правила — только из найденных учеником; копии — только параметры выхода в рамках;
    снимать — только копии совета."""
    known = {(r["bot"], r["feature"], r["value"]) for r in rep["защитник"]["rules"]}
    from .arena import ARENA_BOTS, MAIN_BOTS
    out = {"rules_on": [], "rules_off": [], "add_copies": [], "retire": [], "propose_main": [],
           "why": [str(x)[:300] for x in (acts.get("why") or [])][:8]}
    for k in ("rules_on", "rules_off"):
        for r in acts.get(k) or []:
            if isinstance(r, (list, tuple)) and len(r) == 3 and tuple(r) in known:
                out[k].append(list(r))
    alive = [n for n in cst["copies"] if n not in cst["retired"]]
    room = MAX_COPIES - len(alive)
    for c in acts.get("add_copies") or []:
        if not isinstance(c, dict) or room <= 0:
            continue
        base = c.get("base", "")
        if base not in ARENA_BOTS and base not in MAIN_BOTS or base.startswith(("c_", "orig_")):
            continue
        p = clean_params(base, c.get("params"))
        if not p:
            continue
        name = copy_name(base, p)
        if name in cst["copies"] or name in ARENA_BOTS or any(x["name"] == name for x in out["add_copies"]):
            continue
        out["add_copies"].append({"name": name, "base": base, "params": p, "why": str(c.get("why", ""))[:200]})
        room -= 1
    out["retire"] = [n for n in acts.get("retire") or [] if n in cst["copies"] and n not in cst["retired"]]
    passive = ("пока ничего", "ничего не мен", "продолжать наблюд", "наблюдать", "ждать", "не менять")
    out["propose_main"] = [str(x)[:500] for x in (acts.get("propose_main") or [])
                           if not any(w in str(x).lower() for w in passive)][:2]
    return out


def apply(acts: dict, arena_dir: Path, arena=None, today: str = "") -> list[str]:
    cst = load_state(arena_dir)
    done = []
    rules = {tuple(r) for r in cst["active_rules"]}
    for r in acts["rules_on"]:
        if tuple(r) not in rules:
            rules.add(tuple(r))
            done.append(f"✅ правило «урезать ×0.5»: {r[0]} при «{r[1]}: {r[2]}»")
    for r in acts["rules_off"]:
        if tuple(r) in rules:
            rules.discard(tuple(r))
            done.append(f"↩️ снято правило: {r[0]} при «{r[1]}: {r[2]}» (вне выборки не помогло)")
    cst["active_rules"] = [list(r) for r in sorted(rules)]
    for c in acts["add_copies"]:
        cst["copies"][c["name"]] = {"base": c["base"], "params": c["params"], "born": today, "why": c["why"],
                                    "label": f"{c['base']} {c['params']}"}
        done.append(f"🧪 новая копия {c['name']}: {c['base']} {c['params']} — {c['why']} (начнёт после перезапуска)")
    for n in acts["retire"]:
        cst["retired"].append(n)
        if arena is not None:
            with arena.lock:
                for coin in list(arena.account.sleeves.get(n).positions) if n in arena.account.sleeves else []:
                    arena.account.close(n, coin, arena.prices.get(coin, 0), "совет: копия снята")
                if n in arena.account.sleeves:
                    arena.bot_paused[n] = "совет: копия хуже базы, снята"
        done.append(f"🗑 снята копия {n}")
    save_state(arena_dir, cst)
    if arena is not None:
        arena.learn_rules = rule_lookup(cst)
    return done


def rule_lookup(cst: dict) -> dict:
    """bot -> множество (признак, значение) с включённым «урезать»; для мозга арены."""
    out: dict[str, set] = {}
    for b, f, v in cst.get("active_rules", []):
        out.setdefault(b, set()).add((f, v))
    return out


def entry_buckets(eng, coin: str, qty: float) -> list[tuple[str, str]]:
    """Обстановка на входе прямо сейчас — так же, как ученик размечает сделки в базе."""
    from . import tradedb
    now = int(eng.now or 0)
    bars, btc = eng.hist.get(coin, []), eng.hist.get("BTC", [])
    r = {"side": "лонг" if qty > 0 else "шорт", "regime": tradedb._regime(bars, now),
         "btc_24h": tradedb._chg(btc, now, 24), "atr_pct": tradedb._atr_pct(bars, now)}
    return learn.buckets(r)


# ---------- один проход совета ----------
def run(arena_dir: Path, arena=None, now: float | None = None, use_ai: bool = True) -> tuple[str, list[str]]:
    """Возвращает (текст для Telegram, предложения для основного портфеля)."""
    arena_dir = Path(arena_dir)
    today = datetime.fromtimestamp(now or datetime.now(timezone.utc).timestamp(), timezone.utc).strftime("%Y-%m-%d")
    rep = departments(arena_dir, arena, today)
    if rep["trades"] == 0:
        return "🏛 Совет: в базе сделок арены пока пусто, решать не из чего.", []
    raw = ai_chairman(rep) if use_ai else None
    who = "председатель (ИИ)" if raw else "председатель (правила)"
    acts = validate(raw or rule_chairman(rep), rep, load_state(arena_dir))
    done = apply(acts, arena_dir, arena, today)
    d = rep["защитник"]
    lines = [f"🏛 Совет Центра принятия решений, {today}. Сделок в базе арены: {rep['trades']}.",
             f"Защитник: правил «урезать» найдено {len(d['rules'])}, просадка >15% у {len(d['drawdown'])}, "
             f"отдают прибыль: {len(d['giveback'])}.",
             f"Стратег: гипотез {len(rep['стратег']['hypotheses'])}, ранних выходов {len(rep['стратег']['early_exit'])}.",
             f"Трейдер: комиссии больше итога у {len(rep['трейдер']['fees_eat'])} ботов.",
             f"Ревизор: копий совета {len(rep['ревизор']['copies'])}, правил включено {len(rep['ревизор']['active_rules'])}.",
             "Отделы: " + (", ".join(f"{k} {v['p']:.0%}" for k, v in rep.get("отделы", {}).get("точность", {}).items())
                           or "ещё нет проверенных оценок") + f"; выводов в базе знаний {len(rep.get('отделы', {}).get('знания', []))}.",
             f"Решение, {who}:"]
    lines += [f"  {x}" for x in acts["why"]]
    lines += [f"  {x}" for x in done]
    if not done:
        lines.append("  изменений нет: данных для уверенного решения мало.")
    text = "\n".join(dict.fromkeys(lines))
    jd = arena_dir / "council"
    jd.mkdir(parents=True, exist_ok=True)
    (jd / f"{today}.md").write_text(f"# Совет {today}\n\n{text}\n\n## Доклады отделов\n\n```json\n"
                                    f"{json.dumps(rep, ensure_ascii=False, indent=1)[:200000]}\n```\n"
                                    f"\n## Решение (после проверки)\n\n```json\n{json.dumps(acts, ensure_ascii=False, indent=1)}\n```\n")
    return text, acts["propose_main"]
