"""Мозг решает каждую сделку сам и объясняет выбор (Станислав 01.12: «после доклада всех отделов — почему выбрал
именно этот вариант, а не тот; каждый раз смотреть индивидуально на каждую сделку, а не общими правилами»).

Рамка остаётся жёсткой: азбука, лимиты риск-офиса, золотой стоп, директивы Центра (brain._check_open и directives.py)
решают, что вообще можно. Внутри рамки мозг взвешивает доклады отделов ПО ЭТОЙ сделке:
  • голос каждого отдела (за / против / воздержался) с его доводом — весит по его прошлой правоте («спор: отдел»);
  • ожидаемый итог похожих сделок (Центр обучения), худшие 5% сценариев (риск-офис);
  • эффективность бота (efficiency.py): как часто такие входы «не надо было», сколько обычно недобираем;
  • критик-скептик: догоняем ли, не шумно ли;
и сравнивает три варианта: войти полным размером, войти половиной, отказаться. Для каждого — оценка и довод.
Выбор — вариант с лучшей оценкой; мозг пишет, почему не два других, и что опровергнет тезис (цена и признаки).
Права мозга — только урезать или отказать (размер бота не увеличивает), выходы не трогает никогда.

Проверка качества (quality): в решении должны быть ≥2 варианта с оценками, «почему не», условие отмены тезиса и
доводы ≥3 отделов. Не прошло — «мозг не смог обосновать вход» → отказ (шаблонное «одобрено» не проходит).
Спорные и крупные входы основного счёта мозг ещё и обдумывает через Claude (think.py) — ответ может урезать или
закрыть позицию через минуту.
"""
from __future__ import annotations

FULL, HALF, SKIP = "войти полным размером", "войти половиной", "отказаться"
MIN_TRUST_N = 20


T_MIN = 2.0            # вес меняется, только если связь голоса с итогом значима (|корреляция|·√n ≥ 2)
# голоса, чей вес не трогаем, пока методика не сверена (04.12: «режим рынка» — ветка режима по средней дня получила
# плюс, честная мерка по среднему бота — минус; до сверки вес 1)
W_KEEP = {x.strip() for x in __import__("os").getenv("BRAIN_W_KEEP", "режим рынка").split(",") if x.strip()}
SHRINK_N = 30          # 04.12: поправка на малую выборку — вклад тянется к нулю, пока оценок мало
EDGE_UNIT = 0.005      # наклон: голос «за» даёт +0,5 п.п. к итогу сделки против «воздержался» → вес 2 (потолок 1,5);
                       # −0,5 п.п. → вес 0. Для голоса «за/против» это разница итогов в 1 п.п.


def _w(trust, dept: str) -> float:
    """Вес голоса по его вкладу в деньги (04.12, честная мерка advisor.Trust.ew): 0 (голос вёл к сделкам хуже
    обычных — молчит, но не переворачивается) … 1 (пользы не видно) … 1.5 (голос вёл к сделкам лучше обычных).
    Раньше вес шёл от доли угаданных знаков (0.5…1.5) — на арене, где 78% сделок в плюсе, голос «против» выглядел
    ошибающимся всегда, а голос, который реально вёл к убыткам, всё равно весил не меньше 0.5."""
    if trust is None:
        return 1.0
    try:
        e = trust.slope(f"вклад: {dept}") if hasattr(trust, "slope") else None
    except Exception:  # noqa: BLE001
        e = None
    if e is not None:
        b, c, n = e
        if n < MIN_TRUST_N or dept in W_KEEP:
            return 1.0
        if abs(c) * n ** 0.5 < T_MIN:          # связь не отличима от случайной (|t| < 2, норма фондов) — вес обычный
            return 1.0
        w = max(0.0, min(1.5, 1 + b * n / (n + SHRINK_N) / EDGE_UNIT))
        if dept.startswith("закон"):            # закон свода может только усилиться, но не замолчать (критик PR 313)
            w = max(w, 1.0)
        return round(w, 2)
    try:
        n, p = trust.n(f"спор: {dept}"), trust.p(f"спор: {dept}")
    except Exception:  # noqa: BLE001
        return 1.0
    w = 1.0 if n < MIN_TRUST_N else max(0.5, min(1.5, 2 * p))
    try:                                       # 04.12 право мозга «task»: сорвал задачу — голос ×0,5 на сутки
        from . import rights
        if rights.enabled() and rights.CURRENT:
            w *= rights.CURRENT[0].dept_mult(dept)
    except Exception:  # noqa: BLE001
        pass
    return w


