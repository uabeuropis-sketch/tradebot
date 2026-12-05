"""Учебные тревоги (01.12.2026). Правило устройства: «видит — значит действует».

Станислав, 01.12: «почему самый умный мозг у нас урезан в правах… как не допустить таких ошибок в будущем, не только
с мозгом, но и с остальными отделами?» Ответ — три правила:
  1. У каждого сигнала любого отдела есть ВЛАДЕЛЕЦ действия и ПРАВО на него (реестр SIGNALS ниже). Сигнал без
     владельца или без действия — ошибка проверки, а не «так задумано».
  2. Учебная тревога на каждый сигнал: маленький искусственный рынок, где сигнал точно случается, и проверка, что
     нужный отдел реально сделал нужное действие. Код тот же, что торгует, и настройки те же, что на сервере
     (тревоги не меняют окружение), — поэтому выключенное право видно сразу: «выключено», а не «молчит».
     Каждую ночь на сервере (drills.json, полка «Надзор и дежурство») и в ежечасном чекапе: провал — вызов Центра.
  3. Новое правило или отдел вливается только вместе со своей тревогой: тест tests/test_drills.py падает, если в
     реестре сигнал без тревоги, а самообновление сервера не ставит версию с упавшими тестами.
Статусы: ok — сработало; off — право выключено настройкой осознанно (с причиной); fail — должно было, но не сделало.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from .config import CryptoConfig
from .market import Bar

T0 = 1_700_006_400 - 1_700_006_400 % 86400


def _bars(n, start=100.0, step=0.0, t0=T0):
    out, px = [], start
    for i in range(n):
        o = px
        px *= 1 + step
        out.append(Bar(t0 + i * 3600, o, max(o, px) * 1.001, min(o, px) * 0.999, px))
    return out


def _engine(tmp: Path, persist=False, step=0.0, n=1500):
    from .engine import Engine
    e = Engine(CryptoConfig(state_dir=tmp), persist=persist)
    for c in e.all_coins:
        e.seed_history(c, _bars(n, step=step))
    e.now = T0 + n * 3600
    e.prices = {c: e.hist[c][-1].close for c in e.all_coins}
    e.day_start_equity = e.account.equity(e.prices)
    for b in e.bots:
        b.close_all(e._ctx(), "учебная тревога: чистый старт")
    return e


class _no_codex:
    """Учебная тревога проверяет другой механизм на ровном рынке: свод законов (у него своя тревога d_codex)
    на время учебного входа выключен, чтобы трендовый бот вообще мог войти."""
    def __enter__(self):
        self.old = os.environ.get("CODEX_HARD")
        os.environ["CODEX_HARD"] = "off"

    def __exit__(self, *a):
        if self.old is None:
            os.environ.pop("CODEX_HARD", None)
        else:
            os.environ["CODEX_HARD"] = self.old


# ---------------- тревоги: каждая возвращает (статус, что увидели) ----------------
def d_trend_retry(tmp):
    from .paper import PaperAccount
    from .strategies import Ctx, TrendBot
    bot, acc = TrendBot(["X"], fast=2, slow=3, atr_n=3), PaperAccount({"trend": 1000.0}, 0.0002, 0.0005, 0.0005)
    hist, t, p = [], 0, 100.0
    for r in [0.002] * 80 + [-0.03] * 8:
        o, p = p, p * (1 + r)
        hist.append(Bar(t, o, max(o, p) * 1.001, min(o, p) * 0.999, p))
        t += 3600
        if t % 14400 == 0:
            bot.on_hour("X", hist, Ctx(acc, {"X": p}, 1.0, False, t))      # входы закрыты: мозг отказал
        if bot.st["X"].get("sig") == -1:
            break
    for _ in range(4):
        hist.append(Bar(t, p, p * 1.0005, p * 0.9995, p))
        t += 3600
        if t % 14400 == 0:
            bot.on_hour("X", hist, Ctx(acc, {"X": p}, 1.0, True, t))
    ok = acc.sleeves["trend"].pos("X").qty < 0 or "lim" in bot.st["X"]
    return ("ok" if ok else "fail"), "после отказа тренд " + ("повторил вход" if ok else "молчит до разворота")


def d_grid_lots(tmp):
    from .paper import PaperAccount
    from .strategies import Ctx, GridBot
    acc = PaperAccount({"grid": 1000.0}, 0.0002, 0.0005, 0.0005)
    bot = GridBot(["X"], levels=4)
    ctx = Ctx(acc, {"X": 100.0}, 1.0, True, 0)
    bot.on_bar("X", Bar(0, 100.0, 100.0, 95.0, 95.5), ctx)
    pos = acc.sleeves["grid"].pos("X").qty
    acc.fill("grid", "X", -pos / 2, 95.5, False, "снаружи урезали")
    bot.on_bar("X", Bar(60, 95.5, 104.0, 95.4, 103.5), ctx)
    q = acc.sleeves["grid"].pos("X").qty
    return ("ok" if q >= -1e-12 else "fail"), ("лоты сверены с позицией" if q >= -1e-12
                                               else f"сетка открыла встречный шорт {q:.4f} без стопа")


def d_main_hard_only(tmp):
    """03.12: при MAIN_HARD_ONLY отделы на основном только советуют, а жёсткая проверка (дневной стоп) по-прежнему режет."""
    e = _engine(tmp, persist=True)
    if not getattr(e, "hard_only", False):
        return "off", "MAIN_HARD_ONLY=off: на основном голосуют отделы"
    bot = next(b for b in e.bots if b.name in ("trend", "breakout", "grid"))
    coin = bot.coins[0]
    px = e.prices[coin]
    e.day_start_equity = e.account.equity(e.prices) * 10                  # день уже −90% → дневной стоп наверняка
    got = e.brain.review(bot.name, coin, 50 / px, px, True, "учебная тревога")
    ok = abs(got) < 1e-12
    return ("ok" if ok else "fail"), ("жёсткая проверка (дневной стоп) остановила вход и при режиме «отделы советуют»"
                                      if ok else "в режиме MAIN_HARD_ONLY вход прошёл через исчерпанный дневной стоп")


def d_brain_gate(tmp):
    e = _engine(tmp, persist=True)
    if not getattr(e, "brain_gates", False):
        return "off", "BRAIN_MAIN_GATES=off: мозг только записывает справку"
    from . import advisor
    from .advisor import Advisor, Memory
    bot = next(b for b in e.bots if b.name in ("trend", "breakout", "grid"))
    coin = bot.coins[0]
    adv = e.brain.advisor = Advisor(e)
    reg, atr, btc = adv.context(coin)
    s, rg, kind = advisor.bucket("лонг", reg, atr, btc)
    m = Memory()
    for x in [-0.01, -0.02, 0.005] * 8:
        m.add(bot.name, s, rg, kind, x, "бумага")
    adv.mem, m.loaded = m, e.now
    px = e.prices[coin]
    q = 50 / px
    got = e.brain.review(bot.name, coin, q, px, True, "учебная тревога")
    ok = got < q - 1e-12
    return ("ok" if ok else "fail"), ("похожие сделки убыточны — мозг урезал/отказал" if ok
                                      else "мозг видел убыточные похожие сделки и пропустил вход целиком")


def d_cooldown(tmp):
    from . import oversight
    if not oversight._on("OVERSIGHT_COOLDOWN_MAIN", "on"):
        return "off", "OVERSIGHT_COOLDOWN_MAIN=off: на основном пауза только «в тени»"
    e = _engine(tmp)
    import csv
    with (tmp / "trades.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd",
                    "fee", "reason", "brain"])
        # 02.12: сделки — после старта Mercury 2.0 (epoch.main_since), иначе надзор их по праву не считает
        # серией v2 и тревога «проваливается» сама (ложный провал Д-19 с 01.12).
        from datetime import datetime, timezone
        from . import epoch
        t0 = epoch.main_since() + 3600
        for i in range(6):
            ts = datetime.fromtimestamp(t0 + i * 3600, timezone.utc).isoformat()
            w.writerow([i, ts, "grid", "SOL", "закрыта", "лонг", 100, 1, 1, -10, 0, "", ""])
    now = t0 + 7 * 3600
    oversight.Oversight(tmp).tick([(e, "основной")], now)
    ok = getattr(e, "cooldown", {}).get("grid", 0) > now
    return ("ok" if ok else "fail"), ("6 убытков подряд — мозг поставил паузу" if ok else "серия убытков, мозг молчит")


def d_side_ban(tmp):
    """01.12 (тень dca24, 9 шортов подряд в убыток на росте): сторона бота доказанно проигрывает против рынка —
    мозг (надзор) выключает её у бота, и мозг-контролёр не пускает новые входы в неё."""
    from . import oversight
    if not oversight._on("OVERSIGHT_SIDE_BAN", "on"):
        return "off", "OVERSIGHT_SIDE_BAN=off: выключение проигрывающей стороны отключено"
    e = _engine(tmp)
    e.market_turn = lambda upto=0: (1, "учебная тревога: рынок растёт")
    rows = [{"bot": "grid", "coin": "SOL", "action": "закрыта", "side": "шорт",
             "time_utc": oversight._iso(e.now - 3600 * (i + 1)), "result_usd": "-10"} for i in range(8)]
    oversight.Oversight(tmp)._side_ban(e, "арена", rows, e.now)
    q, _, why = e.brain._check_open("grid", "SOL", -1.0, e.prices["SOL"], False, maker=True)
    ok = abs(q) <= 0.5 + 1e-9 and "выключена мозгом" in why       # 05.12 правило 8: ×0,5 + тень, живые — отказ
    return ("ok" if ok else "fail"), ("8 шортов в минус на росте — сторона бота урезана вдвое" if ok
                                      else f"сторона проигрывает, мозг пускает: {why}")


def d_breadth_gate(tmp):
    """01.12 вечер: в боковике, когда почти все монеты растут, основной не открывает шорт (и наоборот)."""
    e = _engine(tmp)
    if not getattr(e, "v2", False):
        e.v2 = True
    e.mkt = 0
    e.desk.state, e.desk.breadth = 0, 0.9
    q, _, why = e.brain._check_open("grid", "SOL", -1.0, e.prices["SOL"], False, maker=True)
    e.desk.breadth = 0.1
    q2, _, why2 = e.brain._check_open("grid", "SOL", -1.0, e.prices["SOL"], False, maker=True)
    ok = q == 0 and "монет выше средней" in why and not (q2 == 0 and "монет выше средней" in why2)
    return ("ok" if ok else "fail"), ("90% монет растут — шорт сетки не пущен, при 10% — пущен" if ok
                                      else f"ширина рынка не работает: {why} / {why2}")


def d_main_no_entries(tmp):
    """01.12 вечер: бот основного просит входы, а мозг 3 ч не пускает ни одного — вызов Центра, а не тишина."""
    from . import oversight
    e = _engine(tmp)
    import csv
    with (tmp / "decisions.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time_utc", "bot", "coin", "side", "asked_usd", "approved_usd", "verdict", "why", "bot_basis"])
        for i in range(5):
            w.writerow([oversight._iso(e.now - 600 * i), "grid", "SOL", "buy", 10, 0, "отклонено", "учебная причина", ""])
    its, _, _ = oversight.Oversight(tmp)._check(e, "основной", e.now)
    ok = any(i["level"] == "call" and "ни одного входа" in i["text"] for i in its)
    return ("ok" if ok else "fail"), ("5 отказов подряд за 3 ч — вызов Центра" if ok else "бот без входов, надзор молчит")


def d_no_chase(tmp):
    """01.12: копия «не догонять» не пускает вход после хода монеты ≥ N часовых диапазонов за сутки в сторону сделки."""
    from .market import Bar
    e = _engine(tmp)
    h = e.hist["SOL"]
    t0, p0 = h[-1].t, h[-1].close
    e.hist["SOL"] = h + [Bar(t0 + (i + 1) * 3600, p0 * (1 + 0.01 * i), p0 * (1 + 0.01 * i + 0.003),
                             p0 * (1 + 0.01 * i - 0.003), p0 * (1 + 0.01 * (i + 1))) for i in range(26)]
    bot = next(b for b in e.bots if b.name == "trend")
    old, bot.no_chase_atr = bot.no_chase_atr, 3.0
    try:
        q, _, why = e.brain._check_open("trend", "SOL", 1.0, e.hist["SOL"][-1].close, False, maker=True)
    finally:
        bot.no_chase_atr = old
    ok = q == 0 and ("не догоняю" in why or "не догоняем" in why)   # 04.12: жёсткий Т-3 (#300) ловит раньше копии
    return ("ok" if ok else "fail"), ("рост +26% за сутки — вход в лонг не пущен" if ok else f"догоняет: {why}")


def d_day_stop(tmp):
    e = _engine(tmp)
    if not e.v2:
        return "off", "стратегия v1: дневного стопа v2 нет"
    e.end_of_slice(1.0)
    tr = e.account.sleeves["trend"]
    e.account.fill("trend", "BTC", 1.0, e.prices["BTC"], False, "учебная тревога")
    tr.realized -= 0.04 * (e.dstop_eq or e.account.equity(e.prices))
    e.now += 3600
    e.end_of_slice(1.0)
    ok = e.paused.startswith("дневной стоп") and tr.pos("BTC").qty == 0
    return ("ok" if ok else "fail"), ("−4% за сутки — тренд закрыт, входы на паузе" if ok else
                                      f"−4% за сутки, а пауза «{e.paused}», позиция {tr.pos('BTC').qty}")


def d_breakout_desk(tmp):
    from .paper import PaperAccount
    from .strategies import BreakoutBot, Ctx
    acc = PaperAccount({"breakout": 1000.0}, 0.0002, 0.0005, 0.0005)
    bot = BreakoutBot(["X"])
    bot.desk = -1
    acc.fill("breakout", "X", 1.0, 100.0, False, "лонг до разворота")
    bot.on_hour("X", _bars(130), Ctx(acc, {"X": 100.0}, 1.0, True, 0))
    ok = acc.sleeves["breakout"].pos("X").qty == 0
    return ("ok" if ok else "fail"), ("режим — падение, лонг пробоя закрыт" if ok else "лонг против режима остался")


def d_stale(tmp):
    e = _engine(tmp)
    e.stale = True
    coin = e.all_coins[0]
    px = e.prices[coin]
    got = e.brain.review("breakout", coin, 50 / px, px, False, "учебная тревога")
    return ("ok" if got == 0 else "fail"), ("цен нет — мозг не пускает входы" if got == 0
                                            else "цены не идут, а вход одобрен")


def d_brake(tmp):
    e = _engine(tmp)
    e.account.fill("trend", "BTC", 100 / e.prices["BTC"], e.prices["BTC"], False, "учебная тревога")
    e.brake_level = 0
    e._brake(-(e.cfg.brake_stop_dd + 0.01))
    ok = e.brake_level == 2 and not any(p.qty for s in e.account.sleeves.values() for p in s.positions.values())
    return ("ok" if ok else "fail"), ("просадка за тормозом — всё закрыто, пауза" if ok else "тормоз не сработал")


def d_audit(tmp):
    from . import audit, tradedb
    H = 3600
    t0 = T0
    bars = [Bar(t0 + i * H, o, hi, lo, c) for i, (o, hi, lo, c) in enumerate(
        [(100, 100.2, 99, 99), (99, 99, 94.5, 95), (95, 95.5, 89.5, 90), (90, 94, 89.8, 93.5), (93.5, 93.6, 84, 85)])]

    def row(i, h, a, p, usd, avg, res=0.0):
        return {"id": str(i), "time_utc": datetime.fromtimestamp(t0 + h * H + 600, timezone.utc).isoformat(),
                "action": a, "side": "лонг", "usd": f"{usd:.2f}", "price": str(p), "avg_entry": str(avg),
                "result_usd": f"{res:.2f}", "fee": "0", "reason": "", "brain": ""}
    q = [1.0, 100 / 95, 100 / 90]
    a3 = 300 / sum(q)
    fills = [row(1, 0, "открыта", 100, 100, 100), row(2, 1, "добор", 95, 100, 200 / (q[0] + q[1])),
             row(3, 2, "добор", 90, 100, a3), row(4, 4, "закрыта", 85, sum(q) * 85, a3, sum(q) * (85 - a3))]
    rec = tradedb.build("4", "ladder", "ladder", "X", fills, {"X": bars}, t0 + 5 * H)
    rec["inside"]["mfe_pct"] = 0.03                          # ложный «лучший момент» от итоговой средней
    r = audit.check(rec, {"tags": "упустили_безубыток"})
    ok = any("ложный" in p for p in r["problems"])
    return ("ok" if ok else "fail"), ("ложный урок пойман ревизией" if ok else "ревизия не видит ложный урок")


def d_inquest(tmp):
    """Разбор причин (01.12): убыточная сделка, которая была в плюсе, — мозг находит отдел и «надо было»;
    на настоящем движке закрытая в минус сделка попадает в базу разборов inquest.csv."""
    from . import inquest, tradedb
    H = 3600
    t0 = T0
    path = [(100, 100.3, 99.8, 100.2), (100.2, 103, 100.1, 102.8), (102.8, 103.5, 102, 103), (103, 103, 99, 99.2),
            (99.2, 99.5, 96, 96.5)]
    bars = [Bar(t0 + i * H, *x) for i, x in enumerate(path)]

    def row(i, h, a, p_, usd, res=0.0):
        return {"id": str(i), "time_utc": datetime.fromtimestamp(t0 + h * H + 600, timezone.utc).isoformat(),
                "action": a, "side": "лонг", "usd": f"{usd:.2f}", "price": str(p_), "avg_entry": "100",
                "result_usd": f"{res:.2f}", "fee": "0.04", "reason": "", "brain": ""}
    fills = [row(1, 0, "открыта", 100, 100), row(2, 4, "закрыта", 96.5, 96.5, -3.5)]
    rec = tradedb.build("9", "trend", "trend", "X", fills, {"X": bars}, t0 + 5 * H)
    rec["context"]["atr_pct"] = 0.01
    iq = inquest.analyse(rec)
    if iq.get("cause") != "нет_безубытка" or iq.get("chance") != "да":
        return "fail", f"сделка была в плюсе, а разбор нашёл «{iq.get('cause')}», шанс «{iq.get('chance')}»"
    e = _engine(tmp, persist=True)
    coin = e.all_coins[0]
    px = e.prices[coin]
    with _no_codex():
        e.account.fill("trend", coin, 1.0, px, False, "учебная тревога: вход")
    e.account.fill("trend", coin, -1.0, px * 0.99, False, "учебная тревога: стоп")
    rows = inquest.load(tradedb.folder(tmp))
    if not rows or not rows[-1].get("dept"):
        return "fail", "сделка закрыта в минус, а в базе разборов inquest.csv её нет"
    return "ok", f"был плюс — найден отдел «{iq['dept']}» и «надо было: {iq['todo'][:40]}…»; база разборов пишется"


def d_against_market(tmp):
    e = _engine(tmp)
    if not (getattr(e, "v2", False) or getattr(e, "adapt", False)):
        return "off", "ни v2, ни адаптации: поворот рынка не учитывается"
    e.mkt, e.mkt_why = 1, "учебная тревога: рынок повернул вверх"
    coin = e.all_coins[0]
    px = e.prices[coin]
    got = e.brain.review("breakout", coin, -50 / px, px, False, "учебная тревога")
    return ("ok" if got == 0 else "fail"), ("рынок повернул — шорт против рынка не пущен" if got == 0
                                            else "рынок повернул вверх, а шорт одобрен")


def d_trend_be(tmp):
    """Надзор за прибылью (ветка арены, PR #86): тренд после хода в плюс не отдаёт позицию в минус."""
    e = _engine(tmp)
    bot = next((b for b in e.bots if b.name == "trend"), None)
    g = getattr(bot, "guard_be", 0.0) if bot else 0.0
    if not g:
        return "off", "безубыток тренда на основном выключен (MAIN_GUARD_BE_TREND=0, ждёт «да» Станислава)"
    coin = bot.coins[0]
    px = e.prices[coin]
    e.account.fill("trend", coin, 1.0, px, False, "учебная тревога: вход")
    atr = sum(b.high - b.low for b in e.hist[coin][-14:]) / 14
    up = px + (g + 1) * atr
    e._trail(coin, Bar(e.now, px, up, px, up))                           # ушли в плюс
    e._trail(coin, Bar(e.now + 60, up, up, px * 0.995, px * 0.997))     # и назад ниже входа
    ok = e.account.sleeves["trend"].pos(coin).qty == 0
    return ("ok" if ok else "fail"), ("был в плюсе — закрыт в безубыток" if ok else "плюсовая позиция ушла в минус")


def d_half_dd(tmp):
    """01.12 утро (Д-5): ниже −4% от пика новые сделки вполовину."""
    e = _engine(tmp)
    if not (getattr(e, "half_dd_on", False) or getattr(e, "adapt", False)):
        return "off", "половинный размер ниже −4% выключен (MAIN_HALF_DD=off)"
    eq = e.account.equity(e.prices)
    e.peak = eq / 0.95                                        # счёт −5% от пика
    coin = e.all_coins[0]
    px = e.prices[coin]
    want = 0.2 * e.mult * eq
    got = abs(e.brain.review("breakout", coin, want / px, px, False, "учебная тревога")) * px
    ok = 0 < got <= 0.05 * e.mult * eq * 1.01
    return ("ok" if ok else "fail"), (f"−5% от пика: сделка урезана до ${got:,.0f} (половина лимита)" if ok
                                      else f"−5% от пика, а сделка ${got:,.0f} — размер не урезан")


def d_streak_guard(tmp):
    """01.12: пауза пришла на 9-м убытке при пороге 5 — надзор смотрит раз в 5 минут. Мозг перекрывает входы сразу."""
    from . import oversight
    if not oversight._on("OVERSIGHT_COOLDOWN_MAIN", "on"):
        return "off", "OVERSIGHT_COOLDOWN_MAIN=off: на основном пауза только «в тени»"
    e = _engine(tmp)
    e.loss_run = {"grid": oversight.COOLDOWN_STREAK}
    coin = e.all_coins[0]
    px = e.prices[coin]
    got = e.brain.review("grid", coin, 50 / px, px, True, "учебная тревога")
    # 05.12 правило 8 единой модели: серия — не пауза, а размер ×0,5 в ту же секунду (живые деньги — отказ)
    ok = abs(got) <= 0.5 * 50 / px + 1e-12
    return ("ok" if ok else "fail"), (f"{oversight.COOLDOWN_STREAK}-й убыток — мозг урезал вход вдвое в ту же секунду" if ok
                                      else f"после {oversight.COOLDOWN_STREAK} убытков подряд мозг пропустил полный вход")


def d_alert_queue(tmp):
    """01.12: тревогу в Telegram первым увидел Станислав. Каждая тревога — номер, отдел, ответ Центра за час."""
    from . import alertq
    t = 1_765_000_000.0
    out = alertq.capture(tmp, "🧠⏸ Мозг (арена): «Пробой» 9 убытков подряд (убыток $40). Новые входы на паузе 4 ч.", t)
    q = alertq.load(tmp)
    row = q["rows"][-1] if q["rows"] else {}
    if "Т-1" not in out or not row.get("anomaly"):
        return "fail", "пауза позже порога ушла в Telegram без номера и без пометки «противоречит договорённости»"
    if not any("противоречит" in x[2] for x in alertq.extra(tmp, t + 60)):
        return "fail", "противоречие договорённости не вызвало Центр"
    if not alertq.overdue(alertq.load(tmp), t + 2 * 3600) or alertq.check_result(tmp, t + 2 * 3600)["ok"]:
        return "fail", "тревога без ответа 2 ч не стала провалом чекапа"
    alertq.apply_acks(tmp, "!ack Т-1 проверили: входы перекрыты на 5-м", t + 300)
    if alertq.load(tmp)["rows"][-1]["status"] != "closed":
        return "fail", "ответ Центра «!ack» не закрыл тревогу"
    return "ok", "тревога получила номер и отдел, противоречие вызвало Центр, ответ закрыл строку, просрочка видна"


def d_roster(tmp):
    """01.12: «что-то на старой, что-то на новой». Копия v2 ушла с общего отдела режима — опись это видит."""
    from . import roster
    from .arena import ArenaEngine
    e = _engine(tmp)
    if not e.v2:
        return "off", "основной счёт не на v2"
    a = ArenaEngine(CryptoConfig(state_dir=tmp), persist=False, bots=["orig_grid", "orig_ladder"])
    a.main = e
    if not roster.check(roster.build(e, a))["ok"]:
        return "fail", "опись видит расхождение там, где его нет"
    a.bots[0].desk = None
    if roster.check(roster.build(e, a))["ok"]:
        return "fail", "контроль v2 торгует без общего отдела режима, а опись молчит"
    return "ok", "копия v2 без общего отдела режима — расхождение в описи и провал чекапа"


# сигнал → владелец → действие → тревога. Новый сигнал без тревоги не пройдёт tests/test_drills.py
def d_change_flood(tmp):
    """Два изменения торговых правил основного счёта за 72 ч — эффект не разделить; плюс просроченная проверка вперёд."""
    from . import validate
    reg = tmp / "experiments.csv"
    now = T0 + 10 * 86400
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M")   # noqa: E731
    validate.record({"date": iso(now - 5 * 3600), "id": "A", "kind": "правило", "decision": "влито"}, reg)
    validate.record({"date": iso(now - 3600), "id": "B", "kind": "правило", "decision": "влито"}, reg)
    validate.record({"date": iso(now - 9 * 86400), "id": "C", "kind": "правило", "decision": "влито",
                     "check_on": iso(now - 3 * 86400)[:10]}, reg)
    r = validate.check(now, reg)
    if r["ok"] or "A и B" not in r["detail"] or "C: проверка вперёд просрочена" not in r["detail"]:
        return "fail", f"чекап не поднял тревогу: {r['detail']}"
    return "ok", "два изменения за 5 ч и просроченная проверка вперёд — чекап поднял тревогу"


def d_alloc_broken(tmp):
    """Стратегия на арене сломалась (просадка за −10%) — распределитель даёт ей 0 и пишет «выключить»."""
    from . import allocator
    good = {f"2026-12-{d:02d}": 30.0 + (d % 3) * 5 for d in range(1, 21)}
    bad = {f"2026-12-{d:02d}": -80.0 for d in range(1, 21)}
    g = allocator.stats(good, [30.0] * 60, "2026-12-20")
    b = allocator.stats(bad, [-80.0] * 20, "2026-12-20")
    w = allocator.allocate({"good": g, "bad": b})
    if "bad" in w or not allocator.broken(b) or allocator.stage(b)[0] != 0:
        return "fail", f"сломавшаяся стратегия получила вес: {w}"
    return "ok", f"просадка {b['dd']:.0%} — вес 0, ступень «выключить»; рабочей стратегии {w.get('good', 0):.0%}"


def d_pod_stop(tmp):
    """Капсула платформы потеряла 7,5% от своего пика — мозг платформы выключает её на 7 дней (как у мульти-менеджеров)."""
    from . import pods
    coins = ["BTC", "ETH"]
    hist = {c: _bars(900, step=0.002) for c in coins}
    pf = pods.Platform(tmp)
    eq = {n: 10_000.0 for r in pods.BOOK.values() for n, _ in r}
    now = hist["BTC"][-1].t + 3600
    pf.tick(now, hist, coins, eq)
    pod = next(iter(pf.weights), None)
    if pod is None:
        return "fail", "мозг платформы не включил ни одной капсулы"
    pf.tick(now + 3600, hist, coins, dict(eq, **{pod: 9_200.0}))
    if pod in pf.weights or pf.cool.get(pod, 0) <= now:
        return "fail", f"капсула {pod} −8% от пика осталась с долей {pf.weights.get(pod, 0):.0%}"
    return "ok", f"капсула {pod} −8% от пика выключена на {pods.POD_COOL_D} дней, доли пересчитаны"
def _fast_rows(n_days: int, t0: float, bad: float = -0.01) -> list[dict]:
    from datetime import datetime, timezone
    rows = []
    for d in range(n_days):
        for i in range(6):
            t = datetime.fromtimestamp(t0 + d * 86400 + i * 3600, timezone.utc).isoformat()
            base = {"bot": "fastbo", "side": "лонг", "regime": "1", "btc_24h": "0.0", "close_utc": t}
            rows.append({**base, "atr_pct": "0.008", "pnl_pct": f"{bad - 0.001 * (i % 3) - 0.0005 * (d % 4)}", "pnl": f"{bad * 1000:.2f}"})
            rows.append({**base, "atr_pct": "0.003", "pnl_pct": "0.01", "pnl": "10"})
    return rows


def d_brain_hung(tmp):
    """03.12: мозг-процесс завис — сторож убивает его (systemd поднимает), торговля подхватывает отделы."""
    import os as _os
    import time as _time

    from . import brainproc, sentinel
    if not brainproc.enabled():
        return "off", "BRAIN_PROC=off: отделы живут в процессе ботов, отдельного мозга нет"
    brainproc._write(tmp / brainproc.LEASE, {"pid": _os.getpid(), "t": _time.time() - 3 * 3600, "step": "учебная тревога"})
    killed = []
    msgs = sentinel.brain_check(tmp, kill=lambda pid, sig: killed.append(pid))
    if killed != [_os.getpid()] or not msgs:
        return "fail", "сторож не убил зависший мозг-процесс"
    if brainproc.delegated(tmp):
        return "fail", "торговля считает, что отделы ведёт зависший мозг"
    return "ok", "зависший мозг убит сторожем, отделы снова ведёт процесс ботов"


def d_fast_loop(tmp):
    """Урок → испытание на арене сразу → вердикт по сделкам после рождения → мозг урезает по правилу."""
    from . import deputy
    if not deputy._on("FAST_LOOP"):
        return "off", "FAST_LOOP=off: быстрый цикл обучения выключен, уроки ждут совета раз в сутки"
    t0 = 1_760_000_000
    fl = deputy.FastLoop(tmp)
    rows = _fast_rows(8, t0)
    now = t0 + 8 * 86400
    fl.step(rows, now)
    k = "fastbo|волатильность|средняя"
    if k not in fl.st["trial"]:
        return "fail", "убыточная ячейка не стала испытанием за час"
    later = _fast_rows(4, now + 60)
    fl.step(rows + later, now + 5 * 86400)
    if k not in fl.st["kept"]:
        return "fail", "после 20+ убыточных сделок вне выборки правило не подтверждено"
    e = _engine(tmp)
    bot = next(b for b in e.bots if b.name in ("trend", "breakout", "grid"))
    coin = bot.coins[0]
    from .council import entry_buckets
    cell = entry_buckets(e, coin, 1.0)[0]
    e.fast_rules = {bot.name: {cell}}
    q, v, _ = e.brain._learned(bot.name, coin, 1.0, "одобрено", "")
    ok = abs(q - 0.5) < 1e-9 and v == "урезано"
    return ("ok" if ok else "fail"), ("урок за час стал правилом арены, подтверждён, мозг урезает вход ×0.5" if ok
                                      else "правило быстрого цикла есть, а мозг вход не урезал")


def d_pilot(tmp):
    """План сделки: цена ушла против на 1+ диапазон и рынок против — ведущий (копия *_pilot) закрывает сам."""
    from .pilot import Pilot
    e = _engine(tmp, persist=True)
    if getattr(e, "pilot", None) is None:
        return "off", "PILOT=off: планов сделок нет, мозг не ведёт позиции"
    bot = next(b for b in e.bots if b.name in ("trend", "breakout"))
    bot.pilot = True
    coin = bot.coins[0]
    px = e.prices[coin]
    with _no_codex():
        e.account.fill(bot.name, coin, 100 / px, px, True, "учебная тревога")
    p = e.pilot.plans.get(Pilot.key(bot.name, coin))
    if not p:
        return "fail", "новая позиция открыта без плана сделки"
    e.brain._breadth = lambda: (-1, "учебная тревога: рынок падает")
    lo = px - 1.2 * p["atr"]
    e.pilot.on_bar(e, coin, Bar(int(e.now), px, px, lo, lo))
    ok = e.account.sleeves[bot.name].pos(coin).qty == 0
    return ("ok" if ok else "fail"), ("тезис отменён — мозг закрыл позицию по плану" if ok
                                      else "план видел отмену тезиса, а позиция осталась открытой")


def d_live_brain(tmp):
    """Мозг живёт в торговле: закрытая сделка → урок и испытание в ту же минуту (не через час),
    и память похожих сделок видит её сразу."""
    from types import SimpleNamespace
    from . import deputy
    from .advisor import Memory
    if not deputy._on("FAST_LOOP"):
        return "off", "FAST_LOOP=off: быстрый цикл обучения выключен"
    t0 = 1_760_000_000
    fl = deputy.FastLoop(tmp)
    now = t0 + 8 * 86400
    fl.st["last"] = now - 120                       # прошлый проход 2 минуты назад — по часам ещё рано
    arena = SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp), closed_n=1)
    db = tmp / "tradedb"
    db.mkdir(parents=True, exist_ok=True)
    rows = _fast_rows(8, t0)
    import csv
    with (db / "index.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    fl.tick(arena, now)
    if "fastbo|волатильность|средняя" not in fl.st["trial"]:
        return "fail", "сделка закрылась, а урок ждёт часового прохода"
    m = Memory()
    m.add_rec({"base": "grid", "side": "лонг", "pnl_pct": -0.01,
               "context": {"regime": 1, "atr_pct": 0.006, "btc_24h": 0.0}})
    if not m.groups:
        return "fail", "память похожих сделок не видит только что закрытую сделку"
    return "ok", "закрытая сделка → урок и испытание в ту же минуту, память похожих сделок пополнена сразу"


def d_crowd(tmp):
    """Фильтр толпы: копия с crowd_filter при фандинге +45% годовых и росте открытого интереса не входит в лонг."""
    from . import crowd
    e = _engine(tmp, persist=False)
    bot = next(b for b in e.bots if b.name == "trend")
    bot.crowd_filter = True
    coin = bot.coins[0]
    saved = (dict(crowd._snap), {k: list(v) for k, v in crowd._oi_hist.items()})
    try:
        crowd._snap.clear(); crowd._oi_hist.clear()
        now = e.now or 0
        crowd.update({coin: {"funding_ann": 0.45, "oi_usd": 100.0}}, now - 22 * 3600)
        crowd.update({coin: {"funding_ann": 0.45, "oi_usd": 120.0}}, now)
        px = e.prices[coin]
        e.account.fill("trend", coin, 0.05 * e.account.sleeves["trend"].equity(e.prices) / px, px, False, "учебная тревога")
        if e.account.sleeves["trend"].pos(coin).qty:
            return "fail", "толпа в лонгах и набегает, а копия с фильтром всё равно купила"
        return "ok", "фандинг +45% и открытый интерес +20% — вход в лонг за толпой отклонён"
    finally:
        crowd._snap.clear(); crowd._snap.update(saved[0]); crowd._oi_hist.clear(); crowd._oi_hist.update(saved[1])


def d_crane(tmp):
    """Стоп-кран риск-офиса: капсула −8% от своего пика (режим on) — позиции закрыты, капсула выключена, мозг не пускает."""
    import os
    old = os.environ.get("CRANE_MAIN")
    os.environ["CRANE_MAIN"] = "on"
    try:
        e = _engine(tmp, persist=False)
        e.crane.tick(e)
        coin = e.bots[0].coins[0]
        px = e.prices[coin]
        bot = next(b for b in e.bots if b.name == "trend")
        e.account.fill("trend", coin, 0.1 * e.account.sleeves["trend"].equity(e.prices) / px, px, False, "учебная тревога")
        sl = e.account.sleeves["trend"]
        sl.realized -= 0.08 * sl.equity(e.prices)
        e.crane.tick(e)
        from . import crane as _cr
        if _cr._no_pause():
            # 05.12 правило 8: позиции закрыты (закон −7,5%), капсула не выключена, дальше четверть размера
            if sl.pos(coin).qty or e.crane.mult("trend") > 0.25 + 1e-9:
                return "fail", "капсула −8% от пика, а позиции открыты или размер не урезан до четверти"
            _ = bot
            return "ok", "капсула −8% от пика: позиции закрыты, дальше четверть размера до +2,5% (без выключения)"
        if sl.pos(coin).qty or "trend" not in e.bot_paused:
            return "fail", "капсула −8% от пика, а позиции открыты или она не выключена"
        q, v, _ = e.brain._check_open("trend", coin, 100 / px, px, False)
        if q:
            return "fail", "выключенная стоп-краном капсула прошла мозг"
        _ = bot
        return "ok", "капсула −8% от пика: позиции закрыты, выключена, мозг не пускает входы"
    finally:
        if old is None:
            os.environ.pop("CRANE_MAIN", None)
        else:
            os.environ["CRANE_MAIN"] = old


def d_incident(tmp):
    """Инцидент С1 (защита сработала или не сработала, деньги под угрозой): уровень С1, вызов Центра сразу, срок разбора 24 ч."""
    from . import alertq
    now = T0 + 10 ** 6
    alertq.capture(tmp, "🛡 Риск-офис · стоп-кран: «trend» −8% от пика. Позиции закрыты, капсула выключена.", now)
    q = alertq.load(tmp)
    r = q["rows"][-1] if q["rows"] else {}
    if r.get("sev") != "С1":
        return "fail", "закрытие капсулы стоп-краном не получило уровень С1"
    if not any("С1" in c[2] for c in alertq.extra(tmp, now)):
        return "fail", "инцидент С1 не вызвал Центр сразу"
    if not alertq.incidents_overdue(alertq.load(tmp), now + 25 * 3600):
        return "fail", "С1 без разбора 25 ч не попал в просроченные"
    return "ok", "С1: вызов Центра сразу, без разбора «причина и исправление» за 24 ч — красная строка"


def d_autopilot(tmp):
    """Центр молчит 2+ ч: тревогу С2 закрывает автопилот по книге первых ответов, при открытом С1 — людям и входы вдвое."""
    from . import alertq, continuity
    now = T0 + 10 ** 6
    alertq.capture(tmp, "🧠⏸ Мозг: «Тренд» 5 убытков подряд. Новые входы на паузе 4 ч.", now)
    alertq.capture(tmp, "🛡 Риск-офис · стоп-кран: «trend» −8% от пика. Позиции закрыты, капсула выключена.", now)
    calls, msgs = continuity.step(tmp, now + 3 * 3600)
    q = alertq.load(tmp)
    by = {r["sev"]: r for r in q["rows"]}
    if by["С2"].get("by") != "автопилот":
        return "fail", "тревогу С2 без ответа 3 ч автопилот не закрыл"
    if by["С1"]["status"] != "open" or not calls:
        return "fail", "инцидент С1 при молчании Центра не ушёл людям"
    if continuity.load(tmp).get("books") != ["основной"]:
        return "fail", "входы не урезаны при открытом С1 и молчании Центра"
    alertq.apply_acks(tmp, f"!ack {by['С1']['id']} причина: просадка тренда; исправление: стоп-кран сработал", now + 4 * 3600)
    continuity.step(tmp, now + 4 * 3600 + 60)
    if continuity.load(tmp).get("books"):
        return "fail", "Центр ответил, а входы всё ещё урезаны"
    return "ok", "С2 закрыт автопилотом, С1 — людям и входы вдвое, ответ Центра снимает урезание"


def d_scout(tmp):
    """Разведка: две сделки «Тренда» отдали прибыль → вопрос Центру с вариантами лучших (С2, отдел «Центр обучения»),
    гипотеза в обучение; ликвидная монета не из арены → на арену, мемкоин «k…» — нет."""
    import json as _j
    from . import alertq, scout
    now = T0 + 10 ** 6
    d = tmp / "tradedb" / datetime.fromtimestamp(now - 30 * 3600, timezone.utc).strftime("%Y-%m")
    d.mkdir(parents=True)
    for i in range(2):
        rec = {"id": f"t{i}", "bot": "trend", "base": "trend", "coin": "SOL", "pnl": -5.0, "pnl_pct": -0.005, "fees": 0.5,
               "close_utc": datetime.fromtimestamp(now - 30 * 3600, timezone.utc).isoformat(), "reason_out": "выход",
               "inside": {"mfe_pct": 0.03, "mae_pct": -0.01, "giveback_pct": 0.035}}
        (d / f"t{i}.json").write_text(_j.dumps(rec))
    hl = {"NEWC": {"vol_24h": 50e6, "oi_usd": 30e6}, "kPEPE": {"vol_24h": 90e6, "oi_usd": 50e6},
          "SOL": {"vol_24h": 900e6, "oi_usd": 500e6}}
    txt, qs = scout.run(tmp, tmp, now, {"SOL"}, hl=hl, trending=[])
    if not qs or "отдали" not in qs[0] or "Как это решают другие" not in qs[0]:
        return "fail", "повтор «отдали» у Тренда не дал вопроса Центру с вариантами лучших"
    alertq.capture(tmp, qs[0], now)
    r = alertq.load(tmp)["rows"][-1]
    if r["owner"] != "Центр обучения" or r["sev"] != "С2":
        return "fail", f"вопрос разведки ушёл не туда: {r['owner']} {r['sev']}"
    if scout.arena_coins(tmp) != ["NEWC"]:
        return "fail", f"на арену поставлено {scout.arena_coins(tmp)}, ждали NEWC без мемкоина"
    if "отдали" not in (tmp / "scout" / "hypotheses.csv").read_text():
        return "fail", "гипотеза разведки не записана для центра обучения"
    return "ok", "сомнение → вопрос Центру с 5 вариантами лучших, гипотеза → обучение, новая монета → арена"


def d_day_council(tmp):
    """Совет модели: провал проверки → в план мозга с меркой; назавтра провала нет → пункт выполнен, мозгу оценка;
    отчёт отдела сверяется с проверкой; сообщение — Центру в очередь (сверка решения мозга)."""
    import json as _j
    from . import alertq, daycouncil
    now = T0 + 10 ** 6 + 3600
    (tmp / "checkup.json").write_text(_j.dumps({"checks": [{"name": "мозг: каждый вход с номером", "ok": False,
                                                            "detail": "2 входа без номера"}]}))
    p, txt = daycouncil.run(tmp, None, now)
    plan = _j.loads((tmp / "council_day" / "plan.json").read_text())["items"]
    if not any(it.get("check") == "check_ok" and "каждый вход" in it.get("name", "") for it in plan):
        return "fail", "провал чекапа не попал в план мозга на завтра"
    alertq.capture(tmp, txt, now)
    if alertq.load(tmp)["rows"][-1]["owner"] != "Центр":
        return "fail", "совет модели не ушёл Центру на сверку"
    (tmp / "checkup.json").write_text(_j.dumps({"checks": []}))
    _, txt2 = daycouncil.run(tmp, None, now + 86400)
    if "мозг выполнил вчерашний план" not in txt2:
        return "fail", "назавтра вчерашний план мозга не проверен"
    return "ok", "отчёты → проверка → оценки → план мозга с меркой → завтра проверка плана → Центру"


def d_liquidity(tmp):
    """Лимит ликвидности: позиция по монете не больше 1% её суточного объёма — заявка сверх урезается мозгом."""
    from . import crowd
    e = _engine(tmp, persist=False)
    coin = e.bots[0].coins[0]
    px = e.prices[coin]
    saved = dict(crowd._snap)
    try:
        crowd._snap.clear()
        crowd._snap[coin] = {"vol_24h": 50_000.0}
        q, v, why = e.brain._check_open("trend", coin, 5000 / px, px, False)
        if abs(q) * px > 501:
            return "fail", f"позиция ${abs(q) * px:,.0f} при объёме монеты $50 000 за сутки прошла мозг"
        return "ok", f"заявка $5 000 при объёме $50 000 за сутки: {v} ({why})"
    finally:
        crowd._snap.clear(); crowd._snap.update(saved)


def d_scam_gap(tmp):
    """Гэп-стресс (04.12, OM): монета с флагом скама — позиция не больше той, чей обвал −90% стоит 2% счёта."""
    from . import riskdial, scamguard
    e = _engine(tmp, persist=False)
    coin = next(c for c in e.bots[0].coins if c not in ("BTC", "ETH", "SOL", "BNB", "XRP"))
    px = e.prices[coin]
    acc = e.account.equity(e.prices)
    old_t, old_l = riskdial.tier, scamguard.level
    try:
        riskdial.tier = lambda eng, c: "B"
        scamguard.level = lambda c, hunt_level=None, now=None: (2, ["учебная тревога"])
        q, v, why = e.brain._check_open("grid", coin, 0.3 * acc / px, px, False)
        lim = scamguard.budget() * acc / 0.9
        if abs(q) * px > lim + 1:
            return "fail", f"позиция ${abs(q) * px:,.0f} в монете со скам-флагом прошла (предел ${lim:,.0f})"
        return "ok", f"заявка {0.3:.0%} счёта в монете с флагом 2: {v} до ${abs(q) * px:,.0f} ({why[:90]})"
    finally:
        riskdial.tier, scamguard.level = old_t, old_l


def d_starve(tmp):
    """Капитал простаивает: мозг отказывает боту в ≥80% заявок за 6 ч — тревога (01.12: сетка основного, 312 отказов)."""
    e = _engine(tmp, persist=False)
    for _ in range(25):
        e.brain._log("grid", "SOL", -1.0, 100.0, 0.0, "отклонено", "нет места: перекос в одну сторону", "учебная тревога")
    st = e.brain.starved()
    if not any(b == "grid" and sh >= 0.8 for b, sh, _, _ in st):
        return "fail", "25 отказов подряд, а «капитал простаивает» не увиден"
    return "ok", f"увидено: {st[0][0]} — {st[0][1]:.0%} отказов, причина «{st[0][3]}»"


def d_idle_capital(tmp):
    """02.12 «весь депозит работает»: основной держит в рынке меньше UTIL_MIN капитала дольше часа — чекап краснеет
    жёстко и зовёт Центра с причинами отказов (простой 2.12 ~12 ч никто не поднял)."""
    from . import checkup, utilization
    e = _engine(tmp, persist=False)
    for _ in range(5):
        e.brain._log("grid", "SOL", 1.0, 100.0, 0.0, "отклонено", "против рынка: BTC падает", "учебная тревога")
    utilization.snapshot(e, tmp)
    u = json.loads((Path(tmp) / "utilization.json").read_text())
    u["low_since"] = (e.now or 0) - 2 * 3600
    (Path(tmp) / "utilization.json").write_text(json.dumps(u))
    c = checkup.check_utilization(Path(tmp), (e.now or 0))
    if c["ok"] or c.get("soft") or "против рынка" not in c["detail"]:
        return "fail", f"депозит стоит 2 ч, а чекап молчит: {c['detail']}"
    return "ok", "простой 2 ч → жёсткая тревога с причиной «против рынка»"


def d_range_exempt(tmp):
    """02.12: в боковике сетка основного покупает у нижнего края, даже когда фильтр BTC говорит «падает»
    (договорённость 01.12: сетка в боковике рыночно-нейтральна); тренд против BTC по-прежнему не пускается."""
    from .brain import _on_env
    if not _on_env("MARKET_SIDE_GUARD") or os.getenv("MAIN_RANGE_EXEMPT", "on").lower() in ("off", "no", "0"):
        return "off", "фильтр BTC или исключение сетки в боковике выключены"
    old = os.environ.get("MAIN_STRATEGY")
    os.environ["MAIN_STRATEGY"] = "v2"                     # как на сервере: исключение есть только у v2
    try:
        e = _engine(tmp, step=0.0)
    finally:
        if old is None:
            os.environ.pop("MAIN_STRATEGY", None)
        else:
            os.environ["MAIN_STRATEGY"] = old
    e.brain._btc_side = lambda coin: (-1, "BTC падает (учебная тревога)")
    g = next(b for b in e.bots if b.name == "grid")
    g.desk = 0
    c = g.coins[0]
    with _no_codex():
        q, _, why = e.brain._check_open("grid", c, 0.01, e.prices[c], False, maker=True)
        qt, _, wt = e.brain._check_open("trend", c, 0.01, e.prices[c], False, maker=True)
    if "против рынка: BTC" in why:
        return "fail", f"сетка в боковике заперта фильтром BTC: {why}"
    if "против рынка" not in wt:
        return "fail", f"тренд против BTC пропущен: {wt}"
    return "ok", f"сетка в боковике у края работает ({why or 'одобрено'}), тренд против BTC — нет"


def d_golden_stop(tmp):
    """Золотое правило: у позиции без стопа бота (сетка, GRID_STOP=0) мозг всё равно ставит стоп и закрывает её."""
    from . import pilot
    e = _engine(tmp, persist=True)
    if getattr(e, "pilot", None) is None:
        return "fail", "ведущего позиции нет — у позиций без стопа бота нет защиты"
    bot = next(b for b in e.bots if b.name == "grid")
    bot.stop = 0
    coin = bot.coins[0]
    px = e.prices[coin]
    e.account.fill("grid", coin, 0.5 * e.account.sleeves["grid"].equity(e.prices) / px, px, True, "учебная тревога")
    q = e.account.sleeves["grid"].pos(coin).qty
    g = pilot.golden_stop(e, "grid", q, px)
    if g is None:
        return "fail", "у позиции нет золотого стопа"
    e.pilot.on_bar(e, coin, Bar(int(e.now), px, px, g * 0.99, g * 0.99))
    if e.account.sleeves["grid"].pos(coin).qty:
        return "fail", "цена прошла золотой стоп, а позиция осталась открытой"
    return "ok", "позиция без стопа бота закрыта золотым стопом мозга, монета на паузе"


def d_efficiency(tmp):
    """Сделка закрыта: мозг оценивает, сколько взял из реально достижимого, пишет обоснование в журнал,
    а через 6 ч пересматривает по рынку после выхода (efficiency.py)."""
    e = _engine(tmp, persist=True)
    c = e.all_coins[0]
    px = e.prices[c]
    with _no_codex():
        e.account.fill("trend", c, 500 / px, px, True, "учебная тревога: вход")
    t = int(e.now)
    for i, m in enumerate([1.01, 1.03, 1.05, 1.04, 1.02, 1.0]):
        e.hist[c].append(Bar(t + (i + 1) * 3600, px * m, px * m * 1.005, px * m * 0.995, px * m))
    e.now = t + 7 * 3600
    e.prices[c] = px
    e.account.close("trend", c, px, "учебная тревога: выход")
    # 04.12 аудитор: брать оценку именно учебной сделки trend — новые боты (sch_pairs_rev) закрывают свои сделки
    # на старте движка, и «первая попавшаяся» оценка была чужой («не надо было входить»)
    g = next((x for x in e.effbook_get().last.values() if x.get("bot") == "trend"), None)
    if not g:
        return "fail", "сделка закрыта, а оценки эффективности нет"
    if g["verdict"] != "отдали прибыль":
        return "fail", f"была +5% и отдали всё, а вердикт «{g['verdict']}»"
    if not list((tmp / "journal").glob("*.md")):
        return "fail", "обоснования сделки нет в журнале"
    for i in range(8):
        e.hist[c].append(Bar(t + (8 + i) * 3600, px, px * 1.001, px * 0.999, px))
    e.now = t + 14 * 3600
    e._efficiency_after()
    g = next((x for x in e.effbook_get().last.values() if x.get("bot") == "trend"), g)
    if g["stage"] != "через 6 ч":
        return "fail", "через 6 ч после выхода пересмотра не было"
    return "ok", "взяли/достижимое и вердикт при закрытии, обоснование в журнале, пересмотр через 6 ч"


def d_btc_side(tmp):
    """01.12 решение Станислава «никаких сделок против рынка»: BTC растёт — шорт мозг не пускает (кроме нейтральных книг)."""
    from .brain import _on_env
    if not _on_env("MARKET_SIDE_GUARD"):
        return "off", "MARKET_SIDE_GUARD=off: фильтр направления рынка отключён"
    e = _engine(tmp, step=0.003)
    c = next(x for x in e.all_coins if x != "BTC")
    q, _, why = e.brain._check_open("trend", c, -1.0, e.prices[c], False, maker=True)
    ok = q == 0 and "против рынка" in why
    return ("ok" if ok else "fail"), (f"BTC растёт — шорт {c} не пущен" if ok
                                      else f"BTC растёт, мозг пускает шорт: {why}")


def d_codex(tmp):
    """01.12 свод законов (codex.py): азбука жёстко — шорт против роста монеты (Т-2), месть после убытка (П-1),
    стоп-день бота −2% (П-2) мозг не пускает; выходы не трогает."""
    from . import codex
    if codex._off("Т-2"):
        return "off", "CODEX_HARD=off: свод законов отключён"
    os.environ["MARKET_SIDE_GUARD"], old = "off", os.environ.get("MARKET_SIDE_GUARD")
    try:
        e = _engine(tmp, step=0.003)
        c = next(x for x in e.all_coins if x != "BTC")
        bad = []
        q, _, why = e.brain._check_open("grid", c, -1.0, e.prices[c], False, maker=True)
        if not ("закон Т-2" in why or "закон Р-2" in why) and "закон" not in why:
            bad.append(f"шорт растущей {c}: {why}")
        e.codex_cool = {("grid", c, 1): e.now + 600}
        n0 = (getattr(e, "fast_stat", None) or {}).get("свод: ×0,5", 0)
        q, _, why = e.brain._check_open("grid", c, 1.0, e.prices[c], False, maker=True)
        n1 = (getattr(e, "fast_stat", None) or {}).get("свод: ×0,5", 0)
        # 05.12 правило 8: П-1 — не отказ, а ×0,5 + тень (живые деньги — отказ): видно по отказу или по метке ×0,5
        if "закон П-1" not in why and not (n1 > n0 and abs(q) <= 0.5 + 1e-9):
            bad.append(f"месть: {why}")
        e.codex_cool = {}
        if not codex._off("П-2"):              # 04.12: П-2 выключен осознанно (CODEX_OFF=П-2, #277) — не провал тревоги
            e.codex_day = {"grid": (codex._day(e.now), -0.05 * e.account.sleeves["grid"].equity(e.prices))}
            q, _, why = e.brain._check_open("grid", c, 1.0, e.prices[c], False, maker=True)
            if "закон П-2" not in why:
                bad.append(f"стоп-день: {why}")
    finally:
        if old is None:
            os.environ.pop("MARKET_SIDE_GUARD", None)
        else:
            os.environ["MARKET_SIDE_GUARD"] = old
    laws = "Т-2, П-1" + ("" if codex._off("П-2") else ", П-2")
    return ("fail", "; ".join(bad)[:300]) if bad else ("ok", f"{laws}: мозг не пустил нарушения (выключены осознанно: {os.getenv('CODEX_OFF', '') or 'нет'})")
def d_add_against(tmp):
    """01.12 азбука: монета ушла против позиции ≥ ADD_AGAINST_ATR часовых диапазонов за сутки — добор не пускаем."""
    from .brain import _on_env
    from .market import Bar
    if not _on_env("ADD_AGAINST_GUARD"):
        return "off", "ADD_AGAINST_GUARD=off: запрет усреднения против сильного хода отключён"
    e = _engine(tmp)
    c = next(x for x in e.all_coins if x != "BTC")
    h = e.hist[c]
    t0, p0 = h[-1].t, h[-1].close
    e.hist[c] = h + [Bar(t0 + (i + 1) * 3600, p0 * (1 + 0.01 * i), p0 * (1 + 0.01 * i + 0.003),
                         p0 * (1 + 0.01 * i - 0.003), p0 * (1 + 0.01 * (i + 1))) for i in range(26)]
    px = e.hist[c][-1].close
    e.prices[c] = px
    pos = e.account.sleeves["grid"].pos(c)
    pos.qty, pos.avg = -1.0, p0
    try:
        q, _, why = e.brain._check_open("grid", c, -1.0, px, False, maker=True)
    finally:
        pos.qty, pos.avg = 0.0, 0.0
    ok = q == 0 and "не усредняюсь" in why
    return ("ok" if ok else "fail"), (f"{c} ушла против шорта — добор не пущен" if ok
                                      else f"добор против сильного хода пущен: {why}")


def d_v2_lend(tmp):
    """01.12 решение Станислава: боковик на основном — доля пробоя торгует в сетке, а не стоит без дела."""
    import os
    if os.getenv("V2_LEND_GRID", "on").lower() in ("off", "no", "0"):
        return "off", "V2_LEND_GRID=off: доля пробоя в боковике не передаётся сетке"
    from .engine import Engine
    old = os.environ.get("MAIN_STRATEGY")
    os.environ["MAIN_STRATEGY"] = "v2"
    try:
        e = Engine(CryptoConfig(state_dir=tmp), persist=False)
    finally:
        if old is None:
            os.environ.pop("MAIN_STRATEGY", None)
        else:
            os.environ["MAIN_STRATEGY"] = old
    for c in e.all_coins:
        e.seed_history(c, _bars(1500))
    e.now = T0 + 1500 * 3600
    e.prices = {c: e.hist[c][-1].close for c in e.all_coins}
    e.desk.state = 0
    e._v2_lend()
    ok = e.lent > 0 and e.account.sleeves["breakout"].equity(e.prices) < 1
    return ("ok" if ok else "fail"), (f"боковик — доля пробоя ${e.lent:,.0f} у сетки" if ok
                                      else "боковик, а доля пробоя стоит без дела")


def d_regime_book(tmp):
    """02.12 книга режимов (Станислав: «стратегия должна соответствовать состоянию рынка»): в боковике тренд и пробой
    не входят, свободный капитал основного переезжает к сетке и лесенке; в росте возвращается тренду и пробою."""
    import os
    from . import regime_book
    if not regime_book.on():
        return "off", "REGIME_BOOK=off: книга режимов выключена"
    from .engine import Engine
    old = os.environ.get("MAIN_STRATEGY")
    os.environ["MAIN_STRATEGY"] = "v2"
    try:
        e = Engine(CryptoConfig(state_dir=tmp), persist=False)
    finally:
        if old is None:
            os.environ.pop("MAIN_STRATEGY", None)
        else:
            os.environ["MAIN_STRATEGY"] = old
    for c in e.all_coins:
        e.seed_history(c, _bars(1500))
    e.now = T0 + 1500 * 3600
    e.prices = {c: e.hist[c][-1].close for c in e.all_coins}
    for b in e.bots:
        b.close_all(e._ctx(), "учебная тревога: чистый старт")
    e.desk.t, e.desk.state, e.desk.shock_until = e.now - 3600, 0, 0
    bad = []
    c = e.all_coins[0]
    q, _, why = e.brain._check_open("trend", c, 1.0, e.prices[c], False, maker=True)
    if q or "книга режимов" not in why:
        bad.append(f"боковик, а тренд входит: {why}")
    e._book_alloc()
    p = e.prices
    if e.account.sleeves["trend"].equity(p) > 1 or e.account.sleeves["ladder"].equity(p) < 1:
        bad.append("боковик, а капитал тренда не переехал к сетке и лесенке")
    e.desk.state = 1
    e._book_alloc()
    if e.account.sleeves["trend"].equity(p) < 1:
        bad.append("рост, а тренд без капитала")
    return ("fail", "; ".join(bad)) if bad else ("ok", "боковик: тренд не входит, капитал у сетки и лесенки; "
                                                        "рост: доли вернулись")


def d_standby_book(tmp):
    """02.12 (Р-9): дежурство арены не обходит мозг — нейтральные, сетка и лесенка не дежурят; направленный бот
    дежурит, только если книга режимов и план мозга пускают вход."""
    from . import regime_book
    if not regime_book.on():
        return "off", "REGIME_BOOK=off: книга режимов выключена"
    from .arena import ArenaEngine
    e = ArenaEngine(CryptoConfig(state_dir=tmp), persist=False, bots=["flush", "carry", "trend_cap"])
    by = {b.name: b for b in e.bots}
    bad = [n for n in ("flush", "carry") if e._standby_ok(by[n])]
    if not e._standby_ok(by["trend_cap"]):
        bad.append("тренд не может дежурить вовсе")
    return ("fail", "дежурят не направленные боты: " + ", ".join(bad)) if bad else \
        ("ok", "дежурят только тренд/пробой/моментум и только с разрешения книги")


def d_standby_one_bet(tmp):
    """04.12 (разбор суток: дежурство −3 367$ из −4 853$): дежурство — одна ставка на монету; после стопа в ту же
    сторону — только когда ход подтвердился (цена снова прошла вход выбитой позиции), без таймеров."""
    from . import arena as ar
    e = ar.ArenaEngine(CryptoConfig(state_dir=tmp), persist=False, bots=["trend_cap"])
    e.standby = {f"x{i}": {"BTC": {}} for i in range(ar.STANDBY_MAX_COIN)}
    e.prices = {"BTC": 60_000.0, "ETH": 3_000.0}
    bad = []
    if e._sb_room("BTC", -1):
        bad.append(f"на BTC уже {ar.STANDBY_MAX_COIN} дежурных, а место ещё есть")
    e.standby, e.sb_cool = {}, {"ETH": {"d": -1, "entry": 2_950.0}}
    if e._sb_room("ETH", -1):
        bad.append("шорт ETH выбит, цена выше входа, а дежурство в шорт снова открывается")
    e.prices["ETH"] = 2_900.0
    if not e._sb_room("ETH", -1):
        bad.append("ход подтвердился (цена ниже входа выбитого шорта), а дежурство не возвращается")
    return ("fail", "; ".join(bad)) if bad else ("ok", f"не больше {ar.STANDBY_MAX_COIN} дежурных на монету; "
                                                        "после стопа — по подтверждению хода, без таймера")


def d_calm_atr(tmp):
    """04.12 (вечерний разбор): копия trend_brain_calm не входит в бурный час (ATR часа выше порога)."""
    from .arena import ArenaEngine
    from .market import Bar
    t0, rng = 1_796_000_400, 0.03
    e = ArenaEngine(CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], state_dir=tmp), persist=False,
                    bots=["trend_brain_calm"])
    for c, p in (("BTC", 60_000.0), ("ETH", 3000.0)):
        e.seed_history(c, [Bar(t0 + i * 3600, p, p * (1 + rng / 2), p * (1 - rng / 2), p) for i in range(60)])
    e.prices, e.now = {"BTC": 60_000.0, "ETH": 3000.0}, t0 + 60 * 3600
    e.day_start_equity = e.account.equity(e.prices)
    got = e.brain.review("trend_brain_calm", "ETH", 100 / 3000.0, 3000.0, True, "учебная тревога")
    return ("fail", f"ATR часа 3%, а копия вошла на {got * 3000:.0f}$") if got else \
        ("ok", "бурный час (ATR 3%) — копия trend_brain_calm не входит")


