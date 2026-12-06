"""Бумажный счёт фьючерсов: у каждого бота своя «полка» капитала, позиции со знаком (шорт < 0).

Equity бота = выделенный капитал + реализованный P&L − комиссии − фандинг + нереализованный P&L.
Именно equity (а не «прибыль по закрытым сделкам») показывается в отчётах.
"""
from __future__ import annotations

import csv
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# 03.12 скорость: капитал и объём всего счёта у арены — сумма по сотням рукавов × десяткам монет, а спрашивают их
# тысячи раз в минуту (контекст ботов, мозг, ведущий). Любое изменение позиции или рукава двигает этот счётчик;
# PaperAccount.equity/notional пересчитывают сумму, только если сдвинулся счётчик или цены.
_VER = [0]
DUST_USD = 0.01           # остаток позиции дешевле цента — пыль округлений, а не позиция
# 04.12 (дежурство Центра 17:00 UTC): пары открыли 7 ног «по $0» — бумага открывает, биржа такую заявку не примет
# (минимум Bybit ~$5), стоп и разбор крутятся вокруг пыли. Класс «вход меньше минимальной заявки биржи» закрыт здесь,
# в одной точке для всех ботов и копий: открывающая часть меньше MIN_OPEN_USD не исполняется. Выходы не трогаем.
MIN_OPEN_USD = float(os.getenv("MIN_OPEN_USD", "5") or 0)


def is_live(p, price: float) -> bool:
    """04.12 аудитор: позиция дешевле минимальной заявки (MIN_OPEN_USD) — пыль, а не нога: она не держит пересмотр,
    занятость, слоты и место монеты. Её закрывает factor.dust. Одно определение для всех ботов."""
    q = getattr(p, "qty", 0) or 0
    return bool(q) and abs(q) * (price or 0) >= max(MIN_OPEN_USD, DUST_USD)


def trade_usd(rec: dict) -> float:
    """Размер сделки по записи tradedb/разбора: самая крупная заявка (usd_max или любое исполнение)."""
    fills = rec.get("fills") or []
    best = max((abs(float(f.get("usd") or 0)) for f in fills), default=0.0)
    return max(best, abs(float(rec.get("usd_max") or rec.get("usd") or 0)))


def is_dust_trade(rec: dict) -> bool:
    """04.12 (#479/#489/Д-18): закрытие остатка дешевле минимальной заявки (в т.ч. $0) — пыль, а не сделка.
    Одно определение для всех, кто судит сделки: разбор (postmortem), ревизия (audit), эффективность (efficiency).
    Пыль не учит, не даёт уроков и не оценивает стратегию. Нет данных о размере вовсе — не пыль (не прячем сделку)."""
    if MIN_OPEN_USD <= 0:
        return False
    has_size = bool(rec.get("fills")) or "usd_max" in rec or "usd" in rec
    return has_size and trade_usd(rec) < MIN_OPEN_USD


REPLAY_WINDOW_S = 1800    # окно догона после перезапуска: повтор сделки ищем не дольше 30 мин после журнала


@dataclass
class Position:
    qty: float = 0.0     # >0 лонг, <0 шорт, в монетах
    avg: float = 0.0

    def __setattr__(self, k, v):
        _VER[0] += 1
        object.__setattr__(self, k, v)

    def to_dict(self):
        return {"qty": self.qty, "avg": self.avg}


@dataclass
class Sleeve:
    capital: float
    realized: float = 0.0
    fees: float = 0.0
    funding: float = 0.0
    positions: dict = field(default_factory=dict)  # coin -> Position
    wins: int = 0
    losses: int = 0
    slip_usd: float = 0.0      # 01.12 потеря на исполнении: |цена исполнения − цена решения| × объём (уже внутри итога)

    def __setattr__(self, k, v):
        _VER[0] += 1
        object.__setattr__(self, k, v)

    def pos(self, coin: str) -> Position:
        p = self.positions.get(coin)            # 03.12: без новой пустой позиции на каждое чтение
        if p is None:
            p = self.positions[coin] = Position()
        return p

    def unrealized(self, prices: dict) -> float:
        return sum(p.qty * (prices[c] - p.avg) for c, p in self.positions.items() if p.qty and c in prices)

    def equity(self, prices: dict) -> float:
        return self.capital + self.realized - self.fees - self.funding + self.unrealized(prices)

    def notional(self, prices: dict) -> float:
        return sum(abs(p.qty) * prices[c] for c, p in self.positions.items() if p.qty and c in prices)


