"""Двойники основного портфеля («развилка», идея Станислава 1.12.2026).

Зачем. Мозг иногда сомневается и отказывает (например, правило «конфликт» 30.11 не дало тренду перевернуть DOGE
в лонг). Виртуальная сделка по одному отказу (virtual.py) не видит последствий: позиция заняла бы место в лимитах,
другой бот не вошёл бы, стоп сработал бы иначе. Поэтому сравниваем не сделки, а целые портфели: тот же код всех
четырёх ботов и мозга, те же монеты, те же $10 000, и в каждом двойнике изменено ровно одно правило.

Как. Каждую ночь (вместе с отделом развития, отдельным процессом с низким приоритетом) все варианты прогоняются
на часовых свечах Coinbase одним и тем же симулятором:
  * «с начала бумаги» (TWINS_SINCE, по умолчанию 27.11.2026) — живой рынок, который мы реально прожили;
  * на году истории с нескольких дат старта — чтобы вывод не держался на одном удачном окне.
Вариант «как сейчас» прогоняется тем же способом, поэтому сравнение честное (минутная торговля сервера и часовой
прогон немного расходятся, но расходятся одинаково для всех вариантов).

Правило выбора записано заранее, до результатов: двойник предлагается вместо основного правила, только если к итогу
заморозки (28.12) он лучше по деньгам И просадка не хуже больше чем на DD_SLACK — и на живом отрезке, и в
большинстве окон истории. Решение всё равно за Станиславом (Р-7 и др.), сам двойник ничего не торгует.
"""
from __future__ import annotations

