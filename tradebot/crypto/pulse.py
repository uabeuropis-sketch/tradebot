"""Пульс мозга (04.12, Станислав: «мозг должен чекапить модель каждую секунду, как ты делаешь раз в полчаса, и сам
исправлять; а ты на чекапе проверяешь, что он исправил и сколько заработал за полчаса и час»).

Как у фондов: у Citadel/Millennium риск и исполнение смотрит не человек раз в полчаса, а система каждую секунду
(pre-trade и real-time risk), человек проверяет её журнал. Здесь так же:

  * каждый проход цикла (LOOP_S, 5 с) — снимок капитала основного: чистый итог за 30 мин и за час, загрузка,
    сколько сделок, учебных ставок и отказов мозга;
  * раз в PULSE_FULL_S (60 с) — те же пункты Т1–Т14, что проходит чекап Центра (autocheck.items), по живому движку;
  * новый красный пункт — сразу действие мозга, а не строка в журнале: случай «чекап: красный пункт» в размышления
    (торговая доля бюджета ИИ, срочный), где мозг даёт директиву снижения риска или правило на испытание на арене;
    по Т4 (загрузка) и Т5 (отказы) — разбор главного тормоза с готовым диагнозом; каждый красный пункт — строка
    pulse_log.csv (время, пункт, что увидел, что сделал); повтор того же пункта — не чаще раза в PULSE_REPEAT_MIN (30);
  * pulse.json — то, что Центр проверяет на чекапе: режим мозга, итог за 30 мин / час, загрузка, действия мозга
    за 30 мин / час, красные пункты сейчас.
Торговлю модуль сам не меняет: права мозга те же (снижение риска, испытание на арене); входы двигает fastmode.py.
"""
from __future__ import annotations

import csv
import json
import os
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

FILE_JSON, FILE_LOG = "pulse.json", "pulse_log.csv"


def _on() -> bool:
    return os.getenv("PULSE", "on").strip().lower() not in ("off", "no", "0")


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


