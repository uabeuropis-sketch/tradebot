"""Боевой режим мозга (04.12, Станислав: «мозг должен торговать, а не теоретизировать; пока деньги ненастоящие —
ставка на скорость обучения, даже ценой лишних ошибок»).

Два режима, BRAIN_MODE:
  * fast (по умолчанию на бумаге и демо) — «мягкие» отказы мозга становятся учебной ставкой: вход идёт, но размером
    ×FAST_SIZE (0,25). Итог сделки учит модель (разбор, inquest, табель отделов), а не висит гипотезой без проверки.
  * careful — как было до 04.12: мягкие отказы снова полные отказы. Включается сам, когда счёт живой
    (CRYPTO_MODE со значением live или ALPACA_PAPER со значением false): на живых деньгах «учиться на ошибках» стоит денег.

Мягкие отказы — правила поведения, у которых нет доказательства, что они спасают деньги (пауза после серии убытков,
книга режимов «эта семья в этом режиме теряет», выключенная сторона бота, «не догоняю», фильтр толпы).
Жёсткие НЕ трогаем ни в каком режиме: законы свода (codex, Т-3, растяжка), «против рынка», встречные позиции,
предел корреляции, «комиссия съест прибыль», дневной лимит −3% (Р-7), стопы (золотое правило), пауза портфеля/бота,
нет цен, блок монеты после обвала, частота заявок. Это законы риска, а не обучение.

Где действует:
  * арена и учебный кошелёк (sch_*) — сразу (постоянное «да» Станислава: арена, учебный кошелёк, мозг);
  * ядро основного счёта — только BRAIN_FAST_MAIN=on (правило торговли основного — карточкой).
Предохранители: серия убытков ≥ FAST_HARD_STREAK (по умолчанию = порогу паузы, 5: закон П-4, Т-661 04.12; было 10) — полный отказ;
учебная ставка не крупнее FAST_MAX_USD_SHARE (2%) счёта бота. Каждая учебная ставка — строка fast_bets.csv
(что было бы отказом и почему) — по ней разбор в конце сделки и чекап Центра видят, учит ли быстрый режим или жжёт.
"""
from __future__ import annotations

import csv
import os
from datetime import datetime, timezone
from pathlib import Path

SOFT_KINDS = ("пауза после серии", "серия убытков", "книга режимов", "сторона выключена", "не догоняю", "толпа", "С-5 проба")
LOG = "fast_bets.csv"


def _env(k: str, d: str) -> str:
    return os.getenv(k, d).strip().lower()


def live_money() -> bool:
    return _env("CRYPTO_MODE", "paper") == "live" or _env("ALPACA_PAPER", "true") in ("false", "0", "no")


def mode() -> str:
    """fast | careful. Живые деньги — всегда careful, что бы ни стояло в BRAIN_MODE."""
    if live_money():
        return "careful"
    return "careful" if _env("BRAIN_MODE", "fast") == "careful" else "fast"


def size() -> float:
    try:
        return min(1.0, max(0.05, float(os.getenv("FAST_SIZE", "0.25"))))
    except ValueError:
        return 0.25


def hard_streak() -> int:
    try:
        return int(os.getenv("FAST_HARD_STREAK", "0")) or int(os.getenv("OVERSIGHT_COOLDOWN_STREAK", "5"))
    except ValueError:
        return 5


def applies(eng, bot: str) -> bool:
    """Действует ли быстрый режим для этого бота этого движка."""
    if mode() != "fast":
        return False
    if getattr(eng, "arena_names", None) is not None:
        return True
    from . import toolkit
    if toolkit.is_school(bot):
        return True
    return _env("BRAIN_FAST_MAIN", "off") in ("on", "yes", "1")


def soften(eng, bot: str, kind: str, why: str, soft: list):
    """Мягкий отказ. В быстром режиме — None (вход идёт дальше через ВСЕ остальные проверки мозга, а в лимиты
    добавляется край «учебная ставка ×FAST_SIZE»; запись в soft). Иначе — отказ (qty, verdict, why), как было."""
    if not applies(eng, bot):
        return 0.0, "отклонено", why
    lr = (getattr(eng, "loss_run", None) or {}).get(bot, 0)
    if lr >= hard_streak():
        return 0.0, "отклонено", f"{why}; {lr} убытков подряд ≥ {hard_streak()} — даже учебной ставки нет"
    soft.append((kind, why))
    return None


