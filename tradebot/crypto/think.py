"""Мозг думает через Claude (Станислав 01.12.2026 нажал «Да, до $4 в день»).

На сложных случаях основного счёта мозг спрашивает Claude, как опытного трейдера, с книгой трейдера (playbook.py)
и паспортом случая:
  • убыточная сделка основного счёта → кто виноват, урок, правило для испытания;
  • позиция основного счёта пошла против плана (сработало условие плана) → держать или закрыть.
Ответ — строго JSON. Что мозг делает с ответом сам:
  • «закрыть» по открытой позиции основного счёта — закрывает (это только снижение риска; THINK_ACT=off — только пишет);
  • правило «бот × признак × значение» — сразу испытание на арене ×0.5 (deputy.FastLoop.propose), вердикт по данным;
  • урок и диагноз — в Telegram, летопись и журнал размышлений think.csv.
Торговлю не ждём: вызов в отдельном потоке, ответ забирается раз в минуту. Сбой ИИ — мозг работает как раньше.
Потолок расходов в коде: THINK_BUDGET_USD (по умолчанию $4) в сутки UTC; дальше — до полуночи без вызовов.
"""
from __future__ import annotations

import csv
import json
import os
import re
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

MODEL = os.getenv("THINK_MODEL", "claude-opus-5-5")
PRICE_IN = float(os.getenv("THINK_PRICE_IN", "4")) / 1e6     # $ за токен
PRICE_OUT = float(os.getenv("THINK_PRICE_OUT", "20")) / 1e6
MAX_QUEUE = 5
URGENT = ("убыточная сделка", "позиция против плана", "позиция: спорный вход")
SHARE_LOW = float(os.getenv("THINK_SHARE_LOW", "0.6"))     # разборы — не больше 60% суточного бюджета
ACTIONS = ("держать", "закрыть", "урезать", "ничего")
HEAD = ["time_utc", "kind", "key", "cost_usd", "action", "guilty", "lesson", "rule", "did"]

SYSTEM = """Ты — мозг торговой модели (бумажный счёт, крипта, плечо до 4x), опытный трейдер и риск-менеджер.
Тебе приносят сложный случай. Ответь как профессионал фонда: коротко, по делу, по-русски.
Не придумывай данных, которых нет в случае. Цель модели — прибыль с малыми ошибками; стопы — золотое правило.

{book}

Ответь СТРОГО одним JSON-объектом без текста вокруг:
{{"diagnosis": "что произошло, 1-2 предложения",
 "guilty": "какой отдел/звено виновато (вход, ведение, стоп, режим, размер, данные, никто)",
 "lesson": "урок одной фразой",
 "action": "держать|закрыть|урезать|ничего",
 "rule": null или {{"feature": один из {features}, "value": допустимое значение этого признака}}
}}
Допустимые значения признаков: {vocab}.
rule — только если урок можно проверить как «урезать вход бота в такой обстановке»; иначе null."""