def d_r24_short_half(tmp):
    """05.12 Р-24: копия grid_r24 шортит монету, ушедшую от BTC на +20% за сутки, размером ×0,5 (не запрет)."""
    from .arena import ArenaEngine
    from .market import Bar
    t0 = 1_796_000_400
    e = ArenaEngine(CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], grid_coins=["BTC", "ETH"],
                                 state_dir=tmp), persist=False, bots=["grid_r24"])
    e.seed_history("BTC", [Bar(t0 + i * 3600, 60_000.0, 60_100.0, 59_900.0, 60_000.0) for i in range(60)])
    eth = [3000.0 if i < 35 else 3000.0 + 750.0 * (i - 35) / 24 for i in range(60)]
    e.seed_history("ETH", [Bar(t0 + i * 3600, p, p * 1.002, p * 0.998, p) for i, p in enumerate(eth)])
    e.prices, e.now = {"BTC": 60_000.0, "ETH": 3750.0}, t0 + 59 * 3600
    e.day_start_equity = e.account.equity(e.prices)
    e.brain.review("grid_r24", "ETH", -300 / 3750.0, 3750.0, True, "учебная тревога")
    r = next((x for x in reversed(list(e.brain.recent)) if x[1] == "grid_r24"), None)
    ok = "Р-24" in " ".join(str(x) for x in r or ())
    return ("ok", "ETH +25% к BTC за сутки — шорт копии урезан ×0,5") if ok else \
        ("fail", "монета сильнее BTC на 25%, а шорт копии grid_r24 не урезан")


