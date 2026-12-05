"""Единая мерка просадки «от пика» для служб, которые судят рукав (05.12, Станислав: «служба, которая закрыла прибыльный
тренд на обычном откате, работает по неправильному коду… все службы должны способствовать увеличению прибыли»).

Корень (04.12 22:18 UTC): стоп-кран закрыл sch_cta15 на −7,7% «от пика», а пиком была НЕЗАКРЫТАЯ прибыль трендовых
позиций в обвал BTC. Обычный откат внутри тренда выглядел как поломка капсулы. Класс: кран, тормоз арены, риск-множитель
охотников — все брали пик по переоценке.

Как у CTA-фондов: трендовая позиция живёт откатами; незакрытую прибыль защищает её стоп за пиком (люстра), а лимит
просадки капсулы считается от пика ЗАКРЫТОГО капитала. Убыток открытых позиций при этом считается полностью: просадка =
(капитал по переоценке − пик закрытого капитала). Для остальных рукавов (сетка, лесенка, пары) — как было: пик по
переоценке. DD_CLOSED_PEAK=off — везде как было. Законы счёта (−3% в день, −20% от пика) этим не меняются.
"""
from __future__ import annotations

import os

TREND_PREFIX = ("trend", "breakout", "pyramid", "ahl_trend", "cta", "sch_cta", "hunt", "sch_hunt")


def on() -> bool:
    return os.getenv("DD_CLOSED_PEAK", "on").strip().lower() not in ("off", "no", "0")


def is_trend(name: str, bot=None) -> bool:
    if bot is not None and getattr(bot, "family", "") == "trend":
        return True
    return str(name or "").split("·")[0].startswith(TREND_PREFIX)


def closed_equity(sleeve) -> float:
    return sleeve.capital + sleeve.realized - sleeve.fees - sleeve.funding


def peak_value(name: str, sleeve, prices: dict, bot=None) -> float:
    """Чем двигать пик рукава: закрытым капиталом у трендовых (при on()), иначе капиталом по переоценке."""
    eq = sleeve.equity(prices)
    if on() and is_trend(name, bot):
        return min(eq, closed_equity(sleeve))    # открытая прибыль пик не поднимает
    return eq
