"""01.12: тревоги в Telegram не остаются без ответа; пауза мозга — ровно на 5-м убытке."""
import csv
import time

from tradebot.crypto import alertq, drills, oversight




def test_capture_anomaly_ack_and_overdue(tmp_path):
    t = time.time()
    out = alertq.capture(tmp_path, "№А-5 Арена · закрыта по стопу\n\n🧠⏸ Мозг (арена): «Пробой» 9 убытков подряд. "
                                   "Новые входы на паузе 4 ч.\n\nсчёт за день −4,2% (наш дневной лимит −3%)", t)
    q = alertq.load(tmp_path)
    assert [r["id"] for r in q["rows"]] == ["Т-1", "Т-2"]          # сделка без номера, две тревоги с номерами
    assert q["rows"][0]["owner"] == "Мозг" and q["rows"][0]["book"] == "арена" and q["rows"][0]["anomaly"]
    assert q["rows"][1]["owner"] == "Риск-офис" and "−3%" in q["rows"][1]["anomaly"]
    assert out.startswith("№А-5") and "📥 Т-1 → Мозг" in out and "Противоречит договорённости" in out
    calls = alertq.extra(tmp_path, t + 60)
    assert sum("противоречит" in c[2] for c in calls) == 2
    assert not any("противоречит" in c[2] for c in alertq.extra(tmp_path, t + 120))   # вызов один раз
    assert not alertq.check_result(tmp_path, t + 120)["ok"]
    res = alertq.apply_acks(tmp_path, "Разобрал.\n!ack Т-1..Т-2 входы перекрываются на 5-м, дневной стоп проверен", t + 200)
    assert res and "Т-1, Т-2 принято" in res[0]
    assert alertq.check_result(tmp_path, t + 7200)["ok"]


def test_normal_pause_at_threshold_is_not_anomaly(tmp_path):
    assert alertq.anomaly("🧠⏸ Мозг: «Сетка» 5 убытков подряд. Новые входы на паузе 4 ч.") == ""
    assert alertq.anomaly("«Сетка» 8 убытков подряд. Новые входы на паузе 4 ч. Входы перекрыты сразу на 5-м "
                          "убытке; ещё 3 — открытые до паузы позиции") == ""
    assert alertq.classify("📊 Отчёт за день: всё спокойно") is None


def test_engine_counts_streak_and_brain_blocks_on_fifth(tmp_path):
    e = drills._engine(tmp_path)
    coin = e.all_coins[0]
    px = e.prices[coin]
    assert e.brain.review("grid", coin, 50 / px, px, True, "тест") > 0       # без серии вход проходит
    e.loss_run = {"grid": 4}
    assert e.brain.review("grid", coin, 50 / px, px, True, "тест") > 0
    e.loss_run = {"grid": 5}
    assert e.brain.review("grid", coin, 50 / px, px, True, "тест") <= 0.5 * 50 / px + 1e-9   # 05.12 правило 8: ×0,5, не пауза


def _rows(path, times_results, opens=()):
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd",
                    "fee", "reason", "brain"])
        rows = [(t, "закрыта", r) for t, r in times_results] + [(t, "открыта", 0) for t in opens]
        for i, (t, a, r) in enumerate(sorted(rows)):
            w.writerow([i, f"2026-12-01T{t:02d}:00:00+00:00", "grid", "SOL", a, "лонг", 100, 1, 1, r, 0, "", ""])


