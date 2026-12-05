"""Движок + «мозг» (риск-менеджер портфеля ботов).

Мозг НЕ угадывает, какой бот сейчас лучше (в тестах это работало хуже фиксированных долей).
Он держит риск: фиксированные доли по риску и ребаланс, общий лимит позиций, тормоз на весь счёт,
пауза бота при большой месячной потере, аварийные правила, честный учёт и отчёты.
"""
from __future__ import annotations

import os
import json
import threading
from datetime import datetime, timezone

from .config import CryptoConfig
from .market import Bar
from .brain import Brain
from .paper import PaperAccount
from . import memstore
from . import pauses
from .regime_desk import RegimeDesk
from .strategies import BreakoutBot, Ctx, GridBot, LadderBot, TrendBot

HIST_HOURS = 1400
NAMES = {"ladder": "Лесенка", "grid": "Грид 2%", "breakout": "Пробой", "trend": "Тренд 4ч", "cta": "Тренд CTA (гипотеза)", "relval": "Относительная стоимость", "hedge": "Бета-хедж книги", "pyramid": "Пирамида (ядро)"}
UTIL_SNAP_S = int(os.getenv("UTIL_SNAP_S", "300"))      # 03.12: снимок доли капитала в работе — раз в 5 мин



# 05.12: разовые правки почасового баланса по разобранным случаям (ключ, с, по (UTC unix), сумма $). Деньги из воздуха
# #534 → #538: сумма капиталов $10 684 вместо $10 000 с выката 12:50 до правки 15:52 UTC 05.12 (config/errors.csv).
LOG_REPAIRS = [("2026-12-05-phantom-684", 1796475000.0, 1796485920.0, 684.0)]

