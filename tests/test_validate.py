"""Порядок проверки правил (validate.py, 01.12): вес свежести, шум исполнения, катастрофа, живой судья, реестр."""
from tradebot.crypto import validate as v

DAY = 86400
NOW = 1_800_000_000
WIN = {"old": (NOW - 200 * DAY, NOW - 150 * DAY), "mid": (NOW - 90 * DAY, NOW - 60 * DAY), "new": (NOW - 30 * DAY, None)}


def r(m, dd=-0.1, n=100):
    return {"month": m, "dd": dd, "trades": n}


def test_fresh_window_weighs_more():
    w = v.weights(WIN, NOW)
    assert w["new"] > w["mid"] > w["old"]
    assert abs(sum(w.values()) - 1) < 1e-9
    assert w["new"] / w["old"] > 20          # полгода назад весит в десятки раз меньше


def test_win_only_in_old_history_does_not_pass():
    base = {k: r(0.0) for k in WIN}
    cand = {"old": r(0.10), "mid": r(0.0), "new": r(-0.005)}
    res = v.verdict(cand, base, WIN, NOW)
    assert not res["ok"]                     # старый год «за», свежий месяц «против» — не проходит


def test_small_gain_is_noise_and_strict_fill_must_agree():
    base = {k: r(0.01) for k in WIN}
    assert not v.verdict({k: r(0.015) for k in WIN}, base, WIN, NOW)["ok"]     # +0,5%/мес — шум
    cand = {k: r(0.04) for k in WIN}
    assert v.verdict(cand, base, WIN, NOW, {k: r(0.04) for k in WIN}, {k: r(0.01) for k in WIN})["ok"]
    bad = v.verdict(cand, base, WIN, NOW, {k: r(0.0) for k in WIN}, {k: r(0.01) for k in WIN})
    assert not bad["ok"] and any("строгом" in x for x in bad["reasons"])


def test_catastrophe_in_any_window_and_live_judge():
    base = {k: r(0.01) for k in WIN}
    cand = {"old": r(-0.08), "mid": r(0.05), "new": r(0.05)}
    assert not v.verdict(cand, base, WIN, NOW)["ok"]                            # провал в старом окне — страховка
    good = {k: r(0.05) for k in WIN}
    assert not v.verdict(good, base, WIN, NOW, live={"diff": -0.01, "trades": 60})["ok"]   # живое главнее
    assert v.verdict(good, base, WIN, NOW, live={"diff": 0.01, "trades": 60})["ok"]
    assert v.verdict(good, base, WIN, NOW, live={"diff": -0.01, "trades": 5})["ok"]       # мало сделок — молчит


def test_registry_flags_flood_and_overdue(tmp_path, monkeypatch):
    monkeypatch.setattr(v, "ROLLOUT_SINCE", "2099-01-01")   # здесь проверяем «одно за раз»; выкладку — test_rollout
    reg = tmp_path / "e.csv"
    assert not v.check(NOW, reg)["ok"]                                          # пустой реестр — тревога
    v.record({"date": "2027-01-15T00:00", "id": "X", "kind": "правило", "decision": "влито"}, reg)
    t = v._ts("2027-01-15T00:00")
    assert v.check(t + 3600, reg)["ok"]
    v.record({"date": "2027-01-15T10:00", "id": "Y", "kind": "защита", "decision": "влито"}, reg)
    assert v.check(t + 11 * 3600, reg)["ok"]                                    # защита не считается
    v.record({"date": "2027-01-15T12:00", "id": "Z", "kind": "правило", "decision": "влито", "check_on": "2027-01-20",
              "variants_tried": "7"}, reg)
    c = v.check(t + 13 * 3600, reg)
    assert not c["ok"] and "X и Z" in c["detail"]
    assert v.check(t + 4 * DAY, reg)["ok"]                                       # прошло 72 ч — спокойно
    assert "просрочена" in v.check(t + 7 * DAY, reg)["detail"]
    assert v.trials(reg) == 7


def test_repo_registry_is_readable():
    rows = v.load()
    assert rows and all(x["kind"] in v.KINDS for x in rows)


def test_parallel_changes_in_different_strategies_ok(tmp_path, monkeypatch):
    # 03.12 (ускорение сроков): одно изменение за раз — на стратегию, разные стратегии меняются параллельно
    monkeypatch.setattr(v, "ROLLOUT_SINCE", "2099-01-01")
    reg = tmp_path / "e.csv"
    v.record({"date": "2027-01-15T00:00", "id": "A", "kind": "правило", "decision": "влито", "bot": "grid"}, reg)
    v.record({"date": "2027-01-15T02:00", "id": "B", "kind": "правило", "decision": "влито", "bot": "trend"}, reg)
    t = v._ts("2027-01-15T02:00")
    assert v.check(t + 3600, reg)["ok"]
    v.record({"date": "2027-01-15T05:00", "id": "C", "kind": "правило", "decision": "влито", "bot": "grid"}, reg)
    c = v.check(t + 4 * 3600, reg)
    assert not c["ok"] and "A и C" in c["detail"]
    assert v.check(t + 30 * 3600, reg)["ok"]                                     # прошло 24 ч — спокойно


def test_registry_rule_rows_have_scope():
    """04.12, вызов №532: строки без bot сравнивались со всеми — акции STOCKPOOL «конфликтовали» с крипто NOCONFLICT."""
    import csv
    for r in csv.DictReader(open(v.REGISTRY, newline="")):
        if r.get("kind") == "правило" and (r.get("decision") or "").startswith("влито"):
            assert (r.get("bot") or "").strip(), f"{r['id']}: не указана стратегия (колонка bot)"


def test_stocks_and_crypto_changes_do_not_conflict(tmp_path):
    reg = tmp_path / "e.csv"
    v.record({"date": "2027-01-15T00:00", "id": "A", "kind": "правило", "decision": "влито", "bot": "основной"}, reg)
    v.record({"date": "2027-01-15T07:00", "id": "B", "kind": "правило", "decision": "влито", "bot": "акции"}, reg)
    assert "эффект не разделить" not in v.check(v._ts("2027-01-15T08:00"))["detail"]


def test_past_rule_flood_is_reported_once_not_every_hour(tmp_path, monkeypatch):
    """04.12 (дебюрократизация): R4/C6 влиты 03.12 с разницей 2 ч — тревога первые 2 ч, дальше справка до конца 24 ч."""
    monkeypatch.setattr(v, "ROLLOUT_SINCE", "2099-01-01")
    reg = tmp_path / "e.csv"
    v.record({"date": "2027-01-15T00:00", "id": "A", "kind": "правило", "decision": "влито", "bot": "основной"}, reg)
    v.record({"date": "2027-01-15T02:00", "id": "B", "kind": "правило", "decision": "влито", "bot": "основной"}, reg)
    t = v._ts("2027-01-15T02:00")
    assert not v.check(t + 3600, reg)["ok"]
    late = v.check(t + 5 * 3600, reg)
    assert late["ok"] and "уже сообщено" in late["detail"] and "A/B" in late["detail"]
