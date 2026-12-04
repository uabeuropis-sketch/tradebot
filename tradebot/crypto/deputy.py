"""Мозг — заместитель Центра (просьба Станислава 01.12.2026: «мозг должен быть автономным, самостоятельным,
расти каждый день, находить виновного и исправлять ошибки за часы, а не раз в сутки»).

Четыре части, все без ИИ и без участия Центра:

1. Карта решений (decision_map, /deputy). Каждое решение мозга — вход, размер, выученные правила, ведение позиции,
   выход, пауза и её снятие, разворот, вызов Центра — с честным статусом на основном счёте и на арене:
   «решает сам», «только пишет», «выключено», «решает Центр». Статус читается из настоящих флагов движка,
   а не из документа: выключенное право видно как выключенное (правило «видит — значит действует»).

2. Быстрый цикл обучения (FastLoop, на каждой закрытой сделке арены, без сделок — раз в час). Раньше урок проходил путь «ученик ночью → совет ночью →
   проверка вне выборки со СЛЕДУЮЩЕГО дня» — минимум сутки-двое, и за 29.11–01.12 совет не включил ни одного правила.
   Теперь каждый час:
     урок (ячейка «бот × обстановка», где бот теряет: t ≤ −2,5 по дням и поправка Бенджамини—Хохберга, learn.find_rules)
     → испытание на арене сразу: размер входа в этой ячейке ×0.5 (только уменьшает, выходы не трогает)
     → проверка на сделках ПОСЛЕ рождения правила (по часам, не по дням): после OOS_MIN сделок польза > 0 —
       правило остаётся («подтверждено»), иначе откат. Ранний откат, если вне выборки уже потеряли EARLY_LOSS
     → правило бота основного портфеля (копии orig_*, grid…) после подтверждения — «готово к основному»:
       основной счёт меняет только Центр по правилам STRATEGY_PROCESS (до 8.12 действует Р-7: v2 без смены правил).
   На данных арены 29.11–01.12 этот цикл вынес бы 6 вердиктов (4 подтверждены, 2 откат) за 6–17 часов
   после рождения правила; суммарно +$309 на счёте арены. Совет по-прежнему раз в сутки — он ревизор цикла.

3. Спор отделов (votes / score). На каждом входе шесть отделов голосуют «за / против / воздерживаюсь» с причиной:
   Центр обучения (похожие сделки), книга ситуаций, сценарии (худшие 5% дороже 1% счёта?), режим рынка
   (отдел режима v2 или ширина рынка), ширина рынка (BTC + 60% монет), тренд монеты. Веса равные (Станислав 01.12).
   Мозг пишет итог спора в паспорт решения, а после закрытия сделки — кто был прав. Счёт правоты каждого отдела
   и «большинства» — в brain_trust.json (ключи «спор: …»), их видно в /deputy и в табеле роста.
   Пока мозг по спору только пишет: право урезать по большинству включим, когда у большинства будет 50+ проверок
   и точность выше 55% (иначе мозг слушал бы монетку).

4. Поток ошибок модели (errors_*): реестр config/errors.csv — каждая найденная ошибка модели (не убыточная сделка,
   а ошибка механики, расчёта, прав, данных): когда нашли, кто нашёл, виновный отдел, когда исправили.
   Отсюда честный ответ на «когда модель будет готова»: не дата на глаз, а тренд потока новых ошибок.
   Критерий готовности к экзамену на деньги (READY): 7 дней подряд ≤ 1 новой ошибки в день, 14 дней ни одной
   ошибки, найденной Станиславом, ни одной повторной ошибки. Прогноз даты — только когда поток падает
   (наклон по дням < 0 хотя бы на 7 днях данных), иначе «срок не назвать: ошибок не меньше».
"""
from __future__ import annotations

import csv
import json
import math
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from . import learn

EVERY_S = 3600
REACT_S = 60              # 01.12: после закрытой сделки — урок и вердикт в ту же минуту
OOS_MIN = int(os.getenv("FAST_OOS_MIN", "20"))           # сделок вне выборки для вердикта
EARLY_N, EARLY_LOSS = 8, -50.0                           # ранний откат: ≥8 сделок и правило уже «стоило» ≥$50
MAX_TRIALS = int(os.getenv("FAST_MAX_TRIALS", "10"))     # испытаний одновременно
RETRY_H = 24                                             # откатанное правило не испытываем снова сутки
MULT = 0.5
READY_DAYS, READY_RATE, READY_USER_DAYS = 7, 1.0, 14


def _on(name: str, default: str = "on") -> bool:
    return os.getenv(name, default).lower() not in ("off", "no", "0", "false")


def _ts(s: str) -> float:
    try:
        return datetime.fromisoformat(str(s)).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="minutes")


