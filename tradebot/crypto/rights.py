"""Права главного трейдера у мозга (04.12, Станислав: «дай мозгу полномочия, как у тебя: сам строит модель, жёстко ведёт
отделы, раздаёт задачи, торгует и подстраивается под рынок — рынок важнее»).

До 04.12 мозг мог только урезать риск (директивы half/no_long/no_short/no_add/lock) и испытывать правила на арене.
Здесь — пять прав, которыми он пользуется полем "right" в ответе размышления (think.py), по одному за раз:

  bot_on  — включить бота, которого книга режимов или план мозга сейчас не пускают (на срок, ≤ RIGHTS_MAX_H);
  bot_off — выключить новые входы бота (выходы и стопы работают);
  share   — доля бота в книге основного ×0,5…×2 (после всех множителей книги; рамки 5–50% — закон #282);
  boost   — размер новых входов бота ×1…×1,5 (дальше его режут все лимиты мозга как обычно);
  param   — параметр бота (шаг, тейк, стоп, уровни, окна) в коридоре ×0,5…×2 от исходного; ноль не трогаем
            (включить стоп, которого не было, — новое правило, не подстройка);
  task    — задача отделу со сроком: отдел (по описи staff.ROSTER) должен обновить свой отчёт до срока;
            не сделал — вес его голоса в решениях ×0,5 на сутки (decide._w), сделал — вес назад.

Предохранители (не отменяются ни одним правом): законы свода, стоп у каждой позиции, сделка ≤1%, дневной стоп,
−20% от пика, «против рынка», встречные позиции. Каждое право — строка rights_log.csv с номером П-N; не чаще одного
права на бота за RIGHTS_GAP_H (2 ч) и RIGHTS_MAX_PER_H (6) в час всего; правка, после которой рукав бота потерял
≥ RIGHTS_ROLLBACK (2%) от своего капитала на момент правки, откатывается сама. На живых деньгах права не действуют.
Включение — BRAIN_RIGHTS=on (карточка Станислава 04.12).
"""
from __future__ import annotations

import csv
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

KINDS = ("bot_on", "bot_off", "share", "boost", "param", "task")
PARAMS = ("step", "tp", "stop", "stop_atr", "levels", "nmax", "n_in", "n_out", "first_step", "tp_atr")
FILE, LOG = "rights.json", "rights_log.csv"
CURRENT: list = []          # права основного счёта этого процесса (для decide._w)


def _f(k: str, d: float) -> float:
    try:
        return float(os.getenv(k, str(d)))
    except ValueError:
        return d


def enabled() -> bool:
    from . import fastmode
    return os.getenv("BRAIN_RIGHTS", "off").strip().lower() in ("on", "yes", "1") and not fastmode.live_money()


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


