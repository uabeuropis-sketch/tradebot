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


def _partner_panel(tmp_path):
    from tradebot.crypto.panel import CryptoPanel
    e = _viewer_engine(tmp_path)
    p = CryptoPanel(e, token="x", chat_id="1", partner_ids="2", viewer_ids="2,3")
    sent = []
    p._call = lambda method, **kw: sent.append((str(kw["chat_id"]), kw["text"])) or {}
    p.ask_fn = lambda q, ctx, who: f"ИИ:{who}:{q}:{'Состояние' in ctx}"
    p._survey_mem = {"2"}          # разовые вопросы об усреднении проверяются отдельно
    p._intro_mem = {"2"}
    return e, p, sent


def msg(chat, text, name="Сергей"):
    return {"chat": {"id": chat}, "from": {"first_name": name}, "text": text}


def test_partner_control_goes_to_owner_for_approval(tmp_path):
    e, p, sent = _partner_panel(tmp_path)
    assert p.role("2") == "partner" and p.role("3") == "viewer"    # партнёр важнее зрителя
    ans = p.reply(msg(2, "/pause"))
    assert "рассмотрит Центр принятия решений" in ans and not e.paused                  # сразу ничего не меняется
    assert any(c == "1" and "Заявка №1" in t and "/pause" in t for c, t in sent)
    assert "рассматривает Центр принятия решений" in p.reply(msg(2, "/approve 1"))
    assert "Нет такой" in p.reply(msg(1, "/approve 9"))
    ok = p.reply(msg(1, "/approve 1", "Стас"))
    assert "одобрена" in ok and e.paused
    assert any(c == "2" and "одобрена" in t for c, t in sent)       # партнёру сообщили
    p.reply(msg(2, "/leverage 1"))
    assert "отклонена" in p.reply(msg(1, "/reject 2")) and e.mult == e.cfg.leverage
    assert "Заявок нет" in p.reply(msg(1, "/requests"))


def test_partner_kill_needs_owner_confirm(tmp_path):
    e, p, sent = _partner_panel(tmp_path)
    p.reply(msg(2, "/kill"))
    assert "рассмотрит Центр принятия решений" in p.reply(msg(2, "/kill_confirm"))
    assert "/kill_confirm" in p.reply(msg(1, "/approve 1"))         # одобрение → владелец ещё подтверждает
    assert "закрыты" in p.reply(msg(1, "/kill_confirm"))


def test_partner_idea_questions_and_view(tmp_path):
    e, p, sent = _partner_panel(tmp_path)
    assert "партнёр" in p.reply(msg(2, "/help"))
    assert "Идея №1" in p.reply(msg(2, "/idea грид 3% на PEPE"))
    assert "в разбор" in p.reply(msg(1, "/approve 1"))
    assert "Сделок пока не было" in p.reply(msg(2, "/trades"))
    assert p.reply(msg(2, "почему вошли в SOL?")) == "ИИ:Сергей:почему вошли в SOL?:True"
    assert p.reply(msg(1, "как дела?", "Стас")).startswith("ИИ:Стас")
    assert "только на просмотр" in p.reply(msg(3, "как дела?"))    # зритель ИИ не спрашивает


def test_partner_voice(tmp_path):
    e, p, sent = _partner_panel(tmp_path)
    p._voice_text = lambda m: "сколько заработали за неделю"
    ans = p.reply({"chat": {"id": 2}, "from": {"first_name": "Сергей"}, "voice": {"file_id": "f"}})
    assert ans.startswith("🎙 Услышал") and "ИИ:Сергей:сколько заработали" in ans
    p._voice_text = lambda m: ""
    assert "Не смог разобрать" in p.reply({"chat": {"id": 2}, "voice": {"file_id": "f"}})
    assert "только на просмотр" in p.reply({"chat": {"id": 3}, "voice": {"file_id": "f"}})


def test_ai_daily_limit(tmp_path, monkeypatch):
    import tradebot.crypto.panel as panel
    monkeypatch.setattr(panel, "AI_DAILY_LIMIT", 2)
    e, p, sent = _partner_panel(tmp_path)
    p.reply(msg(2, "раз"))
    p.reply(msg(2, "два"))
    ans = p.reply(msg(2, "три"))
    assert "лимит" in ans and "В-" in ans and "Центр принятия решений" in ans          # вопрос не теряется


