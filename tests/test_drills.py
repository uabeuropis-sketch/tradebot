"""Учебные тревоги: «видит — значит действует». Новый сигнал без тревоги или провал тревоги — красные тесты,
а значит самообновление сервера такую версию не поставит."""
from tradebot.crypto import checkup, drills


def test_every_signal_has_owner_action_and_drill():
    assert len(drills.SIGNALS) >= 10
    for signal, owner, action, fn in drills.SIGNALS:
        assert signal and owner and action and callable(fn) and fn.__name__.startswith("d_")
    assert len({fn for *_, fn in drills.SIGNALS}) == len(drills.SIGNALS)


def test_drills_pass_with_server_strategy(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_STRATEGY", "v2")                 # как на сервере (config/settings.env)
    res = drills.run(tmp_path)
    assert res["fail"] == 0, drills.text(res)
    assert (tmp_path / "drills.json").exists() and "Учебные тревоги" in drills.text(res)
    ck = drills.check_result(tmp_path, __import__("time").time())
    assert ck["ok"] and "сработало" in ck["detail"]


def test_switched_off_right_is_visible_not_silent(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    monkeypatch.setenv("BRAIN_MAIN_GATES", "off")
    monkeypatch.setenv("MAIN_GUARD_BE_TREND", "2")
    res = {x["drill"]: x for x in drills.run(None)["drills"]}
    assert res["d_brain_gate"]["status"] == "off" and "BRAIN_MAIN_GATES" in res["d_brain_gate"]["detail"]
    assert res["d_trend_be"]["status"] == "ok"


def test_failed_drill_is_a_checkup_call(tmp_path):
    import json
    (tmp_path / "drills.json").write_text(json.dumps({"ok": 1, "off": 0, "fail": 1, "drills": [
        {"signal": "серия убытков бота", "owner": "Мозг", "status": "fail", "detail": "мозг молчит"}]}))
    ck = checkup.Checkup(tmp_path)
    ck.result = {"checks": [drills.check_result(tmp_path, __import__("time").time())], "deploy": None}
    assert any("мозг молчит" in c[2] for c in ck.calls())


def test_cooldown_drill_passes_after_v2_epoch(tmp_path):
    from tradebot.crypto import drills
    st, _ = drills.d_cooldown(tmp_path)
    assert st in ("ok", "off")


def test_failed_drills_rerun_right_after_new_release(tmp_path):
    """04.12 №566: провал прогона на старом коде висел до следующего часа после установки исправления."""
    import json, os, time
    from tradebot.crypto import drills
    p = tmp_path / "drills.json"
    p.write_text(json.dumps({"fail": 1}))
    now = time.time()
    old = os.path.getmtime(drills.__file__) - 60          # прогон был до установки нового кода
    os.utime(p, (old, old))
    assert drills.due(tmp_path, now)
    p.write_text(json.dumps({"fail": 0}))                 # без провала — только по расписанию
    os.utime(p, (old, old))
    assert drills.due(tmp_path, now, hour_utc=25) is False