class Engine:
    def __init__(self, cfg: CryptoConfig | None = None, persist: bool = True):
        self.cfg = cfg = cfg or CryptoConfig()
        self.names = getattr(self, "names", NAMES)
        self.persist = persist
        self.lock = threading.RLock()
        self.now = 0
        # 01.12 стратегия v2 (docs/STRATEGY_V2_RU.md): MAIN_STRATEGY=v2 в config/settings.env. v1 — как было до 01.12.
        self.strategy = os.getenv("MAIN_STRATEGY", "v1").lower()
        self.v2 = self.strategy == "v2" and not hasattr(self, "arena_names")
        self.desk = RegimeDesk()
        self.day_stop = float(os.getenv("DAY_STOP", "0.03")) if self.v2 else 0.0
        if self.day_stop:                        # 05.12 режим обучения (демо): дневной стоп −3% → −5%
            from . import learning
            self.day_stop = learning.day_law(self.day_stop)
        self.dstop_day = None                    # UTC-сутки, с начала которых считаем дневной стоп
        self.dstop_eq = None
        self.v2_migrated = False
        # 04.12 (ошибка запуска 06:56 UTC): чистый старт закрывает позиции, только если загружено состояние v1.
        # Счёт после обнуления (ACCOUNT_RESET) или первый запуск — сразу v2: закрывать нечего и нельзя.
        self.from_v1 = False
        # v2, быстрая ступень (01.12, вопрос Станислава «что, ждать сутки?»): поворот по ширине рынка против режима
        # держится FAST_GUARD_H часов → позиции против рынка вдвое, новых против рынка нет. Переворот — через сутки.
        self.fast_guard_h = int(os.getenv("FAST_GUARD_H", "12")) if self.v2 else 0
        self.fast_guard_base = self.fast_guard_h
        self.fast_n = 0
        self.fast_side = 0
        self.fast_cut_on = os.getenv("FAST_GUARD_CUT", "off").lower() not in ("off", "no", "0")
        self.fast_cut: list = []
        self.shadows = None
        if self.v2:
            from .turnshadow import TurnShadows        # тени разворота: ветки реакций, прогноз риск-офиса, подстройка
            self.shadows = TurnShadows(cfg.state_dir if persist else None)
        self.target_w = self._target_weights()
        caps = {b: cfg.paper_capital * self.target_w[b] for b in self.target_w}
        self.account = PaperAccount(caps, cfg.maker_fee, cfg.taker_fee, cfg.slippage,
                                    journal=cfg.state_dir / "journal.csv" if persist else None,
                                    clock=lambda: datetime.fromtimestamp(self.now or 0, timezone.utc))
        self.bots = self._make_bots()
        self._school_init()
        # 01.12 Станислав: «дай мозгу все права». На основном счёте мозг теперь не только пишет справку Центра обучения
        # и риск-офиса (advisor.py), но и действует по ней: урезать вход ×0.5 или отказать. Увеличивать размер и
        # трогать выходы справка не может; лимиты мозга, стопы ботов и дневной стоп остаются последним рубежом.
        # Только живой счёт (прогоны на истории, экзамен и двойники — как раньше). Выключить: BRAIN_MAIN_GATES=off.
        # 03.12 (сверка с фондами): MAIN_HARD_ONLY=on — на основном решают только жёсткие проверки риска
        # (Brain._check_open: стоп, размер, дневной стоп, кран, фильтры рынка, азбука, встречные позиции, объём,
        # связанные монеты, бюджет). Отделы, учебник, совет, спор и ИИ-мозг пишут «урезал бы / отказал бы» в журнал.
        self.hard_only = (persist and not hasattr(self, "arena_names")
                          and os.getenv("MAIN_HARD_ONLY", "off").lower() in ("on", "yes", "1", "true"))
        self.brain_gates = (persist and not hasattr(self, "arena_names") and not self.hard_only
                            and os.getenv("BRAIN_MAIN_GATES", "on").lower() not in ("off", "no", "0"))
        if self.brain_gates:
            for b in self.bots:
                b.learn_gate = b.risk_gate = True
        self.all_coins = sorted(set(cfg.coins) | set(cfg.trend_coins) | ({c for b in self.bots for c in b.coins} if self.v2 else set()))
        if self.v2 and persist and not hasattr(self, "arena_names"):
            # 04.12 (аудитор): запасные инструменты сетки основного на время шока — свечи идут всегда, торгуют только в шоке
            from . import regime_book
            self.all_coins = sorted(set(self.all_coins) | set(regime_book.shock_extra_coins()))
        self.hist: dict[str, list[Bar]] = {c: [] for c in self.all_coins}
        self.cur: dict[str, Bar | None] = {c: None for c in self.all_coins}
        self.prices: dict[str, float] = {}
        self.lev_target = cfg.leverage           # можно только понизить из Telegram
        self.peak = cfg.paper_capital
        self.mult = cfg.leverage
        self.paused = ""                         # пауза всего портфеля ("" = работает)
        self.bot_paused: dict[str, str] = {}     # пауза отдельных ботов
        self.bot_errors: dict[str, int] = {}     # ошибки кода подряд по ботам (_safe)
        self.blocked: dict[str, int] = {}        # монета -> до какого времени не торгуем (обвал)
        self.brake_level = 0
        self.stale = False                       # нет свежих данных (ставит запускатель)
        self.events: list[str] = []
        self.move_watch: dict[str, list] = {}    # v1.10: цены за последний час для тревоги о резком движении
        self.move_alert_at: dict[str, int] = {}
        self.equity_log: list[tuple[int, float]] = []          # почасовой баланс счёта
        self.bot_daily: list[tuple[int, dict]] = []             # ежедневный баланс ботов
        self.last_report_day = None
        self.last_rebalance = None
        self.lent = 0.0                          # v2: доля пробоя, отданная сетке на время боковика
        self.last_week_report = None
        self.day_start_equity = cfg.paper_capital
        self.week_start = None
        self.bar_now: dict[str, Bar] = {}        # текущая минутная/часовая свеча по монете (для проверки цен мозгом)
        # 01.12 решение Станислава: основной портфель подстраивается под рынок (MAIN_ADAPT=off — как было до 01.12)
        # в v2 быстрый поворот заменён отделом режима рынка (на годе истории поворот за 2 часа хуже в 6 окнах из 6)
        self.adapt = os.getenv("MAIN_ADAPT", "off" if self.v2 else "on").lower() not in ("off", "no", "0")
        # 1.12 надзор за прибылью (сделки, ушедшие из плюса в минус): основной тренд после хода в плюс на N часовых
        # диапазонов не отдаёт позицию в минус — стоп в безубыток (вход + комиссии). Год истории, 4 окна: v2 с N=2
        # не хуже ни в одном окне (+1.7/+0.7/+2.3/+3.2%/мес против +1.7/+0.3/+2.3/+2.7%). 0 — выкл. Арену не трогает.
        if not hasattr(self, "arena_names"):
            # 01.12 утро, решение Станислава (подстройка под рынок): подтягивающийся стоп у всех ботов основного и
            # половинный размер ниже −4% от пика. v2 выключила их вместе с MAIN_ADAPT — реестр договорённостей
            # (promises.py) это показал. Теперь отдельные настройки, работают и в v2.
            tr = float(os.getenv("MAIN_TRAIL_ATR", "0") or 0)
            for b in self.bots:
                if tr and not getattr(b, "trail_atr", 0):
                    b.trail_atr = tr
            self.half_dd_on = os.getenv("MAIN_HALF_DD", "off").lower() not in ("off", "no", "0")
            # 05.12 фирменная модель Mercury: тренд ядра выходит люстрой, как у CTA (У6, арена trend_chand), а не на +1–2%.
            # MAIN_TREND_CHAND=k ATR (0 — как было).
            ch = float(os.getenv("MAIN_TREND_CHAND", "0") or 0)
            for b in self.bots:
                if ch and b.name == "trend" and hasattr(b, "chand_atr") and not b.chand_atr:
                    b.chand_atr = ch
            g = float(os.getenv("MAIN_GUARD_BE_TREND", "0") or 0)
            for b in self.bots:
                if b.name == "trend" and g and not getattr(b, "guard_be", 0):
                    b.guard_be = g
            # 04.12 полный чекап, правка №1 комитета: тренд ядра — как двойник арены trend_brain (с открытыми +$603 на
            # 84 сделках против −$2 124 у контроля orig_trend на 49): мозг слушает оба отчёта (обучение и риск-офис),
            # сценарный риск и реакцию на ситуацию рынка. Всё только урезает вход или закрывает позицию против
            # движения — ужесточение, законы не тронуты. MAIN_TREND_GATES=off — как было.
            gated = set()
            if os.getenv("MAIN_TREND_GATES", "off").lower() in ("on", "yes", "1"):
                gated.add("trend")
            # 04.12 пул ботов (ветка «Пересобрать пул ботов»): то же для сетки и лесенки ядра. Арена 02–04.12, одни и те же
            # входы, разный выход: ladder_brain +$44 / ladder_sc +$46 (средний убыток −$0,5 / −$0,2) против ladder_same
            # −$110 (−$6,9); grid_brain +$2 против grid_same −$53. Минус возврата к среднему — редкие крупные стопы
            # (основной: 53 тейка +$93, 2 стопа лесенки −$275); сценарный риск-офис закрывает такие позиции раньше стопа.
            # Только ужесточение (закрыть/урезать, вход не увеличивает). MAIN_BRAIN_EXIT= (пусто) — как было.
            gated |= {x.strip() for x in os.getenv("MAIN_BRAIN_EXIT", "").split(",") if x.strip()}
            for b in self.bots:                # 04.12 пул ботов: размер тренда/пробоя от стопа (Bot.stop_budget)
                sb = float(os.getenv(f"MAIN_STOP_BUDGET_{b.name.upper()}", "0") or 0)
                if sb > 0 and b.name in ("trend", "breakout"):
                    b.stop_budget = sb
            for b in self.bots:
                if b.name in gated:
                    b.learn_gate = b.risk_gate = b.scen_risk = b.situ_react = True
        self.mkt = 0                             # направление рынка по ширине (+1/−1), 0 — рынок не повернул
        self.mkt_why = ""
        self.brain = Brain(self)
        # 04.12 уверенность мозга в слое динамичных лимитов (riskdial.conviction): живое доказательство + доводы «отца»
        from . import brainconf
        brainconf.register()
        # 01.12 стоп-кран риск-офиса (crane.py): капсула −5% от пика → вдвое, −7,5% → закрыть и выключить (как в фондах)
        from .crane import Crane
        self.crane = Crane(self)
        # 01.12 ведущий позиции (pilot.py): план каждой новой сделки и ведение по нему; копии *_pilot действуют, остальные — в тени
        from .pilot import Pilot
        self.pilot = Pilot(cfg.state_dir if persist else None, persist) if os.getenv("PILOT", "on").lower() not in ("off", "no", "0") else None
        # 01.12 веер вариантов на живом рынке (fan.py): на каждый вход 10 теневых вариантов, живая база fan.csv
        from .fan import Fan
        self.fan = Fan(cfg.state_dir if persist else None, "основной", persist)
        self.account.gate = self.brain.review
        from .virtual import VirtualBook          # несыгранные сделки по отказам мозга — для обучения (virtual.py)
        self.virtual = VirtualBook(cfg.state_dir) if persist else None
        self.desks = None                        # отделы-аналитики, создаются при первой закрытой сделке (desks.py)
        self.review_due = False                  # пора делать ежедневный ИИ-разбор (ставится вместе с дневным отчётом)
        self.stale_since = None                  # с какого времени стоят цены по ВСЕМ монетам
        self.stale_alerted = False               # тревогу в Telegram уже отправили
        # микроотчёт по каждой сделке: all = все, close = только закрытия, off = выкл (в прогонах на истории выкл)
        # у арены по умолчанию только закрытия: у неё 5 частых ботов (ARENA_TRADE_ALERTS=all — все сделки)
        # 02.12 новый формат группы (feed.py): сделки основного не в группу, а в журнал (архив дня, дневник, /find);
        # TRADE_ALERTS=all вернёт каждую сделку в группу
        from . import feed as _feed
        default_alerts = (os.getenv("ARENA_TRADE_ALERTS", "close") if hasattr(self, "arena_names")
                          else os.getenv("TRADE_ALERTS", "journal" if _feed.on() else "all"))
        self.trade_alerts = default_alerts.lower() if persist else "off"
        self.account.on_fill = self._on_fill
        self.charts: list[dict] = []             # картинки закрытых сделок, ждут отправки (run_crypto)
        self.cards: list[dict] = []              # отчёты-карточки (дневной, недельный), ждут отправки (run_crypto)
        self.tradedb_last: dict[str, object] = {}  # №сделки -> путь записи в базе сделок (для картинки)
        self.tradedb_wait: list | None = None    # записи, ждущие свечей «после выхода» (None — ещё не искали)

    # ---------- данные и микроотчёты ----------
    def update_staleness(self, behind: dict, now: float) -> None:
        """behind: монета -> сколько секунд нет свежей минутной свечи.
        Новые входы стоят, только если молчат ВСЕ монеты дольше stale_minutes (редкие монеты без сделок
        Coinbase не присылает, это не сбой). Тревога в Telegram, только если так длится stale_alert_minutes."""
        freshest = min(behind.values()) if behind else 0
        with self.lock:
            self.stale = freshest > self.cfg.stale_minutes * 60
            if self.stale:
                if self.stale_since is None:
                    self.stale_since = now - freshest
                if not self.stale_alerted and now - self.stale_since >= self.cfg.stale_alert_minutes * 60:
                    self.stale_alerted = True
                    self.events.append(f"⚠️ Нет цен ни по одной монете больше {self.cfg.stale_alert_minutes} минут: "
                                       f"новые входы остановлены, открытые позиции и стопы работают. Жду данные.")
            else:
                if self.stale_alerted:
                    self.events.append("✅ Цены снова идут, боты работают.")
                self.stale_since, self.stale_alerted = None, False

    TRADES_HEADER = ["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry",
                     "result_usd", "fee", "reason", "brain"]

    def _trade_no(self) -> int:
        """Следующий номер сделки: продолжаем нумерацию из trades.csv после перезапуска."""
        if getattr(self, "_trade_seq", None) is None:
            f = self.cfg.state_dir / "trades.csv"
            try:
                self._trade_seq = max(0, sum(1 for _ in f.open()) - 1) if f.exists() else 0
            except OSError:
                self._trade_seq = 0
        self._trade_seq += 1
        return self._trade_seq

    def _position_fills(self, bot: str, coin: str) -> list[dict]:
        """Строки trades.csv текущей позиции бота по монете (как charts.position_fills), но из памяти.
        03.12 скорость: раньше на КАЖДОЕ закрытие сделки весь trades.csv читался заново — у арены это 40+ МБ и
        растёт без ротации; закрытие стоило 0,3–2 с, сотни закрытий на обвале стояли минутами. Теперь файл читается
        один раз (при первом закрытии после запуска), дальше строки добавляются в память в момент записи."""
        idx = self.__dict__.get("_fills_idx")
        if idx is None:
            import csv
            idx = {}
            try:
                with (self.cfg.state_dir / "trades.csv").open(newline="") as fh:
                    for r in csv.DictReader(fh):
                        self._fills_add(idx, r)
            except OSError:
                pass
            self._fills_idx = idx
        got = idx.get((bot, coin))
        if not got:
            return []
        has_open, rows = got
        return list(rows) if has_open else rows[-1:]

    @staticmethod
    def _fills_add(idx: dict, r: dict) -> None:
        k = (r.get("bot"), r.get("coin"))
        got = idx.get(k)
        if r.get("action") == "открыта" or (got and got[1] and got[1][-1].get("action") == "закрыта"):
            # 03.12 (ревизия В-2): после «закрыта» — новая позиция, даже если первая строка не «открыта» (переворот):
            # иначе сделки старой позиции попадали в паспорт новой и средняя в ревизии не сходилась
            idx[k] = (True, [r])
        else:
            if got is None or not got[0]:
                idx[k] = (False, [r])          # без «открыта» нужна только последняя строка
            else:
                got[1].append(r)

    def _on_fill(self, f: dict) -> None:
        """Каждая сделка получает номер и строку в базе trades.csv; в Telegram уходит микроотчёт."""
        self.fills_n = getattr(self, "fills_n", 0) + 1     # 01.12: мозг реагирует на событие (надзор в ту же минуту)
        try:                                               # 01.12 свод законов: стоп-день бота и «без мести»
            from . import codex
            codex.on_close(self, f)
        except Exception as ex:  # noqa: BLE001 — учёт законов не должен мешать исполнению
            print(f"codex error: {type(ex).__name__}: {ex}", flush=True)
        if not self.persist:
            return
        import csv
        from .assistant import fill_kind, fill_text
        kind = fill_kind(f)
        verdict = ""
        for r in reversed(self.brain.recent):
            if r[1] == f["bot"] and r[2] == f["coin"]:
                verdict = r[6] if r[6] == "выход" else f"{r[6]}: {r[7]}"
                break
        opening = f["before_qty"] == 0 or (f["before_qty"] > 0) == (f["qty"] > 0)
        dec = self.brain.last_decision.get((f["bot"], f["coin"])) if opening else None
        brain_full, brain_short = verdict, verdict
        if dec:                                  # 01.12: номер решения мозга и его обоснование — в паспорт сделки
            brain_full, brain_short = dec["full"], dec["short"]
        elif verdict == "выход":
            brain_full = brain_short = ("выход разрешён: решение бота по его правилу (стоп, цель, время или защита); "
                                        "выходы я не блокирую никогда — защита счёта важнее")
        n = self._trade_no()
        tid = ("А-" if hasattr(self, "arena_names") else "") + str(n)
        closing = kind in ("закрыта", "частично закрыта")
        side = "лонг" if (f["before_qty"] if closing else f["after_qty"] or f["qty"]) > 0 else "шорт"
        when = datetime.fromtimestamp(self.now or 0, timezone.utc).isoformat(timespec="seconds")
        usd, fee_row, flip_row = abs(f["qty"]) * f["price"], f["fee"], None
        if closing and f["after_qty"] and (f["after_qty"] > 0) != (f["before_qty"] > 0):
            # 04.12 (Т ревизии А-311096): переворот — одна заявка закрыла старую позицию и открыла новую. Раньше
            # строка «закрыта» несла объём ВСЕЙ заявки, и ревизия пересчитывала итог по чужому объёму (пыль-лонг
            # на 0,03$ → «+1,22$»). Теперь закрытие — своим объёмом и своей долей комиссии, остаток — строка «открыта».
            share = abs(f["before_qty"]) / abs(f["qty"]) if f["qty"] else 1.0
            usd, fee_row = abs(f["before_qty"]) * f["price"], f["fee"] * share
            dec2 = self.brain.last_decision.get((f["bot"], f["coin"]))
            flip_row = [None, when, f["bot"], f["coin"], "открыта", "лонг" if f["after_qty"] > 0 else "шорт",
                        f"{abs(f['after_qty']) * f['price']:.2f}", f"{f['price']:.8g}", f"{f['after_avg']:.8g}", "0.00",
                        f"{f['fee'] - fee_row:.4f}", f["reason"], dec2["full"] if dec2 else brain_full]
        row = [tid, when, f["bot"], f["coin"],
               kind, side, f"{usd:.2f}", f"{f['price']:.8g}",
               f"{(f['before_avg'] if closing else f['after_avg']):.8g}",
               f"{(f['pnl'] - fee_row) if closing else 0:.2f}", f"{fee_row:.4f}", f["reason"], brain_full]
        if flip_row:
            flip_row[0] = ("А-" if hasattr(self, "arena_names") else "") + str(self._trade_no())
        try:
            path = self.cfg.state_dir / "trades.csv"
            path.parent.mkdir(parents=True, exist_ok=True)
            new = not path.exists()
            with path.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(self.TRADES_HEADER)
                w.writerow(row)
                if flip_row:
                    w.writerow(flip_row)
            if self.__dict__.get("_fills_idx") is not None:     # строка уже в файле — и в памяти для разборов
                self._fills_add(self._fills_idx, dict(zip(self.TRADES_HEADER, row)))
        except OSError as e:
            print(f"trades.csv write failed: {e}", flush=True)
        try:                                     # 03.12 (Е-1): качество исполнения каждой сделки — мейкер, проскальзывание
            from .staff import log_execq
            log_execq(self.cfg.state_dir, row[0], row[1], f)
        except Exception as ex:  # noqa: BLE001 — отчёт не мешает сделке
            print(f"execq error: {type(ex).__name__}: {ex}", flush=True)
        mr = getattr(self, "mirror", None)       # 02.12: зеркало на демо Binance для дневника TradersDiaries
        if mr is not None and not hasattr(self, "arena_names"):
            try:                                 # 02.12 метка сделки в номере ордера (tags.order_tag)
                from .tags import order_tag
                otag = order_tag(f["bot"], kind, brain_full if opening else "", f.get("reason", ""))
            except Exception:  # noqa: BLE001
                otag = ""
            try:                                 # 03.12: доля закрытия — от позиции всех ботов (на бирже она одна)
                from .mirror import side_total_before
                f_m = dict(f, side_total_before=side_total_before(self.account, f))
            except Exception:  # noqa: BLE001
                f_m = f
            mr.submit(f_m, tid, otag)
        if kind == "закрыта":                    # 01.12: серия убытков бота считается сразу, мозг перекрывает входы на 5-м
            lr = self.__dict__.setdefault("loss_run", {})
            lr[f["bot"]] = lr.get(f["bot"], 0) + 1 if f["pnl"] - f["fee"] < 0 else 0
            self.closed_n = getattr(self, "closed_n", 0) + 1   # 01.12: урок и испытание — на каждой закрытой сделке
        les = self._tradedb(f, tid) if kind == "закрыта" else None
        if flip_row and self.__dict__.get("_fills_idx") is not None:   # новая позиция — после записи закрытой в базу
            self._fills_add(self._fills_idx, dict(zip(self.TRADES_HEADER, flip_row)))
        if self.trade_alerts == "off" or (self.trade_alerts == "close" and not closing):
            return
        text = f"№{tid} " + fill_text(f, self.names.get(f["bot"], f["bot"]), brain_short, self.prices.get(f["coin"]))
        if hasattr(self, "arena_names"):                   # 01.12: роль копии видна в каждом сообщении
            from .roster import label, role
            bo = next((x for x in self.bots if x.name == f["bot"]), None)
            head, _, rest = ("🏟 Арена · " + text).partition("\n")
            text = head + (f" · {label(role(self, bo, 'арена'))}" if bo is not None else "") + ("\n" + rest if rest else "")
        if les:                                  # разбор с уроком вместо общего «вывода» (правило 29.11)
            from .postmortem import caption_lines
            iq = les.get("inquest")
            if iq and float(iq.get("pnl") or 0) < 0:   # убыток: разбор причин мозгом вместо урока (правило 01.12)
                from .inquest import caption as iq_caption
                text = text.split("\n   вывод:")[0] + iq_caption(iq)
            else:
                text = text.split("\n   вывод:")[0] + caption_lines(les)
                if iq:
                    from .inquest import caption as iq_caption
                    text += iq_caption(iq)
            if les.get("brain"):
                from .desks import caption_line
                text += caption_line(les["brain"])
            g = les.get("efficiency")
            if g:                                # 01.12: не «одобрено, сделка в плюс», а сколько взяли из достижимого
                text += (f"\n   🎯 взяли {g['got']:+.2%} из реально достижимых {g['reach']:+.2%} (лучшее {g['mfe']:+.2%}), "
                         f"недобрали ≈{g['left_usd']:,.2f}$ → «{g['verdict']}»")
            elif les.get("decision_check"):
                text += "\n   🧠 " + les["decision_check"].split(". точность отчётов")[0]
        if self.trade_alerts == "journal":      # 02.12: сделка — в журнал дня, картинка — в базу сделок, не в группу
            from . import feed
            feed.archive(self.cfg.state_dir, text, "сделка", self.now)
            if kind == "закрыта":
                self._chart_job(f, tid, text, les, quiet=True)
            return
        if kind == "закрыта" and self._chart_job(f, tid, text, les):
            return                               # уйдёт картинкой с этой подписью (В-2)
        self.events.append(text)

    def _tradedb(self, f: dict, tid: str) -> dict | None:
        """Запись закрытой сделки в базу для разборов и моделей (tradedb.py) и разбор с уроком (postmortem.py).
        Возвращает урок для подписи. Сбой не мешает торговле."""
        from . import postmortem, tradedb
        try:
            fills = self._position_fills(f["bot"], f["coin"])
            if not fills:
                return None
            base = (getattr(self, "desk_base", {}).get(f["bot"])            # быстрые копии арены: «fastbo·15м»
                    or getattr(self, "bot_base", {}).get(f["bot"], f["bot"]))
            rec = tradedb.build(tid, f["bot"], base, f["coin"], fills, self.hist, int(self.now or 0),
                                {"stop": f.get("stop"), "target": f.get("target")})
            les = postmortem.instant(rec)
            try:                                 # разбор причин мозгом: шанс на плюс, отдел, обрыв, что надо было (01.12)
                from pathlib import Path

                from . import inquest
                arena = hasattr(self, "arena_names")
                sd = Path(self.cfg.state_dir)
                try:
                    eq = self.account.equity(self.prices)
                except Exception:  # noqa: BLE001
                    eq = None
                iq = inquest.analyse(rec, self.hist, [sd] + ([sd.parent] if arena else []), eq,
                                     "арена" if arena else "основной")
                rec["inquest"] = iq
                les = inquest.merge(les, iq)
                if self.persist:
                    inquest.save(tradedb.folder(sd), iq)
                if getattr(self, "inquest_book", None) is None:
                    self.inquest_book = inquest.Book(tradedb.folder(sd), "арена" if arena else "основной")
                self.inquest_book.add(iq, float(self.now or 0))
            except Exception as e:  # noqa: BLE001
                print(f"inquest error: {type(e).__name__}: {e}", flush=True)
            rec["lesson"] = {k: v for k, v in les.items() if k != "inquest"}
            try:                                 # журнал сделки → все отделы → сводка мозга (desks.py)
                from . import desks
                if getattr(self, "desks", None) is None:
                    self.desks = desks.Pipeline(tradedb.folder(self.cfg.state_dir), self.persist)
                rec["brain_review"] = self.desks.process(rec, les)
                les = dict(les, brain=rec["brain_review"])
            except Exception as e:  # noqa: BLE001
                print(f"desks error: {type(e).__name__}: {e}", flush=True)
            try:                                 # мозг сверяет своё решение и слова отделов с итогом (advisor.py)
                adv = getattr(self.brain, "advisor", None)
                if adv is None and rec.get("decision_id"):
                    from .advisor import Advisor
                    adv = self.brain.advisor = Advisor(self)
                chk = adv.learn_from(rec) if adv is not None else ""
                if chk:
                    rec["decision_check"] = chk
                    les = dict(les, decision_check=chk)
            except Exception as e:  # noqa: BLE001
                print(f"decision check error: {type(e).__name__}: {e}", flush=True)
            p = tradedb.save(self.cfg.state_dir, rec)
            try:                                 # 01.12: эффективность — взяли / реально достижимое, обоснование мозга
                les = dict(les, efficiency=self._efficiency(rec, f))
            except Exception as e:  # noqa: BLE001
                print(f"efficiency error: {type(e).__name__}: {e}", flush=True)
            th = getattr(self, "thinker", None)
            if th is not None and not hasattr(self, "arena_names") and (rec.get("pnl") or 0) < 0:
                try:                             # мозг думает над каждой убыточной сделкой основного (think.py)
                    ctx = rec.get("context") or {}
                    th.ask("убыточная сделка", tid,
                           f"Убыточная сделка основного счёта {tid}: бот {f['bot']} ({base}), {rec.get('side')} {f['coin']}, "
                           f"вход {rec.get('avg_entry')}, выход {rec.get('exit_price')}, итог {rec.get('pnl')}$ "
                           f"({(rec.get('pnl_pct') or 0):+.2%}), держали {rec.get('hold_h')} ч, доборов {rec.get('entries')}.\n"
                           f"Внутри сделки: {json.dumps(rec.get('inside'), ensure_ascii=False)}. "
                           f"Обстановка на входе: {json.dumps(ctx, ensure_ascii=False)}.\n"
                           f"Почему вошли: {rec.get('reason_in')}. Решение мозга на входе: {(rec.get('brain_in') or '')[:600]}\n"
                           f"Почему вышли: {rec.get('reason_out')}.\nРазбор модели: {json.dumps(les, ensure_ascii=False)[:1500]}",
                           self.now or 0, {"bot": f["bot"], "coin": f["coin"], "qty": 0})
                except Exception as e:  # noqa: BLE001
                    print(f"think ask error: {type(e).__name__}", flush=True)
            for e in [self] + list(getattr(self, "mem_peers", [])):   # 01.12: память похожих сделок — сразу, не раз в час
                adv = getattr(getattr(e, "brain", None), "advisor", None)
                if adv is not None and adv.mem is not None:
                    adv.mem.add_rec(rec)
            if self.persist:
                postmortem.save(tradedb.folder(self.cfg.state_dir), rec, les)
            if p:
                self.tradedb_last[tid] = p
                del_keys = list(self.tradedb_last)[:-200]
                for k in del_keys:
                    self.tradedb_last.pop(k, None)
                if self.tradedb_wait is not None:
                    self.tradedb_wait.append(p)
            return les
        except Exception as e:  # noqa: BLE001
            print(f"tradedb error: {type(e).__name__}: {e}", flush=True)
            return None

    def effbook_get(self):
        if getattr(self, "effbook", None) is None:
            from .efficiency import Book
            self.effbook = Book(self.cfg.state_dir if self.persist else None, self.persist)
        return self.effbook

    def _efficiency(self, rec: dict, f: dict) -> dict:
        """Оценка сделки при закрытии (efficiency.py) и обоснование мозга. Основной счёт — отдельным сообщением."""
        from . import efficiency
        arena = hasattr(self, "arena_names")
        g = self.effbook_get().add(rec, float(self.now or 0), "арена" if arena else "основной")
        plan = (self.pilot.plans.get(f"{f['bot']}|{f['coin']}") if getattr(self, "pilot", None) is not None else None)
        book = self.effbook_get()
        txt = efficiency.story(rec, g, plan, book.hint(g["base"], g["side"]))
        rec["efficiency"] = g
        why = efficiency.important(rec, g, book, float(os.getenv("EFF_CHAT_USD", "20")))
        if self.persist and (not arena or why):          # журнал: каждая сделка основного, на арене — важные
            from . import playbook
            efficiency.journal(self.cfg.state_dir, self.now or 0, txt)
            playbook.note(self.cfg.state_dir, self.now or 0, "Мозг (обоснование сделки)", f"№{rec.get('id')}",
                          f"«{g['verdict']}», недобрали {g['left_usd']:.2f}$")
        if not arena and self.persist and why:            # в чат — крупные, крупные минусы, много недобрали, повторы
            if self.trade_alerts == "journal":            # 02.12: сделки в группу раз в день — разбор в журнал дня
                from . import feed
                feed.archive(self.cfg.state_dir, f"({why})\n" + txt, "обоснование сделки", self.now)
            else:
                self.events.append(f"({why})\n" + txt)
            th = getattr(self, "thinker", None)
            if th is not None and float(rec.get("pnl") or 0) >= 0:   # убыточные Claude разбирает и так (ниже)
                th.ask("сделка: обоснование", f"eff0:{rec.get('id')}",
                       "Закрытая сделка основного счёта. Оцени как управляющий фонда: что мозг сделал верно, где "
                       "недобрал и почему, что делать иначе в такой же сделке.\n" + txt[:3500],
                       self.now or 0, {"bot": rec.get("bot"), "coin": rec.get("coin"), "qty": 0})
        return g

    def _efficiency_after(self) -> None:
        """Раз в час: пересмотр закрытых сделок через 6 и 24 ч — куда пошёл рынок, сколько недобрали, вывод в обучение."""
        from . import efficiency
        arena = hasattr(self, "arena_names")
        for rec, g, prev in self.effbook_get().tick(self.hist, float(self.now or 0)):
            if arena or not self.persist:
                continue                         # арена: пересмотр только в efficiency.csv и журнал опыта
            txt = efficiency.review_text(rec, g, prev)
            efficiency.journal(self.cfg.state_dir, self.now or 0, txt)
            if g["left_usd"] >= float(os.getenv("EFF_CHAT_USD", "20")) or abs(float(rec.get("pnl") or 0)) >= float(
                    os.getenv("EFF_CHAT_USD", "20")):
                if self.trade_alerts == "journal":
                    from . import feed
                    feed.archive(self.cfg.state_dir, txt, "пересмотр сделки", self.now)
                else:
                    self.events.append(txt)
            th = getattr(self, "thinker", None)
            if th is not None and g["stage"] == efficiency.STAGES[-1][1] and (
                    g["left_atr"] >= 2 or g["verdict"] in ("не надо было входить", "отдали прибыль")):
                th.ask("эффективность сделки", f"eff:{rec.get('id')}",
                       f"Сделка основного счёта №{rec.get('id')}: бот {rec.get('bot')} ({rec.get('base')}), {rec.get('side')} "
                       f"{rec.get('coin')}, вход {rec.get('avg_entry')}, выход {rec.get('exit_price')}, итог {rec.get('pnl')}$.\n"
                       f"Оценка эффективности: {json.dumps(g, ensure_ascii=False)}.\n"
                       f"Опыт бота: {self.effbook_get().hint(g['base']) or 'мало сделок'}.\n"
                       "Почему недобрали и что мозгу делать иначе в такой же сделке (вход, ведение, выход)?",
                       self.now or 0, {"bot": rec.get("bot"), "coin": rec.get("coin"), "qty": 0})

    def _tradedb_after(self) -> None:
        """Раз в час: дописать свечи за 24 ч после выхода тем сделкам, у которых они прошли."""
        from . import tradedb
        try:
            self._efficiency_after()
        except Exception as e:  # noqa: BLE001
            print(f"efficiency after error: {type(e).__name__}: {e}", flush=True)
        if not self.persist:
            return
        try:
            if self.tradedb_wait is None:
                self.tradedb_wait = tradedb.pending_after(self.cfg.state_dir)
            if self.tradedb_wait:
                self.tradedb_wait = tradedb.fill_after(self.tradedb_wait, self.hist, int(self.now or 0))
        except Exception as e:  # noqa: BLE001
            print(f"tradedb after error: {type(e).__name__}: {e}", flush=True)

    def _chart_job(self, f: dict, tid: str, text: str, les: dict | None = None, quiet: bool = False) -> bool:
        """Картинка закрытой сделки: основной портфель всегда, арена — если итог больше ARENA_CHART_SHARE счёта бота.
        Здесь только собираем данные; рисует и отправляет цикл run_crypto (вне замка движка)."""
        from . import charts
        if not (charts.TRADE_CHARTS and charts.available()):
            return False
        if hasattr(self, "arena_names"):
            sl = self.account.sleeves.get(f["bot"])
            eq = sl.equity(self.prices) if sl else self.cfg.paper_capital
            if abs(f["pnl"] - f["fee"]) < charts.ARENA_CHART_SHARE * eq:
                return False
        bars = list(self.hist.get(f["coin"], []))
        if len(bars) < 5:
            return False
        fills = self._position_fills(f["bot"], f["coin"])
        side = fills[0].get("side", "лонг") if fills else "лонг"
        title = f"№{tid} · {self.names.get(f['bot'], f['bot'])} · {f['coin']} {side}"
        self.charts.append({"bars": bars, "coin": f["coin"], "title": title, "fills": fills, "side": side,
                            "stop": f.get("stop"), "target": f.get("target"), "text": text,
                            "db": self.tradedb_last.get(tid), "review": les, "quiet": quiet})
        return True

    # ---------- состав (арена подменяет эти два метода) ----------
    V2_WEIGHTS = {"grid": 0.50, "trend": 0.30, "breakout": 0.20, "ladder": 0.0}

    def _target_weights(self) -> dict:
        if self.v2:
            w = {b: float(os.getenv(f"V2_W_{b.upper()}", v)) for b, v in self.V2_WEIGHTS.items()}
            tot = sum(w.values()) or 1.0
            out = {b: v / tot for b, v in w.items()}        # лесенка — 0: её полка остаётся только для учёта
            from .regime_book import core_cta
            C = core_cta() if not hasattr(self, "arena_names") else 0.0
            if C > 0:                                       # 03.12 рукав тренда CTA в ядре (карточка Станислава)
                out = {b: v * (1 - C) for b, v in out.items()}
                out["cta"] = C
            # 05.12 корень «пирамида не торгует» (чекап «пирамида −50%»): рукав был в книге режимов (main_weights), но
            # не в целевых весах счёта — бот «pyramid» не создавался вовсе, доля уходила в никуда. Как CTA: доля сюда.
            from .regime_book import core_pyramid
            P = max(core_pyramid(k) for k in ("", "up", "down", "shock")) if not hasattr(self, "arena_names") else 0.0
            if P > 0:
                out = {b: v * (1 - P) for b, v in out.items()}
                out["pyramid"] = P
            from .regime_book import core_neutral_any
            N = core_neutral_any() if not hasattr(self, "arena_names") else 0.0
            if N > 0:                                       # 04.12 рыночно-нейтральный рукав ядра (relval)
                out = {b: v * (1 - N) for b, v in out.items()}
                out["relval"] = N
            from . import betahedge
            H = betahedge.share() if not hasattr(self, "arena_names") else 0.0
            if H > 0:                                       # 04.12 бета-хедж книги (betahedge.py, «да» Станислава)
                out = {b: v * (1 - H) for b, v in out.items()}
                out["hedge"] = H
            return out
        w = self.cfg.weights
        return {b: w[b] / sum(w.values()) for b in ("ladder", "grid", "breakout", "trend")}

    def _make_bots(self) -> list:
        cfg = self.cfg
        ts = cfg.two_sided
        if self.v2:
            # 02.12 загрузка основного была 0,02x: 25 уровней по 2% (лот = 1/25 доли монеты, полная загрузка только
            # после −50%) и первый лот лишь через шаг. Как у маркетмейкеров: 10 уровней (полная доля на −20%, дальше
            # не усредняемся — азбука) и стартовый лот у рынка. Потолок позиции монеты прежний.
            fs = os.getenv("GRID_FIRST_STEP", "0")
            bots = [GridBot(cfg.grid_coins, step=float(os.getenv("GRID_STEP", "0.02")), stop=float(os.getenv("GRID_STOP", "0")),
                            levels=int(os.getenv("GRID_LEVELS", "10")), first_step=None if fs == "step" else float(fs)),
                    TrendBot.speed_from_env(TrendBot(cfg.trend_coins, be_atr=float(os.getenv("TREND_BE_ATR", "0")))),
                    BreakoutBot(cfg.coins)]
            for b in bots:
                b.desk = 0                                   # слушают отдел режима рынка
            if os.getenv("MAIN_LADDER", "on").lower() not in ("off", "no", "0"):
                # 02.12 книга режимов (просьба Станислава): возврат к среднему для боковика — лесенка шаг 1,5%
                # (лучшая на живой арене: ladder_tight). Капитал получает только в боковике (regime_book.MAIN_W).
                lb = LadderBot(cfg.coins, step=float(os.getenv("MAIN_LADDER_STEP", "0.015")), two_sided=True)
                if os.getenv("MAIN_LADDER_RANGE", "neutral") == "neutral":
                    lb.range_neutral, lb.desk = True, 0     # 02.12: в боковике сильные — лонг, слабые — шорт
                bots.append(lb)
            if os.getenv("MAIN_RANGE_EXEMPT", "on").lower() not in ("off", "no", "0"):
                # 02.12 аудит торговли (простой ~12 ч, в работе 21% капитала): договорённость 01.12 «сетка в боковике —
                # рыночно-нейтральная, фильтр BTC ей не закон» в код не попала. В боковике отдела режима сетка и
                # лесенка работают от обоих краёв; ширина рынка, законы и стопы — как прежде (Brain._range_exempt).
                for b in bots:
                    if b.name in ("grid", "ladder"):
                        b.range_exempt = True
            for b in bots:
                # 04.12 (ветка «комиссии»): минус сетки и лесенки основного — не комиссии, а редкие крупные стопы
                # (лесенка: 70 тейков +$157, 5 стопов −$290). Арена 28.11–04.12: предохранитель 1% своего счёта на
                # позицию — ladder_cap +$204 против двойника ladder_same −$11, grid_cap +$13 против grid_same −$52.
                # На основном база — весь счёт, поэтому 0,5% счёта ≈ 1% доли бота в боковике. Это ужесточение стопа.
                cap = float(os.getenv(f"MAIN_LOSS_CAP_{b.name.upper()}", "0") or 0)
                if cap > 0 and b.name in ("grid", "ladder"):
                    b.loss_cap = cap
            for b in bots:
                if b.name == "grid":               # 02.12: стартовый запас сетки в боковике (GridBot.start_lots)
                    b.start_lots = int(os.getenv("GRID_START_LOTS", "3"))
                    b.shock_half = True            # 05.12 Р-26 в ядре: шок у BTC — размер ×0,5, а не запрет (regime_book.shock_half)
            if "cta" in self.target_w:
                # 03.12 карточка Станислава «Рукав 10% в ядро»: тренд CTA по всем монетам, лонг и шорт (ГИПОТЕЗА)
                from . import arena                         # bear.py и arena.py импортируют друг друга: arena первой
                from .bear import CtaTrendBot
                from . import venues
                alp = [c for c in venues.alpaca_only(cfg.state_dir) if c not in cfg.coins]
                # 04.12 Станислав: монеты, которых нет на Bybit, но есть на Alpaca, — в ту же крипто-книгу (один кейс):
                # общий риск-бюджет и потолок беты, исполнение на Alpaca, только лонг (venues.py)
                # 04.12 загрузка 100→250→500% (капсулы как у фондов): CTA «всегда в рынке» — вход по большинству
                # горизонтов (CORE_CTA_NEED=0.34 ≈ 2 из 3 → 1 из 3, как cta_always на арене), больше позиций на сторону
                # (CORE_CTA_MAX_SIDE). Риск сделки ≤1% (закон) — CORE_CTA_RISK не выше 0.01. По умолчанию как было.
                # 05.12 (Станислав: «почему так мало денег в сделках»; рычаг «CTA на все монеты + TradFi»): у фондов CTA —
                # широкая вселенная (managed futures: металлы, нефть, валюта + крипта). CORE_CTA_COINS — монеты сверх ядра;
                # TradFi — только из tradfi.coins() (свой режим инструмента в _safe/_own_market, гэп-стресс риск-офиса).
                from . import tradfi as _tf
                _tfa = set(_tf.coins())
                _cx = [c.strip().upper() for c in os.getenv("CORE_CTA_COINS", "").split(",") if c.strip()]
                _cx = [c for c in _cx if c not in cfg.coins and c not in alp and (_tf.market_of(c) == "crypto" or c in _tfa)]
                cb = CtaTrendBot(list(cfg.coins) + alp + _cx, side=0,
                                 risk=min(float(os.getenv("CORE_CTA_RISK", "0.01") or 0.01), 0.01),
                                 need=float(os.getenv("CORE_CTA_NEED", str(2 / 3)) or 2 / 3))
                cb.max_side_open = int(os.getenv("CORE_CTA_MAX_SIDE", "6") or 6)
                cb.long_only = set(alp)
                cb.name, cb.family = "cta", "trend"
                arena.ARENA_NAMES.setdefault("cta", "Тренд CTA (ядро)")
                bots.append(cb)
            if "pyramid" in self.target_w:
                # 05.12 фирменная модель Mercury: пирамида «черепах» в ядре (regime_book.core_pyramid) — разгон прибыли
                # в историческом тренде: добор на каждом +1 ATR в плюсе, общий стоп за последним добором
                from . import arena
                pb = arena.PyramidBot(sorted(set(cfg.trend_coins) | set(cfg.coins)),
                                      units=int(float(os.getenv("CORE_PYRAMID_UNITS", "4") or 4)),
                                      risk=min(float(os.getenv("CORE_PYRAMID_RISK", "0.005") or 0.005), 0.01))
                pb.name, pb.family = "pyramid", "trend"
                arena.ARENA_NAMES.setdefault("pyramid", "Пирамида (ядро)")
                bots.append(pb)
            if "relval" in self.target_w:
                # 04.12 рыночно-нейтральный источник в ядре (полномочие Станислава 23:40 NY): лонг 2 сильнейших к BTC +
                # шорт 2 слабейших, стоп 3 ATR у каждой ноги, выход 72 ч — тот же класс, что капсула арены и sch_relval
                from . import arena
                from .toolkit import coins_default as _cd
                # 05.12 фирменная модель Mercury: нейтральная корзина — основа загрузки (как market-neutral книги
                # мультистратов): ног каждой стороны CORE_NEUTRAL_K (4 = 4 лонга сильных + 4 шорта слабых из 10 монет)
                # 05.12: корзина нейтрали — СВОИ монеты (CORE_NEUTRAL_COINS), отдельные от направленных книг. Корень «одной
                # ставки»: 10 монет ядра + закон «без встречных» (Д-66) — в падении все монеты заняты шортами, лонг-ногам
                # нейтрали места нет (n = min(лонги, шорты) → 0). Фонды держат нейтральную книгу на широкой вселенной.
                _nc = [c.strip() for c in os.getenv("CORE_NEUTRAL_COINS", "").split(",") if c.strip()]
                if _nc and "BTC" not in _nc:
                    _nc.append("BTC")
                rb = arena.RelValBot(_nc or _cd(cfg), k=max(1, int(float(os.getenv("CORE_NEUTRAL_K", "2") or 2))),
                                     risk=float(os.getenv("CORE_NEUTRAL_RISK", "0.005")))
                rb.name, rb.family = "relval", "neutral"
                rb.shared = True                    # общий счёт: ноги — только на монеты без встречных позиций
                arena.ARENA_NAMES.setdefault("relval", "Относительная стоимость (ядро)")
                bots.append(rb)
            if "hedge" in self.target_w:
                # 04.12 бета-хедж книги: BTC-перп против чистой беты книги, коридор BETA_HEDGE_BAND (betahedge.py)
                from . import arena, betahedge
                hb = betahedge.BetaHedgeBot()
                hb.eng = self
                arena.ARENA_NAMES.setdefault("hedge", "Бета-хедж книги (ядро)")
                bots.append(hb)
            return bots
        return [LadderBot(cfg.coins, two_sided=ts),
                GridBot(cfg.coins, two_sided=ts and os.getenv("CRYPTO_GRID_SHORT", "on") != "off",
                        stop=float(os.getenv("GRID_STOP", "0"))),
                BreakoutBot(cfg.coins, two_sided=ts), TrendBot.speed_from_env(TrendBot(cfg.trend_coins, be_atr=float(os.getenv("TREND_BE_ATR", "0"))))]

    def _school_init(self) -> None:
        """03.12 учебный кошелёк (toolkit.py, решение Станислава): доля SCHOOL_SHARE основного демо-счёта, свои рукава
        sch_*, мозг включает стратегии кошелька по режиму. Только основной счёт v2; SCHOOL=off — как было."""
        from . import toolkit
        if not self.v2 or hasattr(self, "arena_names") or not toolkit.on():
            return
        sb = [b for b in toolkit.make_bots(toolkit.coins_default(self.cfg)) if b.name not in self.account.sleeves]
        if not sb:
            return
        from .paper import Sleeve
        S = toolkit.share()
        for s in self.account.sleeves.values():          # новый счёт: доля кошелька сразу; после load() — 0 (см. load)
            s.capital *= (1 - S)
        for b in sb:
            self.account.sleeves[b.name] = Sleeve(self.cfg.paper_capital * S / len(sb))
            self.target_w[b.name] = S / len(sb)
        for b in list(self.target_w):
            if not toolkit.is_school(b):
                self.target_w[b] *= (1 - S)
        self.names = {**self.names, **toolkit.names()}
        self.bots.extend(sb)

    # ---------- контекст для ботов ----------
    def _ctx(self, bot: str | None = None, coin: str | None = None) -> Ctx:
        # 03.12 (пульс 10:00: проход цен 116–400 с, замер: 85% времени — здесь): капитал и объём всего счёта
        # пересчитывались на КАЖДЫЙ вызов бота — у арены сотни рукавов × монеты × боты на каждую свечу. Внутри
        # прохода ботов по одной свече цены не меняются, поэтому считаем один раз и заново — только после сделки.
        memo = getattr(self, "_room_memo", None)
        rev = getattr(self.account, "rev", None)
        if memo is not None and rev is not None and memo[0] == rev:
            room = memo[1]
        else:
            eq = self.account.equity(self.prices) if self.prices else self.cfg.paper_capital
            from . import riskdial                 # 04.12 владелец валовой — riskdial (было скрытое 1,25 × плечо)
            room = self.account.notional(self.prices) < riskdial.gross_cap_usd(self, eq)
            if memo is not None:
                self._room_memo = (rev, room)
        ok = (not self.paused and not self.stale and room
              and (bot is None or not pauses.blocks(self, bot))
              and (bot is None or not bot.startswith("sch_") or self._school_has_share(bot))
              and (bot is None or bot.startswith("sch_") or not self._core_book_off(bot, coin))
              and (bot is None or not self._book_full_now(bot))
              and (coin is None or not self._crash_blocked(coin)))
        # 05.12 режим обучения, дневной лимит −10% («да» Станислава 10:00 UTC): лесенка дня — фактический убыток
        # за сутки −5% → новые входы ×0,5, −7,5% → ×0,25 (learning.day_size_k); выходы и стопы не трогает
        return Ctx(self.account, self.prices, self.mult * getattr(self, "day_k", 1.0), ok, self.now)

    def _crash_blocked(self, coin: str) -> bool:
        """Блок монеты после аварии −20% за час (04.12 Станислав: «да» на замену паузы условием). Снимается раньше
        24 ч, когда прошёл хотя бы час, волатильность вернулась к норме (размах последнего часа ≤ 2× медианы
        размаха за 48 ч до аварии) и у монеты нет скам-флага (scamguard 0). 24 ч — только потолок."""
        until = self.blocked.get(coin, 0)
        if until <= self.now:
            return False
        if until - 24 * 3600 + 3600 > self.now:
            return True
        h = self.hist.get(coin) or []
        if len(h) < 30:
            return True
        rng = [(b.high - b.low) / b.close for b in h[-50:-2] if b.close]
        if not rng:
            return True
        med = sorted(rng)[len(rng) // 2]
        last = h[-1]
        if not last.close or (last.high - last.low) / last.close > 2 * med:
            return True
        try:
            from . import scamguard
            if scamguard.level(coin, now=self.now)[0] > 0:
                return True
        except Exception:  # noqa: BLE001 — нет данных о скаме: ждём потолок, как раньше
            return True
        self.blocked[coin] = self.now
        self.events.append(f"✅ {coin}: после аварии волатильность вернулась к норме, скам-флага нет — блок снят.")
        return False

    def _school_has_share(self, bot: str) -> bool:
        """04.12 чекап 06:30 NY (58 из 58 отказов, 29 — «учебный рукав без доли»): рукав кошелька без капитала не
        шлёт заявок, которые мозг заведомо отклонит; выходы и стопы работают как прежде (can_open — только входы)."""
        sl = self.account.sleeves.get(bot)
        return sl is None or sl.capital > 1e-9

    BOOK_FULL_S = 600

    def _book_full_now(self, bot: str) -> bool:
        """04.12 Р-22: мозг ответил «нет места для риска» — книга бота исчерпана. До освобождения риска (выход, стоп)
        или 10 минут (растёт капитал, меняется лимит счёта) бот новых заявок не шлёт; выходы работают."""
        bf = self.__dict__.get("_book_full")
        if not bf or bot not in bf:
            return False
        r0, t0 = bf[bot]
        try:
            from .pilot import open_risk
            if (self.now or 0) - t0 >= self.BOOK_FULL_S or open_risk(self, bot) < r0 - 1e-6:
                del bf[bot]
                return False
        except Exception:  # noqa: BLE001
            del bf[bot]
            return False
        return True

    def _core_book_off(self, bot: str, coin: str | None) -> bool:
        """04.12 чекап 07:20 NY (grid: «книга режимов» ×30 за полчаса, 0 одобрено): бот ядра, которого книга режимов
        в этом режиме не пускает (и мозг не отменит это ни правом bot_on, ни учебной ставкой), заявок не шлёт —
        это шум и ложные «мозг отклонил N из N». Выходы и стопы работают (can_open — только входы). Только основной."""
        if hasattr(self, "arena_names") or not getattr(self, "v2", False):
            return False
        try:
            from . import regime_book
            rb = regime_book.refuse(self, bot, coin, 0.0)
            if not rb.startswith("книга режимов"):
                return False
            from . import fastmode, rights
            rg = rights.get(self) if rights.enabled() else None
            if rg is not None and rg.active(self.now or 0, "bot_on", bot):
                return False
            if rb.startswith("книга режимов: рынок —") and fastmode.applies(self, bot):
                return False
            return True
        except Exception:  # noqa: BLE001 — проверка шума не должна мешать торговле
            return False

    # ---------- данные ----------
    def seed_history(self, coin: str, hourly: list[Bar]) -> None:
        with self.lock:
            self.hist[coin] = hourly[-HIST_HOURS:]
            if hourly:
                self.prices[coin] = hourly[-1].close
                self.now = max(self.now, hourly[-1].t + 3600)
                for bot in self.bots:
                    if coin in bot.coins:
                        self._safe(bot, "on_hour", coin, self.hist[coin])

    def warm_cold(self, coin: str) -> list[str]:
        """05.12 (Центр, чекап 09:00 NY: пирамида из #534 час стояла без заявок). Корень: при продолжении счёта история
        ставится без on_hour (seed_history — только для нового счёта), поэтому НОВЫЙ бот (или монета, у которой бот
        ещё не считал индикаторы) ждал до часа закрытия ближайшей свечи — после каждой заливки нового рукава.
        Класс: любой бот без состояния по монете. Прогрев — on_hour по уже закрытой истории с can_open=False
        (входы на старом часе не открываются, только индикаторы). Боты с позицией по монете не трогаются."""
        warmed: list[str] = []
        with self.lock:
            h = self.hist.get(coin) or []
            if not h:
                return warmed
            for bot in self.bots:
                st = getattr(bot, "st", None)
                if coin not in bot.coins or not isinstance(st, dict) or st.get(coin):
                    continue
                sl = self.account.sleeves.get(bot.name)
                p = sl.positions.get(coin) if sl else None
                if p is not None and getattr(p, "qty", 0):
                    continue
                self._safe(bot, "on_hour", coin, h, can_open=False)
                warmed.append(bot.name)
        return warmed

    def _safe(self, bot, method: str, coin: str, data, can_open: bool | None = None) -> None:
        """Сбой кода одного бота не останавливает остальных (принцип 29.11: боты не мешают друг другу).
        Ошибка — в журнал и дежурному; три ошибки подряд — этот бот на паузу с тревогой, остальные торгуют.
        04.12: по TradFi-монете бот видит СВОЙ режим инструмента (tradfi.own_regime), а не режим крипты: отдел режима
        (desk) и поворот рынка (mkt_override) на время вызова подменяются и сразу возвращаются (_own_market)."""
        own = self._own_market(bot, coin)
        try:
            ctx = self._ctx(bot.name, coin)
            if can_open is not None:
                ctx.can_open = ctx.can_open and can_open
            getattr(bot, method)(coin, data, ctx)
            if self.bot_errors.get(bot.name):
                self.bot_errors[bot.name] = 0
        except Exception as e:  # noqa: BLE001
            from . import watchdog
            watchdog.note_error(f"бот {bot.name}")
            n = self.bot_errors[bot.name] = self.bot_errors.get(bot.name, 0) + 1
            print(f"bot {bot.name} {method} {coin} error #{n}: {type(e).__name__}: {e}", flush=True)
            if n == 3 and bot.name not in self.bot_paused:
                # стопы живут в коде бота: сломанный бот их не ведёт, поэтому его позиции закрываем сразу
                self.bot_paused[bot.name] = f"сбой кода: {type(e).__name__}"
                sl = self.account.sleeves.get(bot.name)
                for c, p in list(sl.positions.items()) if sl else []:
                    if p.qty and c in self.prices:
                        self.account.close(bot.name, c, self.prices[c], "сбой кода бота: позиция закрыта для защиты")
                        if isinstance(getattr(bot, "st", None), dict):
                            bot.st[c] = {}
                self.events.append(f"⚠️ {self.names.get(bot.name, bot.name)}: три ошибки кода подряд "
                                   f"({type(e).__name__}). Его позиции закрыты (без кода бота стопы не работают), "
                                   f"бот на паузе, остальные торгуют дальше. Разберёт Центр.")
        finally:
            if own is not None:
                bot.desk, bot.mkt_override = own

    def _own_market(self, bot, coin: str):
        """TradFi-монета: подставить боту режим её собственного рынка. Вернуть прежние (desk, mkt_override) или None.
        Корень ошибки 04.12: режим крипты раздавался золоту/нефти/валюте/индексам. Сторож — tests/test_tradfi_regime.py."""
        tf = self.__dict__.setdefault("_tf_memo", {})
        is_tf = tf.get(coin)
        if is_tf is None:
            from . import tradfi
            is_tf = tf[coin] = tradfi.is_tradfi(coin)
        if not is_tf:
            return None
        from . import tradfi
        from .strategies import GridBot
        if getattr(self, "arena_names", None) is not None and isinstance(bot, GridBot):
            # 05.12: сетка арены на валюте — шаг от ATR инструмента (2% по валюте простаивал), сторона — свой режим
            st = tradfi.atr_step(coin, self.hist.get(coin) or [], getattr(bot, "step", 0.0))
            if st:
                bot.__dict__.setdefault("coin_step", {})[coin] = st
        desk, mo = getattr(bot, "desk", None), getattr(bot, "mkt_override", 0)
        if desk is None and not mo:
            return None
        if desk is not None:
            bot.desk = tradfi.own_regime(coin, self.hist.get(coin) or [])
        bot.mkt_override = 0
        return desk, mo

    def on_bar(self, coin: str, bar: Bar, seconds: int) -> None:
        """Подать закрытую свечу длиной seconds (60 в живом режиме, 3600 в бэктесте)."""
        with self.lock:
            self.now = bar.t + seconds
            self.prices[coin] = bar.close
            self.bar_now[coin] = bar
            self._watch_move(coin, bar)
            self._room_memo = (None, None)          # кэш «есть ли место» только на проход ботов по этой свече
            try:
                for bot in self.bots:
                    if coin in bot.coins:
                        self._safe(bot, "on_bar", coin, bar)
            finally:
                self._room_memo = None
            self._loss_cap(coin, bar)
            self._trail(coin, bar)
            if getattr(self, "v2", False) and getattr(self, "arena_names", None) is None:
                try:                              # 04.12 сетка в шоке: жизнь лота, быстрый выход, шаг шире
                    from . import regime_book
                    regime_book.shock_keeper(self, coin, bar, seconds)
                except Exception as e:  # noqa: BLE001 — не мешает торговле
                    print(f"shock keeper error: {type(e).__name__}: {e}", flush=True)
            if getattr(self, "pilot", None) is not None:
                try:
                    self.pilot.on_bar(self, coin, bar)
                except Exception as e:  # noqa: BLE001 — ведущий не должен мешать торговле
                    print(f"pilot error: {type(e).__name__}: {e}", flush=True)
            if getattr(self, "fan", None) is not None:
                try:
                    self.fan.on_bar(self, coin, bar)
                except Exception as e:  # noqa: BLE001 — веер вариантов не мешает торговле
                    print(f"fan error: {type(e).__name__}: {e}", flush=True)
            if coin == "BTC":                     # 04.12 нейтральная книга не держит голую ногу (factor.orphans)
                try:
                    from . import factor
                    factor.dust(self)
                    factor.orphans(self)
                except Exception as e:  # noqa: BLE001 — защита не мешает торговле
                    print(f"factor error: {type(e).__name__}: {e}", flush=True)
            hb = self.cur[coin]
            hstart = bar.t - bar.t % 3600
            if hb is not None and hb.t != hstart:   # пропущены минуты на стыке часов: закрываем прошлый час
                self._close_hour(coin, hb)
                hb = None
            if hb is None:
                hb = Bar(hstart, bar.open, bar.high, bar.low, bar.close)
            else:
                hb = Bar(hb.t, hb.open, max(hb.high, bar.high), min(hb.low, bar.low), bar.close)
            self.cur[coin] = hb
            if self.now % 3600 == 0:              # час закрылся
                self._close_hour(coin, hb)
            for keeper in (getattr(self, "pilot", None), getattr(self, "effbook", None)):
                if keeper is not None:            # 03.12: отложенная запись больших файлов (не на каждую сделку)
                    try:
                        keeper.flush()
                    except Exception as e:  # noqa: BLE001
                        print(f"state flush error: {type(e).__name__}: {e}", flush=True)

    # 1.12.2026 «цена ошибки должна быть малой» (Станислав): предохранитель позиции. Если убыток одной позиции бота
    # дошёл до loss_cap счёта, позиция закрывается на этом уровне, что бы ни думал сам бот. По умолчанию выключен
    # (loss_cap=0): основной портфель не меняется до «да» Станислава. Арена меряет копии с предохранителем.
    loss_cap_sleeve = False          # True на арене: «счёт» — свои $10 000 бота, а не весь портфель

    def _loss_cap(self, coin: str, bar: Bar) -> None:
        for bot in self.bots:
            cap = getattr(bot, "loss_cap", 0.0)
            if not cap or coin not in bot.coins:
                continue
            sl = self.account.sleeves.get(bot.name)
            p = sl.pos(coin) if sl else None
            if not p or not p.qty:
                continue
            base = sl.equity(self.prices) if self.loss_cap_sleeve else self.account.equity(self.prices)
            if base <= 0:
                continue
            level = p.avg - cap * base / p.qty                 # цена, где убыток позиции = cap счёта
            worst = bar.low if p.qty > 0 else bar.high
            if (worst - level) * p.qty > 0:
                continue
            px = min(max(level, bar.low), bar.high)            # гэп за уровень — по худшей цене свечи
            self.account.close(bot.name, coin, px, f"предохранитель: убыток позиции дошёл до {cap:.1%} счёта")
            if isinstance(getattr(bot, "st", None), dict):
                bot.st[coin] = {}

    def _trail(self, coin: str, bar: Bar) -> None:
        """Подтягивающийся стоп (1.12, арена): когда позиция ушла в плюс хотя бы на 1 часовой диапазон (ATR 14 ч),
        стоп идёт за лучшей ценой на расстоянии trail_atr диапазонов и только подтягивается, назад не отходит."""
        tr = self.__dict__.setdefault("_trail_best", {})
        for bot in self.bots:
            n = getattr(bot, "trail_atr", 0.0)
            g = getattr(bot, "guard_be", 0.0)
            if not (n or g) or coin not in bot.coins:
                continue
            sl = self.account.sleeves.get(bot.name)
            p = sl.pos(coin) if sl else None
            k = (bot.name, coin)
            if not p or not p.qty:
                tr.pop(k, None)
                continue
            h = self.hist.get(coin) or []
            if len(h) < 14:
                continue
            atr = sum(b.high - b.low for b in h[-14:]) / 14
            s = 1 if p.qty > 0 else -1
            prev = tr.get(k)
            if prev is None or prev[0] != s or prev[2] != p.avg:
                prev = (s, p.avg, p.avg)                    # (сторона, лучшая цена, цена входа) — новая позиция
            best = max(prev[1], bar.high) if s > 0 else min(prev[1], bar.low)
            tr[k] = (s, best, p.avg)
            gain = (best - p.avg) * s
            levels = []
            if n and gain >= atr:                           # подтягивающийся стоп: после хода в плюс на 1 диапазон
                levels.append((best - s * n * atr, f"подтягивающийся стоп {n:g} диапазона от лучшей цены"))
            if g and gain >= g * atr:                       # 1.12 надзор: был в плюсе — в минус не отдаём
                levels.append((p.avg * (1 + s * 0.002),
                               f"надзор: позиция была в плюсе {gain / p.avg:+.1%}, стоп в безубыток (вход + комиссии)"))
            if not levels:
                continue                                    # ещё не в плюсе — работает стоп самого бота
            level, why = max(levels, key=lambda x: x[0] * s)    # ближний к цене (защищает больше)
            if (bar.close - level) * s <= 0:
                self.account.close(bot.name, coin, bar.close, why)
                tr.pop(k, None)
                if isinstance(getattr(bot, "st", None), dict):
                    bot.st[coin] = {}

    def _close_hour(self, coin: str, hb: Bar) -> None:
        h = self.hist[coin]
        if h and h[-1].t >= hb.t:                 # этот час уже есть (догрузка истории при старте взяла незакрытый час)
            if h[-1].t == hb.t:
                h[-1] = hb                         # заменяем незаконченную свечу закрытой, без повтора часа
            else:
                return                             # свеча из прошлого — не трогаем историю
        else:
            h.append(hb)
        del self.hist[coin][:-HIST_HOURS]
        self.cur[coin] = None
        if hb.close / hb.open - 1 <= -self.cfg.crash_1h:
            for bot in self.bots:
                if coin in bot.coins:
                    self.account.close(bot.name, coin, hb.close, "АВАРИЯ: монета −20% за час")
                    bot.st[coin] = {}
            self.blocked[coin] = self.now + 24 * 3600
            self.events.append(f"🚨 {coin} упала на {hb.close / hb.open - 1:.0%} за час. Позиции по ней закрыты, "
                               f"монета заблокирована до нормы волатильности (не дольше 24 ч, без скам-флага).")
        for bot in self.bots:
            if coin in bot.coins:
                self._safe(bot, "on_hour", coin, self.hist[coin])

    # ---------- мозг: вызывать после свечей всех монет за отрезок ----------
    def _scen_actions(self) -> None:
        """Боты с scen_risk раз в час спрашивают сценарный риск-офис по каждой своей позиции и слушаются его:
        «закрыть» и «развернуть» — позиция закрывается (новую сторону бот откроет сам, если его правила скажут),
        «урезать» — половина позиции, не чаще раза в сутки на позицию."""
        bots = [b for b in self.bots if getattr(b, "scen_risk", False)]
        if not bots:
            return
        from . import scenarios
        sc = scenarios.get(self)
        if sc is None:
            return
        cut = self.__dict__.setdefault("_scen_cut", {})
        for b in bots:
            sl = self.account.sleeves.get(b.name)
            if sl is None:
                continue
            base = sl.equity(self.prices) if self.loss_cap_sleeve else self.account.equity(self.prices)
            for c, p in list(sl.positions.items()):
                px = self.prices.get(c)
                if not p.qty or not px:
                    continue
                try:
                    stop = b.guard_stop(c, p.qty)
                except Exception:  # noqa: BLE001
                    stop = None
                a = scenarios.actions(sc, c, p.qty, px, base, stop)
                if not a or a["совет"] == "держать":
                    continue
                why = (f"сценарии: «{a['совет']}» (закрыть лучше в {a['закрыть']['better']:.0%} путей, "
                       f"худшие 5% держать {a['держать']['worst']:+.1%} счёта)")
                if a["совет"] in ("закрыть", "развернуть"):
                    self.account.close(b.name, c, px, why)
                    if isinstance(getattr(b, "st", None), dict):
                        b.st[c] = {}
                elif self.now - cut.get((b.name, c), -1e18) >= 86400:
                    cut[(b.name, c)] = self.now
                    self.account.fill(b.name, c, -p.qty / 2, px, False, why)

    ADAPT_REG = (72, 24)          # быстрый режим: средняя 72 часа и цена сутки назад
    ADAPT_SHARE = 0.6
    ADAPT_TRAIL = 3.0
    ADAPT_DD_HALF = 0.04
    ADAPT_CONFIRM_H = 24

    def market_turn(self, upto: int = 0) -> tuple[int, str]:
        """Ширина рынка: BTC и не меньше 60% монет в одну сторону по быстрому режиму. upto=1 — час назад."""
        ma_h, back = self.ADAPT_REG
        regs = {}
        for c, h in self.hist.items():
            hh = h[:len(h) - upto] if upto else h
            if len(hh) > ma_h:
                px = hh[-1].close
                ma = sum(b.close for b in hh[-ma_h:]) / ma_h
                ago = hh[-1 - back].close
                # монета «растёт»: выше средней за 72 ч и выше, чем сутки назад (без ожидания наклона средней)
                regs[c] = 1 if px > ma and px > ago else (-1 if px < ma and px < ago else 0)
        b = regs.get("BTC", 0)
        if not b or not regs:
            return 0, ""
        share = sum(1 for r in regs.values() if r == b) / len(regs)
        if share < self.ADAPT_SHARE:
            return 0, ""
        if b > 0:
            return b, f"BTC и {share:.0%} монет растут (выше средней за 72 ч и выше, чем сутки назад)"
        return b, f"BTC и {share:.0%} монет падают (ниже средней за 72 ч и ниже, чем сутки назад)"

    def _main_adapt(self) -> None:
        """01.12 решение Станислава. Раз в час: если рынок повернул и держится так 2 часа подряд — все боты берут
        сторону рынка, позиции против рынка закрываются, новые входы против рынка мозг не пускает.
        Подтягивающийся стоп у всех ботов. Половинный размер, пока счёт ниже −4% от пика (в мозге)."""
        if not self.adapt:
            return
        for b in self.bots:
            if not getattr(b, "trail_atr", 0):
                b.trail_atr = self.ADAPT_TRAIL
        now_s, why = self.market_turn()
        # 01.12 вечер: подтверждение 2 часа на истории давало пилу на боковике (хуже в 5 из 6 окон) — до стратегии v2
        # поворот считается подтверждённым, только если держится ADAPT_CONFIRM_H часов подряд
        s = now_s if now_s and all(self.market_turn(k)[0] == now_s for k in range(1, self.ADAPT_CONFIRM_H)) else 0
        if s != self.mkt:
            self.events.append(("🧭 Рынок повернул: " + why + f". Боты берут сторону {'лонг' if s > 0 else 'шорт'}, "
                                "позиции против рынка закрываю.") if s else
                               "🧭 Поворота рынка больше нет: боты снова работают по своему режиму.")
        self.mkt, self.mkt_why = s, why if s else ""
        for b in self.bots:
            b.mkt_override = s
        if not s:
            return
        from . import tradfi
        for b in self.bots:
            sl = self.account.sleeves.get(b.name)
            for c, p in list(sl.positions.items()) if sl else []:
                px = self.prices.get(c)
                if p.qty and px and (p.qty > 0) != (s > 0) and tradfi.market_of(c) == "crypto":   # 04.12: поворот крипты
                    self.account.close(b.name, c, px, f"рынок повернул ({why}): закрываю позицию против рынка")
                    if isinstance(getattr(b, "st", None), dict):
                        b.st[c] = {}

    # ---------- стратегия v2 (01.12) ----------
    def _desk_follow(self) -> None:
        """Арена (01.12, «единая система»): копии ботов v2 слушают ТОТ ЖЕ отдел режима рынка, что основной счёт
        (arena.main — основной движок, его ставит run_crypto.py). Без основного (прогоны, тесты) — свой отдел режима
        по тем же правилам."""
        mine = [b for b in self.bots if b.desk is not None]
        if not mine:
            return
        main = getattr(self, "main", None)
        src = getattr(main, "desk", None) if main is not None and getattr(main, "v2", False) else None
        if src is None or src.t is None:
            fresh = self.desk.t is None
            self.desk.update(self._closed_hist(), self.desk_coins())
            if fresh and self.desk.t is not None:
                d = self.desk
                d.state = 1 if d.score >= d.up_th else (-1 if d.score <= -d.up_th else 0)
            src = self.desk
        for b in mine:
            b.desk = src.state
        self._desk_sweep()

    def _desk_sweep(self) -> None:
        """04.12 Т-822 (лонг сетки BNB 33 ч в падении, −7,05%): выход по смене режима ждал часа своей монеты — бот
        проверял режим в своём on_hour, а отдел режима пересчитывается после закрытия часа BTC, иногда уже после
        этого. Теперь сразу после пересчёта режима закрываются позиции против него у всех ботов, чьё правило —
        «против режима рынка закрыть»: пробой, сетка (GRID_DESK_CLOSE), лесенка (LADDER_DESK_CLOSE). Только крипта
        (у TradFi свой режим), только направленный режим; односторонние копии (side) не трогаются. DESK_SWEEP=off."""
        st = getattr(self.desk, "state", 0) if getattr(self, "v2", False) else 0
        if not getattr(self, "v2", False):
            st = next((b.desk for b in self.bots if b.desk), 0)
        if not st or os.getenv("DESK_SWEEP", "on").lower() in ("off", "no", "0", "false"):
            return
        from . import tradfi
        from .strategies import BreakoutBot, GridBot, LadderBot

        def rule(b) -> str:
            if getattr(b, "desk", None) is None or getattr(b, "side", 0):
                return ""
            if isinstance(b, BreakoutBot):
                return "пробой"
            if isinstance(b, GridBot) and os.getenv("GRID_DESK_CLOSE", "off").lower() in ("on", "yes", "1"):
                return "сетка"
            if isinstance(b, LadderBot) and os.getenv("LADDER_DESK_CLOSE", "on").lower() in ("on", "yes", "1"):
                return "лесенка"
            return ""
        for b in self.bots:
            r = rule(b)
            sl = self.account.sleeves.get(b.name) if r else None
            for c, p in list(sl.positions.items()) if sl else []:
                px = self.prices.get(c)
                if not p.qty or not px or (p.qty > 0) == (st > 0) or tradfi.market_of(c) != "crypto":
                    continue
                self.account.close(b.name, c, px, f"{r}: режим рынка — {'рост' if st > 0 else 'падение'}, "
                                                  "закрываю позицию против режима сразу после смены режима")
                if isinstance(getattr(b, "st", None), dict) and isinstance(b.st.get(c), dict):
                    if r == "сетка":
                        b.st[c]["lots"] = []
                        b.st[c].pop("nb", None)
                    elif r == "лесенка":
                        cu = b.st[c].get("cool_until", 0)
                        b.st[c].clear()
                        b.st[c]["cool_until"] = cu

    def _closed_hist(self) -> dict:
        """03.12 (errors.csv): только закрытые часы. При запуске догрузка истории берёт незакрытый час; отдел режима
        засчитывал его, а закрытая свеча того же часа приходила с тем же временем и уже не пересчитывалась —
        терялся час подтверждения. Незакрытую последнюю свечу отдел теперь не видит."""
        now = self.now or 0
        if not now:
            return self.hist
        return {c: (h[:-1] if h and h[-1].t + 3600 > now else h) for c, h in self.hist.items()}

    def _desk_due(self) -> bool:
        """Есть закрытый час BTC новее последнего учтённого отделом режима."""
        h = self.hist.get("BTC") or []
        now = self.now or 0
        if not h:
            return False
        last = h[-1].t if h[-1].t + 3600 <= now or not now else (h[-2].t if len(h) > 1 else None)
        return last is not None and last > self.desk.t

    def _desk_catchup(self) -> bool:
        """03.12: отдел режима догоняет пропущенные закрытые часы (перезапуск службы, простой процесса) — каждый час
        засчитывается по своей свече, подтверждение не теряется и не ждёт часами после старта. Не больше 48 часов."""
        import bisect
        H = self._closed_hist()
        btc = H.get("BTC") or []
        d = self.desk
        changed = False
        if d.t is not None and btc:
            missed = [b.t for b in btc if b.t > d.t][-48:]
            if len(missed) > 1:
                ts = {c: [x.t for x in h] for c, h in H.items()}
                for t in missed[:-1]:
                    sub = {c: h[:bisect.bisect_right(ts[c], t)] for c, h in H.items()}
                    changed = d.update(sub, self.desk_coins()) or changed
        return d.update(H, self.desk_coins(), ext=self._desk_ext()) or changed

    def desk_coins(self) -> list[str]:
        """Монеты для отдела режима крипты: только крипта (золото, валюта, нефть — свой режим, ширину крипты не меняют)."""
        from . import tradfi
        return [c for c in self.all_coins if tradfi.market_of(c) == "crypto"]

    def _desk_ext(self) -> dict | None:
        """Г-2: последний снимок деривативов (insight.d: DVOL, фандинг, открытый интерес) для широкого режима.
        Снимок берётся раз в час в своём потоке; нет его или старше 3 ч — голоса деривативов «без данных»."""
        ins = getattr(self, "insight", None)
        d = getattr(ins, "d", None) if ins is not None else None
        return d if isinstance(d, dict) and d else None

    def _v2_hour(self) -> None:
        """Раз в час: отдел режима рынка пересчитывает режим, боты получают его; при первом запуске v2 —
        чистый старт (позиции v1 закрываются, капитал по новым долям)."""
        if not self.v2:
            self._desk_follow()
            return
        if not self.v2_migrated:
            self._v2_migrate()
        fresh = self.desk.t is None
        changed = self._desk_catchup()
        if self.persist and self.desk.t is not None:   # 03.12: точность режима прогноз → факт каждый час
            try:
                from . import regime_score
                btc = self.hist.get("BTC") or []
                regime_score.record(self.cfg.state_dir, self.desk.t, self.desk.state, self.desk.score,
                                    next((b.close for b in reversed(btc) if b.t == self.desk.t), 0.0))
                regime_score.save(self.cfg.state_dir, float(self.now or 0), desk=self.desk)
            except Exception as e:  # noqa: BLE001
                print(f"regime_score error: {type(e).__name__}: {e}", flush=True)
            try:                                         # Б-2/Д-3: доли по свежей результативности, двойник
                from . import booktilt
                booktilt.hour(self)
            except Exception as e:  # noqa: BLE001
                print(f"booktilt error: {type(e).__name__}: {e}", flush=True)
        if fresh and self.desk.t is not None:
            # первый расчёт: не ждём суток подтверждения, берём режим по текущему счёту голосов
            d = self.desk
            from .regime_desk import EXT_TH, votes_mode
            rb = 1 if d.score >= d.up_th else (-1 if d.score <= -d.up_th else 0)
            re_ = 1 if d.score_ext >= EXT_TH else (-1 if d.score_ext <= -EXT_TH else 0)
            d.state, d.alt_state = (re_, rb) if votes_mode() == "ext" else (rb, re_)
            d.since, d.cand, d.cand_n = self.now, d.state, 0
            d.alt_cand, d.alt_n = d.alt_state, 0
            self.events.append("🧭 Отдел режима рынка запущен. " + d.text())
        elif changed:
            self.events.append("🧭 Смена режима рынка. " + self.desk.text())
        for b in self.bots:
            if b.desk is not None:
                b.desk = self.desk.state
        self._desk_sweep()
        try:
            from . import toolkit                # 03.12 учебный кошелёк: пик и предохранитель −10% кошелька
            ev = toolkit.tick(self)
            if ev:
                self.events.append(ev)
        except Exception as e:  # noqa: BLE001 — кошелёк не должен мешать ядру
            print(f"school tick error: {type(e).__name__}: {e}", flush=True)
        if not hasattr(self, "arena_names"):
            try:
                from .. import kb                # 03.12 база трейдера: какая ситуация на рынке (раз в час, только знание)
                kb.note_main(self)
            except Exception as e:  # noqa: BLE001 — база знаний не должна мешать торговле
                print(f"kb error: {type(e).__name__}: {e}", flush=True)
        if not hasattr(self, "arena_names"):
            try:
                from . import mind               # 05.12: мозг думает о рынке целиком — сильный тренд → разгон
                ev = mind.think(self)
                if ev:
                    self.events.append(ev)
            except Exception as e:  # noqa: BLE001 — мысль не должна мешать торговле
                print(f"mind error: {type(e).__name__}: {e}", flush=True)
        self._book_alloc()
        if self.shadows is not None:
            rec = self.shadows.recommend_h() if self.fast_guard_base else None
            if os.getenv("FAST_GUARD_AUTO", "on").lower() in ("off", "no", "0"):
                rec = None
            want = rec or self.fast_guard_base
            if want != self.fast_guard_h:
                self.events.append(f"👥 Быстрая ступень теперь через {want} ч (было {self.fast_guard_h} ч): "
                                   + ("так говорит статистика теней разворота." if rec else
                                      "статистика теней больше не подтверждает другое время, вернул настройку."))
                self.fast_guard_h = want
        self._fast_guard()
        if self.shadows is not None:
            try:
                msg = self.shadows.tick(self)
                if msg:
                    self.events.append(msg)
            except Exception as e:  # noqa: BLE001 — тени не должны мешать торговле
                print(f"turn shadows error: {type(e).__name__}: {e}", flush=True)

    def _reflow_check(self) -> None:
        """03.12 «минута — максимум»: каждую минуту смотрим, кого мозг не пускает. Состав сменился — книга режимов
        сразу перекладывает свободный капитал (regime_book.reflow), не дожидаясь часа."""
        from . import regime_book
        if not regime_book.on() or not regime_book.reflow_on():
            return
        bl = self.brain.blocked() if getattr(self, "brain", None) is not None else {}
        bl = {b: w for b, w in bl.items() if not b.startswith("sch_") and b in self.account.sleeves}
        prev = getattr(self, "_reflow_prev", None)
        if prev is not None and set(bl) == set(prev):
            return
        self._reflow_prev = bl
        # 04.12 (Т-727): набор «мозг не пускает» мигал A → B → A каждые несколько минут, и одно и то же сообщение
        # уходило в группу 4 раза за час. Доли пересчитываются как раньше, а сообщение о том же наборе — не чаще раза в час.
        seen = self.__dict__.setdefault("_reflow_said", {})
        key = tuple(sorted(bl))
        now_ = self.now or 0
        quiet = now_ - seen.get(key, -1e18) < 3600
        seen[key] = now_ if not quiet else seen[key]
        if prev is None and not bl:
            return
        self._book_alloc()
        nm = lambda b: self.names.get(b, b)  # noqa: E731
        gone = [b for b in (prev or {}) if b not in bl]
        if bl and not quiet:
            self.events.append("🔀 Перелив доли: мозг не пускает " + ", ".join(f"«{nm(b)}» ({w})" for b, w in bl.items())
                               + f". Их свободный капитал, кроме {regime_book.REFLOW_KEEP:.0%} доли, отдан работающим "
                               "стратегиям режима (не больше 50% каждой).")
        if gone and not quiet:
            self.events.append("🔀 Перелив снят: " + ", ".join(f"«{nm(b)}»" for b in gone)
                               + " снова получает заявки — доля возвращается.")

    def _book_alloc(self) -> None:
        """02.12 книга режимов (regime_book.py, просьба Станислава): раз в час и сразу при смене режима свободный
        капитал (без открытых позиций) переезжает к стратегиям, которые в этом режиме работают. Позиции не трогаем:
        стратегия с уменьшенной долей просто не открывает новых и доводит старые. Только основной счёт."""
        from . import regime_book
        if getattr(self, "arena_names", None) is not None:
            return
        if not regime_book.on():
            return self._v2_lend()
        key = regime_book.main_key(self)
        acc, p = self.account, self.prices
        if not key or not p:
            return
        if self.lent:                               # прежний механизм «доля пробоя у сетки» заменён книгой
            self.lent = 0.0
        w = regime_book.main_weights(key, self)
        sl = {b: s for b, s in acc.sleeves.items() if b in w}
        total = sum(s.equity(p) for s in sl.values())
        if total <= 0:
            return
        give, take = {}, {}
        for b, s in sl.items():
            d = total * w[b] - s.equity(p)
            if d < -1:
                free = max(0.0, s.equity(p) - s.notional(p))
                if free >= 1:
                    give[b] = min(-d, free)
            elif d > 1:
                take[b] = d
        pool, need = sum(give.values()), sum(take.values())
        mv = min(pool, need)
        changed = key != getattr(self, "book_key", "")
        self.book_key = key
        if mv < max(1.0, 0.005 * total):
            return
        for b, g in give.items():
            sl[b].capital -= g * mv / pool
        for b, t in take.items():
            sl[b].capital += t * mv / need
        # 04.12 Т-784 (С1): при «mv ≥ 2%» сообщение повторялось каждый раз, когда закрытие сделки освобождало капитал
        # (4 раза за час одно и то же). В группу — только смена режима; перелив внутри режима — тихо, это штатная работа.
        if changed:
            from .regime_book import REGIME_NAMES
            self.events.append(f"📚 Книга режимов: рынок — {REGIME_NAMES[key]}. ${mv:,.0f} свободного капитала "
                               "переехало к подходящим стратегиям: " + ", ".join(
                                   f"{self.names.get(b, b)} {w[b]:.0%}" for b in w if w[b] > 0) + ".")

    def _v2_lend(self) -> None:
        """01.12 решение Станислава (карточка «Отдать сетке»): в боковике пробой по правилам v2 не входит, и его доля
        стоит без дела. Пока отдел режима видит боковик, свободный капитал пробоя (без открытых позиций) торгует
        сетка; при росте или падении доля возвращается пробою. Только основной счёт; V2_LEND_GRID=off выключает."""
        if (getattr(self, "arena_names", None) is not None
                or os.getenv("V2_LEND_GRID", "on").lower() in ("off", "no", "0")):
            return
        acc, p = self.account, self.prices
        g, bo = acc.sleeves.get("grid"), acc.sleeves.get("breakout")
        if g is None or bo is None or not p:
            return
        if self.desk.state == 0 and not self.lent:
            if any(bo.pos(c).qty for c in list(bo.positions)):
                return                                    # позиции пробоя доводит он сам; одолжим, когда закроет
            amt = bo.equity(p)
            if amt < 1:
                return
            bo.capital -= amt
            g.capital += amt
            self.lent = amt
            self.events.append(f"🔁 Боковик: пробой не входит, его доля ${amt:,.0f} отдана сетке, пока нет тренда "
                               "(решение Станислава 01.12).")
        elif self.desk.state != 0 and self.lent:
            amt = self.lent
            g.capital -= amt
            bo.capital += amt
            self.lent = 0.0
            self.events.append(f"🔁 Режим рынка: {'рост' if self.desk.state > 0 else 'падение'} — доля пробоя "
                               f"${amt:,.0f} вернулась от сетки к пробою.")

    def _fast_guard(self) -> None:
        if not self.fast_guard_h:
            return
        s, why = self.market_turn()
        if s and s != self.desk.state:
            self.fast_n = self.fast_n + 1 if s == self.fast_side else 1
        else:
            self.fast_n = 0
        self.fast_side = s
        on = s if self.fast_n >= self.fast_guard_h else 0
        if on and not self.mkt:
            self.events.append(f"⚡ Быстрая ступень: {why}, {self.fast_n} ч подряд, а режим портфеля — "
                               f"{['падение', 'боковик', 'рост'][self.desk.state + 1]}. "
                               + ("Позиции против рынка урезаю вдвое, новых" if self.fast_cut_on else "Новых позиций")
                               + " против рынка не открываю. Полный переворот — после суток подтверждения.")
        elif self.mkt and not on:
            self.events.append("⚡ Быстрая ступень снята: " + ("режим портфеля догнал рынок." if self.desk.state == self.mkt
                                                               else "поворот рынка не подтвердился."))
            self.fast_cut = []
        self.mkt, self.mkt_why = on, (why if on else "")
        if not on or not self.fast_cut_on:
            return
        for b in self.bots:
            sl = self.account.sleeves.get(b.name)
            for c, p in list(sl.positions.items()) if sl else []:
                px = self.prices.get(c)
                key = f"{b.name}:{c}"
                if not (p.qty and px and (p.qty > 0) != (on > 0)) or key in self.fast_cut:
                    continue
                self.fast_cut.append(key)
                st = b.st.get(c, {}) if isinstance(getattr(b, "st", None), dict) else {}
                lots = st.get("lots")
                if lots:                       # сетка: закрываем дальнюю половину лотов, учёт лотов не ломается
                    d = 1 if p.qty > 0 else -1
                    lots.sort(key=lambda x: x[0] * d)          # худшие (самые дальние от рынка) — первыми
                    k = (len(lots) + 1) // 2
                    q = sum(x[1] for x in lots[:k])
                    del lots[:k]
                    q = min(q, abs(p.qty))
                    self.account.fill(b.name, c, -d * q, px, False, f"быстрая ступень ({why}): половина лотов против рынка")
                    if not lots:
                        st.pop("nb", None)
                else:
                    self.account.fill(b.name, c, -p.qty / 2, px, False, f"быстрая ступень ({why}): половина позиции против рынка")

    def _v2_migrate(self) -> None:
        self.v2_migrated = True
        if not self.prices:
            return
        closed = 0
        names = {b.name for b in self.bots}
        for bname, sl in self.account.sleeves.items():
            if not self.from_v1:
                break                  # позиции открыты уже по v2 (после обнуления/перезапуска) — не трогаем
            for c, p in list(sl.positions.items()):
                if p.qty and c in self.prices:
                    self.account.close(bname, c, self.prices[c], "переход на стратегию v2: чистый старт")
                    closed += 1
        for b in self.bots:
            if self.from_v1:                   # состояние ботов v1 сбрасываем; у v2 — лоты сетки и планы живых позиций
                b.st = {c: {} for c in b.coins}
        msg = self.rebalance()
        self.events.append(f"🆕 Стратегия v2 включена (docs/STRATEGY_V2_RU.md): сетка 50% на {len(self.cfg.grid_coins)} "
                           f"монетах, тренд 30%, пробой 20%, лесенка выключена. Сторону всем даёт отдел режима рынка. "
                           f"Закрыто позиций старой стратегии: {closed}. {msg}")
        _ = names

    def _day_stop(self, eq: float) -> None:
        """v2: дневной стоп. Убыток счёта за UTC-сутки дошёл до DAY_STOP (3%) — тренд и пробой закрываются,
        новых входов нет до конца суток (сетка доводит свои лоты: её выходы работают). Новые сутки — снова в работе."""
        day = self.now // 86400
        if self.dstop_day != day:
            self.dstop_day, self.dstop_eq = day, eq
            self.day_k = 1.0
            if self.paused.startswith("дневной стоп"):
                self.paused = ""
                self.events.append("▶️ Новые сутки: дневной стоп снят, боты снова открывают сделки.")
            return
        # 01.12 аудит «сюрпризов»: при ручной паузе (/pause) дневной стоп молчал — `if self.paused: return`, и открытые
        # позиции могли терять сколько угодно: пауза закрывает только входы. Теперь стоп срабатывает при любой паузе,
        # кроме уже сработавших стопов (дневной, тормоз, kill), один раз за сутки; ручную паузу не снимает.
        if self.dstop_eq:
            from . import learning
            self.day_k = learning.day_size_k(eq / self.dstop_eq - 1)
        if (self.paused.startswith(("дневной стоп", "тормоз", "kill")) or getattr(self, "dstop_hit", None) == day
                or not self.dstop_eq or eq / self.dstop_eq - 1 > -self.day_stop):
            return
        self.dstop_hit = day
        # 01.12 (Станислав: «без стопа не торгуем»): сетка тоже под дневным стопом. Год истории, 4 окна, строгое
        # исполнение: в среднем +2,0 против +0,5%/мес, худшее окно −3,3 против −6,1%. DAY_STOP_GRID=off — как было.
        grid_too = os.getenv("DAY_STOP_GRID", "on").lower() != "off"
        for b in self.bots:
            if b.name != "grid" or grid_too:
                b.close_all(self._ctx(), f"дневной стоп −{self.day_stop:.0%}")
        if not self.paused:
            self.paused = f"дневной стоп: −{self.day_stop:.0%} за сутки"
        self.events.append(f"🛑 Дневной стоп: счёт {eq / self.dstop_eq - 1:.1%} с начала суток (UTC). "
                           + ("Все позиции, включая сетку, закрыты" if grid_too else "Тренд и пробой закрыты")
                           + ", новых входов нет до 00:00 UTC (03:00 Минск)."
                           + ("" if grid_too else " Сетка доводит свои лоты."))

    def _situ_actions(self) -> None:
        """Боты с situ_react раз в час смотрят, какая сейчас ситуация на рынке, и к позициям ПРОТИВ движения
        применяют отработанную по книге реакцию: «урезать» — половина, «закрыть» и «развернуть» — закрыть
        (новую сторону бот откроет по своим правилам). Одна реакция на позицию за ситуацию в сутки."""
        bots = [b for b in self.bots if getattr(b, "situ_react", False)]
        if not bots:
            return
        from . import situations
        if self.persist and self.now - getattr(self, "_situ_loaded", -1e18) >= 6 * 3600:
            self.situ_book = situations.load(self.cfg.state_dir)
            self._situ_loaded = self.now
        book = getattr(self, "situ_book", None) or {}
        kind = situations.current(self.hist)
        row = book.get(kind or "")
        if not row or not row.get("best") or not row["dir"] or row["best"] == "держать":
            return
        d, react = row["dir"], row["best"]
        done = self.__dict__.setdefault("_situ_done", {})
        why = f"книга ситуаций: {row['title']} → «{react}» (случаев {row['n']})"
        for b in bots:
            sl = self.account.sleeves.get(b.name)
            for c, p in list(sl.positions.items()) if sl else []:
                px = self.prices.get(c)
                if not p.qty or not px or (p.qty > 0) == (d > 0):
                    continue
                k = (b.name, c, kind)
                if self.now - done.get(k, -1e18) < 86400:
                    continue
                done[k] = self.now
                if react == "урезать":
                    self.account.fill(b.name, c, -p.qty / 2, px, False, why)
                else:
                    self.account.close(b.name, c, px, why)
                    if isinstance(getattr(b, "st", None), dict):
                        b.st[c] = {}

    def hour_tick(self) -> bool:
        """Начался новый час с прошлого прохода? 01.12 (Д-2, вызов №29): раньше часовые дела (отдел режима, адаптация,
        сценарии) шли только если проход цен кончался ровно на свече :59. Проход по 49 монетам обрабатывает несколько
        минут разом, и последняя свеча часто была :00 или :01 — час пропускался. Теперь — первый проход в новом часе."""
        hr = int(self.now or 0) // 3600
        last = self.__dict__.get("_hook_hour")
        self._hook_hour = hr
        if last is None:
            # 02.12 (Д-2 красный 3.4 ч): процесс убивали в первые минуты часа (09:00, 10:02), после запуска первый проход
            # только запоминал час — отдел режима пропускал 2 часа подряд. Теперь при запуске, если режим старше 2 ч,
            # часовые дела идут сразу.
            desk_t = getattr(getattr(self, "desk", None), "t", None)
            stale = bool(getattr(self, "v2", False)) and desk_t is not None and (self.now or 0) - desk_t >= 2 * 3600
            return int(self.now or 0) % 3600 == 0 or stale
        return hr != last

    def end_of_slice(self, hours: float) -> None:
        with self.lock:
            try:                                 # 04.12 таргет загрузки портфеля (loadtarget.py), раз в проход
                from . import loadtarget
                loadtarget.tick(self)
            except Exception as e:  # noqa: BLE001
                print(f"loadtarget error: {type(e).__name__}: {e}", flush=True)
            self._hour_now = self.hour_tick()
            run_v2 = self._hour_now
            if getattr(self, "v2", False) and self.desk.t is not None:
                # 03.12: отдел режима идёт по закрытой свече BTC, а не по первому проходу часа. Минутные свечи монет
                # приходят в разных проходах: час уже начался, а BTC свой час ещё не закрыл — отдел видел старую
                # свечу, и час подтверждения терялся до следующего часа. Теперь — в первом проходе с новой свечой BTC.
                run_v2 = self._desk_due() or (self._hour_now and (self.now or 0) - self.desk.t >= 3 * 3600)
            elif getattr(self, "v2", False) and not run_v2 and (self.now or 0) - getattr(self, "_desk_try", 0) >= 60:
                # 04.12 (запуск после сброса): отдел режима пуст — считаем сразу, а не на границе часа. Иначе до часа
                # тренд и пробой v2 видели «боковик» (desk.state=0) и молчали в сильном падении BTC.
                self._desk_try = self.now or 0
                run_v2 = True
            if run_v2:
                try:
                    self._v2_hour()
                except Exception as e:  # noqa: BLE001
                    print(f"v2 hour error: {type(e).__name__}: {e}", flush=True)
                try:
                    self._main_adapt()
                except Exception as e:  # noqa: BLE001
                    print(f"main adapt error: {type(e).__name__}: {e}", flush=True)
                try:
                    self._situ_actions()
                except Exception as e:  # noqa: BLE001
                    print(f"situ actions error: {type(e).__name__}: {e}", flush=True)
                try:
                    self._scen_actions()
                except Exception as e:  # noqa: BLE001 — сценарии не должны мешать торговле
                    print(f"scen actions error: {type(e).__name__}: {e}", flush=True)
            if getattr(self, "v2", False) and not hasattr(self, "arena_names"):
                try:
                    self._reflow_check()
                except Exception as e:  # noqa: BLE001 — перелив не должен мешать торговле
                    print(f"reflow check error: {type(e).__name__}: {e}", flush=True)
            if self.persist:                      # стопы, которые сторож отработал, пока бот не отвечал
                from . import sentinel
                try:
                    self.events += sentinel.apply_fills(self)
                except Exception as e:  # noqa: BLE001
                    print(f"guard fills error: {type(e).__name__}: {e}", flush=True)
            p = self.prices
            self.account.charge_funding(p, self.cfg.funding_annual, hours)
            eq = self.account.equity(p)
            if self.day_stop:
                self._day_stop(eq)
                eq = self.account.equity(p)
            self.peak = max(self.peak, eq)
            # 05.12 ddbasis: пик по закрытому капиталу — для мерок размера трендовых рукавов (RISK_DD); закон −20% от пика
            # счёта (self.peak) не меняется
            try:
                from . import ddbasis
                ce = sum(ddbasis.closed_equity(s) for s in self.account.sleeves.values())
                self.peak_closed = max(getattr(self, "peak_closed", 0.0) or min(eq, ce), min(eq, ce))
            except Exception:  # noqa: BLE001
                pass
            dd = eq / self.peak - 1
            self._brake(dd)
            if getattr(self, "crane", None) is not None:
                try:
                    self.events += self.crane.tick(self)
                except Exception as e:  # noqa: BLE001 — защита не должна ронять цикл
                    print(f"crane error: {type(e).__name__}: {e}", flush=True)
            if self.persist and self.now - getattr(self, "_util_t", -1e18) >= UTIL_SNAP_S:
                # 03.12 (вызов №230): снимок загрузки писался раз в час — чекап видел 18% «уже 1.7 ч», когда дозор
                # уже видел 55%. Теперь раз в 5 мин: чекап, дозор и сводки смотрят на одну свежую цифру.
                self._util_t = self.now
                try:
                    from . import utilization          # Mercury 2.0: доля капитала в работе
                    utilization.snapshot(self, self.cfg.state_dir)
                except Exception as e:  # noqa: BLE001
                    print(f"utilization snapshot error: {type(e).__name__}: {e}", flush=True)
            if not self.equity_log or self.now - self.equity_log[-1][0] >= 3600:
                self.equity_log.append((self.now, round(eq, 2)))
                if self.persist:                  # 01.12 снимок бюджета волатильности капсул (budget.py, Д-56)
                    try:
                        from . import budget
                        budget.snapshot(self, self.cfg.state_dir)
                    except Exception as e:  # noqa: BLE001
                        print(f"budget snapshot error: {type(e).__name__}: {e}", flush=True)
                    try:                          # 01.12 чекап: мозг отказывает боту почти во всём — капитал простаивает
                        last = self.__dict__.setdefault("_starve_alert", {})
                        from .oversight import starve_level
                        for b, sh, n, why in ([] if hasattr(self, "arena_names") else self.brain.starved()):
                            # 05.12 методичка тревог (Т-993, Т-1002): законный отказ (закон/мандат по реестру) — не
                            # «части модели противоречат»; застрявший закон ловит надзор «застрял законный отказ».
                            if starve_level(why) == "watch":
                                continue
                            if self.now - last.get(b, -1e18) >= 6 * 3600:
                                last[b] = self.now
                                self.events.append(f"🛡 Риск-офис · капитал простаивает: мозг отказал «{b}» в {sh:.0%} "
                                                   f"заявок за 6 ч ({n} заявок, главная причина — {why}). Части модели "
                                                   f"противоречат друг другу, разбор — Центр.")
                    except Exception as e:  # noqa: BLE001
                        print(f"starve check error: {type(e).__name__}: {e}", flush=True)
                    try:                          # 01.12 ежечасная сверка счёта с журналом исполнений (recon.py, Д-57)
                        from .recon import Recon
                        if getattr(self, "recon", None) is None:
                            self.recon = Recon(self.cfg.state_dir)
                        self.events += self.recon.run(self, float(self.now))[1]
                    except Exception as e:  # noqa: BLE001
                        print(f"recon error: {type(e).__name__}: {e}", flush=True)
                self._tradedb_after()
                if getattr(self, "virtual", None) is not None:
                    try:
                        self.virtual.tick(self.hist, int(self.now or 0))
                    except Exception as e:  # noqa: BLE001
                        print(f"virtual tick error: {e}", flush=True)
                del self.equity_log[:-24 * 400]
            day = self.now // 86400
            if not self.bot_daily or self.bot_daily[-1][0] != day:
                self.bot_daily.append((day, {b: s.equity(p) for b, s in self.account.sleeves.items()}))
                del self.bot_daily[:-400]
                self._bot_month_check()
            if self.last_rebalance is None:
                self.last_rebalance = day
            elif day - self.last_rebalance >= self.cfg.rebalance_days:
                self.events.append(self.rebalance())
                self.last_rebalance = day
            if self.persist and not hasattr(self, "arena_names"):   # 01.12 недельный комитет по капиталу (committee.py)
                try:
                    from . import committee
                    if committee.due(float(self.now), self.cfg.state_dir):
                        self.events.append(committee.meeting(self.cfg.state_dir, float(self.now))[1])
                except Exception as e:  # noqa: BLE001
                    print(f"committee error: {type(e).__name__}: {e}", flush=True)
            if self.persist and not hasattr(self, "arena_names"):   # Mercury 2.0: ежедневный совет модели (daycouncil.py)
                try:
                    from . import daycouncil
                    if daycouncil.due(float(self.now), self.cfg.state_dir):
                        self._digest(daycouncil.run(self.cfg.state_dir, self, float(self.now))[1], "совет модели")
                except Exception as e:  # noqa: BLE001
                    print(f"day council error: {type(e).__name__}: {e}", flush=True)
            if self.persist and not hasattr(self, "arena_names"):   # Mercury 2.0: отдел разведки, 9:00 Минск (scout.py)
                try:
                    from . import scout
                    if int(float(self.now) // 3600) != getattr(self, "_pool_h", None):   # 02.12: карта пула каждый час
                        self._pool_h = int(float(self.now) // 3600)
                        self.scout_pool = scout.pool_scan(self.hist or {}, float(self.now), self.cfg.state_dir)
                    if scout.due(float(self.now), self.cfg.state_dir):
                        from .arena import ARENA_EXTRA_DEFAULT
                        ac = set(self.cfg.coins) | {c.strip().upper() for c in os.getenv(
                            "ARENA_EXTRA_COINS", ARENA_EXTRA_DEFAULT).split(",") if c.strip()}
                        ac |= set(scout.arena_coins(self.cfg.state_dir))
                        txt, qs = scout.run(self.cfg.state_dir, __import__("pathlib").Path(__file__).resolve().parents[2], float(self.now), ac)
                        self._digest(txt, "отдел разведки")
                        from . import feed as _fd   # 02.12: вопросы разведки — Центру (🧠 → очередь Центра), не людям
                        self.events += [("🧠 " + q) if _fd.on() else q for q in qs]
                except Exception as e:  # noqa: BLE001
                    print(f"scout error: {type(e).__name__}: {e}", flush=True)
            if self.now % 86400 >= self.cfg.report_second_utc and self.last_report_day != day:
                book_txt = ""
                try:                              # 01.12 вечерняя книга прибыли: откуда пришёл каждый доллар (pnlbook.py)
                    from . import pnlbook
                    fold = self.cfg.state_dir if self.persist else None
                    prev = getattr(self, "pnl_snap", None) or pnlbook.load_snap(fold)
                    rows, self.pnl_snap = pnlbook.close_day(self, "арена" if hasattr(self, "arena_names") else "основной",
                                                            prev, fold, float(self.now))
                    book_txt = "\n\n" + pnlbook.text(rows, self.names)
                except Exception as e:  # noqa: BLE001
                    print(f"pnl book error: {type(e).__name__}: {e}", flush=True)
                if self.last_report_day is not None:
                    from .assistant import day_trades_text
                    since = datetime.fromtimestamp(self.now - 86400, timezone.utc).isoformat(timespec="seconds")
                    self._card_or_text("📊 Дневной отчёт", "day",
                                       self.report(daily=True) + "\n\n" + day_trades_text(self.cfg.state_dir, since)
                                       + "\n\n" + self.brain.day_summary() + book_txt + self._stocks_block()
                                       + self._fan_block())
                    self.review_due = True
                self.last_report_day = day
                self.day_start_equity = eq
                if self.week_start is None:
                    self.week_start = (day, eq, {b: s.equity(p) for b, s in self.account.sleeves.items()},
                                       {b: (s.wins, s.losses) for b, s in self.account.sleeves.items()})
                elif day - self.week_start[0] >= 7:
                    self._card_or_text("🗓 Недельный разбор", "week", self.weekly_review())
                    self.week_start = (day, eq, {b: s.equity(p) for b, s in self.account.sleeves.items()},
                                       {b: (s.wins, s.losses) for b, s in self.account.sleeves.items()})
            if self.persist:
                self.save()

    def _fan_block(self) -> str:
        """Сводка веера вариантов (fan.py) за живую базу основного и арены — в дневной отчёт."""
        try:
            from . import fan
            out = []
            for d, label in ((self.cfg.state_dir, "основной"), (self.cfg.state_dir / "arena", "арена")):
                rows = fan.load(d)
                if rows:
                    out.append(fan.summary(rows, self.now, label)[0])
            from .twins import v1_line
            v1 = v1_line(self.cfg.state_dir / "arena")
            if v1:
                out.append(v1)
            return ("\n\n" + "\n\n".join(out)) if out else ""
        except Exception as e:  # noqa: BLE001 — сводка не мешает отчёту
            print(f"fan summary error: {type(e).__name__}: {e}", flush=True)
            return ""

    def _brake(self, dd: float) -> None:
        c = self.cfg
        if self.brake_level < 2 and dd <= -c.brake_stop_dd:
            for bot in self.bots:
                bot.close_all(self._ctx(), f"ТОРМОЗ −{c.brake_stop_dd:.0%}")
            self.paused = f"тормоз: просадка {dd:.1%} от пика"
            self.brake_level = 2
            self.events.append(f"🛑 ТОРМОЗ: счёт упал на {dd:.1%} от максимума. Все позиции закрыты, боты на паузе. "
                               f"Перезапуск только командой /resume_all после разбора.")
        elif self.brake_level < 2:
            lvl = 1 if dd <= -c.brake_half_dd else 0
            if lvl != self.brake_level:
                self.events.append(f"⚠️ Просадка {dd:.1%} от максимума: плечо урезано вдвое." if lvl
                                   else f"✅ Просадка меньше {c.brake_half_dd:.0%}: плечо снова {self.lev_target:.1f}x.")
            self.brake_level = lvl
            self.mult = self.lev_target / 2 if lvl else self.lev_target

    def _bot_month_check(self) -> None:
        if len(self.bot_daily) < 31:
            return
        old, new = self.bot_daily[-31][1], self.bot_daily[-1][1]
        for b in new:
            if b in self.bot_paused or old.get(b, 0) <= 0:
                continue
            ch = new[b] / old[b] - 1
            from . import toolkit              # 04.12 класс «база размера ≠ база мерки»: рукав кошелька — от кошелька
            wb = toolkit.base(b, self.account, self.prices)
            if wb:
                ch = (new[b] - old[b]) / wb
            if ch <= -self.cfg.bot_month_stop:
                for bot in self.bots:
                    if bot.name == b:
                        bot.close_all(self._ctx(), f"бот {b}: −{self.cfg.bot_month_stop:.0%} за 30 дней")
                self.bot_paused[b] = f"{ch:.0%} за 30 дней"
                self.events.append(f"⏸ {self.names.get(b, b)} потерял {ch:.0%} за 30 дней: позиции закрыты, бот на паузе. "
                                   f"Разберём вместе; включить: /resume_bot {b}")

    def rebalance(self) -> str:
        """Вернуть доли ботов к целевым: прибыль лидеров уходит отстающим (без угадывания будущего)."""
        with self.lock:
            p = self.prices
            active = {b: s for b, s in self.account.sleeves.items()}
            total = sum(s.equity(p) for s in active.values())
            moves = []
            w = dict(self.target_w)
            from . import regime_book
            if (self.v2 and getattr(self, "arena_names", None) is None and regime_book.on()
                    and regime_book.main_key(self)):
                w = regime_book.main_weights(regime_book.main_key(self), self)   # 02.12: доли по книге режимов
            if self.lent and "grid" in w and "breakout" in w:   # боковик: доля пробоя у сетки (_v2_lend)
                w["grid"], w["breakout"] = w["grid"] + w["breakout"], 0.0
            for b, s in active.items():
                delta = total * w.get(b, 0.0) - s.equity(p)
                s.capital += delta
                if abs(delta) >= 1:
                    moves.append(f"{self.names.get(b, b)} {delta:+,.0f}")
            msg = "🔄 Ребаланс долей: " + (", ".join(moves) if moves else "без изменений")
            return msg

    # ---------- команды ----------
    def pause(self, reason="пауза из Telegram"):
        with self.lock:
            self.paused = reason

    def resume(self) -> str:
        with self.lock:
            if self.brake_level == 2:
                return "Сработал тормоз. Чтобы перезапустить, отправь /resume_all (пик счёта сбросится на текущий)."
            self.paused = ""
            return "▶️ Боты снова открывают сделки."

    def resume_all(self) -> str:
        with self.lock:
            self.paused = ""
            self.brake_level = 0
            self.mult = self.lev_target
            self.peak = self.account.equity(self.prices)
            return f"▶️ Перезапуск после тормоза. Новый пик счёта ${self.peak:,.2f}."

    def resume_bot(self, name: str) -> str:
        with self.lock:
            if name not in self.bot_paused:
                return f"Бот {name} не на паузе. Боты: " + ", ".join(self.names)
            del self.bot_paused[name]
            return f"▶️ {NAMES[name]} снова работает."

    def set_leverage(self, x: float) -> str:
        with self.lock:
            if not 0 < x <= self.cfg.leverage:
                return (f"Можно только от 0 до {self.cfg.leverage:g}x (потолок из настроек). "
                        f"Поднять потолок можно только в .env на сервере.")
            self.lev_target = x
            self.mult = x / 2 if self.brake_level == 1 else x
            return f"Плечо портфеля теперь {x:g}x (новые сделки)."

    def kill(self) -> str:
        """Выключатель (разбор фондов 03.12: один, простой, проверенный учением d_kill_switch).
        Сначала пауза (новые входы не идут ни на миг), потом закрытие ботами, потом добивание ЛЮБЫХ оставшихся
        позиций счёта (капсулы, позиции вне монет бота), потом закрытие остатков на счетах бирж (зеркала)."""
        with self.lock:
            self.paused = "kill из Telegram"
            for bot in self.bots:
                bot.close_all(self._ctx(), "KILL из Telegram")
            left = []
            for b, s in self.account.sleeves.items():
                for c, x in list(s.positions.items()):
                    if not x.qty:
                        continue
                    px = (self.prices or {}).get(c)
                    if px:
                        self.account.close(b, c, px, "KILL из Telegram: добивание")
                    if s.pos(c).qty:
                        left.append(f"{b} {c}")
            mirrors = ""
            m = getattr(self, "mirror", None)
            if m is not None and hasattr(m, "close_all"):
                try:
                    mirrors = f" Биржи: {m.close_all('kill')}."
                except Exception as e:  # noqa: BLE001 — сбой зеркала не отменяет выключатель основного
                    mirrors = f" Биржи: ошибка закрытия {type(e).__name__}: {e}."
            if self.persist:
                self.save()
            if left:
                return ("🛑 Боты на паузе, но НЕ закрыто (нет цены): " + ", ".join(left[:8]) + "." + mirrors
                        + " Повтори /kill, когда цены пойдут.")
            return "🛑 Все позиции закрыты, боты на паузе." + mirrors + " /resume чтобы продолжить."

    # ---------- отчёты ----------
    def _digest(self, text: str, kind: str) -> None:
        """Подробный отчёт: в новом формате группы (feed.py) — в архив дня основного счёта, иначе — в группу."""
        from . import feed
        if not (feed.on() and self.persist):
            self.events.append(text)
            return
        sd = self.cfg.state_dir.parent if hasattr(self, "arena_names") else self.cfg.state_dir
        feed.archive(sd, text, kind, self.now)

    def _card_or_text(self, title: str, period: str, text: str) -> None:
        """Отчёт картинкой-карточкой (цифры, кривая счёта, боты) и подробным текстом следом; без matplotlib — текст."""
        from . import cards, feed
        if period == "day" and feed.on() and self.persist:   # 02.12: итог дня — в вечернем «Разборе дня»
            self._digest(text, title + (" · арена" if hasattr(self, "arena_names") else ""))
            return
        if cards.CARDS and self.persist and cards.available():
            try:
                self.cards.append({"data": cards.snapshot(self, title, period), "text": text})
                return
            except Exception as e:  # noqa: BLE001 — отчёт важнее картинки
                print(f"card snapshot error: {type(e).__name__}: {e}", flush=True)
        self.events.append(text)

    def _head(self, title):
        p = self.prices
        eq = self.account.equity(p)
        cap = self.cfg.paper_capital
        mode = "ЖИВЫЕ ДЕНЬГИ" if self.cfg.live else "БУМАГА"
        return eq, [f"{title} ({mode})",
                    f"Счёт: ${eq:,.2f}  ({eq / cap - 1:+.2%} с начала)",
                    f"Просадка от пика: {eq / self.peak - 1:.1%} | плечо {self.mult:g}x (цель {self.lev_target:g}x) | "
                    f"позиции {self.account.notional(p) / max(eq, 1):.2f}x счёта",
                    f"Пауза: {self.paused}" if self.paused else "Статус: работает"]

    def _stocks_block(self) -> str:
        """Строка про акции в дневной сводке (если боты на акциях включены)."""
        st = getattr(self, "stocks", None)
        if st is None:
            return ""
        try:
            with st.lock:
                return "\n\n📈 Акции (бумага Alpaca)\n" + st.table()
        except Exception as e:  # noqa: BLE001 — сводка крипты не должна падать из-за акций
            return f"\n\n📈 Акции: таблица недоступна ({type(e).__name__})"

    def report(self, daily=False) -> str:
        with self.lock:
            p = self.prices
            eq, lines = self._head("📊 Дневной отчёт" if daily else "📊 Состояние")
            if daily:
                lines.insert(2, f"За день: {eq / self.day_start_equity - 1:+.2%}")
            lines += ["", "Бот: баланс (реализовано / открыто / комиссии / фандинг) · закрытых в плюсе"]
            for b, s in self.account.sleeves.items():
                n = s.wins + s.losses
                pz = f" ⏸ {self.bot_paused[b]}" if b in self.bot_paused else ""
                # фандинг отдельно: шорты его получают (+), и раньше он прятал комиссии (2.99 − 1.86 показывалось как «−1»)
                lines.append(f"{self.names.get(b, b)}: ${s.equity(p):,.0f} ({s.realized:+,.0f} / {s.unrealized(p):+,.0f} / "
                             f"−{s.fees:,.2f} / {-s.funding:+,.2f}) · {s.wins}/{n}{pz}")
            lines.append("Смотри на «Счёт»: убытки открытых позиций уже внутри баланса.")
            pi = getattr(self, "pause_info", None) or {}
            if self.paused or pi:              # 01.12: каждая пауза — с причиной и сроком (урок 13 ч без входов)
                lines += ["", "⏸ Паузы (причина · срок):"]
                if self.paused:
                    lines.append(f"Весь портфель: {self.paused}" + (" · до 00:00 UTC" if self.paused.startswith("дневной стоп") else ""))
                lines += [f"{self.names.get(b, b)}: {w}" for b, w in pi.items()]
            return "\n".join(lines)

    def weekly_review(self) -> str:
        with self.lock:
            p = self.prices
            d0, eq0, bots0, wl0 = self.week_start
            eq, lines = self._head("🗓 Недельный разбор")
            lines.insert(2, f"За неделю: {eq / eq0 - 1:+.2%}")
            lines.append("")
            for b, s in self.account.sleeves.items():
                w0, l0 = wl0.get(b, (0, 0))
                dw, dl = s.wins - w0, s.losses - l0
                r = s.equity(p) / bots0[b] - 1 if bots0.get(b) else 0
                lines.append(f"{self.names.get(b, b)}: {r:+.2%} за неделю · закрыто {dw + dl}, в плюсе {dw}")
            lines += ["", "Ориентир из тестов при 4x: обычная неделя от −8% до +10%, в среднем около +2%.",
                      "Правило: стратегию меняем только после проверки на свежих данных, не после одной плохой недели."]
            return "\n".join(lines)

    MOVE_COINS = ("BTC",)
    MOVE_ALERT = 0.05

    def _watch_move(self, coin: str, bar: Bar) -> None:
        """Тревога вне расписания: BTC за час сдвинулся больше чем на 5% (только сообщение, торговлю не меняет)."""
        if coin not in self.MOVE_COINS:
            return
        w = self.move_watch.setdefault(coin, [])
        w.append((bar.t, bar.close))
        while w and w[0][0] < bar.t - 3600:
            w.pop(0)
        ref = w[0][1]
        ch = bar.close / ref - 1
        if abs(ch) < self.MOVE_ALERT or self.now - self.move_alert_at.get(coin, -10 ** 9) < 3600:
            return
        self.move_alert_at[coin] = self.now
        eq = self.account.equity(self.prices)
        gross = self.account.notional(self.prices)
        net = sum(sl.pos(c).qty * self.prices.get(c, 0) for sl in self.account.sleeves.values() for c in list(sl.positions))
        self.events.append(
            f"⚡ {coin} {'вырос' if ch > 0 else 'упал'} на {abs(ch):.1%} за час (сейчас {bar.close:,.0f}). "
            f"Счёт ${eq:,.0f}, позиции ${gross:,.0f} (плечо {gross / eq if eq > 0 else 0:.1f}x), "
            f"перекос {'в лонг' if net > 0 else 'в шорт'} ${abs(net):,.0f}. Боты работают по правилам, "
            f"стопы и тормоз включены. Подробно: /positions")

    def positions_text(self) -> str:
        with self.lock:
            out = []
            for b, s in self.account.sleeves.items():
                for c, pos in s.positions.items():
                    if pos.qty:
                        pnl = pos.qty * (self.prices[c] - pos.avg)
                        out.append(f"{self.names.get(b, b)} {c}: {'лонг' if pos.qty > 0 else 'шорт'} ${abs(pos.qty) * self.prices[c]:,.0f} "
                                   f"по {pos.avg:.6g}, сейчас {self.prices[c]:.6g} ({pnl:+,.0f})")
            return "\n".join(out) or "Открытых позиций нет."

    # ---------- состояние ----------
    def to_dict(self):
        return {"now": self.now, "peak": self.peak, "mult": self.mult, "lev_target": self.lev_target,
                "paused": self.paused, "bot_paused": self.bot_paused, "blocked": self.blocked,
                "brake_level": self.brake_level, "account": self.account.to_dict(),
                "bots": {b.name: b.to_dict() for b in self.bots}, "ladder_day": getattr(self.bots[0], "day", None),
                "bot_days": {b.name: b.day for b in self.bots if hasattr(b, "day")},
                "equity_log": self.equity_log, "bot_daily": self.bot_daily,
                # 05.12: живой баланс на момент сохранения (сводка не берёт почасовую точку часовой давности) и
                # последняя минута, когда сумма капиталов рукавов сходилась со стартовым (правка почасового баланса)
                "equity_now": round(self.account.equity(self.prices), 2) if getattr(self, "prices", None) else None,
                "cap_ok_t": self._cap_ok_stamp(),
                "log_repairs": list(getattr(self, "log_repairs", [])),
                "last_report_day": self.last_report_day, "last_rebalance": self.last_rebalance,
                "day_start_equity": self.day_start_equity, "week_start": self.week_start,
                "strategy": self.strategy, "desk": self.desk.to_dict(), "v2_migrated": self.v2_migrated,
                "dstop": [self.dstop_day, self.dstop_eq],
                "fast": [self.fast_n, self.fast_side, self.mkt, self.mkt_why, self.fast_cut], "lent": self.lent,
                "book_key": getattr(self, "book_key", ""), "school_st": getattr(self, "school_st", None),
                # 04.12 (Т-794): память «о переливе уже сказано» переживает перезапуск службы (обновления каждые 10 мин)
                "reflow_said": {"|".join(k): v for k, v in (self.__dict__.get("_reflow_said") or {}).items()},
                "reflow_prev": getattr(self, "_reflow_prev", None),
                # 04.12 (дежурство Центра): память законов, которая жила только в процессе, переживает перезапуск
                "mem": memstore.dump(self), "mem_brain": memstore.dump_brain(getattr(self, "brain", None))}

    def save(self):
        d = self.cfg.state_dir
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "state.json.tmp"
        tmp.write_text(json.dumps(self.to_dict()))
        tmp.replace(d / "state.json")
        if getattr(self, "fan", None) is not None:
            self.fan.save()
        from . import sentinel                    # позиции и стопы для стоп-дублёра (отдельный процесс-сторож)
        sentinel.write_snapshot(self)

    def _fix_phantom_capital(self) -> None:
        """05.12: сумма капиталов рукавов основного = стартовый капитал (ребаланс деньги только переносит). Лишнее —
        деньги из воздуха (новый рукав до правки): снимаем пропорционально со всех рукавов, пик — на ту же сумму."""
        sl = self.account.sleeves
        tot, base = sum(s.capital for s in sl.values()), float(self.cfg.paper_capital or 0)
        ex = tot - base
        if base <= 0 or ex <= 1:
            return
        k = base / tot
        for s in sl.values():
            s.capital *= k
        self.peak = max(self.peak - ex, base)
        self._phantom_ex = ex                     # почасовой баланс с той же суммой правится после загрузки журнала
        self.events.append(f"🧾 Капитал рукавов ${tot:,.0f} больше стартового ${base:,.0f}: ${ex:,.0f} из воздуха "
                           f"(новый рукав получил деньги не из счёта) — убрано, пик −${ex:,.0f}")

    def _caps_ok(self) -> bool:
        base = float(self.cfg.paper_capital or 0)
        return base > 0 and abs(sum(s.capital for s in self.account.sleeves.values()) - base) <= 1

    def _cap_ok_stamp(self):
        if hasattr(self, "arena_names") or self._caps_ok():
            self.cap_ok_t = self.now
        return getattr(self, "cap_ok_t", None)

    def _repair_equity_log(self, d: dict) -> None:
        """05.12 (сверка ветки брифинга: «баланс $11 210 при пике $10 604»): #538 снял деньги из воздуха с капиталов и
        пика, но почасовой баланс (equity_log) с 13:45 по 15:45 UTC остался завышен на $684 — сводка, «за сутки», цель
        месяца, кривая и разбор дня читали несуществующие деньги. Класс: производная история не правится вместе с
        источником. Правило: снятые из воздуха деньги снимаются и с почасового баланса — с последнего сохранения, где
        сумма капиталов сходилась (cap_ok_t); разовая правка случая 05.12 — в LOG_REPAIRS (один раз на состояние)."""
        done = set(d.get("log_repairs") or [])
        main = not hasattr(self, "arena_names")      # разовые правки — только счёт основного (арена свой капитал)
        fixes = [(key, t0, t1, usd) for key, t0, t1, usd in LOG_REPAIRS if key not in done and main]
        ex = float(getattr(self, "_phantom_ex", 0) or 0)
        if ex > 1:
            fixes.append(("", float(d.get("cap_ok_t") or self.now or 0), float("inf"), ex))
        for key, t0, t1, usd in fixes:
            self.equity_log = [(t, round(v - usd, 2)) if t0 < t <= t1 else (t, v) for t, v in self.equity_log]
            if key:
                done.add(key)
        self.log_repairs = sorted(done)
        self.cap_ok_t = d.get("cap_ok_t")
        self._phantom_ex = 0.0

    def load(self) -> bool:
        f = self.cfg.state_dir / "state.json"
        if not f.exists():
            return False
        d = json.loads(f.read_text())
        self.now, self.peak, self.mult = d["now"], d["peak"], d["mult"]
        self.lev_target = min(d.get("lev_target", self.cfg.leverage), self.cfg.leverage)
        self.paused, self.bot_paused, self.blocked = d["paused"], d.get("bot_paused", {}), d.get("blocked", {})
        self.brake_level = d["brake_level"]
        self.account.load(d["account"])
        # 05.12 (вызов №666: бумага +$740 за 45 мин при бирже +$35): рукав «pyramid» (#534) появился после сохранения
        # и получил капитал из конструктора — $864 из воздуха, капитал счёта стал $10 684 вместо $10 000. Список
        # «новым рукавам — ноль» был перечнем (кошелёк, cta, relval, hedge), и новый рукав в него не попал. Класс:
        # рукав, которого не было в сохранении, получает деньги не из счёта. Правило: ЛЮБОЙ новый рукав — с нулём,
        # деньги придут ребалансом из общего капитала (сумма капиталов сохраняется).
        for b, sl_ in self.account.sleeves.items():
            if b not in d["account"]:
                sl_.capital = 0.0
        if not hasattr(self, "arena_names"):
            self._fix_phantom_capital()
        self.school_st = d.get("school_st") or {"peak": 0.0, "until": 0}
        # сделки, которые попали в журнал после этого сохранения, при прогоне тех же минут не пишем второй раз
        self.account.load_replay(datetime.fromtimestamp(max((self.now or 0) - 60, 0), timezone.utc)
                                 .isoformat(timespec="seconds"))
        for b in self.bots:
            b.load(d["bots"].get(b.name, {}))
        for b in self.bots:
            if hasattr(b, "day"):
                b.day = d.get("bot_days", {}).get(b.name) or (d.get("ladder_day") if b is self.bots[0] else None) or b.day
        self.equity_log = [tuple(x) for x in d.get("equity_log", [])]
        self._repair_equity_log(d)
        self.bot_daily = [tuple(x) for x in d.get("bot_daily", [])]
        self.last_report_day = d.get("last_report_day")
        self.last_rebalance = d.get("last_rebalance")
        self.lent = float(d.get("lent") or 0.0)
        self.book_key = d.get("book_key") or ""
        self._reflow_said = {tuple(k.split("|")) if k else (): v for k, v in (d.get("reflow_said") or {}).items()}
        if d.get("reflow_prev") is not None:
            self._reflow_prev = d["reflow_prev"]
        memstore.restore(self, d.get("mem"))
        memstore.restore_brain(getattr(self, "brain", None), d.get("mem_brain"))
        self.day_start_equity = d.get("day_start_equity", self.cfg.paper_capital)
        ws = d.get("week_start")
        self.week_start = tuple(ws) if ws else None
        self.desk.load(d.get("desk"))
        if self.v2 and self.desk.t is not None:
            # 03.12: после перезапуска боты слушали «боковик» (desk=0 из __init__), пока отдел режима не пересчитается
            # (до часа). В этот час сетка не закрывала лонги против падения (GRID_DESK_CLOSE) и брала сторону по своей
            # монете. Теперь режим из сохранённого состояния сразу передаётся ботам.
            for b in self.bots:
                if b.desk is not None:
                    b.desk = self.desk.state
        self.from_v1 = d.get("strategy", "v1") != "v2"
        self.v2_migrated = bool(d.get("v2_migrated")) and not self.from_v1
        self.dstop_day, self.dstop_eq = (d.get("dstop") or [None, None])[:2]
        if self.v2 and d.get("fast"):
            self.fast_n, self.fast_side, self.mkt, self.mkt_why, self.fast_cut = d["fast"]
        return True
