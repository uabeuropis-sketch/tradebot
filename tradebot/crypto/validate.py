"""Порядок проверки правил (01.12.2026, сверка с фондами и просьба Станислава).

Станислав, 01.12: «мы гоняем модель на старых данных… рынок никогда не будет таким, как был когда-то».
Как это решают лучшие (Лопес де Прадо, банковский стандарт проверки моделей SR 11-7, Freqtrade/FreqAI с
переобучением на скользящем окне): прошлое — не учитель, а страховочный фильтр; решает свежий рынок; и есть
данные, которые никто не видел до решения.

Три ступени, в таком порядке:
  1. ЖИВОЕ — главный судья. Двойники и арена на сегодняшнем рынке (вариант против «как сейчас» на тех же
     минутах). Решение принимает разница на живых данных, если сделок хватает (MIN_LIVE_TRADES).
  2. ИСТОРИЯ — только страховка: вариант не должен проваливаться катастрофически ни в одном окне года
     (просадка и месяц хуже FLOOR) и в среднем по окнам с весом свежести (полураспад HALF_LIFE_D дней)
     не хуже текущего больше, чем на шум. Свежие недели весят больше старых: окно полугодовой давности
     весит в 2^(180/30) = 64 раза меньше последнего месяца.
  3. ПРОВЕРКА ВПЕРЁД — «сейф»: у каждого принятого изменения в реестре (config/experiments.csv) записано, чего
     ждём и когда проверим. Данные после решения никто не видел, когда решал, — это единственная честная
     проверка вне выборки. Срок наступил — сверяем ожидание с фактом (двойник «без изменения» против основного).

И две защиты от самообмана:
  * ШУМ ИСПОЛНЕНИЯ. Проверка 01.12: одна и та же v2 при «касание = исполнение» и при «цена должна пройти
    уровень на 0,1%» отличается на ~3%/мес в одном окне. Значит, разница меньше NOISE между вариантами — это
    не улучшение, а шум допущений. Вариант принимается, только если выигрывает и при строгом исполнении.
  * ОДНО ИЗМЕНЕНИЕ ЗА РАЗ НА СТРАТЕГИЮ (03.12, ускорение сроков по «да» Станислава; было — одно на весь счёт за 72 ч).
    Если в одну стратегию (колонка bot) за 24 ч влито больше одного изменения правил, по её результату нельзя понять,
    что сработало. Разные стратегии меняются параллельно: у каждой свой итог. Строка без bot сравнивается со всеми.
    Исправления ошибок и защиты не считаются.
"""
from __future__ import annotations

import csv
import math
import os
from datetime import datetime, timezone
from pathlib import Path

HALF_LIFE_D = 30.0        # полураспад веса окна, дней
NOISE = 0.01              # 1%/мес — разница меньше этого считается шумом допущений исполнения
FLOOR_MONTH = -0.05       # окно хуже −5%/мес …
FLOOR_DD = -0.30          # … или просадка глубже −30% (тормоз) — катастрофа, вариант не проходит
MIN_LIVE_TRADES = 30      # меньше сделок на живых данных — живой судья ещё молчит
CHANGE_ALERT_H = float(os.getenv("CHANGE_ALERT_H", "2"))   # тревога о слиянии двух правил — первые 2 ч, дальше справка
CHANGE_GAP_H = 24         # не больше одного изменения правил ОДНОЙ стратегии основного счёта за это время (было 72 ч на весь счёт)
RULE_SINCE = "2026-12-01"      # день, когда ввели правило «одно изменение за 72 ч»

REGISTRY = Path(__file__).resolve().parents[2] / "config" / "experiments.csv"
FIELDS = ["date", "id", "kind", "what", "why", "variants_tried", "windows", "expected", "decision", "check_on",
          "result", "twin", "bot"]
