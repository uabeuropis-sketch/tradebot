"""v1.11: живые сделки в Telegram, тревога о ценах без шума, итог дня, меню, журнал чата, вечерний вопрос партнёру."""
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.panel import CryptoPanel


def eng(tmp_path, persist=False):
    e = Engine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path), persist=persist)
    e.prices = {"SOL": 100.0, "ETH": 3000.0}
    e.account.gate = None          # мозг здесь не проверяем, только отчёт
    return e


def test_stale_alert_only_when_all_coins_silent_15_min(tmp_path):
    e = eng(tmp_path)
    t = 1_000_000.0
    e.update_staleness({"SOL": 30, "ETH": 3600}, t)              # редкая монета молчит час: это не сбой
    assert not e.stale and e.events == []
    e.update_staleness({"SOL": 400, "ETH": 3600}, t)             # молчат все > 5 мин: входы стоп, тревоги нет
    assert e.stale and e.events == []
    e.update_staleness({"SOL": 400 + 600, "ETH": 4600}, t + 600)  # 16+ минут
    assert len(e.events) == 1 and "15 минут" in e.events[0]
    e.update_staleness({"SOL": 1100, "ETH": 5000}, t + 700)
    assert len(e.events) == 1                                     # не повторяем
    e.update_staleness({"SOL": 10, "ETH": 5000}, t + 800)
    assert not e.stale and "снова идут" in e.events[-1]
    e.events.clear()
    e.update_staleness({"SOL": 400, "ETH": 5000}, t + 900)        # короткий сбой без тревоги
    e.update_staleness({"SOL": 10, "ETH": 5000}, t + 960)
    assert e.events == []


def test_trade_micro_reports(tmp_path):
    e = eng(tmp_path, persist=True)
    e.trade_alerts = "all"
    e.account.fill("grid", "SOL", 2, 100.0, True, "грид: уровень 100 (−2%)")
    assert e.events[-1].startswith("№1 🟢 Открыта: Грид 2% SOL лонг $200 по 100") and "грид: уровень 100" in e.events[-1]
    e.account.fill("grid", "SOL", 1, 98.0, True, "грид: добор 98")
    assert e.events[-1].startswith("№2 ➕ Добор")
    e.account.fill("grid", "SOL", -3, 103.0, True, "грид: продажа на +2%")
    m = e.events[-1]
    assert m.startswith("№3 🔴 Закрыта") and "итог: +" in m and "в плюс" in m
    e.trade_alerts = "close"
    n = len(e.events)
    e.account.fill("trend", "ETH", -0.1, 3000.0, False, "тренд вниз")
    assert len(e.events) == n                                     # открытие не шлём в режиме close
    e.account.fill("trend", "ETH", 0.1, 3100.0, False, "стоп тренда")
    assert e.events[-1].startswith("№5 🔴 Закрыта: Тренд 4ч ETH шорт") and "🔍 разбор мозга:" in e.events[-1]


def test_no_trade_reports_in_history_runs(tmp_path):
    e = eng(tmp_path)               # persist=False → прогоны на истории молчат
    e.account.fill("grid", "SOL", 1, 100.0, True, "x")
    assert e.events == []


def test_report_time_default_minsk_evening():
    c = CryptoConfig()
    assert c.report_second_utc == 17 * 3600 + 30 * 60
    c.report_time_utc = "bad"
    assert c.report_second_utc == 17 * 3600 + 30 * 60


