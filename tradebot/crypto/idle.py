"""Тревога о простое капитала — в группу людям, без ожидания часа (03.12, Станислав: «можно ждать только 1 минуту
простоя. Мы же про трейдинг говорим»).

Раньше простой видели чекап (через час) и обход Центра; капитал основного стоял на ~10% 16 часов, а люди узнали
от себя. Теперь каждый проход цикла:
  * полная остановка (портфель на паузе или тормоз) — тревога через STOP_ALERT_S (1 мин);
  * загрузка основного ниже UTIL_MIN (50%) подряд IDLE_ALERT_S (5 мин) — тревога с диагнозом, что держит капитал;
  * повтор той же тревоги — не чаще IDLE_REPEAT_S (30 мин), чтобы не было спама, как ночью 03.12;
  * перед тревогой сервер сам снимает ложные паузы: паузы монет после золотого стопа и серии убытков, поставленные
    по старым длинам, укорачиваются до текущих настроек (brain._relax_pauses). Что снял — пишет в тревоге.
Риск-офис (−3% в день, стоп-кран, −20% от пика) этот модуль не трогает.
"""
from __future__ import annotations

import os
from collections import Counter

STOP_ALERT_S = int(os.getenv("IDLE_STOP_ALERT_S", "60"))
IDLE_ALERT_S = int(os.getenv("IDLE_ALERT_S", "300"))
IDLE_REPEAT_S = int(os.getenv("IDLE_REPEAT_S", "1800"))


def _gross1(eng) -> float:
    """Загрузка по мерке utilization (04.12: доля риск-бюджета в работе)."""
    from .utilization import load
    return load(eng)


def _why(eng, hours: int = 1) -> list[str]:
    h = int((eng.now or 0) // 3600)
    c: Counter = Counter()
    for b, w in (getattr(eng.brain, "starve", None) or {}).items():
        for k, (_a, _r, cc) in w.items():
            if k >= h - hours:
                c.update({f"{b}: {r}": n for r, n in cc.items()})
    return [f"{k} ×{v}" for k, v in c.most_common(4)]


def _relax_all(eng) -> int:
    """Ложные паузы старых длин — укоротить сейчас, не дожидаясь заявки. Возвращает, сколько пауз укорочено."""
    from .brain import _relax_pauses
    pl = getattr(eng, "pilot", None)
    before = dict(pl.pause) if pl is not None else {}
    cd0 = dict(getattr(eng, "cooldown", None) or {})
    for key in list(before):
        bot, _, coin = key.partition("|")
        _relax_pauses(eng, bot, coin)
    for bot in list(cd0):
        _relax_pauses(eng, bot, "")
    n = sum(1 for k, v in before.items() if pl.pause.get(k, v) < v - 1) if pl is not None else 0
    n += sum(1 for b, v in cd0.items() if (getattr(eng, "cooldown", None) or {}).get(b, v) < v - 1)
    return n


def tick(eng, now: float, st: dict) -> str | None:
    """Один проход. st — память между проходами (у вызывающего). Возвращает текст тревоги или None."""
    from .utilization import label, util_min
    stopped = bool(getattr(eng, "paused", None))
    g = _gross1(eng)
    low = g < util_min()
    if stopped:
        st.setdefault("stop_since", now)
    else:
        st.pop("stop_since", None)
    if low:
        st.setdefault("low_since", now)
    else:
        st.pop("low_since", None)
        st.pop("sent", None)
    due = None
    if stopped and now - st["stop_since"] >= STOP_ALERT_S:
        due = "stop"
    elif low and now - st["low_since"] >= IDLE_ALERT_S:
        due = "low"
    if due is None or now - st.get("sent", -1e18) < IDLE_REPEAT_S:
        return None
    relaxed = _relax_all(eng)
    st["sent"] = now
    mins = int((now - st["stop_since" if due == "stop" else "low_since"]) // 60)
    if due == "stop":
        head = f"🔴 Основной счёт стоит: портфель на паузе ({eng.paused}) уже {mins} мин."
    else:
        head = f"🔴 Простой капитала: в работе {g:.0%} {label()} (норма {util_min():.0%}) уже {mins} мин."
    why = _why(eng)
    out = [head, "Держат: " + ("; ".join(why) if why else "заявок от ботов нет — боты не видят входа")]
    out.append(f"Сам снял ложных пауз: {relaxed}." if relaxed else "Ложных пауз не нашёл — разбирает Центр.")
    return "\n".join(out)