def test_trades_text_explains_entry(tmp_path):
    from tradebot.crypto.assistant import trades_text
    (tmp_path / "journal.csv").write_text(
        "time_utc,bot,coin,side,qty,price,notional,fee,realized_pnl,reason\n"
        "2026-11-28T10:05:00+00:00,grid,SOL,buy,2,150,300.00,0.06,0.00,грид: уровень 150 (−2%)\n"
        "2026-11-28T12:00:00+00:00,grid,SOL,sell,2,153,306.00,0.06,5.88,грид: продажа на +2%\n")
    (tmp_path / "decisions.csv").write_text(
        "time_utc,bot,coin,side,asked_usd,approved_usd,verdict,why,bot_basis\n"
        "2026-11-28T10:05:00+00:00,grid,SOL,buy,300.00,300.00,одобрено,в лимитах,уровень 150\n")
    t = trades_text(tmp_path, 10)
    assert "Грид 2% SOL: покупка $300 по 150" in t and "уровень 150 (−2%)" in t
    assert "мозг: одобрено" in t and "результат +5.88$" in t


def test_ask_without_key_is_polite(monkeypatch):
    from tradebot.crypto.assistant import ask, transcribe
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert "ANTHROPIC_API_KEY" in ask("как дела", "")
    assert transcribe(b"x") is None


def test_replay_after_restart_does_not_duplicate_journal(tmp_path):
    """01.12: перезапуск посреди прохода цен — сделка уже в журнале, а состояние сохранено до неё. Прогон тех же минут
    исполняет её в счёте снова (иначе счёт её потеряет), но второй строки в journal.csv и второго отчёта нет."""
    from datetime import datetime, timezone
    j = tmp_path / "journal.csv"
    now = {"t": T0}
    clock = lambda: datetime.fromtimestamp(now["t"], timezone.utc)  # noqa: E731
    a = PaperAccount({"x": 1000.0}, 0.0, 0.001, 0.0, journal=j, clock=clock)
    saved = a.to_dict()                              # состояние сохранено ДО сделки
    now["t"] = T0 + 120
    a.fill("x", "SOL", 1.0, 100.0, False, "вход")    # сделка записана в журнал, затем процесс убит
    rows = j.read_text().splitlines()
    assert len(rows) == 2
    b = PaperAccount({"x": 1000.0}, 0.0, 0.001, 0.0, journal=j, clock=clock)
    b.load(saved)
    assert b.load_replay(datetime.fromtimestamp(T0 - 60, timezone.utc).isoformat(timespec="seconds")) == 1
    seen = []
    b.on_fill = seen.append
    b.fill("x", "SOL", 1.0, 100.0, False, "вход")    # прогон той же минуты
    assert b.sleeves["x"].pos("SOL").qty == pytest.approx(1.0)   # в счёте сделка есть
    assert len(j.read_text().splitlines()) == 2 and not seen     # в журнале и отчётах — один раз
    now["t"] = T0 + 180
    b.fill("x", "SOL", -1.0, 101.0, False, "выход")  # новая сделка пишется как обычно
    assert len(j.read_text().splitlines()) == 3 and len(seen) == 1


def test_replay_close_at_later_minute_is_not_duplicated(tmp_path):
    """02.12 (Т-199): процесс убит после записи выхода, движок после запуска берёт ТЕКУЩУЮ минуту — тот же выход по
    лимитной цели (объём и цена те же) не пишется второй раз. Вход с тем же объёмом и ценой — пишется."""
    from datetime import datetime, timezone
    j = tmp_path / "journal.csv"
    now = {"t": T0}
    clock = lambda: datetime.fromtimestamp(now["t"], timezone.utc)  # noqa: E731
    a = PaperAccount({"x": 1000.0}, 0.0, 0.001, 0.0, journal=j, clock=clock)
    a.fill("x", "BNB", -0.5, 560.0, True, "вход")
    saved = a.to_dict()
    now["t"] = T0 + 600
    a.fill("x", "BNB", 0.5, 555.0, True, "цель")          # выход записан, затем процесс убит
    b = PaperAccount({"x": 1000.0}, 0.0, 0.001, 0.0, journal=j, clock=clock)
    b.load(saved)
    b.load_replay(datetime.fromtimestamp(T0 + 60, timezone.utc).isoformat(timespec="seconds"))
    now["t"] = T0 + 1600                                   # через 16 мин, другое время
    seen = []
    b.on_fill = seen.append
    b.fill("x", "BNB", 0.5, 555.0, True, "цель")
    assert b.sleeves["x"].pos("BNB").qty == 0
    assert len(j.read_text().splitlines()) == 3 and not seen
    b.fill("x", "BNB", 0.5, 555.0, True, "новый вход")    # открытие не путаем с повтором
    assert len(j.read_text().splitlines()) == 4 and len(seen) == 1