def test_day_trades_text(tmp_path):
    from tradebot.crypto.assistant import day_trades_text
    (tmp_path / "journal.csv").write_text(
        "time_utc,bot,coin,side,qty,price,notional,fee,realized_pnl,reason\n"
        "2026-11-27T10:00:00+00:00,grid,SOL,buy,1,1,1,0.10,0.00,старое\n"
        "2026-11-28T10:00:00+00:00,grid,SOL,buy,2,150,300.00,0.06,0.00,вход\n"
        "2026-11-28T12:00:00+00:00,grid,SOL,sell,2,153,306.00,0.06,6.00,тейк\n"
        "2026-11-28T13:00:00+00:00,trend,ETH,buy,1,3000,3000,1.50,-20.00,стоп\n")
    t = day_trades_text(tmp_path, "2026-11-28T00:00:00")
    assert "3 исполнений" in t and "в плюс 1, в минус 1" in t and "комиссии 1.62$" in t
    assert "лучшая: Грид 2% SOL +6.00$" in t and "худшая: Тренд 4ч ETH -20.00$" in t


def panel(tmp_path):
    e = eng(tmp_path, persist=True)
    p = CryptoPanel(e, token="x", chat_id="1", partner_ids="2", viewer_ids="3")
    sent = []
    p._call = lambda method, **kw: sent.append((method, kw)) or {}
    p.ask_fn = lambda q, ctx, who: "ответ ИИ"
    p._survey_mem = {"2"}          # разовые вопросы об усреднении проверяются отдельно
    p._intro_mem = {"2"}
    return e, p, sent


def m(chat, text, name="Сергей"):
    return {"chat": {"id": chat}, "from": {"first_name": name}, "text": text}


def test_menu_per_role(tmp_path):
    e, p, sent = panel(tmp_path)
    p.set_menu()
    by = {kw["scope"]["chat_id"]: [c["command"] for c in kw["commands"]] for meth, kw in sent if meth == "setMyCommands"}
    assert "kill" in by[1] and "requests" in by[1]
    assert "feedback" in by[2] and "kill" not in by[2]
    assert "pause" not in by[3] and "trades" in by[3]


def test_chat_log_and_evening_feedback(tmp_path):
    e, p, sent = panel(tmp_path)
    p.reply(m(2, "почему вошли в SOL?"))
    p.reply(m(3, "/status", "Гость"))
    log = (tmp_path / "chat.csv").read_text()
    assert "почему вошли в SOL?" in log and "ответ ИИ" in log and "viewer" in log
    t = 1_764_000_000 - 1_764_000_000 % 86400 + 18 * 3600 + 60       # 18:01 UTC
    p.tick(t - 3600)                                                  # 17:01 — ещё рано
    assert not any("вечерний вопрос" in kw.get("text", "") for _, kw in sent)
    import time as _t
    p.tick(t)
    asks = [kw for meth, kw in sent if "вечерний вопрос" in kw.get("text", "")]
    assert len(asks) == 1 and asks[0]["chat_id"] == "2" and "Сергей" in asks[0]["text"]
    p.tick(t + 60)                                                    # второй раз за день не спрашиваем
    assert len([kw for _, kw in sent if "вечерний вопрос" in kw.get("text", "")]) == 1
    p.awaiting_feedback["2"] = _t.time()
    ans = p.reply(m(2, "грид рано выходит, PEPE лучше не трогать"))
    assert "Спасибо" in ans
    assert "грид рано выходит" in (tmp_path / "feedback.csv").read_text()
    assert any(kw.get("chat_id") == "1" and "Отзыв дня от Сергей" in kw.get("text", "") for _, kw in sent)
    assert p.reply(m(2, "а теперь вопрос")) == "ответ ИИ"           # дальше снова обычные вопросы
    assert "Спасибо" in p.reply(m(2, "/feedback ещё мысль"))
    p2 = CryptoPanel(e, token="x", chat_id="1", partner_ids="2")      # после перезапуска не переспрашивает
    sent2 = []
    p2._call = lambda method, **kw: sent2.append(kw) or {}
    p2.tick(t + 120)
    assert sent2 == []