def test_pause_text_honest_about_late_entries(tmp_path):
    e = drills._engine(tmp_path)
    _rows(tmp_path / "trades.csv", [(h, -10) for h in range(1, 9)])          # 8 убытков, входов после 5-го нет
    e.loss_run = {"grid": 8}
    ov = oversight.Oversight(tmp_path)
    acts = []
    ov.send = lambda m: acts.append(m)
    msg = ov.tick([(e, "основной")], time.mktime((2026, 12, 1, 10, 0, 0, 0, 0, 0)) - time.timezone) or ""
    act = [a for a in ov.mem["actions"] if a.get("bot") == "grid"]
    assert act and e.loss_run["grid"] == 0
    assert "открытые до паузы" in msg and not alertq.anomaly(msg.split("\n\n")[0] if msg else "")
    rows = [dict(zip(["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd"], r))
            for r in csv.reader((tmp_path / "trades.csv").open())][1:]
    assert oversight.late_opens(rows, "grid", 5) == 0
    _rows(tmp_path / "t2.csv", [(h, -10) for h in range(1, 9)], opens=[6])   # вход после 5-го убытка — опоздали
    rows = [dict(zip(["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd"], r))
            for r in csv.reader((tmp_path / "t2.csv").open())][1:]
    assert oversight.late_opens(rows, "grid", 5) == 1


def test_repeats_merge_and_resolutions_skipped(tmp_path):
    t = time.time()
    rep = "🛡 Риск-офис: весь портфель\nарена: перекос -35%\n⚠️ арена: 1210 шортов одновременно"
    alertq.capture(tmp_path, rep, t)
    out = alertq.capture(tmp_path, rep.replace("1210", "1300"), t + 600)
    q = alertq.load(tmp_path)
    assert len(q["rows"]) == 1 and q["rows"][0]["repeats"] == 2 and "повтор 2" in out
    assert q["rows"][0]["owner"] == "Риск-офис"
    alertq.capture(tmp_path, "✅ Вызов №11 снят: дозор: ошибка повторилась", t)
    assert len(alertq.load(tmp_path)["rows"]) == 1


def test_acks_and_new_alerts_from_two_threads_not_lost(tmp_path):
    """02.12: ответы Центра на Т-95…Т-122 пропали — поток журнала и главный цикл писали очередь без замка."""
    import threading
    from tradebot.crypto import alertq
    t0 = 1_800_000_000
    for i in range(30):
        alertq.capture(tmp_path, f"🧠⏸ Мозг (арена): «Бот {i}» 6 убытков подряд (убыток $10). Новые входы на паузе 4 ч", t0 + i)
    ids = [r["id"] for r in alertq.load(tmp_path)["rows"]]
    acks = "\n".join(f"!ack {x} пауза сработала, разобрано" for x in ids)

    def more():
        for i in range(30):
            alertq.capture(tmp_path, f"🧠⏸ Мозг (арена): «Другой {i}» 6 убытков подряд (убыток $10). Новые входы на паузе 4 ч",
                           t0 + 100 + i)
    th = threading.Thread(target=more)
    th.start()
    alertq.apply_acks(tmp_path, acks, t0 + 50)
    th.join()
    rows = {r["id"]: r for r in alertq.load(tmp_path)["rows"]}
    assert all(rows[x]["status"] == "closed" for x in ids)


def test_forecast_line_is_not_daily_loss():
    from tradebot.crypto import alertq
    txt = "🛡 Риск-офис\n🎲 арена: худшие 5% путей за сутки -3.69%, потерять больше 2% — 9%"
    assert alertq.anomaly(txt) == ""
    assert "глубже" in alertq.anomaly("🧯 основной: убыток за день -3.8%")


def test_closed_sev1_without_review_can_be_completed_by_named_ack(tmp_path):
    """02.12 вызов №200: С1 закрыт ответом без «причина/исправление» — именной !ack дописывает разбор."""
    t = time.time()
    alertq.capture(tmp_path, "📞 чекап: «сделки пересчитаны независимо» — расхождения: арена 35", t)
    q = alertq.load(tmp_path)
    assert q["rows"][0]["sev"] == "С1"
    alertq.apply_acks(tmp_path, "!ack Т-1 старые записи, проверю позже", t + 60)
    assert not alertq.check_result(tmp_path, t + 25 * 3600)["ok"]          # закрыт, но разбора нет
    assert not alertq.apply_acks(tmp_path, "!ack все ещё раз", t + 70)[0].startswith("✅")   # «все» закрытые не трогает
    res = alertq.apply_acks(tmp_path, "!ack Т-1 причина: повторы строк. исправление: дедупликация", t + 90)
    assert res[0].startswith("✅ Т-1")
    assert alertq.check_result(tmp_path, t + 25 * 3600)["ok"]