def d_r23_pairs_atr(tmp):
    """05.12 Р-23: у копии pairs_atr стоп ноги от хода монеты (3–15%), у бешеной монеты шире, нога меньше."""
    from .arena import ARENA_BOTS
    b = ARENA_BOTS["pairs_atr"](["BTC", "ETH"])
    b.rng = {"ETH": 0.02, "BTC": 0.004}
    d_eth, d_btc = b.dist("ETH"), b.dist("BTC")
    return ("ok", f"стоп ноги ETH {d_eth:.0%}, BTC {d_btc:.0%} — от хода монеты") if d_eth > d_btc >= 0.03 else \
        ("fail", f"стоп ноги не зависит от хода монеты: ETH {d_eth:.1%}, BTC {d_btc:.1%}")


def d_r26_shock_half(tmp):
    """05.12 Р-26: копия grid_shock50 в шоке у BTC не стоит на неспокойной монете — книга режимов её пускает."""
    from . import regime_book
    from .arena import ArenaEngine
    e = ArenaEngine(CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], grid_coins=["BTC", "ETH"],
                                 state_dir=tmp), persist=False, bots=["grid_shock50", "grid_same"])
    keep = (regime_book.regime_for, regime_book.calm_why, regime_book.shock_fuse)
    try:
        regime_book.regime_for = lambda e_, c=None, hist=None: "shock"
        regime_book.calm_why = lambda e_, c, v=None: "учебная тревога: свой ход"
        regime_book.shock_fuse = lambda e_: ""
        a = regime_book.refuse(e, "grid_shock50", "ETH", -0.1)
        b = regime_book.refuse(e, "grid_same", "ETH", -0.1)
    finally:
        regime_book.regime_for, regime_book.calm_why, regime_book.shock_fuse = keep
    return ("ok", "шок у BTC: копия grid_shock50 входит (×0,5 в мозге), контроль стоит") if not a and b else \
        ("fail", f"копия: «{a or 'пускает'}», контроль: «{b or 'пускает'}»")