class Rights:
    def __init__(self, state_dir: Path | None, persist: bool = True):
        self.dir = Path(state_dir) if state_dir else None
        self.persist = persist and self.dir is not None
        self.items: list[dict] = []          # действующие права
        self.tasks: list[dict] = []
        self.pen: dict[str, float] = {}      # отдел → до какого времени вес ×0,5
        self.n = 0
        if self.persist:
            try:
                d = json.loads((self.dir / FILE).read_text())
                self.items, self.tasks, self.pen, self.n = d.get("items", []), d.get("tasks", []), d.get("pen", {}), d.get("n", 0)
            except (OSError, ValueError):
                pass

    # ---------- чтение из торговли ----------
    def active(self, now: float, kind: str, bot: str) -> dict | None:
        for it in self.items:
            if it["kind"] == kind and it["bot"] == bot and it["until"] > now:
                return it
        return None

    def boost(self, now: float, bot: str) -> float:
        it = self.active(now, "boost", bot)
        return float(it["val"]) if it else 1.0

    def tilt(self, w: dict, now: float) -> dict:
        """Доли книги основного: множители мозга, затем рамки 5–50% и нормировка (закон #282)."""
        mults = {it["bot"]: float(it["val"]) for it in self.items if it["kind"] == "share" and it["until"] > now}
        if not mults:
            return w
        w2 = {b: v * mults.get(b, 1.0) for b, v in w.items()}
        tot = sum(w2.values()) or 1.0
        w2 = {b: v / tot for b, v in w2.items()}
        lo, hi = _f("RIGHTS_SHARE_MIN", 0.05), _f("RIGHTS_SHARE_MAX", 0.50)
        for _ in range(5):                    # рамки с перераспределением излишка
            over = {b: v - hi for b, v in w2.items() if v > hi}
            under = {b: lo - v for b, v in w2.items() if 0 < v < lo and b in mults}
            if not over and not under:
                break
            for b in over:
                w2[b] = hi
            for b in under:
                w2[b] = lo
            free = [b for b in w2 if b not in over and b not in under and w2[b] > 0]
            rest = 1.0 - sum(w2.values())
            fs = sum(w2[b] for b in free) or 1.0
            for b in free:
                w2[b] += rest * w2[b] / fs
        return w2

    def dept_mult(self, dept: str, now: float | None = None) -> float:
        now = now or time.time()
        d = (dept or "").lower().replace("отдел ", "").strip()
        for k, until in self.pen.items():
            kk = k.lower().replace("отдел ", "").strip()
            if until > now and d and (d.startswith(kk[:6]) or kk.startswith(d[:6])):
                return 0.5
        return 1.0

    # ---------- право мозга ----------
    def grant(self, eng, r: dict, now: float, src: str = "мозг") -> str:
        """Применить право. Возвращает текст для журнала (начинается с «✅ П-N» или «⛔»)."""
        if not enabled():
            return "⛔ права мозга выключены (BRAIN_RIGHTS=off или живые деньги)"
        if not isinstance(r, dict) or r.get("kind") not in KINDS:
            return "⛔ неизвестное право"
        kind, bot = r["kind"], str(r.get("bot") or "")
        why = " ".join(str(r.get("why") or "").split())[:200]
        if len(why) < 10:
            return "⛔ право без довода не принимается"
        hours = max(0.5, min(_f("RIGHTS_MAX_H", 24), float(r.get("hours") or 4)))
        recent = [it for it in self.items + self.tasks if now - it["t"] < 3600]
        if len(recent) >= int(_f("RIGHTS_MAX_PER_H", 6)):
            return "⛔ лимит прав в час исчерпан"
        if kind == "task":
            return self._task(r, now, hours, why)
        bobj = next((b for b in getattr(eng, "bots", []) if b.name == bot), None)
        if bobj is None:
            return f"⛔ нет бота {bot}"
        gap = _f("RIGHTS_GAP_H", 2) * 3600
        if any(it["bot"] == bot and now - it["t"] < gap for it in self.items):
            return f"⛔ у {bot} уже была правка меньше {gap / 3600:g} ч назад — одна за раз, чтобы видеть, что сработало"
        it = {"t": now, "until": now + hours * 3600, "kind": kind, "bot": bot, "why": why, "src": src}
        if kind == "share":
            it["val"] = max(0.5, min(2.0, float(r.get("val") or 1)))
        elif kind == "boost":
            # 05.12 мандат управляющего (Станислав 08:24 UTC «×0,5–×2»): в режиме обучения на демо boost до ×2
            from . import learning
            bmax = _f("LEARN_BOOST_MAX", 2.0) if learning.on() else _f("RIGHTS_BOOST_MAX", 1.5)
            it["val"] = max(1.0, min(bmax, float(r.get("val") or 1)))
        elif kind == "param":
            name = str(r.get("param") or "")
            if name not in PARAMS or not hasattr(bobj, name):
                return f"⛔ параметр {name} не из разрешённых ({', '.join(p for p in PARAMS if hasattr(bobj, p))})"
            old = getattr(bobj, name)
            if not isinstance(old, (int, float)) or isinstance(old, bool) or not old:
                return f"⛔ {bot}.{name}={old!r} — ноль или не число, это новое правило, не подстройка"
            new = float(r.get("val") or old)
            new = max(old * 0.5, min(old * 2.0, new))
            if isinstance(old, int):
                new = max(1, int(round(new)))
            setattr(bobj, name, new)
            it.update(param=name, old=old, val=new)
        else:
            it["val"] = 1
        try:
            sl = eng.account.sleeves.get(bot)
            it["eq0"] = float(sl.equity(eng.prices or {})) if sl is not None else 0.0
        except Exception:  # noqa: BLE001
            it["eq0"] = 0.0
        if kind == "bot_off":
            # 04.12 единая модель: снятие условием, а не часами — режим рынка при выключении и итог учебных сделок
            it["desk0"] = _desk_state(eng)
            try:
                sl = eng.account.sleeves.get(bot)
                it["n0"] = int(sl.wins + sl.losses) if sl is not None else 0
                it["c0"] = float(sl.realized - sl.fees - sl.funding) if sl is not None else 0.0
            except Exception:  # noqa: BLE001
                it["n0"], it["c0"] = 0, 0.0
        self.n += 1
        it["id"] = f"П-{self.n}"
        self.items.append(it)
        txt = (f"✅ {it['id']} {kind} {bot}" + (f".{it['param']} {it['old']}→{it['val']}" if kind == "param"
                                                 else f" ×{it['val']}" if kind in ("share", "boost") else "")
               + f" на {hours:g} ч: {why}")
        self._log(now, it["id"], "дано", txt)
        self.save()
        return txt

    def _task(self, r: dict, now: float, hours: float, why: str) -> str:
        from . import staff
        dept = str(r.get("dept") or r.get("bot") or "")
        row = next((x for x in staff.ROSTER if x[0].lower().startswith(dept.lower()) and dept), None)
        if row is None:
            return f"⛔ нет отдела «{dept}» (есть: {', '.join(x[0] for x in staff.ROSTER)})"
        self.n += 1
        t = {"id": f"П-{self.n}", "t": now, "until": now + hours * 3600, "kind": "task", "bot": row[0], "why": why,
             "files": [(d[1], d[2]) for d in row[3]], "state": "ждёт"}
        self.tasks.append(t)
        txt = f"✅ {t['id']} задача «{row[0]}» до {_iso(t['until'])[11:16]} UTC: {why}"
        self._log(now, t["id"], "задача", txt)
        self.save()
        return txt

    # ---------- каждую минуту: сроки, откаты, задачи ----------
    def tick(self, eng, now: float) -> list[str]:
        out = []
        roll = _f("RIGHTS_ROLLBACK", 0.02)
        keep = []
        for it in self.items:
            reason = ""
            if it["until"] <= now:
                reason = "срок вышел"
            elif it["kind"] == "bot_off" and _off_lift(eng, it):
                reason = _off_lift(eng, it)
            else:
                try:
                    sl = eng.account.sleeves.get(it["bot"])
                    eq = float(sl.equity(eng.prices or {})) if sl is not None else 0.0
                    if it.get("eq0", 0) > 0 and eq / it["eq0"] - 1 <= -roll:
                        reason = f"рукав −{roll:.0%} после правки — откат сам"
                except Exception:  # noqa: BLE001
                    pass
            if reason:
                if it["kind"] == "param":
                    bobj = next((b for b in getattr(eng, "bots", []) if b.name == it["bot"]), None)
                    if bobj is not None:
                        setattr(bobj, it["param"], it["old"])
                msg = f"↩️ {it['id']} {it['kind']} {it['bot']} снято: {reason}"
                self._log(now, it["id"], "снято", msg)
                if "откат" in reason or it["kind"] == "bot_off" and reason != "срок вышел":
                    out.append(msg)
            else:
                keep.append(it)
        self.items = keep
        for t in self.tasks:
            if t["state"] != "ждёт":
                continue
            if self._done(t):
                t["state"] = "сделано"
                self.pen.pop(t["bot"], None)
                self._log(now, t["id"], "сделано", f"✅ {t['id']} {t['bot']}: задача сделана")
            elif t["until"] <= now:
                t["state"] = "сорвано"
                self.pen[t["bot"]] = now + 86400
                msg = f"❗ {t['id']} {t['bot']}: задачу не сдал к сроку — вес голоса отдела ×0,5 на сутки"
                self._log(now, t["id"], "сорвано", msg)
                out.append(msg)
        self.tasks = [t for t in self.tasks if t["state"] == "ждёт" or now - t["until"] < 86400]
        if out or len(keep) != len(self.items):
            self.save()
        return out

    def _done(self, t: dict) -> bool:
        if not self.dir:
            return False
        for rel, book in t.get("files", []):
            for d in ({"осн": [self.dir], "арена": [self.dir / "arena"], "оба": [self.dir, self.dir / "arena"]}
                      .get(book, [self.dir])):
                try:
                    if (d / rel).stat().st_mtime > t["t"]:
                        return True
                except OSError:
                    continue
        return False

    def text(self, now: float) -> str:
        act = [it for it in self.items if it["until"] > now]
        tasks = [t for t in self.tasks if t["state"] == "ждёт"]
        if not act and not tasks:
            return "🎛 Права мозга: сейчас ничего не применено" + ("" if enabled() else " (выключены)")
        lines = ["🎛 Права мозга:"]
        for it in act:
            lines.append(f"• {it['id']} {it['kind']} {it['bot']}"
                         + (f".{it['param']}={it['val']}" if it["kind"] == "param" else f" ×{it['val']}")
                         + f" до {_iso(it['until'])[11:16]} UTC — {it['why'][:80]}")
        for t in tasks:
            lines.append(f"• {t['id']} задача «{t['bot']}» до {_iso(t['until'])[11:16]} UTC — {t['why'][:80]}")
        return "\n".join(lines)

    def save(self) -> None:
        if not self.persist:
            return
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / (FILE + ".tmp")
            tmp.write_text(json.dumps({"items": self.items, "tasks": self.tasks, "pen": self.pen, "n": self.n},
                                      ensure_ascii=False))
            tmp.replace(self.dir / FILE)
        except OSError:
            pass

    def _log(self, now, rid, event, text) -> None:
        if not self.persist:
            return
        p = self.dir / LOG
        try:
            new = not p.exists()
            with p.open("a", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["time_utc", "id", "event", "text"])
                w.writerow([_iso(now), rid, event, text[:300]])
        except OSError:
            pass


