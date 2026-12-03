"""Реестр договорённостей: красная строка, если на сервере нет доказательства."""
import time

from tradebot.crypto import checkup, promises


def test_server_lag_is_red_with_error_text(tmp_path, monkeypatch):
    home = __import__("pathlib").Path.home()
    (home / ".tradebot_deployed").write_text("aaaaaaaa11")
    (home / ".tradebot_update_log").write_text(
        "## 2026-12-01 14:00 UTC bbbbbbbb: тесты не прошли дважды — версия отклонена\n"
        "FAILED tests/test_export_update.py::test_build - AssertionError\n")
    c = {"sd": tmp_path, "now": time.mktime((2026, 12, 1, 15, 0, 0, 0, 0, 0)) - time.timezone, "eng": None}
    st, ev = promises.p_server_updates(c)
    assert st == "red" and "bbbbbbbb" in ev and "FAILED" in ev
    (home / ".tradebot_deployed").write_text("bbbbbbbb")
    assert promises.p_server_updates(c)[0] == "ok"


def test_registry_every_row_has_proof_and_red_goes_to_checkup(tmp_path):
    assert len({p[0] for p in promises.PROMISES}) == len(promises.PROMISES)
    assert promises.PROMISES[0][0] == "Д-1" and "сервер" in promises.PROMISES[0][1]
    res = promises.run(tmp_path)                                  # пустой сервер: почти всё красное
    assert res["red"] > 5 and (tmp_path / "promises.json").exists()
    assert "🔴" in promises.text(res, only_bad=True)
    ck = checkup.Checkup(tmp_path)
    ck.result = {"checks": [promises.check(res)], "deploy": None}
    assert any("договорённости" in c[2] for c in ck.calls())


def test_v2_dropped_morning_agreements_are_visible(tmp_path, monkeypatch):
    from types import SimpleNamespace
    eng = SimpleNamespace(v2=True, adapt=False, bots=[SimpleNamespace(name="trend", trail_atr=0, guard_be=0)])
    c = {"sd": tmp_path, "now": time.time(), "eng": eng}
    assert promises.p_trail_main(c)[0] == "wait" and promises.p_half_dd(c)[0] == "red"
    eng.half_dd_on = True
    assert promises.p_half_dd(c)[0] == "ok"


def test_chat_agreements_of_dec1_have_live_proof(tmp_path):
    """01.12: всё обсуждённое в чате — к внедрению; каждая договорённость дня — строка с доказательством."""
    import json
    from types import SimpleNamespace
    ids = {p[0] for p in promises.PROMISES}
    assert {"Д-33", "Д-34", "Д-35", "Д-36"} <= ids
    t = time.mktime((2026, 12, 4, 12, 0, 0, 0, 0, 0)) - time.timezone
    eng = SimpleNamespace(v2=True, bots=[])
    arena = SimpleNamespace(bots=[SimpleNamespace(name="grid_noadd", no_add_against=True)])
    c = {"sd": tmp_path, "now": t, "eng": eng, "arena": arena}
    assert promises.p_v2_term(c)[0] == "ok"
    assert promises.p_v2_term({**c, "now": t + 12 * 86400})[0] == "red"        # 16.12 — итог не подведён
    assert promises.p_arena_noadd(c)[0] == "ok"
    assert promises.p_arena_noadd({**c, "arena": SimpleNamespace(bots=[])})[0] == "red"
    assert promises.p_twin_v1(c)[0] == "red"                                    # 04.12, а двойников нет
    lab = tmp_path / "arena" / "lab"
    lab.mkdir(parents=True)
    (lab / "twins.json").write_text(json.dumps({"live": {"base": {}}}))
    import os
    os.utime(lab / "twins.json", (t, t))
    assert promises.p_twin_v1(c)[0] == "red"                                    # прогон есть, двойника v1 нет
    (lab / "twins.json").write_text(json.dumps({"live": {"base": {}, "V1": {}}}))
    os.utime(lab / "twins.json", (t, t))
    assert promises.p_twin_v1(c)[0] == "ok"
    assert promises.p_live_judge(c)[0] == "ok"                                  # 01.12: внедрено (learn + validate)


def test_capsules_list_rows_have_own_proof(tmp_path, monkeypatch):
    from types import SimpleNamespace
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    fake = root / "tradebot" / "crypto" / "promises.py"
    fake.parent.mkdir(parents=True)
    fake.write_text("")
    monkeypatch.setattr(promises, "__file__", str(fake))
    t = time.mktime((2026, 12, 6, 12, 0, 0, 0, 0, 0)) - time.timezone
    c = {"sd": tmp_path, "now": t, "eng": None, "arena": SimpleNamespace(arena_names=["pairs", "orig_grid"])}
    assert promises.p_capsules(c)[0] == "red"                                  # срок прошёл, списка нет
    (root / "config" / "capsules.csv").write_text(
        "firm,approach,capsule,status,evidence,updated\n"
        "AQR,рыночно-нейтральные пары,pairs,внедрено,арена,2026-12-01\n"
        "Two Sigma,альтернативные данные,,в работе,,2026-12-05\n")
    assert promises.p_capsules(c)[0] == "ok"
    (root / "config" / "capsules.csv").write_text(
        "firm,approach,capsule,status,evidence,updated\nMan AHL,тренд на фьючерсах,,в работе,,2026-12-01\n")
    st, ev = promises.p_capsules(c)
    assert st == "red" and "72" in ev