# Выкладка как у фондов (разбор фондов 03.12, «да» Станислава): с честного старта каждое правило основного
#  1) сначала не меньше TWIN_MIN_H часов и TWIN_MIN_TRADES сделок работает двойником на арене —
#     колонка twin: «<имя двойника> <дата начала> n=<сделок двойника>» (03.12: было ≥24 ч без счёта сделок);
#  2) записывает ожидаемый эффект (expected) и дату сверки (check_on) ДО вливания;
#  3) вливается в любой день (03.12: было — только вс/пн после недельного комитета; комитет теперь каждое утро).
#  Сверка двойника идёт и после вливания: минус на живом — откат на ближайшем утреннем комитете.
# Исключение — только явное «да» Станислава в decision («…Станислав…») и причина в twin («без двойника: …»).
ROLLOUT_SINCE = "2026-12-04"
FAST_SINCE = "2026-12-04"   # с этого дня у двойника обязателен счёт сделок n=
TWIN_MIN_H = 6
TWIN_MIN_TRADES = 30
KINDS = ("правило", "защита", "исправление", "арена")   # «правило» — меняет торговлю основного счёта


def _ts(s: str) -> float:
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()


def _ts_safe(s: str) -> float:
    try:
        return _ts(s)
    except (TypeError, ValueError):
        return 0.0


def weights(windows: dict, now: float, half_life_d: float = HALF_LIFE_D) -> dict:
    """Вес окна = 0.5 ** (возраст середины окна в днях / полураспад). windows: имя -> (начало, конец|None)."""
    out = {}
    for name, (s, e) in windows.items():
        e = now if e is None else e
        age_d = max(0.0, (now - (s + e) / 2) / 86400)
        out[name] = 0.5 ** (age_d / half_life_d)
    tot = sum(out.values()) or 1.0
    return {k: v / tot for k, v in out.items()}


def weighted(res: dict, w: dict, key: str = "month") -> float | None:
    got = [(w[k], r[key]) for k, r in res.items() if k in w and r and r.get(key) is not None]
    if not got:
        return None
    tot = sum(a for a, _ in got)
    return sum(a * b for a, b in got) / tot


