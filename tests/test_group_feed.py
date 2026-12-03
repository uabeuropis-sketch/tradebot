"""Новый формат Telegram-группы (02.12): метки сделок и поиск, архив дня вместо группы, новости о выпусках,
вечерний «Разбор дня», быстрый вопрос к Claude, метки в номерах ордеров демо-счёта."""
import csv
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from tradebot.crypto import evening, feed, mirror, tags
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.panel import CryptoPanel

COLS = ["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd", "fee", "reason", "brain"]
BRAIN = ("решение М-0212-1901-grid-ADA: урезано. правила: стоп-кран риск-офиса: капсула ниже −5% от пика: $230 → $115. "
         "обучение: «неясно» — похожих 30 (бумага; шорт, средне, BTC боком, без тренда), в плюс 37%. риск: рынок: боковик "
         "(BTC за 3 дня в пределах ±2%); худшие 5%. помню: в прошлый раз — сделка №А-70412 SEI — итог +1.97%. "
         "спор отделов: за 2, против 1, воздержались 4 — большинство за: обучение против (мало); сценарии за (в пределах); "
         "ширина рынка за (BTC падает)\n🧠 Решение мозга: grid шорт ADA по 0.14599 — «войти половиной»\n"
         "     • учебник У-9 (режимы): за — боковик\n   директивы Центра: Ц-4 «учесть»")