# ======================= 1. карта решений =======================
SAYS = {"сам": "✅ решает сам", "пишет": "📝 только пишет", "выкл": "⛔ выключено", "центр": "👤 решает Центр",
        "нет": "— нет на этом счёте"}


def decision_map(main, arena=None) -> list[dict]:
    """[{решение, основной, арена, что_дальше}] по настоящим флагам движков."""
    def bots(e):
        return list(getattr(e, "bots", []) or []) if e is not None else []

    def any_bot(e, attr):
        return any(getattr(b, attr, 0) for b in bots(e))

    v2 = bool(getattr(main, "v2", False))
    rows = []

    def add(name, m, a, nxt=""):
        rows.append({"решение": name, "основной": m, "арена": a if arena is not None else "нет", "дальше": nxt})

    add("вход: лимиты, цена, частота, дневной лимит", "сам", "сам")
    add("вход и размер по справке обучения/риск-офиса", "сам" if getattr(main, "brain_gates", False) else "пишет",
        "сам" if any_bot(arena, "learn_gate") or any_bot(arena, "risk_gate") else "пишет",
        "" if getattr(main, "brain_gates", False) else "BRAIN_MAIN_GATES=on")
    add("размер по выученным правилам (быстрый цикл)", "центр",
        "сам" if arena is not None and _on("FAST_LOOP") else "выкл",
        "основной: подтверждённое правило → Центр по STRATEGY_PROCESS (Р-7 до 8.12)")
    add("итог спора отделов", "пишет", "пишет", "право урезать по большинству — после 50 проверок и точности >55%")
    against = "сам" if (v2 or getattr(main, "adapt", False)) else "выкл"
    add("запрет входов против рынка", against, "сам" if getattr(arena, "adapt", False) else "пишет")
    add("запрет доборов против рынка", "сам" if any_bot(main, "no_add_against") else "выкл",
        "сам" if any_bot(arena, "no_add_against") else "выкл")
    be = any_bot(main, "guard_be")
    add("ведение: безубыток после хода в плюс", "сам" if be else "выкл", "сам" if any_bot(arena, "guard_be") else "выкл",
        "" if be else "основной: MAIN_GUARD_BE_TREND (готов, ждёт включения)")
    add("выход: стопы и тейки ботов", "сам", "сам", "мозг выходы не блокирует никогда")
    add("принудительное закрытие застрявшей позиции", "центр", "центр",
        "дозор зовёт Центр; права мозга закрывать самому нет")
    cd_main = _on("OVERSIGHT_COOLDOWN_MAIN")
    add("пауза бота после серии убытков", "сам" if cd_main else "пишет", "сам")
    add("снятие паузы", "сам", "сам", "пауза после серии снимается сама через часы; автопауза за сбои — /resume_bot")
    add("автопауза бота за странные действия", "сам", "сам")
    add("разворот портфеля по режиму рынка", "сам" if v2 else ("сам" if getattr(main, "adapt", False) else "выкл"), "сам",
        "отдел режима v2 + быстрая ступень" if v2 else "")
    add("урезание позиций против рынка при повороте",
        "сам" if getattr(main, "fast_cut_on", False) else "выкл", "сам" if getattr(arena, "adapt", False) else "выкл",
        "" if getattr(main, "fast_cut_on", False) else "основной: FAST_GUARD_CUT=off (решение по Р-7)")
    add("вызов Центра", "сам", "сам", "надзор раз в 5 мин, дозор, табель роста, чекап")
    return rows


def map_text(rows: list[dict]) -> str:
    out = ["🧠 Карта решений мозга (основной / арена):"]
    for r in rows:
        line = f"• {r['решение']}: {SAYS[r['основной']]} / {SAYS[r['арена']]}"
        if r["дальше"]:
            line += f" — {r['дальше']}"
        out.append(line)
    own = sum(1 for r in rows if r["основной"] == "сам")
    out.append(f"Сам на основном: {own} из {len(rows)}; остальное пишет, выключено или за Центром.")
    return "\n".join(out)


# ======================= 2. быстрый цикл обучения =======================
def _key(b, f, v) -> str:
    return f"{b}|{f}|{v}"