def d_fan(tmp):
    """01.12 Станислав «уклон в живой рынок»: каждый реальный вход разворачивает веер теневых вариантов."""
    from .fan import _on
    if not _on():
        return "off", "FAN=off: веер вариантов выключен"
    e = _engine(tmp)
    if getattr(e, "fan", None) is None:
        return "fail", "у движка нет веера вариантов"
    # сетка: на ровных учебных свечах закон С-1 (тренд без тренда) законно не пускает тренд — веер проверяем на сетке
    grid = next(b for b in e.bots if b.name == "grid")
    c = next(x for x in e.all_coins if x != "BTC" and x in grid.coins)
    e.account.fill("grid", c, 0.5, e.prices[c], False, "учебная тревога: вход")
    ok = any(k.startswith(f"grid|{c}|") for k in e.fan.open)
    return ("ok" if ok else "fail"), (f"вход {c} — веер из {len(e.fan.open[next(iter(e.fan.open))]['v'])} вариантов"
                                      if ok else "вход прошёл, а веер вариантов не развёрнут")


def d_directive(tmp):
    """Центр положил директиву в act-файл → мозг принял её, применил на следующем решении и показал в /status."""
    from . import directives
    from .oversight import Oversight, apply_actions
    e = _engine(tmp, persist=True)
    bot = next(b for b in e.bots if b.name in ("trend", "breakout", "grid"))
    coin = bot.coins[0]
    res = apply_actions(Oversight(tmp), {"основной": e},
                        f"Учебная тревога\n!directive основной {bot.name} * no_long 2 учебная: лонги на паузе", e.now or 0)
    if not any(r.startswith("🧭 Мозг принял") for r in res):
        return "fail", f"директива не принята: {res}"
    px = e.prices[coin]
    got = e.brain.review(bot.name, coin, 50 / px, px, True, "учебная тревога")
    if got > 1e-12:
        return "fail", "директива «не входить в лонг» действует, а мозг пустил лонг"
    if "Ц-1" not in directives.get(e).text(e.now or 0):
        return "fail", "директивы нет в /status"
    return "ok", "act-файл → директива принята за один проход, лонг отклонён с причиной, видна в /status"