def decide(ctx: dict) -> dict:
    """ctx: bot, coin, side (лонг/шорт), price, atr, usd, votes [(отдел, ±1/0, довод)], learn (отчёт обучения),
    risk (отчёт риск-офиса), eff (статистика эффективности бота или {}), directives [строки], trust (Trust|None),
    may_act (есть право урезать/отказать). Возвращает выбор, оценки вариантов и текст обоснования."""
    vs = list(ctx.get("votes") or []) + list(ctx.get("laws") or [])   # спорные законы свода — голосом, не запретом
    learn = ctx.get("learn") or {}
    risk = ctx.get("risk") or {}
    eff = ctx.get("eff") or {}
    trust = ctx.get("trust")
    sign = 1 if ctx.get("side") == "лонг" else -1
    px, atr = float(ctx.get("price") or 0), float(ctx.get("atr") or 0)
    # 1) взвешенный голос отделов
    score = 0.0
    lines = []
    for d, v, why in vs:
        w = _w(trust, d)
        score += v * w
        lines.append(f"{d}: {'за' if v > 0 else 'против' if v < 0 else 'воздерживается'}"
                     + (f" (вес {w:.1f})" if w != 1.0 else "") + f" — {why}")
    argued = sum(1 for _, v, _ in vs if v)
    hint = hint_line(vs, trust)
    # 2) ожидаемый итог похожих сделок и хвост риска
    mean = learn.get("mean")
    ev_txt = (f"похожие сделки ({learn.get('n')}, {learn.get('src')}) в среднем {mean:+.2%}, в плюс {learn.get('win') or 0:.0%}"
              if mean is not None else "похожих сделок мало — ожидание неизвестно")
    ev = (mean or 0.0) * 100                 # в п.п.: +0.5% → +0.5
    w5 = risk.get("worst5_usd")
    usd = float(ctx.get("usd") or 0)
    wrong = eff.get("wrong") or 0.0
    # 3) оценки вариантов (условные очки: >0 — выгодно)
    s_full = score + ev - (1.0 if wrong >= 0.4 and eff.get("n", 0) >= 5 else 0.0)
    unsure = argued < 3 or abs(score) < 1 or mean is None
    # половина — страховка, когда доводы против немного перевешивают; при ясном «за» она лишь отдаёт половину ожидания
    s_half = 0.5 * s_full + (0.2 if unsure and s_full < 0 else 0.0) - (0.3 if s_full > 2 else 0.0)
    s_skip = -s_full - 1.5 if s_full < 0 else -0.25    # отказ — только когда против перевешивает явно
    opts = {FULL: s_full, HALF: s_half, SKIP: s_skip}
    best = max(opts, key=lambda k: (round(opts[k], 6), k == FULL, k == HALF))
    cap = ctx.get("cap_half") or ""
    if cap and best == FULL:                 # закон-довод (Т-3 «не догонять»): не больше половины, но не отказ
        best = HALF
    if ctx.get("directives"):
        dir_txt = "; ".join(ctx["directives"])
    else:
        dir_txt = "нет"
    why_opt = {
        FULL: (f"отделы в сумме {score:+.1f}, {ev_txt}" + (f"; бот часто входит зря ({wrong:.0%} «не надо было входить»)"
                                                            if wrong >= 0.4 else "")),
        HALF: (f"{cap} — закон режет размер вдвое, но не запрещает" if cap and best == HALF else
               "доводы против немного перевешивают" + (" и опыта мало" if mean is None else "")
               + " — половина даёт проверить тезис при половинном риске" if s_full < 0
               else "доводы за — половина без нужды отдаёт половину ожидаемого"),
        SKIP: ("доводы против перевешивают явно — лучше не входить" if best == SKIP
               else "против перевешивает, но не настолько, чтобы отказываться" if s_full < 0
               else "вход выгоден по доводам — отказ теряет возможность"),
    }
    not_chosen = [f"не «{k}»: {why_opt[k]} (оценка {opts[k]:+.1f})" for k in opts if k != best]
    cancel = (f"цена {px - sign * atr:.6g} и дальше (−1 диапазон против нас) при рынке против, или ширина рынка развернётся"
              if px and atr else "ход против нас на 1 диапазон при рынке против")
    tail = f"худшие 5% сценариев {w5:+,.0f}$ на {usd:,.0f}$" if w5 is not None else "сценариев нет"
    text = "\n".join(
        [f"🧠 Решение мозга: {ctx.get('bot')} {ctx.get('side')} {ctx.get('coin')} по {px:.6g} — «{best}»",
         f"   {hint}",
         "   доклады отделов:"] + [f"     • {x}" for x in lines] +
        [f"   ожидание: {ev_txt}; хвост риска: {tail}"
         + (f"; эффективность бота: {eff.get('hint')}" if eff.get("hint") else ""),
         f"   директивы Центра: {dir_txt}",
         "   варианты: " + "; ".join(f"«{k}» {v:+.1f}" for k, v in opts.items()),
         f"   выбрал «{best}»: {why_opt[best]}",
         "   " + "; ".join(not_chosen),
         f"   тезис отменит: {cancel}" + (f"\n   по времени (В-3): {ctx['time_stop']}" if ctx.get("time_stop") else "")
         + ""
         + ("" if ctx.get("may_act", True) else "\n   (права урезать у этого бота нет — решение записано, вход по правилам бота)")])
    return {"choice": best, "options": opts, "score": score, "argued": argued, "text": text,
            "mult": {FULL: 1.0, HALF: 0.5, SKIP: 0.0}[best], "contested": abs(score) < 1 and argued >= 3}