def verdict(cand: dict, base: dict, windows: dict, now: float, strict_cand: dict | None = None,
            strict_base: dict | None = None, live: dict | None = None, n_trials: int | None = None) -> dict:
    """Решение по варианту. cand/base: окно -> {"month", "dd", "trades"} (как у twins.replay).
    strict_*: то же при строгом исполнении (FILL_MODE=strict, FILL_PEN=0.001). live: {"diff": %/мес варианта минус
    текущего на живых данных, "trades": сколько сделок}. Возвращает {"ok", "score", "reasons"}."""
    w = weights({k: v for k, v in windows.items() if k in cand and k in base}, now)
    reasons, ok = [], True
    diffs = {k: cand[k]["month"] - base[k]["month"] for k in w if cand[k].get("month") is not None
             and base[k].get("month") is not None}
    score = sum(w[k] * d for k, d in diffs.items()) / (sum(w[k] for k in diffs) or 1.0) if diffs else 0.0
    # 2. страховка по истории: катастрофа в любом окне
    for k, r in cand.items():
        if k not in windows:
            continue
        if r.get("month") is not None and r["month"] < FLOOR_MONTH and r["month"] < base.get(k, {}).get("month", 0):
            ok = False
            reasons.append(f"окно {k}: {r['month']:+.1%}/мес хуже порога {FLOOR_MONTH:+.0%} и хуже текущего")
        if r.get("dd") is not None and r["dd"] < FLOOR_DD:
            ok = False
            reasons.append(f"окно {k}: просадка {r['dd']:.0%} глубже {FLOOR_DD:.0%}")
    if score <= NOISE:
        ok = False
        reasons.append(f"с весом свежести лучше всего на {score:+.2%}/мес — в пределах шума исполнения {NOISE:.0%}")
    else:
        reasons.append(f"с весом свежести лучше на {score:+.2%}/мес (шум {NOISE:.0%})")
    # 01.12 (разбор «фонды против Mercury»): поправка на число попыток (Lopez de Prado). Лучший из N случайных
    # вариантов «выигрывает» примерно σ·√(2 ln N), где σ — разброс выигрыша по окнам. Выигрыш ниже этой планки — удача.
    if n_trials and n_trials >= 2 and len(diffs) >= 2:
        m = sum(diffs.values()) / len(diffs)
        sd = math.sqrt(sum((d - m) ** 2 for d in diffs.values()) / (len(diffs) - 1))
        bar = sd / math.sqrt(len(diffs)) * math.sqrt(2 * math.log(n_trials))
        if score <= bar:
            ok = False
            reasons.append(f"после поправки на {n_trials} попыток нужен выигрыш больше {bar:+.2%}/мес — это может быть удача")
        else:
            reasons.append(f"выдерживает поправку на {n_trials} попыток (планка {bar:+.2%}/мес)")
    # защита от шума: выигрыш должен остаться при строгом исполнении
    if strict_cand is not None and strict_base is not None:
        ws = weights({k: v for k, v in windows.items() if k in strict_cand and k in strict_base}, now)
        sd = [(ws[k], strict_cand[k]["month"] - strict_base[k]["month"]) for k in ws
              if strict_cand[k].get("month") is not None and strict_base[k].get("month") is not None]
        s_score = sum(a * b for a, b in sd) / (sum(a for a, _ in sd) or 1.0) if sd else 0.0
        if s_score <= 0:
            ok = False
            reasons.append(f"при строгом исполнении выигрыш исчезает ({s_score:+.2%}/мес)")
        else:
            reasons.append(f"при строгом исполнении тоже лучше ({s_score:+.2%}/мес)")
    else:
        reasons.append("строгое исполнение не проверено")
    # 1. живой судья главнее истории, когда сделок хватает
    if live is not None:
        if live.get("trades", 0) >= MIN_LIVE_TRADES:
            if live["diff"] <= 0:
                ok = False
                reasons.append(f"на живых данных хуже ({live['diff']:+.2%}/мес, {live['trades']} сделок) — живое главнее")
            else:
                reasons.append(f"на живых данных лучше ({live['diff']:+.2%}/мес, {live['trades']} сделок)")
        else:
            reasons.append(f"живых сделок мало ({live.get('trades', 0)} из {MIN_LIVE_TRADES}) — решение предварительное")
    else:
        reasons.append("живой проверки (двойник/арена) ещё нет — решение предварительное")
    return {"ok": ok, "score": round(score, 5), "reasons": reasons}


# ---------------- реестр изменений: что меняли, почему, чего ждём, когда проверим ----------------
def load(path: Path = REGISTRY) -> list[dict]:
    try:
        with Path(path).open(newline="") as f:
            return [r for r in csv.DictReader(f) if r.get("id")]
    except OSError:
        return []


def record(row: dict, path: Path = REGISTRY) -> None:
    path = Path(path)
    new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in FIELDS})