import csv
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SINCE = os.getenv("TWINS_SINCE", "2026-11-27")
WARM_H = 1400
WINDOWS = 4                     # дат старта на годе истории
DD_SLACK = 0.03
VARIANTS: dict[str, tuple[str, dict]] = {
    "base": ("как сейчас", {}),
    "Z": ("как было до 01.12 (без подстройки под рынок)", {"adapt": False}),
    # 1.12 Р-7: чистый отрезок v2, рядом двойник v1 целиком (те же настройки, что в scripts/compare_strategies.py).
    # Z отличается от base только adapt — при MAIN_STRATEGY=v2 это не v1. Контрольная точка 8.12, при нехватке сделок 15.12.
    "V1": ("стратегия v1 как до 01.12 (лесенка, без отдела режима и дневного стопа, тормоз 30/50%)",
           {"env": {"MAIN_STRATEGY": "v1", "MAIN_ADAPT": "off", "BRAKE_HALF_DD": "0.30", "BRAKE_STOP_DD": "0.50",
                    "CRYPTO_NO_CONFLICT": "on", "MAIN_GUARD_BE_TREND": "0"}}),
    "A": ("без запрета «конфликт»", {"no_conflict": False}),
    "V": ("лимит перекоса 1.0 (как до Р-2)", {"net_cap": 1.0}),
    "G": ("предохранитель: позиция теряет не больше 1% счёта", {"loss_cap": 0.01}),
    "S": ("боты слушают сценарный риск-офис", {"scen_risk": True}),
    "K": ("боты применяют книгу ситуаций", {"situ_react": True}),
    "T": ("подтягивающийся стоп 3 диапазона", {"trail_atr": 3.0}),
    "W": ("размер от волатильности 0.5% счёта", {"vol_size": 0.005}),
    # 03.12 Б-3: паритет риска как у CTA только тренду и пробою (×0,5…×2 от медианы, средний размер прежний)
    "VP": ("тренд и пробой: размер по паритету риска (как CTA)", {"vol_parity": 2.0, "only": ["trend", "breakout"]}),
    "C": ("лимит на связанные монеты 2 позиции", {"corr_units": 2.0}),
    # 01.12 сверка с фондами: сетка (50% капитала) без стопа и вне дневного стопа — страховка только сетке, решение 03.12
    "GS": ("страховка сетки: позиция по монете теряет не больше 2% счёта", {"loss_cap": 0.02, "only": ["grid"]}),
    # 01.12: тренд на арене 0 плюсовых из 49, 34 были в +1% — безубыток только тренду, живой судья на 30 сделках
    "TB": ("безубыток тренда после хода на 2 диапазона", {"guard_be": 2.0, "only": ["trend"]}),
    "P": ("шаг сетки 1,5% вместо 2% (01.12: на 6 окнах +0,45%/мес, в последнем −1,2%)", {"grid_step": 0.015}),
    # 03.12 разбор загрузки (research/zagruzka): в падении капитал тренду и пробою, режим «падение» за 12 ч вместо 24.
    # История: свежее окно +2,65%/мес против +1,55, просадка −8,1% против −10,2; окно подбора +0,73 против +0,60.
    "R4": ("в падении тренд 45% / пробой 35% / сетка 20%, режим за 12 ч",
           {"env": {"BOOK_W_DOWN_GRID": "0.2", "BOOK_W_DOWN_TREND": "0.45", "BOOK_W_DOWN_BREAKOUT": "0.35",
                    "DESK_CONFIRM_H": "12"}}),
    # 03.12 вопрос Станислава «зачем ждать 12 ч»: история IS +0,62 / OOS +2,53 против +0,53 / +2,33 (основной, 12 ч);
    # 4 ч — неустойчиво (IS +1,48, OOS +1,53), плавный переход хуже. Живой судья — этот двойник.
    "C6": ("режим рынка меняется за 6 ч вместо 12", {"env": {"DESK_CONFIRM_H": "6"}}),
    # 03.12 Р-18 (брифинг): в падении 80% капитала у тренда и пробоя, а закон Т-3 «не догонять» режет вдвое их входы
    # после сильного хода — ровно там, где они по устройству входят. Двойник без Т-3 для этих двух; сравнение 10.12.
    # 03.12 Р-21 (совещание): в обвал и отскок единственный плюс основного дала лесенка (+$16), а в падении её доля 0%.
    # Двойник: лесенка ~10% в падении (0,111 к сумме долей 1,0 → после нормировки ≈10%), остальное пропорционально. Сравнение 10.12.
    "L10": ("лесенка ~10% капитала в падении", {"env": {"BOOK_W_DOWN_LADDER": "0.111"}}),
    "T3": ("тренд и пробой без закона Т-3 «не догонять»", {"env": {"CODEX_T3_SKIP": "trend,breakout"}}),
    # 03.12 (В-1, карточка Станислава «Заменить монетой»): у FET нет символа на Bybit — сетка основного торгует её по
    # запасной цене Coinbase, зеркало повторить не может. Кандидат ALGO: связь с BTC 0,41 (у FET 0,70), ход 0,73%/ч.
    # История года: IS −0,18%/мес, OOS +0,05% к main (в допуске); QNT хуже (IS −0,23%). Живой судья — этот двойник.
    # 04.12: замена влита в main (PR 307, «да» Станислава) — двойник теперь контроль: прежняя FET вместо ALGO.
    "FX": ("контроль: сетка основного с прежней FET вместо ALGO",
           {"env": {"CRYPTO_GRID_COINS": "SOL,DOGE,PEPE,ETH,BNB,XRP,ADA,LINK,AVAX,SUI,SKY,ZEC,SEI,INJ,ICP,FET,NEAR,OP,"
                                         "TIA,ARB"}}),
    # 03.12 А-6 (разбор минуса ядра): обратная проверка — Т-3 жёсткий, отказ вместо половины после хода ≥5 диапазонов.
    # История: IS +1,69 против +1,00%/мес, OOS +4,00 против +3,90; просадка IS −15,6 против −14,5, OOS −7,9 против −9,0.
    "T3B": ("тренд и пробой: Т-3 жёсткий, не догонять после 5 диапазонов", {"env": {"CODEX_T3_BLOCK": "5"}}),
    # 04.12 поздние шорты 01–03.12 (вход в 2,6–4,7 диапазона ниже средней за сутки, выбивало отскоком): тренд и CTA
    # входят только на откате — не дальше 3 диапазонов от средней. История хуже main (IS −0,33, OOS −0,30%/мес) —
    # поэтому только живой двойник; судья — живые сделки, сверка 11.12.
    "STR3": ("тренд и CTA: вход только на откате (≤3 диапазона от средней за сутки)",
             {"env": {"CODEX_STRETCH_ATR": "3", "CODEX_STRETCH_FAMILY": "trend,cta"}}),
}


