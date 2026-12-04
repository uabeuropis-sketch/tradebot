"""04.12: разовая поправка учёта арены — дежурные сделки 01.12 у ботов, которым дежурство запрещено (Р-9)."""
import csv
from pathlib import Path

from tradebot.crypto.arena import ArenaEngine, DUTY_0112
from tradebot.crypto.config import CryptoConfig


def _arena(tmp, persist=True):
    return ArenaEngine(CryptoConfig(state_dir=Path(tmp)), persist=persist, bots=["carry", "relval", "rotation"])


def test_duty_fix_resets_neutral_and_subtracts_from_others(tmp_path):
    e = _arena(tmp_path)
    acc = e.account
    c, r, rot = acc.sleeves["carry"], acc.sleeves["relval"], acc.sleeves["rotation"]
    for s in (c, r, rot):                                   # как в счёте 04.12: три дежурных стопа
        s.realized, s.fees, s.funding, s.slip_usd, s.losses = -117.6278, 9.946186, 0.1546, 9.94, 3
    r.realized, r.fees, r.wins, r.losses = -117.3243, 15.426, 3, 10   # у relval есть и свои сделки
    out = e.fix_duty_0112()
    assert c.realized == 0 and c.fees == 0 and c.funding == 0 and c.losses == 0 and c.wins == 0
    assert abs(r.realized - (-117.3243 - DUTY_0112["relval"][0])) < 1e-9 and r.losses == 7 and r.wins == 3
    assert rot.realized == -117.6278 and rot.losses == 3   # импульс: дежурство разрешено, не трогаем
    assert len(out) == 2 and e.fix_duty_0112() == []        # разово
    rows = list(csv.DictReader(acc.journal.open())) if acc.journal and acc.journal.exists() else []
    if acc.journal:
        fix = [x for x in rows if x["reason"].startswith("поправка 04.12")]
        assert {x["bot"] for x in fix} == {"carry", "relval"} and all(float(x["qty"]) == 0 for x in fix)
        cr = next(x for x in fix if x["bot"] == "carry")
        assert abs(float(cr["realized_pnl"]) - 117.63) < 0.01 and abs(float(cr["fee"]) + 9.9462) < 1e-3
    d = e.to_dict()
    assert d["arena"]["duty_fix_0112"] is True


def test_duty_fix_not_in_readonly_copy(tmp_path):
    e = _arena(tmp_path, persist=False)
    e.account.sleeves["carry"].losses = 3
    assert e.fix_duty_0112() == [] and e.account.sleeves["carry"].losses == 3
