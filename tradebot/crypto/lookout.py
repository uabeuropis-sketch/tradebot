"""Дозор: быстрые признаки «модель застряла против рынка» для надзора Центра (1.12.2026, разбор дня 30.11).

30.11 все боты сутки простояли в шортах на росте, а Центр узнал об этом из вопроса Станислава. Надзор
(oversight.py) ловит «все в одну сторону, а BTC за сутки против» — это медленно. Дозор добавляет быстрые
признаки (4 часа, ширина рынка, заблокированный переворот) и отдаёт их надзору пунктами «вызов»
(Lookout.extra): звонит Центру один канал — надзор, с его памятью «та же беда 12 ч без нового звонка».

Признаки (любой):
  * against   — портфель стоит в одну сторону (чистый перекос ≥ NET_WARN счёта), а BTC за 4 часа ушёл против
                него на ≥ MOVE_WARN;
  * turn      — ширина рынка на арене (BTC + доля монет, strategies.market_signal) повернула против перекоса
                основного портфеля и держится так ≥ TURN_HOLD минут;
  * blocked   — мозг отклонил переворот тренда («конфликт»): быстрый бот хотел развернуться, ему не дали;
  * day_loss  — дневной убыток дошёл до 2/3 дневного лимита (−2% из −3%).
  * big_loss  — закрытая сделка стоила дороже 1% счёта, или ошибка того же вида повторилась (errcost.py);
  * bot_day   — один бот за сутки потерял больше 2% счёта.
  * idle      — (02.12, «весь депозит работает», Станислав: «это трейдинг, какой 1 час?») в рынке меньше UTIL_MIN
                капитала дольше IDLE_HOLD (60 с; было 30 мин) и нет паузы/тормоза. Мозг реагирует сам в ту же минуту: снимает свои
                директивы ИИ «вдвое / не в лонг / не в шорт» по основному (риск-лимиты, стопы, запрет доборов против
                хода и директивы Центра не трогает), Центр получает вызов с причинами отказов.
Сам дозор ничего не торгует и не закрывает. Права действовать сам он получит только после проверки на арене.
Tick (своё сообщение и вызов через call_center) оставлен для запуска без надзора.
Журнал: <state_dir>/lookout.csv.
"""
from __future__ import annotations

import csv
import json
import os
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

CHECK_EVERY = 300
NET_WARN = 0.30          # чистый перекос ≥ 30% счёта
MOVE_WARN = 0.025        # BTC за 4 часа против перекоса ≥ 2.5%
WINDOW = 4 * 3600
TURN_HOLD = 30 * 60
IDLE_HOLD = float(os.getenv("IDLE_HOLD_S", "60"))   # 02.12 Станислав: «доля секунды решает, какие 30 минут» — 1 мин против дребезга на заливке
DAY_WARN = 0.02
COOLDOWN = 6 * 3600
HEADER = ["time_utc", "kind", "text"]


BREAK_AGAIN_H = float(os.getenv("BREAK_AGAIN_H", "6"))   # тот же пробой не режем второй раз раньше


