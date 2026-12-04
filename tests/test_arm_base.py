"""04.12 аудитор, класс «база размера ≠ база мерки»: рукав учебного кошелька берёт размер от кошелька (toolkit.base),
значит и мерки (стоп-день П-2, «−X% за 30 дней», стоп-кран) считаются от неё же, а не от бухгалтерского капитала рукава."""
from tradebot.crypto import codex, drills, toolkit


def _eng(tmp_path, monkeypatch):
    monkeypatch.setenv("SCHOOL", "on")
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = drills._engine(tmp_path)
    arm = next(b.name for b in e.bots if b.name.startswith("sch_"))
    e.account.sleeves[arm].capital = 16.22              # как у sch_cta15 в Т-850
    return e, arm


def test_base_is_wallet_for_arm_and_none_for_core(tmp_path, monkeypatch):
    e, arm = _eng(tmp_path, monkeypatch)
    w = toolkit.base(arm, e.account, e.prices)
    assert w and w > 100 * e.account.sleeves[arm].capital / 16.22   # кошелёк, а не $16
    assert toolkit.base("grid", e.account, e.prices) is None


def test_day_stop_p2_measured_from_arm_base(tmp_path, monkeypatch):
    e, arm = _eng(tmp_path, monkeypatch)
    c = next(x for x in e.prices)
    e.codex_day = {arm: (codex._day(e.now), -1.0)}       # −$1 за сутки: от $16 это −6%, от кошелька — копейки
    law = codex.check(e.brain, arm, c, -1.0 / e.prices[c], e.prices[c])
    assert not law or law[0] != "П-2"
    w = toolkit.base(arm, e.account, e.prices)
    e.codex_day = {arm: (codex._day(e.now), -0.03 * w)}  # −3% базы — стоп-день
    law = codex.check(e.brain, arm, c, -1.0 / e.prices[c], e.prices[c])
    assert law and law[0] == "П-2"


def test_month_stop_measured_from_arm_base(tmp_path, monkeypatch):
    e, arm = _eng(tmp_path, monkeypatch)
    e.cfg.bot_month_stop = 0.5
    eq = e.account.sleeves[arm].equity(e.prices)
    e.bot_daily = [(f"d{i}", {arm: eq}) for i in range(30)] + [("d30", {arm: eq * 0.4})]   # −60% от $16
    e._bot_month_check()
    assert arm not in e.bot_paused


def test_crane_base_derives_from_same_arm_base(tmp_path, monkeypatch):
    e, arm = _eng(tmp_path, monkeypatch)
    w = toolkit.base(arm, e.account, e.prices)
    assert e.crane._den(e, arm, 16.22) == max(16.22, w * 0.125)