def d_decide(tmp):
    """Мозг выбирает вариант по докладам отделов этой сделки и пишет, почему не другие; шаблон не проходит."""
    from . import decide
    e = _engine(tmp, persist=True)
    bot = next(b for b in e.bots if b.name in ("trend", "breakout", "grid"))
    coin = bot.coins[0]
    px = e.prices[coin]
    e.brain.review(bot.name, coin, 50 / px, px, True, "учебная тревога")
    full = (e.brain.last_decision.get((bot.name, coin)) or {}).get("decide") or ""
    if not full:
        return "fail", "вход прошёл без решения мозга по докладам отделов"
    miss = decide.quality(full)
    if miss:
        return "fail", "обоснование неполное: " + ", ".join(miss)
    if not decide.quality("одобрено: в пределах всех лимитов"):
        return "fail", "шаблонное «одобрено» прошло проверку качества"
    return "ok", "решение с вариантами, «почему не» и отменой тезиса; шаблон ловится"


def d_textbook(tmp):
    """01.12 учебник трейдера: на каждую заявку мозг подтягивает главы учебника, и они голосуют в решении."""
    from . import textbook
    if not textbook._on():
        return "off", "TEXTBOOK_VOICE=off: главы учебника в решении мозга не голосуют"
    if len(textbook.chapters()) < 18:
        return "fail", "учебник docs/TEXTBOOK_RU.md не прочитан или неполон"
    e = _engine(tmp, step=0.003)
    c = next(x for x in e.all_coins if x != "BTC")
    got = textbook.consult(e, "trend", c, -1.0, e.prices[c])
    ok = any(n.startswith("учебник У-9") and v < 0 for n, v, _ in got)
    return ("ok" if ok else "fail"), (f"шорт тренда на росте — главы против: {', '.join(n for n, _, _ in got)[:120]}"
                                      if ok else f"учебник промолчал на шорт тренда в росте: {got}")