def boost_for(eng, bot: str) -> float:
    """Множитель размера входа по праву boost. Сетки, лесенки и DCA ведут лоты сами — им не поднимаем."""
    if any(x in bot for x in ("grid", "ladder", "dca")):
        return 1.0
    return get(eng).boost(getattr(eng, "now", 0) or 0, bot)


def get(eng) -> Rights:
    r = getattr(eng, "rights", None)
    if r is None:
        sd = getattr(getattr(eng, "cfg", None), "state_dir", None)
        r = eng.rights = Rights(sd, persist=bool(getattr(eng, "persist", False)))
        if getattr(eng, "arena_names", None) is None:
            CURRENT[:] = [r]
    return r


PROMPT = """
ПРАВА ГЛАВНОГО ТРЕЙДЕРА (включены): ты не только урезаешь риск — ты ведёшь модель. В ответе можно дать ОДНО поле
"right": {"kind": "bot_on|bot_off|share|boost|param|task", "bot": имя бота (для task — "dept": отдел),
 "val": число (share 0.5..2, boost 1..1.5 (в режиме обучения на демо до 2), param — новое значение в коридоре ×0.5..×2 от текущего),
 "param": только для param — step|tp|stop|stop_atr|levels|nmax|n_in|n_out|first_step|tp_atr,
 "hours": 1..24, "why": "довод по рынку одной фразой"}.
Пользуйся, когда видишь по рынку, что расстановка не та: стратегия, которой место в этом рынке, стоит — bot_on;
стратегия режет деньги — bot_off или share 0.5; хорошо идёт — share/boost; шаг или тейк не под ширину рынка — param;
отдел молчит или ошибается — task с конкретным сроком. Одна правка на бота за 2 ч; минус 2% рукава после правки —
откат сам. Законы, стопы, риск сделки, дневной стоп и «против рынка» правами не отменяются."""