def _load(folder: Path, coin: str) -> dict:
    from .market import Bar
    out = {}
    with (folder / f"{coin}.csv").open() as fh:
        for r in csv.reader(fh):
            if r and r[0].isdigit():
                out[int(r[0])] = Bar(int(r[0]), *map(float, r[1:5]))
    return out


def replay(folder, start_ts: int, variant: dict, warm_h: int = WARM_H, end_ts: int | None = None) -> dict:
    """Прогон основного портфеля с одним изменённым правилом от start_ts. Окружение возвращает как было."""
    from dataclasses import replace

    from . import brain
    from .config import CryptoConfig
    from .engine import Engine
    folder = Path(folder)
    saved = brain.NET_CAP
    cfg_dir = None
    env_saved = {k: os.environ.get(k) for k in (variant.get("env") or {})}
    try:
        os.environ.update(variant.get("env") or {})      # настройки целой версии стратегии (V1); вернём в finally
        if "net_cap" in variant:
            brain.NET_CAP = float(variant["net_cap"])
        cfg_dir = Path(tempfile.mkdtemp(prefix="twin_"))
        cfg = CryptoConfig(state_dir=cfg_dir)
        if "no_conflict" in variant:
            cfg = replace(cfg, no_conflict=bool(variant["no_conflict"]))
        e = Engine(cfg, persist=False)
        if "adapt" in variant:
            e.adapt = bool(variant["adapt"])
        data = {c: (_load(folder, c) if (folder / f"{c}.csv").exists() else {}) for c in e.all_coins}
        # 05.12 (#542: CTA ядра + TradFi без истории в market/1h): общая шкала — пересечение только монет с полной
        # историей окна; монета без свечей до старта (нет файла, новый листинг, TradFi) не обнуляет прогон всей книги,
        # а торгует с той свечи, где появилась (как живой новый листинг).
        need = start_ts - warm_h * 3600 // 2
        full = [v for v in data.values() if v and min(v) <= need]
        ts = sorted(set.intersection(*[set(v) for v in full])) if full else []
        live = [t for t in ts if t >= start_ts and (end_ts is None or t < end_ts)]
        warm = [t for t in ts if t < start_ts][-warm_h:]
        if len(warm) < warm_h // 2 or not live:
            return {"error": "мало свечей"}
        for c in e.all_coins:
            e.seed_history(c, [data[c][t] for t in warm if t in data[c]])
        for b in e.bots:
            b.close_all(e._ctx(), "старт двойника")
            if "loss_cap" in variant and b.name in variant.get("only", [b.name]):
                b.loss_cap = float(variant["loss_cap"])
            if "scen_risk" in variant:
                b.scen_risk = bool(variant["scen_risk"])
            if "situ_react" in variant:
                b.situ_react = bool(variant["situ_react"])
            if "grid_step" in variant and b.name == "grid":
                b.step = float(variant["grid_step"])
            for attr in ("trail_atr", "vol_size", "corr_units", "guard_be", "vol_parity"):
                if attr in variant and b.name in variant.get("only", [b.name]):
                    setattr(b, attr, float(variant[attr]))
        if "situ_react" in variant:                   # книга только из свечей ДО старта прогона — без подглядывания
            from . import situations
            e.situ_book = situations.from_folder(folder, end_ts=start_ts)
        for s in e.account.sleeves.values():
            s.realized = s.fees = s.funding = 0.0
            s.wins = s.losses = 0
        eq0 = e.account.equity(e.prices)
        pk, dd, v = eq0, 0.0, eq0
        g_sum = g_n = 0
        # 04.12 (ступени плеча 100→200→300%, условия аудитора): худший день, наибольшая валовая и чистая доля,
        # удар BTC −10% (чистая длинная/короткая позиция × 10%) и OM-сценарий (крупнейшая позиция −90%, стоп не сработал)
        x = {"gross_max": 0.0, "net_max": 0.0, "btc10": 0.0, "om": 0.0, "worst_day": 0.0, "om_bc": 0.0,
             "om_coin": "", "om_bc_coin": ""}
        day_k, day_v0 = None, eq0
        for t in live:
            for c in e.all_coins:
                if t in data[c]:
                    e.on_bar(c, data[c][t], 3600)
            e.end_of_slice(1.0)
            e.events.clear()
            v = e.account.equity(e.prices)
            if v > 0:                                   # доля депозита в сделках (норма 90%, без плеча)
                gr = e.account.notional(e.prices) / v
                g_sum += gr
                g_n += 1
                net, big = 0.0, 0.0
                by = {}
                for sl in e.account.sleeves.values():
                    for c, ps in sl.positions.items():
                        if ps.qty and c in e.prices:
                            by[c] = by.get(c, 0.0) + ps.qty * e.prices[c]
                for c, n in by.items():
                    net += n
                    big = max(big, abs(n))
                x["gross_max"] = max(x["gross_max"], gr)
                x["net_max"] = max(x["net_max"], abs(net) / v)
                x["btc10"] = max(x["btc10"], abs(net) / v * 0.10)
                x["om"] = max(x["om"], big / v * 0.90)
                # 04.12 аудитор: OM-сценарий реалистичен только для монет уровня B/C (riskdial.tier)
                try:
                    from . import riskdial
                    bc = [(abs(n), c) for c, n in by.items() if riskdial.tier(e, c) != "A"]
                except Exception:  # noqa: BLE001
                    bc = []
                if bc:
                    nb, cb = max(bc)
                    if nb / v * 0.90 > x["om_bc"]:
                        x["om_bc"], x["om_bc_coin"] = nb / v * 0.90, cb
                if by:
                    nb, cb = max((abs(n), c) for c, n in by.items())
                    if nb / v * 0.90 >= x["om"] - 1e-12:
                        x["om_coin"] = cb
            k = int(t // 86400)
            if day_k is None:
                day_k = k
            if k != day_k:
                x["worst_day"] = min(x["worst_day"], v / day_v0 - 1) if day_v0 > 0 else x["worst_day"]
                day_k, day_v0 = k, v
            pk = max(pk, v)
            dd = min(dd, v / pk - 1)
        days = len(live) / 24
        return {"ret": v / eq0 - 1, "dd": dd, "days": days,
                "month": (max(v, 1.0) / eq0) ** (30.4 / max(days, 1.0)) - 1,
                "bots": {b: round(s.realized - s.fees, 2) for b, s in e.account.sleeves.items()},
                "trades": sum(s.wins + s.losses for s in e.account.sleeves.values()),
                "util": round(g_sum / g_n, 4) if g_n else 0.0,
                "fees": round(sum(s.fees for s in e.account.sleeves.values()), 2),
                **{k2: (round(v2, 4) if isinstance(v2, float) else v2) for k2, v2 in x.items()}}
    finally:
        brain.NET_CAP = saved
        for k, v in env_saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if cfg_dir is not None:
            shutil.rmtree(cfg_dir, ignore_errors=True)


def _since_ts(since: str) -> int:
    return int(datetime.fromisoformat(since).replace(tzinfo=timezone.utc).timestamp())


def run(folder, since: str = SINCE, windows: int = WINDOWS, variants=None, on_step=None) -> dict:
    """on_step(out) — после живого отрезка и после каждого окна истории (04.12 П-010: ночной прогон ~125 повторов
    не укладывался в 4 ч службы отдела развития на сервере, twins.json не появлялся ни разу)."""
    variants = variants or VARIANTS
    folder = Path(folder)
    btc = sorted(_load(folder, "BTC"))
    out = {"since": since, "live": {}, "windows": [], "variants": {k: v[0] for k, v in variants.items()}}
    s0 = _since_ts(since)
    for k, (_, kw) in variants.items():
        out["live"][k] = replay(folder, s0, kw)
        if on_step:                      # после каждого варианта: локально 25 вариантов не уложились в 25 мин
            on_step(out)
    # окна истории: равные доли года до начала бумаги (бумагу не смешиваем с историей)
    hist = [t for t in btc if t < s0]
    if len(hist) > WARM_H + 24 * 30 and windows:
        usable = hist[WARM_H:]
        step = len(usable) // windows
        for i in range(windows):
            st = usable[i * step]
            row = {"start": datetime.fromtimestamp(st, timezone.utc).strftime("%Y-%m-%d")}
            for k, (_, kw) in variants.items():
                row[k] = replay(folder, st, kw, end_ts=s0)
            out["windows"].append(row)
            if on_step:
                on_step(out)
    return out


def verdict(res: dict, key: str) -> str:
    """Заранее записанное правило: лучше по деньгам и просадка не хуже больше чем на DD_SLACK — на живом отрезке
    и в большинстве окон истории."""
    b, v = res["live"].get("base", {}), res["live"].get(key, {})
    if "ret" not in b or "ret" not in v:
        return "нет данных"
    live_ok = v["ret"] > b["ret"] and v["dd"] >= b["dd"] - DD_SLACK
    wins = [w for w in res["windows"] if "month" in w.get(key, {}) and "month" in w.get("base", {})]
    hist_ok = sum(w[key]["month"] > w["base"]["month"] and w[key]["dd"] >= w["base"]["dd"] - DD_SLACK
                  for w in wins)
    need = len(wins) // 2 + 1 if wins else 0
    if live_ok and hist_ok >= need:
        return f"✅ лучше и вживую, и в {hist_ok} из {len(wins)} окон истории"
    if live_ok:
        return f"⏳ вживую лучше, на истории только {hist_ok} из {len(wins)} окон"
    return f"❌ вживую не лучше (история: {hist_ok} из {len(wins)})"


def text(res: dict) -> str:
    lines = [f"👥 Двойники основного портфеля (тот же код, одно правило изменено), с {res['since']}:"]
    base = res["live"].get("base", {})
    for k, label in res["variants"].items():
        r = res["live"].get(k, {})
        if "ret" not in r:
            lines.append(f"• {label}: {r.get('error', 'нет данных')}")
            continue
        diff = "" if k == "base" or "ret" not in base else f", разница {r['ret'] - base['ret']:+.1%}"
        tail = "" if k == "base" else f" · {verdict(res, k)}"
        lines.append(f"• {label}: {r['ret']:+.1%} за {r['days']:.0f} дн., просадка {r['dd']:.0%}{diff}{tail}")
    return "\n".join(lines)


def markdown(res: dict) -> str:
    md = [f"# Двойники основного портфеля\n", text(res), "\n## Окна истории (до начала бумаги), %/мес и просадка\n"]
    keys = list(res["variants"])
    md.append("| старт | " + " | ".join(res["variants"][k] for k in keys) + " |")
    md.append("|---" * (len(keys) + 1) + "|")
    for w in res["windows"]:
        cells = []
        for k in keys:
            r = w.get(k, {})
            cells.append(f"{r['month']:+.1%} / {r['dd']:.0%}" if "month" in r else "—")
        md.append(f"| {w['start']} | " + " | ".join(cells) + " |")
    md.append("\nПравило выбора (записано заранее): лучше по деньгам и просадка не хуже больше чем на "
              f"{DD_SLACK:.0%} — и вживую с {res['since']}, и в большинстве окон. Решение по основному портфелю — "
              "только «да» Станислава.")
    return "\n".join(md)


def nightly(folder, arena_dir: Path, now: float | None = None, since: str = SINCE, windows: int = WINDOWS) -> str:
    d = Path(arena_dir) / "lab"
    d.mkdir(parents=True, exist_ok=True)
    day = datetime.fromtimestamp(now or datetime.now(timezone.utc).timestamp(), timezone.utc).strftime("%Y-%m-%d")

    def save(res, partial=True):
        res = dict(res, day=day, partial=partial, windows_done=len(res.get("windows") or []), windows_planned=windows)
        (d / "twins.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
        try:
            (d / "twins.md").write_text(markdown(res))
        except Exception as e:  # noqa: BLE001 — читаемая копия не важнее самих цифр
            print(f"twins.md: {type(e).__name__}: {e}", flush=True)
        return res

    res = save(run(folder, since=since, windows=windows, on_step=save), partial=False)
    return text(res)


def v1_line(arena_dir) -> str:
    """02.12: версия 1 в отчётах — только одной строкой «v2 против v1» по ночному двойнику (до итога 8.12)."""
    try:
        res = json.loads((Path(arena_dir) / "lab" / "twins.json").read_text())
    except (OSError, ValueError):
        return ""
    b, v = res.get("live", {}).get("base", {}), res.get("live", {}).get("V1", {})
    if "ret" not in b or "ret" not in v:
        return ""
    return (f"⚖️ v2 против v1 (ночной двойник с {res.get('since', '?')}): v2 {b['ret']:+.1%}, v1 {v['ret']:+.1%}, "
            f"разница {b['ret'] - v['ret']:+.1%} в пользу {'v2' if b['ret'] >= v['ret'] else 'v1'}.")
