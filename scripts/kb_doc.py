"""Выгрузка базы трейдера (tradebot/kb) в читаемый документ docs/KB_RU.md. Запуск: python scripts/kb_doc.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tradebot.kb as kb  # noqa: E402
from tradebot.kb.reference import GLOSSARY, INDICATORS, SOURCES, STOCKS, TRENDS  # noqa: E402
from tradebot.kb.rules import RISK, STYLES, TRAPS  # noqa: E402


def build() -> str:
    s = kb.stats()
    out = [f"# База трейдера для мозга (версия {kb.VERSION})", "",
           "Генерируется из `tradebot/kb` командой `python scripts/kb_doc.py`. Мозг читает её из памяти: полка ситуации "
           "(`/shelf id`), поиск (`/kb слова`), оглавление и текущая ситуация (`/kb`).", "",
           f"Полок ситуаций {s['shelves']} (узнаются по данным {s['detectable']}), стратегий {s['strategies']}, "
           f"игроков {s['players']}, стилей {s['styles']}, риск-правил {s['risk']}, ловушек {s['traps']}, трендов "
           f"{s['trends']}, индикаторов {s['indicators']} (у модели есть {s['indicators_have']}), карточек акций "
           f"{s['stocks']}, терминов {s['glossary']}, источников {s['sources']}.", "",
           "Что нам не по силам: " + "; ".join(kb.OUR) + ".", "", "## Полки ситуаций", ""]
    for g, name in kb.SHELF_GROUPS.items():
        out += [f"### {name}", ""]
        for h in kb.SHELVES:
            if h["group"] != g:
                continue
            out += [f"#### {h['name']} `{h['id']}`" + (" — узнаётся по данным" if h["detect"] else ""), "",
                    f"- **Признаки:** {h['signs']}", f"- **Игроки:** {'; '.join(h['players'])}",
                    "- **Стратегии:** " + ", ".join(f"{kb.STRAT[x]['name']} `{x}`" for x in h["strategies"]),
                    f"- **Правила:** {' | '.join(h['rules'])}", f"- **Лайфхаки:** {' | '.join(h['hacks'])}",
                    f"- **Ловушки:** {' | '.join(h['traps'])}", f"- **Пример:** {h['example']}",
                    f"- **Выключать:** {h['off']}", f"- **Метки:** {' '.join(h['tags'])}; похожие: {' '.join(h['near'])}", ""]
    out += ["## Стратегии", ""]
    for c, name in kb.CATEGORIES.items():
        out += [f"### {name}", "", "| id | стратегия | агр. | горизонт | у нас | вход | выход | стоп | выключать |",
                "|---|---|---|---|---|---|---|---|---|"]
        for x in kb.STRATEGIES:
            if x["cat"] == c:
                out.append(f"| `{x['id']}` | {x['name']} | {x['aggr']} | {x['horizon']} | {x['status']} | {x['entry']} | "
                           f"{x['exit']} | {x['stop']} | {x['off']} |")
        out.append("")
    out += ["## Игроки", ""]
    for g, name in kb.PLAYER_GROUPS.items():
        out += [f"### {name}", ""]
        for p in kb.PLAYERS:
            if p["group"] == g:
                extra = f" Живёт: {p['life']}; просадка: {p['dd']}; {p['verdict']}." if p.get("life") else ""
                out.append(f"- **{p['name']}** — {p['what']} ({p['horizon']}, агр. {p['aggr']}). Учиться: {p['learn']}. "
                           f"Не копировать: {p['avoid']}.{extra}")
        out.append("")
    out += ["## Стили по агрессивности", ""] + [f"- **{x[1]}** ({x[2]}/5, {x[3]}): {x[4]}. Кто: {x[5]}. У нас: {x[6]}." for x in STYLES]
    out += ["", "## Риск-правила", ""] + [f"- {x[0]}. {x[1]} — {x[2]} ({x[3]}; у нас: {x[4]})" for x in RISK]
    out += ["", "## Ловушки", ""] + [f"- {x[0]}. {x[1]}: {x[2]} → {x[3]}" for x in TRAPS]
    out += ["", "## Тренды 2024–2026", ""] + [f"- {' — '.join(str(v) for v in x[1:])}" for x in TRENDS]
    out += ["", "## Индикаторы и данные", ""] + [f"- {x[1]} ({x[2]}): {x[3]} — {'есть' if x[4] else 'нет'}, {x[5]}" for x in INDICATORS]
    out += ["", "## Акции", ""] + [f"- {' — '.join(str(v) for v in x[1:])}" for x in STOCKS]
    out += ["", "## Словарь", ""] + [f"- **{k}** — {v}" for k, v in GLOSSARY.items()]
    out += ["", "## Источники", ""] + [f"- {' — '.join(str(v) for v in (x if isinstance(x, tuple) else (x,)))}" for x in SOURCES]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    p = Path(__file__).resolve().parents[1] / "docs" / "KB_RU.md"
    p.write_text(build(), encoding="utf-8")
    print(p, len(p.read_text(encoding="utf-8")))