OFF_LIFT_N = 3


def _desk_state(eng):
    d = getattr(eng, "desk", None)
    if d is None or getattr(d, "t", None) is None:
        main = getattr(eng, "main", None)
        d = getattr(main, "desk", None) if main is not None else None
    return getattr(d, "state", None) if d is not None else None


def _off_lift(eng, it: dict) -> str:
    """04.12 единая модель (правило №7 «паузы — условием»; аудитор, П-69): выключение бота мозгом снимается, когда
    (1) рынок перешёл в другой режим, чем при выключении (у бота новое назначение), или (2) после выключения бот закрыл
    ≥ OFF_LIFT_N учебных сделок (ставка ×0,25 на демо) и они вместе в плюсе. Срок права — только верхняя граница."""
    d0 = it.get("desk0")
    d1 = _desk_state(eng)
    if d0 is not None and d1 is not None and d1 != d0:
        return "режим рынка сменился — у бота новое назначение"
    try:
        sl = eng.account.sleeves.get(it["bot"])
        if sl is None or "n0" not in it:
            return ""
        n = int(sl.wins + sl.losses) - int(it["n0"])
        pnl = float(sl.realized - sl.fees - sl.funding) - float(it.get("c0", 0.0))
        if n >= OFF_LIFT_N and pnl > 0:
            return f"после выключения {n} учебных сделок в плюсе (${pnl:+.2f})"
    except Exception:  # noqa: BLE001
        pass
    return ""