def _state(tmp_path, now=None):
    now = now or datetime.now(timezone.utc)
    t = lambda h: (now - timedelta(hours=h)).isoformat(timespec="seconds")
    rows = [
        dict(id="705", time_utc=t(5), bot="grid", coin="ADA", action="открыта", side="шорт", usd="115", price="0.146",
             avg_entry="0.146", result_usd="0", fee="0.02", reason="сетка шорт: цена на шаг +2%", brain=BRAIN),
        dict(id="706", time_utc=t(3), bot="grid", coin="ADA", action="закрыта", side="шорт", usd="117", price="0.149",
             avg_entry="0.146", result_usd="-2.40", fee="0.02", reason="мозг: золотой стоп М-…", brain="выход разрешён"),
        dict(id="707", time_utc=t(4), bot="grid", coin="SOL", action="открыта", side="шорт", usd="115", price="140",
             avg_entry="140", result_usd="0", fee="0.02", reason="сетка шорт", brain=BRAIN.replace("ADA", "SOL")),
        dict(id="708", time_utc=t(2), bot="ladder", coin="DOGE", action="открыта", side="лонг", usd="200", price="0.1",
             avg_entry="0.1", result_usd="0", fee="0.02", reason="лесенка лонг", brain="одобрено: в пределах всех лимитов"),
        dict(id="709", time_utc=t(1), bot="ladder", coin="DOGE", action="закрыта", side="лонг", usd="202", price="0.101",
             avg_entry="0.1", result_usd="1.90", fee="0.02", reason="ladder take 0.8%", brain="выход"),
    ]
    with (tmp_path / "trades.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)
    return now


def test_brain_passport_becomes_tags():
    b = tags.brain_tags(BRAIN)
    assert b["решение"] == "М-0212-1901-grid-ADA" and b["вердикт"] == "половиной"
    assert b["режим"] == "боковик" and b["обучение"] == "неясно" and b["BTC"] == "BTC боком"
    assert "стоп-кран риск-офиса" in b["правило"] and b["память"] == "№А-70412"
    assert "сценарии" in b["отдел-за"] and "обучение" in b["отдел-против"]
    assert b["учебник"] == ["У-9"] and b["директива"] == ["Ц-4"]


def test_close_inherits_entry_tags_and_exit_kind(tmp_path):
    _state(tmp_path)
    rows = tags.load(tmp_path, datetime.now(timezone.utc) - timedelta(days=1))
    close = next(r for r in rows if r["id"] == "706")
    tg = close["_tags"]
    assert tg["решение"] == "М-0212-1901-grid-ADA" and tg["итог"] == "минус" and tg["выход"] == "золотой стоп"
    assert tg["стратегия"] == "сетка" and tg["действие"] == "выход"
    assert "#М-0212-1901-grid-ADA" in tags.line(tg)


def test_search_by_words_similar_and_number(tmp_path):
    noon = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    _state(tmp_path, noon)            # 03.12: в 00–03 UTC сделка «3 ч назад» была вчера — тест падал и держал обновление
    res = tags.search(tmp_path, "сетке минус сегодня", noon.timestamp())   # корень слова, итог, период
    assert [r["id"] for r in res["rows"]] == ["706"] and "минус" in res["terms"]
    res = tags.search(tmp_path, "лесенка цель")
    assert [r["id"] for r in res["rows"]] == ["709"]
    res = tags.search(tmp_path, "урезано рост")                     # известная метка без сделок — честный ноль
    assert res["rows"] == [] and "рост" in res["terms"]
    sim = tags.search(tmp_path, "похожие на 705")
    assert [r["id"] for r in sim["rows"]] == ["707"]                 # та же стратегия, сторона, режим, решение
    assert [r["id"] for r in tags.search(tmp_path, "покажи №709")["rows"]] == ["709"]
    txt = tags.text(tags.search(tmp_path, "сетка"))
    assert "в минус 1" in txt and "#М-0212-1901-grid-ADA" in txt
    assert "вердикт" in tags.catalog(tmp_path) and tags.csv_bytes(sim["rows"]).startswith("﻿".encode())


def test_ai_gets_tag_search_only_for_search_questions(tmp_path):
    _state(tmp_path)
    assert "Поиск по меткам" in tags.maybe(tmp_path, "какие сделки по сетке ушли в минус?")
    assert tags.maybe(tmp_path, "как дела у модели?") == ""


def test_order_id_carries_tags():
    assert tags.order_tag("grid", "открыта", BRAIN) == "grd.in.half.flat"
    assert tags.order_tag("ladder", "закрыта", "", "ladder take 0.8%") == "lad.out.tp.na"
    cid = mirror.client_id("grid", "705", "ADA", "grd.in.half.flat")
    assert cid == "mrc-705-ADA-grd.in.half.flat"
    assert mirror.client_id("ladder", "698", "DOGE") == "mrc-ladder-698-DOGE"      # без метки — как раньше
    two = mirror.client_id("breakout", "123456", "FARTCOIN", "brk.part.brain.flat", 1)
    assert len(two) <= 36 and two.endswith(".2")


def test_archive_and_news_dedupe(tmp_path):
    feed.archive(tmp_path, "разбор журнала…", "разбор журнала")
    feed.archive(tmp_path, "сделка №1", "сделка")
    feed.archive(tmp_path, "сделка №2", "сделка")
    assert feed.kinds_today(tmp_path) == {"разбор журнала": 1, "сделка": 2}
    assert "сделка №2" in feed.day_archive(tmp_path)
    assert feed.fresh(tmp_path, "🧭 Смена режима рынка") and not feed.fresh(tmp_path, "🧭 Смена режима рынка")


def test_release_news_only_when_code_changed(tmp_path):
    repo = tmp_path / "repo"
    sd = tmp_path / "state"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    run = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                    check=True, capture_output=True)
    (repo / "a").write_text("1")
    run("add", "a")
    run("commit", "-qm", "Первый выпуск")
    first = feed.release_news(sd, repo)
    assert first and "Первый выпуск" in first
    assert feed.release_news(sd, repo) is None                       # перезапуск того же кода — не новость
    (repo / "a").write_text("2")
    run("commit", "-qam", "Мозг: новая проверка (#170)")
    assert "Мозг: новая проверка (#170)" in feed.release_news(sd, repo)


def _engine(tmp_path, monkeypatch):
    monkeypatch.delenv("TRADE_ALERTS", raising=False)
    monkeypatch.setenv("GROUP_FEED", "on")
    return Engine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path), persist=True)