def half(eng, bot: str, why: str, soft: list):
    """Правило 8 единой модели (Станислав 04.12: «пауз нет — пауза значит незнание»): ворота HALF вместо отказа —
    вход идёт размером ×0,5 (rulebook.HALF_SIZE), тень полного размера пишет brain._gate. Действует на любом демо-счёте,
    ядро основного тоже (это утверждённое правило модели, а не учебная ставка, BRAIN_FAST_MAIN не нужен), и не упирается
    в FAST_HARD_STREAK: сама серия — повод для ×0,5, а не для паузы. Глубокая серия (≥ 2× порога) — ×0,25 в caps.
    Живые деньги — отказ, как было (законы там строже, правило 8 на живые — отдельным «да»)."""
    if mode() != "fast":                   # живые деньги (всегда careful) или BRAIN_MODE=careful — отказ, как было
        return 0.0, "отклонено", why
    soft.append(("свод: ×0,5", why + " (вместо паузы — размер ×0,5, тень полного размера)"))
    return None


def caps(eng, bot: str, coin: str, usd: float, price: float, soft: list) -> dict:
    """Края лимитов для учебной ставки: ×FAST_SIZE от заявки и не больше FAST_MAX_USD_SHARE счёта бота × плечо."""
    if not soft:
        return {}
    from . import rulebook                  # правило 8: ворота свода HALF — ×0,5, остальные — учебная ставка ×FAST_SIZE
    k = min(rulebook.size_of(w) if kd.startswith("свод") else size() for kd, w in soft)
    lr = (getattr(eng, "loss_run", None) or {}).get(bot, 0)
    if any(kd == "свод: ×0,5" for kd, _ in soft) and lr >= 2 * hard_streak():
        k = min(k, size())                 # глубокая серия (≥10 подряд): не пауза, а размер учебной ставки ×0,25
    out = {f"учебная ставка ×{k:g} вместо отказа (боевой режим демо): {soft[0][1]}": usd * k}
    if all(kd == "свод: ×0,5" for kd, _ in soft):
        return out                         # правило 8: ×0,5 от заявки, без потолка учебной ставки 2% счёта бота
    try:
        sl = eng.account.sleeves.get(bot)
        lev = max(1.0, float(getattr(eng.cfg, "leverage", 1) or 1))
        cap = float(os.getenv("FAST_MAX_USD_SHARE", "0.02")) * sl.equity(eng.prices or {coin: price}) * lev
        if cap > 0:
            out[f"учебная ставка: не больше {float(os.getenv('FAST_MAX_USD_SHARE', '0.02')):.0%} счёта бота"] = cap
    except Exception:  # noqa: BLE001 — без счёта бота остаётся ×FAST_SIZE
        pass
    return out


def note(eng, bot: str, coin: str, q: float, price: float, kind: str, why: str) -> None:
    st = getattr(eng, "fast_stat", None)
    if st is None:
        st = eng.fast_stat = {}
    st[kind] = st.get(kind, 0) + 1
    d = getattr(getattr(eng, "cfg", None), "state_dir", None)
    if not d or not getattr(eng, "persist", False):
        return
    p = Path(d) / LOG
    try:
        if p.exists() and p.stat().st_size > 5_000_000:      # отчёты: файл не больше 5 МБ, старое — в .old
            p.replace(p.with_suffix(".old.csv"))
        new = not p.exists()
        with p.open("a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time_utc", "book", "bot", "coin", "side", "usd", "kind", "why"])
            t = datetime.fromtimestamp(float(getattr(eng, "now", 0) or 0), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
            w.writerow([t, "арена" if getattr(eng, "arena_names", None) is not None else "основной", bot, coin,
                        "лонг" if q > 0 else "шорт", f"{abs(q) * price:.2f}", kind, why[:200]])
    except OSError:
        pass


def summary() -> str:
    m = mode()
    main = "и ядро основного" if _env("BRAIN_FAST_MAIN", "off") in ("on", "yes", "1") else "ядро основного — по-старому"
    if m == "careful":
        return "режим мозга: ОСТОРОЖНЫЙ (" + ("живые деньги" if live_money() else "BRAIN_MODE=careful") + ")"
    return f"режим мозга: БОЕВОЙ (демо) — мягкие отказы = ставка ×{size():g} на арене и в учебном кошельке, {main}"