def test_hourly_work_runs_after_restart_when_regime_is_stale(tmp_path):
    """02.12 (Д-2): после перезапуска в начале часа первый проход только запоминал час — режим старел на 2+ ч.
    Теперь при запуске со старым режимом часовые дела идут сразу; со свежим — ждём следующий час."""
    from types import SimpleNamespace
    e = Engine(cfg(tmp_path), persist=False)
    e.v2 = True
    e.now = T0 + 3600 * 10 + 180
    e.desk = SimpleNamespace(t=T0 + 3600 * 7)
    assert e.hour_tick() is True
    e2 = Engine(cfg(tmp_path), persist=False)
    e2.v2 = True
    e2.now = T0 + 3600 * 10 + 180
    e2.desk = SimpleNamespace(t=T0 + 3600 * 9)
    assert e2.hour_tick() is False


def test_hourly_work_runs_when_pass_ends_after_the_hour(tmp_path):
    """Д-2 (01.12): проход цен обрабатывает несколько минут разом и кончается на :01 — часовые дела всё равно идут."""
    e = Engine(cfg(tmp_path), persist=False)
    ran = []
    e._v2_hour = lambda: ran.append(e.now)
    e.now = T0 + 3600 * 5 + 1800
    e.end_of_slice(1 / 60)                       # первый проход: просто запоминаем час
    e.now = T0 + 3600 * 6 + 120                  # следующий проход кончился на 6:02, свеча 6:00 уже позади
    e.end_of_slice(1 / 60)
    e.now = T0 + 3600 * 6 + 180
    e.end_of_slice(1 / 60)                       # тот же час — второй раз не зовём
    assert ran == [T0 + 3600 * 6 + 120]


def test_replay_same_minute_with_drifting_size_is_not_duplicated(tmp_path):
    """02.12 (Т-279): при зависании процесс поднимали 4 раза, минута 16:08 прогонялась снова, а размер входа от капитала
    чуть плавал ($115.14–115.17) — вход писался 4 раза. Та же минута и цена, объём в пределах 5% — повтор."""
    from datetime import datetime, timezone
    j = tmp_path / "journal.csv"
    now = {"t": T0}
    clock = lambda: datetime.fromtimestamp(now["t"], timezone.utc)  # noqa: E731
    a = PaperAccount({"x": 1000.0}, 0.0, 0.001, 0.0, journal=j, clock=clock)
    saved = a.to_dict()
    now["t"] = T0 + 120
    a.fill("x", "AAVE", -1.1972, 96.18, True, "вход")
    b = PaperAccount({"x": 1000.0}, 0.0, 0.001, 0.0, journal=j, clock=clock)
    b.load(saved)
    b.load_replay(datetime.fromtimestamp(T0 - 60, timezone.utc).isoformat(timespec="seconds"))
    seen = []
    b.on_fill = seen.append
    b.fill("x", "AAVE", -1.1975, 96.18, True, "вход")     # тот же вход, объём чуть другой
    assert b.sleeves["x"].pos("AAVE").qty == pytest.approx(-1.1975)
    assert len(j.read_text().splitlines()) == 2 and not seen
    b.fill("x", "AAVE", -1.1975, 96.18, True, "добор")    # вторая сделка в ту же минуту — уже новая
    assert len(j.read_text().splitlines()) == 3 and len(seen) == 1


