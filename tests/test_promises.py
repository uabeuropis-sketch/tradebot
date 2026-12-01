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
