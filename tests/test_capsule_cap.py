"""04.12 сверка торговли с правилами, п.2: закон «≤50% на стратегию» считался по ботам — тренд, пробой и CTA по ≤50%
каждый, а вместе семья тренда держала ≈65% валовой. Корень: доля и предел — у бота, а одна ставка — у капсулы.
Сторож: предел — у капсулы (charter.capsule_of, ядро и кошелёк вместе), и каждый бот основного счёта в капсуле."""
from tradebot.crypto import pilot, riskdial
from tradebot.crypto.charter import CAPSULES
from tests.test_toolkit import _main


def test_every_main_bot_has_a_capsule(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    miss = [b for b in e.account.sleeves if riskdial.capsule_of(e, b) not in CAPSULES]
    assert not miss, f"бот без капсулы — его риск мимо закона ≤50%: {miss}"


def test_capsule_ceiling_counts_family_not_bot(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    monkeypatch.setenv("RISK_CORE_MODE", "var")
    assert riskdial.capsule_var_on(e)
    px = e.prices
    a = [c for c in e.cfg.coins if riskdial.tier(e, c) == "A"]
    assert len(a) >= 2
    fam = ("trend", "breakout", "sch_cta_trend")                   # ядро и кошелёк — одна капсула тренда
    assert {riskdial.capsule_of(e, b) for b in fam} == {"trend"}
    gate, e.account.gate = e.account.gate, None                    # позиции ставим напрямую, мимо мозга
    e.account.fill("breakout", a[0], -400 / px[a[0]], px[a[0]], True, "тест")
    e.account.fill("sch_cta_trend", a[1], -400 / px[a[1]], px[a[1]], True, "тест")
    e.account.gate = gate
    tv, _ = riskdial.var_risk(e, None, riskdial.capsule_bots(e, "trend"))
    one, _ = riskdial.var_risk(e, None, {"breakout"})
    assert tv > one > 0                                            # бот по отдельности мал, вместе — капсула
    monkeypatch.setenv("CAPSULE_VAR_SHARE", str(max(1e-6, 0.9 * tv / riskdial.core_cap_usd(e))))
    # у бота «trend» своих позиций нет — по старому закону (по ботам) место было; капсула уже полна
    ok, why = riskdial.capsule_var_room(e, "trend", a[0], -1, 5.0, 300)
    assert ok == 0.0 and "капсулы «trend»" in why, why
    k, why2 = pilot.risk_room(e, "trend", a[0], -300 / px[a[0]], px[a[0]])
    assert k == 0.0 and "капсулы" in why2, why2
    # другая капсула (сетка) место получает; хедж капсулы (встречная сторона) не режется
    ok_g, _ = riskdial.capsule_var_room(e, "grid", a[0], -1, 5.0, 300)
    assert ok_g == 5.0
    ok_h, _ = riskdial.capsule_var_room(e, "trend", a[0], 1, 1.0, 100)
    assert ok_h == 1.0
    snap = riskdial.capsule_shares(e)
    assert snap["trend"]["share_gross"] == 1.0 and snap["trend"]["var"] == round(tv, 2)
    # 05.12 п.19: доля по закону — к дневному бюджету (как capsule_var_room), предел капсулы рядом
    bs = snap["trend"]["budget_share"]
    assert bs == round(snap["trend"]["unprot_var"] / riskdial.core_cap_usd(e), 3) and 0 < bs <= 1
    assert 0 < snap["trend"]["cap"] <= 0.9


def test_capsule_var_is_net_of_book_hedge(tmp_path, monkeypatch):
    """Пачка единой модели 04.12: капсула тренда считалась без бета-хеджа книги — тренд резался, хотя его бету уже
    закрыл хедж (история: загрузка 11,3% → 9,8%). Доля хеджа, закрывающая бету капсулы, — её нога; предел тот же."""
    monkeypatch.setenv("BETA_HEDGE", "on")
    monkeypatch.setenv("RISK_CORE_MODE", "var")
    e = _main(tmp_path, monkeypatch)
    px = e.prices
    a = [c for c in e.cfg.coins if riskdial.tier(e, c) == "A"]
    gate, e.account.gate = e.account.gate, None
    e.account.fill("breakout", a[0], -1500 / px[a[0]], px[a[0]], True, "тест")
    bots = riskdial.capsule_bots(e, "trend")
    raw, _ = riskdial.var_risk(e, None, bots)
    assert riskdial.capsule_hedge(e, bots) == []                    # хеджа нет — мерка прежняя
    e.account.fill("hedge", "BTC", 800 / px["BTC"], px["BTC"], True, "тест")
    e.account.gate = gate
    hx = riskdial.capsule_hedge(e, bots)
    assert hx and hx[0][1] == 1 and hx[0][3] <= 800 + 1e-6
    net, _ = riskdial.var_risk(e, hx, bots)
    assert net < raw                                                # закрытая хеджем бета не занимает предел капсулы
    assert riskdial.capsule_hedge(e, riskdial.capsule_bots(e, "grid")) == []   # у сетки беты нет — доли хеджа нет


def test_capsule_shares_reported_in_shadow(tmp_path, monkeypatch):
    """Пачка 496: предел капсулы в тени (CAPSULE_VAR_SHARE=1) не режет, но доли капсул в отчёте загрузки видны."""
    monkeypatch.setenv("RISK_CORE_MODE", "var")
    monkeypatch.setenv("CAPSULE_VAR_SHARE", "1")
    e = _main(tmp_path, monkeypatch)
    px = e.prices
    a = [c for c in e.cfg.coins if riskdial.tier(e, c) == "A"]
    gate, e.account.gate = e.account.gate, None
    e.account.fill("breakout", a[0], -400 / px[a[0]], px[a[0]], True, "тест")
    e.account.gate = gate
    assert not riskdial.capsule_var_on(e)
    assert riskdial.capsule_var_room(e, "trend", a[0], -1, 5.0, 300)[0] == 5.0
    core = riskdial.snapshot(e).get("core") or {}
    assert "trend" in (core.get("capsules") or {}) and core.get("capsule_cap") is None