def test_trade_plan_with_golden_stop_is_not_sev1():
    """03.12 Т-331/333/334: «📋 План сделки … золотой стоп …» звал Центр как инцидент С1."""
    from tradebot.crypto import alertq
    t = "📋 План сделки М-0312-0009-grid-OP: grid лонг OP по 0.07173 — веду в тени; золотой стоп 0.0700"
    assert alertq.severity(t) == "С2"
    assert alertq.severity("🛡 позиция без стопа: OP") == "С1"


def test_market_move_is_not_daily_loss():
    """03.12 (Т-421): «BTC за сутки −6%» в размышлении мозга — ход рынка, а чекап принял его за убыток счёта."""
    assert alertq.anomaly("Тезис входа спорный: BTC за сутки −6%, страх 13") == ""
    assert alertq.anomaly("рынок за сутки -5%") == ""
    assert "глубже дневного стопа" in alertq.anomaly("Основной: убыток за день −6% счёта")


def test_trade_plan_is_not_an_alert():
    """03.12 Т-435…441: «📋 План сделки … веду в тени» попадал в очередь тревог как «сбой» С2 — шум Центру."""
    from tradebot.crypto import alertq
    txt = ("📋 План сделки М-0312-1003-sch_grid_short-SOL: sch_grid_short шорт SOL по 65.24 (1 диапазон = 1.60%)"
           " — веду в тени: пишу, что сделал бы\n   почему: сбой сетки не наблюдается, золотой стоп 75")
    assert alertq.classify(txt) is None


def test_call_echo_of_open_alert_is_not_new_alert():
    """03.12 Т-492: «📞 Вызов Центра №363: Т-490 инцидент С1: …» стал новой С1 — двойной учёт одной тревоги."""
    from tradebot.crypto import alertq
    echo = ("📞 Вызов Центра №363: Т-490 инцидент С1: 🛑 Мозг: золотой стоп trend SOL по 66.5042 — убыток дошёл "
            "до 1.0% капитала бота. Монета у бота на паузе 24 ч.")
    assert alertq.classify(echo) is None
    own = "📞 Вызов Центра №335: чекап: «сделки пересчитаны независимо» не выполнено — расхождения: арена 51"
    assert alertq.classify(own) is None          # 04.12: вызов надзора ведёт счёт сам, отдельной Т-N не нужно


def test_brain_refusal_after_block_is_not_anomaly():
    """04.12 Т-621/623: отказ мозга «11 убытков подряд — мозг перекрыл входы сразу» — перекрытие сработало,
    11 лотов закрылись одной минутой (дневной стоп); входов после 5-го убытка не было."""
    assert alertq.anomaly("sch_grid_short: 11 убытков подряд — мозг перекрыл входы сразу, ставлю паузу ×45") == ""
    assert alertq.anomaly("🧠⏸ Мозг: «Пробой» 9 убытков подряд. Новые входы на паузе 4 ч.") != ""


def test_streak_block_lasts_no_longer_than_pause(tmp_path):
    """04.12 вызов №536: серия 11, поднятая из журнала после перезапуска, держала входы 3+ ч без паузы надзора.
    Перекрытие по серии — не дольше OVERSIGHT_COOLDOWN_H, потом серия заново."""
    e = drills._engine(tmp_path)
    coin = e.all_coins[0]
    px = e.prices[coin]
    e.loss_run = {"grid": 11}
    t0 = e.now
    assert e.brain.review("grid", coin, 50 / px, px, True, "тест") <= 0.5 * 50 / px + 1e-9   # 05.12 правило 8: ×0,5, не пауза
    e.now = t0 + 3600
    assert e.brain.review("grid", coin, 50 / px, px, True, "тест") <= 0.5 * 50 / px + 1e-9   # 05.12 правило 8: ×0,5, не пауза
    e.now = t0 + oversight.COOLDOWN_H * 3600 + 60
    assert e.brain.review("grid", coin, 50 / px, px, True, "тест") > 0
    assert e.loss_run["grid"] == 0