class FastLoop:
    """Испытания правил «урезать ×0.5» на арене, вердикт по сделкам после рождения правила, откат."""

    def __init__(self, arena_dir: Path | None, persist: bool = True):
        self.dir = Path(arena_dir) if arena_dir else None
        self.persist = persist and self.dir is not None
        self.path = self.dir / "fast_rules.json" if self.dir else None
        self.st = {"trial": {}, "kept": {}, "rolled": {}, "last": 0.0}
        self.seen = 0                                    # сколько закрытых сделок арены уже видели
        if self.persist and self.path.exists():
            try:
                self.st.update(json.loads(self.path.read_text()))
            except (OSError, ValueError):
                pass

    # правила, которые сейчас действуют: bot -> {(признак, значение)}
    def lookup(self) -> dict:
        out: dict[str, set] = {}
        for k in list(self.st["trial"]) + list(self.st["kept"]):
            b, f, v = k.split("|", 2)
            out.setdefault(b, set()).add((f, v))
        return out

    def save(self) -> None:
        if not self.persist:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.st, ensure_ascii=False, indent=1))
            tmp.replace(self.path)
        except OSError as e:
            print(f"fast_rules write failed: {e}", flush=True)

    def _log(self, now: float, what: str, key: str, info: dict) -> None:
        if not self.persist:
            return
        p = self.dir / "fast_log.csv"
        new = not p.exists()
        try:
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(["time_utc", "event", "rule", "n_in", "t_in", "oos_n", "oos_gain", "hours"])
                w.writerow([_iso(now), what, key, info.get("n", ""), info.get("t", ""), info.get("oos_n", ""),
                            info.get("oos_gain", ""), info.get("hours", "")])
        except OSError as e:
            print(f"fast_log write failed: {e}", flush=True)
        from . import playbook
        playbook.note(self.dir, now, "Мозг (учитель)", what, f"{key}: сделок {info.get('n', '')}, "
                      f"вне выборки {info.get('oos_n', '')}, польза {info.get('oos_gain', '')}$")

    VOCAB = {"сторона": ("лонг", "шорт"), "режим": ("рост", "падение", "неясно"),
             "BTC за сутки": ("падал >2%", "рос >2%", "±2%"),
             "волатильность": ("низкая <0.5%/ч", "средняя", "высокая >1.2%/ч")}

    def propose(self, bot: str, feature: str, value: str, now: float, src: str = "Claude") -> str | None:
        """Урок со стороны (размышления мозга через Claude): сразу испытание на арене ×0.5 с тем же вердиктом
        по сделкам после рождения. Неизвестный признак, занятая или недавно откатанная ячейка — отказ."""
        if value not in self.VOCAB.get(feature, ()):
            return None
        k = _key(bot, feature, value)
        old = self.st["rolled"].get(k)
        if (k in self.st["trial"] or k in self.st["kept"] or len(self.st["trial"]) >= MAX_TRIALS
                or (old and now - old.get("rolled_ts", 0) < RETRY_H * 3600)):
            return None
        r = {"born_ts": now, "born": _iso(now), "n": 0, "t": 0, "avg_pct": 0, "oos_n": 0, "oos_gain": 0.0, "src": src}
        self.st["trial"][k] = r
        self._log(now, f"испытание ({src})", k, r)
        self.save()
        return (f"🧪 Мозг ({src}): испытываю на арене «{bot} при {feature}: {value} — размер ×0.5», "
                f"вердикт после {OOS_MIN} новых сделок.")

    def step(self, rows: list[dict], now: float) -> list[str]:
        """Один проход по базе закрытых сделок арены (index.csv). Возвращает строки для Telegram."""
        from .arena import MAIN_BOTS
        msgs = []
        rows = [r for r in rows if _ts(r.get("close_utc")) <= now]
        # 1) вердикты по испытаниям
        for k, r in list(self.st["trial"].items()):
            b, f, v = k.split("|", 2)
            hit = [x for x in rows if x.get("bot") == b and _ts(x.get("close_utc")) > r["born_ts"]
                   and (f, v) in learn.buckets(x)]
            pnl = sum(learn._f(x.get("pnl")) or 0.0 for x in hit)
            r.update(oos_n=len(hit), oos_gain=round(-(1 - MULT) * pnl, 2), hours=round((now - r["born_ts"]) / 3600, 1))
            label = f"{b} при «{f}: {v}»"
            if r["oos_n"] >= OOS_MIN and r["oos_gain"] > 0:
                del self.st["trial"][k]
                r["kept_ts"] = now
                ready = b.replace("orig_", "") in MAIN_BOTS or b in MAIN_BOTS
                r["main_ready"] = ready
                self.st["kept"][k] = r
                self._log(now, "подтверждено", k, r)
                msgs.append(f"✅ Мозг: правило «{label}: размер ×0.5» подтверждено за {r['hours']:.0f} ч — "
                            f"после рождения {r['oos_n']} сделок, сберегло бы {r['oos_gain']:+.0f}$"
                            + (". Бот основного портфеля — готово к основному, решение Центра." if ready else "."))
            elif (r["oos_n"] >= OOS_MIN and r["oos_gain"] <= 0) or (r["oos_n"] >= EARLY_N and r["oos_gain"] <= EARLY_LOSS):
                del self.st["trial"][k]
                r["rolled_ts"] = now
                self.st["rolled"][k] = r
                self._log(now, "откат", k, r)
                msgs.append(f"↩️ Мозг: откат правила «{label}» через {r['hours']:.0f} ч — вне выборки "
                            f"{r['oos_n']} сделок, правило мешало бы на {r['oos_gain']:+.0f}$.")
        # подтверждённое правило тоже следим: если потом стало вредить — снимаем (откат после подтверждения)
        for k, r in list(self.st["kept"].items()):
            b, f, v = k.split("|", 2)
            hit = [x for x in rows if x.get("bot") == b and _ts(x.get("close_utc")) > r["born_ts"]
                   and (f, v) in learn.buckets(x)]
            g = round(-(1 - MULT) * sum(learn._f(x.get("pnl")) or 0.0 for x in hit), 2)
            r.update(oos_n=len(hit), oos_gain=g)
            if g < 0 and len(hit) >= 2 * OOS_MIN:
                del self.st["kept"][k]
                r["rolled_ts"] = now
                self.st["rolled"][k] = r
                self._log(now, "откат после подтверждения", k, r)
                msgs.append(f"↩️ Мозг: снял правило «{b} при «{f}: {v}»» — после {len(hit)} сделок оно в минусе {g:+.0f}$.")
        # 2) новые уроки → испытание сразу
        if len(self.st["trial"]) < MAX_TRIALS and rows:
            today = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
            for c in learn.find_rules(learn.stats(rows), today):
                k = _key(c["bot"], c["feature"], c["value"])
                old = self.st["rolled"].get(k)
                if k in self.st["trial"] or k in self.st["kept"] or (old and now - old.get("rolled_ts", 0) < RETRY_H * 3600):
                    continue
                if len(self.st["trial"]) >= MAX_TRIALS:
                    break
                r = {"born_ts": now, "born": _iso(now), "n": c["n"], "t": c["t"], "avg_pct": c["avg_pct"],
                     "oos_n": 0, "oos_gain": 0.0}
                self.st["trial"][k] = r
                self._log(now, "испытание", k, r)
                msgs.append(f"🧪 Мозг: урок — {c['bot']} при «{c['feature']}: {c['value']}» теряет "
                            f"({c['n']} сделок, в среднем {c['avg_pct']:+.2%}, t={c['t']}). Сразу на арене: размер ×0.5, "
                            f"вердикт после {OOS_MIN} новых сделок.")
        self.st["last"] = now
        self.save()
        return msgs

    def tick(self, arena, now: float, every: float = EVERY_S) -> list[str]:
        """01.12 (Станислав: «мозг живёт в торговле, а не раз в сутки»): проход на КАЖДОЙ новой закрытой сделке арены
        (не чаще раза в REACT_S), а без сделок — раз в час. Вердикт испытанию — в ту же минуту, как набралось 20 сделок."""
        if arena is None or not _on("FAST_LOOP"):
            return []
        closed = getattr(arena, "closed_n", 0)
        gap = now - float(self.st.get("last") or 0)
        if not (gap >= every or (closed != self.seen and gap >= REACT_S)):
            return []
        self.seen = closed
        rows = learn.load_index(Path(arena.cfg.state_dir) / "tradedb")
        msgs = self.step(rows, now)
        arena.fast_rules = self.lookup()
        return msgs

    def stats(self) -> dict:
        kept, rolled = self.st["kept"].values(), self.st["rolled"].values()
        hrs = [r.get("hours") for r in list(kept) + list(rolled) if r.get("hours") is not None]
        return {"trial": len(self.st["trial"]), "kept": len(self.st["kept"]), "rolled": len(self.st["rolled"]),
                "main_ready": sum(1 for r in kept if r.get("main_ready")),
                "median_h": sorted(hrs)[len(hrs) // 2] if hrs else None,
                "gain": round(sum(r.get("oos_gain", 0) for r in kept), 2)}

    def text(self) -> str:
        s = self.stats()
        out = [f"⚡ Быстрый цикл обучения (арена, на каждой закрытой сделке): испытаний {s['trial']}, подтверждено {s['kept']}, "
               f"откатов {s['rolled']}" + (f", от урока до вердикта в среднем {s['median_h']:.0f} ч" if s["median_h"] else "")
               + (f", подтверждённые сберегли {s['gain']:+.0f}$" if s["kept"] else "")
               + (f"; готово к основному: {s['main_ready']}" if s["main_ready"] else "") + "."]
        for k, r in list(self.st["trial"].items())[:5]:
            b, f, v = k.split("|", 2)
            out.append(f"  🧪 {b} при «{f}: {v}»: {r.get('oos_n', 0)}/{OOS_MIN} сделок, {r.get('oos_gain', 0):+.0f}$")
        return "\n".join(out)


# ======================= 3. спор отделов =======================
VOICES = ("обучение", "книга ситуаций", "сценарии", "режим рынка", "ширина рынка", "тренд монеты", "критик")


def votes(eng, brain, bot: str, coin: str, sign: int, learn_rep: dict, risk: dict | None) -> list[tuple[str, int, str]]:
    """[(отдел, +1 за / −1 против / 0 воздерживаюсь, причина)] — каждый отдел со своим доводом."""
    out = []
    lv = (learn_rep or {}).get("verdict")
    if lv == "за":
        out.append(("обучение", 1, f"похожие в плюс {learn_rep.get('win') or 0:.0%} на {learn_rep.get('n')} сделках"))
    elif lv in ("против", "сильно против"):
        out.append(("обучение", -1, f"похожие в плюс лишь {learn_rep.get('win') or 0:.0%} на {learn_rep.get('n')} сделках"))
    else:
        out.append(("обучение", 0, "похожих сделок мало"))
    if risk:
        if risk.get("against"):
            out.append(("книга ситуаций", -1, f"{risk.get('situation')}: вход против движения"))
        elif risk.get("contra"):              # против движения, хотя книга не велит закрывать — голос против, не «за»
            out.append(("книга ситуаций", -1, f"{risk.get('situation')}: вход против движения "
                                              f"(книга советует «{risk.get('reaction') or 'держать'}»)"))
        elif risk.get("situation") and risk.get("dir"):
            out.append(("книга ситуаций", 1, f"{risk.get('situation')}: вход по движению"))
        elif risk.get("situation"):
            out.append(("книга ситуаций", 0, f"{risk.get('situation')}: направления нет"))
        else:
            out.append(("книга ситуаций", 0, "ситуация не определена"))
        w5 = risk.get("worst5_usd")
        base = 0.0
        try:
            acc = eng.account
            base = (acc.sleeves[bot].equity(eng.prices) if getattr(eng, "loss_cap_sleeve", False)
                    else acc.equity(eng.prices))
        except Exception:  # noqa: BLE001
            base = 0.0
        if w5 is None or not base:
            out.append(("сценарии", 0, "сценариев нет"))
        elif w5 < -0.01 * base:
            out.append(("сценарии", -1, f"худшие 5% {w5:+,.0f}$ — дороже 1% счёта"))
        else:
            out.append(("сценарии", 1, f"худшие 5% {w5:+,.0f}$ — в пределах 1% счёта"))
    desk = getattr(getattr(eng, "desk", None), "state", 0) if getattr(eng, "v2", False) else getattr(eng, "mkt", 0)
    out.append(("режим рынка", (1 if desk * sign > 0 else -1) if desk else 0,
                {1: "режим рост", -1: "режим падение"}.get(desk, "режим неясен")))
    try:
        side, why = brain._breadth()
    except Exception:  # noqa: BLE001
        side, why = 0, ""
    out.append(("ширина рынка", (1 if side * sign > 0 else -1) if side else 0, why or "рынок не повернул"))
    try:
        reg = brain.advisor.context(coin)[0] if getattr(brain, "advisor", None) else 0
    except Exception:  # noqa: BLE001
        reg = 0
    out.append(("тренд монеты", (1 if reg * sign > 0 else -1) if reg else 0,
                {1: f"{coin} в росте", -1: f"{coin} в падении"}.get(reg, f"{coin} без тренда")))
    try:                                   # критик-скептик (pilot.py): ищет доводы против, его тоже проверяем итогом
        from .pilot import critic, critic_vote
        px = eng.prices.get(coin) or 0.0
        v, w = critic_vote(critic(eng, coin, sign, px, out))
        out.append(("критик", v, w))
    except Exception:  # noqa: BLE001
        out.append(("критик", 0, "нет данных"))
    return out


def tally(vs: list[tuple[str, int, str]]) -> tuple[int, str]:
    za = sum(1 for _, v, _ in vs if v > 0)
    pr = sum(1 for _, v, _ in vs if v < 0)
    side = 1 if za > pr else -1 if pr > za else 0
    return side, f"спор отделов: за {za}, против {pr}, воздержались {len(vs) - za - pr} — " + (
        "большинство за" if side > 0 else "большинство против" if side < 0 else "поровну")


def votes_text(vs) -> str:
    sym = {1: "за", -1: "против", 0: "воздерж."}
    return "; ".join(f"{d} {sym[v]} ({w})" for d, v, w in vs)


def score(trust, dec: dict, pnl: float) -> list[str]:
    """После закрытия: кто из отделов был прав. Пишем в тот же журнал доверия (ключи «спор: …»)."""
    vs = dec.get("votes") or []
    if not pnl or not vs:
        return []
    win = pnl > 0
    right, wrong = [], []
    for d, v, _ in vs:
        if v:
            hit = (v > 0) == win
            trust.mark(f"спор: {d}", hit)
            (right if hit else wrong).append(d)
    side, _ = tally(vs)
    if side:
        trust.mark("спор: большинство", (side > 0) == win)
    for d, v, _ in dec.get("advisory") or []:      # 03.12: справка альтернативных данных — прогноз → факт
        if v:
            trust.mark(f"справка: {d}", (v > 0) == win)
    out = []
    if right:
        out.append("правы: " + ", ".join(right))
    if wrong:
        out.append("ошиблись: " + ", ".join(wrong))
    return out


def debate_table(trust) -> str:
    rows = []
    for d in VOICES + ("большинство",):
        n = trust.n(f"спор: {d}")
        rows.append((d, trust.p(f"спор: {d}"), n))
    if not any(n for _, _, n in rows):
        return "🗣 Спор отделов: проверенных сделок со спором пока нет."
    from .altdata import ADVISORY
    adv = [(d, trust.p(f"справка: {d}"), trust.n(f"справка: {d}")) for d in ADVISORY]
    try:                                           # 04.12: рядом — честная мерка в деньгах (advisor.skill_map)
        from .advisor import skill_map
        money = "\n" + skill_map(trust)
    except Exception:  # noqa: BLE001
        money = ""
    return money.lstrip("\n") + "\n" + "🗣 Спор отделов — кто угадывает знак (старая мерка): " + ", ".join(
        f"{d} {p:.0%}/{n}" for d, p, n in sorted(rows, key=lambda x: -x[1]) if n) + (
        "\n   справка данных как у фондов (гипотеза, в счёт пока не идёт): " + ", ".join(
            f"{d} {p:.0%}/{n}" for d, p, n in adv if n) if any(n for *_, n in adv) else "")


def log_debate(state_dir: Path, did: str, bot: str, coin: str, sign: int, vs, verdict: str) -> None:
    p = Path(state_dir) / "debate.csv"
    try:
        new = not p.exists()
        with p.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(["decision_id", "bot", "coin", "side", "verdict", "majority"] + list(VOICES) + ["reasons"])
            side, _ = tally(vs)
            by = {d: v for d, v, _ in vs}
            w.writerow([did, bot, coin, "лонг" if sign > 0 else "шорт", verdict, side]
                       + [by.get(d, "") for d in VOICES] + [votes_text(vs)])
    except OSError as e:
        print(f"debate.csv write failed: {e}", flush=True)


# ======================= 4. поток ошибок и честный срок =======================
ERR_HEAD = ["found_utc", "fixed_utc", "found_by", "dept", "severity", "repeat", "pr", "text"]


def errors_load(path: Path) -> list[dict]:
    try:
        with Path(path).open(newline="") as fh:
            return [r for r in csv.DictReader(fh) if (r.get("found_utc") or "").strip()]
    except OSError:
        return []


def error_flow(rows: list[dict], now: float) -> dict:
    by_day = Counter(r["found_utc"][:10] for r in rows)
    if not rows:
        return {"days": [], "total": 0}
    d0 = min(by_day)
    t0 = datetime.fromisoformat(d0).replace(tzinfo=timezone.utc).timestamp()
    nd = int((now - t0) // 86400) + 1
    days = [datetime.fromtimestamp(t0 + i * 86400, timezone.utc).strftime("%Y-%m-%d") for i in range(nd)]
    counts = [by_day.get(d, 0) for d in days]
    user = [r for r in rows if "пользоват" in (r.get("found_by") or "").lower() or "станислав" in (r.get("found_by") or "").lower()]
    fix_h = sorted((_ts(r["fixed_utc"]) - _ts(r["found_utc"])) / 3600 for r in rows
                   if r.get("fixed_utc") and _ts(r["fixed_utc"]) >= _ts(r["found_utc"]) > 0)
    depts = Counter((r.get("dept") or "?") for r in rows)
    slope = None
    if len(days) >= READY_DAYS:
        xs, ys = list(range(len(days))), [math.log(c + 0.5) for c in counts]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        den = sum((x - mx) ** 2 for x in xs)
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den if den else 0.0
        icept = my - slope * mx
    forecast = None
    if slope is not None and slope < 0:
        x_hit = (math.log(READY_RATE + 0.5) - icept) / slope           # день, когда тренд опустится до ≤1 в день
        forecast = datetime.fromtimestamp(t0 + max(x_hit, len(days)) * 86400 + READY_DAYS * 86400, timezone.utc)
    last_user = max((_ts(r["found_utc"]) for r in user), default=0.0)
    tail = counts[-READY_DAYS:]
    ready = (len(counts) >= READY_DAYS and all(c <= READY_RATE for c in tail)
             and now - last_user >= READY_USER_DAYS * 86400 and not any(r.get("repeat") == "да" for r in rows
                                                                       if _ts(r["found_utc"]) >= now - READY_USER_DAYS * 86400))
    return {"days": days, "counts": counts, "total": len(rows), "user": len(user),
            "user_share": len(user) / len(rows), "fix_median_h": fix_h[len(fix_h) // 2] if fix_h else None,
            "fix_n": len(fix_h), "depts": depts.most_common(5), "slope": slope, "forecast": forecast,
            "repeats": sum(1 for r in rows if r.get("repeat") == "да"), "ready": ready,
            "last_user_days": (now - last_user) / 86400 if last_user else None}


def flow_text(f: dict) -> str:
    if not f.get("total"):
        return "🐞 Поток ошибок модели: реестр пуст."
    seq = ", ".join(f"{d[8:10]}.{d[5:7]} — {c}" for d, c in zip(f["days"], f["counts"]))
    out = [f"🐞 Поток ошибок модели (реестр config/errors.csv): всего {f['total']}; по дням: {seq}.",
           f"Нашёл Станислав: {f['user']} из {f['total']} ({f['user_share']:.0%}); повторных: {f['repeats']}."
           + (f" Исправление в среднем за {f['fix_median_h']:.0f} ч ({f['fix_n']} с отметкой времени)." if f["fix_median_h"] is not None else ""),
           "Чаще всего виноваты: " + ", ".join(f"{d} {n}" for d, n in f["depts"]) + "."]
    if f["ready"]:
        out.append("✅ Критерий готовности к экзамену на деньги выполнен (7 дней ≤1 ошибки, 14 дней без находок Станислава).")
    elif f["slope"] is None:
        out.append(f"Срок готовности: данных {len(f['days'])} дн., для тренда нужно ≥{READY_DAYS}. Честно — дату пока не назвать.")
    elif f["slope"] >= 0:
        out.append("Срок готовности: поток ошибок не падает — дату не назвать, пока не начнёт снижаться.")
    else:
        out.append(f"Срок готовности по тренду: поток падает (×{math.exp(f['slope']):.2f} в день); "
                   f"критерий выполнится около {f['forecast']:%d.%m} — прогноз пересчитывается каждый день.")
    return "\n".join(out)


# ======================= штат мозга =======================
# Мозг — не один шаблон, а штат специалистов (просьба Станислава 01.12, по образцу фондов: портфельный управляющий,
# риск-менеджер, «красная команда», трейдинг-деск, разбор после сделки). Каждый — свой код и своя метрика.
STAFF = [
    ("Контролёр лимитов", "brain._check_open", "лимиты, цена, частота, дневной стоп, против рынка — решает сам"),
    ("Аналитик входа", "advisor.learning", "похожие сделки: за / против, урезать или отказать"),
    ("Риск-специалист", "advisor.risk + scenarios", "книга ситуаций, худшие 5% сценариев"),
    ("Критик-скептик", "pilot.critic", "ищет доводы против: отделы против, догоняем, высокая волатильность"),
    ("Судья спора", "deputy.tally/score", "считает голоса отделов, после сделки — кто прав"),
    ("Ведущий позиции", "pilot.Pilot", "план сделки при открытии и ведение по нему каждую минуту"),
    ("Ремонтник", "brain._anomaly + watchdog + checkup + drills", "странные действия бота → пауза; сбои данных, учебные тревоги"),
    ("Учитель", "deputy.FastLoop", "урок на каждой закрытой сделке → испытание на арене → вердикт → откат"),
    ("Разбор после сделки", "advisor.check + postmortem", "решение против итога, урок, виновный отдел"),
]


def staff_text(main, arena=None) -> str:
    out = ["👥 Штат мозга:"]
    for name, code, job in STAFF:
        out.append(f"• {name} — {job}")
    return "\n".join(out)


# ======================= сводка /deputy =======================
# 01.12 «мозг живёт в торговле»: с какой скоростью мозг видит и действует (честно, по коду)
CLOCK = [
    ("каждая заявка бота", "проверка лимитов, справка отделов, спор, критик, решение под номером"),
    ("каждая минутная свеча", "стопы, план сделки и ведение позиции, серия убытков → перекрыть входы"),
    ("каждая закрытая сделка", "разбор с уроком, «кто прав» в споре, память похожих сделок, урок и испытание на арене"),
    ("каждая минута", "дозор: портфель против рынка, ширина рынка, убыток дня"),
    ("сделка или новая беда", "надзор в ту же минуту: серии, лимиты, паузы; без событий — раз в 5 мин"),
    ("позиция против плана, убыточная сделка", "размышление через Claude с книгой трейдера: закрыть / держать, правило на испытание"),
    ("раз в час", "чекап, риск-офис, свечи «после выхода» в базу; совет и отдел развития — ночью"),
]


def lag_line(lags) -> str:
    """Замер на сервере: от закрытия минутной свечи до того, как мозг увидел её (опрос) и закончил все решения."""
    xs = list(lags or [])[-500:]
    if not xs:
        return "  задержка: замер начнётся после запуска"
    see = sorted(x[0] for x in xs)
    done = sorted(x[0] + x[1] for x in xs)
    q = lambda v, p: v[min(len(v) - 1, int(p * len(v)))]   # noqa: E731
    return (f"  задержка «свеча закрылась → мозг решил» по {len(xs)} проходам: медиана {q(done, 0.5):.1f} с, "
            f"90% — до {q(done, 0.9):.1f} с (из них увидеть цену: медиана {q(see, 0.5):.1f} с)")


def clock_text(lags=None) -> str:
    return ("⏱ Скорость мозга (цены — минутные свечи Coinbase, опрос каждые несколько секунд):\n"
            + "\n".join(f"  • {k}: {v}" for k, v in CLOCK) + "\n" + lag_line(lags))


def text(main, arena=None, repo_root: Path | None = None, now: float | None = None) -> str:
    now = now or datetime.now(timezone.utc).timestamp()
    from . import goal
    try:
        parts = [goal.text(main, arena)]
    except Exception as ex:  # noqa: BLE001
        parts = [f"🎯 Цель 10%/мес: расчёт не удался ({type(ex).__name__})"]
    for e, lb in ((main, " · основной"), (arena, " · арена")):   # 01.12: эффективность — главный счёт мозга
        if e is not None and hasattr(e, "effbook_get"):
            try:
                parts.append(e.effbook_get().text(lb, now))
            except Exception as ex:  # noqa: BLE001
                parts.append(f"🎯 Эффективность сделок{lb}: расчёт не удался ({type(ex).__name__})")
    parts.append(map_text(decision_map(main, arena)))
    parts.append(clock_text(getattr(main, "lags", None)))
    from . import playbook
    parts.append(playbook.text(main.cfg.state_dir if getattr(main, "persist", False) else None))
    th = getattr(main, "thinker", None)
    if th is not None:
        parts.append(th.text(now))
    parts.append(staff_text(main, arena))
    fl = getattr(main, "fast_loop", None)
    if fl is not None:
        parts.append(fl.text())
    for e, lb in ((main, " · основной"), (arena, " · арена")):
        if e is not None and getattr(e, "pilot", None) is not None:
            parts.append(e.pilot.text(lb))
    trust = getattr(getattr(main.brain, "advisor", None), "trust", None)
    if trust is None:
        from .advisor import Trust
        trust = Trust(main.cfg.state_dir if getattr(main, "persist", False) else None)
    tr = [trust]
    if arena is not None:
        ta = getattr(getattr(arena.brain, "advisor", None), "trust", None)
        if ta is None:
            from .advisor import Trust
            ta = Trust(arena.cfg.state_dir if getattr(arena, "persist", False) else None)
        tr.append(ta)
    parts.append(growth_line(tr, refusals([main] + ([arena] if arena is not None else []))))
    parts.append(debate_table(merge_trust(tr)))
    root = repo_root or Path(__file__).resolve().parents[2]
    parts.append(flow_text(error_flow(errors_load(root / "config" / "errors.csv"), now)))
    return "\n\n".join(parts)


def refusals(engines) -> dict:
    """Верные отказы мозга по виртуальным сделкам (virtual.py): несыгранная сделка за сутки ушла бы в минус."""
    from . import virtual
    n = ok = 0
    for e in engines:
        if not getattr(e, "persist", False):
            continue
        for r in virtual.load(e.cfg.state_dir):
            if r.get("status") == "закрыта":
                n += 1
                ok += r.get("right") == "да"
    return {"n": n, "p": ok / n} if n else {}


def merge_trust(trusts):
    from .advisor import Trust
    t = Trust(None)
    t.st = {}
    for x in trusts:
        for k, a in x.st.items():
            s = t.st.setdefault(k, {"hit": 0, "miss": 0})
            s["hit"] += a.get("hit", 0)
            s["miss"] += a.get("miss", 0)
    return t


def growth_line(trusts, refusals: dict | None = None) -> str:
    t = merge_trust(trusts)
    n_i, p_i = t.n("урезания мозга"), t.p("урезания мозга")
    n_a, p_a = t.n("решения мозга"), t.p("решения мозга")
    vr = refusals or {}
    return ("📈 Рост мозга: урезания (урезал → сделка ушла в минус) "
            + (f"верны {p_i:.0%} из {n_i}" if n_i else "ещё не проверены")
            + (f"; отказы (несыгранная сделка была бы в минусе) верны {vr['p']:.0%} из {vr['n']}" if vr.get("n")
               else "; отказы ещё не проверены (виртуальной сделке нужны сутки)")
            + f"; одобренные входы в плюс {p_a:.0%} из {n_a}" + (" (это скорее качество ботов, чем мозга)" if n_a else "")
            + ". Ежедневная динамика — в табеле роста (/model).")