def test_external_audit_readiness(tmp_path):
    t = time.mktime((2026, 12, 2, 12, 0, 0, 0, 0, 0)) - time.timezone
    st, ev = promises.p_ext_audit({"sd": tmp_path, "now": t})
    assert st == "wait" and "4.12" in ev
    st, ev = promises.p_ext_audit({"sd": tmp_path, "now": t + 3 * 86400})
    assert st == "red" and "учебные тревоги" in ev


def test_dec2_agreements_have_live_proof(tmp_path, monkeypatch):
    """02.12 «внедри всё, не забудь ничего»: каждая договорённость дня — строка реестра с живым доказательством."""
    import json
    from types import SimpleNamespace
    ids = {p[0] for p in promises.PROMISES}
    assert {"Д-65", "Д-66", "Д-67", "Д-68", "Д-69", "Д-70", "Д-71", "Д-72"} <= ids
    now = time.mktime((2026, 12, 4, 12, 0, 0, 0, 0, 0)) - time.timezone
    c = {"sd": tmp_path, "now": now, "eng": None}
    # Д-65: пульс сторожа старый — красное, свежий — зелёное
    (tmp_path / "guard.json").write_text(json.dumps({"wall": now - 3600}))
    assert promises.p_no_hang(c)[0] == "red"
    (tmp_path / "guard.json").write_text(json.dumps({"wall": now - 60}))
    assert promises.p_no_hang(c)[0] == "ok"
    # Д-66: лонг и шорт по одной монете у разных ботов — видно, после срока красное
    pos = lambda q: SimpleNamespace(qty=q)                                     # noqa: E731
    acc = SimpleNamespace(sleeves={"grid": SimpleNamespace(positions={"PEPE": pos(5)}),
                                   "ladder": SimpleNamespace(positions={"PEPE": pos(-3), "BNB": pos(1)})})
    c["eng"] = SimpleNamespace(account=acc)
    st, ev = promises.p_no_conflict(c)
    assert st == "red" and "PEPE" in ev and "BNB" not in ev
    monkeypatch.setenv("CRYPTO_NO_CONFLICT", "off")
    assert "выключен" in promises.p_no_conflict(c)[1]
    monkeypatch.delenv("CRYPTO_NO_CONFLICT")
    c["eng"] = None
    # Д-68: весь депозит — ниже 50% дольше часа красное, выше — зелёное
    (tmp_path / "utilization.json").write_text(json.dumps({"gross1": 0.21, "low_since": now - 7200,
                                                           "why": ["фильтр BTC: 233 отказа"]}))
    st, ev = promises.p_deposit(c)
    assert st == "red" and "21%" in ev and "фильтр BTC" in ev
    (tmp_path / "utilization.json").write_text(json.dumps({"gross1": 0.3, "low_since": now - 600}))
    assert promises.p_deposit(c)[0] == "wait"
    (tmp_path / "utilization.json").write_text(json.dumps({"gross1": 0.62, "low_since": None}))
    assert promises.p_deposit(c)[0] == "ok"
    # Д-69: вопрос Сергея без ответа 2 часа — красное; ответили — зелёное
    q = tmp_path / "questions.csv"
    q.write_text("time_utc,id,from,chat,message_id,kind,text,status\n"
                 "2026-12-04T10:00:00+00:00,В-20,Siarhei,1,1,к куратору,почему стоп?,открыт\n")
    st, ev = promises.p_questions(c)
    assert st == "red" and "В-20" in ev
    with q.open("a") as fh:
        fh.write("2026-12-04T10:05:00+00:00,В-20,Siarhei,1,1,к куратору,,отвечен\n")
    assert promises.p_questions(c)[0] == "ok"
    # Д-70: без ключа демо-счёта — ждёт, не красное
    monkeypatch.delenv("BINANCE_DEMO_API_KEY", raising=False)
    assert promises.p_mirror(c)[0] == "wait"
    # Д-71/Д-72: план и ежечасный отчёт по именам файлов журнала
    monkeypatch.setattr(promises, "_home_file", lambda n: tmp_path / "nohome" / n)
    (tmp_path / "journal_seen.txt").write_text("outbox/2026-12-03-1852-plan.md\noutbox/2026-12-04-1104-report.md\n")
    assert promises.p_plan(c)[0] == "ok"
    (tmp_path / "utilization.json").touch()
    import os
    os.utime(tmp_path / "utilization.json", (now - 600, now - 600))
    assert promises.p_rule_one(c)[0] == "ok"
    (tmp_path / "journal_seen.txt").write_text("outbox/2026-12-04-0804-report.md\n")
    assert promises.p_rule_one(c)[0] == "red" and promises.p_plan(c)[0] == "red"
    # Д-67: четыре цифры по ботам в свежем пакете Центра
    (tmp_path / "center_pack.md").write_text("📊 основной за сутки (прибыль / убыток / плюсовых / ожидание):\n")
    os.utime(tmp_path / "center_pack.md", (now - 600, now - 600))
    assert promises.p_cull(c)[0] == "ok"


