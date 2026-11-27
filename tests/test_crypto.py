import math
import time

import pytest

from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar
from tradebot.crypto.paper import PaperAccount
from tradebot.crypto.panel import handle

T0 = 1_700_000_000 - 1_700_000_000 % 86400


def cfg(tmp_path, **kw):
    c = CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path, **kw)
    return c


def wave(n, base=100.0, amp=0.06, t0=T0):
    return [Bar(t0 + i * 3600, *(lambda p: (p, p * 1.004, p * 0.996, p))(base * (1 + amp * math.sin(i / 9))))
            for i in range(n)]


def test_leverage_capped_at_4x():
    assert CryptoConfig(leverage=10).leverage == 4.0
    assert CryptoConfig(leverage=4).bot_month_stop == pytest.approx(0.5)
    assert CryptoConfig(leverage=2).bot_month_stop == pytest.approx(0.3)


def test_paper_fill_fees_and_flip():
    a = PaperAccount({"grid": 1000}, maker=0.0002, taker=0.0005, slippage=0.0005)
    a.fill("grid", "SOL", 2, 100, maker=True, reason="t")
    a.fill("grid", "SOL", -3, 110, maker=False, reason="t")       # закрыть 2 и открыть шорт 1
    s = a.sleeves["grid"]
    assert s.positions["SOL"].qty == pytest.approx(-1)
    assert s.realized > 19                                          # ~ +20 минус проскальзывание
    assert s.fees > 0
    assert s.wins == 1


def test_set_leverage_only_up_to_cap(tmp_path):
    e = Engine(cfg(tmp_path, leverage=3), persist=False)
    assert "Можно только" in e.set_leverage(4)
    e.set_leverage(1.5)
    assert e.mult == 1.5


def test_hour_closes_even_if_minute_missing(tmp_path):
    e = Engine(cfg(tmp_path), persist=False)
    for c in e.all_coins:
        e.seed_history(c, wave(300))
    n = len(e.hist["SOL"])
    t = e.now
    for m in range(58):                         # минута 59 пропала
        e.on_bar("SOL", Bar(t + m * 60, 100, 100.1, 99.9, 100), 60)
    e.on_bar("SOL", Bar(t + 3600, 100, 100.1, 99.9, 100), 60)   # первая минута следующего часа
    assert len(e.hist["SOL"]) == n + 1


def test_brake_closes_everything(tmp_path):
    e = Engine(cfg(tmp_path), persist=False)
    for c in e.all_coins:
        e.seed_history(c, wave(300))
    e.account.gate = None                       # обходим мозг, чтобы создать огромную позицию
    e.account.fill("trend", "SOL", 300, e.prices["SOL"], maker=False, reason="t")   # большой лонг
    e.on_bar("SOL", Bar(e.now, e.prices["SOL"], e.prices["SOL"], 1, 1), 3600)       # цена почти в ноль
    e.end_of_slice(1)
    assert e.brake_level == 2 and e.paused
    assert e.account.notional(e.prices) == 0
    assert "resume_all" in e.resume()


def test_crash_blocks_coin(tmp_path):
    e = Engine(cfg(tmp_path), persist=False)
    for c in e.all_coins:
        e.seed_history(c, wave(300))
    p = e.prices["ETH"]
    e.on_bar("ETH", Bar(e.now, p, p, p * 0.7, p * 0.75), 3600)
    assert e.blocked["ETH"] > e.now
    assert any("ETH" in x for x in e.events)


def test_panel_commands_and_kill_confirm(tmp_path):
    e = Engine(cfg(tmp_path), persist=False)
    for c in e.all_coins:
        e.seed_history(c, wave(300))
    st = {}
    assert "/status" in handle(e, "/help", st)
    handle(e, "/pause", st)
    assert e.paused
    handle(e, "/resume", st)
    assert not e.paused
    assert "Нет активного" in handle(e, "/kill_confirm", st)
    handle(e, "/kill", st)
    assert "закрыты" in handle(e, "/kill_confirm", st)
    assert "Укажи бота" in handle(e, "/resume_bot xxx", st)
    assert "Пример" in handle(e, "/leverage abc", st)


def test_save_load_roundtrip(tmp_path):
    e = Engine(cfg(tmp_path))
    for c in e.all_coins:
        e.seed_history(c, wave(300))
    e.account.fill("grid", "SOL", 5, e.prices["SOL"], maker=True, reason="t")
    e.end_of_slice(1)
    e2 = Engine(cfg(tmp_path))
    assert e2.load()
    assert e2.account.sleeves["grid"].positions["SOL"].qty == pytest.approx(5)
    assert e2.peak == pytest.approx(e.peak)


def test_replay_runs_without_errors(tmp_path):
    e = Engine(cfg(tmp_path), persist=False)
    bars = {c: wave(1800, base=b) for c, b in (("SOL", 100), ("ETH", 2000))}
    for c in e.all_coins:
        e.seed_history(c, bars[c][:1300])
    for i in range(1300, 1800):
        for c in e.all_coins:
            e.on_bar(c, bars[c][i], 3600)
        e.end_of_slice(1)
    assert e.account.equity(e.prices) > 0
    assert any("Дневной отчёт" in x for x in e.events)


def _eng(tmp_path):
    e = Engine(cfg(tmp_path), persist=False)
    for c in e.all_coins:
        e.seed_history(c, wave(300))
    for b in e.bots:                    # убираем позиции, открытые ботами при прогреве
        b.close_all(e._ctx(), "test")
    return e


