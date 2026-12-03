"""Отдел обучения — главный отдел Центра принятия решений (просьба Станислава 30.11.2026).

Сводит всё, чему научились за сутки, в одно место и закрывает цикл «данные → вывод → применение → проверка»:
  1. Собирает единую базу (braindb.build): сделки крипты и акций, решения мозга, признаки рынка, советы, сообщения.
  2. Ведёт реестр гипотез с жизненным циклом: новая → на проверке (тень/копия на арене) → подтверждена / отклонена.
     Тени арены и копии совета судятся автоматически: после 30 закрытых сделок у тени и у её базы.
     Гипотезы ученика и идеи партнёра (/idea) попадают в реестр сами.
  3. Математика входов: какие признаки рынка (теханализ, режим, фандинг, страх/жадность и т.д. из features.csv)
     в момент входа отличают прибыльные сделки от убыточных (t-статистика), и — когда сделок ≥ 150 —
     простая модель «качество входа» (логистическая регрессия) с честной проверкой на последних 30% сделок.
  4. Итог цикла в журнал обучения: что выяснили, что поняли, что применяем, что проверяем дальше, чего не хватает.
     Пишет председатель-ИИ (Claude) по докладам всех отделов; без ключа — по встроенным правилам.
  5. Этот журнал читает совет на следующий день (память), разборы Центра 9:07/21:07 и ИИ-помощник в Telegram.
Цель обучения (Станислав): стабильные 10%+ в месяц за счёт взвешенных решений на математике и данных.
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import braindb

MIN_N = 30
MODEL_MIN = 150
MODEL = os.getenv("SCHOOL_MODEL", os.getenv("REVIEW_MODEL", "claude-opus-5-5"))
SKIP_FEATURES = {"close", "support", "resistance", "oi_usd", "vol_24h_usd", "candles", "pattern", "divergence", "regime"}


# ---------- реестр гипотез ----------
def _upsert(con, hid, born, source, bot, base, kind, text, status=None, result=None):
    row = con.execute("SELECT status FROM hypotheses WHERE id=?", (hid,)).fetchone()
    now = braindb.now_iso()
    if row is None:
        con.execute("INSERT INTO hypotheses VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (hid, born, source, bot, base, kind, text, status or "новая", result or "", now))
        return "new"
    if status and row[0] != status:
        con.execute("UPDATE hypotheses SET status=?, result=?, updated=? WHERE id=?", (status, result or "", now, hid))
        return "changed"
    if result is not None:
        con.execute("UPDATE hypotheses SET result=? WHERE id=?", (result, hid))
    return None


def _bot_pnl(con, bot: str) -> tuple[int, float]:
    n, s = con.execute("SELECT COUNT(*), COALESCE(SUM(pnl),0) FROM closed WHERE source='arena' AND bot=?", (bot,)).fetchone()
    return n, s


def sync_registry(con, today: str, shadows: dict[str, str] | None = None, labels: dict | None = None,
                  learn_dirs: list[Path] = (), ideas: bool = True) -> list[str]:
    """Возвращает строки «что изменилось» для журнала."""
    changes = []
    for name, base in (shadows or {}).items():
        label = (labels or {}).get(name, name)
        n, s = _bot_pnl(con, name)
        bn, bs = _bot_pnl(con, base)
        res = f"сделок {n} / у базы {bn}; итог {s:+.0f}$ против {bs:+.0f}$"
        status = "на проверке"
        if n >= MIN_N and bn >= MIN_N:
            status = "подтверждена" if s > bs else "отклонена"
        kind = "копия совета" if name.startswith("c_") else "тень"
        r = _upsert(con, f"тень:{name}", today, "арена", name, base, kind, f"{label} (база {base})", status, res)
        if r == "changed" and status in ("подтверждена", "отклонена"):
            changes.append(f"{label}: {status} ({res})")
        elif r == "new":
            changes.append(f"в реестр: {label}")
    for d in learn_dirs:
        p = Path(d) / "learn" / "hypotheses.csv"
        for h in braindb._csv(p):
            hid = "ученик:" + re.sub(r"\W+", "_", h["text"].split(" (")[0])[:80]
            if _upsert(con, hid, h.get("born", today), "ученик", h.get("bot", ""), "", h.get("kind", ""), h["text"]) == "new":
                changes.append(f"новая гипотеза ученика: {h['text'][:120]}")
    for d in learn_dirs:                        # Mercury 2.0: гипотезы отдела разведки (scout.py)
        for h in braindb._csv(Path(d) / "scout" / "hypotheses.csv"):
            hid = "разведка:" + re.sub(r"\W+", "_", h["text"])[:80]
            if _upsert(con, hid, h.get("born", today), "разведка", h.get("bot", ""), "", h.get("kind", ""), h["text"]) == "new":
                changes.append(f"гипотеза разведки: {h['text'][:120]}")
    from . import postmortem                    # повторяющиеся ошибки из разборов сделок → гипотезы (правило 29.11)
    for src in ("main", "arena"):
        rows = [dict(zip(("base", "stage", "tags", "pnl"), r)) for r in con.execute(
            "SELECT COALESCE(NULLIF(base,''), bot), stage, tags, pnl FROM trade_lessons WHERE source=?", (src,))]
        for e in postmortem.stats(rows):
            if not e["repeat"]:
                continue
            text = (f"{e['bot']} ({'основной' if src == 'main' else 'арена'}): «{e['tag'].replace('_', ' ')}» "
                    f"в {e['k']} из {e['n']} сделок — {postmortem.APPLY.get(e['tag'], 'проверить')}")
            hid = f"урок:{src}:{e['bot']}:{e['tag']}"
            if _upsert(con, hid, today, "разборы сделок", e["bot"], e["bot"], "урок сделок", text,
                       result=f"{e['k']} из {e['n']}, итог этих сделок {e['pnl']:+.0f}$") == "new":
                changes.append(f"повторяющаяся ошибка: {text[:140]}")
    from . import lab                           # кандидаты отдела развития → реестр (на проверке — когда совет заведёт копию)
    for d in learn_dirs:
        for c in lab.candidates(Path(d)) if (Path(d) / "lab").is_dir() else []:
            p = ", ".join(f"{k}={v:g}" for k, v in sorted(c["params"].items()))
            text = (f"{c['base']} с {p}: на истории проверка {c['test_m']:+.1%}/мес против {c['base_test_m']:+.1%} у базы")
            if _upsert(con, f"развитие:{c['base']}:{p}", today, "отдел развития", c["base"], c["base"], "вариант выхода",
                       text) == "new":
                changes.append(f"кандидат отдела развития: {text}")
    from . import desks, virtual                # отделы-аналитики: ошибающиеся отделы, вредные режимы, спорные отказы мозга
    for d in [Path(x) for x in learn_dirs]:
        src = "арена" if d.name == "arena" else "основной"
        try:
            acc = desks.Pipeline(d / "tradedb").accuracy_table()
        except Exception:  # noqa: BLE001
            acc = {}
        for name, a in acc.items():
            if a["weak"] and _upsert(con, f"отдел:{src}:{name}", today, "отделы", "", "", "правила отдела",
                                     f"отдел «{name}» ({src}) угадывает следующую сделку в {a['p']:.0%} из {a['n']} — "
                                     f"хуже монетки, правила отдела пересмотреть") == "new":
                changes.append(f"отдел «{name}» ({src}) ошибается: {a['p']:.0%} из {a['n']}")
        for e in desks.knowledge(desks.load_reviews(d / "tradedb")):
            if e["status"] == "вредит":
                text = (f"{e['bot']} ({src}) в «{e['value']}»: ожидание {e['paper']['exp_r']:+.2f}R за "
                        f"{e['paper']['n']} сделок, в плюсе с вероятностью {e['paper']['p_pos']:.0%} — копия, которая в "
                        f"этом режиме не входит")
                if _upsert(con, f"знания:{src}:{e['bot']}:{e['dim']}:{e['value']}", today, "база знаний", e["bot"],
                           e["bot"], "режим рынка", text) == "new":
                    changes.append(f"база знаний: {text[:140]}")
        for e in virtual.stats(virtual.load(d)):
            if e["verdict"].startswith("отказ режет"):
                text = (f"отказ мозга «{e['reason']}» ({src}): несыгранные сделки в среднем {e['avg_pct']:+.2%} "
                        f"за {e['n']} шт. — проверить лимит на арене")
                if _upsert(con, f"отказ:{src}:{e['reason']}", today, "виртуальные сделки", "", "", "мозг", text) == "new":
                    changes.append(text[:140])
    if ideas:
        for t, kind, author, ref, text, _st in con.execute("SELECT * FROM messages WHERE kind LIKE 'заявка/идея%'"):
            if _upsert(con, f"идея:{ref or t}", (t or today)[:10], f"идея ({author})", "", "", "идея", text) == "new":
                changes.append(f"идея {author}: {text[:120]}")
    con.commit()
    return changes


# ---------- математика входов ----------
def _feature_rows(con) -> tuple[list[str], list[list[float]], list[int], list[str]]:
    """Закрытые сделки × признаки рынка в час входа. Возвращает имена признаков, X, y (1 = прибыль), время закрытия."""
    feats = {}
    for t, coin, data in con.execute("SELECT * FROM features"):
        feats[(t[:13], coin)] = json.loads(data)
    names: list[str] = []
    X, y, ts = [], [], []
    for close_utc, hold_h, coin, pnl in con.execute(
            "SELECT close_utc, hold_h, symbol, pnl FROM closed WHERE pnl IS NOT NULL ORDER BY close_utc"):
        try:
            t_in = datetime.fromisoformat(close_utc) - timedelta(hours=hold_h or 0)
        except (TypeError, ValueError):
            continue
        key = (t_in.strftime("%Y-%m-%d %H"), coin)
        f = feats.get(key) or feats.get(((t_in - timedelta(hours=1)).strftime("%Y-%m-%d %H"), coin))
        if not f:
            continue
        if not names:
            names = [k for k, v in f.items() if k not in SKIP_FEATURES and not k.startswith("fwd_")
                     and braindb._num(v) is not None]
        row = [braindb._num(f.get(k)) for k in names]
        if any(v is None or not math.isfinite(v) for v in row):
            continue
        X.append(row)
        y.append(1 if pnl > 0 else 0)
        ts.append(close_utc)
    return names, X, y, ts


def feature_edges(con) -> dict:
    names, X, y, _ = _feature_rows(con)
    out = {"n": len(y), "edges": [], "model": None}
    if len(y) < MIN_N or sum(y) < 5 or len(y) - sum(y) < 5:
        return out
    for j, nm in enumerate(names):
        w = [r[j] for r, k in zip(X, y) if k]
        l = [r[j] for r, k in zip(X, y) if not k]
        mw, ml = sum(w) / len(w), sum(l) / len(l)
        vw = sum((v - mw) ** 2 for v in w) / max(len(w) - 1, 1)
        vl = sum((v - ml) ** 2 for v in l) / max(len(l) - 1, 1)
        se = math.sqrt(vw / len(w) + vl / len(l)) or 1e-12
        out["edges"].append({"feature": nm, "win_mean": round(mw, 5), "loss_mean": round(ml, 5), "t": round((mw - ml) / se, 2)})
    out["edges"].sort(key=lambda e: -abs(e["t"]))
    out["edges"] = out["edges"][:8]
    if len(y) >= MODEL_MIN:
        from ..quant import logit_fit, logit_predict
        k = int(len(y) * 0.7)
        m = logit_fit(X[:k], y[:k])
        p = logit_predict(m, X[k:])
        test = y[k:]
        base = sum(test) / len(test)
        top = [t for t, pp in zip(test, p) if pp >= sorted(p)[len(p) // 2]]
        out["model"] = {"train": k, "test": len(test), "base_win": round(base, 3),
                        "top_half_win": round(sum(top) / len(top), 3) if top else None,
                        "features": names, "weights": [round(float(v), 6) for v in m]}
    return out


# ---------- разборы сделок (postmortem.py) ----------
def _lesson_rows(con, src: str, since: str = "") -> list[dict]:
    cols = ("id", "stage", "close_utc", "bot", "base", "pnl", "process", "outcome", "tags", "lesson")
    return [dict(zip(cols, r)) for r in con.execute(
        f"SELECT {', '.join(cols)} FROM trade_lessons WHERE source=? AND close_utc >= ? ORDER BY close_utc",
        (src, since))]


def trade_pack(con, today: str) -> dict:
    from . import postmortem
    out = {}
    for src in ("main", "arena"):
        rows = _lesson_rows(con, src)
        day = [r for r in rows if (r["close_utc"] or "")[:10] >= (datetime.fromisoformat(today) - timedelta(days=1))
               .strftime("%Y-%m-%d")]
        out[src] = {"всего": len(rows), "за_сутки": len(day),
                    "метки": [e for e in postmortem.stats(rows) if e["n"] >= 5][:12],
                    "последние_уроки": [f"№{r['id']} {r['bot']} {r['pnl']:+.0f}$: {r['lesson']}" for r in day
                                        if r["pnl"] is not None][-15:]}
    return out


def trade_lines(con) -> list[str]:
    from . import postmortem
    out = []
    for src, label in (("main", " основного портфеля"), ("arena", " арены")):
        t = postmortem.summary_text(_lesson_rows(con, src), label)
        if t:
            out.append(t)
    return out


# ---------- итог цикла ----------
LESSON_PROMPT = """Ты руководитель отдела обучения торгового мозга (бумажный счёт: крипто-фьючерсы до 4x и акции США).
Твоя опора — свод законов трейдинга (поле codex, полный текст docs/CODEX_RU.md). Законы с пометкой «азбука» не гипотезы:
их не проверяют тенями, их соблюдают; нарушение азбуки в сделках — это ошибка, ищи её и называй номер закона.
Тени и копии предлагай только для спорного (пометка «спорно» или то, чего в своде нет).
Цель — стабильные 10%+ в месяц за счёт взвешенных решений на математике, теханализе и данных. Перед тобой доклады за сутки:
совет отделов, ученик, реестр гипотез (что подтвердилось/отклонилось), математика входов (какие признаки отличают
прибыльные входы, модель «качество входа»), разборы каждой закрытой сделки с уроком (trade_lessons: что повторяется,
последние уроки), акции, прошлые уроки. Будь скептиком: меньше 30 сделок — не вывод, а наблюдение.
Ответь ОДНИМ JSON по-русски, простыми словами для не трейдера, каждое поле 1–4 коротких предложения:
{"found": "что выяснили (факты с цифрами)", "understood": "что поняли (причины, закономерности)",
 "apply": "что применяем (только то, что уже прошло проверку, или «пока ничего»)",
 "next": "что проверяем дальше (1–3 конкретные гипотезы)", "missing": "каких данных/сделок/подключений не хватает"}"""


def _codex_text() -> str:
    """Свод законов трейдинга для отдела обучения: короткий список законов и свежий раздел о рынке 2025–2026."""
    from . import codex
    try:
        full = (Path(__file__).resolve().parents[2] / "docs" / "CODEX_RU.md").read_text(encoding="utf-8")
    except OSError:
        full = ""
    from . import textbook
    from ..desk import dossier
    return (codex.brief() + ("\n\n" + full[:12000] if full else "") + "\n\n" + textbook.brief(14000)
            + "\n\n" + dossier.brief(20000))


def ai_lesson(pack: dict) -> dict | None:
    if not os.getenv("ANTHROPIC_API_KEY") or os.getenv("SCHOOL_AI", "on").lower() in ("off", "no", "0"):
        return None
    try:
        import anthropic
        client = anthropic.Anthropic()
        msg = client.beta.messages.create(
            model=MODEL, max_tokens=3000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "medium"}, system=LESSON_PROMPT,
            messages=[{"role": "user", "content": json.dumps(pack, ensure_ascii=False)[:60000]}])
        from tradebot import llm_ledger
        llm_ledger.note("центр обучения", llm_ledger.OTHER, MODEL, getattr(msg, "usage", None))
        text = "".join(b.text for b in msg.content if b.type == "text")
        m = re.search(r"\{.*\}", text, re.S)
        d = json.loads(m.group(0)) if m else None
        return {k: str(d.get(k, ""))[:800] for k in ("found", "understood", "apply", "next", "missing")} if d else None
    except Exception as e:  # noqa: BLE001 — обучение не должно мешать торговле
        print(f"school ai: {type(e).__name__}", flush=True)
        return None


def rule_lesson(pack: dict) -> dict:
    reg = pack["registry_changes"]
    fe = pack["math"]
    found = f"Закрытых сделок в базе: {pack['closed']}. " + (f"Изменения в реестре: {'; '.join(reg[:3])}." if reg else
                                                             "Новых вердиктов по гипотезам нет.")
    edges = [e for e in fe.get("edges", []) if abs(e["t"]) >= 2]
    und = ("Признаки, которые отличают прибыльные входы: " + ", ".join(f"{e['feature']} (t={e['t']})" for e in edges[:3])
           if edges else "Устойчивых закономерностей пока нет: мало сделок с признаками рынка.")
    conf = [h for h in pack["registry"] if h["status"] == "подтверждена"]
    app = ("Подтверждены на арене: " + ", ".join(h["text"][:60] for h in conf[:3]) + " — кандидаты в основной портфель (по «да»)."
           if conf else "Пока ничего: ни одна гипотеза не набрала 30 сделок.")
    nxt = "; ".join(h["text"][:80] for h in pack["registry"] if h["status"] == "новая")[:400] or "копить сделки"
    return {"found": found, "understood": und, "apply": app, "next": nxt,
            "missing": f"сделок с признаками рынка {fe.get('n', 0)} из {MODEL_MIN} нужных для модели качества входа."}


def run(state_dir: Path, arena=None, stocks_text: str = "", council_text: str = "", learn_texts: list[str] = (),
        now: float | None = None, use_ai: bool = True) -> str:
    sd = Path(state_dir)
    today = datetime.fromtimestamp(now or datetime.now(timezone.utc).timestamp(), timezone.utc).strftime("%Y-%m-%d")
    counts = braindb.build(sd)
    con = braindb.connect(sd)
    try:
        shadows, labels = {}, {}
        if arena is not None:
            from .arena import ARENA_NAMES, SHADOW_BASE
            shadows = {n: b for n, b in SHADOW_BASE.items() if n in arena.arena_names}
            labels = {n: ARENA_NAMES.get(n, n) for n in shadows}
        changes = sync_registry(con, today, shadows, labels, [sd, sd / "arena"])
        math_ = feature_edges(con)
        if math_.get("model"):
            (sd / "learning").mkdir(exist_ok=True)
            (sd / "learning" / "entry_model.json").write_text(json.dumps(math_["model"], ensure_ascii=False))
        reg = [dict(zip(("id", "born", "source", "bot", "base", "kind", "text", "status", "result", "updated"), r))
               for r in con.execute("SELECT * FROM hypotheses ORDER BY updated DESC LIMIT 60")]
        past = [dict(zip(("day", "found", "apply", "next"), r)) for r in
                con.execute("SELECT day, found, apply, next FROM lessons WHERE day < ? ORDER BY day DESC LIMIT 7", (today,))]
        pack = {"day": today, "closed": counts.get("closed", 0), "fills": counts.get("fills", 0),
                "council": council_text[:4000], "learn": list(learn_texts), "registry_changes": changes,
                "registry": [{k: h[k] for k in ("text", "status", "result")} for h in reg],
                "math": {k: v for k, v in math_.items() if k != "model"} | (
                    {"model": {k: math_["model"][k] for k in ("train", "test", "base_win", "top_half_win")}}
                    if math_.get("model") else {}),
                "stocks": stocks_text[:2000], "past_lessons": past, "codex": _codex_text(),
                "trade_lessons": trade_pack(con, today)}
        les = (ai_lesson(pack) if use_ai else None)
        who = "ИИ" if les else "правила"
        les = les or rule_lesson(pack)
        con.execute("INSERT OR REPLACE INTO lessons VALUES (?,?,?,?,?,?,?,?)",
                    (today, "центр обучения", les["found"], les["understood"], les["apply"], les["next"],
                     les["missing"], json.dumps(pack, ensure_ascii=False)[:100000]))
        con.commit()
        st = {r[0]: r[1] for r in con.execute("SELECT status, COUNT(*) FROM hypotheses GROUP BY status")}
        tl = trade_lines(con)
    finally:
        con.close()
    m = math_.get("model")
    lines = [f"🎓 Центр обучения, итог цикла {today} ({who})",
             f"База: закрытых сделок {counts.get('closed', 0)}, исполнений {counts.get('fills', 0)}, "
             f"решений мозга {counts.get('decisions', 0)}, часов признаков рынка {counts.get('features', 0)}.",
             "Гипотезы: " + ", ".join(f"{k} {v}" for k, v in sorted(st.items())) + ".",
             *tl,
             f"• Выяснили: {les['found']}", f"• Поняли: {les['understood']}", f"• Применяем: {les['apply']}",
             f"• Проверяем дальше: {les['next']}", f"• Не хватает: {les['missing']}"]
    if m:
        lines.append(f"Модель «качество входа»: на последних {m['test']} сделках вход из лучшей половины по модели "
                     f"прибылен в {m['top_half_win']:.0%} случаев против {m['base_win']:.0%} в среднем.")
    return "\n".join(lines)


def memory(state_dir: Path, days: int = 7) -> list[dict]:
    """Последние уроки — для совета (чтобы он помнил, что уже выяснили)."""
    p = braindb.db_path(state_dir)
    if not p.exists():
        return []
    con = sqlite3.connect(p)
    try:
        return [dict(zip(("day", "found", "understood", "apply", "next"), r)) for r in con.execute(
            "SELECT day, found, understood, apply, next FROM lessons ORDER BY day DESC LIMIT ?", (days,))]
    except sqlite3.Error:
        return []
    finally:
        con.close()