def test_oversight_call_is_not_a_second_alert(tmp_path):
    """04.12: вызов надзора №542 становился ещё и Т-643 — одна проблема, два ответа. Вызов ведёт счёт сам."""
    from tradebot.crypto import alertq
    out = alertq.capture(tmp_path, "📞 Вызов Центра №542: основной: мозг отклонил 34 из 34 заявок за час — причины: закон С-5 ×17")
    assert "📥 Т-" not in out
    assert not alertq.load(tmp_path)["rows"]


def test_streak_words_outside_brain_pause_line_are_not_anomaly():
    """04.12 Т-639/649/651: учение и сводки отказов с «6 убытков подряд … паузу» — не нарушение договорённости."""
    drills = "🚨 Учебные тревоги: сработало 62\n✅ серия убытков → Мозг: 6 убытков подряд — мозг поставил паузу"
    assert alertq.anomaly(drills) == ""
    assert alertq.anomaly("в работе 8%. Держат: sch_dca_nochase: пауза после серии убытков ×6; 6 убытков подряд") == ""
    assert alertq.anomaly("🧠⏸ Мозг (основной): «Сетка» 6 убытков подряд. Новые входы на паузе 4 ч.") != ""


def test_ack_several_ids_in_one_line(tmp_path):
    # 04.12 (Т-690, Т-694): «!ack Т-689 Т-690 Т-694 …» закрывал только первый номер
    t = time.time()
    ids = [f"Т-{i}" for i in range(689, 693)]
    alertq.save(tmp_path, {"next": 693, "rows": [
        {"id": i, "time_utc": "2026-12-04T06:00:00+00:00", "status": "open", "text": "простой", "owner": "Мозг",
         "book": "основной", "anomaly": "", "answer": "", "sev": "С2"} for i in ids]})
    res = alertq.apply_acks(tmp_path, f"!ack {ids[0]} {ids[1]}, {ids[2]} простой законный", t + 100)
    st = {r["id"]: r["status"] for r in alertq.load(tmp_path)["rows"]}
    assert [st[i] for i in ids] == ["closed", "closed", "closed", "open"]
    assert "простой законный" in res[0]
    alertq.apply_acks(tmp_path, f"!ack {ids[3]}…{ids[3]} тоже", t + 200)
    assert alertq.load(tmp_path)["rows"][3]["status"] == "closed"


def test_brain_thought_is_not_incident():
    # 04.12 (Т-704…Т-726): «BTC упал», «стоп» в размышлении мозга делали С1 на каждую убыточную сделку
    t = "🧠 Мозг подумал (убыточная сделка, 7538): Шорт BNB открыт после того, как BTC упал на 9,3%, стоп выбило."
    assert alertq.severity(t) == "С2"
    assert alertq.severity("🛑 Мозг: золотой стоп ladder ZEC по 763.8") == "С1"


def test_long_sev1_review_counts_by_full_text_not_display_cut(tmp_path):
    """Сторож Д-37 (Т-570): «исправление» после 300-го знака ответа — разбор всё равно принят."""
    t = 1_700_000_000
    q = alertq.load(tmp_path)
    rid = "Т-570"
    q["rows"].append({"id": rid, "time_utc": "2023-11-14T22:13:20+00:00", "kind": "расхождение с расчётом",
                      "owner": "Разборы сделок", "book": "арена", "text": "вызов", "anomaly": "", "status": "open",
                      "key": "k", "answer": "", "sev": "С1"})
    alertq.save(tmp_path, q)
    long = "причина: " + "подробности " * 40 + "исправление: дедупликация"
    assert len(long) > 300
    alertq.apply_acks(tmp_path, f"!ack {rid} {long}", t + 60)
    r = [x for x in alertq.load(tmp_path)["rows"] if x["id"] == rid][0]
    assert alertq.reviewed(r) and len(r["answer"]) <= 300
    assert not alertq.incidents_overdue(alertq.load(tmp_path), t + 10 * 86400)