def test_brain_approves_normal_order(tmp_path):
    e = _eng(tmp_path)
    p = e.prices["SOL"]
    e.account.fill("breakout", "SOL", 100 / p, p, False, "тест")
    assert e.account.last_filled == pytest.approx(100 / p)
    assert e.brain.recent[-1][6] == "одобрено"


def test_brain_cuts_oversized_order(tmp_path):
    e = _eng(tmp_path)
    p = e.prices["SOL"]
    e.account.fill("breakout", "SOL", 50_000 / p, p, False, "тест")      # 5x счёта одной сделкой
    filled = e.account.last_filled * p
    assert 0 < filled <= 0.10 * e.mult * e.cfg.paper_capital + 1
    assert e.brain.recent[-1][6] == "урезано"


def test_brain_rejects_price_far_from_market(tmp_path):
    e = _eng(tmp_path)
    p = e.prices["SOL"]
    e.account.fill("grid", "SOL", 1, p * 1.2, True, "тест")
    assert e.account.last_filled == 0
    assert "вне" in e.brain.recent[-1][7]


def test_brain_never_blocks_exit(tmp_path):
    e = _eng(tmp_path)
    p = e.prices["SOL"]
    e.account.fill("grid", "SOL", 1, p, True, "тест")
    e.pause("тест")
    e.account.close("grid", "SOL", p, "выход на паузе")
    assert e.account.sleeves["grid"].pos("SOL").qty == 0


def test_brain_autopauses_misbehaving_bot(tmp_path):
    e = _eng(tmp_path)
    p = e.prices["SOL"]
    for _ in range(3):
        e.account.fill("grid", "SOL", 1, p * 1.5, True, "сбой")
    assert "grid" in e.bot_paused
    assert any("Мозг поставил" in x for x in e.events)


def test_brain_day_loss_limit(tmp_path):
    e = _eng(tmp_path)
    e.day_start_equity = e.account.equity(e.prices) * 1.5      # как будто за день потеряли треть
    p = e.prices["SOL"]
    e.account.fill("trend", "SOL", 1, p, False, "тест")
    assert e.account.last_filled == 0
    assert "дневной" in e.brain.recent[-1][7]


def test_daily_digest_and_brain_log(tmp_path):
    from tradebot.crypto.review import ai_review, digest
    e = Engine(cfg(tmp_path))
    for c in e.all_coins:
        e.seed_history(c, wave(300))
    p = e.prices["SOL"]
    e.account.fill("grid", "SOL", 1, p, True, "тест")
    e.account.fill("grid", "SOL", 1, p * 1.5, True, "сбой")
    text = digest(tmp_path, "2000-01-01")
    assert "мозг" in text and "отклонено" in text
    assert "Последние решения" in handle(e, "/brain", {})
    import os
    if not os.getenv("ANTHROPIC_API_KEY"):
        assert ai_review(text) is None


def _viewer_engine(tmp_path):
    e = Engine(cfg(tmp_path), persist=False)
    for c in e.all_coins:
        e.seed_history(c, wave(300))
    return e


def test_viewer_can_only_look(tmp_path):
    e = _viewer_engine(tmp_path)
    st = {}
    help_text = handle(e, "/help", st, viewer=True)
    assert "только на просмотр" in help_text and "/pause" not in help_text and "/kill" not in help_text
    for cmd in ("/status", "/positions", "/report", "/week", "/brain"):
        assert "только на просмотр" not in handle(e, cmd, st, viewer=True)
    for cmd in ("/pause", "/resume", "/resume_all", "/resume_bot grid", "/leverage 1",
                "/rebalance", "/kill", "/kill_confirm", "/что-то", "привет"):
        assert "только на просмотр" in handle(e, cmd, st, viewer=True), cmd
    assert not e.paused
    assert "kill_at" not in st
    assert e.mult == e.cfg.leverage


def test_panel_roles_and_broadcast(tmp_path):
    from tradebot.crypto.panel import CryptoPanel
    e = _viewer_engine(tmp_path)
    p = CryptoPanel(e, token="x", chat_id="589121388", viewer_ids=" 111, 222 ,589121388,")
    assert p.viewers == {"111", "222"}          # владелец не становится зрителем
    sent = []
    p._call = lambda method, **kw: sent.append((kw["chat_id"], kw["text"])) or {}
    # зритель: /pause отклонён, ответ уходит только ему
    ans = p.reply({"chat": {"id": 111}, "text": "/pause"})
    assert "только на просмотр" in ans and not e.paused
    # владелец: /pause работает
    assert "⏸" in p.reply({"chat": {"id": 589121388}, "text": "/pause"}) and e.paused
    # чужой чат: молчим
    assert p.reply({"chat": {"id": 999}, "text": "/status"}) is None
    # отчёты и тревоги получают все
    p.send("тревога")
    assert sorted(c for c, _ in sent) == ["111", "222", "589121388"]


def test_panel_without_viewers_unchanged(tmp_path):
    from tradebot.crypto.panel import CryptoPanel
    e = _viewer_engine(tmp_path)
    p = CryptoPanel(e, token="x", chat_id="589121388", viewer_ids="")
    assert p.viewers == set() and p.role("111") is None and p.role(589121388) == "owner"