def check(now: float, path: Path = REGISTRY) -> dict:
    """Для ежечасного чекапа: одно изменение правил за раз и вовремя сделанные проверки вперёд."""
    rows = load(path)
    name = "изменения правил: одно за раз, у каждого проверка вперёд"
    if not rows:
        return {"name": name, "ok": False, "n": 0, "detail": "реестр изменений пуст (config/experiments.csv)"}
    bad, known = [], []
    rules = sorted((_ts(r["date"]), r) for r in rows if r.get("kind") == "правило" and r.get("decision", "").startswith("влито"))
    for i, (t1, b) in enumerate(rules):
        for t0, a in rules[:i]:
            same = not (a.get("bot") or "").strip() or not (b.get("bot") or "").strip() or a["bot"] == b["bot"]
            if same and t1 - t0 < CHANGE_GAP_H * 3600 and now - t1 < CHANGE_GAP_H * 3600:
                if now - t1 > CHANGE_ALERT_H * 3600:
                    # 04.12 (дебюрократизация): прошлое нарушение уже не исправить — сказали в первые часы,
                    # дальше это справка в строке чекапа, а не ежечасная тревога до конца 24 ч
                    known.append(f"{a['id']}/{b['id']}")
                    continue
                bad.append(f"{a['id']} и {b['id']} влиты с разницей {(t1 - t0) / 3600:.0f} ч в одну стратегию "
                           f"({b.get('bot') or a.get('bot') or 'весь счёт'}) — эффект не разделить")
    for r in rows:
        if r.get("check_on") and not r.get("result") and _ts(r["check_on"]) + 86400 < now:
            bad.append(f"{r['id']}: проверка вперёд просрочена (срок {r['check_on']})")
    if bad and all(_ts(r["date"]) < _ts(RULE_SINCE) + 86400 for _, r in rules if now - _ts(r["date"]) < CHANGE_GAP_H * 3600):
        # известная причина: 01.12 за 9 ч влито 6 изменений правил — до того, как появилось правило «одно за 72 ч».
        # Тревога честная и уйдёт сама 04.12, когда пройдут 72 ч после последнего из них.
        bad.insert(0, "известная причина: пачка изменений 01.12 влита до правила «одно за 72 ч», уйдёт сама 04.12")
    bad += rollout_issues(rows)
    n_rule = len(rules)
    det = f"в реестре {len(rows)} записей, изменений правил {n_rule}"
    if known:
        det += f"; уже сообщено, уйдёт само за 24 ч: {', '.join(sorted(set(known))[:4])}"
    return {"name": name, "ok": not bad, "n": len(rows), "detail": det + ("; " + "; ".join(bad[:4]) if bad else "")}


def rollout_issues(rows: list[dict]) -> list[str]:
    """Нарушения выкладки как у фондов (см. ROLLOUT_SINCE): правило без двойника, без ожидания, вне комитета."""
    out = []
    since = _ts_safe(ROLLOUT_SINCE)
    for r in rows:
        if r.get("kind") != "правило" or not (r.get("decision") or "").startswith("влито"):
            continue
        t = _ts_safe(r.get("date") or "")
        if t < since:
            continue
        rid = r.get("id") or "?"
        yes = "Станислав" in (r.get("decision") or "")
        if not (r.get("expected") or "").strip() or not (r.get("check_on") or "").strip():
            out.append(f"{rid}: нет ожидаемого эффекта или даты сверки — записывать до вливания")
        twin = (r.get("twin") or "").strip()
        if twin.startswith("без двойника"):
            if not yes:
                out.append(f"{rid}: без двойника на арене можно только по «да» Станислава")
        else:
            parts = [p for p in twin.split() if not p.startswith("n=")]
            n = next((p[2:] for p in twin.split() if p.startswith("n=")), "")
            t_twin = _ts_safe(parts[-1]) if len(parts) >= 2 else 0
            if not t_twin or t - t_twin < TWIN_MIN_H * 3600:
                out.append(f"{rid}: двойник на арене меньше {TWIN_MIN_H} ч до вливания (twin: «{twin or 'нет'}»)")
            if t >= _ts_safe(FAST_SINCE) and (not n.isdigit() or int(n) < TWIN_MIN_TRADES):
                out.append(f"{rid}: у двойника меньше {TWIN_MIN_TRADES} сделок (twin: «{twin}», нужно n=<число>)")
    return out


def trials(path: Path = REGISTRY) -> int:
    """Сколько вариантов всего перепробовано на одной и той же истории — для поправки на множество проверок."""
    n = 0
    for r in load(path):
        try:
            n += int(r.get("variants_tried") or 0)
        except ValueError:
            pass
    return n


def deflate_note(n_trials: int) -> str:
    """Человеческая подсказка: при N попытках лучший из случайных вариантов в среднем «выигрывает» ≈ σ·√(2 ln N)."""
    if n_trials < 2:
        return ""
    k = math.sqrt(2 * math.log(n_trials))
    return (f"перепробовано {n_trials} вариантов на одной истории: лучший из них случайно выглядит лучше примерно "
            f"на {k:.1f} стандартных отклонения — поэтому решает живое и проверка вперёд, а не история")