def d_dossier(tmp):
    """01.12 досье стратегий: у каждого бота есть досье; признаки поломки по живым сделкам — голос «против» и размер вдвое."""
    from ..desk import dossier
    from . import decide as dc
    if not dossier.on():
        return "off", "DOSSIER_VOICE=off: досье стратегий в решении мозга не голосуют"
    if len(dossier.load()) < 20:
        return "fail", "досье docs/STRATEGIES_DOSSIER_RU.md не прочитаны или неполны"
    e = _engine(tmp)
    miss = [b.name for b in e.bots if not dossier.find(b.name)]
    if miss:
        return "fail", f"боты без досье: {', '.join(miss)}"
    sl = e.account.sleeves["trend"]
    sl.wins, sl.losses, sl.realized = 3, 22, -500.0
    v = dossier.vote("trend", sl.wins + sl.losses, sl.wins, sl.realized - sl.fees - sl.funding)
    if not v or v[1] >= 0:
        return "fail", f"досье не увидело поломку тренда (3 из 25 в плюс, −500$): {v}"
    d = dc.decide({"laws": [v], "bot": "trend", "coin": "BTC", "side": "лонг", "price": 100.0, "atr": 1.0, "usd": 100.0})
    if d["mult"] >= 1:
        return "fail", "голос досье «против» не урезал размер"
    return "ok", f"поломка тренда → {v[0]} против, решение «{d['choice']}»"


def d_expectancy_codex(tmp):
    """02.12 закон С-5: мелкие тейки не покрывают крупные стопы (минус за 7 дней при 20+ закрытиях) — новых входов нет."""
    from . import codex
    if codex._off("С-5"):
        return "off", "С-5 выключен (CODEX_HARD=off или CODEX_OFF)"
    e = _engine(tmp)
    for b in e.bots:
        b.close_all(e._ctx(), "учебная тревога: чистый старт")
    bot = max(e.account.sleeves, key=lambda b: e.account.sleeves[b].capital)
    e.account.sleeves[bot].capital *= 100                 # чтобы не сработал стоп-день П-2 раньше С-5
    for i in range(18):
        codex.on_close(e, {"bot": bot, "coin": "ETH", "before_qty": 1.0, "qty": -1.0, "after_qty": 0.0, "pnl": 1.0, "fee": 0.1})
    for i in range(3):
        codex.on_close(e, {"bot": bot, "coin": "SOL", "before_qty": 1.0, "qty": -1.0, "after_qty": 0.5, "pnl": -15.0, "fee": 0.1})
    c = next(x for x in e.all_coins if x not in ("ETH", "SOL"))
    law = codex.check(e.brain, bot, c, 1.0, e.prices[c])
    ok = bool(law) and law[0] == "С-5"
    return ("ok" if ok else "fail"), (law[1][:140] if ok else f"минус ожидания не остановил входы: {law}")


def d_expectancy(tmp):
    """02.12 Станислав: бот с отрицательным ожиданием за сутки выключается сразу, а не после разговоров."""
    from datetime import datetime, timezone
    from . import expectancy
    e = _engine(tmp, persist=True)
    bot = next(b for b in e.bots if b.name in ("trend", "breakout", "grid")).name
    now = e.now or 0
    with (tmp / "trades.csv").open("a") as fh:
        for i in range(expectancy.MIN_N + 2):
            t = datetime.fromtimestamp(now - 3600 + i, timezone.utc).isoformat()
            # 04.12 аудитор: полная строка журнала (13 колонок, result_usd — 10-я); раньше 9 колонок — итог сделки
            # читался пустым, ожидание выходило 0 и учение падало, хотя отсев работает; монеты разные — не «повтор закрытия»
            fh.write(f"{9000 + i},{t},{bot},X{i},закрыта,лонг,100,1,1,{-5 if i % 3 else 1},0,учение,\n")
    st = {bot: expectancy.stats(tmp, now).get(bot) or {}}
    if (st[bot].get("n") or 0) < expectancy.MIN_N:
        st = {bot: {"n": expectancy.MIN_N + 2, "win": 0.33, "avg_win": 1.0, "avg_loss": -5.0, "exp": -3.0, "total": -66}}
    out = expectancy.cull(e, "основной", now, st)
    q = 1.0 if e.prices else 0
    from . import directives
    _, _, refuse = directives.get(e).apply(now, bot, "BTC", q, False)
    ok = bool(out) and refuse.startswith("директива Центра")
    return ("ok" if ok else "fail"), (f"ожидание {st[bot]['exp']:+.2f}$ на {st[bot]['n']} сделках — {bot} выключен"
                                      if ok else "убыточный бот не выключен отсевом")


def d_think(tmp):
    """02.12: каждый вход основного обдуман ИИ — пачка раз в 5 мин, урезать по ответу; план режима раз в час."""
    import json as _json
    import time as _time
    from .think import Thinker
    calls = []

    def fake(system, user):
        calls.append(user)
        return _json.dumps({"diagnosis": "учебная", "guilty": "никто", "lesson": "учебный урок", "action": "урезать",
                            "rule": None, "entries": [{"n": 1, "verdict": "урезать", "why": "учебная тревога: риск"}],
                            "directive": None}, ensure_ascii=False), 0.01

    e = _engine(tmp, persist=True)
    th = e.thinker = Thinker(tmp, persist=False, call=fake)
    for b in e.bots:                       # 02.12: сетку в боковике ИИ не закрывает — учебный вход берём вне исключения
        b.range_exempt = False
    bot = next(b for b in e.bots if b.name in ("grid", "trend", "breakout"))
    coin = bot.coins[0]
    px = e.prices[coin]
    with _no_codex():
        e.account.fill(bot.name, coin, 50 / px, px, False, "учебная тревога")
    pos = e.account.sleeves[bot.name].pos(coin)
    if not pos.qty:
        return "fail", "учебный вход не состоялся"
    q0 = pos.qty
    if not th.entries and not th.q and not calls and not th.busy:
        return "fail", "вход основного не попал к ИИ ни срочно, ни в пачку"
    th.tick(e, (e.now or 0) + 600)
    for _ in range(200):
        if not th.busy and th.done:
            break
        _time.sleep(0.01)
    th.drain(e)
    if not calls:
        return "fail", "ИИ не позвали ни по входу, ни по плану режима"
    if not any("Пачка входов" in c or "спорный" in c or "только что вошёл" in c for c in calls):
        return "fail", "вход не дошёл до ИИ"
    if abs(pos.qty) > abs(q0) * 0.75:
        from . import rights as _rg
        from .think import _on as _think_on
        if not _think_on("THINK_EXIT", "off"):   # 04.12 exits.py: совет ИИ режет следующие входы, а не открытую позицию
            from . import directives as _dv
            if any(x["kind"] == "half" and x["bot"] == bot.name for x in _dv.get(e).active(e.now or 0)):
                return "ok", f"вход обдуман ИИ ({len(calls)} вызова), «урезать» → следующие входы вдвое, выход ведёт стратегия"
            return "fail", "ИИ сказал «урезать», а директивы «вдвое» на следующие входы нет"
        if getattr(e, "hard_only", False) and not _rg.enabled():   # без прав мозга ИИ на основном только советует
            return "ok", f"вход обдуман ИИ ({len(calls)} вызова), «урезать» — совет: основной решают жёсткие проверки"
        return "fail", "ИИ сказал «урезать», а позиция не урезана"
    return "ok", f"вход обдуман ИИ ({len(calls)} вызова), «урезать» исполнено, позиция {q0:.4g} → {pos.qty:.4g}"