def test_replay_keys_expire_after_catch_up_window(tmp_path):
    """03.12 (ревизия В-2): ключ повтора жил до следующего перезапуска — через часы настоящий выход сетки на том же
    уровне тем же объёмом считался «повтором»: счёт его исполнял, а trades.csv и зеркало биржи — нет."""
    from datetime import datetime, timezone
    from tradebot.crypto import paper
    j = tmp_path / "journal.csv"
    now = {"t": T0}
    clock = lambda: datetime.fromtimestamp(now["t"], timezone.utc)  # noqa: E731
    a = PaperAccount({"x": 1000.0}, 0.0, 0.001, 0.0, journal=j, clock=clock)
    a.fill("x", "BNB", -0.5, 560.0, True, "вход")
    saved = a.to_dict()
    now["t"] = T0 + 600
    a.fill("x", "BNB", 0.5, 555.0, True, "цель")
    b = PaperAccount({"x": 1000.0}, 0.0, 0.001, 0.0, journal=j, clock=clock)
    b.load(saved)
    b.load_replay(datetime.fromtimestamp(T0 + 60, timezone.utc).isoformat(timespec="seconds"))
    b.fill("x", "BNB", -0.5, 560.0, True, "вход снова")          # после догона позиции нет — открываем заново
    now["t"] = T0 + 600 + paper.REPLAY_WINDOW_S + 60              # окно догона прошло
    seen = []
    b.on_fill = seen.append
    b.fill("x", "BNB", 0.5, 555.0, True, "цель")                  # тот же уровень и объём через часы — настоящий выход
    assert len(seen) == 1 and not b.replay


def test_dust_overshoot_closes_without_flip(tmp_path):
    """03.12 (В-2): перебор на пыль при закрытии не переворачивает позицию, остаток-пыль закрывается той же сделкой."""
    a = PaperAccount({"x": 1000.0}, 0.0, 0.001, 0.0)
    a.fill("x", "XLM", -400.0, 0.12, True, "вход")
    a.fill("x", "XLM", 400.00001, 0.12, True, "выход")
    assert a.sleeves["x"].pos("XLM").qty == 0
    a.fill("x", "XLM", -400.0, 0.12, True, "вход")
    a.fill("x", "XLM", 399.99999, 0.12, True, "выход")
    assert a.sleeves["x"].pos("XLM").qty == 0


def test_fills_index_starts_new_position_after_close():
    """03.12 (В-2): после «закрыта» строки новой позиции (в т.ч. после переворота) не попадают в паспорт старой."""
    from tradebot.crypto.engine import Engine
    idx = {}
    for i, a in enumerate(["открыта", "добор", "закрыта", "добор", "закрыта"]):
        Engine._fills_add(idx, {"id": str(i), "bot": "g", "coin": "X", "action": a})
    has_open, rows = idx[("g", "X")]
    assert has_open and [r["id"] for r in rows] == ["3", "4"]


def test_crash_block_lifts_when_calm_and_no_scam(tmp_path, monkeypatch):
    """04.12 Станислав: блок после −20% за час снимается условием (вол в норме, нет скам-флага), 24 ч — потолок."""
    from tradebot.crypto import scamguard
    e = Engine(cfg(tmp_path), persist=False)
    for c in e.all_coins:
        e.seed_history(c, wave(300))
    p = e.prices["ETH"]
    e.on_bar("ETH", Bar(e.now, p, p, p * 0.7, p * 0.75), 3600)
    assert e._crash_blocked("ETH")                          # первый час — всегда блок
    q = p * 0.75
    e.hist["ETH"].append(Bar(e.now + 3600, q, q * 1.001, q * 0.999, q))   # спокойный час
    e.now += 2 * 3600
    monkeypatch.setattr(scamguard, "level", lambda coin, **k: (1, ["тест"]))
    assert e._crash_blocked("ETH")                          # скам-флаг держит блок
    monkeypatch.setattr(scamguard, "level", lambda coin, **k: (0, []))
    assert not e._crash_blocked("ETH") and e.blocked["ETH"] <= e.now
    e.blocked["SOL"] = e.now + 23 * 3600                    # бурный час — блок держится
    s = e.prices["SOL"]
    e.hist["SOL"].append(Bar(e.now, s, s * 1.3, s * 0.8, s))
    assert e._crash_blocked("SOL")