def _close_qty(a: str, b: str, tol: float = 0.05) -> bool:
    try:
        x, y = float(a), float(b)
    except ValueError:
        return False
    return x > 0 and y > 0 and abs(x / y - 1) <= tol


class PaperAccount:
    def __init__(self, capital_by_bot: dict, maker: float, taker: float, slippage: float,
                 journal: Path | None = None, clock=None):
        self.sleeves = {b: Sleeve(c) for b, c in capital_by_bot.items()}
        self.maker, self.taker, self.slip = maker, taker, slippage
        self.journal = journal
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.gate = None          # мозг: gate(bot, coin, qty, price, maker, reason) -> одобренное qty
        self.cur_edge = None
        self.last_filled = 0.0    # сколько реально исполнено последней заявкой (0 = мозг отклонил)
        self.on_fill = None       # колбэк после каждой сделки (микроотчёт в Telegram), см. Engine._on_fill
        # 01.12 ошибка: перезапуск сервера посреди прохода цен (журнал уже записан, state.json ещё нет) — после запуска
        # те же минуты прогоняются снова, и сделки попадали в journal.csv/trades.csv/Telegram второй раз (итог в базе ×2).
        # replay — строки журнала, записанные после сохранённого состояния: такую сделку исполняем (состояние должно
        # её получить), но второй раз не пишем и не отчитываемся.
        self.replay: dict = {}
        # 02.12 ошибка: после убийства процесса движок не прогоняет пропущенные минуты, а берёт текущую цену — выход
        # по лимитной цели (та же цена и объём) случался второй раз уже с другим временем (ladder BNB №468 09:45 и
        # №523 10:01, сверка Т-199). Для ЗАКРЫВАЮЩИХ сделок совпадение без времени тоже считаем повтором.
        self.replay_loose: dict = {}
        # 03.12 ошибка (ревизия В-2: 85 расхождений арены, почти все — сетки): ключи повтора жили до следующего
        # перезапуска. Сетка закрывает лоты на тех же уровнях тем же объёмом, и через часы настоящий выход совпадал
        # с «повтором» без времени — счёт его исполнял, а trades.csv, база сделок и зеркало биржи его не видели
        # (средняя в паспорте «прыгала»). Теперь повтор ищем только в окне догона после запуска.
        self.replay_until = 0.0
        self.replaying = False
        self.levels_fn = None     # (bot, coin) -> {"stop": цена, "target": цена} для картинки сделки, если бот их знает
        self.rev = 0              # 03.12: счётчик изменений счёта (сделки, фандинг) — по нему движок кэширует капитал

    # ---- исполнение ----
    def fill(self, bot: str, coin: str, qty: float, price: float, maker: bool, reason: str,
             edge: float | None = None) -> float:
        """qty > 0 купить, < 0 продать. Маркет-заявки получают проскальзывание. Возвращает цену исполнения.
        Если подключён мозг, он может урезать или отклонить открывающую часть заявки (см. last_filled)."""
        self.rev += 1
        self.last_why = ""           # 06.12: причина отказа мозга этой заявки (пусто — пустил или не спрашивали)
        if qty and self.gate is not None:
            pre = self.sleeves[bot].pos(coin).qty
            self.cur_edge = edge      # ожидаемое движение сделки (доля), мозг сравнивает его с комиссиями
            try:
                qty = self.gate(bot, coin, qty, price, maker, reason)
            finally:
                self.cur_edge = None
            cur = self.sleeves[bot].pos(coin).qty
            if qty and pre and (qty > 0) != (pre > 0) and abs(qty) <= abs(pre) + 1e-12 and cur != pre:
                # 30.11: заявка на закрытие, а мозг во время проверки сам закрыл позицию (автопауза бота).
                # Закрываем только то, что осталось; иначе «закрытие» открыло бы новую позицию без стопа.
                qty = 0.0 if not cur or (cur > 0) != (pre > 0) else -min(abs(qty), abs(cur)) * (1 if cur > 0 else -1)
        if qty and MIN_OPEN_USD > 0 and abs(qty) * price < MIN_OPEN_USD:
            p0 = self.sleeves[bot].pos(coin).qty
            if not p0 or (p0 > 0) == (qty > 0):     # открытие или добор (закрытие — всегда исполняем)
                self.dust_refused = getattr(self, "dust_refused", 0) + 1
                qty = 0.0
        self.last_filled = qty
        if qty == 0:
            return price
        decided = price
        if not maker:
            price = price * (1 + self.slip) if qty > 0 else price * (1 - self.slip)
        s = self.sleeves[bot]
        s.slip_usd += abs(qty) * abs(price - decided)
        p = s.pos(coin)
        fee = abs(qty) * price * (self.maker if maker else self.taker)
        s.fees += fee
        pnl = 0.0
        before_qty, before_avg = p.qty, p.avg
        if p.qty and (p.qty > 0) != (qty > 0):
            # 04.12 единый принцип выхода (exits.py): кто закрыл — стратегия, закон или право; запись в exits.csv
            try:
                from . import exits as _ex
                _ex.note(self, bot, coin, -min(abs(qty), abs(p.qty)) * (1 if p.qty > 0 else -1), price, reason)
            except Exception:  # noqa: BLE001
                pass
        if p.qty == 0 or (p.qty > 0) == (qty > 0):           # открываем / добавляем
            new = p.qty + qty
            p.avg = (p.avg * p.qty + price * qty) / new
            p.qty = new
        else:                                                   # сокращаем / закрываем / переворачиваем
            close = min(abs(qty), abs(p.qty)) * (1 if p.qty > 0 else -1)
            rest = qty + close
            if rest and abs(rest) * price < DUST_USD:
                rest = 0.0                  # перебор на пыль — не переворот (03.12, ревизия В-2)
            if abs(p.qty - close) * price < DUST_USD:
                close = p.qty               # остаток-пыль закрываем той же сделкой, а не отдельной «закрыта $0.00»
            pnl = close * (price - p.avg)
            s.realized += pnl
            p.qty -= close
            if abs(p.qty) < 1e-12:
                p.qty, p.avg = 0.0, 0.0
                if pnl - fee >= 0:
                    s.wins += 1
                else:
                    s.losses += 1
            if rest:
                p.qty, p.avg = rest, price
        key = self._key(bot, coin, qty, price)
        if self.replay and self.clock().timestamp() > self.replay_until:
            self.replay, self.replay_loose = {}, {}             # догон после запуска закончился
        self.replaying = bool(self.replay.get(key))
        if not self.replaying and before_qty and (before_qty > 0) != (qty > 0) and self.replay_loose.get(key[1:]):
            exact = next((k for k, n in self.replay.items() if n and k[1:] == key[1:]), None)
            if exact is not None:
                self.replaying, key = True, exact
        if not self.replaying and self.replay:
            # 02.12 ошибка (ревизия Т-279): при зависании машины процесс убивали и поднимали 4 раза, каждый раз минута
            # 16:08 прогонялась снова — а размер входа считается от текущего капитала и чуть плавал ($115.14–115.17).
            # Точный ключ с объёмом не совпадал, вход писался в журнал 4 раза, итог в базе расходился с пересчётом.
            # Та же минута, бот, монета, сторона и цена, объём в пределах 5% — это повтор, а не новая сделка.
            near = next((k for k, n in self.replay.items() if n and k[0] == key[0] and k[1:4] == key[1:4]
                         and k[5] == key[5] and _close_qty(k[4], key[4])), None)
            if near is not None:
                self.replaying, key = True, near
        if self.replaying:
            self.replay[key] -= 1
            self.replay_loose[key[1:]] = self.replay_loose.get(key[1:], 1) - 1
            return price
        self._log(bot, coin, qty, price, fee, pnl, reason)
        if self.on_fill is not None:
            try:
                lv = {}
                if self.levels_fn is not None:
                    try:
                        lv = self.levels_fn(bot, coin) or {}
                    except Exception:  # noqa: BLE001
                        lv = {}
                self.on_fill(dict(**lv, bot=bot, coin=coin, qty=qty, price=price, fee=fee, pnl=pnl, reason=reason,
                                  before_qty=before_qty, before_avg=before_avg, after_qty=p.qty, after_avg=p.avg,
                                  maker=bool(maker), decided=decided))
            except Exception as e:  # noqa: BLE001 — отчёт не должен ломать сделку
                print(f"on_fill failed: {type(e).__name__}: {e}", flush=True)
        return price

    def close(self, bot: str, coin: str, price: float, reason: str, maker: bool = False) -> None:
        q = self.sleeves[bot].pos(coin).qty
        if q:
            self.fill(bot, coin, -q, price, maker, reason)

    def charge_funding(self, prices: dict, annual: float, hours: float) -> None:
        rate = annual / (365 * 24) * hours
        self.rev += 1
        for s in self.sleeves.values():
            for c, p in s.positions.items():
                if p.qty and c in prices:
                    s.funding += p.qty * prices[c] * rate   # лонг платит, шорт получает

    # ---- отчёты ----
    def _memo_key(self, prices: dict) -> tuple:
        return (_VER[0], id(self.sleeves), len(self.sleeves), id(prices), len(prices), tuple(prices.values()))

    def equity(self, prices: dict) -> float:
        k = self._memo_key(prices)
        m = self.__dict__.get("_eq_memo")
        if m is not None and m[0] == k:
            return m[1]
        v = sum(s.equity(prices) for s in self.sleeves.values())
        self._eq_memo = (k, v)
        return v

    def notional(self, prices: dict) -> float:
        k = self._memo_key(prices)
        m = self.__dict__.get("_nt_memo")
        if m is not None and m[0] == k:
            return m[1]
        v = sum(s.notional(prices) for s in self.sleeves.values())
        self._nt_memo = (k, v)
        return v

    def _key(self, bot, coin, qty, price) -> tuple:
        return (self.clock().isoformat(timespec="seconds"), bot, coin, "buy" if qty > 0 else "sell",
                f"{abs(qty):.8g}", f"{price:.8g}")

    def load_replay(self, since_iso: str) -> int:
        """Строки журнала со временем ≥ since_iso (записаны после сохранённого состояния) — их прогон не дублируем."""
        self.replay, self.replay_loose = {}, {}
        if not self.journal or not self.journal.exists():
            return 0
        n = 0
        last = since_iso
        try:
            with self.journal.open(newline="") as f:
                for r in csv.DictReader(f):
                    if (r.get("time_utc") or "") >= since_iso:
                        last = max(last, r["time_utc"])
                        k = (r["time_utc"], r["bot"], r["coin"], r["side"], r["qty"], r["price"])
                        self.replay[k] = self.replay.get(k, 0) + 1
                        self.replay_loose[k[1:]] = self.replay_loose.get(k[1:], 0) + 1
                        n += 1
        except (OSError, KeyError, csv.Error):
            self.replay, self.replay_loose = {}, {}
            return 0
        try:
            self.replay_until = datetime.fromisoformat(last).timestamp() + REPLAY_WINDOW_S
        except ValueError:
            self.replay_until = 0.0
        return n

    def _log(self, bot, coin, qty, price, fee, pnl, reason):
        if not self.journal:
            return
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        new = not self.journal.exists()
        with self.journal.open("a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time_utc", "bot", "coin", "side", "qty", "price", "notional", "fee", "realized_pnl", "reason"])
            # 05.12 Т-904: итог и комиссия — с точностью 1e-6, а не до цента. У сетки и лесенки итог сделки почти
            # постоянный (0,8% лота, шаг 2%), и округление до цента шло в одну сторону: за 600 сделок журнал разошёлся
            # со счётом на $0.3–0.5 (ladder_kb −0.35, grid_a5 +0.28) — ложная С1 «сверка не сходится». Сверка, база
            # сделок и книга прибыли суммируют этот столбец — он должен быть точным (сторож tests/test_journal_precision.py).
            w.writerow([self.clock().isoformat(timespec="seconds"), bot, coin, "buy" if qty > 0 else "sell",
                        f"{abs(qty):.8g}", f"{price:.8g}", f"{abs(qty) * price:.2f}", f"{fee:.6f}", f"{pnl:.6f}", reason])

    # ---- сохранение ----
    def to_dict(self):
        return {b: {"capital": s.capital, "realized": s.realized, "fees": s.fees, "funding": s.funding,
                    "wins": s.wins, "losses": s.losses, "slip_usd": s.slip_usd,
                    "positions": {c: p.to_dict() for c, p in s.positions.items() if p.qty}}
                for b, s in self.sleeves.items()}

    def load(self, d: dict) -> None:
        for b, v in d.items():
            if b not in self.sleeves:
                continue
            s = self.sleeves[b]
            s.capital, s.realized, s.fees, s.funding = v["capital"], v["realized"], v["fees"], v["funding"]
            s.wins, s.losses = v.get("wins", 0), v.get("losses", 0)
            s.slip_usd = v.get("slip_usd", 0.0)
            s.positions = {c: Position(**p) for c, p in v["positions"].items()}