def test_arena_trades_are_labelled_and_close_only_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("ARENA_TRADE_ALERTS", raising=False)
    from tradebot.crypto.arena import ArenaEngine
    a = ArenaEngine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path))
    assert a.trade_alerts == "close"
    a.account.gate = None
    a.prices = {"SOL": 100.0, "ETH": 3000.0}
    bot = a.arena_names[0]
    a.account.fill(bot, "SOL", 1, 100.0, True, "вход")
    assert not any("Открыта" in x for x in a.events)
    a.account.fill(bot, "SOL", -1, 105.0, True, "выход")
    assert any(x.startswith("🏟 Арена · №А-2 🔴 Закрыта") for x in a.events)


def test_partner_survey_once_on_first_message(tmp_path):
    e, p, sent = panel(tmp_path)
    p._survey_mem = set()
    first = p.reply(m(2, "/start"))
    assert "Ты партнёр" in first and "боковом усреднении" in first and "Как ты определяешь" in first
    ans = p.reply(m(2, "боковик когда цена 3 недели в коридоре 8%, докупаю 3 раза по −3%"))
    assert "Записал" in ans
    assert "коридоре 8%" in (tmp_path / "survey.csv").read_text()
    assert any(kw.get("chat_id") == "1" and "ответил про боковое усреднение" in kw.get("text", "") for _, kw in sent)
    assert "Как ты определяешь" not in p.reply(m(2, "как дела?"))     # второй раз не спрашиваем
    p2 = CryptoPanel(e, token="x", chat_id="1", partner_ids="2")      # и после перезапуска тоже (файл)
    p2._call = lambda method, **kw: {}
    p2.ask_fn = lambda q, c, w: "ok"
    assert "Как ты определяешь" not in p2.reply(m(2, "привет"))
    assert "Записал" in p2.reply(m(2, "/survey ещё: стоп −15% от средней"))
    assert "Как ты определяешь" not in p.reply(m(1, "как дела?", "Стас"))  # владельцу не задаём


def test_partner_jokes(tmp_path, monkeypatch):
    import tradebot.crypto.panel as P
    monkeypatch.setattr(P, "PARTNER_JOKES", True)
    e, p, sent = panel(tmp_path)
    ans = p.reply(m(2, "как дела?"))
    assert ans.startswith("Хорошо, ") and any(n in ans.split("!")[0] for n in ("Серёж", "Сереж", "Серёг", "Серый", "Сергей", "Игоревна")) and ans.endswith("ответ ИИ")
    assert not p.reply(m(1, "как дела?", "Стас")).startswith("Хорошо")      # владельцу без шуток
    t = 1_764_000_000 - 1_764_000_000 % 86400 + 18 * 3600 + 60
    p.tick(t)
    ask = [kw["text"] for _, kw in sent if "вечерний вопрос" in kw.get("text", "")][0]
    assert any(ask.startswith("🗣 " + n) for n in P.NICKS) and "покакал" in ask


def test_trade_numbers_database_and_card(tmp_path):
    from tradebot.crypto.panel import handle
    e = eng(tmp_path, persist=True)
    e.account.fill("grid", "SOL", 2, 100.0, True, "грид: уровень 100")
    e.account.fill("grid", "SOL", -2, 103.0, True, "грид: продажа на +2%")
    rows = (tmp_path / "trades.csv").read_text().splitlines()
    assert rows[0].startswith("id,") and rows[1].startswith("1,") and rows[2].startswith("2,")
    card = handle(e, "/trade 2", {})
    assert "Сделка №2" in card and "закрыта" in card and "продажа на +2%" in card and "итог +" in card
    assert "нет в базе" in handle(e, "/trade 99", {})
    assert "Укажи номер" in handle(e, "/trade", {})
    e2 = eng(tmp_path, persist=True)                     # после перезапуска нумерация продолжается
    e2.account.fill("grid", "ETH", 0.1, 3000.0, True, "вход")
    assert (tmp_path / "trades.csv").read_text().splitlines()[-1].startswith("3,")
    assert "Сделка №1" in handle(e2, "/trade 1", {})      # и видна в /trade