def test_trades_go_to_journal_not_group(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch)
    assert e.trade_alerts == "journal"
    monkeypatch.setenv("GROUP_FEED", "off")
    monkeypatch.delenv("TRADE_ALERTS", raising=False)
    e2 = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path / "old"), persist=True)
    assert e2.trade_alerts == "all"                                   # старый формат: каждая сделка в группу


def test_panel_digest_archives_and_alert_rest(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch)
    p = CryptoPanel(e, token="x", chat_id="1", partner_ids="2", viewer_ids="", group_id="-1001")
    sent = []
    p._call = lambda method, **kw: sent.append(kw.get("text", "")) or {}
    p.digest("🏛 Сводка начальников отделов: …", "сводка начальников")
    assert sent == [] and feed.kinds_today(tmp_path) == {"сводка начальников": 1}
    p.alert("Мозг подумал о сделке №5: держать", rest="archive")
    assert sent == [] and feed.kinds_today(tmp_path).get("размышления мозга") == 1
    p.news("🧭 Смена режима рынка. Рост.")
    p.news("🧭 Смена режима рынка. Рост.")                            # повтор той же новости — не шлём
    assert len(sent) == 1 and "Смена режима" in sent[0]


def test_find_command_and_quick_question_to_claude(tmp_path, monkeypatch):
    _state(tmp_path)
    e = _engine(tmp_path, monkeypatch)
    p = CryptoPanel(e, token="x", chat_id="1", partner_ids="2", viewer_ids="", group_id="-1001")
    p.username = "mercury_bot"
    p._survey_mem = {"2"}
    p._call = lambda method, **kw: {}
    msg = lambda text, mid: {"chat": {"id": -1001, "type": "supergroup"}, "from": {"id": 2, "first_name": "Сергей"},
                             "text": text, "message_id": mid}
    ans = p.reply(msg("/find сетка минус", 10))
    assert "Поиск по меткам" in ans and "№706" in ans
    assert "вердикт" in p.reply(msg("/find метки", 11))
    knocks = []
    p.on_question = lambda qid, who, text, why: knocks.append(qid)
    p.ask_fn = lambda q, ctx, who: "КУРАТОР: нет данных о фандинге"
    ans = p.reply(msg("бот, какой фандинг был в прошлом году?", 12))
    assert "Секунду" in ans and "Claude" in ans and knocks == ["В-1"]
    assert p.hot_until > datetime.now(timezone.utc).timestamp()     # журнал ответов теперь читается каждые 20 с


def test_evening_report_has_all_sections(tmp_path):
    _state(tmp_path)
    feed.archive(tmp_path, "x", "разбор журнала")
    eng = SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path, paper_capital=10000.0),
                          account=SimpleNamespace(equity=lambda prices: 10010.0), prices={}, day_start_equity=10000.0,
                          peak=10010.0, _fan_block=lambda: "\n\nВеер: • grid: сделок 3, как сделали +0.10%/сд")
    text, rows, _ = evening.build(eng)
    assert text.startswith("📒 Разбор дня")
    for part in ("Сделки по полочкам", "в плюс 1", "в минус 1", "На что открывались", "Как закрывались",
                 "золотой стоп", "Что показали тени", "Веер", "Архив дня", "План на завтра"):
        assert part in text, part
    assert len(rows) == 5


def test_arena_risk_office_alert_goes_to_center_queue():
    from tradebot.crypto import alertq
    assert alertq.classify("🏟 🛡 Риск-офис · сверка не сходится: pyramid ETH: позиция расходится на +1.98501")


def test_recon_takes_new_base_once(tmp_path):
    import json

    from tradebot.crypto import recon
    (tmp_path / "recon_state.json").write_text(json.dumps({"offset": 5, "qty": {}, "fees": {}, "pnl": {},
                                                           "base": {"q|pyramid|ETH": 0.0}, "alerted": "x"}))
    r = recon.Recon(tmp_path)
    assert r.st["base"] is None and r.st["rebase"] == recon.REBASE
    r._save()
    assert recon.Recon(tmp_path).st["base"] is None and recon.Recon(tmp_path).st["alerted"] == ""