class Pulse:
    def __init__(self, state_dir: Path | None, persist: bool = True):
        self.dir = Path(state_dir) if state_dir else None
        self.persist = persist and self.dir is not None
        self.eq: list[tuple[float, float]] = []      # (время, капитал основного) раз в минуту, за 65 мин
        self.acts: list[dict] = []                   # действия мозга по пульсу за час
        self.seen: dict[str, float] = {}             # пункт → когда последний раз действовали
        self.last_full = 0.0
        self.last_write = 0.0
        self.reds: list[dict] = []
        if self.persist:
            try:
                d = json.loads((self.dir / FILE_JSON).read_text())
                self.eq = [tuple(x) for x in d.get("eq", [])]
                self.acts = d.get("acts_raw", [])
                self.seen = d.get("seen", {})
            except (OSError, ValueError):
                pass

    # ---------- капитал и итог за 30 мин / час ----------
    def _equity(self, eng) -> float | None:
        try:
            return float(eng.account.equity(eng.prices or {}))
        except Exception:  # noqa: BLE001
            return None

    def pnl(self, now: float, minutes: float) -> float | None:
        if not self.eq:
            return None
        t0 = now - minutes * 60
        old = [e for t, e in self.eq if t <= t0 + 30]
        if not old:
            return None
        return self.eq[-1][1] - old[-1]

    # ---------- главный шаг ----------
    def step(self, eng, now: float | None = None, thinker=None) -> list[str]:
        """Каждый проход цикла. Возвращает тексты действий (для журнала Центра), обычно пусто."""
        if not _on() or eng is None or hasattr(eng, "arena_names"):
            return []
        now = now or time.time()
        eq = self._equity(eng)
        if eq is not None and (not self.eq or now - self.eq[-1][0] >= 60):
            self.eq.append((now, eq))
            self.eq = [x for x in self.eq if now - x[0] <= 65 * 60]
        out: list[str] = []
        if now - self.last_full >= float(os.getenv("PULSE_FULL_S", "60")):
            self.last_full = now
            out = self._full(eng, now, thinker)
            try:                              # 04.12 отборщик: книга по полкам рынка раз в SELECT_EVERY_S (код, мс)
                from ..kb import detect as kbdetect, select as kbselect
                due = now - getattr(self, "last_sel", 0) >= float(os.getenv("SELECT_EVERY_S", "300"))
                if not due and kbselect.enabled():   # 04.12 загрузка ниже нормы и мозг кого-то не пускает — пересборка сейчас
                    due = kbselect.heal_due(eng, getattr(eng, "_kb_select", None))
                if kbselect.enabled() and due:
                    self.last_sel = now
                    with getattr(eng, "lock", None) or _Null():
                        kbselect.hour(eng, kbdetect(eng))
            except Exception:  # noqa: BLE001 — отборщик не должен ронять пульс
                pass
            if now - getattr(self, "last_pess", 0) >= 300:   # 04.12 оценка вето пессимиста: сберёг или стоил
                self.last_pess = now
                try:
                    from . import pessimist
                    self.pess = pessimist.score(eng)
                except Exception:  # noqa: BLE001
                    pass
            from . import rights              # 04.12 права мозга: сроки, автооткат правок в минусе, задачи отделам
            if rights.enabled():
                out += rights.get(eng).tick(eng, now)
        if now - self.last_write >= 60 or out:
            self.last_write = now
            self.save(eng, now)
        return out

    def _full(self, eng, now: float, thinker) -> list[str]:
        from . import autocheck
        sd = self.dir or Path(getattr(eng.cfg, "state_dir", "."))
        rows = autocheck.items(sd, eng, now)
        self.reds = [r for r in rows if r.get("ok") is False]
        rep = float(os.getenv("PULSE_REPEAT_MIN", "30")) * 60
        out = []
        for r in self.reds:
            code = r["code"]
            if now - self.seen.get(code, 0) < rep:
                continue
            self.seen[code] = now
            diag = r["detail"]
            if code in ("Т4", "Т5"):
                diag += "; держит входы: " + brake(eng)
            did = act(thinker, code, r["name"], diag, now)
            fix = code_act(eng, code, now)       # 04.12: код действует в ту же минуту, ИИ — следом
            if fix:
                did = fix + "; " + did
            self._log(now, code, r["name"], diag, did)
            self.acts.append({"t": now, "code": code, "what": diag[:200], "did": did})
            if code in CENTER_CODES:
                continue                         # без строки в Telegram: она стала бы новой тревогой о тревогах
            out.append(f"🫀 Пульс мозга: {code} {r['name']} — {diag[:200]}. Сделал: {did}")
        self.acts = [a for a in self.acts if now - a["t"] <= 3600]
        return out

    def _log(self, now, code, name, diag, did) -> None:
        if not self.persist:
            return
        p = self.dir / FILE_LOG
        try:
            new = not p.exists()
            with p.open("a", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["time_utc", "code", "name", "saw", "did"])
                w.writerow([_iso(now), code, name, diag[:300], did[:200]])
        except OSError:
            pass

    def snapshot(self, eng, now: float) -> dict:
        from . import fastmode
        st = getattr(eng, "fast_stat", None) or {}
        try:
            from . import utilization
            util = utilization.load(eng)
        except Exception:  # noqa: BLE001
            util = None
        kbs = getattr(eng, "_kb_select", None) or {}
        try:
            from ..kb import LAST as KBL, select as kbselect, sense
            seen = {"shelves": [h["id"] for h in KBL.get("hits") or []], "cover": sense.coverage()["auto"],
                    "btc": (kbs or {}).get("btc"),
                    "of": sense.coverage()["shelves"], "book": kbselect.text(kbs) if kbs else ""}
        except Exception:  # noqa: BLE001
            seen = {}
        try:
            from . import exits
            ex = exits.summary()
        except Exception:  # noqa: BLE001
            ex = {}
        return {"t": now, "time_utc": _iso(now), "mode": fastmode.mode(), "mode_text": fastmode.summary(),
                "exits": ex,   # кто закрывал позиции с запуска: strategy/law/right; unowned > 0 — место вне реестра exits.OWNERS
                "sees": seen,
                "picks": [{k: r.get(k) for k in ("sid", "name", "w", "size", "level", "bot")} for r in kbs.get("picks", [])],
                "pessimist": getattr(self, "pess", None),
                "equity": self.eq[-1][1] if self.eq else None,
                "pnl_30m": self.pnl(now, 30), "pnl_60m": self.pnl(now, 60),
                "util": util, "fast_bets": st,
                "acts_30m": [a for a in self.acts if now - a["t"] <= 1800],
                "acts_60m_n": len(self.acts),
                "reds": [{"code": r["code"], "name": r["name"], "detail": r["detail"][:200]} for r in self.reds]}

    def save(self, eng, now: float) -> None:
        if not self.persist:
            return
        d = self.snapshot(eng, now)
        d.update(eq=self.eq, acts_raw=self.acts, seen=self.seen)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / (FILE_JSON + ".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False))
            tmp.replace(self.dir / FILE_JSON)
        except OSError:
            pass


class _Null:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def brake(eng) -> str:
    """Главная причина отказов мозга за последний час по журналу решений движка (если есть), иначе по статистике."""
    br = getattr(eng, "brain", None)
    c: Counter = Counter()
    # 04.12 Т-659: строки Brain.recent — списки [время, бот, монета, сторона, $, $ одобрено, вердикт, причина, …],
    # а не словари: d.get падал, и пульс всегда писал «журнала отказов нет». Читаем оба вида, запас — brain.starve.
    for d in list(getattr(br, "recent", []) or [])[-400:]:
        if isinstance(d, dict):
            bot, verdict, why = d.get("bot"), d.get("verdict"), d.get("why", "")
        elif isinstance(d, (list, tuple)) and len(d) >= 8:
            bot, verdict, why = d[1], d[6], d[7]
        else:
            continue
        if verdict == "отклонено":
            c[f"{bot}: {str(why)[:50]}"] += 1
    if not c:
        for b, w in (getattr(br, "starve", None) or {}).items():
            try:
                for _k, (_a, _r, cc) in w.items():
                    c.update({f"{b}: {str(r)[:50]}": n for r, n in cc.items()})
            except (TypeError, ValueError, AttributeError):
                continue
    if not c:
        return "отказов мозга за час нет — входов не просят боты"
    return "; ".join(f"{k} ×{v}" for k, v in c.most_common(3))


def code_act(eng, code: str, now: float) -> str:
    """04.12 (Станислав: «держит деньги — мозг поправляет в ту же секунду»): по Т4 (загрузка ниже нормы) код сам
    даёт право boost ×BOOST_UTIL на 2 ч ботам ядра, чьи стратегии в книге отборщика и кого мозг не блокирует.
    Размер каждой сделки дальше режут все законы (≤1% счёта, стопы, −3%/день). На живых деньгах права выключены."""
    if code != "Т4":
        return ""
    from . import rights
    if not rights.enabled():
        return ""
    try:
        from ..kb import live as kblive
        picks = {r["sid"] for r in (getattr(eng, "_kb_select", None) or {}).get("picks") or []}
        br = getattr(eng, "brain", None)
        blocked = set(br.blocked()) if br is not None and hasattr(br, "blocked") else set()
        k = float(os.getenv("BOOST_UTIL", "1.25"))
        got = []
        rg = rights.get(eng)
        for b in getattr(eng, "bots", []):
            n = b.name
            if n.startswith("sch_") or n in blocked or kblive.strategy_of(n) not in picks:
                continue
            if rights.boost_for(eng, n) >= k:
                continue
            msg = rg.grant(eng, {"kind": "boost", "bot": n, "val": k, "hours": 2,
                                 "why": "загрузка ниже нормы, стратегия в книге отборщика и мозг её не блокирует"},
                           now, src="пульс-код")
            if msg.startswith("✅"):
                got.append(n)
        return f"код: размер ×{k:g} на 2 ч — {', '.join(got)}" if got else ""
    except Exception as ex:  # noqa: BLE001 — действие не должно ронять пульс
        return f"код: ошибка {type(ex).__name__}"


# 05.12 (Станислав: «без бюрократии, главное — торговля»): пункты о работе самого Центра (Т10 — очередь тревог без
# ответа) — не торговля. Раньше красный Т10 будил ИИ мозга («тревоги висят — что делать трейдеру?») и слал в Telegram
# «🫀 Пульс мозга: Т10…», а эта строка сама становилась новой Т-N в той же очереди — петля «тревога о тревогах»
# (Т-1210, Т-1211, Т-1218, Т-1219 за час). Теперь такой пункт только пишется в журнал пульса; его закрывает Центр.
CENTER_CODES = ("Т10",)


def act(thinker, code: str, name: str, diag: str, now: float) -> str:
    """Действие по красному пункту: срочный случай мозгу (торговая доля бюджета ИИ). Нет ИИ — честно так и пишем."""
    if code in CENTER_CODES:
        return "пункт Центра (не торговля) — ИИ мозга не тратим, в журнале пульса"
    if thinker is None or not thinker.enabled():
        return "ИИ выключен — пункт в журнале пульса, Центр видит его на чекапе"
    case = (f"Самочекап мозга (пульс): красный пункт {code} «{name}». Что видно: {diag}.\n"
            "Ты главный трейдер. Что сделать прямо сейчас, чтобы деньги работали и риск был в рамках? "
            "Если нужна директива снижения риска, правило на испытание на арене или право главного трейдера "
            "(right, если права включены) — дай; иначе action «ничего» и диагноз одной фразой.")
    # 04.12 (аудит): тот же красный пункт (загрузка Т4 и т.п.) спрашивался срочно каждые 30 мин — 11 вызовов съели
    # дневные $4 к 00:34 NY, и мозг остался без ИИ на сутки. Теперь срочно — первый раз за сутки, повтор не чаще
    # раза в 3 ч и по темпу бюджета.
    seen = thinker.st.setdefault("pulse_seen", {}) if isinstance(getattr(thinker, "st", None), dict) else {}
    day = int(now // 86400)
    first = seen.get(code) != day
    ok = thinker.ask("чекап: красный пункт", f"pulse-{code}-{int(now // 10800)}", case, now, prio=1 if first else 2)
    if ok:
        seen[code] = day
    return "вызвал мозг (размышление, срочно)" if ok else "мозг занят или бюджет дня исчерпан — пункт в журнале"