class Lookout:
    def __init__(self, state_dir: Path, call_center=None):
        self.state_dir = Path(state_dir)
        self.call_center = call_center
        self.btc: deque = deque()
        self.last_check = 0.0
        self.sent: dict = {}
        self.turn_since: dict = {}
        self.seen_blocked: set = set()
        self.seen_cost: set = set()
        self.idle_since: float | None = None
        self.n = 0

    # ---------- признаки ----------
    @staticmethod
    def exposure(eng) -> tuple[float, float]:
        p = eng.prices
        eq = eng.account.equity(p)
        net = sum(s.pos(c).qty * p.get(c, 0.0) for s in eng.account.sleeves.values() for c in list(s.positions))
        return net, eq

    def signals(self, eng, now: float) -> list[tuple[str, str]]:
        out = []
        net, eq = self.exposure(eng)
        side = 1 if net > 0 else -1
        frac = abs(net) / eq if eq > 0 else 0.0
        px = eng.prices.get("BTC")
        if px:
            self.btc.append((now, px))
            while self.btc and self.btc[0][0] < now - WINDOW:
                self.btc.popleft()
        if frac >= NET_WARN and len(self.btc) > 1:
            move = self.btc[-1][1] / self.btc[0][1] - 1
            if move * side <= -MOVE_WARN:
                out.append(("against", f"портфель стоит {'в лонг' if side > 0 else 'в шорт'} на {frac:.0%} счёта, "
                                       f"а BTC за 4 ч {move:+.1%} против него"))
        try:
            from .strategies import market_signal
            for tf in (15, 60):
                m = market_signal(tf)
                key = f"turn{tf}"
                if frac >= NET_WARN and m and m != side:
                    self.turn_since.setdefault(key, now)
                    if now - self.turn_since[key] >= TURN_HOLD:
                        out.append((key, f"ширина рынка ({tf}-мин свечи: BTC и большинство монет) повернула "
                                         f"{'вверх' if m > 0 else 'вниз'}, а портфель {'в лонг' if side > 0 else 'в шорт'} "
                                         f"на {frac:.0%} счёта"))
                else:
                    self.turn_since.pop(key, None)
        except Exception:  # noqa: BLE001 — арены может не быть
            pass
        for r in list(getattr(eng.brain, "recent", []))[-50:]:
            t, bot, coin, _side, _ask, _ok, verdict, why, basis = r
            if verdict == "отклонено" and why.startswith("конфликт") and "тренд" in basis:
                k = (t, bot, coin)
                if k not in self.seen_blocked:
                    self.seen_blocked.add(k)
                    out.append((f"blocked:{coin}", f"мозг не дал тренду перевернуться по {coin} ({why})"))
        out += self._cost(eng, now)
        out += self._idle(eng, now, eq)
        out += self._break(eng, now)
        ds = getattr(eng, "day_start_equity", None)
        if ds and eq / ds - 1 <= -DAY_WARN:
            out.append(("day_loss", f"убыток за день {eq / ds - 1:+.1%} (лимит −3%)"))
        return out

    def _cost(self, eng, now: float) -> list[tuple[str, str]]:
        """Цена ошибки (1.12): дорогая сделка или повтор — событие, отдаём один раз; бот за сутки > 2% — держится."""
        from . import errcost
        out = []
        since = datetime.fromtimestamp(now - 86400, timezone.utc).isoformat(timespec="seconds")
        day = [x for x in errcost.losses(self.state_dir) if x["time"] > since]
        for x in day:
            k = (x["time"], x["bot"], x["coin"])
            if k in self.seen_cost:
                continue
            self.seen_cost.add(k)
            if x["pct"] < -errcost.TRADE_LIMIT:
                out.append((f"big_loss:{x['bot']}:{x['coin']}", f"сделка {x['bot']} {x['coin']} стоила {x['pct']:+.2%} "
                                                               f"счёта (больше 1%): {x['reason'][:60]}"))
            elif x["repeats"] >= 2:
                # 04.12 дебюрократизация: повтор мелкой ошибки — данные для обучения (errcost, вечерний разбор), а не
                # вызов Центра. Раньше каждый повтор с новым номером «3-й, 4-й…» и после каждого перезапуска был
                # новым вызовом: ~600 вызовов «ошибка повторилась» за сутки, денег за ними — доли процента.
                self._log(now, [(f"repeat:{x['kind'][:40]}", f"повтор {x['repeats'] + 1}-й за неделю: {x['kind']} "
                                                            f"({x['coin']} {x['pct']:+.2%})")])
        by: dict = {}
        for x in day:
            by[x["bot"]] = by.get(x["bot"], 0.0) + x["pct"]
        for b, v in by.items():
            if v < -errcost.BOT_DAY_LIMIT:
                out.append((f"bot_day:{b}", f"бот {b} за сутки потерял {v:+.2%} счёта (больше 2%)"))
        return out

    def _idle(self, eng, now: float, eq: float) -> list[tuple[str, str]]:
        from collections import Counter
        from . import utilization
        if hasattr(eng, "arena_names") or eq <= 0:
            return []
        g1 = utilization.load(eng)             # 04.12: доля риск-бюджета в работе (UTIL_MEASURE)
        if g1 >= utilization.util_min() or getattr(eng, "paused", None) or getattr(eng, "brake_level", 0):
            self.idle_since = None
            return []
        self.idle_since = self.idle_since or now
        if now - self.idle_since < IDLE_HOLD:
            return []
        h = int(now // 3600)
        why: Counter = Counter()
        for b, w in (getattr(eng.brain, "starve", None) or {}).items():
            for k, (_a, _r, c) in w.items():
                if k >= h - 1:
                    why.update({f"{b}: {r}": n for r, n in c.items()})
        lifted = []
        try:                                   # мозг сам снимает свои тормоза, которые держат депозит
            from . import directives
            bk = directives.get(eng)
            for d in bk.active(now):
                if d["why"].startswith("ИИ-мозг") and d["kind"] in ("half", "no_long", "no_short"):
                    lock = getattr(eng, "lock", None)
                    if lock is not None:
                        with lock:
                            bk.cancel(d["id"])
                    else:
                        bk.cancel(d["id"])
                    lifted.append(d["id"])
        except Exception as e:  # noqa: BLE001
            print(f"lookout idle lift error: {type(e).__name__}: {e}", flush=True)
        t = (f"депозит простаивает {(now - self.idle_since) / 60:.1f} мин: в работе {g1:.0%} {utilization.label()} (норма ≥ "
             f"{utilization.util_min():.0%}). Отказы за час: " + ("; ".join(f"{k} ×{v}" for k, v in why.most_common(4))
                                                                 or "боты не просят входов"))
        if lifted:
            t += f". Мозг снял свои директивы {', '.join(lifted)}"
        return [("idle", t)]

    def _save_break(self, path: Path) -> None:
        try:
            path.write_text(json.dumps({"side": self.break_side, "cut_side": self.cut_side, "cut_t": self.cut_t}))
        except OSError as e:
            print(f"lookout break save failed: {e}", flush=True)

    def _break(self, eng, now: float) -> list[tuple[str, str]]:
        """02.12 защита полной загрузки: пробой коридора BTC (закрытие часа за краем 7 дней) — сетка и лесенка основного
        снимают половину позиций ПРОТИВ пробоя один раз на пробой (выход — всегда можно), новые входы против пробоя мозг
        уже не пускает (Brain._range_exempt). Капитал остаётся работать в сторону пробоя и в монетах со слабой связью."""
        if hasattr(eng, "arena_names"):
            return []
        try:
            side, why = eng.brain.range_break()
        except Exception:  # noqa: BLE001
            return []
        # 03.12: сторона пробоя жила только в памяти — после перезапуска службы (обновление, сторож) тот же пробой
        # снимал «половину» ещё раз: 05:55 и 06:10 UTC grid PEPE/BNB/SUI срезаны дважды (75% вместо 50%), журнал
        # исполнений разошёлся со счётом (Т-403). Теперь сторона пробоя хранится в файле и переживает перезапуск.
        # Цена, вернувшаяся на минуты в коридор, тоже не даёт срезать ту же сторону снова раньше чем через BREAK_AGAIN_H.
        bf = self.state_dir / "lookout_break.json"
        if not hasattr(self, "break_side"):
            try:
                d = json.loads(bf.read_text())
                self.break_side, self.cut_side, self.cut_t = (int(d.get("side", 0)), int(d.get("cut_side", 0)),
                                                              float(d.get("cut_t", 0)))
            except (OSError, ValueError, TypeError, AttributeError):
                self.break_side, self.cut_side, self.cut_t = 0, 0, 0.0
        if not side:
            if self.break_side:
                self.break_side = 0
                self._save_break(bf)
            return []
        if self.break_side == side:
            return []
        self.break_side = side
        if self.cut_side == side and now - self.cut_t < BREAK_AGAIN_H * 3600:
            self._save_break(bf)
            return []
        self.cut_side, self.cut_t = side, now
        self._save_break(bf)
        cut = []
        p = eng.prices or {}
        pool = {d["coin"]: d.get("corr", 1.0) for d in (getattr(eng, "scout_pool", None) or [])}
        for b in getattr(eng, "bots", []):
            if b.name not in ("grid", "ladder"):
                continue
            sl = eng.account.sleeves.get(b.name)
            for c, pos in list((sl.positions if sl else {}).items()):
                if pos.qty and (pos.qty > 0) != (side > 0) and p.get(c) and pool.get(c, 1.0) >= 0.5:
                    lock = getattr(eng, "lock", None)
                    try:
                        if lock is not None:
                            with lock:
                                eng.account.fill(b.name, c, -pos.qty * 0.5, p[c], False,
                                                 f"защита: пробой коридора — половина позиции против пробоя ({why})")
                        else:
                            eng.account.fill(b.name, c, -pos.qty * 0.5, p[c], False,
                                             f"защита: пробой коридора — половина позиции против пробоя ({why})")
                        cut.append(f"{b.name} {c}")
                    except Exception as e:  # noqa: BLE001
                        print(f"lookout break cut error: {type(e).__name__}: {e}", flush=True)
        return [("break", f"пробой коридора: {why}. Снята половина позиций против пробоя: {', '.join(cut) or 'нечего снимать'}; "
                          "новые входы против пробоя закрыты, сетка/лесенка работают в сторону пробоя")]

    def extra(self, eng, now: float) -> list[tuple]:
        """Пункты для надзора: [("call", "основной", текст)]. Признаки держатся, пока беда есть; «заблокированный
        переворот» — событие, его отдаём один раз. Журнал lookout.csv — только при смене набора признаков."""
        try:
            sig = self.signals(eng, now)
        except Exception as e:  # noqa: BLE001 — дозор не должен мешать торговле и надзору
            print(f"lookout error: {type(e).__name__}: {e}", flush=True)
            return []
        kinds = {k for k, _ in sig}
        if kinds - set(self.sent):
            self._log(now, [x for x in sig if x[0] not in self.sent])
        self.sent = {k: now for k in kinds}
        out = [("call", "основной", f"дозор: {t}") for _, t in sig]
        ro = getattr(eng, "riskoffice", None)
        if out and ro is not None and getattr(ro, "scen", None):   # к вызову Центра — расчёт сценариев (1.12)
            try:
                from . import scenarios
                # 02.12: справка к вызову, а не отдельный вызов — иначе каждая смена строк сценария = новый номер (№99, №100)
                out.append(("watch", "основной", scenarios.text(ro.scen.get("основной"))))
            except Exception:  # noqa: BLE001
                pass
        return out

    # ---------- раз в 5 минут ----------
    def tick(self, eng, now: float) -> str | None:
        if now - self.last_check < CHECK_EVERY:
            return None
        self.last_check = now
        try:
            sig = self.signals(eng, now)
        except Exception as e:  # noqa: BLE001 — дозор не должен мешать торговле
            print(f"lookout error: {type(e).__name__}: {e}", flush=True)
            return None
        fresh = [(k, t) for k, t in sig if now - self.sent.get(k, -1e18) >= COOLDOWN]
        if not fresh:
            return None
        for k, _ in fresh:
            self.sent[k] = now
        self.n += 1
        body = "\n".join(f"• {t}" for _, t in fresh)
        body += self._wallets_line()
        msg = ("🆘 Дозор: модель застряла или рынок против нас. Зову Центр принятия решений на разбор.\n" + body)
        self._log(now, fresh)
        if self.call_center:
            try:
                qid = f"Д-{datetime.fromtimestamp(now, timezone.utc):%m%d%H%M}"
                self.call_center(qid, "дозор", body, "застревание против рынка: разобрать и исправить сегодня")
            except Exception as e:  # noqa: BLE001
                print(f"lookout call_center failed: {type(e).__name__}", flush=True)
        return msg

    def _wallets_line(self) -> str:
        """04.12 (Станислав: «пошли звоночки — посмотрели, как у топ-100 кошельков»): к тревоге — снимок лучших
        кошельков не старше 5 мин (≤ 8 с на опрос). Справка для разбора, правилом не становится."""
        if not (self.state_dir / "kb_wallets.json").exists():
            return ""
        try:
            from . import altdata
            t = altdata.flash_text(altdata.flash(self.state_dir))
            return f"\n• {t}" if t else ""
        except Exception as e:  # noqa: BLE001 — справка не мешает дозору
            print(f"lookout wallets: {type(e).__name__}: {e}", flush=True)
            return ""

    def _log(self, now: float, rows) -> None:
        p = self.state_dir / "lookout.csv"
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            new = not p.exists()
            with p.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(HEADER)
                t = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
                for k, txt in rows:
                    w.writerow([t, k, txt])
        except OSError:
            pass