def _on(name: str, default: str = "on") -> bool:
    return os.getenv(name, default).lower() not in ("off", "no", "0", "false")


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def parse(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    if d.get("action") not in ACTIONS:
        d["action"] = "ничего"
    r = d.get("rule")
    d["rule"] = r if isinstance(r, dict) and r.get("feature") and r.get("value") else None
    return d


class Thinker:
    def __init__(self, state_dir: Path | None, persist: bool = True, call=None):
        self.dir = Path(state_dir) if state_dir else None
        self.persist = persist and self.dir is not None
        self.budget = float(os.getenv("THINK_BUDGET_USD", "4"))
        self.q: deque = deque()
        self.done: deque = deque()
        self.seen: set = set()
        self.lock = threading.Lock()
        self.busy = False
        self.call = call or self._claude            # подменяется в тестах
        self.st = {"day": "", "spent": 0.0, "calls": 0, "total": 0.0, "acts": 0, "rules": 0}
        if self.persist:
            try:
                self.st.update(json.loads((self.dir / "think.json").read_text()))
            except (OSError, ValueError):
                pass

    def enabled(self) -> bool:
        return _on("THINK") and (self.call is not self._claude or bool(os.getenv("ANTHROPIC_API_KEY")))

    def _day(self, now: float) -> None:
        d = _iso(now)[:10]
        if self.st["day"] != d:
            self.st.update(day=d, spent=0.0, calls=0)

    def left(self, now: float) -> float:
        self._day(now)
        return self.budget - self.st["spent"]

    def ask(self, kind: str, key: str, case: str, now: float, target: dict | None = None, prio: int | None = None) -> bool:
        """Поставить случай в очередь. target: {"bot", "coin", "qty"} — позиция, которую можно закрыть по ответу.
        Распределение $4 в сутки (01.12): срочное (убыток, позиция против плана, спорный вход — prio 1) берётся, пока
        бюджет не кончился; разборы и обоснования (prio 2) — только пока потрачено меньше SHARE_LOW бюджета, чтобы к
        вечеру деньги на срочное оставались."""
        if prio is None:
            prio = 1 if kind in URGENT else 2
        if not self.enabled() or key in self.seen or len(self.q) >= MAX_QUEUE or self.left(now) <= 0.05:
            return False
        if prio > 1 and self.st["spent"] >= SHARE_LOW * self.budget:
            return False
        self.seen.add(key)
        if len(self.seen) > 2000:
            self.seen = set(list(self.seen)[-1000:])
        self.q.append({"kind": kind, "key": key, "case": case, "now": now, "target": target})
        if not self.busy:
            self.busy = True
            threading.Thread(target=self._work, daemon=True).start()
        return True

    def _system(self) -> str:
        from . import playbook
        from .deputy import FastLoop
        from . import actions
        from . import codex                       # 01.12: мозг думает в рамках свода законов (азбука — не спорим)
        from . import textbook                    # 01.12: и учебник трейдера — ремесло, а не только запреты
        from ..desk import dossier                # 01.12: и досье своих стратегий — как профи в том, чем торгуем
        return SYSTEM.format(book=codex.brief() + "\n\n" + textbook.brief() + "\n\n" + dossier.brief(20000) + "\n\n" + playbook.context_text() + "\n\n" + actions.context_text(),
                             features=list(FastLoop.VOCAB),
                             vocab=json.dumps(FastLoop.VOCAB, ensure_ascii=False))

    def _claude(self, system: str, user: str) -> tuple[str, float]:
        import anthropic

        msg = anthropic.Anthropic().beta.messages.create(
            model=MODEL, max_tokens=1200, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "medium"}, system=system, messages=[{"role": "user", "content": user}])
        u = msg.usage
        cost = (u.input_tokens or 0) * PRICE_IN + (u.output_tokens or 0) * PRICE_OUT
        if msg.stop_reason == "refusal":
            return "", cost
        return "".join(b.text for b in msg.content if b.type == "text"), cost

    def _work(self) -> None:
        try:
            while True:
                with self.lock:
                    if not self.q:
                        self.busy = False
                        return
                    job = self.q.popleft()
                if self.left(job["now"]) <= 0.05:
                    continue
                try:
                    text, cost = self.call(self._system(), job["case"])
                except Exception as e:  # noqa: BLE001 — сбой ИИ не мешает мозгу
                    print(f"think error: {type(e).__name__}", flush=True)
                    continue
                with self.lock:
                    self.st["spent"] = round(self.st["spent"] + cost, 4)
                    self.st["total"] = round(self.st.get("total", 0.0) + cost, 4)
                    self.st["calls"] += 1
                    ans = parse(text)
                    if ans:
                        self.done.append({**job, "ans": ans, "cost": cost})
                    self.save()
        finally:
            self.busy = False

    def save(self) -> None:
        if not self.persist:
            return
        try:
            tmp = self.dir / "think.tmp"
            tmp.write_text(json.dumps(self.st, ensure_ascii=False))
            tmp.replace(self.dir / "think.json")
        except OSError as e:
            print(f"think.json write failed: {e}", flush=True)

    def _log(self, now, job, did: str) -> None:
        if not self.persist:
            return
        a = job["ans"]
        p = self.dir / "think.csv"
        try:
            new = not p.exists()
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(HEAD)
                w.writerow([_iso(now), job["kind"], job["key"], f"{job['cost']:.4f}", a["action"], a.get("guilty", ""),
                            a.get("lesson", ""), json.dumps(a["rule"], ensure_ascii=False) if a["rule"] else "", did])
        except OSError as e:
            print(f"think.csv write failed: {e}", flush=True)

    def drain(self, eng, fast_loop=None, arena_bots: set | None = None) -> list[str]:
        """Забрать готовые размышления и исполнить: закрыть позицию (только снижение риска), правило — на испытание."""
        from . import playbook
        out = []
        while True:
            with self.lock:
                if not self.done:
                    break
                job = self.done.popleft()
            a, t, did = job["ans"], job.get("target"), []
            now = eng.now or job["now"]
            if a["action"] in ("закрыть", "урезать") and t and job["kind"].startswith("позиция") and _on("THINK_ACT"):
                sl = eng.account.sleeves.get(t["bot"])
                pos = sl.pos(t["coin"]) if sl else None
                if pos and pos.qty and t.get("qty") and (pos.qty > 0) == (t["qty"] > 0):
                    px = eng.prices.get(t["coin"], pos.avg)
                    why = f"мозг подумал (Claude): {a.get('lesson', '')[:120]}"
                    with eng.lock:
                        if a["action"] == "закрыть":
                            eng.account.close(t["bot"], t["coin"], px, why)
                            bobj = next((b for b in eng.bots if b.name == t["bot"]), None)
                            if isinstance(getattr(bobj, "st", None), dict):
                                bobj.st[t["coin"]] = {}
                        else:                          # урезать — закрыть половину (только снижение риска)
                            eng.account.fill(t["bot"], t["coin"], -pos.qty * 0.5, px, False, why)
                    self.st["acts"] = self.st.get("acts", 0) + 1
                    did.append("закрыл позицию" if a["action"] == "закрыть" else "урезал позицию вдвое")
            r = a.get("rule")
            if r and fast_loop is not None and t:
                bot = t["bot"]
                cand = [b for b in (f"orig_{bot}", bot) if arena_bots is None or b in arena_bots]
                msg = fast_loop.propose(cand[0], r["feature"], r["value"], now) if cand else None
                if msg:
                    self.st["rules"] = self.st.get("rules", 0) + 1
                    did.append("правило на испытание")
                    out.append(msg)
            self._log(now, job, ", ".join(did))
            playbook.note(self.dir, now, "Мозг (размышление, Claude)", job["kind"],
                          f"{job['key']}: {a.get('diagnosis', '')} Урок: {a.get('lesson', '')}. Действие: {a['action']}"
                          + (f"; сделал: {', '.join(did)}" if did else ""))
            out.append(f"🧠 Мозг подумал ({job['kind']}, {job['key']}): {a.get('diagnosis', '')}\n"
                       f"   виноват: {a.get('guilty', '—')}; урок: {a.get('lesson', '—')}; решение: {a['action']}"
                       + (f" — {', '.join(did)}" if did else ""))
        if out:
            self.save()
        return out

    def text(self, now: float) -> str:
        if not _on("THINK"):
            return "🧠 Размышления через Claude: выключены (THINK=off)."
        if not self.enabled():
            return "🧠 Размышления через Claude: нет ключа ANTHROPIC_API_KEY — мозг думает без ИИ."
        left = self.left(now)
        return (f"🧠 Размышления через Claude: сегодня {self.st['calls']} случаев, ${self.st['spent']:.2f} из "
                f"${self.budget:.0f}; всего ${self.st.get('total', 0):.2f}, закрыл позиций {self.st.get('acts', 0)}, "
                f"правил на испытание {self.st.get('rules', 0)}" + ("; лимит дня исчерпан." if left <= 0.05 else "."))