def hint_line(vs, trust=None, top: int = 2) -> str:
    """Подсказка мозгу без шума (Станислав 02.12 21:30: «мозгу подсказчиков, но чтобы не шумели»): из всех докладов —
    по два самых весомых довода «за» и «против» одной строкой, воздержавшиеся и повторы одного отдела не попадают."""
    best: dict[str, tuple[float, int, str]] = {}
    for d, v, why in vs:
        if not v:
            continue
        w = abs(v) * _w(trust, d)
        if d not in best or w > best[d][0]:
            best[d] = (w, v, why)
    pro = sorted(((w, d, why) for d, (w, v, why) in best.items() if v > 0), reverse=True)[:top]
    con = sorted(((w, d, why) for d, (w, v, why) in best.items() if v < 0), reverse=True)[:top]

    def fmt(xs):
        return "; ".join(f"{d} — {why[:90]}" for _, d, why in xs) or "нет"
    return f"главное: за — {fmt(pro)} | против — {fmt(con)}"


def quality(text: str) -> list[str]:
    """Чего не хватает в обосновании. Пусто — обоснование полноценное."""
    miss = []
    if text.count("«") < 3 or "варианты:" not in text:
        miss.append("нет сравнения вариантов")
    if "не «" not in text:
        miss.append("нет «почему не другой вариант»")
    if "тезис отменит" not in text:
        miss.append("нет условия отмены тезиса")
    if text.count("• ") < 3:
        miss.append("доводов меньше чем у трёх отделов")
    if "ожидание:" not in text:
        miss.append("нет ожидаемого итога")
    return miss