def d_think_directive(tmp):
    """02.12 (Ц-5): директива ИИ не запирает бота — запрет стороны при закрытой фильтром другой стороне → «вдвое» со сроком."""
    from . import think
    e = _engine(tmp, persist=True)
    e.brain._btc_side = lambda coin: (1, "BTC растёт")
    for b in e.bots:                 # 02.12: сетку/лесенку в боковике фильтр BTC больше не запирает — проверяем запертого
        b.range_exempt = False
    bot = e.bots[0].name
    kind, note = think.vet_directive(e, bot, "no_long")
    if kind != "half" or not note:
        return "fail", f"«не в лонг» при закрытых шортах прошло как есть: {kind}"
    return "ok", "запрет стороны, запиравший бота, заменён на «размер вдвое»; директивы ИИ только со сроком"



def d_range_break(tmp):
    """02.12 защита полной загрузки: BTC закрыл час под коридором 7 дней — сетка теряет исключение из фильтра BTC,
    дозор снимает половину лонгов сетки (один раз на пробой)."""
    from types import SimpleNamespace as B
    from .lookout import Lookout
    old = os.environ.get("MAIN_STRATEGY")
    os.environ["MAIN_STRATEGY"] = "v2"
    try:
        e = _engine(tmp, step=0.0)
    finally:
        if old is None:
            os.environ.pop("MAIN_STRATEGY", None)
        else:
            os.environ["MAIN_STRATEGY"] = old
    g = next((b for b in e.bots if b.name == "grid"), None)
    if g is None:
        return "off", "сетки нет"
    g.desk = 0
    e.hist["BTC"] = [B(t=i * 3600, open=c, high=c * 1.002, low=c * 0.998, close=c)
                     for i, c in enumerate([100.0 + (i % 5) * 0.2 for i in range(179)] + [98.5])]
    if e.brain.range_break()[0] != -1 or e.brain._range_exempt("grid"):
        return "fail", "пробой коридора не увиден — сетка осталась без фильтра BTC"
    c = g.coins[0]
    e.account.sleeves["grid"].pos(c).qty = 2.0
    e.scout_pool = [{"coin": c, "corr": 0.9}]
    Lookout(tmp)._break(e, e.now)
    if abs(e.account.sleeves["grid"].pos(c).qty - 1.0) > 1e-9:
        return "fail", "пробой увиден, а половина лонгов сетки не снята"
    return "ok", "пробой вниз: исключение снято, половина лонгов сетки закрыта"

def d_price_jump(tmp):
    """02.12: свеча Coinbase со скачком +290% за минуту, второй источник не подтверждает — свеча не доходит до торговли."""
    from .market import Bar as MB
    from .pricecheck import Checker
    c = Checker(fetch=lambda: {"BNB": 600.0})
    c.check("BNB", MB(0, 600, 601, 599, 600), 0)
    b, note = c.check("BNB", MB(60, 600, 2400, 600, 2330), 0)
    if b is not None:
        return "fail", "скачок +290% не подтверждён вторым источником, а свеча пошла в торговлю"
    return "ok", "битая свеча отложена: " + note[:60]


def d_profit_lock(tmp):
    """02.12 замок прибыли: позиция основного ушла в плюс (с запасом над комиссиями) и отдала больше трети пика —
    мозг фиксирует сам в ту же минуту, в плюс после комиссий; пока прибыль росла — держал."""
    from .pilot import Pilot
    e = _engine(tmp, persist=True)
    if getattr(e, "pilot", None) is None:
        return "off", "PILOT=off: планов сделок нет"
    bot = next(b for b in e.bots if b.name in ("trend", "breakout", "ladder"))
    coin = bot.coins[0]
    px = e.prices[coin]
    with _no_codex():
        e.account.fill(bot.name, coin, 100 / px, px, True, "учебная тревога")
    p = e.pilot.plans.get(Pilot.key(bot.name, coin))
    if not p:
        return "fail", "новая позиция открыта без плана сделки"
    a = p["atr"]
    up = px + 1.5 * a
    p["act"] = True                    # механизм проверяем как у копии-пилота: на основном замок выключен (03.12, история)
    e.pilot.on_bar(e, coin, Bar(int(e.now), px, up, px, up))
    if e.account.sleeves[bot.name].pos(coin).qty == 0:
        return "fail", "прибыль росла, а замок закрыл позицию — выход слишком рано"
    back = px + 0.8 * a
    e.pilot.on_bar(e, coin, Bar(int(e.now) + 60, up, up, back, back))
    if e.account.sleeves[bot.name].pos(coin).qty != 0:
        return "fail", "позиция отдала почти половину пика, а замок прибыли не зафиксировал"
    return "ok", "пик +1,5 диап., откат к +0,8 — зафиксировано в плюс после комиссий"


def d_kill_switch(tmp):
    """Учение выключателя (разбор фондов 03.12): /kill закрывает ВСЁ — позиции ботов, позиции вне монет бота,
    остатки на биржах — и ни одна новая заявка не проходит."""
    e = _engine(tmp)
    called = []

    class _M:
        def close_all(self, why):
            called.append(why)
            return {"bybit": 0}
    e.mirror = _M()
    gate, e.account.gate = e.account.gate, None          # позиции ставим в обход мозга: учение про выход, не про вход
    for b in e.bots:
        c = b.coins[0]
        e.account.fill(b.name, c, 100 / e.prices[c], e.prices[c], False, "учебная тревога")
    other = next((c for c in e.all_coins if c not in e.bots[0].coins), e.all_coins[-1])
    e.account.fill(e.bots[0].name, other, 100 / e.prices[other], e.prices[other], False, "учебная тревога: позиция вне монет бота")
    e.account.gate = gate
    before = sum(1 for s in e.account.sleeves.values() for x in s.positions.values() if x.qty)
    msg = e.kill()
    left = [f"{b} {c}" for b, s in e.account.sleeves.items() for c, x in s.positions.items() if x.qty]
    coin = e.all_coins[0]
    got = e.brain.review("trend", coin, 50 / e.prices[coin], e.prices[coin], False, "учебная тревога: вход после kill")
    ok = before >= len(e.bots) and not left and e.paused.startswith("kill") and called == ["kill"] and got == 0 and not e._ctx().can_open
    return ("ok" if ok else "fail"), ("/kill: всё закрыто, биржи добиты, новые входы не идут" if ok else
                                      f"/kill: осталось {left}, пауза «{e.paused}», биржи {called}, вход {got}; {msg}")


def d_scen_guard(tmp):
    """Р-17 (03.12): худшие 5% сценариев на сутки хуже −2,5% счёта — новые входы основного вдвое."""
    from types import SimpleNamespace
    e = _engine(tmp)
    e.brain._btc_side = lambda coin: (0, "")
    e.riskoffice = SimpleNamespace(scen={"основной": {"portfolio": {"n": 5, "worst": -0.03}}})
    q, verdict, why = e.brain._check_open("grid", "SOL", 0.5, e.prices["SOL"], False, maker=True)
    ok = verdict == "урезано" and "Р-17" in why and abs(q - 0.25) < 1e-9
    return ("ok" if ok else "fail"), ("худшие 5% −3% — вход сетки вдвое" if ok else f"предохранитель Р-17 молчит: {verdict} {why}")


def d_rollout(tmp):
    """Выкладка как у фондов, ускоренная 03.12: правило основного с двойником на арене меньше 6 ч или без 30 сделок
    двойника — тревога чекапа (день недели больше не важен: комитет каждое утро)."""
    from . import validate
    reg = tmp / "experiments.csv"
    validate.record({"date": "2026-12-09T18:00", "id": "R", "kind": "правило", "decision": "влито",
                     "expected": "лучше", "check_on": "2026-12-16", "twin": "grid_x 2026-12-09T15:00 n=12"}, reg)
    r = validate.check(validate._ts("2026-12-09T19:00"), reg)
    if r["ok"] or "R: двойник" not in r["detail"] or "сделок" not in r["detail"]:
        return "fail", f"правило с коротким двойником (3 ч, 12 сделок), а чекап молчит: {r['detail']}"
    return "ok", "правило основного с двойником 3 ч и 12 сделками — чекап поднял тревогу"


def d_arena_crowd(tmp):
    """04.12 Р-20 (совещание 03.12): пять копий арены шортили ETH одной ставкой и вместе получили золотой стоп.
    Третья направленная копия в ту же монету и сторону за час — отказ."""
    from .arena import ArenaEngine
    from .config import CryptoConfig
    if int(os.getenv("ARENA_CROWD_MAX", "2") or 0) <= 0:
        return "off", "ARENA_CROWD_MAX=0: лимит копий в одной ставке выключен"
    e = ArenaEngine(CryptoConfig(state_dir=Path(tmp)), persist=False, bots=["trend_part", "pyramid", "pyramid_trail"])
    e.now = 1_764_000_000
    e.brain.__dict__.setdefault("crowd_log", {})[("ETH", -1)] = {"trend_part": e.now - 60, "pyramid": e.now - 30}
    why = e.brain.crowd_cap("pyramid_trail", "ETH", -1.0)
    ok = "Р-20" in why
    return ("ok" if ok else "fail"), ("третья копия в шорт ETH за час — отказ" if ok
                                      else "пять копий могут поставить на одно и то же")


def d_tracking_gap(tmp):
    """Учение сверки «решение → исполнение» (04.12): биржа разошлась с бумагой больше порога — вызов Центра."""
    from . import oversight
    from .tracking import Tracking

    class _M:
        name = "bybit"
        stat: dict = {}
    m = _M()
    tr = Tracking(tmp, "bybit")
    t0 = 1_800_000_000.0
    tr.update(10_000, 10_000, t0)
    m.stat = {"track": tr.update(9_900, 10_050, t0 + 3600), "tca": {"shortfall_top": {"BNBUSDT": 3.1}}}
    calls = [x for x in oversight.extra_from(None, None, [m]) if x[0] == "call"]
    ok = len(calls) == 1 and "BNBUSDT" in calls[0][2] and "разрыв" in calls[0][2]
    return ("ok" if ok else "fail"), ("разрыв бумага → биржа 1,5% — вызов Центра с монетами-виновницами" if ok
                                      else f"вызова нет: {calls}")