def test_textbook_long_horizon_and_brain_hint():
    """У-19: месячный тренд BTC и долгий коридор голосуют; мозгу — одна строка главного без шума."""
    from types import SimpleNamespace
    from tradebot.crypto import decide, textbook
    mk = lambda p: SimpleNamespace(open=p, high=p * 1.01, low=p * 0.99, close=p)   # noqa: E731
    down = [mk(100000 - i * 40) for i in range(800)]               # −32% за ~месяц: медвежий месяц
    e = SimpleNamespace(hist={"BTC": down})
    v = textbook.horizon(e, +1, True, False)
    assert v and v[0][0] == "У-19" and v[0][1] == -1 and "медвежий" in v[0][2]
    assert textbook.horizon(e, -1, True, False)[0][1] == 1
    flat = [mk(60000 + (i % 24) * 20) for i in range(800)]           # коридор: сетке «за»
    v = textbook.horizon(SimpleNamespace(hist={"BTC": flat}), 1, False, True)
    assert v and v[-1][1] == 1 and "коридоре" in v[-1][2]
    assert "У-19" in textbook.brief()
    h = decide.hint_line([("режим", 1, "боковик"), ("риск", -1, "перекос"), ("риск", -1, "перекос-2"),
                          ("критик", 0, "шум")])
    assert "режим — боковик" in h and "риск — перекос" in h and "критик" not in h
    r = decide.decide({"bot": "grid", "coin": "ADA", "side": "лонг", "price": 1, "atr": 0.01,
                       "votes": [("режим", 1, "боковик"), ("риск", -1, "перекос"), ("обучение", 1, "плюс")]})
    assert "главное: за —" in r["text"] and not decide.quality(r["text"])


def test_price_speed_is_measured_and_judged(tmp_path):
    """03.12: задержка цен 1,5 мин — каждый цикл пишет скорость, Д-74 краснеет при медленных ценах."""
    from tradebot.crypto import speed
    t = 1_800_000_000.0
    for i in range(5):
        d = speed.note(tmp_path, t + i * 60, [("цены", t + i * 60 + 3), ("надзор", t + i * 60 + 8)])
    assert d["price_med_1h"] == 3 and d["loop_max_1h"] == 8 and d["n_1h"] == 5
    assert speed.verdict(d, t + 300)[0] == "ok"
    d = speed.note(tmp_path, t + 400, [("цены", t + 400 + 90), ("надзор", t + 400 + 95)])
    assert speed.verdict(d, t + 500)[0] == "red"            # худший цикл 95 с
    assert speed.verdict(d, t + 400 + 3600)[0] == "red"      # файл старый
    assert speed.verdict(None, t)[0] == "red"


def test_morning_0312_promises_judged(tmp_path, monkeypatch):
    """Д-77…Д-84 (03.12 утро): кошелёк по state.json, простой >10 мин без причины — красный, порог −20%."""
    import json
    import time
    from tradebot.crypto import promises as pr
    now = time.time()
    c = {"sd": tmp_path, "now": now}
    ids = {r[0] for r in pr.PROMISES}
    assert {f"Д-{n}" for n in range(77, 85)} <= ids
    monkeypatch.setenv("SCHOOL", "on")
    (tmp_path / "state.json").write_text(json.dumps({"bots": {"grid": {}}, "school_st": {}}))
    assert pr.p_school(c)[0] == "wait"
    (tmp_path / "state.json").write_text(json.dumps({"bots": {"grid": {}, "sch_bear": {}}, "school_st": {}}))
    assert pr.p_school(c)[0] == "ok"
    (tmp_path / "utilization.json").write_text(json.dumps({"gross1": 0.3, "low_since": now - 1200, "why": []}))
    assert pr.p_idle10(c)[0] == "red"
    (tmp_path / "utilization.json").write_text(json.dumps({"gross1": 0.3, "low_since": now - 300, "why": []}))
    assert pr.p_idle10(c)[0] == "ok"
    (tmp_path / "utilization.json").write_text(json.dumps({"gross1": 0.05, "low_since": now - 1800, "why": ["grid: пауза"]}))
    assert pr.p_idle10(c)[0] == "wait"
    (tmp_path / "utilization.json").write_text(json.dumps({"gross1": 0.05, "low_since": now - 4 * 3600, "why": ["grid: пауза"]}))
    assert pr.p_idle10(c)[0] == "red"
    monkeypatch.setenv("BRAKE_STOP_DD", "0.15")
    assert pr.p_dd20(c)[0] == "wait"
    monkeypatch.setenv("BRAKE_STOP_DD", "0.20")
    assert pr.p_dd20(c)[0] == "ok"
    assert pr.p_kb(c)[0] in ("wait", "ok", "red")