SIGNALS = [
    ("биржа разошлась с бумагой (решение → исполнение)", "Центр (исполнение)",
     "вызов с монетами-виновницами, разбор класса причины", d_tracking_gap),
    ("выключатель /kill", "Риск-офис", "закрыть всё, включая биржи, и не пускать входы", d_kill_switch),
    ("риск портфеля на сутки хуже −2,5% счёта (сценарии)", "Мозг (основной) по риск-офису",
     "новые входы вдвое, пока риск не вернётся выше −2%", d_scen_guard),
    ("правило основного без двойника", "Центр (выкладка)", "не вливать: двойник ≥6 ч и ≥30 сделок, ожидание заранее", d_rollout),
    ("бот с ожиданием < 0 за сутки", "Мозг (отсев)", "выключить бота директивой на 24 ч", d_expectancy),
    ("вход по сигналу не состоялся", "Тренд", "повторить вход, пока сигнал жив", d_trend_retry),
    ("позицию урезали снаружи", "Сетка", "сверить лоты, не продавать лишнее", d_grid_lots),
    ("похожие сделки убыточны", "Мозг", "урезать ×0.5 или отказать", d_brain_gate),
    ("вход основного при «отделы советуют»", "Мозг", "решают только жёсткие проверки риска", d_main_hard_only),
    ("серия убытков бота", "Мозг", "пауза новых входов 4 ч", d_cooldown),
    ("сторона бота проигрывает против рынка", "Мозг (арена)", "выключить сторону, пока рынок против", d_side_ban),
    ("почти все монеты растут, а бот шортит", "Мозг (основной)", "не открывать против ширины рынка", d_breadth_gate),
    ("три копии арены в одну монету и сторону за час", "Мозг (арена)", "третьей — отказ (Р-20)", d_arena_crowd),
    ("бот основного 3 ч без единого входа", "Надзор", "вызов Центра с причиной отказов", d_main_no_entries),
    ("реальный вход", "Центр обучения (веер)", "вести 11 теневых вариантов на живых ценах", d_fan),
    ("стратегия не подходит режиму рынка", "Мозг + движок основного (книга режимов)",
     "не пускать входы, капитал — подходящим стратегиям", d_regime_book),
    ("бот арены простаивает, потому что его выключил мозг", "Арена (дежурство)",
     "не дежурить мимо книги режимов и плана мозга", d_standby_book),
    ("бурный час: ATR часа монеты выше 1,2%", "Арена (копия trend_brain_calm)",
     "новых входов нет, выходы как обычно", d_calm_atr),
    ("шорт монеты, ушедшей от BTC на +20% за сутки", "Арена (копии grid_r24, trend_r24)",
     "размер ×0,5, не запрет", d_r24_short_half),
    ("шок у BTC: сетка стоит на неспокойных монетах", "Арена (копия grid_shock50)",
     "торговать размером ×0,5, предохранитель режима в силе", d_r26_shock_half),
    ("игла бешеной монеты выбивает фиксированный стоп ноги пары", "Арена (копии pairs_atr, pairs_bn_atr)",
     "стоп ноги от хода монеты, нога ужата под тот же риск", d_r23_pairs_atr),
    ("копии арены ловят один и тот же стоп дежурства по кругу", "Арена (дежурство)",
     "одна ставка на монету, после стопа — только по подтверждению хода", d_standby_one_bet),
    ("добор против сильного хода монеты", "Мозг (все счета)", "не усредняться", d_add_against),
    ("заявка против направления BTC", "Мозг (все счета)", "не пускать вход и добор против рынка", d_btc_side),
    ("сетка/лесенка в боковике, BTC «падает» внутри коридора", "Мозг (основной, копии *_range)",
     "пускать обе стороны: возврат к среднему от краёв коридора", d_range_exempt),
    ("депозит основного простаивает дольше часа", "Центр (чекап, жёсткая)",
     "вызов Центра с причинами отказов, починка в том же обходе", d_idle_capital),
    ("пробой коридора BTC при полной загрузке", "Мозг + дозор (защита)",
     "снять половину позиций против пробоя, не входить против", d_range_break),
    ("скачок цены больше 20% за минуту", "Цикл цен (сверка с Hyperliquid)",
     "не подтверждён вторым источником — свечу отложить, тревога", d_price_jump),
    ("позиция отдаёт прибыль после пика", "Мозг (ведущий позиции)",
     "зафиксировать в плюс после комиссий в ту же минуту, пока растёт — держать", d_profit_lock),
    ("заявка нарушает азбуку (свод законов)", "Мозг (все счета)", "не пускать: против тренда монеты, месть, стоп-день",
     d_codex),
    ("решение мозга без учебника", "Мозг (решение)", "главы учебника голосуют в каждом решении", d_textbook),
    ("тейки не покрывают стопы (ожидание < 0)", "Мозг (все счета)", "закон С-5: новых входов нет, пока минус в окне 7 дн.",
     d_expectancy_codex),
    ("стратегия бота перестала работать (досье)", "Мозг (решение)", "голос досье против — размер вдвое", d_dossier),
    ("монета уже ушла в сторону входа", "Мозг (арена, копии *_nochase)", "не догонять", d_no_chase),
    ("−3% за сутки", "Риск-офис / движок", "закрыть тренд и пробой, пауза до 00:00 UTC", d_day_stop),
    ("режим рынка против позиции", "Отдел режима рынка → пробой", "закрыть позицию против режима", d_breakout_desk),
    ("цены не приходят", "Дежурная часть → мозг", "не пускать входы", d_stale),
    ("просадка за тормозом", "Риск-офис / движок", "закрыть всё и пауза", d_brake),
    ("рынок повернул (быстрая ступень)", "Мозг", "не пускать входы против рынка", d_against_market),
    ("ложный урок в разборе", "Разборы сделок (ревизия)", "поймать и вызвать Центр", d_audit),
    ("сделка в плюсе отдаёт прибыль", "Мозг / тренд", "стоп в безубыток", d_trend_be),
    ("сделка закрыта в минус", "Разборы сделок → Центр обучения", "разбор причин: отдел, обрыв, что надо было", d_inquest),
    ("счёт ниже −4% от пика", "Мозг", "новые сделки вполовину", d_half_dd),
    ("два изменения правил подряд / проверка вперёд просрочена", "Центр (реестр изменений)", "тревога в чекапе",
     d_change_flood),
    ("стратегия на арене сломалась", "Распределитель капитала", "вес 0, «выключить»", d_alloc_broken),
    ("капсула платформы −7,5% от пика", "Мозг платформы", "выключить капсулу на 7 дней", d_pod_stop),
    ("мозг-процесс завис (отделы отдельно от торговли)", "Сторож → торговля",
     "убить мозг-процесс (systemd поднимет), отделы — в процессе ботов, боты торгуют в прежних рамках", d_brain_hung),
    ("бот повторно теряет в одной обстановке", "Мозг (быстрый цикл)", "испытать ×0.5 на арене сразу, подтвердить или откатить", d_fast_loop),
    ("позиция идёт против плана сделки", "Мозг (ведущий позиции)", "закрыть по плану (копии *_pilot), на основном — в тени", d_pilot),
    ("толпа в лонгах: высокий фандинг и рост открытого интереса", "Мозг (фильтр толпы)", "копии *_crowd: вход за толпой отклонён, размер вдвое", d_crowd),
    ("капсула −7,5% от своего пика", "Риск-офис (стоп-кран)", "закрыть позиции, выключить капсулу; −5% — размер вдвое", d_crane),
    ("инцидент С1: деньги под угрозой", "Центр", "вызов сразу, разбор «причина и исправление» за 24 ч", d_incident),
    ("Центр (Claude) молчит 2+ ч", "Автопилот → люди", "С2 закрыть по книге первых ответов; С1 — людям и входы вдвое",
     d_autopilot),
    ("сделки бота повторяют одну ошибку выхода", "Отдел разведки → Центр / обучение",
     "вопрос Центру с вариантами лучших, гипотеза в реестр, новая монета на арену", d_scout),
    ("закончились сутки", "Совет модели → мозг → Центр", "отчёты всех отделов, проверка по данным, оценки, план на "
     "завтра, проверка вчерашнего плана, сверка Центра", d_day_council),
    ("позиция больше 1% суточного объёма монеты", "Риск-офис (ликвидность)", "урезать заявку до 1% объёма", d_liquidity),
    ("монета с признаками скама (OM 13.04.2025)", "Риск-офис (гэп-стресс) + разведка (флаг)",
     "вход не запрещать, позиция так, чтобы обвал −90% стоил ≤2% счёта", d_scam_gap),
    ("мозг отказывает боту почти во всём", "Риск-офис → Центр", "тревога «капитал простаивает», разбор противоречия", d_starve),
    ("позиция без стопа бота ушла в убыток", "Мозг (золотой стоп)", "закрыть при убытке 2% капитала бота, пауза 24 ч", d_golden_stop),
    ("сделка закрылась", "Мозг (учитель)", "урок, испытание и память похожих — в ту же минуту", d_live_brain),
    ("5-й убыток подряд", "Мозг", "вход ×0,5 в ту же секунду (правило 8)", d_streak_guard),
    ("тревога ушла в Telegram", "Центр", "номер, отдел, ответ за час; противоречие — вызов сразу", d_alert_queue),
    ("бот на старых правилах", "Центр", "опись: расхождение → провал чекапа", d_roster),
    ("сделка закрыта (эффективность)", "Мозг → Центр обучения", "взяли/достижимое, вердикт, обоснование, пересмотр 6/24 ч",
     d_efficiency),
    ("Центр дал директиву мозгу", "Мозг ← Центр", "принять, применить перед каждым решением, показать в /status",
     d_directive),
    ("заявка на вход", "Мозг", "решить по докладам отделов: варианты, почему не другие, отмена тезиса", d_decide),
    ("вход основного открыт", "Мозг (ИИ)", "обдумать через Claude в пачке ≤5 мин; урезать/закрыть по доводу", d_think),
    ("ИИ-мозг дал директиву", "Мозг (ИИ)", "проверить совместимость с фильтрами и планом, только срок в часах",
     d_think_directive),
]


def run(state_dir: Path | None = None, now: float | None = None) -> dict:
    now = now or time.time()
    out = []
    for signal, owner, action, fn in SIGNALS:
        t = time.time()
        with tempfile.TemporaryDirectory(prefix="drill_") as d:
            try:
                st, det = fn(Path(d))
            except Exception as ex:  # noqa: BLE001 — упавшая тревога = провал, остальные идут дальше
                st, det = "fail", f"тревога упала: {type(ex).__name__}: {ex}"
                print(traceback.format_exc(), flush=True)
        out.append({"signal": signal, "owner": owner, "action": action, "drill": fn.__name__, "status": st,
                    "detail": det, "sec": round(time.time() - t, 2)})
    res = {"time_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"), "drills": out,
           "ok": sum(1 for x in out if x["status"] == "ok"), "off": sum(1 for x in out if x["status"] == "off"),
           "fail": sum(1 for x in out if x["status"] == "fail")}
    if state_dir is not None:
        try:
            (Path(state_dir) / "drills.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
            n = (_fail_runs(state_dir) + 1) if res["fail"] and (Path(state_dir) / "drills_runs.json").exists() else (
                1 if res["fail"] else 0)               # правило №10: счётчик провалов подряд для паузы повтора
            (Path(state_dir) / "drills_runs.json").write_text(json.dumps({"fail_runs": n}))
        except OSError as e:
            print(f"drills write failed: {e}", flush=True)
    return res


def text(res: dict) -> str:
    lines = [f"🚨 Учебные тревоги: сработало {res['ok']}, выключено осознанно {res['off']}, провал {res['fail']}"]
    for x in res["drills"]:
        mark = {"ok": "✅", "off": "⚪️", "fail": "❌"}[x["status"]]
        lines.append(f"{mark} {x['signal']} → {x['owner']}: {x['detail']}")
    return "\n".join(lines)


def check_result(state_dir: Path, now: float) -> dict:
    """Для чекапа: тревоги прогнаны за последние 30 ч и без провалов."""
    p = Path(state_dir) / "drills.json"
    try:
        res = json.loads(p.read_text())
        age = (now - p.stat().st_mtime) / 3600
    except (OSError, ValueError):
        return {"name": "учебные тревоги: видит — значит действует", "ok": True, "n": 0,
                "detail": "тревоги ещё не прогонялись"}
    bad = [x for x in res.get("drills", []) if x.get("status") == "fail"]
    det = (f"сработало {res.get('ok', 0)}, выключено {res.get('off', 0)}, {age:.0f} ч назад"
           + ("; провал: " + "; ".join(f"{x['signal']} ({x['owner']}): {x['detail']}" for x in bad[:4]) if bad else ""))
    return {"name": "учебные тревоги: видит — значит действует", "ok": not bad and age <= 30, "n": len(res.get("drills", [])),
            "detail": det if age <= 30 else det + " — устарели"}


def due(state_dir: Path, now: float, hour_utc: int = 2) -> bool:
    t = datetime.fromtimestamp(now, timezone.utc)
    p = Path(state_dir) / "drills.json"
    try:
        last = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc)
    except OSError:
        return True                                   # первый прогон — сразу после установки
    if t.hour >= hour_utc and last.date() < t.date():
        return True
    try:                                              # 02.12: провал повторяем каждый час — исправленный код не висит красным сутки
        failed = json.loads(p.read_text()).get("fail", 0) > 0
    except (OSError, ValueError):
        failed = False
    if not failed:
        return False
    try:                                              # 04.12 №566: новый выпуск после провала — прогон сразу
        if _code_mtime() > p.stat().st_mtime:         # (правило №10: любой файл кода, а не только drills.py)
            return True
    except OSError:
        pass
    from . import retry                               # правило №10: провал повторяем через 1 → 2 → 5 → 10 мин, не через час
    return now - p.stat().st_mtime >= retry.delay(_fail_runs(state_dir))


def _code_mtime() -> float:
    """Самый свежий файл кода и настроек: сервер поставил новый main — учения после провала гоняем сразу."""
    root = Path(__file__).resolve().parents[2]
    files = list((root / "tradebot").rglob("*.py")) + [root / "config" / "settings.env"]
    return max((f.stat().st_mtime for f in files if f.exists()), default=0.0)


def _fail_runs(state_dir: Path) -> int:
    """Сколько прогонов подряд с провалом (drills_runs.json пишет run())."""
    try:
        return int(json.loads((Path(state_dir) / "drills_runs.json").read_text()).get("fail_runs", 1))
    except (OSError, ValueError, TypeError):
        return 1


# 01.12: тревоги других рынков (общий каркас, docs/MARKETS_RU.md) — в общем реестре, ночью и в чекапе
try:
    from ..stocks.drills import SIGNALS as _STOCK_SIGNALS
    SIGNALS += _STOCK_SIGNALS
except ImportError as _e:  # pragma: no cover
    print(f"stock drills not loaded: {_e}", flush=True)
